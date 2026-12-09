"""YAML 1.2 loading, and the checks every hand-written file shares."""
from __future__ import annotations

import io
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError


class YamlFileError(Exception):
    """A YAML file that cannot be read or parsed."""


def _loader() -> YAML:
    yaml = YAML(typ='safe', pure=True)
    yaml.version = (1, 2)
    return yaml


def loads(text: str | bytes, name: str) -> Any:
    """Parse YAML 1.2 text, so a bare `off` stays the word `off`, never a boolean."""
    try:
        return _loader().load(io.BytesIO(text) if isinstance(text, bytes) else io.StringIO(text))
    except YAMLError as error:
        raise YamlFileError(f'{name}: not valid YAML: {_first_line(str(error))}') from error


def load_file(path: Path) -> Any:
    """Read and parse one YAML file, naming it in any error."""
    try:
        data = path.read_bytes()
    except OSError as error:
        raise YamlFileError(f'{path}: cannot be read: {error.strerror}') from error
    return loads(data, str(path))


def dump(data: Any) -> str:
    """Write plain data as block-style YAML, for the files the layer writes itself."""
    yaml = YAML(typ='safe', pure=True)
    yaml.default_flow_style = False
    out = io.StringIO()
    yaml.dump(data, out)
    return out.getvalue()


def _first_line(text: str) -> str:
    return ' '.join(text.split())[:300]


class Problems:
    """Collects every problem found, so a check reports all of them at once rather than the first."""

    def __init__(self) -> None:
        self.items: list[str] = []

    def add(self, message: str) -> None:
        """Record one problem."""
        self.items.append(message)

    def __bool__(self) -> bool:
        return bool(self.items)


class Section:
    """A mapping read field by field, refusing unknown fields and wrong types, every problem recorded."""

    def __init__(self, data: Any, where: str, problems: Problems) -> None:
        self.where = where
        self.problems = problems
        self.ok = isinstance(data, dict)
        self.data: dict[Any, Any] = data if isinstance(data, dict) else {}
        if not self.ok:
            problems.add(f'{where} must be a mapping')
        self.seen: set[str] = set()

    def _name(self, key: str) -> str:
        return f'{self.where}.{key}' if self.where else key

    def has(self, key: str) -> bool:
        """Whether the field is present."""
        return key in self.data

    def raw(self, key: str) -> Any:
        """The field's value, unchecked, marked as known."""
        self.seen.add(key)
        return self.data.get(key)

    def string(self, key: str, *, required: bool = False, default: str | None = None) -> str | None:
        """A text field."""
        self.seen.add(key)
        if key not in self.data:
            if required:
                self.problems.add(f'{self._name(key)} is required')
            return default
        value = self.data[key]
        if not isinstance(value, str) or not value:
            self.problems.add(f'{self._name(key)} must be a non-empty text')
            return default
        return value

    def number(self, key: str, default: int | None, *, maximum: int | None = None,
               required: bool = False) -> int | None:
        """A whole number of at least 1, and at most `maximum` when one is given."""
        self.seen.add(key)
        if key not in self.data:
            if required:
                self.problems.add(f'{self._name(key)} is required')
            return default
        value = self.data[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            self.problems.add(f'{self._name(key)} must be a whole number of at least 1')
            return default
        if maximum is not None and value > maximum:
            self.problems.add(f'{self._name(key)} must be at most {maximum}')
            return default
        return value

    def mapping(self, key: str, *, required: bool = False) -> Section | None:
        """A nested mapping."""
        self.seen.add(key)
        if key not in self.data:
            if required:
                self.problems.add(f'{self._name(key)} is required')
            return None
        section = Section(self.data[key], self._name(key), self.problems)
        return section if section.ok else None

    def string_list(self, key: str, check: Callable[[str], str | None] | None = None,
                    *, required: bool = False, non_empty: bool = False) -> list[str]:
        """A list of texts, each passed through `check`, which returns a problem or None."""
        self.seen.add(key)
        if key not in self.data:
            if required:
                self.problems.add(f'{self._name(key)} is required')
            return []
        value = self.data[key]
        if not isinstance(value, list):
            self.problems.add(f'{self._name(key)} must be a list')
            return []
        if non_empty and not value:
            self.problems.add(f'{self._name(key)} must not be empty')
        result: list[str] = []
        for item in value:
            if not isinstance(item, (str, int)) or isinstance(item, bool):
                self.problems.add(f'{self._name(key)}: {item!r} must be a text')
                continue
            text = str(item)
            problem = check(text) if check else None
            if problem:
                self.problems.add(f'{self._name(key)}: {problem}')
                continue
            if text in result:
                self.problems.add(f'{self._name(key)}: {text} is listed twice')
                continue
            result.append(text)
        return result

    def keys(self) -> list[str]:
        """Every key of the mapping, in order, all marked as known; a key that is not text is refused."""
        result = []
        for key in self.data:
            if not isinstance(key, str):
                self.problems.add(f'{self.where}: key {key!r} must be a text')
                continue
            self.seen.add(key)
            result.append(key)
        return result

    def finish(self) -> None:
        """Refuse every field nobody asked for."""
        for key in self.data:
            if key not in self.seen:
                self.problems.add(f'{self._name(str(key))} is not a known field')
