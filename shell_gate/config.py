"""The instance's configuration file: parsed, with every problem in it reported at once."""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from shell_gate.names import is_name
from shell_gate.paths import InstancePaths, default_storage_dir, expand_home, home_of_current_user
from shell_gate.yamlio import Problems, Section, YamlFileError, loads

KNOWN_CHANNELS = ('telegram', 'slack')
EXECUTIONS = ('manual', 'auto', 'disabled')


@dataclass(frozen=True)
class Tls:
    """The certificate and key the server serves, both paths relative to the configuration file."""

    cert: Path
    key: Path
    warn_after_days: int = 30


@dataclass(frozen=True)
class Listen:
    """Where the server listens and who may connect."""

    address: str
    port: int
    allow_from: tuple[str, ...]
    address_wait_min: int
    tls: Tls | None


@dataclass(frozen=True)
class SshTarget:
    """A server reached over SSH."""

    name: str
    description: str
    host: str
    port: int
    user: str
    jump: str | None
    job_dir: str | None
    protocol: Literal['ssh'] = 'ssh'


@dataclass(frozen=True)
class SelfTarget:
    """The gate machine itself, as a `run_as` user."""

    name: str
    description: str
    run_as: str
    job_dir: str | None
    protocol: Literal['self'] = 'self'


Target = SshTarget | SelfTarget


@dataclass(frozen=True)
class JumpHost:
    """A machine a target is reached through; never a target itself."""

    name: str
    host: str
    port: int
    user: str


@dataclass(frozen=True)
class Overrides:
    """One sub-section of `command_overrides`: an entry per pack and per command."""

    packs: dict[str, Any] = field(default_factory=dict)
    commands: dict[str, Any] = field(default_factory=dict)

    def lookup(self, cmd: str) -> Any:
        """A command's entry beats its pack's; None when neither has one."""
        if cmd in self.commands:
            return self.commands[cmd]
        return self.packs.get(cmd.split('.', 1)[0])


@dataclass(frozen=True)
class Channel:
    """An approval channel, as configured; its service is reached only by its adapter."""

    name: str
    settings: dict[str, Any]
    allowed_users: tuple[str, ...]


@dataclass(frozen=True)
class Config:
    """Everything one instance's configuration file holds, checked."""

    paths: InstancePaths
    raw: bytes
    listen: Listen
    targets: dict[str, Target]
    jump_hosts: dict[str, JumpHost]
    target_groups: dict[str, tuple[str, ...]]
    default_target: str | None
    default_group: str | None
    execution_overrides: Overrides
    target_overrides: Overrides
    max_args_overrides: Overrides
    expire_after_min: int
    channels: dict[str, Channel]
    timeout_s: int
    validator_timeout_s: int
    active_jobs_per_token: int
    max_request_kb: int
    max_args_kb: int
    validator_stderr_kb: int
    storage_dir: Path
    keep_jobs_days: int

    def group_of(self, cmd: str) -> str | None:
        """The target group a command may run in: its override, its pack's, or `default_group`."""
        group = self.target_overrides.lookup(cmd)
        return group if group is not None else self.default_group

    def allowed_targets(self, cmd: str) -> list[str]:
        """The targets a command may run on, in the order its group lists them."""
        group = self.group_of(cmd)
        return list(self.target_groups.get(group, ())) if group else []


class ConfigError(Exception):
    """A configuration file with problems; every problem is listed."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__('\n'.join(problems))
        self.problems = problems


def _check_address(text: str) -> str | None:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return f'{text} is not an exact address'
    return None


def _job_dir(section: Section) -> str | None:
    value = section.string('job_dir')
    if value is not None and not (value.startswith('/') or value.startswith('~/')):
        section.problems.add(f'{section.where}.job_dir must be an absolute path or start with ~/')
        return None
    return value


def _parse_listen(top: Section, problems: Problems) -> Listen | None:
    section = top.mapping('listen', required=True)
    if section is None:
        return None
    address = section.string('address', required=True)
    port = section.number('port', 8750, maximum=65535)
    allow_from = section.string_list('allow_from', _check_address, required=True, non_empty=True)
    wait = section.number('address_wait_min', 5, maximum=60)
    tls: Tls | None = None
    if not section.has('tls'):
        problems.add('listen.tls is required: disabled, or {cert, key}')
    else:
        value = section.raw('tls')
        if isinstance(value, dict):
            tls_section = Section(value, 'listen.tls', problems)
            cert = tls_section.string('cert', required=True)
            key = tls_section.string('key', required=True)
            warn = tls_section.number('warn_after_days', 30, maximum=365)
            tls_section.finish()
            if cert and key:
                tls = Tls(Path(cert), Path(key), warn or 30)
        elif value != 'disabled':
            problems.add('listen.tls must be disabled or {cert, key}')
    if address is not None:
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            problems.add(f'listen.address {address} is not an IP address')
        else:
            if parsed.is_unspecified:
                problems.add(f'listen.address {address} listens everywhere; name one address of this machine')
    section.finish()
    if address is None or port is None:
        return None
    return Listen(address, port, tuple(allow_from), wait or 5, tls)


def _parse_targets(top: Section, problems: Problems) -> tuple[dict[str, Target], dict[str, JumpHost]]:
    targets: dict[str, Target] = {}
    jumps: dict[str, JumpHost] = {}
    section = top.mapping('jump_hosts')
    for name in section.keys() if section else []:
        jump = Section(section.data[name], f'jump_hosts.{name}', problems) if section else None
        if not is_name(name):
            problems.add(f'jump host name {name!r} must start with a lowercase letter, then letters, digits, hyphens')
        if jump is None or not jump.ok:
            continue
        host = jump.string('host', required=True)
        port = jump.number('port', 22, maximum=65535)
        user = jump.string('user', required=True)
        jump.finish()
        if host and user and port:
            jumps[name] = JumpHost(name, host, port, user)
    section = top.mapping('targets')
    for name in section.keys() if section else []:
        if not is_name(name):
            problems.add(f'target name {name!r} must start with a lowercase letter, then letters, digits, hyphens')
        entry = Section(section.data[name], f'targets.{name}', problems) if section else None
        if entry is None or not entry.ok:
            continue
        protocol = entry.string('protocol', required=True)
        description = entry.string('description', required=True)
        if protocol == 'ssh':
            host = entry.string('host', required=True)
            port = entry.number('port', 22, maximum=65535)
            user = entry.string('user', required=True)
            jump_name = entry.string('jump')
            job_dir = _job_dir(entry)
            if jump_name is not None and jump_name not in jumps:
                problems.add(f'targets.{name}.jump names unknown jump host {jump_name}')
            entry.finish()
            if host and user and port and description:
                targets[name] = SshTarget(name, description, host, port, user, jump_name, job_dir)
        elif protocol == 'self':
            run_as = entry.string('run_as', required=True)
            job_dir = _job_dir(entry)
            entry.finish()
            if run_as and description:
                targets[name] = SelfTarget(name, description, run_as, job_dir)
        elif protocol is not None:
            problems.add(f'targets.{name}.protocol must be ssh or self')
    return targets, jumps


def _parse_overrides(top: Section, problems: Problems, max_request_kb: int) -> tuple[Overrides, Overrides, Overrides]:
    section = top.mapping('command_overrides')
    result = {'execution': Overrides(), 'targets': Overrides(), 'max_args_kb': Overrides()}
    if section is None:
        return result['execution'], result['targets'], result['max_args_kb']
    for kind in section.keys():
        if kind not in result:
            problems.add(f'command_overrides.{kind} is not a known sub-section: execution, targets or max_args_kb')
            continue
        sub = Section(section.data[kind], f'command_overrides.{kind}', problems)
        values: dict[str, dict[str, Any]] = {'packs': {}, 'commands': {}}
        for level in ('packs', 'commands'):
            entries = sub.mapping(level)
            for name in entries.keys() if entries else []:
                value = entries.data[name] if entries else None
                where = f'command_overrides.{kind}.{level}.{name}'
                if kind == 'execution' and value not in EXECUTIONS:
                    problems.add(f'{where} must be manual, auto or disabled')
                    continue
                if kind == 'targets' and not isinstance(value, str):
                    problems.add(f'{where} must name a target group')
                    continue
                if kind == 'max_args_kb':
                    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                        problems.add(f'{where} must be a whole number of at least 1')
                        continue
                    if value > max_request_kb:
                        problems.add(
                            f'command_overrides.max_args_kb for {name} is {value}, '
                            f'above limits.max_request_kb {max_request_kb}',
                        )
                        continue
                values[level][name] = value
        sub.finish()
        result[kind] = Overrides(values['packs'], values['commands'])
    section.finish()
    return result['execution'], result['targets'], result['max_args_kb']


def _parse_approvals(top: Section, problems: Problems) -> tuple[int, dict[str, Channel]]:
    section = top.mapping('approvals')
    channels: dict[str, Channel] = {}
    if section is None:
        return 30, channels
    expire = section.number('expire_after_min', 30) or 30
    listed = section.mapping('channels')
    for name in listed.keys() if listed else []:
        if name not in KNOWN_CHANNELS:
            problems.add(f'approvals.channels.{name} is not a known channel: telegram or slack')
            continue
        entry = Section(listed.data[name], f'approvals.channels.{name}', problems) if listed else None
        if entry is None or not entry.ok:
            continue
        required = ('bot_token', 'chat_id') if name == 'telegram' else ('bot_token', 'app_token', 'channel')
        settings: dict[str, Any] = {}
        for key in required:
            if not entry.has(key):
                problems.add(f'approvals.channels.{name}.{key} is required')
            settings[key] = entry.raw(key)
        users = entry.string_list('allowed_users', required=True, non_empty=True)
        entry.finish()
        channels[name] = Channel(name, settings, tuple(users))
    section.finish()
    return expire, channels


def parse_config(raw: bytes, paths: InstancePaths) -> Config:
    """Parse and check a configuration file's bytes; raise `ConfigError` listing every problem."""
    problems = Problems()
    try:
        data = loads(raw, str(paths.config))
    except YamlFileError as error:
        raise ConfigError([str(error)]) from error
    top = Section(data if data is not None else {}, '', problems)
    listen = _parse_listen(top, problems)
    targets, jumps = _parse_targets(top, problems)
    groups: dict[str, tuple[str, ...]] = {}
    section = top.mapping('target_groups')
    for name in section.keys() if section else []:
        if not is_name(name):
            problems.add(f'target group name {name!r} must start with a lowercase letter')
        members = Section({'members': section.data[name]}, f'target_groups.{name}', problems) if section else None
        listed = members.string_list('members', non_empty=True) if members else []
        for member in listed:
            if member not in targets:
                problems.add(f'target_groups.{name} names unknown target {member}')
        groups[name] = tuple(listed)
    default_target = top.string('default_target')
    if default_target is not None and default_target not in targets:
        problems.add(f'default_target names unknown target {default_target}')
    default_group = top.string('default_group')
    if default_group is not None and default_group not in groups:
        problems.add(f'default_group names unknown group {default_group}')
    defaults = top.mapping('defaults')
    timeout_s = (defaults.number('timeout_s', 600) if defaults else 600) or 600
    validator_timeout = (defaults.number('validator_timeout_s', 5) if defaults else 5) or 5
    if validator_timeout > 30:
        problems.add('validator_timeout_s must be at most 30')
        validator_timeout = 30
    if defaults:
        defaults.finish()
    limits = top.mapping('limits')
    active = (limits.number('active_jobs_per_token', 20) if limits else 20) or 20
    max_request_kb = (limits.number('max_request_kb', 1024) if limits else 1024) or 1024
    max_args_kb = (limits.number('max_args_kb', 64) if limits else 64) or 64
    stderr_kb = (limits.number('validator_stderr_kb', 4, maximum=10240) if limits else 4) or 4
    if limits:
        limits.finish()
    if max_args_kb > max_request_kb:
        problems.add(f'limits.max_args_kb {max_args_kb} is above limits.max_request_kb {max_request_kb}')
    execution, target_overrides, max_args_overrides = _parse_overrides(top, problems, max_request_kb)
    for level, entries in (('packs', target_overrides.packs), ('commands', target_overrides.commands)):
        for name, group in entries.items():
            if group not in groups:
                problems.add(f'command_overrides.targets.{level}.{name} names unknown group {group}')
    expire, channels = _parse_approvals(top, problems)
    storage = top.mapping('storage')
    storage_dir_text = storage.string('dir') if storage else None
    keep_days = (storage.number('keep_jobs_days', 30) if storage else 30) or 30
    if storage:
        storage.finish()
    if storage_dir_text is None and not paths.is_default:
        problems.add('storage.dir is required with any configuration file but the default')
    storage_dir = expand_home(storage_dir_text, home_of_current_user()) if storage_dir_text else default_storage_dir()
    top.finish()
    if problems or listen is None:
        raise ConfigError(problems.items or ['listen is required'])
    return Config(
        paths=paths, raw=raw, listen=listen, targets=targets, jump_hosts=jumps, target_groups=groups,
        default_target=default_target, default_group=default_group, execution_overrides=execution,
        target_overrides=target_overrides, max_args_overrides=max_args_overrides, expire_after_min=expire,
        channels=channels, timeout_s=timeout_s, validator_timeout_s=validator_timeout,
        active_jobs_per_token=active, max_request_kb=max_request_kb, max_args_kb=max_args_kb,
        validator_stderr_kb=stderr_kb, storage_dir=storage_dir, keep_jobs_days=keep_days,
    )


def load_config(paths: InstancePaths) -> Config:
    """Read the configuration file once, and parse and check the bytes read."""
    try:
        raw = paths.config.read_bytes()
    except OSError as error:
        raise ConfigError([f'{paths.config}: cannot be read: {error.strerror}']) from error
    return parse_config(raw, paths)
