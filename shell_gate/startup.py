"""The startup checks: every definition, the machine and the network, before a single request is accepted."""
import asyncio
import datetime
import importlib.util
import ipaddress
import os
import pwd
import re
import socket
import subprocess
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import psutil
from cryptography import x509

from shell_gate.config import Config, ConfigError, SelfTarget, SshTarget, parse_config
from shell_gate.hostkeys import pinned_keys
from shell_gate.packs import installed, tree_problems
from shell_gate.paths import InstancePaths, home_of, owner_only
from shell_gate.wrapper import BASH_CANDIDATES
from shell_gate.yamlio import YamlError, loads

LOOPBACK_WARNING = ('This is allowed for development and testing purposes only. Having the client and the MCP server '
                    'on the same machine will most likely defeat the purpose of the MCP server itself, and make it a '
                    'burden: an extra, unneeded layer.')
AUTHORITY_WARNING = ('the TLS certificate is an authority: a copy of its key could sign a certificate for any site '
                     'its clients visit; tls init makes one that cannot')
EXTRAS = {'telegram': ('httpx',), 'slack': ('slack_sdk', 'aiohttp')}
LOOK_S = 3.0


class Probe(Protocol):
    """The machine, as the startup checks see it."""

    def interface_addresses(self) -> set[str]:
        """Return the addresses on the machine's network interfaces."""

    def user_home(self, name: str) -> Path | None:
        """Return a user's home folder, or None when there is no such user."""

    def own_user(self) -> str:
        """Return the user the layer runs as."""

    def sudo_works(self, user: str) -> bool:
        """Return whether `sudo -n -u <user> true` works."""

    def local_bashes(self) -> list[tuple[str, str]]:
        """Return each bash found in the fixed list, with its version."""

    def extra_installed(self, channel: str) -> bool:
        """Return whether a channel's extra is installed."""

    def port_free(self, address: str, port: int) -> bool:
        """Return whether the server could listen on a port."""


class SystemProbe:
    """The real machine."""

    def interface_addresses(self) -> set[str]:
        """Return the addresses on the machine's interfaces, through psutil, the same on Linux and macOS."""
        found = set()
        for addresses in psutil.net_if_addrs().values():
            for item in addresses:
                if item.family in (socket.AF_INET, socket.AF_INET6):
                    found.add(item.address.split('%')[0])
        return found

    def user_home(self, name: str) -> Path | None:
        """Return a user's home folder from the user records."""
        return home_of(name)

    def own_user(self) -> str:
        """Return the user the layer runs as."""
        return pwd.getpwuid(os.getuid()).pw_name

    def sudo_works(self, user: str) -> bool:
        """Return whether the `sudo` rule for a `run_as` user works without a password."""
        try:
            return subprocess.run(['sudo', '-n', '-u', user, 'true'], capture_output=True, timeout=20,
                                  check=False).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def local_bashes(self) -> list[tuple[str, str]]:
        """Return each bash in the fixed list on this machine, with its version."""
        found = []
        for path in BASH_CANDIDATES:
            if not os.access(path, os.X_OK):
                continue
            try:
                done = subprocess.run([path, '-c', 'echo "$BASH_VERSION"'], capture_output=True, text=True,
                                      timeout=10, check=False)
            except (OSError, subprocess.TimeoutExpired):
                continue
            match = re.match(r'[0-9.]+', done.stdout.strip())
            found.append((path, match.group(0) if match else 'unknown'))
        return found

    def extra_installed(self, channel: str) -> bool:
        """Return whether every library of a channel's extra can be imported."""
        return all(importlib.util.find_spec(module) is not None for module in EXTRAS.get(channel, ()))

    def port_free(self, address: str, port: int) -> bool:
        """Return whether a port on an address can be listened on now."""
        family = socket.AF_INET6 if ':' in address else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind((address, port))
            except OSError:
                return False
        return True


@dataclass
class Report:
    """What the checks found: problems stop startup, warnings do not."""

    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    address_missing: bool = False


def platform_problem(system: str, euid: int) -> str | None:
    """Return why the layer refuses to run on this system or as this user, before any other check."""
    if system not in ('Linux', 'Darwin'):
        return 'shell-gate supports Linux and macOS only'
    if euid == 0:
        return 'shell-gate must not run as root'
    return None


def _private(path: Path, folder: bool = False) -> str | None:
    if not path.exists() or owner_only(path):
        return None
    return f'{path} can be read by others than its owner; run chmod {700 if folder else 600} {path}'


def _same(first: str, second: str) -> bool:
    try:
        return ipaddress.ip_address(first) == ipaddress.ip_address(second)
    except ValueError:
        return first == second


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r'\d+', text)[:2])


def _targets(config: Config, paths: InstancePaths, probe: Probe, report: Report) -> None:
    bashes: list[tuple[str, str]] | None = None
    own = probe.own_user()
    for name, target in config.targets.items():
        if isinstance(target, SshTarget):
            key = paths.target_key(name)
            if not key.exists():
                report.problems.append(f'no key for {name}; run shell-gate target init {name}')
            elif problem := _private(key):
                report.problems.append(problem)
            if not pinned_keys(paths.known_hosts, target.host, target.port):
                report.problems.append(f'no host key pinned for {name}; run shell-gate target add {name}')
            continue
        assert isinstance(target, SelfTarget)
        if probe.user_home(target.run_as) is None:
            report.problems.append(f"targets.{name}.run_as names user '{target.run_as}', who does not exist")
        elif target.run_as == own:
            report.warnings.append(f"target {name} runs commands as shell-gate's own user: they can reach everything "
                                   'the layer can, its keys, config.yaml, commands/, the audit log and '
                                   'shell-gate approve')
        elif not probe.sudo_works(target.run_as):
            report.problems.append(f'sudo -n -u {target.run_as} true failed for targets.{name}: the sudo rule for '
                                   'the run_as user is missing or asks for a password')
        if bashes is None:
            bashes = probe.local_bashes()
        if not any(_version(version) >= (5,) for _, version in bashes):
            found = ', '.join(f'{path} {version}' for path, version in bashes) or 'none'
            report.problems.append(f'targets.{name}: no bash 5 or newer in {", ".join(BASH_CANDIDATES[:-1])} and '
                                   f'{BASH_CANDIDATES[-1]}: found {found}; install one with brew install bash, or '
                                   'link one into /usr/local/bin/bash')
    for name, jump in config.jump_hosts.items():
        key = paths.jump_key(name)
        if not key.exists():
            report.problems.append(f'no key for jump host {name}; run shell-gate jump init {name}')
        elif problem := _private(key):
            report.problems.append(problem)
        if not pinned_keys(paths.known_hosts, jump.host, jump.port):
            report.problems.append(f'no host key pinned for jump host {name}; run shell-gate jump add {name}')


def certificate_checks(config: Config, report: Report, now: datetime.datetime | None = None) -> None:
    """Check the TLS certificate and key: refuse an expired one or one not naming the address, warn otherwise."""
    tls = config.listen.tls
    if tls is None:
        return
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if not tls.key.exists():
        report.problems.append(f'the TLS key {tls.key} cannot be read; run shell-gate tls init')
    elif problem := _private(tls.key):
        report.problems.append(problem)
    try:
        cert = x509.load_pem_x509_certificate(tls.cert.read_bytes())
    except (OSError, ValueError) as error:
        report.problems.append(f'the TLS certificate {tls.cert} cannot be read: {error}; run shell-gate tls init')
        return
    if cert.not_valid_after_utc <= now:
        report.problems.append(f'the TLS certificate {tls.cert} has expired; run shell-gate tls init')
    if not _names(cert, config.listen.address):
        report.problems.append(f'the TLS certificate does not name {config.listen.address}; run shell-gate tls init')
    age = round((now - cert.not_valid_before_utc).total_seconds() / 86400)
    if age > tls.warn_after_days:
        report.warnings.append(f'the TLS certificate is {age} days old, past warn_after_days {tls.warn_after_days}; '
                               'run shell-gate tls init to make a new one')
    if is_authority(cert):
        report.warnings.append(AUTHORITY_WARNING)


def is_authority(cert: x509.Certificate) -> bool:
    """Return whether a certificate can sign others: an authority, or a key usage that allows it."""
    try:
        if cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
            return True
    except x509.ExtensionNotFound:
        pass
    try:
        return bool(cert.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign)
    except x509.ExtensionNotFound:
        return False


def _names(cert: x509.Certificate, address: str) -> bool:
    try:
        alt = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return False
    for ip in alt.get_values_for_type(x509.IPAddress):
        if _same(str(ip), address):
            return True
    return address in alt.get_values_for_type(x509.DNSName)


def _listen(config: Config, probe: Probe, report: Report, serving: bool) -> bool:
    """Check the listen section; return whether its address is on an interface."""
    listen = config.listen
    addresses = probe.interface_addresses()
    present = any(_same(listen.address, item) for item in addresses)
    loopback = ipaddress.ip_address(listen.address).is_loopback
    if loopback:
        report.warnings.append(LOOPBACK_WARNING)
    elif listen.tls is None:
        report.warnings.append(f'TLS is disabled on {listen.address}: every token and job output crosses the network '
                               'in plain text. This is safe only on a network where every machine is yours.')
    if serving and present and not probe.port_free(listen.address, listen.port):
        report.problems.append(f'port {listen.port} on {listen.address} is already in use')
    certificate_checks(config, report)
    return present


def override_problems(config: Config, commands: Path) -> list[str]:
    """Name every override that names a pack or a command that does not exist."""
    packs = set(installed(commands))
    problems = []
    for kind in ('execution', 'targets', 'max_args_kb'):
        overrides = getattr(config.overrides, kind)
        for pack in overrides.packs:
            if pack not in packs:
                problems.append(f"command_overrides.{kind} names pack '{pack}', which is not installed")
        for name in overrides.commands:
            if not commands.joinpath(*name.split('.'), 'command.yaml').is_file():
                problems.append(f"command_overrides.{kind} names '{name}', which does not exist")
    return problems


def _storage(config: Config, report: Report) -> None:
    folder = config.storage.dir
    if not folder.exists():
        try:
            folder.mkdir(mode=0o700, parents=True)
        except OSError as error:
            report.problems.append(f'the storage folder {folder} could not be created: {error}')
            return
    if problem := _private(folder, folder=True):
        report.problems.append(problem)
    elif not os.access(folder, os.W_OK):
        report.problems.append(f'the storage folder {folder} is not writable')


def _inside(config_path: Path, config: Config) -> bool:
    for parent in config_path.parents:
        if (parent / 'packs.lock').exists():
            return True
    try:
        config_path.relative_to(config.storage.dir / 'jobs')
    except ValueError:
        return False
    return True


def _raw_address(raw: bytes) -> str | None:
    try:
        address = str(loads(raw)['listen']['address'])
        ipaddress.ip_address(address)
    except (YamlError, KeyError, TypeError, ValueError):
        return None
    return address


def check_instance(paths: InstancePaths, raw: bytes, *, probe: Probe, serving: bool, reloading: bool = False,
                   commands: Path | None = None) -> tuple[Config | None, Report]:
    """Run every startup check and report every problem, not only the first."""
    report = Report()
    for path in (paths.config, paths.tokens, paths.known_hosts):
        if problem := _private(path):
            report.problems.append(problem)
    if problem := _private(paths.keys, folder=True):
        report.problems.append(problem)
    try:
        config = parse_config(raw, paths)
    except ConfigError as error:
        report.problems = error.problems + report.problems
        address = _raw_address(raw)
        addresses = probe.interface_addresses()
        if address is not None and not any(_same(address, item) for item in addresses):
            report.problems.append(f'listen.address {address} is not on any interface of this machine; '
                                   f'found: {", ".join(sorted(addresses))}')
        return None, report
    commands = commands or paths.commands
    if _inside(paths.config, config):
        report.problems.append('config.yaml must not sit inside commands/ or the job folders')
    found = tree_problems(commands, max_args_kb=config.limits.max_args_kb)
    if reloading:
        found = [problem for problem in found if 'above limits.max_args_kb' in problem]
    report.problems += found
    report.problems += override_problems(config, commands)
    _targets(config, paths, probe, report)
    present = _listen(config, probe, report, serving)
    for name in config.approvals.channels:
        if not probe.extra_installed(name):
            report.problems.append(f'approvals.channels.{name} needs the {name} extra; install it with '
                                   f"uv tool install 'shell-gate-mcp[{name}]'")
    _storage(config, report)
    if not present:
        if report.problems:
            found_addresses = ', '.join(sorted(probe.interface_addresses()))
            report.problems.append(f'listen.address {config.listen.address} is not on any interface of this machine; '
                                   f'found: {found_addresses}')
        else:
            report.address_missing = True
    return config, report


async def wait_for_address(config: Config, probe: Probe, say: Callable[[str], object],
                           clock: Callable[[], float] = time.time,
                           sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> str | None:
    """Wait for the listen address to appear, up to `address_wait_min`; return the refusal when it never does."""
    address = config.listen.address
    minutes = config.listen.address_wait_min

    def present() -> bool:
        return any(_same(address, item) for item in probe.interface_addresses())

    if present():
        return None
    unit = 'minute' if minutes == 1 else 'minutes'
    say(f'listen.address {address} is not on any interface yet; waiting up to {minutes} {unit} for it')
    deadline = clock() + minutes * 60
    while clock() < deadline:
        await sleep(LOOK_S)
        if present():
            say(f'listen.address {address} appeared; starting')
            return None
    found = ', '.join(sorted(probe.interface_addresses()))
    return f'listen.address {address} did not appear within {minutes} {unit}; found: {found}'
