"""The packs in `commands/`: the startup checks, `packs.lock`, the pack hash and the lookups made on every call."""
import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shell_gate.config import is_whole, one_line
from shell_gate.names import ENV_NAME, NAME_RULE, name_problem
from shell_gate.packs.schema import schema_problems
from shell_gate.yamlio import YamlError, load_file, loads

GUARD = 'USED_BY = UsedBy(__file__)'
COMPILED = 'compiled Python is refused; validators run with python -B'
COMMAND_FIELDS = ('description', 'execution', 'timeout_s', 'args', 'exec', 'script', 'validate', 'max_args_kb')
PACK_FIELDS = ('name', 'version', 'description', 'authors', 'license', 'homepage', 'max_args_kb', 'validator_env')
PLACEHOLDER = re.compile(r'\{([a-z][a-z0-9_]*)\}')
SEMVER = re.compile(r'^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)'
                    r'(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$')
SPDX = frozenset((
    '0BSD', 'AFL-3.0', 'AGPL-3.0-only', 'AGPL-3.0-or-later', 'Apache-1.1', 'Apache-2.0', 'Artistic-2.0',
    'BSD-1-Clause', 'BSD-2-Clause', 'BSD-2-Clause-Patent', 'BSD-3-Clause', 'BSD-3-Clause-Clear', 'BSD-4-Clause',
    'BSL-1.0', 'CC-BY-4.0', 'CC-BY-SA-4.0', 'CC0-1.0', 'CDDL-1.0', 'CDDL-1.1', 'CECILL-2.1', 'EPL-1.0', 'EPL-2.0',
    'EUPL-1.1', 'EUPL-1.2', 'GPL-2.0-only', 'GPL-2.0-or-later', 'GPL-3.0-only', 'GPL-3.0-or-later', 'ISC',
    'LGPL-2.0-only', 'LGPL-2.0-or-later', 'LGPL-2.1-only', 'LGPL-2.1-or-later', 'LGPL-3.0-only', 'LGPL-3.0-or-later',
    'LPPL-1.3c', 'MIT', 'MIT-0', 'MPL-1.1', 'MPL-2.0', 'MS-PL', 'MS-RL', 'MulanPSL-2.0', 'NCSA', 'ODbL-1.0', 'OFL-1.1',
    'OSL-3.0', 'PostgreSQL', 'Python-2.0', 'Unicode-3.0', 'Unlicense', 'UPL-1.0', 'Vim', 'W3C', 'WTFPL', 'X11',
    'Zlib', 'ZPL-2.1',
))
RESERVED_ENV = ('HOME', 'PATH', 'LAYER_COMMAND')


class PackError(Exception):
    """A pack, or `packs.lock`, that cannot be read."""

    def __init__(self, problems: list[str]) -> None:
        """Keep the problems, and use them, one on each line, as the message.

        Args:
            problems: Every problem found.
        """
        super().__init__('\n'.join(problems))
        self.problems = problems


@dataclass(frozen=True)
class PackMeta:
    """A pack's `pack.yaml`."""

    name: str
    version: str
    description: str
    authors: tuple[str, ...]
    license: str
    homepage: str | None
    max_args_kb: int | None
    validator_env: tuple[str, ...]


@dataclass(frozen=True)
class Command:  # pylint: disable=too-many-instance-attributes
    """A command's `command.yaml`, checked."""

    name: str
    pack: str
    folder: Path
    pack_folder: Path
    description: str
    execution: str
    timeout_s: int | None
    args: dict[str, Any]
    exec: tuple[str, ...] | None
    script: str | None
    validate: str | None
    max_args_kb: int | None
    manifest_hash: str


@dataclass
class Lookup:
    """What a command name finds: `missing`, `refused`, `broken` or `ok`, with the reason or the command."""

    name: str
    status: str
    reason: str = ''
    command: Command | None = None
    meta: PackMeta | None = None
    pack_hash: str = ''


@dataclass(frozen=True)
class PackListing:
    """One line of `list_packs`."""

    name: str
    count: int
    description: str
    refused: str | None


def _sha(data: bytes) -> str:
    """Return the SHA-256 of some bytes, as `sha256:` and the hex digest.

    Args:
        data: The bytes.

    Returns:
        The digest.
    """
    return 'sha256:' + hashlib.sha256(data).hexdigest()


def pack_hash(folder: Path) -> str:
    """Return a hash of a whole pack folder: every path, its kind, its mode and its content.

    Args:
        folder: The pack folder.

    Returns:
        `sha256:` and the hex digest.
    """
    digest = hashlib.sha256()
    for root, folders, files in os.walk(folder):
        folders.sort()
        for name in sorted(folders + files):
            path = Path(root) / name
            relative = path.relative_to(folder).as_posix()
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                digest.update(f'link {relative} {os.readlink(path)}\n'.encode())
            elif stat.S_ISDIR(info.st_mode):
                digest.update(f'dir {relative}\n'.encode())
            elif stat.S_ISREG(info.st_mode):
                content = hashlib.sha256(path.read_bytes()).hexdigest()
                executable = 'x' if info.st_mode & 0o111 else '-'
                digest.update(f'file {relative} {executable} {content}\n'.encode())
            else:
                digest.update(f'other {relative}\n'.encode())
    return 'sha256:' + digest.hexdigest()


def read_lock(commands: Path) -> dict[str, dict[str, Any]]:
    """Return `packs.lock`, or no entry at all when it does not exist.

    Args:
        commands: The `commands/` folder that holds `packs.lock`.

    Returns:
        The entries, by pack name.

    Raises:
        PackError: When the file does not load, or is not a mapping of packs to entries.
    """
    path = commands / 'packs.lock'
    if not path.exists():
        return {}
    try:
        data = load_file(path)
    except (YamlError, OSError) as error:
        raise PackError([f'packs.lock does not load: {error}']) from error
    if data is None:
        return {}
    if not isinstance(data, dict) or not all(isinstance(entry, dict) for entry in data.values()):
        raise PackError(['packs.lock does not load: it must map each pack to its entry'])
    return {str(name): entry for name, entry in data.items()}


def lock_refusal(folder: Path, lock: dict[str, dict[str, Any]]) -> str | None:
    """Return why a pack is refused by the lock, or None.

    Args:
        folder: The pack folder; its name is its entry in the lock.
        lock: The entries of `packs.lock`, by pack.

    Returns:
        The refusal, or None when the lock accepts the pack.
    """
    entry = lock.get(folder.name)
    if entry is None:
        return 'no entry in packs.lock'
    if not entry.get('local') and entry.get('hash') != pack_hash(folder):
        return 'files no longer match packs.lock'
    return None


def _kind(path: Path, rel: str) -> str | None:
    """Return why an entry of `commands/` is refused for what it is, or None for a folder or a plain file.

    Args:
        path: The entry.
        rel: The entry relative to `commands/`, as the problem names it.

    Returns:
        The problem, or None.
    """
    info = path.lstat()
    kinds = ((stat.S_ISLNK, 'a symbolic link'), (stat.S_ISFIFO, 'a pipe'), (stat.S_ISSOCK, 'a socket'),
             (stat.S_ISCHR, 'a device'), (stat.S_ISBLK, 'a device'))
    for test, words in kinds:
        if test(info.st_mode):
            return f'{rel}: {words}; commands/ holds only folders and regular files'
    if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
        return f'{rel}: has {info.st_nlink} hard links; a file in commands/ has exactly one'
    return None


def load_meta(folder: Path, max_args_kb: int) -> tuple[PackMeta | None, list[str]]:
    """Read and check a pack's `pack.yaml`.

    Args:
        folder: The pack folder.
        max_args_kb: The instance's `limits.max_args_kb`; no pack or command may set more.

    Returns:
        The pack, or None when it is refused, and every problem found.
    """
    pack = folder.name
    path = folder / 'pack.yaml'
    if not path.is_file():
        return None, [f'{pack}: no pack.yaml']
    try:
        data = load_file(path)
    except YamlError as error:
        return None, [f'{pack}: pack.yaml does not load: {error}']
    if not isinstance(data, dict):
        return None, [f'{pack}: pack.yaml must be a mapping']
    problems = [f"{pack}: unknown field '{key}' in pack.yaml" for key in data if key not in PACK_FIELDS]
    problems += [f'{pack}: pack.yaml needs {key}' for key in ('name', 'version', 'description', 'authors', 'license')
                 if key not in data]
    if 'name' in data and data['name'] != pack:
        problems.append(f"{pack}: pack.yaml name '{data['name']}' does not match the folder name")
    if 'version' in data and not SEMVER.match(str(data['version'])):
        problems.append(f"{pack}: version '{data['version']}' is not a semantic version")
    if 'license' in data and not (data['license'] in SPDX or str(data['license']).startswith('LicenseRef-')):
        problems.append(f"{pack}: license '{data['license']}' is not an SPDX license identifier")
    if 'description' in data and not one_line(data['description']):
        problems.append(f'{pack}: description must be one line of at most 120 characters')
    authors = data.get('authors')
    if 'authors' in data and not (isinstance(authors, list) and authors and
                                  all(isinstance(author, str) for author in authors)):
        problems.append(f'{pack}: authors must be a list of names')
    if 'homepage' in data and not isinstance(data['homepage'], str):
        problems.append(f'{pack}: homepage must be text')
    problems += _limit(data, pack, max_args_kb)
    env = data.get('validator_env', [])
    if not isinstance(env, list):
        problems.append(f'{pack}: validator_env must be a list of variable names')
        env = []
    seen: set[str] = set()
    for name in env:
        if not isinstance(name, str) or not ENV_NAME.match(name):
            problems.append(f"{pack}: validator_env name '{name}' must match ^[A-Z][A-Z0-9_]*$")
        elif name in RESERVED_ENV or name.startswith('PYTHON'):
            problems.append(f"{pack}: validator_env name '{name}' is set by the layer itself")
        elif name in seen:
            problems.append(f"{pack}: validator_env lists '{name}' twice")
        seen.add(str(name))
    if problems:
        return None, problems
    return PackMeta(name=pack, version=str(data['version']), description=str(data['description']),
                    authors=tuple(authors or ()), license=str(data['license']), homepage=data.get('homepage'),
                    max_args_kb=data.get('max_args_kb'), validator_env=tuple(env)), []


def _limit(data: dict[str, Any], where: str, max_args_kb: int) -> list[str]:
    """Return the problem with a `max_args_kb` field, if it has one.

    Args:
        data: The manifest that may set it.
        where: The pack or command, as the problem names it.
        max_args_kb: The instance's `limits.max_args_kb`; no pack or command may set more.

    Returns:
        The problem, or none when the field is good or left out.
    """
    if 'max_args_kb' not in data:
        return []
    value = data['max_args_kb']
    if not is_whole(value):
        return [f'{where}: max_args_kb must be a whole number of at least 1']
    if value > max_args_kb:
        return [f'{where}: max_args_kb is {value}, above limits.max_args_kb {max_args_kb}']
    return []


def _placeholders(name: str, elements: Any, args: Any) -> list[str]:
    """Return every problem with an `exec` list and the arguments its placeholders name.

    Args:
        name: The command name, as the problems name it.
        elements: The `exec` list as read.
        args: The command's `args` schema, whose required arguments placeholders may name.

    Returns:
        The problems; none when the list is good.
    """
    if not isinstance(elements, list) or not elements or not all(isinstance(item, str) for item in elements):
        return [f'{name}: exec must be a list of text elements']
    properties = args.get('properties', {}) if isinstance(args, dict) else {}
    required = args.get('required', []) if isinstance(args, dict) else []
    problems = []
    for element in elements:
        whole = PLACEHOLDER.fullmatch(element)
        if not whole:
            if PLACEHOLDER.search(element):
                problems.append(f"{name}: exec placeholder '{element}' must fill a whole element")
            continue
        arg = whole.group(1)
        if arg not in properties:
            problems.append(f"{name}: exec placeholder '{element}' names no argument the schema defines")
        elif arg not in required:
            problems.append(f"{name}: exec placeholder '{element}' names an optional argument; "
                            'a placeholder needs a required one')
        elif properties[arg].get('type') not in ('string', 'integer', 'boolean'):
            problems.append(f"{name}: exec placeholder '{element}' names argument '{arg}' of type "
                            f"{properties[arg].get('type')}; a placeholder takes a string, an integer or a boolean")
    return problems


def _named_file(name: str, folder: Path, field_name: str, value: Any) -> list[str]:
    """Return the problem with a file a manifest names, if any.

    Args:
        name: The command name, as the problem names it.
        folder: The command's folder, where the file must be.
        field_name: The manifest field that names the file, such as `script`.
        value: The file name as written.

    Returns:
        The problem, or none when the file is good.
    """
    if not isinstance(value, str) or not value or '/' in value or value in ('.', '..') or value == 'command.yaml':
        return [f"{name}: {field_name} '{value}' must be a plain file name inside the command's own folder"]
    path = folder / value
    if not path.is_file() or path.is_symlink():
        return [f'{name}: {value} named in command.yaml does not exist']
    return []


def load_command(folder: Path, name: str, max_args_kb: int) -> tuple[Command | None, list[str]]:
    """Read and check a command's `command.yaml` and the files it names.

    Args:
        folder: The command's folder.
        name: The command name, `namespace.command`.
        max_args_kb: The instance's `limits.max_args_kb`; no pack or command may set more.

    Returns:
        The command, or None when it is broken, and every problem found.
    """
    path = folder / 'command.yaml'
    raw = path.read_bytes()
    try:
        data = loads(raw)
    except YamlError as error:
        return None, [f'{name}: command.yaml does not load: {error}']
    if not isinstance(data, dict):
        return None, [f'{name}: command.yaml must be a mapping']
    problems = [f"{name}: unknown field '{key}' in command.yaml" for key in data if key not in COMMAND_FIELDS]
    problems += [f'{name}: command.yaml needs {key}' for key in ('description', 'execution', 'args') if key not in data]
    if 'description' in data and not one_line(data['description']):
        problems.append(f'{name}: description must be one line of at most 120 characters')
    if 'execution' in data and data['execution'] not in ('manual', 'auto'):
        problems.append(f'{name}: execution must be manual or auto')
    if 'timeout_s' in data and not is_whole(data['timeout_s']):
        problems.append(f'{name}: timeout_s must be a whole number of at least 1')
    problems += _limit(data, name, max_args_kb)
    if 'args' in data:
        problems += schema_problems(data['args'], name)
    if ('exec' in data) == ('script' in data):
        problems.append(f'{name}: needs exactly one of exec and script')
    elif 'exec' in data:
        problems += _placeholders(name, data['exec'], data.get('args'))
    else:
        problems += _named_file(name, folder, 'script', data['script'])
    if 'validate' in data:
        problems += _named_file(name, folder, 'validate', data['validate'])
    if problems:
        return None, problems
    pack = name.split('.')[0]
    pack_folder = folder.parents[len(name.split('.')) - 2]
    return Command(
        name=name, pack=pack, folder=folder, pack_folder=pack_folder, description=data['description'],
        execution=data['execution'], timeout_s=data.get('timeout_s'), args=data['args'],
        exec=tuple(data['exec']) if 'exec' in data else None, script=data.get('script'),
        validate=data.get('validate'), max_args_kb=data.get('max_args_kb'), manifest_hash=_sha(raw),
    ), []


def _compiled(entry: Path) -> bool:
    """Return whether an entry is compiled Python: a `__pycache__` folder or a `.pyc` file.

    Args:
        entry: The entry.

    Returns:
        True when it is.
    """
    return entry.name == '__pycache__' or entry.suffix == '.pyc'


class _Scan:
    """One pass over `commands/`, collecting every problem and every command it finds."""

    def __init__(self, commands: Path, max_args_kb: int) -> None:
        """Start with no problem found.

        Args:
            commands: The `commands/` folder.
            max_args_kb: The instance's `limits.max_args_kb`; no pack or command may set more.
        """
        self.commands = commands
        self.max_args_kb = max_args_kb
        self.problems: list[str] = []
        self.found: dict[str, list[str]] = {}

    def rel(self, path: Path) -> str:
        """Return a path relative to `commands/`.

        Args:
            path: A path inside `commands/`.

        Returns:
            The relative path, with `/` between its parts.
        """
        return path.relative_to(self.commands).as_posix()

    def entry_ok(self, path: Path) -> bool:
        """Report a link, a special file, a file with several links or compiled Python; return whether it passed.

        Args:
            path: The entry.

        Returns:
            True when the entry passed.
        """
        problem = _kind(path, self.rel(path))
        if problem:
            self.problems.append(problem)
            return False
        if _compiled(path):
            self.problems.append(f'{self.rel(path)}: {COMPILED}')
            return False
        return True

    def namespace(self, folder: Path) -> None:
        """Check one pack's folder.

        Args:
            folder: The pack folder.
        """
        pack = folder.name
        self.found[pack] = []
        _, problems = load_meta(folder, self.max_args_kb)
        self.problems += problems
        helpers = None
        for entry in sorted(folder.iterdir()):
            if not self.entry_ok(entry):
                continue
            if entry.is_file():
                if entry.name != 'pack.yaml':
                    self.problems.append(f'{self.rel(entry)}: a namespace folder holds only pack.yaml, _helpers/ '
                                         'and folders')
            elif entry.name == '_helpers':
                helpers = entry
            else:
                self.folder(entry, pack)
        if helpers is not None:
            self.helpers(helpers, pack)

    def folder(self, folder: Path, dotted: str) -> None:
        """Check a group or command folder, and what it holds.

        Args:
            folder: The folder.
            dotted: The dotted name of the folder it sits in, which the folder's own name is added to.
        """
        name = folder.name
        rel = self.rel(folder)
        if name == '_helpers':
            self.problems.append(f'{rel}: _helpers/ sits only at the root of a namespace')
            return
        if name.startswith('_'):
            self.problems.append(f'{rel}: the only folder starting with _ is _helpers/')
            return
        if name_problem(name):
            self.problems.append(f"{rel}: '{name}' {NAME_RULE}")
            return
        entries = [entry for entry in sorted(folder.iterdir()) if self.entry_ok(entry)]
        dotted = f'{dotted}.{name}'
        folders = [entry for entry in entries if entry.is_dir()]
        files = [entry for entry in entries if entry.is_file()]
        if (folder / 'command.yaml').exists() and not (folder / 'command.yaml').is_symlink():
            if folders:
                self.problems.append(f'{rel}: a folder is either a command or a group, never both')
                return
            self.command(folder, dotted, files)
            return
        for entry in files:
            self.problems.append(f'{self.rel(entry)}: a group folder holds only folders')
        if not folders and not files:
            self.problems.append(f'{rel}: holds no command.yaml and no folder')
        for entry in folders:
            self.folder(entry, dotted)

    def command(self, folder: Path, dotted: str, files: list[Path]) -> None:
        """Check a command's manifest and the files in its folder.

        Args:
            folder: The command's folder.
            dotted: The command name, `namespace.command`.
            files: The plain files in the folder.
        """
        self.found[dotted.split('.')[0]].append(dotted)
        command, problems = load_command(folder, dotted, self.max_args_kb)
        self.problems += problems
        named = {'command.yaml'}
        try:
            data = loads((folder / 'command.yaml').read_bytes())
        except YamlError:
            data = None
        if isinstance(data, dict):
            named |= {str(data[key]) for key in ('script', 'validate') if isinstance(data.get(key), str)}
        if command is not None:
            for entry in files:
                if entry.name not in named:
                    self.problems.append(f'{self.rel(entry)}: not command.yaml or a file it names')

    def helpers(self, folder: Path, pack: str) -> None:
        """Check a pack's `_helpers/`.

        Args:
            folder: The pack's `_helpers/` folder.
            pack: The pack name.
        """
        for entry in sorted(folder.iterdir()):
            if not self.entry_ok(entry):
                continue
            rel = self.rel(entry)
            if entry.is_dir():
                self.problems.append(f'{rel}: _helpers/ holds only modules and their usage lists')
                continue
            if entry.name == '__init__.py':
                if entry.stat().st_size:
                    self.problems.append(f'{rel} must be empty')
                continue
            if entry.suffix != '.py':
                continue
            if GUARD not in entry.read_text(encoding='utf-8', errors='replace'):
                self.problems.append(f'{rel} does not declare {GUARD}')
            usage = entry.with_suffix('.yaml')
            if not usage.is_file():
                self.problems.append(f'{rel} has no usage list {usage.name}')
                continue
            self.usage(usage, pack)

    def usage(self, path: Path, pack: str) -> None:
        """Check a helper's usage list.

        Args:
            path: The helper's usage list, a `.yaml` file.
            pack: The pack name.
        """
        rel = self.rel(path)
        try:
            names = load_file(path)
        except YamlError:
            names = None
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            self.problems.append(f'{rel} must be a list of command names')
            return
        for name in names:
            if name not in self.found.get(pack, []):
                self.problems.append(f"{rel} lists '{name}', which is not a command in {pack}")

    def lock(self, namespaces: list[Path]) -> None:
        """Check `packs.lock` against the pack folders.

        Args:
            namespaces: The pack folders found.
        """
        try:
            lock = read_lock(self.commands)
        except PackError as error:
            self.problems += error.problems
            return
        names = {folder.name for folder in namespaces}
        for folder in namespaces:
            refusal = lock_refusal(folder, lock)
            if refusal:
                self.problems.append(f'{folder.name}: {refusal}')
        for name in lock:
            if name not in names:
                self.problems.append(f"packs.lock lists '{name}', which has no folder in commands/")


def tree_problems(commands: Path, *, max_args_kb: int) -> list[str]:
    """Return every problem the startup checks find in `commands/`, not only the first.

    Args:
        commands: The `commands/` folder.
        max_args_kb: The instance's `limits.max_args_kb`; no pack or command may set more.

    Returns:
        The problems; none when there are none or `commands/` does not exist.
    """
    scan = _Scan(commands, max_args_kb)
    namespaces: list[Path] = []
    if not commands.is_dir():
        return []
    for entry in sorted(commands.iterdir()):
        if not scan.entry_ok(entry):
            continue
        if entry.is_file():
            if entry.name != 'packs.lock':
                scan.problems.append(f'{entry.name}: the root of commands/ holds only namespace folders and packs.lock')
            continue
        if entry.name.startswith('_') or name_problem(entry.name):
            scan.problems.append(f"{entry.name}: '{entry.name}' {NAME_RULE}")
            continue
        namespaces.append(entry)
    for folder in namespaces:
        scan.namespace(folder)
    scan.lock(namespaces)
    return scan.problems


def _pack_refusal(commands: Path, pack: str) -> str | None:
    """Return why `packs.lock` refuses a pack, or None.

    Args:
        commands: The `commands/` folder.
        pack: The pack name.

    Returns:
        The first problem of the lock, the refusal, or None.
    """
    try:
        lock = read_lock(commands)
    except PackError as error:
        return error.problems[0]
    return lock_refusal(commands / pack, lock)


def find_command(commands: Path, cmd: str, *, max_args_kb: int) -> Lookup:
    """Look a command up as `run_command` does on every call: its folder, its pack, then its manifest.

    Args:
        commands: The `commands/` folder.
        cmd: The command name, `namespace.command`.
        max_args_kb: The instance's `limits.max_args_kb`; no pack or command may set more.

    Returns:
        The lookup: the command, or why it is missing, refused or broken.
    """
    parts = cmd.split('.')
    folder = commands.joinpath(*parts)
    pack_folder = commands / parts[0]
    if any(part.startswith('_') for part in parts) or not (folder / 'command.yaml').is_file():
        return Lookup(name=cmd, status='missing', reason=f"command '{cmd}' does not exist")
    refusal = _pack_refusal(commands, parts[0])
    if refusal:
        return Lookup(name=cmd, status='refused', reason=f"pack '{parts[0]}' is refused: {refusal}")
    meta, problems = load_meta(pack_folder, max_args_kb)
    if meta is None:
        return Lookup(name=cmd, status='refused', reason=f"pack '{parts[0]}' is refused: {problems[0]}")
    command, problems = load_command(folder, cmd, max_args_kb)
    if command is None:
        return Lookup(name=cmd, status='broken', reason='\n'.join(problems), meta=meta)
    return Lookup(name=cmd, status='ok', command=command, meta=meta, pack_hash=pack_hash(pack_folder))


def _command_names(folder: Path, dotted: str) -> list[str]:
    """Return the names of every command under a folder, sorted.

    Args:
        folder: A pack or group folder.
        dotted: The dotted name of that folder.

    Returns:
        The command names.
    """
    names = []
    for entry in sorted(folder.iterdir()):
        if not entry.is_dir() or entry.is_symlink() or entry.name.startswith('_'):
            continue
        name = f'{dotted}.{entry.name}'
        if (entry / 'command.yaml').is_file():
            names.append(name)
        else:
            names += _command_names(entry, name)
    return sorted(names)


def installed(commands: Path) -> list[str]:
    """Return the names of the pack folders in `commands/`.

    Args:
        commands: The `commands/` folder.

    Returns:
        The names, sorted; none when `commands/` does not exist.
    """
    if not commands.is_dir():
        return []
    return sorted(entry.name for entry in commands.iterdir()
                  if entry.is_dir() and not entry.is_symlink() and not name_problem(entry.name))


def list_packs(commands: Path) -> list[PackListing]:
    """Return every installed pack, with how many commands it has, its description, or why it is refused.

    Args:
        commands: The `commands/` folder.

    Returns:
        The packs, sorted by name.
    """
    listings = []
    for pack in installed(commands):
        folder = commands / pack
        refusal = _pack_refusal(commands, pack)
        description = ''
        try:
            data = load_file(folder / 'pack.yaml')
            if isinstance(data, dict):
                description = str(data.get('description', ''))
        except (YamlError, OSError):
            refusal = refusal or 'pack.yaml does not load'
        listings.append(PackListing(name=pack, count=len(_command_names(folder, pack)), description=description,
                                    refused=refusal))
    return listings


def pack_commands(commands: Path, pack: str, *, max_args_kb: int) -> list[Lookup]:
    """Return a lookup for each command of a pack, sorted by name.

    Args:
        commands: The `commands/` folder.
        pack: The pack name.
        max_args_kb: The instance's `limits.max_args_kb`; no pack or command may set more.

    Returns:
        The lookups.
    """
    return [find_command(commands, name, max_args_kb=max_args_kb)
            for name in _command_names(commands / pack, pack)]
