"""`shell-gate pack`: installing, updating, listing and removing packs, each reviewed by a person before a yes."""
from __future__ import annotations

import ctypes
import ctypes.util
import difflib
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from shell_gate.config import Config
from shell_gate.escape import escape
from shell_gate.names import is_name
from shell_gate.packs import Catalog, Pack, override_problems, pack_hash, read_lock, scan_dir
from shell_gate.yamlio import YamlFileError, dump, load_file

Ask = Callable[[str], bool]
Say = Callable[[str], None]
FULL_COMMIT = re.compile(r'[0-9a-f]{40}\Z')
SHORT_COMMIT = re.compile(r'[0-9a-f]{4,39}\Z')
SSH_SHORT = re.compile(r'[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[^/].*\Z')
GIT_SAFETY = (
    '-c', 'protocol.allow=never',
    '-c', 'protocol.https.allow=always',
    '-c', 'protocol.ssh.allow=always',
    '-c', 'submodule.recurse=false',
    '-c', 'fetch.recurseSubmodules=false',
    '-c', 'core.hooksPath=/dev/null',
    '-c', 'core.fsmonitor=false',
    '-c', 'filter.lfs.smudge=',
    '-c', 'filter.lfs.clean=',
    '-c', 'filter.lfs.process=',
    '-c', 'filter.lfs.required=false',
    '-c', 'init.templateDir=',
    '-c', 'advice.detachedHead=false',
)
REACH = ('Its scripts run with the full rights of the user they run as, on every target its commands may use. Its '
         'validators and helpers run on this machine with the layer\'s own rights: they can read every target\'s '
         'key, config.yaml with the channel tokens and the job folders, with every variable its validator_env names '
         'from the server\'s environment. Installing it trusts its author with the whole gate.')


class PackError(Exception):
    """A pack command that cannot go ahead; every problem is listed."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__('\n'.join(problems))
        self.problems = problems


@dataclass
class Source:
    """Where a pack comes from: a git repository at a tag or a commit, or a local repository."""

    repository: str
    name: str
    ref: str | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def is_git(self) -> bool:
        """Whether the source is a git URL."""
        return is_git_url(self.repository)

    def recorded(self) -> str:
        """The source as `packs.lock` records it, `#<pack name>` included."""
        return f'{self.repository}#{self.name}' if self.is_git else f'local:{self.repository}#{self.name}'


def is_git_url(text: str) -> bool:
    """Whether the text names a remote repository rather than a local path."""
    return '://' in text or bool(SSH_SHORT.match(text))


def parse_source(text: str) -> Source:
    """Split `<repository>[@<tag or commit>]#<pack name>`; the name is required, a git source needs its ref."""
    repository, sep, name = text.rpartition('#')
    if not sep or not repository:
        raise PackError(['name a pack with #<name>, such as https://github.com/example/packs@v0.1.0#lxd'])
    if not is_name(name):
        raise PackError([f'#{name} is not a pack name'])
    if not is_git_url(repository):
        return Source(str(Path(repository).expanduser().resolve()), name)
    url, at, ref = repository.rpartition('@')
    if not at or not url or '/' in ref or ':' in ref:
        raise PackError([f'{repository} names no tag or commit; give one, such as {repository}@v0.1.0#{name}'])
    if not (url.startswith(('https://', 'ssh://')) or SSH_SHORT.match(url)):
        raise PackError([f'{url}: only HTTPS and SSH URLs are accepted'])
    if SHORT_COMMIT.match(ref) and not FULL_COMMIT.match(ref):
        raise PackError([f'{ref} is a shortened commit id; give all 40 characters'])
    return Source(url, name, ref)


def git(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run git with its risky features forced off, whatever the person's own configuration says."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0', GIT_LFS_SKIP_SMUDGE='1')
    return subprocess.run(['git', *GIT_SAFETY, *args], cwd=cwd, capture_output=True, text=True, check=False,
                          env=env, stdin=subprocess.DEVNULL)


def resolve_ref(url: str, ref: str) -> str:
    """A tag resolved to its commit; a branch is refused, because a branch moves."""
    if FULL_COMMIT.match(ref):
        return ref
    done = git(['ls-remote', url, f'refs/tags/{ref}', f'refs/tags/{ref}^{{}}', f'refs/heads/{ref}'])
    if done.returncode != 0:
        raise PackError([f'git cannot reach {url}: {done.stderr.strip()}'])
    refs: dict[str, str] = {}
    for row in done.stdout.splitlines():
        sha, _, name = row.partition('\t')
        refs[name] = sha
    peeled = refs.get(f'refs/tags/{ref}^{{}}') or refs.get(f'refs/tags/{ref}')
    if peeled:
        return peeled
    if f'refs/heads/{ref}' in refs:
        raise PackError([f"'{ref}' is a branch; use a tag or a commit"])
    raise PackError([f'{url} has no tag {ref}'])


def fetch(source: Source, into: Path) -> str:
    """Fetch the one commit, shallow, into a new repository; fall back to the branches and tags when refused."""
    assert source.ref is not None
    commit = resolve_ref(source.repository, source.ref)
    into.mkdir(parents=True)
    for args in (['init', '-q'], ['remote', 'add', 'origin', source.repository]):
        done = git(args, into)
        if done.returncode != 0:
            raise PackError([f'git {args[0]} failed: {done.stderr.strip()}'])
    done = git(['fetch', '-q', '--depth', '1', '--no-tags', '--no-recurse-submodules', 'origin', commit], into)
    if done.returncode != 0:
        source.notes.append(f'the git server refused to fetch {commit} by its id; fetched its branches and tags '
                            'and checked the commit is among them')
        done = git(['fetch', '-q', '--no-recurse-submodules', 'origin', '+refs/heads/*:refs/remotes/origin/*',
                    '+refs/tags/*:refs/tags/*'], into)
        if done.returncode != 0:
            raise PackError([f'git fetch failed: {done.stderr.strip()}'])
        reachable = git(['for-each-ref', '--contains', commit, '--format=%(refname)'], into)
        if reachable.returncode != 0 or not reachable.stdout.strip():
            raise PackError([f'{commit} is not on any branch or tag of {source.repository}'])
    done = git(['checkout', '-q', '--detach', commit], into)
    if done.returncode != 0:
        raise PackError([f'git checkout of {commit} failed: {done.stderr.strip()}'])
    return commit


def read_catalog(repository: Path) -> list[str]:
    """The pack names a repository's `pack-catalog.yaml` lists."""
    path = repository / 'pack-catalog.yaml'
    if not path.is_file():
        raise PackError([f'{repository.name} has no pack-catalog.yaml'])
    try:
        data = load_file(path)
    except YamlFileError as error:
        raise PackError([str(error)]) from error
    names = data.get('packs') if isinstance(data, dict) else None
    if not isinstance(data, dict) or set(data) != {'packs'} or not isinstance(names, list) or not names or \
            not all(isinstance(n, str) and is_name(n) for n in names) or len(set(names)) != len(names):
        raise PackError(['pack-catalog.yaml must hold only packs: a non-empty list of pack names, each once'])
    for name in names:
        if not (repository / name).is_dir():
            raise PackError([f'pack-catalog.yaml lists {name}, which has no folder in the repository'])
    return list(names)


def _write_lock(path: Path, lock: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(dump(lock) if lock else '', encoding='utf-8')
    os.replace(tmp, path)


def swap_folders(new: Path, current: Path) -> None:
    """Put `new` in the place of `current` in one step, so a running server never sees half a pack."""
    libc = ctypes.CDLL(ctypes.util.find_library('c'), use_errno=True)
    if sys.platform.startswith('linux'):
        result = libc.renameat2(-100, os.fsencode(new), -100, os.fsencode(current), 2)
    else:  # pragma: no cover - macOS only, run on the macOS runner
        result = libc.renamex_np(os.fsencode(new), os.fsencode(current), 2)
    if result != 0:  # pragma: no cover - the swap is supported on every filesystem the layer runs on
        error = ctypes.get_errno()
        raise OSError(error, f'cannot swap {new} into {current}: {os.strerror(error)}')


def _files(folder: Path | None) -> dict[str, bytes]:
    if folder is None or not folder.is_dir():
        return {}
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob('*')) if p.is_file()}


def _text(data: bytes) -> list[str]:
    return [escape(line) for line in data.decode('utf-8', 'replace').splitlines()]


def review(config: Config, name: str, old: Pack | None, new: Pack) -> tuple[str, str]:
    """
    The summary of what matters for safety, and the full diff, every line of the pack shown escaped.

    The summary lists new and removed commands, execution changes with a command that becomes `auto` marked, every
    local override that now changes what the author chose, changed scripts, validators and helpers, and variables
    added to `validator_env`.
    """
    rows = [f'{name} {old.version} -> {new.version}' if old else f'{name} {new.version} (first install)']
    old_commands = old.commands if old else {}
    for command in sorted(set(old_commands) | set(new.commands)):
        before, after = old_commands.get(command), new.commands.get(command)
        override = config.execution_overrides.lookup(command)
        if after is None:
            rows.append(f'  - removed command  {command}')
            continue
        mark = '    (!)' if after.execution == 'auto' else ''
        if before is None:
            rows.append(f'  + new command      {command}   execution: {after.execution}{mark}')
        elif before.execution != after.execution:
            kind = 'now automatic' if after.execution == 'auto' else 'now manual'
            rows.append(f'  ~ {kind:<15} {command}   {before.execution} -> {after.execution}{mark}')
        if override is not None and (before is None or before.execution != after.execution) and \
                override != after.execution:
            rows.append(f'  ~ overridden       {command}   pack: {after.execution}, your override keeps {override}')
    old_env = set(old.validator_env) if old else set()
    for variable in new.validator_env:
        if variable not in old_env:
            rows.append(f'  + validator_env    {escape(variable)}    (!)')
    before_files, after_files = _files(old.folder if old else None), _files(new.folder)
    diff: list[str] = []
    for path in sorted(set(before_files) | set(after_files)):
        if before_files.get(path) == after_files.get(path):
            continue
        kind = 'helper' if path.startswith('_helpers/') else 'file'
        if path.endswith('.sh'):
            kind = 'script'
        elif path.endswith('.py') and not path.startswith('_helpers/'):
            kind = 'validator'
        state = 'new' if path not in before_files else 'removed' if path not in after_files else 'changed'
        if old is not None:
            rows.append(f'  ~ {kind} {state}  {escape(path)}')
        diff.extend(difflib.unified_diff(_text(before_files.get(path, b'')), _text(after_files.get(path, b'')),
                                         f'a/{escape(path)}', f'b/{escape(path)}', lineterm=''))
    rows.append(REACH)
    return '\n'.join(rows), '\n'.join(diff)


def _stage(config: Config, name: str, folder: Path, entry: dict[str, Any], staging: Path) -> tuple[Catalog, Pack]:
    """Check `commands/` as it would be with the staged pack in place, together with the configuration."""
    lock, problems = read_lock(config.paths.packs_lock)
    if problems:
        raise PackError(problems)
    stage = staging / 'commands'
    stage.mkdir(parents=True)
    for other in lock:
        if other != name and (config.paths.commands / other).is_dir():
            shutil.copytree(config.paths.commands / other, stage / other, symlinks=True)
    shutil.copytree(folder, stage / name, symlinks=True)
    lock = dict(lock)
    lock[name] = dict(entry, hash=pack_hash(stage / name)) if not entry.get('local') else entry
    _write_lock(stage / 'packs.lock', lock)
    catalog = scan_dir(stage)
    found = catalog.all_problems() + override_problems(config, catalog)
    if found:
        raise PackError(found)
    return catalog, catalog.packs[name]


def _get(source: Source, staging: Path) -> tuple[Path, dict[str, Any]]:
    """The pack's folder from its source, and its lock entry so far."""
    if source.is_git:
        repository = staging / 'repository'
        commit = fetch(source, repository)
        entry: dict[str, Any] = {'source': source.recorded(), 'ref': source.ref, 'commit': commit}
    else:
        repository = Path(source.repository)
        if not repository.is_dir():
            raise PackError([f'{repository} is not a folder'])
        entry = {'source': source.recorded(), 'local': True}
    listed = read_catalog(repository)
    if source.name not in listed:
        raise PackError([f'#{source.name} is not in pack-catalog.yaml, which lists {", ".join(listed)}'])
    if (repository / source.name / '_tests').exists():
        raise PackError([f'{source.name}/_tests: tests stay in the repository, outside the pack folder'])
    return repository / source.name, entry


def install(config: Config, text: str, ask: Ask, say: Say, *, updating: bool = False) -> dict[str, Any]:
    """Install or update one pack: fetched into staging, checked like a start, reviewed, then swapped in."""
    source = parse_source(text)
    name = source.name
    commands = config.paths.commands
    commands.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock, problems = read_lock(config.paths.packs_lock)
    if problems:
        raise PackError(problems)
    if not updating and (name in lock or (commands / name).exists()):
        held = lock.get(name, {}).get('source', 'a pack folder with no lock entry')
        raise PackError([f'the name {name} is taken by the installed pack from {held}'])
    if updating and name not in lock:
        raise PackError([f'no installed pack is named {name}'])
    staging = commands.parent / f'.staging-{name}'
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(mode=0o700)
    try:
        folder, entry = _get(source, staging)
        catalog, pack = _stage(config, name, folder, entry, staging)
        entry['version'] = pack.version
        old = None
        if updating:
            old_catalog = scan_dir(commands)
            old = old_catalog.packs.get(name)
        for note in source.notes:
            say(note)
        summary, diff = review(config, name, old, pack)
        say(summary)
        if diff and ask('Show full diff? [Y/n] ' if updating else 'Show every file? [Y/n] '):
            say(diff)
        if not ask(f'{"Update" if updating else "Install"} {name} {pack.version}? [y/N] '):
            raise PackError(['nothing changed'])
        del catalog
        new_lock = dict(lock)
        new_lock[name] = dict(entry, hash=pack_hash(pack.folder)) if not entry.get('local') else entry
        if updating:
            swap_folders(pack.folder, commands / name)
        else:
            os.replace(pack.folder, commands / name)
        _write_lock(config.paths.packs_lock, new_lock)
        return {'pack': name, 'version': pack.version, 'source': entry['source'], 'commit': entry.get('commit'),
                'hash': new_lock[name].get('hash'), 'notes': source.notes or None}
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def update(config: Config, name: str, ref: str | None, ask: Ask, say: Say) -> dict[str, Any]:
    """Update a pack from the source `packs.lock` records, to a new tag or commit for a pack from git."""
    lock, problems = read_lock(config.paths.packs_lock)
    if problems:
        raise PackError(problems)
    if name not in lock:
        raise PackError([f'no installed pack is named {name}'])
    recorded = str(lock[name].get('source', ''))
    if lock[name].get('local'):
        return install(config, recorded.removeprefix('local:'), ask, say, updating=True)
    if not ref:
        raise PackError([f'{name} comes from git; name the tag or commit to update to'])
    url = recorded.rpartition('#')[0]
    return install(config, f'{url}@{ref}#{name}', ask, say, updating=True)


def list_packs(config: Config) -> list[str]:
    """Each installed pack: name, version, source, and whether its files still match `packs.lock`."""
    lock, problems = read_lock(config.paths.packs_lock)
    rows = list(problems)
    for name, entry in sorted(lock.items()):
        folder = config.paths.commands / name
        if not folder.is_dir():
            state = 'missing folder'
        elif entry.get('local'):
            state = 'local'
        else:
            state = 'matches packs.lock' if pack_hash(folder) == entry.get('hash') else 'files changed'
        version = f"{entry.get('version', '?')}" + (f" ({entry['ref']})" if entry.get('ref') else '')
        rows.append(f"{name}  {version}  {entry.get('source', '?')}  {state}")
    return rows


def remove(config: Config, name: str, ask: Ask, say: Say) -> None:
    """Remove a pack and its lock entry in one step; refused while a local override still names it."""
    naming = []
    for kind, overrides in (('execution', config.execution_overrides), ('targets', config.target_overrides),
                            ('max_args_kb', config.max_args_overrides)):
        if name in overrides.packs:
            naming.append(f'  {name}  {kind}')
        naming += [f'  {cmd}  {kind}' for cmd in overrides.commands if cmd.split('.', 1)[0] == name]
    if naming:
        raise PackError([f'Cannot remove {name}: local overrides still name it.', *naming,
                         'Delete these overrides from the local configuration, then run pack remove again.'])
    lock, problems = read_lock(config.paths.packs_lock)
    if problems:
        raise PackError(problems)
    if name not in lock:
        raise PackError([f'no installed pack is named {name}'])
    folder = config.paths.commands / name
    commands = sorted(p.parent.relative_to(folder).as_posix().replace('/', '.') for p in folder.rglob('command.yaml'))
    say('These commands will no longer exist:\n' + '\n'.join(f'  {name}.{c}' for c in commands))
    if not ask(f'Remove {name}? [y/N] '):
        raise PackError(['nothing removed'])
    trash = config.paths.commands.parent / f'.removing-{name}'
    os.replace(folder, trash)
    del lock[name]
    _write_lock(config.paths.packs_lock, lock)
    shutil.rmtree(trash, ignore_errors=True)
