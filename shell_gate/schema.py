"""Argument schemas: checked when a pack loads, and applied to every call with RE2 patterns."""
from __future__ import annotations

import json
from collections.abc import Iterator
from decimal import Decimal
from functools import lru_cache
from typing import Any

import re2
from jsonschema import Draft202012Validator, ValidationError, validators
from jsonschema.exceptions import SchemaError

from shell_gate.names import ARG_NAME

MAX_ERROR = 300


class PatternError(Exception):
    """A pattern RE2 cannot compile."""


@lru_cache(maxsize=1024)
def compile_pattern(pattern: str) -> Any:
    """Compile a schema pattern with RE2, which never backtracks; refuse what RE2 cannot compile."""
    try:
        return re2.compile(pattern)
    except re2.error as error:
        raise PatternError(f'pattern {pattern!r} is not one RE2 compiles: {error}') from error


def _re2_pattern(validator: Any, pattern: str, instance: Any, schema: Any) -> Iterator[ValidationError]:
    del schema
    if validator.is_type(instance, 'string') and not compile_pattern(pattern).search(instance):
        yield ValidationError(f'{_short(instance)} does not match {pattern}')


ArgsValidator: Any = validators.extend(  # type: ignore[no-untyped-call]
    Draft202012Validator, {'pattern': _re2_pattern},
)


def _short(value: Any, limit: int = 60) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + '...'


def schema_problems(schema: Any) -> list[str]:
    """Every reason an `args` schema is refused at load: invalid, open at some level, or a pattern RE2 refuses."""
    if not isinstance(schema, dict):
        return ['args must be a JSON Schema object']
    problems = []
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as error:
        problems.append(f'args is not a valid JSON Schema: {error.message}')
    if schema.get('type') != 'object':
        problems.append('args must have type: object')
    for name in schema.get('properties', {}) if isinstance(schema.get('properties'), dict) else {}:
        if not ARG_NAME.match(str(name)):
            problems.append(f"argument name '{name}' must match ^[a-z][a-z0-9_]*$")
    _walk(schema, 'args', problems)
    return problems


def _walk(node: Any, where: str, problems: list[str]) -> None:
    if isinstance(node, list):
        for index, item in enumerate(node):
            _walk(item, f'{where}[{index}]', problems)
        return
    if not isinstance(node, dict):
        return
    if 'patternProperties' in node:
        problems.append(f'{where} uses patternProperties, which accepts keys the schema never lists')
    is_object = node.get('type') == 'object' or (isinstance(node.get('type'), list) and 'object' in node['type'])
    if (is_object or 'properties' in node) and node.get('additionalProperties') is not False:
        problems.append(f'{where} must set additionalProperties: false')
    pattern = node.get('pattern')
    if isinstance(pattern, str):
        try:
            compile_pattern(pattern)
        except PatternError as error:
            problems.append(f'{where}: {error}')
    for key, value in node.items():
        if key in ('properties', '$defs', 'definitions', 'dependentSchemas') and isinstance(value, dict):
            for name, sub in value.items():
                _walk(sub, f'{where}.{name}', problems)
        elif key in ('items', 'additionalItems', 'contains', 'not', 'if', 'then', 'else', 'propertyNames',
                     'additionalProperties', 'unevaluatedItems', 'unevaluatedProperties'):
            _walk(value, f'{where}.{key}', problems)
        elif key in ('allOf', 'anyOf', 'oneOf', 'prefixItems'):
            _walk(value, f'{where}.{key}', problems)


def cut(line: str) -> str:
    """Keep a refusal line within 300 characters, saying it was cut."""
    return line if len(line) <= MAX_ERROR else line[:MAX_ERROR - 3] + '...'


def _path(error: ValidationError) -> str:
    parts = ['args']
    for part in error.absolute_path:
        parts.append(f'[{part}]' if isinstance(part, int) else f'.{part}')
    return ''.join(parts)


def _listed(names: list[str], limit: int = 8) -> str:
    if len(names) <= limit:
        return ', '.join(names)
    return ', '.join(names[:limit]) + f' and {len(names) - limit} more'


def args_errors(schema: dict[str, Any], args: Any) -> list[str]:
    """Every way `args` fails the command's schema, one short line each, written by the layer."""
    lines: list[str] = []
    validator = ArgsValidator(schema)
    for error in sorted(validator.iter_errors(args), key=lambda e: list(map(str, e.absolute_path))):
        where = _path(error)
        if error.validator == 'additionalProperties' and isinstance(error.instance, dict):
            allowed = sorted(error.schema.get('properties', {}))
            for extra in sorted(set(error.instance) - set(allowed)):
                lines.append(f"{where}: unknown argument '{extra}'; allowed: {_listed(allowed) or 'none'}")
        elif error.validator == 'required':
            missing = [name for name in error.validator_value if name not in error.instance]
            for name in missing:
                lines.append(f"{where}: missing required argument '{name}'")
        elif error.validator == 'type' and isinstance(error.instance, str) and error.validator_value in (
                'object', 'array'):
            lines.append(f'{where}: must be a JSON {error.validator_value}, not a string holding one')
        else:
            lines.append(f'{where}: {error.message}')
    return [cut(line) for line in lines]


def bad_characters(args: Any, where: str = 'args') -> list[str]:
    """Every string in `args`, keys included, holding a NUL or a lone surrogate, which no command line can carry."""
    found: list[str] = []
    if isinstance(args, str):
        for char in args:
            if char == '\x00':
                found.append(f'{where}: holds a NUL character, \\u0000, which no command line can carry')
                break
            if '\ud800' <= char <= '\udfff':
                found.append(f'{where}: holds a lone surrogate, \\u{ord(char):04x}, which UTF-8 cannot write')
                break
    elif isinstance(args, dict):
        for key, value in args.items():
            found.extend(bad_characters(key, f'{where} key'))
            found.extend(bad_characters(value, f'{where}.{key}' if isinstance(key, str) else where))
    elif isinstance(args, list):
        for index, item in enumerate(args):
            found.extend(bad_characters(item, f'{where}[{index}]'))
    return [cut(line) for line in found]


def canonical(value: Any) -> Any:
    """
    A hashable form of a JSON value in which two values are equal exactly when they are the same JSON value.

    Key order never matters, a number equals the same number however it is written, and a value of another type
    never equals it, so `true` never equals `1`.
    """
    if isinstance(value, bool):
        return ('bool', value)
    if isinstance(value, (int, float)):
        return ('num', Decimal(repr(value)).normalize() if isinstance(value, float) else Decimal(value).normalize())
    if isinstance(value, str):
        return ('str', value)
    if value is None:
        return ('null',)
    if isinstance(value, list):
        return ('list', tuple(canonical(item) for item in value))
    if isinstance(value, dict):
        return ('dict', tuple(sorted((key, canonical(item)) for key, item in value.items())))
    raise TypeError(f'not a JSON value: {type(value).__name__}')


def compact(value: Any) -> str:
    """Compact JSON, with text that is not ASCII sent as it is, never escaped."""
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
