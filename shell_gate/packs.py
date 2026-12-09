"""Command packs on disk: loaded, checked against every folder and file rule, and hashed against `packs.lock`."""
from __future__ import annotations

import hashlib
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from shell_gate.config import Config
from shell_gate.names import ENV_NAME, NAME_PART, is_command_name
from shell_gate.schema import schema_problems
from shell_gate.yamlio import Problems, Section, YamlFileError, load_file

SEMVER = re.compile(r'(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?\Z')
SPDX = re.compile(r'[A-Za-z0-9.+-]+( (AND|OR|WITH) [A-Za-z0-9.+-]+)*\Z')
PLACEHOLDER = re.compile(r'\{([a-z][a-z0-9_]*)\}')
GUARD_LINE = re.compile(r'^USED_BY = UsedBy\(__file__\)\s*$', re.MULTILINE)
RESERVED_ENV = ('HOME', 'PATH', 'LAYER_COMMAND')


@dataclass(frozen=True)
class Command:
    """One command, as its `command.yaml` defines it."""

    name: str
    folder: Path
    description: str
    execution: str
    timeout_s: int | None
    schema: dict[str, Any]
    exec: tuple[str, ...] | None
    script: str | None
    validate: str | None
    max_args_kb: int | None


@dataclass
class Pack:
    """One installed pack and what was found in it."""

    name: str
    folder: Path
    version: str = ''
    description: str = ''
    max_args_kb: int | None = None
    validator_env: tuple[str, ...] = ()
    problems: list[str] = field(default_factory=list)
    refused: str | None = None
    commands: dict[str, Command] = field(default_factory=dict)
    broken: dict[str, list[str]] = field(default_factory=dict)
    hash: str = ''


@dataclass
class Catalog:
    """Every pack in `commands/`, with every problem found."""

    packs: dict[str, Pack]
    problems: list[str]

    def all_problems(self) -> list[str]:
        """Problems of `commands/` itself, of each pack, and of each broken command."""
        found = list(self.problems)
        for pack in self.packs.values():
            found.extend(pack.problems)
            if pack.refused:
                found.append(pack.refused)
            for messages in pack.broken.values():
                found.extend(messages)
        return found


def pack_hash(folder: Path) -> str:
    """A hash of the whole pack folder: every file's path and content, in a fixed order."""
    digest = hashlib.sha256()
    for path in sorted(_files(folder), key=lambda p: p.relative_to(folder).as_posix()):
        digest.update(path.relative_to(folder).as_posix().encode() + b'\0')
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return f'sha256:{digest.hexdigest()}'


def _files(folder: Path) -> list[Path]:
    result = []
    for root, dirs, names in os.walk(folder):
        dirs.sort()
        for name in sorted(names):
            path = Path(root) / name
            if path.is_file() and not path.is_symlink():
                result.append(path)
    return result


def read_lock(path: Path) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Load `packs.lock`; a missing file is an empty lock only when `commands/` holds no pack."""
    if not path.exists():
        return {}, []
    try:
        data = load_file(path)
    except YamlFileError as error:
        return {}, [str(error)]
    if data is None:
        return {}, []
    if not isinstance(data, dict):
        return {}, [f'{path}: must be a mapping of pack names']
    entries: dict[str, dict[str, Any]] = {}
    problems = []
    for name, entry in data.items():
        if not isinstance(entry, dict):
            problems.append(f'{path}: entry {name} must be a mapping')
            continue
        unknown = set(entry) - {'source', 'ref', 'commit', 'version', 'hash', 'local'}
        if unknown:
            problems.append(f'{path}: entry {name} has unknown fields: {", ".join(sorted(map(str, unknown)))}')
        if entry.get('local') is not True and not isinstance(entry.get('hash'), str):
            problems.append(f'{path}: entry {name} needs a hash, or local: true')
        entries[str(name)] = entry
    return entries, problems


def _special(path: Path) -> str | None:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        return 'is a symbolic link'
    if stat.S_ISDIR(info.st_mode):
        return None
    if not stat.S_ISREG(info.st_mode):
        return 'is not a folder or a regular file'
    if info.st_nlink > 1:
        return 'has more than one hard link'
    return None


def _one_line(value: Any, where: str, problems: list[str]) -> str:
    if not isinstance(value, str) or not value.strip():
        problems.append(f'{where} is required: one line of text')
        return ''
    if '\n' in value or '\r' in value:
        problems.append(f'{where} must be one line')
    if len(value) > 120:
        problems.append(f'{where} is {len(value)} characters; at most 120')
    return value


def load_pack_yaml(folder: Path, pack: Pack) -> None:
    """Read `pack.yaml` into the pack, recording every problem."""
    path = folder / 'pack.yaml'
    if not path.is_file():
        pack.problems.append(f'pack {folder.name} has no pack.yaml')
        return
    try:
        data = load_file(path)
    except YamlFileError as error:
        pack.problems.append(str(error))
        return
    problems = Problems()
    top = Section(data, f'{folder.name}/pack.yaml', problems)
    name = top.string('name', required=True)
    if name is not None and name != folder.name:
        problems.add(f'{folder.name}/pack.yaml: name {name} must equal the folder name {folder.name}')
    version = top.string('version', required=True)
    if version is not None and not SEMVER.match(version):
        problems.add(f'{folder.name}/pack.yaml: version {version} is not a semantic version')
    pack.description = _one_line(top.raw('description'), f'{folder.name}/pack.yaml: description', problems.items)
    authors = top.string_list('authors', required=True, non_empty=True)
    del authors
    license_id = top.string('license', required=True)
    if license_id is not None and not SPDX.match(license_id):
        problems.add(f'{folder.name}/pack.yaml: license {license_id} is not an SPDX identifier')
    top.string('homepage')
    pack.max_args_kb = top.number('max_args_kb', None)

    def env_check(value: str) -> str | None:
        if not ENV_NAME.match(value):
            return f'{value} must match ^[A-Z][A-Z0-9_]*$'
        if value in RESERVED_ENV or value.startswith('PYTHON'):
            return f'{value} is set by the layer itself'
        return None

    pack.validator_env = tuple(top.string_list('validator_env', env_check))
    top.finish()
    pack.version = version or ''
    pack.problems.extend(problems.items)


def _load_command(name: str, folder: Path) -> Command | list[str]:
    problems: list[str] = []
    try:
        data = load_file(folder / 'command.yaml')
    except YamlFileError as error:
        return [str(error)]
    sink = Problems()
    top = Section(data, f'{name}: command.yaml', sink)
    description = _one_line(top.raw('description'), f'{name}: description', problems)
    execution = top.raw('execution')
    if execution not in ('manual', 'auto'):
        problems.append(f'{name}: execution must be manual or auto')
    timeout_s = top.number('timeout_s', None)
    max_args_kb = top.number('max_args_kb', None)
    schema = top.raw('args')
    if not top.has('args'):
        problems.append(f'{name}: args is required')
    else:
        problems.extend(f'{name}: {problem}' for problem in schema_problems(schema))
    exec_value = top.raw('exec')
    script = top.string('script')
    validate = top.string('validate')
    top.finish()
    problems.extend(sink.items)
    if (exec_value is None) == (script is None):
        problems.append(f'{name}: exactly one of exec and script is required')
    exec_items: tuple[str, ...] | None = None
    if exec_value is not None:
        if not isinstance(exec_value, list) or not exec_value or not all(isinstance(i, str) for i in exec_value):
            problems.append(f'{name}: exec must be a non-empty list of texts')
        else:
            exec_items = tuple(exec_value)
            problems.extend(_placeholder_problems(name, exec_items, schema if isinstance(schema, dict) else {}))
    named = {'command.yaml'}
    for kind, file_name in (('script', script), ('validate', validate)):
        if file_name is None:
            continue
        if '/' in file_name or file_name in ('.', '..'):
            problems.append(f'{name}: {kind} {file_name} must be a plain file name in the command folder')
            continue
        named.add(file_name)
        if not (folder / file_name).is_file() or (folder / file_name).is_symlink():
            problems.append(f'{file_name} named in command.yaml does not exist')
    for entry in sorted(folder.iterdir()):
        if entry.name not in named:
            problems.append(f'{name}: {entry.name} is not named in command.yaml; a command folder holds only its files')
    if problems:
        return problems
    assert isinstance(schema, dict) and isinstance(execution, str) and description
    return Command(name, folder, description, execution, timeout_s, schema, exec_items, script, validate, max_args_kb)


def _placeholder_problems(name: str, items: tuple[str, ...], schema: dict[str, Any]) -> list[str]:
    problems = []
    properties = schema.get('properties', {}) if isinstance(schema.get('properties'), dict) else {}
    required = schema.get('required', []) if isinstance(schema.get('required'), list) else []
    for item in items:
        found = PLACEHOLDER.findall(item)
        if not found:
            continue
        if PLACEHOLDER.fullmatch(item) is None:
            problems.append(f"{name}: placeholder in '{item}' must fill the whole element")
            continue
        arg = found[0]
        spec = properties.get(arg)
        if arg not in required or not isinstance(spec, dict):
            problems.append(f'{name}: placeholder {{{arg}}} must name a required argument the schema defines')
        elif spec.get('type') not in ('string', 'integer', 'boolean'):
            problems.append(f'{name}: placeholder {{{arg}}} must name a string, integer or boolean argument')
    return problems


def _helpers_problems(pack: Pack, folder: Path, command_names: set[str]) -> None:
    for entry in sorted(folder.iterdir()):
        where = f'{pack.name}/_helpers/{entry.name}'
        if entry.is_dir():
            pack.problems.append(f'{where}: _helpers holds only modules and their usage lists')
            continue
        if entry.name == '__init__.py':
            if entry.stat().st_size:
                pack.problems.append(f'{where} must be empty')
            continue
        if entry.suffix == '.yaml':
            if not (folder / (entry.stem + '.py')).is_file():
                pack.problems.append(f'{where} is a usage list for no helper')
            continue
        if entry.suffix != '.py':
            pack.problems.append(f'{where}: _helpers holds only modules and their usage lists')
            continue
        if not GUARD_LINE.search(entry.read_text(encoding='utf-8', errors='replace')):
            pack.problems.append(f'{where} does not declare USED_BY = UsedBy(__file__)')
        usage = folder / (entry.stem + '.yaml')
        if not usage.is_file():
            pack.problems.append(f'{where} has no usage list {entry.stem}.yaml')
            continue
        try:
            listed = load_file(usage)
        except YamlFileError as error:
            pack.problems.append(str(error))
            continue
        if not isinstance(listed, list) or not all(isinstance(n, str) for n in listed):
            pack.problems.append(f'{where[:-3]}.yaml must be a list of command names')
            continue
        for cmd in listed:
            if cmd not in command_names:
                pack.problems.append(f'{where[:-3]}.yaml lists {cmd}, which is not a command of {pack.name}')


def scan_pack(folder: Path, lock: dict[str, dict[str, Any]]) -> Pack:
    """Load one pack folder, checking every rule, and compare it with its `packs.lock` entry."""
    pack = Pack(folder.name, folder)
    if not NAME_PART.match(folder.name):
        pack.problems.append(f'commands/{folder.name}: a pack name starts with a lowercase letter')
        return pack
    for root, dirs, names in os.walk(folder):
        here = Path(root)
        for item in sorted(dirs + names):
            path = here / item
            rel = path.relative_to(folder.parent).as_posix()
            problem = _special(path)
            if problem:
                pack.problems.append(f'commands/{rel} {problem}')
            if item == '__pycache__' or item.endswith('.pyc'):
                pack.problems.append(f'commands/{rel}: compiled Python is refused; a pack holds only its sources')
        dirs[:] = [d for d in dirs if not (here / d).is_symlink()]
    if pack.problems:
        return pack
    load_pack_yaml(folder, pack)
    helpers: Path | None = None
    for entry in sorted(folder.iterdir()):
        if entry.name == 'pack.yaml':
            continue
        if entry.name == '_helpers' and entry.is_dir():
            helpers = entry
            continue
        if not entry.is_dir():
            pack.problems.append(f'commands/{pack.name}/{entry.name}: a namespace holds only pack.yaml and folders')
            continue
        _scan_tree(entry, pack.name, pack)
    if helpers is not None:
        _helpers_problems(pack, helpers, set(pack.commands) | set(pack.broken))
    pack.hash = pack_hash(folder)
    entry_lock = lock.get(pack.name)
    if entry_lock is None:
        pack.refused = f'pack {pack.name} has no entry in packs.lock'
    elif entry_lock.get('local') is not True and entry_lock.get('hash') != pack.hash:
        pack.refused = f'pack {pack.name}: files no longer match packs.lock'
    return pack


def _scan_tree(folder: Path, prefix: str, pack: Pack) -> None:
    name = f'{prefix}.{folder.name}'
    rel = f'commands/{name.replace(".", "/")}'
    if folder.name.startswith('_'):
        if folder.name == '_helpers':
            pack.problems.append(f'{rel}: _helpers lives only at the root of a namespace')
        else:
            pack.problems.append(f'{rel}: no folder starts with _ but a namespace\'s _helpers')
        return
    if not is_command_name(name):
        pack.problems.append(f'{rel}: {folder.name} is not a valid name part')
        return
    entries = sorted(folder.iterdir())
    if (folder / 'command.yaml').is_file():
        if any(e.is_dir() for e in entries):
            pack.problems.append(f'{rel} is both a command and a group')
            return
        loaded = _load_command(name, folder)
        if isinstance(loaded, Command):
            pack.commands[name] = loaded
        else:
            pack.broken[name] = loaded
        return
    for entry in entries:
        if not entry.is_dir():
            pack.problems.append(f'{rel}/{entry.name}: a group holds only folders')
            continue
        _scan_tree(entry, name, pack)


def scan(config: Config) -> Catalog:
    """Load every pack in the instance's `commands/`, checking every rule, and every entry of `packs.lock`."""
    return scan_dir(config.paths.commands)


def scan_dir(commands: Path) -> Catalog:
    """Load every pack in a `commands/` folder, checking every rule, and every entry of its `packs.lock`."""
    problems: list[str] = []
    packs: dict[str, Pack] = {}
    if not commands.exists():
        return Catalog(packs, problems)
    lock, lock_problems = read_lock(commands / 'packs.lock')
    problems.extend(lock_problems)
    for entry in sorted(commands.iterdir()):
        if entry.name == 'packs.lock':
            continue
        if not entry.is_dir() or entry.is_symlink():
            problems.append(f'commands/{entry.name}: the root of commands/ holds only packs and packs.lock')
            continue
        packs[entry.name] = scan_pack(entry, lock)
    for name in lock:
        if name not in packs:
            problems.append(f'packs.lock lists {name}, which has no folder in commands/')
    return Catalog(packs, problems)


def effective_execution(config: Config, command: Command) -> tuple[str, bool]:
    """The execution a command runs with, and whether a local override set it."""
    override = config.execution_overrides.lookup(command.name)
    if override is not None:
        return str(override), True
    return command.execution, False


def effective_max_args_kb(config: Config, pack: Pack, command: Command) -> int:
    """An override beats them all; a command's own beats its pack's, which beats the instance's."""
    override = config.max_args_overrides.lookup(command.name)
    if override is not None:
        return int(override)
    if command.max_args_kb is not None:
        return command.max_args_kb
    if pack.max_args_kb is not None:
        return pack.max_args_kb
    return config.max_args_kb


def override_problems(config: Config, catalog: Catalog) -> list[str]:
    """Every override that names a pack or command that does not exist."""
    problems = []
    commands = {name for pack in catalog.packs.values() for name in list(pack.commands) + list(pack.broken)}
    for kind, overrides in (('execution', config.execution_overrides), ('targets', config.target_overrides),
                            ('max_args_kb', config.max_args_overrides)):
        for name in overrides.packs:
            if name not in catalog.packs:
                problems.append(f'command_overrides.{kind}.packs.{name} names a pack that is not installed')
        for name in overrides.commands:
            if name not in commands:
                problems.append(f'command_overrides.{kind}.commands.{name} names a command that does not exist')
    for pack in catalog.packs.values():
        if pack.max_args_kb is not None and pack.max_args_kb > config.max_args_kb:
            problems.append(
                f'{pack.name}/pack.yaml: max_args_kb {pack.max_args_kb} is above limits.max_args_kb '
                f'{config.max_args_kb}',
            )
        for command in pack.commands.values():
            if command.max_args_kb is not None and command.max_args_kb > config.max_args_kb:
                problems.append(
                    f'{command.name}: max_args_kb {command.max_args_kb} is above limits.max_args_kb '
                    f'{config.max_args_kb}',
                )
    return problems
