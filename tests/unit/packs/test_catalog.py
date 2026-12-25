"""Tests for the packs in `commands/`: the startup checks, one broken pack per check, the lock and runtime lookups."""
import json
import os
import shutil

import pytest

from shell_gate.packs.catalog import find_command, list_packs, pack_commands, pack_hash, read_lock, tree_problems
from tests.helpers import write_private


def check(setup, relock=True, max_args_kb=64):
    """Re-lock the packs, so a change is checked on its own, and return every startup problem found."""
    if relock:
        setup.lock()
    return tree_problems(setup.paths.commands, max_args_kb=max_args_kb)


def edit_yaml(path, change):
    """Load a YAML file written as the fixtures write it, change it, and write it back as JSON."""
    from shell_gate.yamlio import loads  # pylint: disable=import-outside-toplevel
    data = loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))


def test_the_sample_packs_pass_every_check(setup):
    """Verify that the fixture packs, which use every feature once, have no problem."""
    assert check(setup, relock=False) == [], 'the sample packs must pass every startup check'


def cmd_dir(setup, name='echo'):
    """Return a command folder of the sample pack."""
    return setup.paths.commands / 'sample' / name


UNGUARDED = 'def is_protected(name):\n    return False\n'

BROKEN = {
    'a folder name breaking the name rules': (
        lambda s: shutil.copytree(cmd_dir(s), cmd_dir(s, 'Bad_Name')),
        "sample/Bad_Name: 'Bad_Name' must start with a lowercase letter, "
        'then hold only lowercase letters, digits and hyphens',
    ),
    'a folder that is both a command and a group': (
        lambda s: shutil.copytree(cmd_dir(s, 'manual'), cmd_dir(s) / 'sub'),
        'sample/echo: a folder is either a command or a group, never both',
    ),
    'a symbolic link': (
        lambda s: os.symlink('/etc/hostname', cmd_dir(s) / 'link'),
        'sample/echo/link: a symbolic link; commands/ holds only folders and regular files',
    ),
    'a pipe': (
        lambda s: os.mkfifo(cmd_dir(s) / 'pipe'),
        'sample/echo/pipe: a pipe; commands/ holds only folders and regular files',
    ),
    'a file with two hard links': (
        lambda s: os.link(cmd_dir(s) / 'command.yaml', s.root / 'elsewhere.yaml'),
        'sample/echo/command.yaml: has 2 hard links; a file in commands/ has exactly one',
    ),
    'a __pycache__ folder': (
        lambda s: (s.paths.commands / 'sample' / '_helpers' / '__pycache__').mkdir(),
        'sample/_helpers/__pycache__: compiled Python is refused; validators run with python -B',
    ),
    'a .pyc file': (
        lambda s: (s.paths.commands / 'sample' / '_helpers' / 'names.cpython-312.pyc').write_bytes(b'\x00'),
        'sample/_helpers/names.cpython-312.pyc: compiled Python is refused; validators run with python -B',
    ),
    'a _tests folder': (
        lambda s: (s.paths.commands / 'sample' / '_tests').mkdir(),
        'sample/_tests: the only folder starting with _ is _helpers/',
    ),
    'a _helpers folder inside a group': (
        lambda s: (s.paths.commands / 'sample' / 'group' / '_helpers').mkdir(),
        'sample/group/_helpers: _helpers/ sits only at the root of a namespace',
    ),
    'an empty folder': (
        lambda s: (s.paths.commands / 'sample' / 'empty').mkdir(),
        'sample/empty: holds no command.yaml and no folder',
    ),
    'a file in a group folder': (
        lambda s: (s.paths.commands / 'sample' / 'group' / 'notes.txt').write_text('x'),
        'sample/group/notes.txt: a group folder holds only folders',
    ),
    'a command.yaml that does not load': (
        lambda s: (cmd_dir(s) / 'command.yaml').write_text('description: [broken\n'),
        None,
    ),
    'a description longer than 120 characters': (
        lambda s: edit_yaml(cmd_dir(s) / 'command.yaml', lambda d: d.update(description='x' * 121)),
        'sample.echo: description must be one line of at most 120 characters',
    ),
    'a description of two lines': (
        lambda s: edit_yaml(cmd_dir(s) / 'command.yaml', lambda d: d.update(description='one\ntwo')),
        'sample.echo: description must be one line of at most 120 characters',
    ),
    'a schema without additionalProperties: false': (
        lambda s: edit_yaml(cmd_dir(s) / 'command.yaml', lambda d: d['args'].pop('additionalProperties')),
        'sample.echo: args sets no additionalProperties: false',
    ),
    'a schema with patternProperties': (
        lambda s: edit_yaml(cmd_dir(s) / 'command.yaml', lambda d: d['args'].update(
            patternProperties={'^x': {'type': 'string'}})),
        'sample.echo: args uses patternProperties, which accepts keys the schema never lists',
    ),
    'an execution that is not manual or auto': (
        lambda s: edit_yaml(cmd_dir(s) / 'command.yaml', lambda d: d.update(execution='disabled')),
        'sample.echo: execution must be manual or auto',
    ),
    'a timeout_s of 0': (
        lambda s: edit_yaml(cmd_dir(s, 'slow') / 'command.yaml', lambda d: d.update(timeout_s=0)),
        'sample.slow: timeout_s must be a whole number of at least 1',
    ),
    'a max_args_kb of 0': (
        lambda s: edit_yaml(cmd_dir(s) / 'command.yaml', lambda d: d.update(max_args_kb=0)),
        'sample.echo: max_args_kb must be a whole number of at least 1',
    ),
    'a max_args_kb above the instance limit': (
        lambda s: edit_yaml(cmd_dir(s) / 'command.yaml', lambda d: d.update(max_args_kb=128)),
        'sample.echo: max_args_kb is 128, above limits.max_args_kb 64',
    ),
    'both exec and script': (
        lambda s: edit_yaml(cmd_dir(s, 'slow') / 'command.yaml', lambda d: d.update({'exec': ['true']})),
        'sample.slow: needs exactly one of exec and script',
    ),
    'neither exec nor script': (
        lambda s: edit_yaml(cmd_dir(s) / 'command.yaml', lambda d: d.pop('exec')),
        'sample.echo: needs exactly one of exec and script',
    ),
    'a placeholder filling part of an element': (
        lambda s: edit_yaml(cmd_dir(s) / 'command.yaml', lambda d: d.update({'exec': ['echo', '{text}.bak']})),
        "sample.echo: exec placeholder '{text}.bak' must fill a whole element",
    ),
    'a placeholder naming no argument': (
        lambda s: edit_yaml(cmd_dir(s) / 'command.yaml', lambda d: d.update({'exec': ['echo', '{nope}']})),
        "sample.echo: exec placeholder '{nope}' names no argument the schema defines",
    ),
    'a placeholder naming an optional argument': (
        lambda s: edit_yaml(cmd_dir(s) / 'command.yaml', lambda d: d['args'].update(required=[])),
        "sample.echo: exec placeholder '{text}' names an optional argument; a placeholder needs a required one",
    ),
    'a placeholder naming an array': (
        lambda s: (
            (cmd_dir(s, 'items') / 'items.sh').unlink(),
            edit_yaml(cmd_dir(s, 'items') / 'command.yaml', lambda d: (d.pop('script'), d.update(
                {'exec': ['echo', '{items}']}))),
        ),
        "sample.items: exec placeholder '{items}' names argument 'items' of type array; "
        'a placeholder takes a string, an integer or a boolean',
    ),
    'a validator that does not exist': (
        lambda s: (cmd_dir(s, 'checked') / 'check.py').unlink(),
        'sample.checked: check.py named in command.yaml does not exist',
    ),
    'a script that does not exist': (
        lambda s: (cmd_dir(s, 'slow') / 'slow.sh').unlink(),
        'sample.slow: slow.sh named in command.yaml does not exist',
    ),
    'a script path outside the folder': (
        lambda s: edit_yaml(cmd_dir(s, 'slow') / 'command.yaml', lambda d: d.update(script='../echo/slow.sh')),
        "sample.slow: script '../echo/slow.sh' must be a plain file name inside the command's own folder",
    ),
    'a stray file in a command folder': (
        lambda s: (cmd_dir(s) / 'validate_args.py').write_text(''),
        'sample/echo/validate_args.py: not command.yaml or a file it names',
    ),
    'an unknown field in command.yaml': (
        lambda s: edit_yaml(cmd_dir(s) / 'command.yaml', lambda d: d.update(response='immediate')),
        "sample.echo: unknown field 'response' in command.yaml",
    ),
    'a missing description': (
        lambda s: edit_yaml(cmd_dir(s) / 'command.yaml', lambda d: d.pop('description')),
        'sample.echo: command.yaml needs description',
    ),
    'an argument name that is no variable name': (
        lambda s: edit_yaml(cmd_dir(s, 'env') / 'command.yaml', lambda d: d['args']['properties'].update(
            {'Note': {'type': 'string'}})),
        "sample.env: argument name 'Note' must match ^[a-z][a-z0-9_]*$",
    ),
    'a non-empty _helpers/__init__.py': (
        lambda s: (s.paths.commands / 'sample' / '_helpers' / '__init__.py').write_text('# a comment\n'),
        'sample/_helpers/__init__.py must be empty',
    ),
    'a helper without its guard': (
        lambda s: (s.paths.commands / 'sample' / '_helpers' / 'names.py').write_text(UNGUARDED),
        'sample/_helpers/names.py does not declare USED_BY = UsedBy(__file__)',
    ),
    'a helper without its usage list': (
        lambda s: (s.paths.commands / 'sample' / '_helpers' / 'names.yaml').unlink(),
        'sample/_helpers/names.py has no usage list names.yaml',
    ),
    'a usage list naming a command that does not exist': (
        lambda s: (s.paths.commands / 'sample' / '_helpers' / 'names.yaml').write_text('[sample.checked, sample.nope]'),
        "sample/_helpers/names.yaml lists 'sample.nope', which is not a command in sample",
    ),
    "a usage list naming another namespace's command": (
        lambda s: (s.paths.commands / 'sample' / '_helpers' / 'names.yaml').write_text('[sample.checked, other.hello]'),
        "sample/_helpers/names.yaml lists 'other.hello', which is not a command in sample",
    ),
    'a usage list that is not a list': (
        lambda s: (s.paths.commands / 'sample' / '_helpers' / 'names.yaml').write_text('users: everyone'),
        'sample/_helpers/names.yaml must be a list of command names',
    ),
    'a namespace without pack.yaml': (
        lambda s: (s.paths.commands / 'sample' / 'pack.yaml').unlink(),
        'sample: no pack.yaml',
    ),
    'a pack.yaml missing a field': (
        lambda s: edit_yaml(s.paths.commands / 'sample' / 'pack.yaml', lambda d: d.pop('version')),
        'sample: pack.yaml needs version',
    ),
    'a pack.yaml with an unknown field': (
        lambda s: edit_yaml(s.paths.commands / 'sample' / 'pack.yaml', lambda d: d.update(tags=['x'])),
        "sample: unknown field 'tags' in pack.yaml",
    ),
    'a pack.yaml whose name is not the folder name': (
        lambda s: edit_yaml(s.paths.commands / 'sample' / 'pack.yaml', lambda d: d.update(name='samples')),
        "sample: pack.yaml name 'samples' does not match the folder name",
    ),
    'a version that is not semantic': (
        lambda s: edit_yaml(s.paths.commands / 'sample' / 'pack.yaml', lambda d: d.update(version='1.0')),
        "sample: version '1.0' is not a semantic version",
    ),
    'a license that is not an SPDX identifier': (
        lambda s: edit_yaml(s.paths.commands / 'sample' / 'pack.yaml', lambda d: d.update(license='Apachy-2')),
        "sample: license 'Apachy-2' is not an SPDX license identifier",
    ),
    'a pack description longer than 120 characters': (
        lambda s: edit_yaml(s.paths.commands / 'sample' / 'pack.yaml', lambda d: d.update(description='y' * 121)),
        'sample: description must be one line of at most 120 characters',
    ),
    'authors that are not a list': (
        lambda s: edit_yaml(s.paths.commands / 'sample' / 'pack.yaml', lambda d: d.update(authors='someone')),
        'sample: authors must be a list of names',
    ),
    'a pack max_args_kb above the instance limit': (
        lambda s: edit_yaml(s.paths.commands / 'sample' / 'pack.yaml', lambda d: d.update(max_args_kb=128)),
        'sample: max_args_kb is 128, above limits.max_args_kb 64',
    ),
    'a validator_env name the layer sets': (
        lambda s: edit_yaml(s.paths.commands / 'sample' / 'pack.yaml', lambda d: d.update(validator_env=['PATH'])),
        "sample: validator_env name 'PATH' is set by the layer itself",
    ),
    'a validator_env name starting with PYTHON': (
        lambda s: edit_yaml(s.paths.commands / 'sample' / 'pack.yaml', lambda d: d.update(
            validator_env=['PYTHONHOME'])),
        "sample: validator_env name 'PYTHONHOME' is set by the layer itself",
    ),
    'a validator_env name listed twice': (
        lambda s: edit_yaml(s.paths.commands / 'sample' / 'pack.yaml', lambda d: d.update(
            validator_env=['SAMPLE_PROTECTED', 'SAMPLE_PROTECTED'])),
        "sample: validator_env lists 'SAMPLE_PROTECTED' twice",
    ),
    'a validator_env name that is no variable name': (
        lambda s: edit_yaml(s.paths.commands / 'sample' / 'pack.yaml', lambda d: d.update(validator_env=['lower'])),
        "sample: validator_env name 'lower' must match ^[A-Z][A-Z0-9_]*$",
    ),
    'a file beside pack.yaml': (
        lambda s: (s.paths.commands / 'sample' / 'README.md').write_text('x'),
        'sample/README.md: a namespace folder holds only pack.yaml, _helpers/ and folders',
    ),
    'a file at the root of commands/': (
        lambda s: (s.paths.commands / 'notes.txt').write_text('x'),
        'notes.txt: the root of commands/ holds only namespace folders and packs.lock',
    ),
    'a pack.yaml that is not a mapping': (
        lambda s: (s.paths.commands / 'sample' / 'pack.yaml').write_text('- sample\n'),
        'sample: pack.yaml must be a mapping',
    ),
    'a homepage that is not text': (
        lambda s: edit_yaml(s.paths.commands / 'sample' / 'pack.yaml', lambda d: d.update(homepage=['x'])),
        'sample: homepage must be text',
    ),
    'a validator_env that is not a list': (
        lambda s: edit_yaml(s.paths.commands / 'sample' / 'pack.yaml', lambda d: d.update(
            validator_env='SAMPLE_PROTECTED')),
        'sample: validator_env must be a list of variable names',
    ),
    'an exec that is not a list of text': (
        lambda s: edit_yaml(cmd_dir(s) / 'command.yaml', lambda d: d.update({'exec': 'echo {text}'})),
        'sample.echo: exec must be a list of text elements',
    ),
    'a command.yaml with no args': (
        lambda s: edit_yaml(cmd_dir(s) / 'command.yaml', lambda d: (d.pop('args'), d.update({'exec': ['true']}))),
        'sample.echo: command.yaml needs args',
    ),
    'a command.yaml that is not a mapping': (
        lambda s: (cmd_dir(s) / 'command.yaml').write_text('- echo\n'),
        'sample.echo: command.yaml must be a mapping',
    ),
    'a symbolic link beside pack.yaml': (
        lambda s: os.symlink('/etc/hostname', s.paths.commands / 'sample' / 'link'),
        'sample/link: a symbolic link; commands/ holds only folders and regular files',
    ),
    'a folder inside _helpers': (
        lambda s: (s.paths.commands / 'sample' / '_helpers' / 'more').mkdir(),
        'sample/_helpers/more: _helpers/ holds only modules and their usage lists',
    ),
    'a usage list that does not load': (
        lambda s: (s.paths.commands / 'sample' / '_helpers' / 'names.yaml').write_text('[sample.checked\n'),
        'sample/_helpers/names.yaml must be a list of command names',
    ),
}


@pytest.mark.parametrize('case', sorted(BROKEN))
def test_each_broken_pack_is_refused_with_its_message(setup, case):
    """Verify that a pack broken in exactly one way is refused with that check's exact message, and nothing else."""
    breaker, message = BROKEN[case]
    breaker(setup)
    found = check(setup)
    assert len(found) == 1, f'{case}: exactly one problem expected, got {found}'
    if message is None:
        assert found[0].startswith('sample.echo: command.yaml does not load'), f'{case}: {found}'
    else:
        assert found[0] == message, f'{case}: expected {message!r}, got {found[0]!r}'


def test_a_lookahead_pattern_is_refused_naming_the_command_and_the_argument(setup):
    """Verify that a pattern RE2 cannot compile is refused at startup, naming the command and the argument."""
    edit_yaml(cmd_dir(setup, 'checked') / 'command.yaml',
              lambda d: d['args']['properties']['name'].update(pattern='^(?!db)[a-z]+$'))
    found = check(setup)
    assert len(found) == 1 and found[0].startswith("sample.checked: args.name: pattern '^(?!db)[a-z]+$'"), found


def test_a_pack_with_several_problems_reports_every_one(setup):
    """Verify that startup reports every problem of a pack broken in several ways, not only the first."""
    edit_yaml(cmd_dir(setup) / 'command.yaml', lambda d: d.update(execution='sometimes', colour='red'))
    (cmd_dir(setup, 'checked') / 'check.py').unlink()
    edit_yaml(setup.paths.commands / 'sample' / 'pack.yaml', lambda d: d.update(version='one'))
    (setup.paths.commands / 'sample' / '_tests').mkdir()
    found = check(setup)
    for message in ('sample.echo: execution must be manual or auto',
                    "sample.echo: unknown field 'colour' in command.yaml",
                    'sample.checked: check.py named in command.yaml does not exist',
                    "sample: version 'one' is not a semantic version",
                    'sample/_tests: the only folder starting with _ is _helpers/'):
        assert message in found, f'{message!r} missing from {found}'


def test_a_pack_edited_after_install_no_longer_matches_its_hash(setup):
    """Verify that an edit to a pack installed from git is caught by its hash."""
    (cmd_dir(setup) / 'command.yaml').write_text((cmd_dir(setup) / 'command.yaml').read_text() + '\n# edited\n')
    assert check(setup, relock=False) == ['sample: files no longer match packs.lock'], 'the edit must be caught'


def test_a_local_pack_has_no_hash_to_match(setup):
    """Verify that a pack marked local may be edited in place without locking it again."""
    setup.lock(local=True)
    (cmd_dir(setup) / 'command.yaml').write_text((cmd_dir(setup) / 'command.yaml').read_text() + '\n# edited\n')
    assert check(setup, relock=False) == [], 'a local pack is not held to a hash'


def test_every_pack_has_an_entry_and_every_entry_a_pack(setup):
    """Verify that a pack missing from the lock, and a lock entry without a folder, are each refused."""
    lock = read_lock(setup.paths.commands)
    lock['gone'] = dict(lock['other'])
    del lock['sample']
    write_private(setup.paths.packs_lock, json.dumps(lock))
    found = tree_problems(setup.paths.commands, max_args_kb=64)
    assert sorted(found) == ["packs.lock lists 'gone', which has no folder in commands/",
                             'sample: no entry in packs.lock'], found


def test_a_lock_that_does_not_load_is_refused(setup):
    """Verify that a broken `packs.lock` is refused."""
    write_private(setup.paths.packs_lock, 'sample: [broken\n')
    found = tree_problems(setup.paths.commands, max_args_kb=64)
    assert len(found) == 1 and found[0].startswith('packs.lock does not load'), found


def test_a_missing_lock_leaves_every_pack_without_an_entry(setup):
    """Verify that without `packs.lock`, every pack is refused for having no entry."""
    setup.paths.packs_lock.unlink()
    assert sorted(tree_problems(setup.paths.commands, max_args_kb=64)) == [
        'other: no entry in packs.lock', 'sample: no entry in packs.lock'], 'each pack must be named'


def test_an_empty_commands_folder_is_fine(tmp_path):
    """Verify that an instance with no pack at all passes."""
    (tmp_path / 'commands').mkdir()
    assert tree_problems(tmp_path / 'commands', max_args_kb=64) == [], 'no pack is no problem'


def test_the_pack_hash_covers_the_whole_folder(setup):
    """Verify that the hash is stable, and changes with any file, a helper included, or a new file's name."""
    folder = setup.paths.commands / 'sample'
    first = pack_hash(folder)
    assert first.startswith('sha256:') and pack_hash(folder) == first, 'the hash is stable'
    helper = folder / '_helpers' / 'names.py'
    original = helper.read_text()
    helper.write_text(original + '\n')
    assert pack_hash(folder) != first, 'an edited helper changes the hash'
    helper.write_text(original)
    assert pack_hash(folder) == first, 'the same content gives the same hash'
    (folder / 'echo' / 'command.yaml').rename(folder / 'echo' / 'renamed.yaml')
    assert pack_hash(folder) != first, "a file's name is part of the hash"


def test_the_pack_hash_does_not_depend_on_where_the_folder_is(setup, tmp_path):
    """Verify that a copy of a pack elsewhere has the same hash, so a staged pack can be compared with its lock."""
    copy = tmp_path / 'copy' / 'sample'
    shutil.copytree(setup.paths.commands / 'sample', copy)
    assert pack_hash(copy) == pack_hash(setup.paths.commands / 'sample'), 'the hash covers content, not location'


def test_find_command_ok(setup):
    """Verify that a valid command is found with its manifest, its pack and the pack's hash."""
    found = find_command(setup.paths.commands, 'sample.checked', max_args_kb=64)
    assert found.status == 'ok', found.reason
    command = found.command
    assert (command.name, command.pack, command.execution, command.validate) == (
        'sample.checked', 'sample', 'auto', 'check.py'), command
    assert command.exec == ('echo', '{name}') and command.script is None, 'exec is kept as written'
    assert command.manifest_hash.startswith('sha256:'), 'the hash of command.yaml is kept for the audit log'
    assert found.meta.version == '0.1.0' and found.meta.validator_env == ('SAMPLE_PROTECTED',), found.meta
    assert found.pack_hash == pack_hash(setup.paths.commands / 'sample'), "the pack folder's hash is given"


def test_find_command_in_a_group(setup):
    """Verify that a dotted name maps one-to-one to folders, groups included."""
    found = find_command(setup.paths.commands, 'sample.group.nested', max_args_kb=64)
    assert found.status == 'ok' and found.command.folder == setup.paths.commands / 'sample' / 'group' / 'nested', found


@pytest.mark.parametrize('cmd', ['sample.nope', 'nopack.echo', 'sample.group', 'sample._helpers'])
def test_find_command_missing(setup, cmd):
    """Verify that a name with no folder holding a `command.yaml` does not exist."""
    found = find_command(setup.paths.commands, cmd, max_args_kb=64)
    assert found.status == 'missing', f'{cmd}: {found.status}'
    assert found.reason == f"command '{cmd}' does not exist", found.reason


def test_find_command_in_a_pack_whose_files_changed(setup):
    """Verify that every command of a pack edited by hand is refused, naming the pack."""
    (cmd_dir(setup) / 'command.yaml').write_text((cmd_dir(setup) / 'command.yaml').read_text() + '\n')
    for cmd in ('sample.echo', 'sample.slow'):
        found = find_command(setup.paths.commands, cmd, max_args_kb=64)
        assert found.status == 'refused', f'{cmd}: {found.status}'
        assert found.reason == "pack 'sample' is refused: files no longer match packs.lock", found.reason


def test_find_command_in_a_pack_without_a_lock_entry(setup):
    """Verify that a pack folder copied in by hand is refused while the server runs."""
    shutil.copytree(setup.paths.commands / 'sample', setup.paths.commands / 'copied')
    edit_yaml(setup.paths.commands / 'copied' / 'pack.yaml', lambda d: d.update(name='copied'))
    found = find_command(setup.paths.commands, 'copied.echo', max_args_kb=64)
    assert (found.status, found.reason) == ('refused', "pack 'copied' is refused: no entry in packs.lock"), found


def test_find_command_broken(setup):
    """Verify that a broken `command.yaml` is reported as broken, with the whole error."""
    setup.lock(local=True)
    edit_yaml(cmd_dir(setup) / 'command.yaml', lambda d: d.update(execution='later', colour='red'))
    found = find_command(setup.paths.commands, 'sample.echo', max_args_kb=64)
    assert found.status == 'broken', found.status
    assert found.reason == ("sample.echo: unknown field 'colour' in command.yaml\n"
                            'sample.echo: execution must be manual or auto'), found.reason


def test_a_validator_deleted_while_running_breaks_its_command(setup):
    """Verify that a validator removed after startup leaves its command refused, never unchecked."""
    setup.lock(local=True)
    (cmd_dir(setup, 'checked') / 'check.py').unlink()
    found = find_command(setup.paths.commands, 'sample.checked', max_args_kb=64)
    assert (found.status, found.reason) == ('broken', 'sample.checked: check.py named in command.yaml does not exist')


def test_list_packs(setup):
    """Verify that every installed pack is listed with its command count and description, or as refused."""
    listing = {pack.name: pack for pack in list_packs(setup.paths.commands)}
    assert sorted(listing) == ['other', 'sample'], sorted(listing)
    assert (listing['sample'].count, listing['sample'].refused) == (8, None), listing['sample']
    assert listing['other'].description == 'A second pack in the same repository.', listing['other']
    (cmd_dir(setup) / 'command.yaml').write_text('# edited\n' + (cmd_dir(setup) / 'command.yaml').read_text())
    refused = {pack.name: pack for pack in list_packs(setup.paths.commands)}['sample']
    assert refused.refused == 'files no longer match packs.lock', refused


def test_pack_commands_lists_every_command_in_order(setup):
    """Verify that a pack's commands are listed sorted by name, groups included."""
    names = [found.command.name for found in pack_commands(setup.paths.commands, 'sample', max_args_kb=64)]
    assert names == ['sample.checked', 'sample.echo', 'sample.env', 'sample.fail', 'sample.group.nested',
                     'sample.items', 'sample.manual', 'sample.slow'], names


def test_pack_commands_of_a_refused_pack(setup):
    """Verify that a refused pack's commands are still listed, each refused."""
    (cmd_dir(setup) / 'command.yaml').write_text('# edited\n' + (cmd_dir(setup) / 'command.yaml').read_text())
    found = pack_commands(setup.paths.commands, 'sample', max_args_kb=64)
    assert len(found) == 8 and {item.status for item in found} == {'refused'}, [item.status for item in found]
    assert found[0].name == 'sample.checked', 'the names come from the folders, even for a refused pack'


def test_a_pack_yaml_that_does_not_load_is_refused(setup):
    """Verify that a `pack.yaml` that is not YAML refuses its pack, saying why."""
    (setup.paths.commands / 'sample' / 'pack.yaml').write_text('name: [sample\n')
    found = check(setup)
    assert len(found) == 1 and found[0].startswith('sample: pack.yaml does not load: '), found


def link_to_an_empty_folder(root):
    """Make `linked` in `commands/`, a symbolic link to an empty folder beside it."""
    target = root.parent / 'elsewhere'
    target.mkdir()
    os.symlink(target, root / 'linked')


@pytest.mark.parametrize(('make', 'message'), [
    (link_to_an_empty_folder,
     'linked: a symbolic link; commands/ holds only folders and regular files'),
    (lambda root: (root / 'Bad').mkdir(),
     "Bad: 'Bad' must start with a lowercase letter, then hold only lowercase letters, digits and hyphens"),
    (lambda root: (root / '_shared').mkdir(),
     "_shared: '_shared' must start with a lowercase letter, then hold only lowercase letters, digits and hyphens"),
])
def test_what_the_root_of_commands_may_hold(setup, make, message):
    """Verify that a link, or a folder whose name breaks the name rule, at the root of `commands/` is refused."""
    make(setup.paths.commands)
    assert message in check(setup), check(setup)


def test_an_empty_lock_file_has_no_entries(setup):
    """Verify that an empty `packs.lock` reads as no entry at all, so every pack is refused for having none."""
    write_private(setup.paths.packs_lock, '')
    assert read_lock(setup.paths.commands) == {}, 'an empty file holds no entry'
    assert sorted(tree_problems(setup.paths.commands, max_args_kb=64)) == [
        'other: no entry in packs.lock', 'sample: no entry in packs.lock'], 'each pack must be named'


def test_a_lock_of_the_wrong_shape_is_refused(setup):
    """Verify that a `packs.lock` that does not map each pack to an entry is refused, and so is every command."""
    write_private(setup.paths.packs_lock, '- sample\n')
    expected = 'packs.lock does not load: it must map each pack to its entry'
    assert tree_problems(setup.paths.commands, max_args_kb=64) == [expected], 'the lock is refused'
    found = find_command(setup.paths.commands, 'sample.echo', max_args_kb=64)
    assert (found.status, found.reason) == ('refused', f"pack 'sample' is refused: {expected}"), found


def test_find_command_in_a_pack_whose_pack_yaml_is_broken(setup):
    """Verify that a command of a local pack whose `pack.yaml` no longer loads is refused, saying why."""
    setup.lock(local=True)
    (setup.paths.commands / 'sample' / 'pack.yaml').write_text('- sample\n')
    found = find_command(setup.paths.commands, 'sample.echo', max_args_kb=64)
    assert (found.status, found.reason) == ('refused', "pack 'sample' is refused: sample: pack.yaml must be a mapping")


def test_list_packs_of_a_pack_whose_pack_yaml_is_broken(setup):
    """Verify that a pack whose `pack.yaml` does not load, or is not a mapping, is listed refused or with no text."""
    setup.lock(local=True)
    path = setup.paths.commands / 'sample' / 'pack.yaml'
    path.write_text('name: [sample\n')
    broken = {pack.name: pack for pack in list_packs(setup.paths.commands)}['sample']
    assert (broken.refused, broken.description) == ('pack.yaml does not load', ''), broken
    path.write_text('- sample\n')
    odd = {pack.name: pack for pack in list_packs(setup.paths.commands)}['sample']
    assert (odd.refused, odd.description, odd.count) == (None, '', 8), odd
