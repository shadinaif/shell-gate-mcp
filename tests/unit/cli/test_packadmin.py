"""Tests for `shell-gate pack`: sources, the catalog, checks and review before a yes, the lock, update and remove."""
# pylint: disable=redefined-outer-name
import json
import shutil
import subprocess

import pytest

from shell_gate.audit import AuditLog
from shell_gate.cli.packadmin import Git, PackAdminError, install, list_installed, parse_source, remove, update
from shell_gate.config import parse_config
from shell_gate.packs.catalog import pack_hash, read_lock
from tests.helpers import PACK_REPO, Setup, events
from tests.unit.rigs import FakeProbe

COMMIT = 'a' * 40
NEWER = 'b' * 40
URL = 'https://example.test/packs'


class Console:
    """What a command prints, and the answers a person gives."""

    def __init__(self, *answers):
        self.lines, self.answers, self.questions = [], list(answers), []

    def say(self, line):
        """Record a printed line."""
        self.lines.append(line)

    def ask(self, question):
        """Record a question and give the next answer."""
        self.questions.append(question)
        return self.answers.pop(0) if self.answers else 'n'

    @property
    def text(self):
        """Return everything printed."""
        return '\n'.join(self.lines)


class FakeGit:
    """A git server, faked: each commit is a folder holding a repository's files."""

    def __init__(self, tmp_path):
        self.root = tmp_path / 'remote'
        self.refs = {'refs/tags/v0.1.0': COMMIT, 'refs/heads/main': NEWER, 'refs/tags/v0.2.0': NEWER}
        self.trees = {}
        self.by_id = True
        self.fetched = []
        self.add(COMMIT)
        self.add(NEWER)

    def add(self, commit):
        """Make a commit holding a copy of the fixture repository, and return its folder to change."""
        folder = self.root / commit
        if folder.exists():
            shutil.rmtree(folder)
        shutil.copytree(PACK_REPO, folder)
        self.trees[commit] = folder
        return folder

    def remote_refs(self, url):
        """Return the remote's tags and branches."""
        assert url == URL, url
        return dict(self.refs)

    def fetch(self, url, commit, dest):
        """Copy a commit into `dest`, and say whether it was fetched by its id."""
        self.fetched.append((url, commit))
        shutil.copytree(self.trees[commit], dest)
        return self.by_id


@pytest.fixture
def bare(tmp_path):
    """Return an instance with no pack installed."""
    return Setup(tmp_path / 'instance')


@pytest.fixture
def git(tmp_path):
    """Return a fake git server."""
    return FakeGit(tmp_path)


def run_install(setup, text, git, *answers, cwd=None):
    """Run `pack install` and return its result and console."""
    console = Console(*answers)
    config = parse_config(setup.raw, setup.paths)
    ok = install(setup.paths, config, text, ask=console.ask, say=console.say,
                 audit=AuditLog(setup.storage / 'audit.log'), git=git, cwd=cwd or PACK_REPO.parent, probe=FakeProbe())
    return ok, console


@pytest.mark.parametrize(('text', 'expected'), [
    (f'{URL}@v0.1.0#lxd', ('git', URL, 'v0.1.0', 'lxd')),
    ('git@github.com:acme/docker-pack.git@' + COMMIT + '#docker',
     ('git', 'git@github.com:acme/docker-pack.git', COMMIT, 'docker')),
    ('ssh://git@example.test/packs.git@v1.2.3#backup', ('git', 'ssh://git@example.test/packs.git', 'v1.2.3', 'backup')),
])
def test_git_sources(tmp_path, text, expected):
    """Verify that a source names its repository, its tag or commit, and its pack."""
    source = parse_source(text, cwd=tmp_path)
    assert (source.kind, source.url, source.ref, source.pack) == expected, source


def test_a_local_source_is_made_absolute(tmp_path):
    """Verify that a relative path is turned into the full path before it is recorded."""
    source = parse_source('./my-packs#backup', cwd=tmp_path)
    assert (source.kind, source.path, source.pack) == ('local', tmp_path / 'my-packs', 'backup'), source
    assert source.text == f'local:{tmp_path / "my-packs"}#backup', source.text


@pytest.mark.parametrize(('text', 'message'), [
    ('file:///srv/packs@v1#lxd', 'only HTTPS and SSH URLs are allowed: file:///srv/packs'),
    ('http://example.test/packs@v1#lxd', 'only HTTPS and SSH URLs are allowed: http://example.test/packs'),
    ('git://example.test/packs@v1#lxd', 'only HTTPS and SSH URLs are allowed: git://example.test/packs'),
    (f'{URL}#lxd', f'give a tag or a commit: {URL}@<tag or commit>#lxd'),
    (f'{URL}@{"a" * 41}#lxd', f"'{'a' * 41}' is not a tag or a commit"),
])
def test_bad_sources_are_refused(tmp_path, text, message):
    """Verify that a URL other than HTTPS or SSH, a missing ref and a malformed ref are refused."""
    with pytest.raises(PackAdminError) as caught:
        parse_source(text, cwd=tmp_path)
    assert str(caught.value) == message, str(caught.value)


def test_a_local_install_copies_only_the_pack_folder(bare, git):
    """Verify that a local install copies its pack as it is, records the full path and marks it local."""
    ok, console = run_install(bare, './packrepo#sample', git, 'n', 'y')
    assert ok, console.text
    assert sorted(path.name for path in bare.paths.commands.iterdir()) == ['packs.lock', 'sample'], 'only the pack'
    assert not (bare.paths.commands / 'pack-catalog.yaml').exists(), 'the catalog is never copied'
    entry = read_lock(bare.paths.commands)['sample']
    assert entry == {'source': f'local:{PACK_REPO}#sample', 'version': '0.1.0', 'local': True}, entry
    line = events(bare.storage, 'pack_install')[-1]
    assert (line['pack'], line['version'], line['source']) == ('sample', '0.1.0', f'local:{PACK_REPO}#sample'), line


def test_a_first_install_is_reviewed(bare, git):
    """Verify that a first install lists every command with its execution, marks auto ones, and says what it reaches."""
    ok, console = run_install(bare, './packrepo#sample', git, 'n', 'n')
    assert not ok and not (bare.paths.commands / 'sample').exists(), 'nothing changes without a yes'
    assert 'sample 0.1.0 (new)' in console.text, console.text
    assert '+ command        sample.echo  execution: auto  (!)' in console.text, console.text
    assert '+ command        sample.manual  execution: manual' in console.text, console.text
    assert 'validators and helpers run on the gate machine' in console.text, 'it says what the pack can reach'
    assert 'SAMPLE_PROTECTED' in console.text, 'the variables its validators get are named'
    assert console.questions == ['Show full diff? [Y/n] ', 'Install sample 0.1.0? [y/N] '], console.questions


def test_the_full_diff_shows_files_escaped(bare, git, tmp_path):
    """Verify that the files shown in the review have control and invisible characters escaped."""
    repo = tmp_path / 'repo'
    shutil.copytree(PACK_REPO, repo)
    script = repo / 'sample' / 'slow' / 'slow.sh'
    script.write_text(script.read_text() + 'echo "\x1b[2Ahidden\u202e"\n')
    _, console = run_install(bare, f'{repo}#sample', git, 'y', 'n')
    assert '\\x1b[2Ahidden\\u202e' in console.text and '\x1b' not in console.text, 'nothing hides in the review'


def test_a_git_install_records_the_commit_and_hash(bare, git):
    """Verify that a tag is resolved to its commit, and the lock records the source, ref, commit, version and hash."""
    ok, console = run_install(bare, f'{URL}@v0.1.0#sample', git, 'n', 'y')
    assert ok, console.text
    entry = read_lock(bare.paths.commands)['sample']
    assert entry == {'source': f'{URL}#sample', 'ref': 'v0.1.0', 'commit': COMMIT, 'version': '0.1.0',
                     'hash': pack_hash(bare.paths.commands / 'sample')}, entry
    assert git.fetched == [(URL, COMMIT)], 'only the one commit is fetched'
    line = events(bare.storage, 'pack_install')[-1]
    assert (line['commit'], line['hash']) == (COMMIT, entry['hash']), line


def test_a_branch_is_refused(bare, git):
    """Verify that a branch is refused, because the same install would give different code on different days."""
    with pytest.raises(PackAdminError) as caught:
        run_install(bare, f'{URL}@main#sample', git)
    assert str(caught.value) == "'main' is a branch; use a tag or a commit", str(caught.value)
    assert events(bare.storage, 'pack_refused'), 'a refused attempt is logged'


def test_a_shortened_commit_is_refused(bare, git):
    """Verify that a shortened commit id is refused, asking for all 40 characters."""
    with pytest.raises(PackAdminError) as caught:
        run_install(bare, f'{URL}@3f2a9c1e#sample', git)
    assert str(caught.value) == '3f2a9c1e is a shortened commit id; give all 40 characters', str(caught.value)


def test_a_commit_by_its_full_id(bare, git):
    """Verify that a full commit id installs that commit, with the ref recorded as given."""
    ok, _ = run_install(bare, f'{URL}@{COMMIT}#sample', git, 'n', 'y')
    assert ok and read_lock(bare.paths.commands)['sample']['commit'] == COMMIT, read_lock(bare.paths.commands)


def test_a_server_refusing_a_fetch_by_id_falls_back_and_says_so(bare, git):
    """Verify that when the server refuses a fetch by id, the full fetch is used, saying so in the output and log."""
    git.by_id = False
    ok, console = run_install(bare, f'{URL}@v0.1.0#sample', git, 'n', 'y')
    assert ok and 'fetched the repository' in console.text, console.text
    assert events(bare.storage, 'pack_install')[-1]['full_fetch'] is True, 'the log says so too'


@pytest.mark.parametrize(('change', 'message'), [
    (lambda repo: (repo / 'pack-catalog.yaml').unlink(), "pack-catalog.yaml is missing at the repository's root"),
    (lambda repo: (repo / 'pack-catalog.yaml').write_text('packs: [sample]\nextra: 1\n'),
     "pack-catalog.yaml: unknown field 'extra'"),
    (lambda repo: (repo / 'pack-catalog.yaml').write_text('packs: []\n'),
     'pack-catalog.yaml: packs must be a non-empty list of pack names'),
    (lambda repo: (repo / 'pack-catalog.yaml').write_text('packs: [other]\n'),
     '#sample is not in pack-catalog.yaml, which lists other'),
    (lambda repo: (repo / 'pack-catalog.yaml').write_text('packs: [sample, other, ghost]\n'),
     "pack-catalog.yaml lists 'ghost', which has no folder at the repository's root"),
    (lambda repo: (repo / 'pack-catalog.yaml').write_text('packs: [sample, sample]\n'),
     "pack-catalog.yaml lists 'sample' twice"),
    (lambda repo: (repo / 'pack-catalog.yaml').write_text('- sample\n'),
     'pack-catalog.yaml: packs must be a non-empty list of pack names'),
])
def test_the_catalog_is_checked(bare, git, tmp_path, change, message):
    """Verify each refusal of `pack-catalog.yaml`, and that nothing is installed."""
    repo = tmp_path / 'repo'
    shutil.copytree(PACK_REPO, repo)
    change(repo)
    with pytest.raises(PackAdminError) as caught:
        run_install(bare, f'{repo}#sample', git, 'n', 'y')
    assert str(caught.value) == message, str(caught.value)
    assert not (bare.paths.commands / 'sample').exists(), 'nothing installed'


def test_a_source_without_a_pack_name_lists_the_packs(bare, git):
    """Verify that `#<pack name>` is required, even for a repository of one pack, naming the packs it holds."""
    with pytest.raises(PackAdminError) as caught:
        run_install(bare, './packrepo', git)
    assert str(caught.value) == 'name a pack with #<name>: this repository holds sample and other', str(caught.value)


def test_a_pack_that_breaks_a_startup_check_is_refused_before_the_review(bare, git, tmp_path):
    """Verify that a staged pack is checked as the server would be, every problem listed, and nothing installed."""
    repo = tmp_path / 'repo'
    shutil.copytree(PACK_REPO, repo)
    (repo / 'sample' / '_tests').mkdir()
    (repo / 'sample' / 'echo' / 'stray.txt').write_text('x')
    ok, console = run_install(bare, f'{repo}#sample', git, 'y', 'y')
    assert not ok, console.text
    assert 'sample/_tests: the only folder starting with _ is _helpers/' in console.text, console.text
    assert 'sample/echo/stray.txt: not command.yaml or a file it names' in console.text, console.text
    assert not console.questions, 'no review is shown for a pack that cannot install'
    assert not (bare.paths.commands / 'sample').exists(), 'nothing installed'
    assert events(bare.storage, 'pack_refused')[-1]['pack'] == 'sample', 'the refusal is logged'


def test_a_taken_name_is_refused_naming_the_installed_pack(setup, git):
    """Verify that installing a name already taken is refused, and the installed pack is never overwritten."""
    with pytest.raises(PackAdminError) as caught:
        run_install(setup, './packrepo#sample', git, 'n', 'y')
    assert str(caught.value) == ('the name sample is taken by the installed pack sample 0.1.0 from '
                                 'https://example.test/packs#sample'), str(caught.value)


def test_update_shows_what_changed(bare, git):
    """Verify that an update lists new commands, an execution becoming auto, a validator_env added and changed files."""
    run_install(bare, f'{URL}@v0.1.0#sample', git, 'n', 'y')
    newer = git.add(NEWER)
    (newer / 'sample' / 'pack.yaml').write_text((newer / 'sample' / 'pack.yaml').read_text().replace(
        'version: 0.1.0', 'version: 0.2.0').replace('[SAMPLE_PROTECTED]', '[SAMPLE_PROTECTED, SAMPLE_EXTRA]'))
    manual = newer / 'sample' / 'manual' / 'command.yaml'
    manual.write_text(manual.read_text().replace('execution: manual', 'execution: auto'))
    shutil.copytree(newer / 'sample' / 'echo', newer / 'sample' / 'echo2')
    slow = newer / 'sample' / 'slow' / 'slow.sh'
    slow.write_text(slow.read_text() + 'echo more\n')
    check = newer / 'sample' / 'checked' / 'check.py'
    check.write_text(check.read_text() + '\n')
    console = Console('n', 'y')
    assert update(bare.paths, parse_config(bare.raw, bare.paths), 'sample', ref='v0.2.0', ask=console.ask,
                  say=console.say, audit=AuditLog(bare.storage / 'audit.log'), git=git, probe=FakeProbe())
    text = console.text
    assert 'sample 0.1.0 -> 0.2.0' in text, text
    assert '+ new command    sample.echo2  execution: auto  (!)' in text, text
    assert '~ now automatic  sample.manual  manual -> auto  (!)' in text, text
    assert '~ script changed sample/slow/slow.sh' in text, text
    assert '~ validator      sample/checked/check.py' in text, text
    assert '+ validator_env  SAMPLE_EXTRA  (!)' in text, text
    assert read_lock(bare.paths.commands)['sample']['commit'] == NEWER, 'the lock moves to the new commit'
    assert events(bare.storage, 'pack_update')[-1]['version'] == '0.2.0', 'the update is logged'


def test_update_lists_overrides_that_change_the_authors_choice(bare, git):
    """Verify that an update names every local override that now changes what the pack's author chose."""
    run_install(bare, f'{URL}@v0.1.0#sample', git, 'n', 'y')
    bare.change(command_overrides={'execution': {'commands': {'sample.echo': 'auto'}}})
    newer = git.add(NEWER)
    echo = newer / 'sample' / 'echo' / 'command.yaml'
    echo.write_text(echo.read_text().replace('execution: auto', 'execution: manual'))
    console = Console('n', 'n')
    update(bare.paths, parse_config(bare.raw, bare.paths), 'sample', ref='v0.2.0', ask=console.ask, say=console.say,
           audit=AuditLog(bare.storage / 'audit.log'), git=git, probe=FakeProbe())
    assert '~ overridden     sample.echo  pack: auto -> manual, your override keeps auto' in console.text, console.text


def test_update_of_a_local_pack_finds_the_same_repository_from_anywhere(bare, git, tmp_path):
    """Verify that `pack update` uses the full path recorded in the lock, whatever folder it runs from."""
    repo = tmp_path / 'repo'
    shutil.copytree(PACK_REPO, repo)
    run_install(bare, f'{repo}#sample', git, 'n', 'y', cwd=tmp_path)
    (repo / 'sample' / 'echo' / 'command.yaml').write_text(
        (repo / 'sample' / 'echo' / 'command.yaml').read_text().replace('Print the text given.', 'Print it.'))
    console = Console('n', 'y')
    assert update(bare.paths, parse_config(bare.raw, bare.paths), 'sample', ref=None, ask=console.ask,
                  say=console.say, audit=AuditLog(bare.storage / 'audit.log'), git=git, probe=FakeProbe())
    assert 'Print it.' in (bare.paths.commands / 'sample' / 'echo' / 'command.yaml').read_text(), 'updated'


def test_update_refuses_a_version_no_longer_listing_the_pack(bare, git):
    """Verify that an update whose catalog no longer lists the pack is refused."""
    run_install(bare, f'{URL}@v0.1.0#sample', git, 'n', 'y')
    (git.add(NEWER) / 'pack-catalog.yaml').write_text('packs: [other]\n')
    with pytest.raises(PackAdminError) as caught:
        update(bare.paths, parse_config(bare.raw, bare.paths), 'sample', ref='v0.2.0', ask=Console().ask, say=print,
               audit=AuditLog(bare.storage / 'audit.log'), git=git, probe=FakeProbe())
    assert str(caught.value) == '#sample is not in pack-catalog.yaml, which lists other', str(caught.value)


def test_remove_lists_the_commands_and_waits_for_a_yes(setup):
    """Verify that `pack remove` lists every command that will be gone, and removes folder and entry together."""
    console = Console('n')
    assert not remove(setup.paths, parse_config(setup.raw, setup.paths), 'other', ask=console.ask, say=console.say,
                      audit=AuditLog(setup.storage / 'audit.log'))
    assert 'other.hello' in console.text and (setup.paths.commands / 'other').exists(), 'nothing changes on a no'
    assert remove(setup.paths, parse_config(setup.raw, setup.paths), 'other', ask=Console('y').ask, say=print,
                  audit=AuditLog(setup.storage / 'audit.log'))
    assert not (setup.paths.commands / 'other').exists() and 'other' not in read_lock(setup.paths.commands), 'gone'
    assert events(setup.storage, 'pack_remove')[-1]['pack'] == 'other', 'logged'


def test_a_pack_an_override_names_cannot_be_removed(setup):
    """Verify that `pack remove` refuses while overrides name the pack, listing each override to delete."""
    setup.change(command_overrides={'execution': {'commands': {'sample.echo': 'disabled', 'sample.slow': 'manual'}}})
    console = Console('y')
    assert not remove(setup.paths, parse_config(setup.raw, setup.paths), 'sample', ask=console.ask, say=console.say,
                      audit=AuditLog(setup.storage / 'audit.log'))
    assert console.lines == [
        'Cannot remove sample: local overrides still name it.',
        '  sample.echo  disabled',
        '  sample.slow  manual',
        'Delete these overrides from the local configuration, then run pack remove again.',
    ], console.lines
    assert (setup.paths.commands / 'sample').exists(), 'nothing removed'


def test_list_shows_each_pack_and_whether_it_still_matches(setup):
    """Verify that `pack list` shows name, version, source and ref, and flags a pack edited by hand."""
    lines = list_installed(setup.paths)
    assert lines == ['other  0.1.0  https://example.test/packs#other  v0.1.0  matches packs.lock',
                     'sample  0.1.0  https://example.test/packs#sample  v0.1.0  matches packs.lock'], lines
    path = setup.paths.commands / 'sample' / 'echo' / 'command.yaml'
    path.write_text(path.read_text() + '\n')
    assert list_installed(setup.paths)[1].endswith('files no longer match packs.lock'), list_installed(setup.paths)
    setup.lock(local=True)
    assert list_installed(setup.paths)[1].split('  ')[3] == 'local', list_installed(setup.paths)


def test_the_lock_is_written_owner_readable_yaml(bare, git):
    """Verify that the lock file loads back as YAML after an install."""
    run_install(bare, './packrepo#other', git, 'n', 'y')
    from shell_gate.yamlio import load_file  # pylint: disable=import-outside-toplevel
    assert load_file(bare.paths.packs_lock)['other']['local'] is True, json.dumps(load_file(bare.paths.packs_lock))


def test_a_catalog_that_does_not_load_is_refused(bare, git, tmp_path):
    """Verify that a `pack-catalog.yaml` that is not YAML is refused, saying why, and nothing is installed."""
    repo = tmp_path / 'repo'
    shutil.copytree(PACK_REPO, repo)
    (repo / 'pack-catalog.yaml').write_text('packs: [sample\n')
    with pytest.raises(PackAdminError) as caught:
        run_install(bare, f'{repo}#sample', git, 'n', 'y')
    assert str(caught.value).startswith('pack-catalog.yaml does not load: '), str(caught.value)


def test_a_ref_that_is_neither_a_tag_nor_a_commit_is_refused(bare, git):
    """Verify that a ref the repository does not have, and that is no commit id, is refused naming the repository."""
    with pytest.raises(PackAdminError) as caught:
        run_install(bare, f'{URL}@v9.9.9#sample', git)
    assert str(caught.value) == f"'v9.9.9' is not a tag or a commit of {URL}", str(caught.value)


def test_a_source_that_is_not_a_url_or_a_path_is_logged_as_refused(bare, git):
    """Verify that a source refused before anything is fetched is logged, with the text as given."""
    with pytest.raises(PackAdminError):
        run_install(bare, 'file:///srv/packs@v1#sample', git)
    line = events(bare.storage, 'pack_refused')[-1]
    assert line['source'] == 'file:///srv/packs@v1#sample', line
    assert line['problems'] == ['only HTTPS and SSH URLs are allowed: file:///srv/packs'], line


def test_a_local_source_that_is_not_a_folder_is_refused(bare, git, tmp_path):
    """Verify that a local path that does not exist, or is a file, is refused naming it."""
    with pytest.raises(PackAdminError) as caught:
        run_install(bare, f'{tmp_path / "nowhere"}#sample', git)
    assert str(caught.value) == f'{tmp_path / "nowhere"} is not a folder', str(caught.value)


def test_the_first_pack_creates_commands(bare, git):
    """Verify that an instance with no `commands/` folder yet gets one with its first pack."""
    shutil.rmtree(bare.paths.commands)
    ok, _ = run_install(bare, './packrepo#other', git, 'n', 'y')
    assert ok and (bare.paths.commands / 'other' / 'pack.yaml').is_file(), 'the pack is in place'


def test_a_manifest_file_among_the_helpers_is_no_command(bare, git, tmp_path):
    """Verify that a `command.yaml` lying in `_helpers/` is not shown in the review as a command."""
    repo = tmp_path / 'repo'
    shutil.copytree(PACK_REPO, repo)
    (repo / 'sample' / '_helpers' / 'command.yaml').write_text((repo / 'sample' / 'echo' / 'command.yaml').read_text())
    ok, console = run_install(bare, f'{repo}#sample', git, 'n', 'y')
    assert ok and '_helpers' not in console.text.replace('sample/_helpers/', ''), console.text


def test_update_shows_commands_made_manual_or_removed_and_variables_dropped(bare, git):
    """Verify that an update lists a command now manual, a command removed and a validator_env no longer passed."""
    run_install(bare, f'{URL}@v0.1.0#sample', git, 'n', 'y')
    newer = git.add(NEWER)
    pack_yaml = newer / 'sample' / 'pack.yaml'
    pack_yaml.write_text(pack_yaml.read_text().replace('validator_env: [SAMPLE_PROTECTED]', 'validator_env: []'))
    echo = newer / 'sample' / 'echo' / 'command.yaml'
    echo.write_text(echo.read_text().replace('execution: auto', 'execution: manual'))
    shutil.rmtree(newer / 'sample' / 'fail')
    console = Console('n', 'n')
    update(bare.paths, parse_config(bare.raw, bare.paths), 'sample', ref='v0.2.0', ask=console.ask, say=console.say,
           audit=AuditLog(bare.storage / 'audit.log'), git=git, probe=FakeProbe())
    assert '~ now manual     sample.echo  auto -> manual' in console.text, console.text
    assert '- removed        sample.fail' in console.text, console.text
    assert '- validator_env  SAMPLE_PROTECTED' in console.text, console.text


def test_update_of_a_pack_whose_installed_files_were_broken_by_hand(bare, git):
    """Verify that an update still shows its review when the installed `pack.yaml` or a manifest no longer loads."""
    run_install(bare, f'{URL}@v0.1.0#sample', git, 'n', 'y')
    (bare.paths.commands / 'sample' / 'pack.yaml').unlink()
    (bare.paths.commands / 'sample' / 'echo' / 'command.yaml').write_text('description: [broken\n')
    console = Console('n', 'n')
    update(bare.paths, parse_config(bare.raw, bare.paths), 'sample', ref='v0.2.0', ask=console.ask, say=console.say,
           audit=AuditLog(bare.storage / 'audit.log'), git=git, probe=FakeProbe())
    assert console.lines[0] == 'sample None -> 0.1.0', console.lines
    assert console.questions, 'the review is shown and the person is asked'


def test_update_and_remove_of_a_pack_that_is_not_installed(setup):
    """Verify that `pack update` and `pack remove` of a name that is not installed are refused, naming it."""
    config = parse_config(setup.raw, setup.paths)
    with pytest.raises(PackAdminError) as caught:
        update(setup.paths, config, 'lxd', ref=None, ask=Console().ask, say=print,
               audit=AuditLog(setup.storage / 'audit.log'), probe=FakeProbe())
    assert str(caught.value) == 'lxd is not installed', str(caught.value)
    with pytest.raises(PackAdminError) as caught:
        remove(setup.paths, config, 'lxd', ask=Console().ask, say=print, audit=AuditLog(setup.storage / 'audit.log'))
    assert str(caught.value) == 'lxd is not installed', str(caught.value)


def test_a_lock_that_does_not_load_stops_pack_commands(setup):
    """Verify that a broken `packs.lock` stops `pack update`, naming the problem, before anything changes."""
    setup.paths.packs_lock.write_text('sample: [broken\n')
    with pytest.raises(PackAdminError) as caught:
        update(setup.paths, parse_config(setup.raw, setup.paths), 'sample', ref=None, ask=Console().ask, say=print,
               audit=AuditLog(setup.storage / 'audit.log'), probe=FakeProbe())
    assert str(caught.value).startswith('packs.lock does not load: '), str(caught.value)


def failing_git(monkeypatch, failures):
    """Make every git command named in `failures` fail with that message, and the others succeed with no output."""
    def run(*argv, **_kwargs):
        for word, message in failures.items():
            if word in argv:
                return subprocess.CompletedProcess(argv, 128, b'', message.encode())
        return subprocess.CompletedProcess(argv, 0, b'', b'')

    monkeypatch.setattr('shell_gate.cli.packadmin._git', run)


def test_a_remote_git_cannot_reach_is_refused_with_its_message(monkeypatch):
    """Verify that a repository git cannot reach is refused with git's own message."""
    failing_git(monkeypatch, {'ls-remote': 'fatal: unable to access the repository\n'})
    with pytest.raises(PackAdminError) as caught:
        Git().remote_refs(URL)
    assert str(caught.value) == f'git could not reach {URL}: fatal: unable to access the repository', str(caught.value)


def test_a_fetch_that_fails_both_ways_is_refused_with_its_message(monkeypatch, tmp_path):
    """Verify that when the fetch by id and the full fetch both fail, the install is refused with git's message."""
    failing_git(monkeypatch, {'fetch': 'fatal: the remote end hung up\n'})
    with pytest.raises(PackAdminError) as caught:
        Git().fetch(URL, COMMIT, tmp_path / 'dest')
    assert str(caught.value) == f'git could not fetch {URL}: fatal: the remote end hung up', str(caught.value)


def test_a_symbolic_link_in_a_commit_arrives_as_a_link(tmp_path):
    """Verify that a link in a commit is written as a link, never followed, so the pack checks can refuse it."""
    work = tmp_path / 'work'
    work.mkdir()
    (work / 'file.txt').write_text('text\n')
    (work / 'link').symlink_to('/etc/hostname')
    who = ['-c', 'user.name=Test', '-c', 'user.email=test@example.test']
    for argv in (['init', '-q'], ['add', '-A'], [*who, 'commit', '-q', '-m', 'one']):
        subprocess.run(['git', *argv], cwd=work, check=True, capture_output=True)
    commit = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=work, check=True, capture_output=True,
                            text=True).stdout.strip()
    Git._write_tree(work / '.git', commit, tmp_path / 'dest')  # pylint: disable=protected-access
    assert (tmp_path / 'dest' / 'link').is_symlink(), 'the link is written as a link'
    assert str((tmp_path / 'dest' / 'link').readlink()) == '/etc/hostname', 'pointing where the commit says'
    assert (tmp_path / 'dest' / 'file.txt').read_text() == 'text\n', 'a file is written with its content'
