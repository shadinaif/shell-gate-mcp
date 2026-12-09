"""Integration tests against a real OpenSSH server: SSH targets, jump hosts, key rotation and packs from git."""
# pylint: disable=redefined-outer-name
import asyncio
import getpass
import os
import shutil
import subprocess
import time

import pytest

from shell_gate import admin, cli, packadmin
from shell_gate import runner as runner_module
from shell_gate.config import load_config
from shell_gate.hostkeys import fingerprints
from shell_gate.packs import pack_hash
from tests.conftest import SAMPLE_REPO
from tests.sshd import SSHD, Sshd

pytestmark = pytest.mark.skipif(not os.path.exists(SSHD), reason='no OpenSSH server on this machine')
USER = getpass.getuser()
TOKEN = 'agent-vm'


@pytest.fixture(scope='module')
def sshd(tmp_path_factory):
    """One throwaway sshd for the module."""
    server = Sshd(tmp_path_factory.mktemp('sshd'))
    yield server
    server.stop()


@pytest.fixture
def ssh_instance(instance, sshd):
    """An instance with an SSH target, a jump host and a target behind it, all keys set up and host keys pinned."""
    sshd.clear()
    jobs = instance.tmp / 'ssh jobs'
    jobs.mkdir(mode=0o700)
    targets = {
        'here': {'protocol': 'self', 'description': 'This machine.', 'run_as': USER,
                 'job_dir': str(instance.tmp / 'job dir')},
        'box': {'protocol': 'ssh', 'description': 'A box.', 'host': '127.0.0.1', 'port': sshd.port, 'user': USER,
                'job_dir': str(jobs)},
        'far': {'protocol': 'ssh', 'description': 'Behind the jump.', 'host': '127.0.0.1', 'port': sshd.port,
                'user': USER, 'jump': 'hop', 'job_dir': str(jobs)},
    }
    changes = {'targets': targets, 'target_groups': {'local': ['here', 'box', 'far']},
               'jump_hosts': {'hop': {'host': '127.0.0.1', 'port': sshd.port, 'user': USER}}}
    config = instance.config(**changes)
    sshd.allow(admin.target_init(config, 'box'))
    sshd.allow(admin.target_init(config, 'far'))
    sshd.allow(admin.jump_init(config, 'hop'))
    admin.pin_host_key(config, '127.0.0.1', sshd.port, lambda _: True)
    instance.changes = changes
    return instance


async def test_target_test_passes(ssh_instance):
    """Verify that target test passes every step on a real SSH target, and through a jump host."""
    config = load_config(ssh_instance.paths)
    for name in ('box', 'far'):
        results = await admin.target_test(config, name)
        assert all(ok for ok, _ in results) and len(results) == 6, (name, results)


async def test_jobs_over_ssh(ssh_instance, make_gate, monkeypatch):
    """Verify that jobs run on an SSH target and through a jump host, and survive a dropped connection."""
    monkeypatch.setattr(runner_module, 'RECONNECT_S', 1.0)
    gate = await make_gate(**ssh_instance.changes)
    for target in ('box', 'far'):
        answer = await gate.run_command(TOKEN, 'sample.echo', {'text': 'over ssh'}, f'e-{target}', target, 10, 20)
        assert answer['status'] == 'succeeded' and 'over ssh' in answer['tail'], answer
        assert gate.store.jobs[answer['job_id']].request['host_key'], 'the request records the host key'
    slow = await gate.run_command(TOKEN, 'sample.slow', {'seconds': 3}, 'slow-ssh', 'box', 1, 0)
    job = gate.store.jobs[slow['job_id']]
    os.killpg(gate.runner.channels[job.id].process.pid, 9)
    status = await gate.wait_job(TOKEN, job.id, 25, 20)
    assert status['status'] == 'succeeded' and status['lines'] == 3, status
    await asyncio.sleep(1)
    assert not any((ssh_instance.tmp / 'ssh jobs').iterdir()), "every job's folder is removed on the target"


async def test_refused_connections(ssh_instance, make_gate, sshd):
    """Verify that a changed host key and a refused key fail the job before anything runs, in plain words."""
    gate = await make_gate(**ssh_instance.changes)
    known = ssh_instance.paths.known_hosts
    original = known.read_text()
    other = ssh_instance.tmp / 'other_key'
    subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(other)], check=True)
    kind, key = (ssh_instance.tmp / 'other_key.pub').read_text().split()[:2]
    known.write_text(f'[127.0.0.1]:{sshd.port} {kind} {key}\n')
    changed = await gate.run_command(TOKEN, 'sample.echo', {'text': 'x'}, 'hk-1', 'box', 10, 0)
    assert changed['status'] == 'failed' and 'host key changed' in changed['reason'], changed
    known.write_text(original)
    sshd.clear()
    refused = await gate.run_command(TOKEN, 'sample.echo', {'text': 'x'}, 'kr-1', 'box', 10, 0)
    assert refused['status'] == 'failed' and 'the key was refused' in refused['reason'], refused


def test_jump_test_and_warning(ssh_instance, sshd):
    """Verify that jump test checks forwarding, and warns when the jump key can run commands."""
    config = load_config(ssh_instance.paths)
    results, warnings = admin.jump_test(config, 'hop')
    assert all(ok for ok, _ in results) and warnings == [], (results, warnings)
    assert 'jump host hop forwards to far' in [text for _, text in results], results
    sshd.clear()
    public = (ssh_instance.base / 'keys' / 'jump-hop_ed25519.pub').read_text().strip()
    sshd.allow(f'restrict,port-forwarding {public}')
    _, warnings = admin.jump_test(config, 'hop')
    assert warnings and 'can run commands there' in warnings[0], warnings
    sshd.clear()
    results, _ = admin.jump_test(config, 'hop')
    assert not results[0][0] and 'the key was refused' in results[0][1], results
    with pytest.raises(admin.AdminError):
        admin.jump_test(config, 'nowhere')


@pytest.mark.parametrize('kind, name', [('target', 'box'), ('jump', 'hop')])
def test_rotate_key(ssh_instance, sshd, kind, name):
    """Verify that rotate-key switches over only once the new key works, and keeps the old one otherwise."""
    config = load_config(ssh_instance.paths)
    key = config.paths.target_key(name) if kind == 'target' else config.paths.jump_key(name)
    before = key.read_bytes()
    said = []
    with pytest.raises(admin.AdminError):
        admin.rotate_key(config, kind, name, lambda _: True, said.append)
    assert key.read_bytes() == before, 'a new key that does not work changes nothing'
    with pytest.raises(admin.AdminError):
        admin.rotate_key(config, kind, name, lambda _: False, said.append)

    def add_line(_):
        sshd.allow(said[-1])
        return True

    digest = admin.rotate_key(config, kind, name, add_line, said.append)
    assert digest.startswith('SHA256:') and key.read_bytes() != before, 'the new key is in use'
    assert not key.with_name(key.name + '.new').exists(), 'no new key is left behind'


async def test_reach_all(ssh_instance):
    """Verify that startup's check reaches every jump host and SSH target, in plain words."""
    lines, warnings = await admin.reach_all(load_config(ssh_instance.paths))
    assert lines[0] == 'ok    jump host hop: connected' and warnings == [], lines
    assert all(line.startswith('ok') for line in lines), lines


def test_cli_target_commands(ssh_instance, sshd, monkeypatch, capsys):
    """Verify that target add, target test and jump test work from the command line, and are logged."""
    monkeypatch.setattr('builtins.input', lambda prompt: 'y')
    argv = ['--config', str(ssh_instance.paths.config)]
    assert cli.main([*argv, 'target', 'add', 'box']) == 0
    assert 'pinned ssh-ed25519 SHA256:' in capsys.readouterr().out
    assert cli.main([*argv, 'jump', 'add', 'hop']) == 0
    assert cli.main([*argv, 'target', 'test', 'box']) == 0
    assert cli.main([*argv, 'jump', 'test', 'hop']) == 0
    assert cli.main([*argv, 'target', 'add', 'here']) == 1
    assert cli.main([*argv, 'jump', 'add', 'nowhere']) == 1
    sshd.clear()
    assert cli.main([*argv, 'target', 'test', 'box']) == 1
    assert fingerprints(ssh_instance.paths.known_hosts, '127.0.0.1', sshd.port), 'the host key is pinned'


# ------------------------------------------------------------------ packs from git, over SSH


def git(*args, cwd):
    """Run git in a test repository."""
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@x', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@x')
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


@pytest.fixture
def pack_repo(ssh_instance, sshd, monkeypatch):
    """A git repository of packs, served over SSH, tagged v0.1.0, and the URL git reaches it at."""
    work = ssh_instance.tmp / 'work'
    shutil.copytree(SAMPLE_REPO, work)
    git('init', '-q', '-b', 'main', cwd=work)
    git('add', '-A', cwd=work)
    git('commit', '-q', '-m', 'first', cwd=work)
    git('tag', 'v0.1.0', cwd=work)
    bare = ssh_instance.tmp / 'packs.git'
    git('clone', '-q', '--bare', str(work), str(bare), cwd=ssh_instance.tmp)
    key = ssh_instance.base / 'keys' / 'target-box_ed25519'
    monkeypatch.setenv('GIT_SSH_COMMAND', f'ssh -F none -i {key} -o IdentitiesOnly=yes -o BatchMode=yes '
                                          f'-o UserKnownHostsFile={ssh_instance.paths.known_hosts}')
    return work, bare, f'ssh://{USER}@127.0.0.1:{sshd.port}{bare}'


def answers(*replies):
    """An ask function that gives the replies in turn, and records the questions."""
    asked = []

    def ask(prompt):
        asked.append(prompt)
        return replies[len(asked) - 1] if len(asked) <= len(replies) else True
    return ask, asked


def test_git_install_and_update(ssh_instance, pack_repo):
    """Verify that a tag is installed with its commit and hash, then updated with every change reviewed."""
    work, bare, url = pack_repo
    shutil.rmtree(ssh_instance.sample)
    ssh_instance.lock({})
    config = load_config(ssh_instance.paths)
    said = []
    done = packadmin.install(config, f'{url}@v0.1.0#sample', lambda _: True, said.append)
    assert done['commit'] == git('rev-parse', 'v0.1.0', cwd=work) and done['hash'] == pack_hash(ssh_instance.sample)
    assert packadmin.list_packs(config) == [f'sample  0.1.0 (v0.1.0)  {url}#sample  matches packs.lock']
    manual = work / 'sample' / 'manual' / 'command.yaml'
    manual.write_text(manual.read_text().replace('execution: manual', 'execution: auto'))
    (work / 'sample' / 'pack.yaml').write_text((work / 'sample' / 'pack.yaml').read_text().replace(
        '0.1.0', '0.2.0').replace('[SAMPLE_PROTECTED]', '[SAMPLE_PROTECTED, SAMPLE_MORE]'))
    shutil.rmtree(work / 'sample' / 'fail')
    git('add', '-A', cwd=work)
    git('commit', '-q', '-m', 'second', cwd=work)
    git('tag', 'v0.2.0', cwd=work)
    git('push', '-q', str(bare), 'main', '--tags', cwd=work)
    config = ssh_instance.config(**ssh_instance.changes,
                                 command_overrides={'execution': {'commands': {'sample.manual': 'manual'}}})
    said.clear()
    ask, asked = answers(True, True)
    done = packadmin.update(config, 'sample', 'v0.2.0', ask, said.append)
    review = '\n'.join(said)
    for expected in ('sample 0.1.0 -> 0.2.0', 'now automatic   sample.manual   manual -> auto    (!)',
                     'overridden       sample.manual   pack: auto, your override keeps manual',
                     '- removed command  sample.fail', '+ validator_env    SAMPLE_MORE    (!)',
                     '~ script removed  fail/fail.sh', '+version: 0.2.0'):
        assert expected in review, f'{expected!r} should be in the review'
    assert asked == ['Show full diff? [Y/n] ', 'Update sample 0.2.0? [y/N] '], asked
    assert done['version'] == '0.2.0' and not (ssh_instance.sample / 'fail').exists(), done
    with pytest.raises(packadmin.PackError) as caught:
        packadmin.update(config, 'sample', None, ask, said.append)
    assert 'name the tag or commit' in caught.value.problems[0]


@pytest.mark.parametrize('ref, message', [
    ('main', "'main' is a branch; use a tag or a commit"),
    ('v9.9.9', 'has no tag v9.9.9'),
])
def test_git_refusals(ssh_instance, pack_repo, ref, message):
    """Verify that a branch and a missing tag are refused before anything is fetched."""
    _, _, url = pack_repo
    shutil.rmtree(ssh_instance.sample)
    ssh_instance.lock({})
    with pytest.raises(packadmin.PackError) as caught:
        packadmin.install(load_config(ssh_instance.paths), f'{url}@{ref}#sample', lambda _: True, print)
    assert message in caught.value.problems[0], caught.value.problems


def test_git_commit_fallback(ssh_instance, pack_repo, monkeypatch):
    """Verify that a commit a server will not fetch by its id is fetched with the branches and tags, saying so."""
    work, bare, url = pack_repo
    (work / 'README.md').write_text('middle\n')
    git('commit', '-q', '-am', 'middle', cwd=work)
    first = git('rev-parse', 'HEAD', cwd=work)
    (work / 'README.md').write_text('changed\n')
    git('commit', '-q', '-am', 'later', cwd=work)
    git('push', '-q', str(bare), 'main', cwd=work)
    git('config', 'uploadpack.allowAnySHA1InWant', 'false', cwd=bare)
    git('config', 'uploadpack.allowReachableSHA1InWant', 'false', cwd=bare)
    monkeypatch.setenv('GIT_CONFIG_COUNT', '1')
    monkeypatch.setenv('GIT_CONFIG_KEY_0', 'protocol.version')
    monkeypatch.setenv('GIT_CONFIG_VALUE_0', '0')
    shutil.rmtree(ssh_instance.sample)
    ssh_instance.lock({})
    said = []
    done = packadmin.install(load_config(ssh_instance.paths), f'{url}@{first}#sample', lambda _: True, said.append)
    assert done['commit'] == first and done['notes'], done
    assert any('fetched its branches and tags' in line for line in said), said
    with pytest.raises(packadmin.PackError):
        packadmin.install(load_config(ssh_instance.paths), f'{url}@{"0" * 40}#sample', lambda _: True, said.append)


def test_parse_sources():
    """Verify that sources name a pack, git ones a tag or a full commit, over HTTPS or SSH only."""
    assert packadmin.parse_source('git@github.com:acme/p.git@v1#docker').repository == 'git@github.com:acme/p.git'
    assert packadmin.parse_source('https://x.example/p@' + 'a' * 40 + '#lxd').ref == 'a' * 40
    for bad, message in (('https://x.example/p#lxd', 'names no tag or commit'),
                         ('https://x.example/p@3f2a9c1e#lxd', 'is a shortened commit id; give all 40 characters'),
                         ('http://x.example/p@v1#lxd', 'only HTTPS and SSH URLs'),
                         ('./packs', 'name a pack with #<name>'), ('./packs#Bad', 'is not a pack name')):
        with pytest.raises(packadmin.PackError) as caught:
            packadmin.parse_source(bad)
        assert message in caught.value.problems[0], (bad, caught.value.problems)
    assert time.time() > 0


def test_cli_rotate_and_warn(ssh_instance, sshd, monkeypatch, capsys):
    """Verify rotate-key from the command line, for a target behind a jump host and the jump host, and its warning."""
    def answer_with_line(prompt):
        lines = [row for row in capsys.readouterr().out.splitlines() if 'ssh-ed25519' in row]
        sshd.allow(lines[-1])
        print(prompt)
        return 'y'
    monkeypatch.setattr('builtins.input', answer_with_line)
    argv = ['--config', str(ssh_instance.paths.config)]
    assert cli.main([*argv, 'target', 'rotate-key', 'far']) == 0
    assert cli.main([*argv, 'jump', 'rotate-key', 'hop']) == 0
    public = (ssh_instance.base / 'keys' / 'jump-hop_ed25519.pub').read_text().strip()
    sshd.clear()
    sshd.allow(f'restrict,port-forwarding {public}')
    assert cli.main([*argv, 'jump', 'test', 'hop']) == 0
    assert 'warning: the key for jump host hop can run commands there' in capsys.readouterr().out
