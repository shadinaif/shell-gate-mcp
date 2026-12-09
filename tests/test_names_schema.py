"""Tests for the naming rules, argument schemas, RE2 patterns and JSON sameness."""
import time

import pytest

from shell_gate.names import command_name_problems, is_name, new_job_id, request_key_problem
from shell_gate.schema import PatternError, args_errors, bad_characters, canonical, compile_pattern, schema_problems

SCHEMA = {
    'type': 'object', 'additionalProperties': False, 'required': ['instance'],
    'properties': {'instance': {'type': 'string', 'pattern': '^[a-z][a-z0-9-]{0,62}$', 'description': 'x'}},
}


@pytest.mark.parametrize('cmd, rule', [
    ('restart-instance', 'namespace'),
    ('.lxd.list', 'first or the last'),
    ('lxd.list.', 'first or the last'),
    ('lxd..list', 'two dots'),
    ('_.lxd', 'second character'),
    ('lxd.List', "part 'List'"),
    ('../../etc', 'two dots'),
])
def test_command_name_rules(cmd, rule):
    """Verify that every broken name rule is named on its own, so a refusal says exactly what is wrong."""
    problems = command_name_problems(cmd)
    assert any(rule in problem for problem in problems), f'{cmd!r} should break the rule about {rule}: {problems}'


def test_command_name_valid():
    """Verify that valid dotted names, groups included, break no rule."""
    for cmd in ('lxd.list-instances', 'lxd.snapshots.create', 'a.b2-c'):
        assert command_name_problems(cmd) == [], f'{cmd} is a valid command name'


def test_request_key_rules():
    """Verify that a key is 4 to 64 lowercase letters, digits and hyphens, starting with a letter or a digit."""
    assert request_key_problem('restart-web-k3f9') is None, 'a well-formed key passes'
    assert request_key_problem('1abc') is None, 'a key may start with a digit'
    for key in ('abc', 'a' * 65, 'Restart-web', '-restart', 'restart_web'):
        assert request_key_problem(key) is not None, f'{key!r} is refused'


def test_names_and_job_ids():
    """Verify that target and pack names start with a lowercase letter, and job ids are random, never a counter."""
    assert is_name('lxd-host') and not is_name('Lxd') and not is_name('1lxd'), 'names follow the namespace rule'
    ids = {new_job_id() for _ in range(100)}
    assert len(ids) == 100 and all(i.startswith('j-') and len(i) == 14 for i in ids), 'ids are j- and 12 hex digits'


def test_schema_must_be_closed_everywhere():
    """Verify that a schema open at any level, or using patternProperties, is refused, and a closed one passes."""
    assert schema_problems(SCHEMA) == [], 'a closed schema passes'
    nested_open = {'type': 'object', 'additionalProperties': False, 'properties': {
        'limits': {'type': 'object', 'properties': {'cpu': {'type': 'integer'}}}}}
    assert any('args.limits must set additionalProperties' in p for p in schema_problems(nested_open)), \
        'a nested object without additionalProperties: false is refused'
    patterned = dict(SCHEMA, patternProperties={'^x': {'type': 'string'}})
    assert any('patternProperties' in p for p in schema_problems(patterned)), 'patternProperties is refused'
    assert any('argument name' in p for p in schema_problems(dict(SCHEMA, properties={'Bad': {'type': 'string'}}))), \
        'an argument name that cannot make an ARG_ variable is refused'


def test_re2_patterns():
    """Verify that patterns use RE2: no backtracking blow-up, lookarounds refused, and \\d is ASCII only."""
    schema = {'type': 'object', 'additionalProperties': False,
              'properties': {'v': {'type': 'string', 'pattern': '^([a-z]+)+$'}}}
    started = time.monotonic()
    errors = args_errors(schema, {'v': 'a' * 50000 + '!'})
    assert time.monotonic() - started < 1, 'a crafted value is checked in well under a second'
    assert errors, 'the crafted value does not match'
    with pytest.raises(PatternError):
        compile_pattern('^(?=a)a$')
    lookahead = {'type': 'object', 'additionalProperties': False,
                 'properties': {'v': {'type': 'string', 'pattern': '^(?=a)a$'}}}
    assert any('RE2' in p for p in schema_problems(lookahead)), 'a lookahead is refused at load, naming RE2'
    digits = {'type': 'object', 'additionalProperties': False,
              'properties': {'v': {'type': 'string', 'pattern': '^\\d+$'}}}
    assert args_errors(digits, {'v': '٣٤'}), 'digits from other scripts do not match \\d'
    assert args_errors(digits, {'v': '34'}) == [], 'ASCII digits match \\d'


def test_args_errors_are_short_and_complete():
    """Verify that every problem is listed, one short line each, naming the argument and what is allowed."""
    errors = args_errors(SCHEMA, {'instanse': 'Web_1'})
    assert "args: unknown argument 'instanse'; allowed: instance" in errors, errors
    assert "args: missing required argument 'instance'" in errors, errors
    long_value = {'instance': 'x' * 2000}
    assert all(len(line) <= 300 for line in args_errors(SCHEMA, long_value)), 'no line passes 300 characters'
    nested = {'type': 'object', 'additionalProperties': False, 'properties': {
        'limits': {'type': 'object', 'additionalProperties': False, 'properties': {'cpu': {'type': 'integer'}}}}}
    assert any('not a string holding one' in e for e in args_errors(nested, {'limits': '{"cpu": 2}'})), \
        'a nested object sent as a JSON string is refused, not parsed'


def test_bad_characters():
    """Verify that a NUL or a lone surrogate anywhere is named, while newlines, tabs and other scripts pass."""
    assert bad_characters({'a': 'x\x00y'}) and 'NUL' in bad_characters({'a': 'x\x00y'})[0], 'NUL is refused'
    assert '\\ud800' in bad_characters({'a': ['ok', {'b': '\ud800'}]})[0], 'a nested lone surrogate is named'
    assert bad_characters({'a': 'line\nnext\ttab مرحبا'}) == [], 'ordinary text passes'


def test_canonical_sameness():
    """Verify that sameness ignores key order and number spelling, but never equates values of other types."""
    assert canonical({'a': 1, 'b': [2.0]}) == canonical({'b': [2], 'a': 1.0}), 'order and spelling do not matter'
    assert canonical(True) != canonical(1), 'true never equals 1'
    assert canonical(None) != canonical(0) and canonical('1') != canonical(1), 'types stay apart'
    with pytest.raises(TypeError):
        canonical(object())
