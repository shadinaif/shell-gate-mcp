"""`shell-gate pack`: installing, updating, listing and removing packs, each checked and reviewed before a yes."""
import ctypes
import ctypes.util
import difflib
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shell_gate.audit import AuditLog
from shell_gate.cli.admin import sudo_user
from shell_gate.config import Config
from shell_gate.escape import escape
from shell_gate.names import name_problem
from shell_gate.packs.catalog import PackError, pack_hash, read_lock
from shell_gate.paths import InstancePaths, write_private
from shell_gate.startup import Probe, SystemProbe, check_instance
from shell_gate.yamlio import YamlError, dumps, load_file

Say = Callable[[str], Any]
Ask = Callable[[str], str]
HEX = re.compile(r'[0-9a-f]+')
GIT_SAFETY = (
    '-c', 'protocol.allow=never', '-c', 'protocol.https.allow=always', '-c', 'protocol.ssh.allow=always',
    '-c', 'protocol.file.allow=never', '-c', 'protocol.git.allow=never', '-c', 'protocol.ext.allow=never',
    '-c', 'core.hooksPath=/dev/null', '-c', 'submodule.recurse=false', '-c', 'fetch.recurseSubmodules=false',
    '-c', 'core.fsmonitor=false', '-c', 'filter.lfs.smudge=', '-c', 'filter.lfs.process=',
    '-c', 'filter.lfs.required=false', '-c', 'transfer.fsckObjects=true',
)


class PackAdminError(Exception):
    """A pack command refused, with the reason."""


@dataclass(frozen=True)
class Source:
    """Where a pack comes from: a git repository at a tag or a commit, or a local repository."""

    kind: str
    pack: str | None
    url: str = ''
    ref: str | None = None
    path: Path | None = None

    @property
    def text(self) -> str:
        """Return the source as `packs.lock` records it."""
        if self.kind == 'local':
            return f'local:{self.path}#{self.pack}'
        return f'{self.url}#{self.pack}'


def _is_local(body: str) -> bool:
    """Return whether a source names a local folder rather than a URL.

    Args:
        body: The source, without its `#<pack>`.

    Returns:
        True for a path: absolute, relative or from the home folder.
    """
    return body.startswith(('/', './', '../', '~')) or body in ('.', '..')


def parse_source(text: str, cwd: Path) -> Source:
    """Read a pack's source, refusing anything but an HTTPS or SSH URL pinned to a tag or commit, or a local path.

    Args:
        text: The source as given, with an optional `#<pack>` at its end.
        cwd: The folder a relative local path is read from.

    Returns:
        The source: a git URL with its tag or commit, or a local folder, and the pack it names.

    Raises:
        PackAdminError: When the URL is neither HTTPS nor SSH, or is not pinned to a tag or a commit.
    """
    body, hashed, pack = text.rpartition('#')
    if not hashed:
        body, pack = text, ''
    chosen = pack or None
    if _is_local(body):
        return Source(kind='local', pack=chosen, path=Path(os.path.abspath(cwd / Path(body).expanduser())))
    at = body.rfind('@')
    cut = max(body.rfind('/'), body.rfind(':'))
    url, ref = (body[:at], body[at + 1:]) if at > cut else (body, None)
    scp = '://' not in url and re.match(r'^[^/@:]+@[^/:]+:', url) is not None
    if not (url.startswith(('https://', 'ssh://')) or scp):
        raise PackAdminError(f'only HTTPS and SSH URLs are allowed: {url}')
    if not ref:
        raise PackAdminError(f'give a tag or a commit: {url}@<tag or commit>#{pack or "<pack name>"}')
    if '/' in ref or re.fullmatch(r'[0-9a-f]{41,}', ref) or not re.fullmatch(r'[A-Za-z0-9._+-]+', ref):
        raise PackAdminError(f"'{ref}' is not a tag or a commit")
    return Source(kind='git', pack=chosen, url=url, ref=ref)


def _git(*argv: str, cwd: Path | None = None) -> subprocess.CompletedProcess[bytes]:
    """Run git with its risky features forced off and no prompt for a password.

    Args:
        *argv: The arguments after `git` and the forced options.
        cwd: The folder git runs in; None uses the current one.

    Returns:
        The finished process, with its output; a failure is not raised.
    """
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
    return subprocess.run(['git', *GIT_SAFETY, *argv], cwd=cwd, capture_output=True, env=env, check=False)


class Git:
    """Git with its risky features forced off: only the one commit, its files written by the layer itself."""

    def remote_refs(self, url: str) -> dict[str, str]:
        """Return a remote's tags and branches, each with its commit, tags peeled.

        Args:
            url: The repository's URL.

        Returns:
            The commit of each ref, by its full name.

        Raises:
            PackAdminError: When git cannot reach the remote.
        """
        done = _git('ls-remote', url)
        if done.returncode != 0:
            raise PackAdminError(f'git could not reach {url}: {done.stderr.decode(errors="replace").strip()}')
        refs: dict[str, str] = {}
        for line in done.stdout.decode().splitlines():
            commit, _, name = line.partition('\t')
            if name.endswith('^{}'):
                refs[name[:-3]] = commit
            else:
                refs.setdefault(name, commit)
        return refs

    def fetch(self, url: str, commit: str, dest: Path) -> bool:
        """Write a commit's files into `dest`; return whether the server fetched the commit by its id.

        Args:
            url: The repository's URL.
            commit: The full commit ID.
            dest: The folder to write the files into; it must not exist yet.

        Returns:
            True when the server fetched it by ID; False when its branches and tags had to be fetched.

        Raises:
            PackAdminError: When git cannot fetch the repository, or no tag or branch reaches the commit.
        """
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder) / 'repo.git'
            _git('init', '--bare', '-q', str(repo))
            by_id = _git('fetch', '--depth', '1', '--no-tags', '-q', url, commit, cwd=repo).returncode == 0
            if not by_id:
                done = _git('fetch', '--no-tags', '-q', url, '+refs/heads/*:refs/remotes/origin/*',
                            '+refs/tags/*:refs/tags/*', cwd=repo)
                if done.returncode != 0:
                    raise PackAdminError(f'git could not fetch {url}: {done.stderr.decode(errors="replace").strip()}')
            if _git('cat-file', '-e', f'{commit}^{{commit}}', cwd=repo).returncode != 0:
                raise PackAdminError(f'{commit} is not a commit any tag or branch of {url} reaches')
            self._write_tree(repo, commit, dest)
        return by_id

    @staticmethod
    def _write_tree(repo: Path, commit: str, dest: Path) -> None:
        """Write a commit's files and links into a folder from git's own objects, never through a checkout.

        Args:
            repo: The bare repository that holds the commit.
            commit: The full commit ID.
            dest: The folder to write the files into; it must not exist yet.
        """
        listing = _git('ls-tree', '-r', '-z', '--full-tree', commit, cwd=repo).stdout
        dest.mkdir(parents=True)
        for entry in filter(None, listing.split(b'\0')):
            info, _, raw_path = entry.partition(b'\t')
            mode, kind, sha = info.decode().split()
            path = dest / raw_path.decode('utf-8', errors='surrogateescape')
            if kind != 'blob':
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            content = _git('cat-file', 'blob', sha, cwd=repo).stdout
            if mode == '120000':
                os.symlink(content.decode('utf-8', errors='surrogateescape'), path)
            else:
                path.write_bytes(content)
                path.chmod(0o755 if mode == '100755' else 0o644)


def read_catalog(repo: Path) -> list[str]:
    """Return the packs `pack-catalog.yaml` lists, refusing a missing or malformed catalog.

    Args:
        repo: The fetched repository's files.

    Returns:
        The pack names, in the order listed.

    Raises:
        PackAdminError: When the catalog is missing, does not load, or lists a pack twice or one with no folder.
    """
    path = repo / 'pack-catalog.yaml'
    if not path.is_file():
        raise PackAdminError("pack-catalog.yaml is missing at the repository's root")
    try:
        data = load_file(path)
    except YamlError as error:
        raise PackAdminError(f'pack-catalog.yaml does not load: {error}') from error
    if not isinstance(data, dict):
        raise PackAdminError('pack-catalog.yaml: packs must be a non-empty list of pack names')
    for key in data:
        if key != 'packs':
            raise PackAdminError(f"pack-catalog.yaml: unknown field '{key}'")
    packs = data.get('packs')
    if not isinstance(packs, list) or not packs or any(name_problem(name) for name in packs):
        raise PackAdminError('pack-catalog.yaml: packs must be a non-empty list of pack names')
    seen: set[str] = set()
    for name in packs:
        if name in seen:
            raise PackAdminError(f"pack-catalog.yaml lists '{name}' twice")
        seen.add(name)
        if not (repo / name).is_dir():
            raise PackAdminError(f"pack-catalog.yaml lists '{name}', which has no folder at the repository's root")
    return [str(name) for name in packs]


def _pick(repo: Path, wanted: str | None) -> str:
    """Return the pack to take from a repository, as `#<pack>` named it and its catalog lists.

    Args:
        repo: The fetched repository's files.
        wanted: The pack `#<pack>` named; None when the source named none.

    Returns:
        The pack name.

    Raises:
        PackAdminError: When the source names no pack, or one the catalog does not list.
    """
    listed = read_catalog(repo)
    if wanted is None:
        raise PackAdminError(f'name a pack with #<name>: this repository holds {" and ".join(listed)}')
    if wanted not in listed:
        raise PackAdminError(f'#{wanted} is not in pack-catalog.yaml, which lists {", ".join(listed)}')
    return wanted


def _resolve(git: Any, source: Source) -> str:
    """Return the commit a source's tag or full commit ID stands for, refusing branches and short IDs.

    Args:
        git: Runs git.
        source: The git source.

    Returns:
        The full commit ID.

    Raises:
        PackAdminError: When the ref is a branch, a shortened commit ID, or neither a tag nor a commit.
    """
    ref = str(source.ref)
    refs = git.remote_refs(source.url)
    if f'refs/tags/{ref}' in refs:
        return str(refs[f'refs/tags/{ref}'])
    if f'refs/heads/{ref}' in refs:
        raise PackAdminError(f"'{ref}' is a branch; use a tag or a commit")
    if HEX.fullmatch(ref) and len(ref) == 40:
        return ref
    if HEX.fullmatch(ref) and 4 <= len(ref) < 40:
        raise PackAdminError(f'{ref} is a shortened commit id; give all 40 characters')
    raise PackAdminError(f"'{ref}' is not a tag or a commit of {source.url}")


def _swap(staged: Path, target: Path) -> None:
    """Put a staged pack in place in one step: exchanged with the old folder when there is one.

    Args:
        staged: The staged pack folder.
        target: The pack's folder in `commands/`.
    """
    if not target.exists():
        os.rename(staged, target)
        return
    exchanged = False
    libc = ctypes.CDLL(ctypes.util.find_library('c'), use_errno=True)
    if sys.platform.startswith('linux') and hasattr(libc, 'renameat2'):
        exchanged = libc.renameat2(-100, bytes(staged), -100, bytes(target), 2) == 0
    elif hasattr(libc, 'renamex_np'):  # pragma: no cover - macOS only
        exchanged = libc.renamex_np(bytes(staged), bytes(target), 2) == 0
    if exchanged:
        shutil.rmtree(staged)
        return
    old = target.with_name(f'.old-{target.name}-{secrets.token_hex(4)}')  # pragma: no cover - fallback
    os.rename(target, old)  # pragma: no cover - fallback
    os.rename(staged, target)  # pragma: no cover - fallback
    shutil.rmtree(old)  # pragma: no cover - fallback


def _yaml(path: Path) -> Any:
    """Read a YAML file, or return None when it cannot be read.

    Args:
        path: The file.

    Returns:
        The data, or None.
    """
    try:
        return load_file(path)
    except (YamlError, OSError):
        return None


def _commands(folder: Path) -> dict[str, dict[str, Any]]:
    """Return the manifest of each command in a pack, by command name.

    Args:
        folder: The pack folder.

    Returns:
        The manifests; one that does not load counts as empty.
    """
    found: dict[str, dict[str, Any]] = {}
    for manifest in sorted(folder.rglob('command.yaml')):
        relative = manifest.parent.relative_to(folder)
        if any(part.startswith('_') for part in relative.parts):
            continue
        data = _yaml(manifest)
        found['.'.join((folder.name, *relative.parts))] = data if isinstance(data, dict) else {}
    return found


def _line(sign: str, label: str, subject: str, detail: str = '', warn: bool = False) -> str:
    """Return one line of the review.

    Args:
        sign: `+`, `-` or `~`, for added, removed or changed.
        label: What changed.
        subject: What it changed on.
        detail: More about the change, shown after it.
        warn: Whether to mark the line with `(!)`.

    Returns:
        The line.
    """
    text = f'  {sign} {label:<14} {subject}'
    if detail:
        text += f'  {detail}'
    return text + ('  (!)' if warn else '')


def _files(folder: Path) -> dict[str, bytes]:
    """Return every regular file of a pack, by its path from `commands/`, with its contents.

    Args:
        folder: The pack folder.

    Returns:
        The contents, by path; links are left out.
    """
    return {path.relative_to(folder.parent).as_posix(): path.read_bytes()
            for path in sorted(folder.rglob('*')) if path.is_file() and not path.is_symlink()}


def review_lines(old: Path | None, new: Path, config: Config) -> list[str]:
    """Return what matters for safety in an install or update, with what the pack can reach.

    Args:
        old: The installed pack folder; None for an install.
        new: The staged pack folder.
        config: The instance's configuration.

    Returns:
        The lines, escaped for the terminal.
    """
    name = new.name
    new_meta = _yaml(new / 'pack.yaml') or {}
    new_commands = _commands(new)
    lines: list[str] = []
    if old is None:
        lines.append(f"{name} {new_meta.get('version')} (new)")
        for cmd, data in new_commands.items():
            execution = data.get('execution')
            lines.append(_line('+', 'command', cmd, f'execution: {execution}', execution == 'auto'))
    else:
        old_meta = _yaml(old / 'pack.yaml') or {}
        old_commands = _commands(old)
        lines.append(f"{name} {old_meta.get('version')} -> {new_meta.get('version')}")
        for cmd, data in new_commands.items():
            execution = data.get('execution')
            override = config.overrides.execution.lookup(cmd)
            if cmd not in old_commands:
                lines.append(_line('+', 'new command', cmd, f'execution: {execution}', execution == 'auto'))
                continue
            before = old_commands[cmd].get('execution')
            if before == execution:
                continue
            if override is not None:
                lines.append(_line('~', 'overridden', cmd, f'pack: {before} -> {execution}, your override keeps '
                                                           f'{override}'))
            elif execution == 'auto':
                lines.append(_line('~', 'now automatic', cmd, f'{before} -> {execution}', True))
            else:
                lines.append(_line('~', 'now manual', cmd, f'{before} -> {execution}'))
        for cmd in old_commands:
            if cmd not in new_commands:
                lines.append(_line('-', 'removed', cmd))
        lines += _file_lines(old, new, new_commands)
        old_env = set(old_meta.get('validator_env') or [])
        for variable in new_meta.get('validator_env') or []:
            if variable not in old_env:
                lines.append(_line('+', 'validator_env', variable, warn=True))
        for variable in sorted(old_env - set(new_meta.get('validator_env') or [])):
            lines.append(_line('-', 'validator_env', variable))
    env = new_meta.get('validator_env') or []
    reach = ("Its scripts run on its commands' targets, with the full rights of the user they run as; its validators "
             "and helpers run on the gate machine with the layer's own rights, able to read every key and token")
    lines.append(reach + (f', with these variables from the server\'s environment: {", ".join(env)}.' if env else '.'))
    return [escape(line) for line in lines]


def _file_lines(old: Path, new: Path, commands: dict[str, dict[str, Any]]) -> list[str]:
    """Return a line for each changed script, validator or helper, each with its role.

    Args:
        old: The installed pack folder.
        new: The staged pack folder.
        commands: The staged pack's command manifests, by command name.

    Returns:
        The lines.
    """
    roles: dict[str, str] = {}
    for cmd, data in commands.items():
        folder = '/'.join(cmd.split('.'))
        for key, role in (('script', 'script changed'), ('validate', 'validator')):
            if isinstance(data.get(key), str):
                roles[f'{folder}/{data[key]}'] = role
    before, after = _files(old), _files(new)
    lines = []
    for path, content in after.items():
        if path in before and before[path] != content and not path.endswith('command.yaml'):
            role = roles.get(path, 'helper' if '/_helpers/' in path else 'changed')
            lines.append(_line('~', role, path))
    return lines


def _diff(old: Path | None, new: Path) -> list[str]:
    """Return the whole diff of a pack, escaped for the terminal.

    Args:
        old: The installed pack folder; None for an install, which shows every file as added.
        new: The staged pack folder.

    Returns:
        The lines of a unified diff; none when nothing changed.
    """
    before = _files(old) if old is not None else {}
    after = _files(new)
    lines: list[str] = []
    for path in sorted(set(before) | set(after)):
        old_text = before.get(path, b'').decode('utf-8', errors='replace').splitlines()
        new_text = after.get(path, b'').decode('utf-8', errors='replace').splitlines()
        if old_text != new_text:
            lines += difflib.unified_diff(old_text, new_text, f'a/{path}', f'b/{path}', lineterm='')
    return [escape(line) for line in lines]


def _yes(answer: str, default: bool) -> bool:
    """Return whether an answer says yes.

    Args:
        answer: The answer as typed.
        default: What an empty answer means.

    Returns:
        True for `y` or `yes`, `default` for an empty answer, else False.
    """
    answer = answer.strip().lower()
    return default if not answer else answer in ('y', 'yes')


class _Stage:
    """A staging folder beside `commands/`: the fetched repository, and `commands/` as it would be."""

    def __init__(self, paths: InstancePaths) -> None:
        """Make the staging folder in the instance folder, next to `commands/`.

        Args:
            paths: The instance's paths.
        """
        paths.base.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix='.staging-', dir=paths.base))
        self.repo = self.root / 'repo'
        self.commands = self.root / 'commands'

    def build(self, paths: InstancePaths, name: str, entry: dict[str, Any]) -> Path:
        """Make `commands/` as it would be with the staged pack in place, and return the pack's folder.

        Args:
            paths: The instance's paths.
            name: The pack name.
            entry: The pack's new entry in `packs.lock`; its hash is added for a pack that is not local.

        Returns:
            The staged pack folder.
        """
        if paths.commands.is_dir():
            shutil.copytree(paths.commands, self.commands, symlinks=True)
        else:
            self.commands.mkdir()
        staged = self.commands / name
        if staged.exists():
            shutil.rmtree(staged)
        shutil.copytree(self.repo / name, staged, symlinks=True)
        lock = read_lock(self.commands)
        lock[name] = dict(entry)
        if not entry.get('local'):
            lock[name]['hash'] = pack_hash(staged)
        write_private(self.commands / 'packs.lock', dumps(lock).encode())
        return staged

    def remove(self) -> None:
        """Remove the staging folder."""
        shutil.rmtree(self.root, ignore_errors=True)


def _fetch(source: Source, stage: _Stage, git: Any, say: Say) -> tuple[str | None, bool]:
    """Fetch a source into the stage; return the commit, if any, and whether the full fetch was used.

    Args:
        source: The pack's source.
        stage: The staging folder.
        git: Runs git.
        say: Prints one line for the person.

    Returns:
        The commit, or None for a local folder, and whether the full fetch was used.

    Raises:
        PackAdminError: When a local folder does not exist, or the git source cannot be resolved or fetched.
    """
    if source.kind == 'local':
        assert source.path is not None
        if not source.path.is_dir():
            raise PackAdminError(f'{source.path} is not a folder')
        shutil.copytree(source.path, stage.repo, symlinks=True, ignore=shutil.ignore_patterns('.git'))
        return None, False
    commit = _resolve(git, source)
    full = not git.fetch(source.url, commit, stage.repo)
    if full:
        say(f"The server would not fetch {commit} by its id, so the layer fetched the repository's branches and "
            'tags, and checked the commit is among them.')
    return commit, full


def _apply(paths: InstancePaths, config: Config, source: Source, *, updating: str | None, ask: Ask, say: Say,
           audit: AuditLog, git: Any, probe: Probe) -> bool:
    """Fetch, check, review and, after a yes, put a pack in place; return whether it was.

    Args:
        paths: The instance's paths.
        config: The instance's configuration.
        source: The pack's source.
        updating: The pack being updated; None for an install.
        ask: Asks the person a question and returns the answer.
        say: Prints one line for the person.
        audit: The audit log.
        git: Runs git.
        probe: Reports on the machine for the startup checks.

    Returns:
        True when the pack was put in place; False when it fails a check or the person says no.

    Raises:
        PackAdminError: When an install names a pack already installed from elsewhere, or the source is refused, cannot
            be fetched, or names a pack its catalog does not list.
    """
    lock = _lock(paths)
    if not updating and source.pack in lock:
        held = lock[str(source.pack)]
        raise PackAdminError(f'the name {source.pack} is taken by the installed pack {source.pack} '
                             f"{held.get('version')} from {held.get('source')}")
    stage = _Stage(paths)
    try:
        commit, full = _fetch(source, stage, git, say)
        name = _pick(stage.repo, source.pack)
        version = str((_yaml(stage.repo / name / 'pack.yaml') or {}).get('version'))
        entry: dict[str, Any] = {'source': source.text, 'version': version}
        if source.kind == 'local':
            entry['local'] = True
        else:
            entry.update({'source': source.text, 'ref': source.ref, 'commit': commit, 'version': version})
        staged = stage.build(paths, name, entry)
        _, report = check_instance(paths, paths.config.read_bytes(), probe=probe, serving=False,
                                   commands=stage.commands)
        if report.problems:
            say(f'Cannot {"update" if updating else "install"} {name}: it, with this configuration, fails the checks '
                'the server makes at startup:')
            for problem in report.problems:
                say(escape(f'  {problem}'))
            audit.write('pack_refused', pack=name, source=source.text, problems=report.problems,
                        sudo_user=sudo_user())
            return False
        old = paths.commands / name if updating else None
        for line in review_lines(old, staged, config):
            say(line)
        if _yes(ask('Show full diff? [Y/n] '), True):
            for line in _diff(old, staged):
                say(line)
        question = (f'Update {name} {lock[name].get("version")} -> {version}? [y/N] ' if updating
                    else f'Install {name} {version}? [y/N] ')
        if not _yes(ask(question), False):
            say('Nothing was changed.')
            return False
        paths.commands.mkdir(parents=True, exist_ok=True)
        _swap(staged, paths.commands / name)
        lock = _lock(paths)
        lock[name] = read_lock(stage.commands)[name]
        write_private(paths.packs_lock, dumps(lock).encode())
        audit.write('pack_update' if updating else 'pack_install', pack=name, version=version, source=source.text,
                    commit=commit, hash=lock[name].get('hash'), full_fetch=full, sudo_user=sudo_user())
        say(f'{"Updated" if updating else "Installed"} {name} {version}.')
        return True
    except PackAdminError as error:
        audit.try_write('pack_refused', pack=source.pack, source=source.text, problems=[str(error)],
                        sudo_user=sudo_user())
        raise
    finally:
        stage.remove()


def _lock(paths: InstancePaths) -> dict[str, dict[str, Any]]:
    """Return `packs.lock`, or refuse with its first problem.

    Args:
        paths: The instance's paths.

    Returns:
        The entries, by pack name.

    Raises:
        PackAdminError: When it does not load.
    """
    try:
        return read_lock(paths.commands)
    except PackError as error:
        raise PackAdminError(error.problems[0]) from error


def install(paths: InstancePaths, config: Config, text: str, *, ask: Ask, say: Say, audit: AuditLog,
            git: Any = None, cwd: Path | None = None, probe: Probe | None = None) -> bool:
    """`shell-gate pack install`: fetch, check, review and, after a yes, install a pack.

    Args:
        paths: The instance's paths.
        config: The instance's configuration.
        text: The source as given: a pinned URL or a local path, with an optional `#<pack>`.
        ask: Asks the person a question and returns the answer.
        say: Prints one line for the person.
        audit: The audit log.
        git: Runs git; None uses the real one, tests replace it.
        cwd: The folder a relative local path is read from; None uses the current one.
        probe: Reports on the machine for the startup checks; None uses the real one.

    Returns:
        True when the pack was installed.

    Raises:
        PackAdminError: When the source is refused, cannot be fetched, or names a pack its catalog does not list.
    """
    try:
        source = parse_source(text, cwd or Path.cwd())
    except PackAdminError as error:
        audit.try_write('pack_refused', source=text, problems=[str(error)], sudo_user=sudo_user())
        raise
    return _apply(paths, config, source, updating=None, ask=ask, say=say, audit=audit, git=git or Git(),
                  probe=probe or SystemProbe())


def update(paths: InstancePaths, config: Config, name: str, *, ref: str | None, ask: Ask, say: Say, audit: AuditLog,
           git: Any = None, probe: Probe | None = None) -> bool:
    """`shell-gate pack update`: the same as an install, from the source `packs.lock` records.

    Args:
        paths: The instance's paths.
        config: The instance's configuration.
        name: The installed pack.
        ref: The tag or commit to update to; None keeps the one `packs.lock` records.
        ask: Asks the person a question and returns the answer.
        say: Prints one line for the person.
        audit: The audit log.
        git: Runs git; None uses the real one, tests replace it.
        probe: Reports on the machine for the startup checks; None uses the real one.

    Returns:
        True when the pack was updated.

    Raises:
        PackAdminError: When the pack is not installed, or the source is refused, cannot be fetched, or names a pack its
            catalog does not list.
    """
    entry = _lock(paths).get(name)
    if entry is None:
        raise PackAdminError(f'{name} is not installed')
    recorded = str(entry.get('source', ''))
    body, _, pack = recorded.rpartition('#')
    if entry.get('local'):
        source = Source(kind='local', pack=pack, path=Path(body.removeprefix('local:')))
    else:
        source = Source(kind='git', pack=pack, url=body, ref=ref or entry.get('ref'))
    return _apply(paths, config, source, updating=name, ask=ask, say=say, audit=audit, git=git or Git(),
                  probe=probe or SystemProbe())


def remove(paths: InstancePaths, config: Config, name: str, *, ask: Ask, say: Say, audit: AuditLog) -> bool:
    """`shell-gate pack remove`: refuse while an override names the pack, else remove it and its entry together.

    Args:
        paths: The instance's paths.
        config: The instance's configuration.
        name: The installed pack.
        ask: Asks the person a question and returns the answer.
        say: Prints one line for the person.
        audit: The audit log.

    Returns:
        True when the pack was removed; False when an override names it or the person says no.

    Raises:
        PackAdminError: When the pack is not installed.
    """
    lock = _lock(paths)
    if name not in lock and not (paths.commands / name).exists():
        raise PackAdminError(f'{name} is not installed')
    naming = []
    for kind in ('execution', 'targets', 'max_args_kb'):
        overrides = getattr(config.overrides, kind)
        naming += [(key, value) for key, value in overrides.packs.items() if key == name]
        naming += [(key, value) for key, value in overrides.commands.items() if key.split('.')[0] == name]
    if naming:
        say(f'Cannot remove {name}: local overrides still name it.')
        for key, value in sorted(naming):
            say(f'  {key}  {value}')
        say('Delete these overrides from the local configuration, then run pack remove again.')
        return False
    say(f'Removing {name} removes these commands:')
    for cmd in _commands(paths.commands / name):
        say(f'  {cmd}')
    if not _yes(ask(f'Remove {name}? [y/N] '), False):
        say('Nothing was changed.')
        return False
    hidden = paths.commands.parent / f'.removed-{name}-{secrets.token_hex(4)}'
    os.rename(paths.commands / name, hidden)
    lock.pop(name, None)
    write_private(paths.packs_lock, dumps(lock).encode())
    shutil.rmtree(hidden)
    audit.write('pack_remove', pack=name, sudo_user=sudo_user())
    return True


def list_installed(paths: InstancePaths) -> list[str]:
    """`shell-gate pack list`: each pack's name, version, source, tag or `local`, and whether it still matches.

    Args:
        paths: The instance's paths.

    Returns:
        One line for each pack.
    """
    lines = []
    for name, entry in sorted(_lock(paths).items()):
        if entry.get('local'):
            ref, status = 'local', 'local, not held to a hash'
        else:
            ref = str(entry.get('ref'))
            folder = paths.commands / name
            matches = folder.is_dir() and pack_hash(folder) == entry.get('hash')
            status = 'matches packs.lock' if matches else 'files no longer match packs.lock'
        lines.append(f"{name}  {entry.get('version')}  {entry.get('source')}  {ref}  {status}")
    return lines
