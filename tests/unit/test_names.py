"""Tests for the name rules: command names, other names, request keys and job ids."""
import re

import pytest

from shell_gate.names import ARG_NAME, ENV_NAME, command_name_problem, name_problem, new_job_id, request_key_problem


@pytest.mark.parametrize('name', [
    'lxd.restart-instance', 'lxd.snapshots.create', 'a.b', 'x1.y-2.z3', 'sample.group.nested',
])
def test_valid_command_names(name):
    """Verify that names following every rule pass."""
    assert command_name_problem(name) is None, f'{name} follows every rule'


@pytest.mark.parametrize(('name', 'rule'), [
    ('restart-instance', 'at least one dot'),
    ('.lxd.list', 'first or the last character'),
    ('lxd.list.', 'first or the last character'),
    ('lxd..list', 'two dots in a row'),
    ('_.list', 'starts with a lowercase letter'),
    ('__.list', 'starts with a lowercase letter'),
    ('_helpers.x', 'starts with a lowercase letter'),
    ('Lxd.list', 'starts with a lowercase letter'),
    ('lxd.List', 'starts with a lowercase letter'),
    ('lxd.1list', 'starts with a lowercase letter'),
    ('lxd.li st', 'starts with a lowercase letter'),
    ('ls -la', 'at least one dot'),
    ('../../etc', 'first or the last character'),
    ('lxd...x', 'two dots in a row'),
    ('lxd/list.x', 'starts with a lowercase letter'),
    ('', 'at least one dot'),
])
def test_each_command_name_rule_is_named(name, rule):
    """Verify that a name breaking a rule is refused with the rule it broke, checked one by one."""
    problem = command_name_problem(name)
    assert problem is not None, f'{name!r} must be refused'
    assert rule in problem, f'{name!r} must be refused for breaking the rule about {rule!r}, got {problem!r}'


@pytest.mark.parametrize('name', ['lxd', 'lxd-host', 'a', 'b2', 'backup-box'])
def test_valid_names(name):
    """Verify that names of namespaces, targets, groups and jump hosts pass the rule."""
    assert name_problem(name) is None, f'{name} is a valid name'


@pytest.mark.parametrize('name', ['Lxd', '1lxd', '-lxd', 'lxd_host', 'lxd.host', '', 'lxd host', '_helpers'])
def test_invalid_names(name):
    """Verify that a name not starting with a lowercase letter, or holding other characters, is refused."""
    problem = name_problem(name)
    assert problem is not None, f'{name!r} must be refused'
    assert 'lowercase letter' in problem, f'the refusal must give the rule, got {problem!r}'


def test_a_name_that_is_not_text_is_refused():
    """Verify that a number or a boolean given as a name is refused, not turned into text."""
    assert name_problem(12) is not None, 'a number is not a name'
    assert name_problem(True) is not None, 'a boolean is not a name'


@pytest.mark.parametrize('key', ['restart-web-k3f9', 'abcd', '0abc', 'a' * 64, 'snapshot-web-q7m2'])
def test_valid_request_keys(key):
    """Verify that keys of 4 to 64 lowercase letters, digits and hyphens, starting with a letter or digit, pass."""
    assert request_key_problem(key) is None, f'{key} is a valid request key'


@pytest.mark.parametrize('key', ['Restart-web-k3f9', 'a' * 65, 'abc', '-abc', 'abc_def', 'abc def', '', 12, True])
def test_invalid_request_keys(key):
    """Verify that a key with an uppercase letter, 65 characters, 3 characters or other characters is refused."""
    problem = request_key_problem(key)
    assert problem is not None, f'{key!r} must be refused'
    assert '4 to 64 characters' in problem, f'the refusal must give the rule, got {problem!r}'


def test_missing_request_key():
    """Verify that a missing key is refused as required."""
    assert request_key_problem(None) == 'request_key is required', 'a missing key is named as missing'


def test_job_ids_are_random_and_never_a_counter():
    """Verify that a job id is `j-` and a random hexadecimal part, different on every call."""
    ids = {new_job_id() for _ in range(200)}
    assert len(ids) == 200, 'job ids must never repeat'
    assert all(re.fullmatch(r'j-[0-9a-f]{12}', job_id) for job_id in ids), f'unexpected form: {sorted(ids)[:3]}'


def test_argument_and_variable_name_patterns():
    """Verify the patterns for argument names and for `validator_env` names."""
    assert ARG_NAME.fullmatch('instance_name'), 'lowercase with underscores is an argument name'
    assert not ARG_NAME.fullmatch('Instance'), 'an uppercase letter is refused in an argument name'
    assert not ARG_NAME.fullmatch('instance-name'), 'a hyphen would not make a valid ARG_ variable'
    assert ENV_NAME.fullmatch('LXD_PROTECTED'), 'uppercase with underscores is a variable name'
    assert not ENV_NAME.fullmatch('lxd_protected'), 'a lowercase variable name is refused'
    assert not ENV_NAME.fullmatch('1X'), 'a variable name starts with a letter'
