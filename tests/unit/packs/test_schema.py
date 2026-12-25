"""Tests for argument schemas: the startup checks, RE2 patterns, the layer's own error lines and value checks."""
# pylint: disable=use-implicit-booleaness-not-comparison
import time

import pytest

from shell_gate.packs.schema import (
    ArgsValidator,
    args_size_problem,
    bad_characters,
    canonical,
    compact,
    schema_problems,
)


def obj(properties, required=(), **extra):
    """Return a closed object schema."""
    schema = {'type': 'object', 'additionalProperties': False, 'properties': properties}
    if required:
        schema['required'] = list(required)
    schema.update(extra)
    return schema


INSTANCE = obj({'instance': {'type': 'string', 'pattern': '^[a-z][a-z0-9-]{0,62}$', 'description': 'Instance.'}},
               required=['instance'])


def test_a_closed_schema_passes():
    """Verify that a schema closed at every level, with RE2 patterns and valid names, has no problem."""
    schema = obj({
        'instance': {'type': 'string', 'pattern': '^[a-z]+$'},
        'limits': obj({'cpu': {'type': 'integer'}}),
        'names': {'type': 'array', 'items': {'type': 'string', 'pattern': '^[a-z]+$'}},
    })
    assert schema_problems(schema, 'lxd.create') == [], 'a closed schema has no problem'


def test_additional_properties_false_at_every_level():
    """Verify that a nested object without `additionalProperties: false` is refused, naming where."""
    schema = obj({'limits': {'type': 'object', 'properties': {'cpu': {'type': 'integer'}}}})
    assert schema_problems(schema, 'lxd.create') == [
        'lxd.create: args.limits sets no additionalProperties: false',
    ], 'the open nested object is named'


def test_additional_properties_false_at_the_top():
    """Verify that the top-level object itself must be closed."""
    schema = {'type': 'object', 'properties': {'a': {'type': 'string'}}}
    assert 'lxd.create: args sets no additionalProperties: false' in schema_problems(schema, 'lxd.create'), 'named'


def test_objects_inside_arrays_are_closed_too():
    """Verify that an object schema inside an array's items must be closed as well."""
    schema = obj({'rows': {'type': 'array', 'items': {'type': 'object', 'properties': {}}}})
    assert schema_problems(schema, 'x.y') == ['x.y: args.rows.items sets no additionalProperties: false'], 'named'


def test_pattern_properties_are_refused():
    """Verify that `patternProperties` is refused, naming the command and the argument."""
    schema = obj({'labels': obj({}, patternProperties={'^[a-z]+$': {'type': 'string'}})})
    assert 'x.y: args.labels uses patternProperties, which accepts keys the schema never lists' in schema_problems(
        schema, 'x.y'), 'patternProperties must be refused'


def test_a_pattern_re2_cannot_compile_is_refused():
    """Verify that a lookahead is refused at startup, naming the command and the argument."""
    schema = obj({'name': {'type': 'string', 'pattern': '^(?=a)[a-z]+$'}})
    found = schema_problems(schema, 'lxd.create')
    expected = "lxd.create: args.name: pattern '^(?=a)[a-z]+$' is not one RE2"
    assert len(found) == 1 and found[0].startswith(expected), found


def test_a_back_reference_is_refused():
    """Verify that a back-reference, which RE2 cannot match, is refused too."""
    schema = obj({'name': {'type': 'string', 'pattern': '^(a)\\1$'}})
    assert len(schema_problems(schema, 'x.y')) == 1, 'a back-reference is refused'


@pytest.mark.parametrize('name', ['Instance', 'instance-name', '1st', '_x'])
def test_argument_names_make_valid_variables(name):
    """Verify that every argument name matches `^[a-z][a-z0-9_]*$`."""
    found = schema_problems(obj({name: {'type': 'string'}}), 'x.y')
    assert f"x.y: argument name '{name}' must match ^[a-z][a-z0-9_]*$" in found, found


def test_an_invalid_json_schema_is_refused():
    """Verify that a schema JSON Schema itself refuses is reported."""
    found = schema_problems(obj({'n': {'type': 'integr'}}), 'x.y')
    assert found and found[0].startswith('x.y: args is not a valid JSON Schema'), found


def test_a_schema_that_is_not_an_object_type_is_refused():
    """Verify that the top level of `args` is always an object."""
    assert 'x.y: args must be an object schema' in schema_problems({'type': 'string'}, 'x.y'), 'must be an object'
    assert 'x.y: args must be an object schema' in schema_problems('free text', 'x.y'), 'must be a mapping'


def test_every_problem_is_listed():
    """Verify that a schema with several problems lists each one."""
    schema = obj({
        'Bad': {'type': 'string'},
        'open': {'type': 'object'},
        'look': {'type': 'string', 'pattern': '(?!x)'},
    })
    assert len(schema_problems(schema, 'x.y')) == 3, 'every problem must be listed'


def test_matching_with_re2_never_backtracks():
    """Verify that `^([a-z]+)+$` checks a long crafted value in well under a second."""
    validator = ArgsValidator(obj({'v': {'type': 'string', 'pattern': '^([a-z]+)+$'}}, required=['v']))
    started = time.monotonic()
    found = validator.errors({'v': 'a' * 50_000 + '!'})
    assert time.monotonic() - started < 1.0, 'RE2 must not backtrack'
    assert found and found[0].startswith('args.v: '), f'the value must still be refused: {found}'


def test_re2_reads_digits_as_ascii():
    """Verify that `^\\d+$` refuses digits from other scripts, as JSON Schema's patterns do."""
    validator = ArgsValidator(obj({'n': {'type': 'string', 'pattern': '^\\d+$'}}, required=['n']))
    assert validator.errors({'n': '0123'}) == [], 'ASCII digits pass'
    assert validator.errors({'n': '٠١٢'}) != [], 'Arabic-Indic digits must be refused'


def test_error_lines_are_written_by_the_layer():
    """Verify the error lines for an unknown argument, a missing one and a pattern mismatch, all in one answer."""
    found = ArgsValidator(INSTANCE).errors({'instanse': 'Web_1'})
    assert found == [
        "args: unknown argument 'instanse'; allowed: instance",
        "args: missing required argument 'instance'",
    ], found
    mismatch = ArgsValidator(INSTANCE).errors({'instance': 'Web_1'})
    assert mismatch == ["args.instance: 'Web_1' does not match ^[a-z][a-z0-9-]{0,62}$"], mismatch


@pytest.mark.parametrize(('schema', 'value', 'message'), [
    ({'type': 'integer'}, 'ten', 'args.v: must be an integer'),
    ({'type': 'integer'}, 1.5, 'args.v: must be an integer'),
    ({'type': 'integer'}, True, 'args.v: must be an integer'),
    ({'type': 'boolean'}, 1, 'args.v: must be a boolean'),
    ({'type': 'string'}, 5, 'args.v: must be a string'),
    ({'type': 'array'}, 'a,b', 'args.v: must be an array'),
    ({'type': 'integer', 'maximum': 10}, 11, 'args.v: must be at most 10'),
    ({'type': 'integer', 'minimum': 1}, 0, 'args.v: must be at least 1'),
    ({'type': 'string', 'maxLength': 3}, 'abcd', 'args.v: must be at most 3 characters'),
    ({'type': 'string', 'enum': ['a', 'b']}, 'c', "args.v: must be one of 'a', 'b'"),
])
def test_type_and_bound_errors(schema, value, message):
    """Verify the layer's line for each kind of mismatch."""
    found = ArgsValidator(obj({'v': schema}, required=['v'])).errors({'v': value})
    assert found == [message], f'{value!r} against {schema}: {found}'


def test_a_nested_object_sent_as_a_json_string_is_refused():
    """Verify that a nested object sent as a JSON string is refused with an explicit error, never parsed."""
    schema = obj({'limits': obj({'cpu': {'type': 'integer'}})})
    found = ArgsValidator(schema).errors({'limits': '{"cpu": 2}'})
    assert found == ['args.limits: must be an object, not a string holding JSON'], found


def test_args_that_are_not_an_object_are_refused():
    """Verify that `args` itself must be an object."""
    assert ArgsValidator(INSTANCE).errors(['web']) == ['args: must be an object'], 'a list is not args'


def test_nested_unknown_keys_are_refused():
    """Verify that an unknown key inside a nested object is refused, naming where and what is allowed."""
    schema = obj({'limits': obj({'cpu': {'type': 'integer'}, 'memory': {'type': 'integer'}})})
    found = ArgsValidator(schema).errors({'limits': {'cpu': 1, 'disk': 2}})
    assert found == ["args.limits: unknown argument 'disk'; allowed: cpu, memory"], found


def test_a_long_list_of_allowed_values_is_cut_and_says_so():
    """Verify that each line is at most 300 characters, and a list that does not fit ends with `and N more`."""
    properties = {f'argument_number_{n:03d}': {'type': 'string'} for n in range(60)}
    found = ArgsValidator(obj(properties)).errors({'nope': 'x'})
    assert len(found) == 1 and len(found[0]) <= 300, f'the line must stay within 300 characters: {found}'
    assert found[0].endswith(' more'), 'the cut must be said'
    assert ' and ' in found[0], 'the count of what was left out must be given'


def test_a_long_value_is_cut_in_its_error_line():
    """Verify that an error line never repeats a long value whole."""
    found = ArgsValidator(INSTANCE).errors({'instance': 'X' * 5000})
    assert len(found) == 1 and len(found[0]) <= 300, f'one line of at most 300 characters: {found}'


def test_at_most_ten_errors():
    """Verify that an answer lists at most 10 problems."""
    properties = {f'a{n}': {'type': 'integer'} for n in range(20)}
    found = ArgsValidator(obj(properties)).errors({f'a{n}': 'x' for n in range(20)})
    assert len(found) == 10, f'at most 10 problems: {len(found)}'


def test_valid_args_pass():
    """Verify that arguments matching the schema give no error."""
    assert ArgsValidator(INSTANCE).errors({'instance': 'web'}) == [], 'valid arguments pass'


@pytest.mark.parametrize(('args', 'message'), [
    ({'text': 'a\x00b'}, 'args.text: holds a NUL character (\\u0000)'),
    ({'text': 'a\ud800b'}, 'args.text: holds a lone surrogate (\\ud800)'),
    ({'rows': [{'name': 'ok'}, {'name': 'x\x00'}]}, 'args.rows[1].name: holds a NUL character (\\u0000)'),
    ({'opts': {'deep': ['\udfff']}}, 'args.opts.deep[0]: holds a lone surrogate (\\udfff)'),
    ({'k\x00ey': 'v'}, 'args: a key holds a NUL character (\\u0000)'),
])
def test_values_no_command_line_can_carry_are_refused(args, message):
    """Verify that a NUL or a lone surrogate anywhere in `args`, nested values included, is named."""
    assert bad_characters(args) == [message], f'{args!r}: {bad_characters(args)}'


def test_newlines_tabs_and_letters_beyond_ascii_pass():
    """Verify that a newline, a tab and letters that are not ASCII are not refused."""
    assert bad_characters({'text': 'line\nnext\tcol مرحبا 🙂'}) == [], 'these can reach a command line'


def test_compact_json_keeps_text_as_it_is():
    """Verify that compact JSON has no spaces and does not escape text beyond ASCII."""
    assert compact({'a': [1, 2], 'b': 'مرحبا'}) == '{"a":[1,2],"b":"مرحبا"}', 'compact and unescaped'


def test_canonical_compares_json_values():
    """Verify that key order, spacing and how a number is written never matter, and a value of another type differs."""
    assert canonical({'a': 1, 'b': [2, 3]}) == canonical({'b': [2, 3], 'a': 1}), 'key order does not matter'
    assert canonical({'n': 2}) == canonical({'n': 2.0}), '2.0 is the same number as 2'
    assert canonical({'n': 1}) != canonical({'n': True}), 'true never equals 1'
    assert canonical({'n': 0}) != canonical({'n': False}), 'false never equals 0'
    assert canonical({'n': '1'}) != canonical({'n': 1}), 'a string never equals a number'
    assert canonical({'n': 1e3}) == canonical({'n': 1000}), 'a number equals itself however it is written'


def test_size_limit_on_args():
    """Verify that `args` larger than its limit, counted as compact JSON, is refused with both sizes."""
    big = {'text': 'x' * (210 * 1024)}
    assert args_size_problem(big, 64) == 'args: 210 KB, at most 64 KB', args_size_problem(big, 64)
    assert args_size_problem({'text': 'x' * 1000}, 64) is None, 'small args pass'
    assert args_size_problem({'text': 'x' * (64 * 1024 - 20)}, 64) is None, 'args just under the limit pass'


def test_a_pattern_applies_only_to_text():
    """Verify that a value of another type the schema allows is not matched against its pattern."""
    validator = ArgsValidator(obj({'v': {'type': ['string', 'integer'], 'pattern': '^[a-z]+$'}}))
    assert validator.errors({'v': 5}) == [], 'a number is not matched against a pattern'
    assert validator.errors({'v': 'A'}) == ["args.v: 'A' does not match ^[a-z]+$"], 'text still is'


@pytest.mark.parametrize('value', ['not json', '[1, 2]', '"text"'])
def test_a_string_where_an_object_belongs_is_named_plainly(value):
    """Verify that a string that is not JSON for an object, where an object belongs, gets the plain type error."""
    found = ArgsValidator(obj({'limits': obj({'cpu': {'type': 'integer'}})})).errors({'limits': value})
    assert found == ['args.limits: must be an object'], found


def test_the_same_problem_found_twice_is_listed_once():
    """Verify that a problem two parts of a schema both find is one line in the answer."""
    schema = obj({'v': {'allOf': [{'type': 'string', 'maxLength': 3}, {'type': 'string', 'maxLength': 3}]}})
    assert ArgsValidator(schema).errors({'v': 'abcd'}) == ['args.v: must be at most 3 characters'], 'listed once'


def test_a_kind_of_problem_with_no_line_of_its_own_keeps_the_library_message():
    """Verify that a mismatch the layer has no wording for, such as `multipleOf`, is shown with the schema's message."""
    found = ArgsValidator(obj({'v': {'type': 'integer', 'multipleOf': 5}})).errors({'v': 7})
    assert found == ['args.v: 7 is not a multiple of 5'], found


def test_a_schema_that_is_true_or_false_needs_no_closing():
    """Verify that a sub-schema written as `true` or `false` passes the startup check, having no fields to close."""
    schema = obj({'anything': True, 'nothing': {'type': 'array', 'items': False}})
    assert schema_problems(schema, 'x.y') == [], schema_problems(schema, 'x.y')


def test_objects_in_prefix_items_are_closed_too():
    """Verify that an object schema in an array's `prefixItems` must be closed as well."""
    schema = obj({'pair': {'type': 'array', 'prefixItems': [{'type': 'string'}, {'type': 'object', 'properties': {}}]}})
    assert schema_problems(schema, 'x.y') == ['x.y: args.pair.prefixItems[1] sets no additionalProperties: false']
