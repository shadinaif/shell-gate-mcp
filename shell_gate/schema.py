"""Argument schemas: the startup checks, matching with RE2, the layer's own error lines and the value checks."""
import json
from collections.abc import Iterator
from functools import lru_cache
from typing import Any

import re2
from jsonschema import Draft202012Validator, ValidationError, validators
from jsonschema.exceptions import SchemaError

from shell_gate.names import ARG_NAME

LINE = 300
MOST_ERRORS = 10
TYPE_NAMES = {'integer': 'an integer', 'string': 'a string', 'boolean': 'a boolean', 'array': 'an array',
              'object': 'an object', 'number': 'a number', 'null': 'null'}


@lru_cache(maxsize=1024)
def compile_pattern(pattern: str) -> Any:
    """Compile a pattern with RE2, which never backtracks.

    Args:
        pattern: The pattern, in the RE2 syntax.

    Returns:
        The compiled pattern.

    Raises:
        re2.error: When RE2 cannot compile it.
    """
    return re2.compile(pattern)


def _re2_pattern(validator: Any, pattern: str, instance: Any, schema: Any) -> Iterator[ValidationError]:
    """Check the `pattern` keyword with RE2 in place of Python's own regular expressions.

    Args:
        validator: The validator running the check.
        pattern: The keyword's pattern.
        instance: The value checked; only text is matched.
        schema: The schema the keyword sits in, which the check does not need.

    Yields:
        One error when the text does not match; nothing for a match or a value that is not text.
    """
    del schema
    if not validator.is_type(instance, 'string'):
        return
    if not compile_pattern(pattern).search(instance):
        yield ValidationError(f'{instance!r} does not match {pattern!r}')


Re2Validator: Any = validators.extend(  # type: ignore[no-untyped-call]
    Draft202012Validator, {'pattern': _re2_pattern},
)


def compact(value: Any) -> str:
    """Return a value as compact JSON, with text beyond ASCII as it is.

    Args:
        value: The value to write.

    Returns:
        The JSON text.
    """
    return json.dumps(value, separators=(',', ':'), ensure_ascii=False)


def _normal(value: Any) -> Any:
    """Return a value with every whole float turned into an int, so `1.0` and `1` write the same.

    Args:
        value: A value decoded from JSON.

    Returns:
        The value, normalised.
    """
    if isinstance(value, (bool, str)) or value is None:
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, dict):
        return {key: _normal(item) for key, item in value.items()}
    return [_normal(item) for item in value]


def canonical(value: Any) -> str:
    """Return a value as JSON that compares equal for the same value, however its keys and numbers were written.

    Args:
        value: A value decoded from JSON.

    Returns:
        The JSON text, with sorted keys and whole floats written as ints.
    """
    return json.dumps(_normal(value), sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def args_size_problem(args: Any, limit_kb: int) -> str | None:
    """Return the error for `args` larger than its limit, counted as compact JSON, or None.

    Args:
        args: The arguments as the client sent them.
        limit_kb: The largest size allowed, in KB.

    Returns:
        The error, or None when `args` fits.
    """
    size = len(compact(args).encode('utf-8', errors='surrogatepass'))
    if size <= limit_kb * 1024:
        return None
    return f'args: {round(size / 1024)} KB, at most {limit_kb} KB'


def _where(path: Any) -> str:
    """Return where in `args` a value sits, as `args.name[0]`.

    Args:
        path: The keys and indexes from `args` down to the value.

    Returns:
        The place.
    """
    text = 'args'
    for part in path:
        text += f'[{part}]' if isinstance(part, int) else f'.{part}'
    return text


def _surrogate(text: str) -> str | None:
    """Return the first lone surrogate in a text as its escape, or None.

    Args:
        text: The text to check.

    Returns:
        The escape, or None when the text holds none.
    """
    for char in text:
        if 0xD800 <= ord(char) <= 0xDFFF:
            return f'\\u{ord(char):04x}'
    return None


def _string_problem(text: str) -> str | None:
    """Return what is wrong with a text, a NUL or a lone surrogate, or None.

    Args:
        text: The text to check.

    Returns:
        The problem, or None when the text has none.
    """
    if '\x00' in text:
        return 'holds a NUL character (\\u0000)'
    surrogate = _surrogate(text)
    if surrogate:
        return f'holds a lone surrogate ({surrogate})'
    return None


def bad_characters(args: Any, path: tuple[Any, ...] = ()) -> list[str]:
    """Name every string in `args`, nested ones included, that holds a NUL or a lone surrogate.

    Args:
        args: The arguments, or a part of them while the search goes down.
        path: Where in `args` that part sits; empty for `args` itself.

    Returns:
        One error for each string or key at fault; none when there are none.
    """
    found: list[str] = []
    if isinstance(args, str):
        problem = _string_problem(args)
        if problem:
            found.append(f'{_where(path)}: {problem}')
    elif isinstance(args, dict):
        for key, value in args.items():
            problem = _string_problem(str(key))
            if problem:
                found.append(f'{_where(path)}: a key {problem}')
            found += bad_characters(value, path + (key,))
    elif isinstance(args, list):
        for index, value in enumerate(args):
            found += bad_characters(value, path + (index,))
    return found


def _cut(text: str, room: int = 120) -> str:
    """Return a text cut to its first characters, with how long it was.

    Args:
        text: The text.
        room: The most characters kept.

    Returns:
        The text, cut when it is longer than `room`.
    """
    return text if len(text) <= room else text[:room] + f'... [{len(text):,} characters]'


def _allowed(prefix: str, names: list[str]) -> str:
    """Return a line that lists names, ending with how many more when they do not all fit.

    Args:
        prefix: What the line starts with.
        names: The names to list.

    Returns:
        The line, at most 300 characters.
    """
    listed = ', '.join(names)
    if len(prefix) + len(listed) <= LINE:
        return prefix + listed
    shown: list[str] = []
    for name in names:  # pragma: no branch - the whole list did not fit above, so some name always overflows
        tail = f' and {len(names) - len(shown) - 1} more'
        if len(prefix) + len(', '.join(shown + [name])) + len(tail) + 1 > LINE:
            break
        shown.append(name)
    return prefix + ', '.join(shown) + f', and {len(names) - len(shown)} more'


def _value_text(value: Any) -> str:
    """Return a value as an error shows it, cut short.

    Args:
        value: The value.

    Returns:
        The value as text, or JSON when it is not text, cut at 80 characters.
    """
    return _cut(value if isinstance(value, str) else compact(value), 80)


class ArgsValidator:
    """Checks `args` against a command's schema, with every pattern matched by RE2, in the layer's own words."""

    def __init__(self, schema: dict[str, Any]) -> None:
        """Prepare a validator for a schema the startup checks accepted.

        Args:
            schema: The command's `args` schema.
        """
        self.schema = schema
        self.validator = Re2Validator(schema)

    def errors(self, args: Any) -> list[str]:
        """Return one line for each problem, at most 10, each at most 300 characters.

        Args:
            args: The arguments as the client sent them.

        Returns:
            The errors, shallowest first; none when `args` passes.
        """
        lines: list[str] = []
        for error in sorted(self.validator.iter_errors(args), key=self._order):
            for line in self._lines(error):
                if line not in lines:
                    lines.append(line[:LINE])
        return lines[:MOST_ERRORS]

    @staticmethod
    def _order(error: ValidationError) -> tuple[int, str, int]:
        """Return where an error sorts: the shallowest first, then by place, then by kind.

        Args:
            error: The schema error.

        Returns:
            The sort key: depth, place, then kind.
        """
        rank = {'type': 0, 'additionalProperties': 1, 'required': 2}.get(str(error.validator), 3)
        return (len(error.absolute_path), _where(error.absolute_path), rank)

    @staticmethod
    def _lines(error: ValidationError) -> list[str]:
        """Return the lines that say an error in the layer's own words.

        Args:
            error: The schema error.

        Returns:
            The lines.
        """
        where = _where(error.absolute_path)
        kind, instance = error.validator, error.instance
        value: Any = error.validator_value
        schema = error.schema if isinstance(error.schema, dict) else {}
        if kind == 'additionalProperties' and isinstance(instance, dict):
            allowed = sorted(schema.get('properties', {}))
            return [_allowed(f"{where}: unknown argument '{key}'; allowed: ", allowed)
                    for key in instance if key not in allowed]
        if kind == 'required' and isinstance(instance, dict):
            return [f"{where}: missing required argument '{name}'" for name in value if name not in instance]
        if kind == 'type':
            expected = value if isinstance(value, str) else value[0]
            if expected == 'object' and isinstance(instance, str):
                try:
                    parsed = json.loads(instance)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict):
                    return [f'{where}: must be an object, not a string holding JSON']
            return [f'{where}: must be {TYPE_NAMES.get(expected, expected)}']
        simple = {
            'pattern': lambda: f"{where}: '{_value_text(instance)}' does not match {value}",
            'maximum': lambda: f'{where}: must be at most {value}',
            'minimum': lambda: f'{where}: must be at least {value}',
            'exclusiveMaximum': lambda: f'{where}: must be below {value}',
            'exclusiveMinimum': lambda: f'{where}: must be above {value}',
            'maxLength': lambda: f'{where}: must be at most {value} characters',
            'minLength': lambda: f'{where}: must be at least {value} characters',
            'maxItems': lambda: f'{where}: must hold at most {value} items',
            'minItems': lambda: f'{where}: must hold at least {value} items',
            'enum': lambda: _allowed(f'{where}: must be one of ', [repr(item) for item in value]),
            'const': lambda: f'{where}: must be {value!r}',
            'uniqueItems': lambda: f'{where}: must hold each item once',
        }
        if kind in simple:
            return [simple[kind]()]
        return [f'{where}: {_cut(error.message, 200)}']


def _walk(schema: Any, path: str, where: str, found: list[str]) -> None:
    """Add the problems of one part of a schema, and of the parts below it, to a list.

    Args:
        schema: The part of the schema.
        path: Where the part sits, as `args.name.items`.
        where: The command whose schema it is, as the problems name it.
        found: The problems found so far; new ones are added to it.
    """
    if not isinstance(schema, dict):
        return
    if 'pattern' in schema and isinstance(schema['pattern'], str):
        try:
            compile_pattern(schema['pattern'])
        except re2.error as error:
            found.append(f"{where}: {path}: pattern '{schema['pattern']}' is not one RE2 can compile: {error}")
    is_object = schema.get('type') == 'object' or 'properties' in schema
    if is_object:
        if schema.get('additionalProperties') is not False:
            found.append(f'{where}: {path} sets no additionalProperties: false')
        if 'patternProperties' in schema:
            found.append(f'{where}: {path} uses patternProperties, which accepts keys the schema never lists')
        for name, child in (schema.get('properties') or {}).items():
            _walk(child, f'{path}.{name}', where, found)
    if 'items' in schema:
        _walk(schema['items'], f'{path}.items', where, found)
    for index, child in enumerate(schema.get('prefixItems') or []):
        _walk(child, f'{path}.prefixItems[{index}]', where, found)


def schema_problems(schema: Any, where: str) -> list[str]:
    """Return every reason a command's `args` schema is refused at startup.

    Args:
        schema: The command's `args` schema.
        where: The command whose schema it is, as the problems name it.

    Returns:
        The problems; none when the schema is accepted.
    """
    if not isinstance(schema, dict) or schema.get('type') != 'object':
        return [f'{where}: args must be an object schema']
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as error:
        return [f'{where}: args is not a valid JSON Schema: {_cut(error.message.splitlines()[0], 200)}']
    found: list[str] = []
    for name in schema.get('properties') or {}:
        if not ARG_NAME.match(str(name)):
            found.append(f"{where}: argument name '{name}' must match ^[a-z][a-z0-9_]*$")
    _walk(schema, 'args', where, found)
    return found
