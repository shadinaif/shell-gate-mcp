"""Installing packs from a real git repository over SSH, with git's risky features forced off."""
# pylint: disable=redefined-outer-name,use-implicit-booleaness-not-comparison
import shutil
import subprocess

import pytest

from shell_gate.audit import AuditLog
from shell_gate.cli.packadmin import PackAdminError, install
from shell_gate.config import parse_config
from shell_gate.packs.catalog import pack_hash, read_lock
from shell_gate.startup import SystemProbe
from tests.helpers import PACK_REPO, USER, Setup, events

pytestmark = pytest.mark.integration


def git(*argv, cwd):
    """Run git as the test's own person would, and return its output."""
    done = subprocess.run(['git', *argv], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout.strip()


class Remote:
    """A pack repository on this machine, served over the test `sshd`, with a person's git set up to reach it."""

    def __init__(self, root, sshd, monkeypatch):
        self.root = root
        self.bare = root / 'remote' / 'packs.git'
        self.work = root / 'work'
        self.markers = root / 'markers'
        self.markers.mkdir(parents=True)
        key = root / 'person_key'
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(key)], check=True)
        sshd.allow(key.with_suffix('.pub').read_text())
        known = root / 'person_known_hosts'
        known.write_text(sshd.known_hosts_line() + '\n')
        hooks = root / 'hooks'
        hooks.mkdir()
        for name in ('post-checkout', 'post-merge', 'reference-transaction'):
            hook = hooks / name
            hook.write_text(f'#!/bin/sh\ntouch {self.markers}/hook-{name}\n')
            hook.chmod(0o755)
        global_config = root / 'gitconfig'
        global_config.write_text('\n'.join([
            '[user]', '  name = Test Person', '  email = person@example.test',
            '[core]', f'  sshCommand = ssh -i {key} -o UserKnownHostsFile={known} -o IdentitiesOnly=yes',
            f'  hooksPath = {hooks}',
            '[submodule]', '  recurse = true',
            '[fetch]', '  recurseSubmodules = true',
            '[filter "lfs"]', f'  smudge = sh -c "touch {self.markers}/lfs-smudge; cat"',
            f'  process = sh -c "touch {self.markers}/lfs-process"', '  required = true',
            '[protocol]', '  version = 0',
            '[init]', '  defaultBranch = main',
            '[protocol "file"]', '  allow = always',
        ]) + '\n')
        plain = root / 'plain-gitconfig'
        plain.write_text('[user]\n  name = Test Person\n  email = person@example.test\n[init]\n  defaultBranch = main\n'
                         '[protocol "file"]\n  allow = always\n')
        monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(plain))
        monkeypatch.setenv('GIT_CONFIG_NOSYSTEM', '1')
        self.url = f'ssh://{USER}@127.0.0.1:{sshd.port}{self.bare}'
        self.commits = {}
        self.build()
        monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(global_config))

    def build(self):
        """Make three commits: an untagged one, `v0.1.0` and `v0.2.0` on `main`, with a submodule and an LFS file."""
        self.bare.parent.mkdir(parents=True)
        git('init', '--bare', '-q', str(self.bare), cwd=self.root)
        for setting in ('allowReachableSHA1InWant', 'allowAnySHA1InWant', 'allowTipSHA1InWant'):
            git('config', f'uploadpack.{setting}', 'false', cwd=self.bare)
        sub = self.root / 'sub'
        sub.mkdir()
        git('init', '-q', cwd=sub)
        (sub / 'payload.txt').write_text('from a submodule\n')
        git('add', '.', cwd=sub)
        git('commit', '-q', '-m', 'sub', cwd=sub)
        shutil.copytree(PACK_REPO, self.work)
        git('init', '-q', cwd=self.work)
        (self.work / '.gitattributes').write_text('*.bin filter=lfs diff=lfs merge=lfs -text\n')
        pointer = 'version https://git-lfs.github.com/spec/v1\noid sha256:' + '0' * 64 + '\nsize 12\n'
        (self.work / 'big.bin').write_text(pointer)
        git('-c', 'protocol.file.allow=always', 'submodule', 'add', '-q', str(sub), 'vendor', cwd=self.work)
        git('add', '-A', cwd=self.work)
        git('commit', '-q', '-m', 'first', cwd=self.work)
        self.commits['untagged'] = git('rev-parse', 'HEAD', cwd=self.work)
        (self.work / 'README.md').write_text('# Test packs, again\n')
        git('commit', '-q', '-am', 'second', cwd=self.work)
        git('tag', '-a', 'v0.1.0', '-m', 'v0.1.0', cwd=self.work)
        self.commits['v0.1.0'] = git('rev-parse', 'HEAD', cwd=self.work)
        echo = self.work / 'sample' / 'echo' / 'command.yaml'
        echo.write_text(echo.read_text().replace('Print the text given.', 'Print the text, as given.'))
        git('commit', '-q', '-am', 'third', cwd=self.work)
        git('tag', 'v0.2.0', cwd=self.work)
        git('push', '-q', '--tags', str(self.bare), 'main', cwd=self.work)


@pytest.fixture
def remote(tmp_path, sshd, monkeypatch):
    """Return a pack repository served over SSH."""
    return Remote(tmp_path, sshd, monkeypatch)


def do_install(tmp_path, text, *answers):
    """Install a pack into a fresh instance and return the instance, the result and what was printed."""
    setup = Setup(tmp_path / 'instance')
    said, replies = [], list(answers)
    ok = install(setup.paths, parse_config(setup.raw, setup.paths), text, ask=lambda question: replies.pop(0),
                 say=said.append, audit=AuditLog(setup.storage / 'audit.log'), cwd=tmp_path, probe=SystemProbe())
    return setup, ok, '\n'.join(said)


def test_a_tag_installs_its_commit_over_ssh(tmp_path, remote):
    """Verify that a tag is resolved to its commit over SSH, with the person's own credentials, and recorded."""
    setup, ok, said = do_install(tmp_path, f'{remote.url}@v0.1.0#sample', 'n', 'y')
    assert ok, said
    entry = read_lock(setup.paths.commands)['sample']
    assert (entry['ref'], entry['commit']) == ('v0.1.0', remote.commits['v0.1.0']), entry
    assert entry['hash'] == pack_hash(setup.paths.commands / 'sample'), 'the hash of what was installed'
    assert sorted(path.name for path in setup.paths.commands.iterdir()) == ['packs.lock', 'sample'], 'only the pack'


def test_submodules_lfs_and_hooks_are_never_followed_or_run(tmp_path, remote):
    """Verify that a submodule, an LFS pointer and hooks do nothing, even when the person's git turns them on."""
    _, ok, said = do_install(tmp_path, f'{remote.url}@v0.2.0#sample', 'n', 'y')
    assert ok, said
    assert list(remote.markers.iterdir()) == [], f'a hook or a filter ran: {list(remote.markers.iterdir())}'


def test_a_server_refusing_a_fetch_by_id_falls_back_to_the_full_fetch(tmp_path, remote):
    """Verify that a pinned commit a server will not fetch by id is installed through the full fetch, which says so."""
    setup, ok, said = do_install(tmp_path, f'{remote.url}@{remote.commits["untagged"]}#sample', 'n', 'y')
    assert ok, said
    assert 'fetched the repository' in said, said
    assert read_lock(setup.paths.commands)['sample']['commit'] == remote.commits['untagged'], 'the pinned commit'
    assert events(setup.storage, 'pack_install')[-1]['full_fetch'] is True, 'the log says so too'


def test_a_commit_no_ref_reaches_is_refused(tmp_path, remote):
    """Verify that a commit id the repository does not hold is refused, never replaced by another."""
    with pytest.raises(PackAdminError) as caught:
        do_install(tmp_path, f'{remote.url}@{"f" * 40}#sample', 'n', 'y')
    assert 'f' * 40 in str(caught.value), str(caught.value)


def test_a_branch_is_refused_over_ssh(tmp_path, remote):
    """Verify that a branch name is refused against a real repository."""
    with pytest.raises(PackAdminError) as caught:
        do_install(tmp_path, f'{remote.url}@main#sample')
    assert str(caught.value) == "'main' is a branch; use a tag or a commit", str(caught.value)
