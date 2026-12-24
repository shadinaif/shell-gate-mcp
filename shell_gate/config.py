"""The instance's configuration file: reading it, and every check that needs nothing but the file itself."""
import ipaddress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from shell_gate.names import name_problem
from shell_gate.paths import InstancePaths, expand_home
from shell_gate.yamlio import YamlError, loads

TOP = ('listen', 'targets', 'jump_hosts', 'target_groups', 'default_target', 'default_group', 'approvals', 'defaults',
       'limits', 'storage', 'command_overrides')
EXECUTIONS = ('manual', 'auto', 'disabled')


class ConfigError(Exception):
    """A configuration with problems, every one of them listed."""

    def __init__(self, problems: list[str]) -> None:
        """Keep the problems, and use them, one on each line, as the message.

        Args:
            problems: Every problem found.
        """
        super().__init__('\n'.join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Tls:
    """The certificate and key the server serves."""

    cert: Path
    key: Path
    warn_after_days: int = 30


@dataclass(frozen=True)
class Listen:
    """Where the server listens, and who may connect."""

    address: str
    port: int
    allow_from: tuple[str, ...]
    address_wait_min: int
    tls: Tls | None


@dataclass(frozen=True)
class SshTarget:
    """A target reached over SSH."""

    name: str
    description: str
    host: str
    port: int
    user: str
    jump: str | None
    job_dir: str | None
    protocol: str = 'ssh'


@dataclass(frozen=True)
class SelfTarget:
    """The gate machine itself, as a target."""

    name: str
    description: str
    run_as: str
    job_dir: str | None
    protocol: str = 'self'


Target = SshTarget | SelfTarget


@dataclass(frozen=True)
class JumpHost:
    """A machine a target is reached through."""

    name: str
    host: str
    port: int
    user: str


@dataclass(frozen=True)
class OverrideMap:
    """One kind of override: for whole packs, and for single commands."""

    packs: dict[str, Any] = field(default_factory=dict)
    commands: dict[str, Any] = field(default_factory=dict)

    def lookup(self, cmd: str) -> Any:
        """Return the value for a command: its own entry first, then its pack's, or None.

        Args:
            cmd: The command name, `namespace.command`.

        Returns:
            The override, or None when neither the command nor its pack has one.
        """
        if cmd in self.commands:
            return self.commands[cmd]
        return self.packs.get(cmd.split('.')[0])


@dataclass(frozen=True)
class Overrides:
    """`command_overrides`."""

    execution: OverrideMap = field(default_factory=OverrideMap)
    targets: OverrideMap = field(default_factory=OverrideMap)
    max_args_kb: OverrideMap = field(default_factory=OverrideMap)


@dataclass(frozen=True)
class TelegramChannel:
    """The Telegram channel."""

    bot_token: str
    chat_id: int
    allowed_users: tuple[int, ...]


@dataclass(frozen=True)
class SlackChannel:
    """The Slack channel."""

    bot_token: str
    app_token: str
    channel: str
    allowed_users: tuple[str, ...]


Channel = TelegramChannel | SlackChannel


@dataclass(frozen=True)
class Approvals:
    """`approvals`."""

    expire_after_min: int = 30
    channels: dict[str, Channel] = field(default_factory=dict)


@dataclass(frozen=True)
class Defaults:
    """`defaults`."""

    timeout_s: int = 600
    validator_timeout_s: int = 5


@dataclass(frozen=True)
class Limits:
    """`limits`."""

    active_jobs_per_token: int = 20
    max_request_kb: int = 1024
    max_args_kb: int = 64
    validator_stderr_kb: int = 4


@dataclass(frozen=True)
class Storage:
    """`storage`."""

    dir: Path
    keep_jobs_days: int = 30


@dataclass(frozen=True)
class Config:  # pylint: disable=too-many-instance-attributes
    """A configuration that passed every check that needs nothing but the file."""

    listen: Listen
    targets: dict[str, Target]
    jump_hosts: dict[str, JumpHost]
    target_groups: dict[str, tuple[str, ...]]
    default_target: str | None
    default_group: str | None
    overrides: Overrides
    approvals: Approvals
    defaults: Defaults
    limits: Limits
    storage: Storage
    raw: bytes

    def group_of(self, cmd: str) -> str | None:
        """Return the group a command may run on: its override's, its pack's, or `default_group`.

        Args:
            cmd: The command name, `namespace.command`.

        Returns:
            The group name, or None when nothing sets one.
        """
        group = self.overrides.targets.lookup(cmd)
        return str(group) if group is not None else self.default_group

    def allowed_targets(self, cmd: str) -> tuple[str, ...]:
        """Return the targets a command may run on.

        Args:
            cmd: The command name, `namespace.command`.

        Returns:
            The group's targets; none when the command has no group.
        """
        group = self.group_of(cmd)
        return self.target_groups.get(group, ()) if group else ()


def is_whole(value: Any) -> bool:
    """Return whether a value is a whole number of at least 1, never a boolean or a fraction.

    Args:
        value: The value to check.

    Returns:
        True for an int of at least 1.
    """
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def one_line(value: Any) -> bool:
    """Return whether a value is one line of text of at most 120 characters.

    Args:
        value: The value to check.

    Returns:
        True for text that is not blank, holds no line break and is at most 120 characters.
    """
    return isinstance(value, str) and bool(value.strip()) and '\n' not in value and len(value) <= 120


class Reader:
    """Reads sections of the file, collecting every problem rather than stopping at the first."""

    def __init__(self) -> None:
        self.problems: list[str] = []

    def section(self, data: Any, where: str, allowed: tuple[str, ...]) -> dict[str, Any]:
        """Return a section as a mapping, naming each unknown field.

        Args:
            data: The section as read; None counts as empty.
            where: Where the section is, as the problems name it.
            allowed: The fields the section may have.

        Returns:
            The section, or an empty one when it is left out or is not a mapping.
        """
        if data is None:
            return {}
        if not isinstance(data, dict):
            self.problems.append(f'{where} must be a mapping')
            return {}
        for key in data:
            if key not in allowed:
                self.problems.append(f"{where}: unknown field '{key}'")
        return data

    def need(self, data: dict[str, Any], keys: tuple[str, ...], where: str) -> bool:
        """Name each required field that is missing, and return whether all are there.

        Args:
            data: The section.
            keys: The fields it must have.
            where: Where the section is, as the problems name it.

        Returns:
            True when every field is there.
        """
        missing = [key for key in keys if key not in data]
        self.problems += [f'{where} needs {key}' for key in missing]
        return not missing

    def whole(self, data: dict[str, Any], key: str, setting: str, default: int, maximum: int | None = None) -> int:
        """Return a number setting, or its default when it is left out.

        Args:
            data: The section.
            key: The field.
            setting: The setting as the problems name it, such as `limits.max_request_kb`.
            default: The value used when the field is left out or refused.
            maximum: The largest value allowed; None sets no top.

        Returns:
            The setting, or `default` when it is left out or refused.
        """
        if key not in data:
            return default
        value = data[key]
        if not is_whole(value):
            self.problems.append(f'{setting} must be a whole number of at least 1')
            return default
        if maximum is not None and value > maximum:
            self.problems.append(f'{setting} must be at most {maximum}')
            return default
        return int(value)


def _path(base: Path, text: str) -> Path:
    """Return a path from the configuration: absolute, from the home folder, or else in the instance folder.

    Args:
        base: The instance folder a relative path is in.
        text: The path as written.

    Returns:
        The path.
    """
    if text.startswith('~'):
        return expand_home(text)
    return base / text if not text.startswith('/') else Path(text)


def _listen(read: Reader, data: Any, base: Path) -> Listen:
    """Read the `listen` section.

    Args:
        read: Collects the problems.
        data: The section as read.
        base: The instance folder the TLS files may be named from.

    Returns:
        The section, with empty or default values in place of those refused.
    """
    section = read.section(data, 'listen', ('address', 'port', 'allow_from', 'address_wait_min', 'tls'))
    if data is None:
        read.problems.append('config.yaml needs listen')
    address = ''
    if 'address' not in section:
        if data is not None:
            read.problems.append('listen needs address')
    else:
        address = str(section['address'])
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            read.problems.append('listen.address must be an IP address')
        else:
            if parsed.is_unspecified:
                read.problems.append(f'listen.address {address} listens everywhere')
    port = read.whole(section, 'port', 'listen.port', 8750, maximum=65535)
    allow: list[str] = []
    raw_allow = section.get('allow_from')
    if 'allow_from' not in section:
        if data is not None:
            read.problems.append('listen needs allow_from')
    elif not isinstance(raw_allow, list):
        read.problems.append('listen.allow_from must be a list of addresses')
    elif not raw_allow:
        read.problems.append('listen.allow_from must list at least one address')
    else:
        for item in raw_allow:
            item_text = str(item)
            if '/' in item_text:
                read.problems.append(f"listen.allow_from: '{item_text}' is a network, not an exact address")
                continue
            try:
                ipaddress.ip_address(item_text)
            except ValueError:
                read.problems.append(f"listen.allow_from: '{item_text}' is not an IP address")
                continue
            allow.append(item_text)
    wait = read.whole(section, 'address_wait_min', 'listen.address_wait_min', 5)
    if 'address_wait_min' in section and is_whole(section['address_wait_min']) and section['address_wait_min'] > 60:
        read.problems.append('listen.address_wait_min must be from 1 to 60')
    tls: Tls | None = None
    if 'tls' not in section:
        if data is not None:
            read.problems.append('listen needs tls')
    else:
        tls = _tls(read, section['tls'], base)
    return Listen(address=address, port=port, allow_from=tuple(allow), address_wait_min=wait, tls=tls)


def _tls(read: Reader, value: Any, base: Path) -> Tls | None:
    """Read `listen.tls`: None when it is `disabled` or refused.

    Args:
        read: Collects the problems.
        value: The `tls` value as read.
        base: The instance folder the TLS files may be named from.

    Returns:
        The TLS files and when to warn before they expire, or None.
    """
    if value == 'disabled':
        return None
    if not isinstance(value, dict):
        read.problems.append('tls must be disabled or {cert, key}')
        return None
    section = read.section(value, 'listen.tls', ('cert', 'key', 'warn_after_days'))
    if not read.need(section, ('cert', 'key'), 'listen.tls'):
        return None
    days = 30
    if 'warn_after_days' in section:
        raw = section['warn_after_days']
        if is_whole(raw) and raw <= 365:
            days = int(raw)
        else:
            read.problems.append('listen.tls.warn_after_days must be from 1 to 365')
    return Tls(cert=_path(base, str(section['cert'])), key=_path(base, str(section['key'])), warn_after_days=days)


def _job_dir(read: Reader, section: dict[str, Any], where: str) -> str | None:
    """Return a target's `job_dir` as written, or None when it is left out or refused.

    Args:
        read: Collects the problems.
        section: The target's or jump host's section.
        where: Where the section is, as the problems name it.

    Returns:
        The path as written, or None.
    """
    if 'job_dir' not in section:
        return None
    value = section['job_dir']
    if not isinstance(value, str) or not (value.startswith('/') or value.startswith('~/')):
        read.problems.append(f'{where}.job_dir must be an absolute path or start with ~/')
        return None
    return value


def _description(read: Reader, section: dict[str, Any], where: str) -> str:
    """Return a target's description, or an empty one when it is left out.

    Args:
        read: Collects the problems.
        section: The target's section.
        where: Where the section is, as the problems name it.

    Returns:
        The description.
    """
    value = section.get('description', '')
    if 'description' in section and not one_line(value):
        read.problems.append(f'{where}.description must be one line of at most 120 characters')
    return str(value)


def _targets(read: Reader, data: Any, jumps: dict[str, JumpHost]) -> dict[str, Target]:
    """Read the `targets` section.

    Args:
        read: Collects the problems.
        data: The section as read.
        jumps: The jump hosts read, which an SSH target may name.

    Returns:
        The targets read, by name; a refused one is left out.
    """
    targets: dict[str, Target] = {}
    if data is None:
        return targets
    if not isinstance(data, dict):
        read.problems.append('targets must be a mapping of names to targets')
        return targets
    for name, value in data.items():
        problem = name_problem(name)
        if problem:
            read.problems.append(f"targets: '{name}' {problem}")
            continue
        where = f'targets.{name}'
        if not isinstance(value, dict):
            read.problems.append(f'{where} must be a mapping')
            continue
        protocol = value.get('protocol')
        if protocol == 'ssh':
            section = read.section(value, where, ('protocol', 'description', 'host', 'port', 'user', 'jump',
                                                  'job_dir'))
            complete = read.need(section, ('description', 'host', 'user'), where)
            description = _description(read, section, where)
            port = read.whole(section, 'port', f'{where}.port', 22, maximum=65535)
            jump = section.get('jump')
            if jump is not None and jump not in jumps:
                read.problems.append(f"{where}.jump names unknown jump host '{jump}'")
            job_dir = _job_dir(read, section, where)
            if complete:
                targets[name] = SshTarget(name=name, description=description, host=str(section['host']), port=port,
                                          user=str(section['user']), jump=jump, job_dir=job_dir)
        elif protocol == 'self':
            section = read.section(value, where, ('protocol', 'description', 'run_as', 'job_dir'))
            complete = read.need(section, ('description', 'run_as'), where)
            description = _description(read, section, where)
            job_dir = _job_dir(read, section, where)
            if complete:
                targets[name] = SelfTarget(name=name, description=description, run_as=str(section['run_as']),
                                           job_dir=job_dir)
        else:
            read.problems.append(f'{where}.protocol must be ssh or self')
    return targets


def _jumps(read: Reader, data: Any) -> dict[str, JumpHost]:
    """Read the `jump_hosts` section.

    Args:
        read: Collects the problems.
        data: The section as read.

    Returns:
        The jump hosts read, by name; a refused one is left out.
    """
    jumps: dict[str, JumpHost] = {}
    if data is None:
        return jumps
    if not isinstance(data, dict):
        read.problems.append('jump_hosts must be a mapping of names to jump hosts')
        return jumps
    for name, value in data.items():
        problem = name_problem(name)
        if problem:
            read.problems.append(f"jump_hosts: '{name}' {problem}")
            continue
        where = f'jump_hosts.{name}'
        section = read.section(value, where, ('host', 'port', 'user'))
        complete = read.need(section, ('host', 'user'), where)
        port = read.whole(section, 'port', f'{where}.port', 22, maximum=65535)
        if complete:
            jumps[name] = JumpHost(name=name, host=str(section['host']), port=port, user=str(section['user']))
    return jumps


def _groups(read: Reader, data: Any, targets: dict[str, Any], declared: set[str]) -> dict[str, tuple[str, ...]]:
    """Read the `target_groups` section.

    Args:
        read: Collects the problems.
        data: The section as read.
        targets: The targets read.
        declared: Every target name the file declares, refused ones included, so a refused target is not named twice.

    Returns:
        The groups read, by name, each with its targets.
    """
    groups: dict[str, tuple[str, ...]] = {}
    if data is None:
        return groups
    if not isinstance(data, dict):
        read.problems.append('target_groups must be a mapping of names to lists of targets')
        return groups
    for name, members in data.items():
        problem = name_problem(name)
        if problem:
            read.problems.append(f"target_groups: '{name}' {problem}")
            continue
        if not isinstance(members, list) or not members:
            read.problems.append(f'target_groups.{name} must list at least one target')
            continue
        for member in members:
            if member not in targets and member not in declared:
                read.problems.append(f"target_groups.{name} names unknown target '{member}'")
        groups[name] = tuple(str(member) for member in members)
    return groups


def _overrides(read: Reader, data: Any, groups: dict[str, Any], max_request_kb: int) -> Overrides:
    """Read the `command_overrides` section.

    Args:
        read: Collects the problems.
        data: The section as read.
        groups: The target groups read, which a `targets` override must name.
        max_request_kb: The largest request, in KB; no `max_args_kb` override may be above it.

    Returns:
        The overrides read; a refused one is left out.
    """
    section = read.section(data, 'command_overrides', ('execution', 'targets', 'max_args_kb'))
    maps: dict[str, OverrideMap] = {}
    for kind in ('execution', 'targets', 'max_args_kb'):
        sub = read.section(section.get(kind), f'command_overrides.{kind}', ('packs', 'commands'))
        entries: dict[str, dict[str, Any]] = {'packs': {}, 'commands': {}}
        for scope in ('packs', 'commands'):
            for name, value in (sub.get(scope) or {}).items():
                where = f'command_overrides.{kind} for {name}'
                if kind == 'execution' and value not in EXECUTIONS:
                    read.problems.append(f'{where} must be manual, auto or disabled')
                elif kind == 'targets' and value not in groups:
                    read.problems.append(f"{where} names unknown group '{value}'")
                elif kind == 'max_args_kb' and not is_whole(value):
                    read.problems.append(f'{where} must be a whole number of at least 1')
                elif kind == 'max_args_kb' and value > max_request_kb:
                    read.problems.append(f'command_overrides.max_args_kb for {name} is {value}, above '
                                         f'limits.max_request_kb {max_request_kb}')
                else:
                    entries[scope][str(name)] = value
        maps[kind] = OverrideMap(packs=entries['packs'], commands=entries['commands'])
    return Overrides(**maps)


def _channels(read: Reader, data: Any) -> dict[str, Channel]:
    """Read `approvals.channels`.

    Args:
        read: Collects the problems.
        data: The section as read.

    Returns:
        The channels read, by kind; a refused one is left out.
    """
    channels: dict[str, Channel] = {}
    if data is None:
        return channels
    if not isinstance(data, dict):
        read.problems.append('approvals.channels must be a mapping')
        return channels
    for name, value in data.items():
        where = f'approvals.channels.{name}'
        if name == 'telegram':
            section = read.section(value, where, ('bot_token', 'chat_id', 'allowed_users'))
            if not read.need(section, ('bot_token', 'chat_id', 'allowed_users'), where):
                continue
            users = _users(read, section['allowed_users'], where, int)
            chat = section['chat_id']
            if not isinstance(chat, int) or isinstance(chat, bool):
                read.problems.append(f'{where}.chat_id must be a chat ID')
                continue
            if users is not None:
                channels[name] = TelegramChannel(bot_token=str(section['bot_token']), chat_id=chat,
                                                 allowed_users=tuple(int(user) for user in users))
        elif name == 'slack':
            section = read.section(value, where, ('bot_token', 'app_token', 'channel', 'allowed_users'))
            if not read.need(section, ('bot_token', 'app_token', 'channel', 'allowed_users'), where):
                continue
            users = _users(read, section['allowed_users'], where, str)
            if users is not None:
                channels[name] = SlackChannel(bot_token=str(section['bot_token']), app_token=str(section['app_token']),
                                              channel=str(section['channel']),
                                              allowed_users=tuple(str(user) for user in users))
        else:
            read.problems.append(f"approvals.channels: unknown channel '{name}'")
    return channels


def _users(read: Reader, value: Any, where: str, kind: type) -> list[Any] | None:
    """Return a channel's `allowed_users`, or None when the list is refused.

    Args:
        read: Collects the problems.
        value: The list as read.
        where: Where the channel is, as the problems name it.
        kind: The type every ID must be: `int` for Telegram, `str` for Slack.

    Returns:
        The IDs, or None.
    """
    if not isinstance(value, list):
        read.problems.append(f'{where}.allowed_users must be a list of user IDs')
        return None
    if not value:
        read.problems.append(f'{where}.allowed_users must not be empty')
        return None
    if kind is int and not all(isinstance(user, int) and not isinstance(user, bool) for user in value):
        read.problems.append(f'{where}.allowed_users lists user IDs, never usernames')
        return None
    if kind is str and not all(isinstance(user, str) and user for user in value):
        read.problems.append(f'{where}.allowed_users lists member IDs, such as U0123ABCD')
        return None
    return value


def parse_config(raw: bytes, paths: InstancePaths) -> Config:
    """Read a configuration and check it, raising with every problem found.

    Args:
        raw: The bytes of `config.yaml`.
        paths: The instance's paths, which relative paths are read from.

    Returns:
        The configuration.

    Raises:
        ConfigError: When the file does not load or has any problem, with every one of them.
    """
    try:
        data = loads(raw)
    except YamlError as error:
        raise ConfigError([f'config.yaml does not load: {error}']) from error
    if not isinstance(data, dict):
        raise ConfigError(['config.yaml must be a mapping of sections'])
    read = Reader()
    read.section(data, 'config.yaml', TOP)
    listen = _listen(read, data.get('listen'), paths.base)
    jumps = _jumps(read, data.get('jump_hosts'))
    declared = set(data.get('targets') or {}) if isinstance(data.get('targets'), dict) else set()
    targets = _targets(read, data.get('targets'), jumps)
    groups = _groups(read, data.get('target_groups'), targets, declared)
    default_target = data.get('default_target')
    if default_target is not None and default_target not in declared:
        read.problems.append(f"default_target names unknown target '{default_target}'")
    default_group = data.get('default_group')
    if default_group is not None and default_group not in groups:
        read.problems.append(f"default_group names unknown group '{default_group}'")
    defaults_section = read.section(data.get('defaults'), 'defaults', ('timeout_s', 'validator_timeout_s'))
    defaults = Defaults(
        timeout_s=read.whole(defaults_section, 'timeout_s', 'defaults.timeout_s', 600),
        validator_timeout_s=read.whole(defaults_section, 'validator_timeout_s', 'defaults.validator_timeout_s', 5,
                                       maximum=30),
    )
    limits_section = read.section(data.get('limits'), 'limits', ('active_jobs_per_token', 'max_request_kb',
                                                                 'max_args_kb', 'validator_stderr_kb'))
    limits = Limits(
        active_jobs_per_token=read.whole(limits_section, 'active_jobs_per_token', 'limits.active_jobs_per_token', 20),
        max_request_kb=read.whole(limits_section, 'max_request_kb', 'limits.max_request_kb', 1024),
        max_args_kb=read.whole(limits_section, 'max_args_kb', 'limits.max_args_kb', 64),
        validator_stderr_kb=read.whole(limits_section, 'validator_stderr_kb', 'limits.validator_stderr_kb', 4,
                                       maximum=10240),
    )
    if limits.max_args_kb > limits.max_request_kb:
        read.problems.append(f'limits.max_args_kb is {limits.max_args_kb}, above limits.max_request_kb '
                             f'{limits.max_request_kb}')
    storage = _storage(read, data.get('storage'), paths)
    approvals_section = read.section(data.get('approvals'), 'approvals', ('expire_after_min', 'channels'))
    approvals = Approvals(
        expire_after_min=read.whole(approvals_section, 'expire_after_min', 'approvals.expire_after_min', 30),
        channels=_channels(read, approvals_section.get('channels')),
    )
    overrides = _overrides(read, data.get('command_overrides'), groups, limits.max_request_kb)
    if read.problems:
        raise ConfigError(read.problems)
    return Config(listen=listen, targets=targets, jump_hosts=jumps, target_groups=groups, default_target=default_target,
                  default_group=default_group, overrides=overrides, approvals=approvals, defaults=defaults,
                  limits=limits, storage=storage, raw=raw)


def _storage(read: Reader, data: Any, paths: InstancePaths) -> Storage:
    """Read the `storage` section.

    Args:
        read: Collects the problems.
        data: The section as read.
        paths: The instance's paths; only the default configuration may leave `storage.dir` out.

    Returns:
        The section, with defaults in place of what is left out or refused.
    """
    from shell_gate.paths import default_storage  # pylint: disable=import-outside-toplevel
    section = read.section(data, 'storage', ('dir', 'keep_jobs_days'))
    keep = read.whole(section, 'keep_jobs_days', 'storage.keep_jobs_days', 30)
    folder = default_storage()
    if 'dir' in section:
        value = section['dir']
        if not isinstance(value, str) or not (value.startswith('/') or value.startswith('~/')):
            read.problems.append('storage.dir must be an absolute path or start with ~/')
        else:
            folder = expand_home(value)
    elif not paths.is_default:
        read.problems.append('storage.dir is required with any configuration file but the default')
    return Storage(dir=folder, keep_jobs_days=keep)
