"""Every startup check, run before a single request is accepted; every problem is reported, not just the first."""
from __future__ import annotations

import ipaddress
import os
import platform
import pwd
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import psutil
from cryptography import x509

from shell_gate.approvals import missing_extra
from shell_gate.config import Config, ConfigError, SelfTarget, SshTarget, load_config
from shell_gate.hostkeys import pinned_keys
from shell_gate.packs import Catalog, override_problems, scan
from shell_gate.paths import InstancePaths, owner_only
from shell_gate.wrapper import BASH_CANDIDATES

LOOPBACK_WARNING = (
    'This is allowed for development and testing purposes only. Having the client and the MCP server on the same '
    'machine will most likely defeat the purpose of the MCP server itself, and make it a burden: an extra, unneeded '
    'layer.'
)


@dataclass
class CheckResult:
    """What the checks found: the configuration and packs when they load, every problem and every warning."""

    config: Config | None = None
    catalog: Catalog | None = None
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    address_missing: bool = False


def platform_problem() -> str | None:
    """Linux and macOS only, and never as root: checked before anything else."""
    if platform.system() not in ('Linux', 'Darwin'):
        return 'shell-gate supports Linux and macOS only'
    if os.geteuid() == 0:
        return 'shell-gate must not run as root'
    return None


def interface_addresses() -> set[str]:
    """Every address on one of the gate machine's own network interfaces."""
    found = set()
    for entries in psutil.net_if_addrs().values():
        for entry in entries:
            found.add(entry.address.split('%', 1)[0])
    return found


def bash5() -> str | None:
    """The first `bash` 5 or newer in the fixed list, by its full path."""
    for path in BASH_CANDIDATES:
        if not os.access(path, os.X_OK):
            continue
        done = subprocess.run([path, '-c', '[ "${BASH_VERSINFO[0]}" -ge 5 ]'], check=False, capture_output=True)
        if done.returncode == 0:
            return path
    return None


def _owner_only_files(config: Config, problems: list[str]) -> None:
    paths = config.paths
    for path in (paths.config, paths.known_hosts, paths.tokens, paths.keys):
        if path.exists() and not owner_only(path):
            problems.append(f'{path} can be read by others; only its owner may read it (chmod go-rwx)')
    if paths.keys.is_dir():
        for key in paths.keys.iterdir():
            if key.name.endswith('_ed25519') or key.name == 'tls_key.pem':
                if not owner_only(key):
                    problems.append(f'{key} can be read by others; only its owner may read it')
    resolved = paths.config.resolve()
    for inside in (paths.commands, config.storage_dir / 'jobs'):
        if resolved.is_relative_to(inside.resolve()):
            problems.append(f'the configuration file may not sit inside {inside}')


def _target_checks(config: Config, problems: list[str], warnings: list[str]) -> None:
    paths = config.paths
    layer_user = pwd.getpwuid(os.getuid()).pw_name
    found_bash: str | None | bool = False
    for target in config.targets.values():
        if isinstance(target, SshTarget):
            key = paths.target_key(target.name)
            if not key.is_file():
                problems.append(f'no key for {target.name}; run shell-gate target init {target.name}')
            if not pinned_keys(paths.known_hosts, target.host, target.port):
                problems.append(f'no pinned host key for {target.name}; run shell-gate target add {target.name}')
            continue
        assert isinstance(target, SelfTarget)
        if found_bash is False:
            found_bash = bash5()
        if found_bash is None:
            problems.append(f'self target {target.name}: no bash 5 or newer in {", ".join(BASH_CANDIDATES)}; '
                            'install one, such as with brew install bash')
        try:
            pwd.getpwnam(target.run_as)
        except KeyError:
            problems.append(f'self target {target.name}: run_as user {target.run_as} does not exist')
            continue
        if target.run_as == layer_user:
            warnings.append(f'self target {target.name} runs as the layer\'s own user, {layer_user}: its commands '
                            'can reach the keys, config.yaml, commands/, the audit log and shell-gate approve')
            continue
        done = subprocess.run(['sudo', '-n', '-u', target.run_as, 'true'], check=False, capture_output=True,
                              stdin=subprocess.DEVNULL)
        if done.returncode != 0:
            problems.append(f'self target {target.name}: sudo -n -u {target.run_as} true failed; the sudo rule is '
                            f'missing or asks for a password: {done.stderr.decode(errors="replace").strip()}')
    for jump in config.jump_hosts.values():
        if not paths.jump_key(jump.name).is_file():
            problems.append(f'no key for jump host {jump.name}; run shell-gate jump init {jump.name}')
        if not pinned_keys(paths.known_hosts, jump.host, jump.port):
            problems.append(f'no pinned host key for jump host {jump.name}; run shell-gate jump add {jump.name}')


def certificate_checks(config: Config, problems: list[str], warnings: list[str]) -> None:
    """The TLS certificate: readable, not expired, naming the listen address; warnings for its age and for a CA."""
    tls = config.listen.tls
    address = config.listen.address
    if tls is None:
        if not ipaddress.ip_address(address).is_loopback:
            warnings.append(f'TLS is disabled on {address}: every token and job output crosses the network in plain '
                            'text. This is safe only on a network where every machine is yours.')
        return
    cert_path = config.paths.base / tls.cert
    key_path = config.paths.base / tls.key
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    except (OSError, ValueError) as error:
        problems.append(f'the TLS certificate {cert_path} cannot be read: {error}; run shell-gate tls init')
        return
    if not key_path.is_file():
        problems.append(f'the TLS key {key_path} does not exist; run shell-gate tls init')
    elif not owner_only(key_path):
        problems.append(f'the TLS key {key_path} can be read by others; only its owner may read it')
    now = datetime.now(UTC)
    if cert.not_valid_after_utc < now:
        problems.append('the TLS certificate has expired; run shell-gate tls init')
    try:
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        ips = [str(ip) for ip in names.get_values_for_type(x509.IPAddress)]
    except x509.ExtensionNotFound:
        ips = []
    if str(ipaddress.ip_address(address)) not in ips:
        problems.append(f'the TLS certificate does not name the listen address {address}; run shell-gate tls init')
    age = (now - cert.not_valid_before_utc).days
    if age > tls.warn_after_days:
        warnings.append(f'the TLS certificate is {age} days old, past warn_after_days {tls.warn_after_days}; run '
                        'shell-gate tls init to make a new one')
    is_ca = False
    try:
        is_ca = cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    except x509.ExtensionNotFound:
        pass
    try:
        is_ca = is_ca or cert.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign
    except x509.ExtensionNotFound:
        pass
    if is_ca:
        warnings.append('the TLS certificate is an authority: a copy of its key could sign a certificate for any '
                        'site its clients visit; tls init makes one that cannot')


def _listen_checks(config: Config, result: CheckResult) -> None:
    address = config.listen.address
    if address not in interface_addresses():
        result.address_missing = True
    elif ipaddress.ip_address(address).is_loopback:
        result.warnings.append(LOOPBACK_WARNING)
    certificate_checks(config, result.problems, result.warnings)
    for name in config.channels:
        command = missing_extra(name)
        if command is not None:
            result.problems.append(f'approval channel {name} needs its extra; install it with {command}')


def storage_checks(config: Config, problems: list[str]) -> None:
    """The storage folder: created when missing, readable only by its owner, and writable."""
    storage = config.storage_dir
    if not storage.exists():
        try:
            storage.mkdir(parents=True, mode=0o700)
        except OSError as error:
            problems.append(f'the storage folder {storage} cannot be created: {error.strerror}')
            return
    if not owner_only(storage):
        problems.append(f'the storage folder {storage} can be read by others; only its owner may read it')
    if not os.access(storage, os.W_OK):
        problems.append(f'the storage folder {storage} is not writable')


def check_instance(paths: InstancePaths, *, with_packs: bool = True) -> CheckResult:
    """Run every startup check but the two only starting a server needs: the free port and the storage lock."""
    result = CheckResult()
    problem = platform_problem()
    if problem:
        result.problems.append(problem)
        return result
    try:
        config = load_config(paths)
    except ConfigError as error:
        result.problems.extend(error.problems)
        return result
    result.config = config
    if not owner_only(paths.config):
        result.problems.append(f'{paths.config} can be read by others; only its owner may read it (chmod 600)')
    _owner_only_files(config, result.problems)
    catalog = scan(config)
    result.catalog = catalog
    if with_packs:
        result.problems.extend(catalog.all_problems())
    result.problems.extend(override_problems(config, catalog))
    _target_checks(config, result.problems, result.warnings)
    _listen_checks(config, result)
    storage_checks(config, result.problems)
    return result


def backup_copy(config: Config) -> Path:
    """Keep the bytes a start or a reload applied, next to the configuration file, once per distinct content."""
    base = config.paths.config
    copies = sorted(base.parent.glob(base.name + '.*.bak'))
    if copies and copies[-1].read_bytes() == config.raw:
        return copies[-1]
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    path = base.with_name(f'{base.name}.{stamp}.bak')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as handle:
        handle.write(config.raw)
    return path
