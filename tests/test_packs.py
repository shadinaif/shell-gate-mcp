"""Tests for loading packs: the sample pack passes, and each pack broken in one way is refused with its message."""
import os

import pytest

from shell_gate.config import load_config
from shell_gate.packs import effective_execution, override_problems, pack_hash, scan
from shell_gate.startup import check_instance


def all_problems(instance):
    """Every problem the loader finds in the instance's commands."""
    return scan(load_config(instance.paths)).all_problems()


def test_sample_pack_loads_clean(instance):
    """Verify that the sample pack, which uses every feature once, passes every check."""
    catalog = scan(load_config(instance.paths))
    assert catalog.all_problems() == [], catalog.all_problems()
    assert set(catalog.packs['sample'].commands) == {
        'sample.checked', 'sample.echo', 'sample.fail', 'sample.group.nested', 'sample.manual', 'sample.slow',
    }, 'every command, the grouped one included, is found'


def write(path, text):
    """Write a file, making its folder."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


PATTERNED = "properties: {}\n  patternProperties: {'^x': {}}"
BROKEN = [
    ('missing validator', lambda s: os.remove(s / 'checked' / 'validate_args.py'),
     'validate_args.py named in command.yaml does not exist'),
    ('open schema', lambda s: write(s / 'echo' / 'command.yaml', (s / 'echo' / 'command.yaml').read_text().replace(
        'additionalProperties: false', 'additionalProperties: true')),
     'args must set additionalProperties: false'),
    ('patternProperties', lambda s: write(s / 'manual' / 'command.yaml', (s / 'manual' / 'command.yaml').read_text()
                                          .replace('properties: {}', PATTERNED)),
     'patternProperties'),
    ('helper without guard', lambda s: write(s / '_helpers' / 'words.py', '"""No guard."""\n'),
     'does not declare USED_BY = UsedBy(__file__)'),
    ('helper without usage list', lambda s: os.remove(s / '_helpers' / 'words.yaml'), 'has no usage list words.yaml'),
    ('usage list naming a stranger', lambda s: write(s / '_helpers' / 'words.yaml', '[sample.checked, other.x]\n'),
     'lists other.x, which is not a command of sample'),
    ('non-empty __init__', lambda s: write(s / '_helpers' / '__init__.py', '# a comment\n'), 'must be empty'),
    ('stray file', lambda s: write(s / 'echo' / 'notes.txt', 'x'), 'notes.txt is not named in command.yaml'),
    ('file in a namespace', lambda s: write(s / 'README.md', 'x'), 'a namespace holds only pack.yaml and folders'),
    ('compiled python', lambda s: write(s / '_helpers' / '__pycache__' / 'words.cpython-312.pyc', 'x'),
     'compiled Python is refused'),
    ('a _tests folder', lambda s: write(s / '_tests' / 'test_x.py', 'x'), "no folder starts with _ but a namespace's"),
    ('nested _helpers', lambda s: write(s / 'group' / '_helpers' / 'x.py', 'x'),
     '_helpers lives only at the root of a namespace'),
    ('a symbolic link', lambda s: os.symlink('/etc/hostname', s / 'echo' / 'link'), 'is a symbolic link'),
    ('a hard link', lambda s: os.link(s / 'slow' / 'slow.sh', s.parent / 'hardlink'), 'more than one hard link'),
    ('command and group', lambda s: write(s / 'echo' / 'inner' / 'command.yaml', 'x'), 'is both a command and a group'),
    ('partial placeholder', lambda s: write(s / 'echo' / 'command.yaml', (s / 'echo' / 'command.yaml').read_text()
                                            .replace("'{text}'", "'{text}.bak'")), 'must fill the whole element'),
    ('placeholder of an optional', lambda s: write(s / 'echo' / 'command.yaml', (s / 'echo' / 'command.yaml')
                                                   .read_text().replace('required: [text]', 'required: []')),
     'must name a required argument'),
    ('exec and script', lambda s: write(s / 'slow' / 'command.yaml', ''.join(
        [(s / 'slow' / 'command.yaml').read_text(), 'exec: [true]\n'])), 'exactly one of exec and script'),
    ('long description', lambda s: write(s / 'echo' / 'command.yaml', (s / 'echo' / 'command.yaml').read_text()
                                         .replace('Print a word.', 'x' * 121)), 'at most 120'),
    ('bad execution', lambda s: write(s / 'echo' / 'command.yaml', (s / 'echo' / 'command.yaml').read_text()
                                      .replace('execution: auto', 'execution: sometimes')),
     'execution must be manual or auto'),
    ('zero timeout', lambda s: write(s / 'echo' / 'command.yaml', (s / 'echo' / 'command.yaml').read_text()
                                     .replace('timeout_s: 30', 'timeout_s: 0')),
     'must be a whole number of at least 1'),
    ('unknown field', lambda s: write(s / 'echo' / 'command.yaml', ''.join(
        [(s / 'echo' / 'command.yaml').read_text(), 'colour: blue\n'])), 'colour is not a known field'),
    ('script path', lambda s: write(s / 'slow' / 'command.yaml', (s / 'slow' / 'command.yaml').read_text()
                                    .replace('script: slow.sh', 'script: ../fail/fail.sh')),
     'must be a plain file name'),
    ('pack name mismatch', lambda s: write(s / 'pack.yaml', (s / 'pack.yaml').read_text().replace(
        'name: sample', 'name: other')), 'must equal the folder name'),
    ('reserved validator_env', lambda s: write(s / 'pack.yaml', (s / 'pack.yaml').read_text().replace(
        '[SAMPLE_PROTECTED]', '[PYTHONPATH]')), 'PYTHONPATH is set by the layer itself'),
    ('bad version', lambda s: write(s / 'pack.yaml', (s / 'pack.yaml').read_text().replace('0.1.0', 'one')),
     'is not a semantic version'),
    ('no pack.yaml', lambda s: os.remove(s / 'pack.yaml'), 'has no pack.yaml'),
]


@pytest.mark.parametrize('label, breaker, message', BROKEN, ids=[b[0] for b in BROKEN])
def test_broken_pack_refused(instance, label, breaker, message):
    """Verify that a pack broken in exactly one way is refused with that check's message."""
    breaker(instance.sample)
    found = all_problems(instance)
    assert any(message in problem for problem in found), f'{label}: {message!r} should be among {found}'


def test_several_problems_reported(instance):
    """Verify that a pack with several problems has every one of them reported, not only the first."""
    for _, breaker, _ in BROKEN[:3]:
        breaker(instance.sample)
    found = all_problems(instance)
    for _, _, message in BROKEN[:3]:
        assert any(message in problem for problem in found), f'{message!r} should be among {found}'


def test_lock_mismatch_refuses_pack(instance):
    """Verify that a pack from git whose files no longer match its hash is refused, and a matching one is not."""
    instance.lock({'sample': {'source': 'https://example/packs#sample', 'version': '0.1.0',
                              'hash': pack_hash(instance.sample)}})
    catalog = scan(load_config(instance.paths))
    assert catalog.packs['sample'].refused is None, 'a matching hash is accepted'
    (instance.sample / 'echo' / 'command.yaml').write_text(
        (instance.sample / 'echo' / 'command.yaml').read_text().replace('Print a word.', 'Print a changed word.'))
    catalog = scan(load_config(instance.paths))
    assert catalog.packs['sample'].refused == 'pack sample: files no longer match packs.lock', 'a hand edit refuses'


def test_lock_and_folders_agree(instance):
    """Verify that a pack missing from packs.lock, and an entry with no folder, are both refused."""
    instance.lock({'gone': {'source': 'local:/x#gone', 'local': True}})
    catalog = scan(load_config(instance.paths))
    assert catalog.packs['sample'].refused == 'pack sample has no entry in packs.lock', catalog.packs['sample']
    assert 'packs.lock lists gone, which has no folder in commands/' in catalog.problems, catalog.problems


def test_overrides_name_real_things(instance):
    """Verify that an override naming a missing pack or command is refused, and the execution override applies."""
    config = instance.config(command_overrides={
        'execution': {'commands': {'sample.echo': 'manual', 'sample.nope': 'auto'}, 'packs': {'ghost': 'auto'}}})
    catalog = scan(config)
    found = override_problems(config, catalog)
    assert 'command_overrides.execution.commands.sample.nope names a command that does not exist' in found, found
    assert 'command_overrides.execution.packs.ghost names a pack that is not installed' in found, found
    assert effective_execution(config, catalog.packs['sample'].commands['sample.echo']) == ('manual', True), \
        'the override sets the execution, and says so'


def test_startup_reports_pack_problems(instance):
    """Verify that the startup checks include every pack problem, and pass on the clean instance."""
    clean = check_instance(instance.paths)
    assert clean.problems == [], clean.problems
    os.remove(instance.sample / 'checked' / 'validate_args.py')
    broken = check_instance(instance.paths)
    assert 'validate_args.py named in command.yaml does not exist' in broken.problems, broken.problems


def test_startup_refuses_readable_config(instance):
    """Verify that a configuration file others can read stops startup."""
    instance.paths.config.chmod(0o644)
    result = check_instance(instance.paths)
    assert any('can be read by others' in p for p in result.problems), result.problems
