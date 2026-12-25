"""The commands that set up targets, jump hosts and TLS: keys, host keys, certificates and `target test`."""
import asyncio
import base64
import datetime
import hashlib
import ipaddress
import os
import pwd
import secrets
import subprocess
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from shell_gate.audit import AuditLog
from shell_gate.config import Config, JumpHost, SelfTarget, SshTarget, Target
from shell_gate.hostkeys import fingerprint, host_pattern, replace_keys
from shell_gate.paths import InstancePaths, home_of, write_private
from shell_gate.transport import Launcher, describe_failure, jump_proxy, needs_scope, self_argv, ssh_argv, ssh_base
from shell_gate.wrapper import ExitRecord, Frame, WrapperCall, read_frames

Say = Callable[[str], Any]
Ask = Callable[[str], str]
CERT_DAYS = 825
PROBE_TEXT = 'it\'s "quoted" $HOME `id` ; & | * ? ~ \\ end'
KILLED_BY_LOGIND = ("a job did not survive its connection: the test job's keeper or command was gone once its first "
                    'connection closed. On systemd, KillUserProcesses=yes in logind.conf does this; exclude the user '
                    'with KillExcludeUsers')


def sudo_user() -> str | None:
    """Return the person who ran this command through `sudo`, if any.

    Returns:
        `SUDO_USER`, or None when it is not set.
    """
    return os.environ.get('SUDO_USER') or None


def make_key(path: Path, comment: str) -> str:
    """Create an ed25519 key with no passphrase, readable only by its owner, and return its public line.

    Args:
        path: Where the private key goes; the public key goes next to it.
        comment: The key's comment.

    Returns:
        The public key as `type base64`, without its comment.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for old in (path, path.with_name(path.name + '.pub')):
        old.unlink(missing_ok=True)
    subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', comment, '-f', str(path)], check=True,
                   capture_output=True)
    path.chmod(0o600)
    return ' '.join(path.with_name(path.name + '.pub').read_text().split()[:2])


def _ssh_target(config: Config, name: str) -> SshTarget:
    """Return an SSH target of the instance, or refuse a name that is not one.

    Args:
        config: The instance's configuration.
        name: The target name.

    Returns:
        The target.

    Raises:
        RuntimeError: When the name is not an SSH target of the instance.
    """
    target = config.targets.get(name)
    if not isinstance(target, SshTarget):
        raise RuntimeError(f'{name} is not an SSH target of this instance')
    return target


def target_init(paths: InstancePaths, config: Config, name: str, *, from_address: str, say: Say,
                audit: AuditLog) -> None:
    """Create an SSH target's key and print the restricted line to add on the target.

    Args:
        paths: The instance's paths.
        config: The instance's configuration.
        name: The SSH target.
        from_address: The address the target sees the gate machine connect from, written into the key's `from=`.
        say: Prints one line for the person.
        audit: The audit log.

    Raises:
        RuntimeError: When the name is not an SSH target of the instance, or it has a key already.
    """
    _ssh_target(config, name)
    key = paths.target_key(name)
    if key.exists():
        raise RuntimeError(f'{key} exists; to replace it, run shell-gate target rotate-key {name}')
    public = make_key(key, name)
    say(f'Add this line to ~/.ssh/authorized_keys of the target user on {name}:')
    say(f'restrict,from="{from_address}" {public} shell-gate-mcp {name}')
    audit.write('target_init', target=name, fingerprint=fingerprint(public), sudo_user=sudo_user())


def jump_init(paths: InstancePaths, config: Config, name: str, *, from_address: str, say: Say,
              audit: AuditLog) -> None:
    """Create a jump host's key and print the line that lets it forward and nothing more.

    Args:
        paths: The instance's paths.
        config: The instance's configuration.
        name: The jump host.
        from_address: The address the target sees the gate machine connect from, written into the key's `from=`.
        say: Prints one line for the person.
        audit: The audit log.

    Raises:
        RuntimeError: When the name is not a jump host of the instance, or it has a key already.
    """
    if name not in config.jump_hosts:
        raise RuntimeError(f'{name} is not a jump host of this instance')
    key = paths.jump_key(name)
    if key.exists():
        raise RuntimeError(f'{key} exists; to replace it, run shell-gate jump rotate-key {name}')
    public = make_key(key, name)
    say(f'Add this line to ~/.ssh/authorized_keys of the jump user on {name}:')
    say(f'restrict,port-forwarding,command="false",from="{from_address}" {public} shell-gate-mcp {name}')
    audit.write('jump_init', jump_host=name, fingerprint=fingerprint(public), sudo_user=sudo_user())


async def scan_host_key(paths: InstancePaths, host: str, port: int, jump: JumpHost | None) -> list[str]:
    """Make a first connection and return the host keys the server offered, as `known_hosts` lines.

    Args:
        paths: The instance's paths, which place the jump host's key.
        host: The host name or address.
        port: The SSH port.
        jump: The jump host to go through; None connects directly.

    Returns:
        The lines; none when the host offered no key.
    """
    with tempfile.TemporaryDirectory() as folder:
        found = Path(folder) / 'known_hosts'
        argv = ['ssh', '-F', 'none', '-o', f'UserKnownHostsFile={found}', '-o', 'GlobalKnownHostsFile=/dev/null',
                '-o', 'StrictHostKeyChecking=accept-new', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                '-o', 'PasswordAuthentication=no', '-o', 'PubkeyAuthentication=no', '-o', 'HashKnownHosts=no']
        if jump is not None:
            argv += ['-o', 'ProxyCommand=' + jump_proxy(jump, paths)]
        argv += ['-p', str(port), f'nobody@{host}', 'true']
        process = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.DEVNULL,
                                                       stderr=asyncio.subprocess.DEVNULL)
        await process.wait()
        if not found.exists():
            return []
        lines = []
        for line in found.read_text().splitlines():
            words = line.split()
            if len(words) >= 3:
                lines.append(f'{host_pattern(host, port)} {words[1]} {words[2]}')
        return lines


async def _pin(paths: InstancePaths, label: str, host: str, port: int, jump: JumpHost | None, *, ask: Ask, say: Say,
               scan: Callable[..., Awaitable[list[str]]] | None) -> list[str] | None:
    """Show the host keys a host offers and return them after a yes, or None.

    Args:
        paths: The instance's paths.
        label: What the host is, as the lines name it.
        host: The host name or address.
        port: The SSH port.
        jump: The jump host to go through; None connects directly.
        ask: Asks the person a question and returns the answer.
        say: Prints one line for the person.
        scan: Returns the host keys offered by a host, port and jump host; None makes a real first connection.

    Returns:
        The `known_hosts` lines, or None when the host offered none or the person said no.
    """
    lines = await (scan(host, port, jump) if scan is not None else scan_host_key(paths, host, port, jump))
    if not lines:
        say(f'{label} at {host} port {port} offered no host key; check that it can be reached')
        return None
    say(f'{label} at {host} port {port} offers:')
    for line in lines:
        words = line.split()
        say(f'  {words[1]}  {fingerprint(line)}')
    say('Compare it with the key on the machine itself, such as with ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub')
    if ask('Does it match? [y/N] ').strip().lower() not in ('y', 'yes'):
        say('Nothing was saved.')
        return None
    write_private(paths.known_hosts, replace_keys(paths.known_hosts, host, port, lines).encode())
    say(f'Saved in {paths.known_hosts}.')
    return lines


async def target_add(paths: InstancePaths, config: Config, name: str, *, ask: Ask, say: Say, audit: AuditLog,
                     scan: Callable[..., Awaitable[list[str]]] | None = None) -> bool:
    """Make the first connection to a target, show its host key and pin it after a yes.

    Args:
        paths: The instance's paths.
        config: The instance's configuration.
        name: The SSH target.
        ask: Asks the person a question and returns the answer.
        say: Prints one line for the person.
        audit: The audit log.
        scan: Returns the host keys offered by a host, port and jump host; None makes a real first connection.

    Returns:
        True when the key was pinned.

    Raises:
        RuntimeError: When the name is not an SSH target of the instance.
    """
    target = _ssh_target(config, name)
    jump = config.jump_hosts.get(target.jump) if target.jump else None
    lines = await _pin(paths, name, target.host, target.port, jump, ask=ask, say=say, scan=scan)
    if lines is None:
        return False
    audit.write('target_add', target=name, fingerprint=fingerprint(lines[0]), sudo_user=sudo_user())
    return True


async def jump_add(paths: InstancePaths, config: Config, name: str, *, ask: Ask, say: Say, audit: AuditLog,
                   scan: Callable[..., Awaitable[list[str]]] | None = None) -> bool:
    """Make the first connection to a jump host, show its host key and pin it after a yes.

    Args:
        paths: The instance's paths.
        config: The instance's configuration.
        name: The jump host.
        ask: Asks the person a question and returns the answer.
        say: Prints one line for the person.
        audit: The audit log.
        scan: Returns the host keys offered by a host, port and jump host; None makes a real first connection.

    Returns:
        True when the key was pinned.

    Raises:
        RuntimeError: When the name is not a jump host of the instance.
    """
    jump = config.jump_hosts.get(name)
    if jump is None:
        raise RuntimeError(f'{name} is not a jump host of this instance')
    lines = await _pin(paths, f'jump host {name}', jump.host, jump.port, None, ask=ask, say=say, scan=scan)
    if lines is None:
        return False
    audit.write('jump_add', jump_host=name, fingerprint=fingerprint(lines[0]), sudo_user=sudo_user())
    return True


def _names_of(cert_path: Path) -> list[str]:
    """Return the addresses and host names a certificate names, or none when it cannot be read.

    Args:
        cert_path: The certificate file.

    Returns:
        The IP addresses, then the host names.
    """
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        alt = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except (OSError, ValueError, x509.ExtensionNotFound):
        return []
    return [str(item) for item in alt.get_values_for_type(x509.IPAddress)] + alt.get_values_for_type(x509.DNSName)


def tls_init(cert_path: Path, key_path: Path, names: list[str],
             now: datetime.datetime | None = None) -> list[str]:
    """Write a leaf certificate valid for 825 days naming `names`, and its owner-only key; return the names.

    Args:
        cert_path: Where the certificate goes.
        key_path: Where its private key goes.
        names: The addresses and host names it names.
        now: The time it is valid from; None uses the time now.

    Returns:
        The names.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    private = ec.generate_private_key(ec.SECP256R1())
    alt: list[x509.GeneralName] = []
    for name in names:
        try:
            alt.append(x509.IPAddress(ipaddress.ip_address(name)))
        except ValueError:
            alt.append(x509.DNSName(name))
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])])
    public = private.public_key()
    cert = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(public)
        .serial_number(x509.random_serial_number()).not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=CERT_DAYS))
        .add_extension(x509.SubjectAlternativeName(alt), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                     data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                     crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(public), critical=False)
        .sign(private, hashes.SHA256())
    )
    key_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private(key_path, private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                  serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return list(names)


def tls_command(paths: InstancePaths, config: Config, names: list[str], *, ask: Ask, say: Say,
                audit: AuditLog) -> bool:
    """`shell-gate tls init`: make or renew the certificate, keeping its names unless new ones are given.

    Args:
        paths: The instance's paths.
        config: The instance's configuration.
        names: More names for the certificate, after the listen address; empty keeps those it has.
        ask: Asks the person a question and returns the answer.
        say: Prints one line for the person.
        audit: The audit log.

    Returns:
        True when a certificate was written; False when the person said no.
    """
    address = config.listen.address
    renewing = paths.tls_cert.exists() or paths.tls_key.exists()
    if names:
        chosen = [address] + [name for name in names if name != address]
    else:
        chosen = _names_of(paths.tls_cert) or [address]
        if address not in chosen:
            chosen.insert(0, address)
    if renewing:
        say(f'This replaces {paths.tls_cert} and {paths.tls_key}.')
        say(f'The new certificate names: {", ".join(chosen)}')
        if ask('Replace them? [y/N] ').strip().lower() not in ('y', 'yes'):
            say('Nothing was replaced.')
            return False
    tls_init(paths.tls_cert, paths.tls_key, chosen)
    cert = x509.load_pem_x509_certificate(paths.tls_cert.read_bytes())
    digest = 'SHA256:' + base64.b64encode(
        hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).digest()).decode().rstrip('=')
    say(f'names: {", ".join(chosen)}')
    say(f'valid for {CERT_DAYS} days')
    say('Add these lines under listen in config.yaml:')
    say('  tls:')
    say(f'    cert: {paths.tls_cert.relative_to(paths.base)}')
    say(f'    key: {paths.tls_key.relative_to(paths.base)}')
    if renewing:
        say('Then run shell-gate reload to serve it; every client has to trust the new certificate.')
    audit.write('tls_init', names=chosen, fingerprint=digest, sudo_user=sudo_user())
    return True


def channel_argv(paths: InstancePaths, config: Config, target: Target, call: WrapperCall,
                 key: Path | None = None) -> list[str]:
    """Return the command that opens a channel to a target, as a job's channel opens it.

    Args:
        paths: The instance's paths.
        config: The instance's configuration.
        target: The target.
        call: The wrapper call the channel carries.
        key: The key to log in with; None uses the target's own.

    Returns:
        The command.
    """
    if isinstance(target, SshTarget):
        jump = config.jump_hosts.get(target.jump) if target.jump else None
        return ssh_argv(target, paths, jump, call.command_line(), key)
    assert isinstance(target, SelfTarget)
    return self_argv(target, call.command_line(), own_user=pwd.getpwuid(os.getuid()).pw_name,
                     home=home_of(target.run_as) or Path('/'), systemd_scope=needs_scope())


class _Tester:
    """Runs the steps of `target test`, each through the real wrapper, naming the first failure."""

    def __init__(self, paths: InstancePaths, config: Config, target: Target, launcher: Launcher,
                 key: Path | None) -> None:
        """Set up the test of one target.

        Args:
            paths: The instance's paths.
            config: The instance's configuration.
            target: The target.
            launcher: Opens channels; tests replace it.
            key: The key to log in with; None uses the target's own.
        """
        self.paths, self.config, self.target, self.launcher, self.key = paths, config, target, launcher, key
        self.ids: list[str] = []

    def job_id(self) -> str:
        """Return a new id for a test job, to clean up at the end.

        Returns:
            The ID: `t-` and 12 random hex digits.
        """
        job_id = 't-' + secrets.token_hex(6)
        self.ids.append(job_id)
        return job_id

    async def run(self, call: WrapperCall, keep: Callable[[Frame], bool] | None = None) -> tuple[list[Frame], Any]:
        """Open a channel; read every frame, or stop at the first `keep` accepts; return the frames and the channel.

        Args:
            call: The wrapper call the channel carries.
            keep: Returns whether to stop reading at a frame; None reads to the end.

        Returns:
            The frames read, and the channel.
        """
        proc = await self.launcher(channel_argv(self.paths, self.config, self.target, call, self.key), call.stdin(),
                                   new_session=self.target.protocol == 'self')
        frames = []
        async for frame in read_frames(proc.stdout):
            frames.append(frame)
            if keep is not None and keep(frame):
                return frames, proc
        await proc.wait()
        return frames, proc

    async def failure(self, frames: list[Frame], proc: Any) -> str | None:
        """Return the plain words for a channel that failed before the wrapper could say anything.

        Args:
            frames: The frames read.
            proc: The channel, whose stderr says what failed.

        Returns:
            The failure in plain words, or None when the wrapper spoke.
        """
        kinds = [frame.kind for frame in frames]
        for frame in frames:
            if frame.kind == 'NOBASH5':
                found = ', '.join(item.replace(':', ' ', 1) for item in frame.fields) or 'none'
                return (f'scripts cannot run on this target: no bash 5 or newer in the fixed list; found {found}; '
                        'install one with brew install bash, or link one into /usr/local/bin/bash')
            if frame.kind == 'FAIL':
                return frame.text
        if 'HELLO' not in kinds:
            return describe_failure(await proc.stderr_text())
        return None

    async def probe(self, text: str) -> str | None:
        """Check the connection, `job_dir` and how the shell reads a quoted string.

        Args:
            text: The quoted string sent to the target, which it must read back unchanged.

        Returns:
            The first failure, or None when every check passed.
        """
        call = WrapperCall(mode='probe', job_id=self.job_id(), job_dir=self.target.job_dir, probe=text)
        self.ids.pop()
        frames, proc = await self.run(call)
        problem = await self.failure(frames, proc)
        if problem:
            return problem
        shell = next((frame.text for frame in frames if frame.kind == 'PROBE'), 'unknown')
        quoted = next((frame.text for frame in frames if frame.kind == 'QUOTE'), '')
        if quoted != text.encode().hex():
            return (f'the shell that parses the command line, {shell}, did not read a quoted test string exactly as '
                    'the layer expects; the login shell must be a POSIX shell, such as sh, bash or zsh')
        return None

    async def once(self, kind: str, call: WrapperCall) -> str | None:
        """Run one quick command through the wrapper and check it exited 0.

        Args:
            kind: What the step is, as a failure names it.
            call: The wrapper call to run.

        Returns:
            The failure, or None when it exited 0.
        """
        frames, proc = await self.run(call)
        problem = await self.failure(frames, proc)
        if problem:
            return problem
        record = next((ExitRecord.parse(frame.fields) for frame in frames if frame.kind == 'EXIT'), None)
        if record is None or record.code != 0:
            return f'{kind} did not run: {describe_failure(await proc.stderr_text())}'
        return None

    async def survive(self) -> str | None:
        """Start a test job, close its channel, check it lives on, then stop it through a stopper.

        Returns:
            The failure, or None when the job lived on and then stopped.
        """
        job_id = self.job_id()
        call = WrapperCall(mode='start', job_id=job_id, job_dir=self.target.job_dir, timeout_s=120,
                           exec=('sleep', '300'))
        frames, proc = await self.run(call, keep=lambda frame: frame.kind == 'STARTED')
        problem = await self.failure(frames, proc)
        if problem or not any(frame.kind == 'STARTED' for frame in frames):
            proc.kill()
            return problem or 'the test job did not start'
        proc.kill()
        await proc.wait()
        status_frames, _ = await self.run(WrapperCall(mode='status', job_id=job_id, job_dir=self.target.job_dir))
        status = next((frame.fields for frame in status_frames if frame.kind == 'STATUS'), ['0', '0', '0'])
        if status[:2] != ['1', '1']:
            await self.run(WrapperCall(mode='stop', job_id=job_id, job_dir=self.target.job_dir, reason='target test'))
            return KILLED_BY_LOGIND
        stop_frames, stop_proc = await self.run(WrapperCall(mode='stop', job_id=job_id, job_dir=self.target.job_dir,
                                                            reason='target test'))
        stop = next((frame.fields for frame in stop_frames if frame.kind == 'STOP'), None)
        record = next((ExitRecord.parse(frame.fields) for frame in stop_frames if frame.kind == 'EXIT'), None)
        if stop is None:
            return f'the test job did not stop: {describe_failure(await stop_proc.stderr_text())}'
        if stop[0] == 'timeout':
            return 'the test job did not stop: the stopper got no exit record within 15 seconds'
        if stop[1] != '1' or (record is not None and (record.how != 'stopped' or not record.kill_confirmed)):
            return "the test job did not stop: the command's group did not end"
        return None

    async def clean(self) -> None:
        """Remove the test jobs' folders."""
        for job_id in self.ids:
            await self.run(WrapperCall(mode='clean', job_id=job_id, job_dir=self.target.job_dir))


async def target_test(paths: InstancePaths, config: Config, name: str, *, launcher: Launcher, say: Say,
                      audit: AuditLog, probe_text: str = PROBE_TEXT, key: Path | None = None) -> bool:
    """Check a target the way a job uses it, naming the first failure in plain words; it makes no job.

    Args:
        paths: The instance's paths.
        config: The instance's configuration.
        name: The target.
        launcher: Opens channels; tests replace it.
        say: Prints one line for the person.
        audit: The audit log.
        probe_text: The quoted string sent to the target, which it must read back unchanged.
        key: The key to log in with, such as a new one being tried; None uses the target's own.

    Returns:
        True when every step passed.

    Raises:
        RuntimeError: When the name is not a target of the instance.
    """
    target = config.targets.get(name)
    if target is None:
        raise RuntimeError(f'{name} is not a target of this instance')
    tester = _Tester(paths, config, target, launcher, key)
    steps: list[tuple[str, Callable[[], Awaitable[str | None]]]] = [
        ('connection, job_dir and the login shell', lambda: tester.probe(probe_text)),
        ('a command, as exec runs one', lambda: tester.once('the exec kind', WrapperCall(
            mode='start', job_id=tester.job_id(), job_dir=target.job_dir, timeout_s=60, exec=('true',)))),
        ('a script, with bash 5', lambda: tester.once('the script kind', WrapperCall(
            mode='start', job_id=tester.job_id(), job_dir=target.job_dir, timeout_s=60, script=b'exit 0\n'))),
        ('a job outlives its connection and stops', tester.survive),
    ]
    failure = None
    for label, step in steps:
        failure = await step()
        if failure:
            say(f'FAILED  {label}: {failure}')
            break
        say(f'ok      {label}')
    if tester.ids:
        await tester.clean()
    audit.write('target_test', target=name, ok=failure is None, failure=failure, sudo_user=sudo_user())
    return failure is None


async def jump_test(paths: InstancePaths, config: Config, name: str, *, launcher: Launcher, say: Say,
                    audit: AuditLog) -> bool:
    """Check that a jump host takes its key, and warn when the key can run commands there.

    Args:
        paths: The instance's paths.
        config: The instance's configuration.
        name: The jump host.
        launcher: Opens channels; tests replace it.
        say: Prints one line for the person.
        audit: The audit log.

    Returns:
        True when the jump host took the key.

    Raises:
        RuntimeError: When the name is not a jump host of the instance.
    """
    jump = config.jump_hosts.get(name)
    if jump is None:
        raise RuntimeError(f'{name} is not a jump host of this instance')
    argv = ssh_base(paths.jump_key(name), paths.known_hosts)
    argv += ['-p', str(jump.port), f'{jump.user}@{jump.host}', 'true']
    proc = await launcher(argv, b'', new_session=False)
    await proc.stdout.read()
    code = await proc.wait()
    stderr = await proc.stderr_text()
    if code == 255:
        say(f'FAILED  jump host {name}: {describe_failure(stderr)}')
        audit.write('jump_test', jump_host=name, ok=False, failure=describe_failure(stderr), sudo_user=sudo_user())
        return False
    if code == 0:
        warning = (f'the key for jump host {name} can run commands there; a copy of it could too. '
                   'The line jump init prints allows forwarding only.')
        say(warning)
        audit.write('warning', text=warning)
    else:
        say(f'ok      jump host {name} takes its key and runs no command')
    audit.write('jump_test', jump_host=name, ok=True, sudo_user=sudo_user())
    return True


def _prefixed(say: Say, label: str) -> Say:
    """Return a printer that starts each line with a label.

    Args:
        say: Prints one line for the person.
        label: The label, such as a target name.

    Returns:
        The printer.
    """
    return lambda line: say(f'{label}: {line}')


async def reach_all(paths: InstancePaths, config: Config, *, launcher: Launcher, say: Say,
                    audit: AuditLog) -> dict[str, bool]:
    """Check every jump host and SSH target as their test commands do, report each, and never stop on one.

    Args:
        paths: The instance's paths.
        config: The instance's configuration.
        launcher: Opens channels; tests replace it.
        say: Prints one line for the person.
        audit: The audit log.

    Returns:
        Whether each SSH target passed, by name.
    """
    for name in sorted(config.jump_hosts):
        await jump_test(paths, config, name, launcher=launcher, say=_prefixed(say, name), audit=audit)
    results = {}
    for name in sorted(config.targets):
        if isinstance(config.targets[name], SshTarget):
            results[name] = await target_test(paths, config, name, launcher=launcher, say=_prefixed(say, name),
                                              audit=audit)
    return results


async def rotate_key(paths: InstancePaths, config: Config, name: str, *, ask: Ask, say: Say, audit: AuditLog,
                     launcher: Launcher, from_address: str) -> bool:
    """Replace a target's key, switching over only once a connection with the new one works.

    Args:
        paths: The instance's paths.
        config: The instance's configuration.
        name: The SSH target.
        ask: Asks the person a question and returns the answer.
        say: Prints one line for the person.
        audit: The audit log.
        launcher: Opens channels; tests replace it.
        from_address: The address the target sees the gate machine connect from, written into the key's `from=`.

    Returns:
        True when the new key is in use; False when it does not work yet, so the old one stays.

    Raises:
        RuntimeError: When the name is not an SSH target of the instance.
    """
    _ssh_target(config, name)
    key = paths.target_key(name)
    new = key.with_name(key.name + '.new')
    public = make_key(new, name)
    say(f'Add this line to ~/.ssh/authorized_keys of the target user on {name}, beside the old one:')
    say(f'restrict,from="{from_address}" {public} shell-gate-mcp {name}')
    ask('Press Enter once it is added: ')
    target = config.targets[name]
    tester = _Tester(paths, config, target, launcher, new)
    frames, proc = await tester.run(WrapperCall(mode='probe', job_id='t-rotate', job_dir=target.job_dir))
    failure = await tester.failure(frames, proc)
    if failure:
        say(f'FAILED  the new key does not work yet, so the old one stays: {failure}')
        return False
    os.replace(new, key)
    os.replace(new.with_name(new.name + '.pub'), key.with_name(key.name + '.pub'))
    say('The new key works and is now used. Remove the old line from the target.')
    audit.write('target_rotate_key', target=name, fingerprint=fingerprint(public), sudo_user=sudo_user())
    return True


async def jump_rotate_key(paths: InstancePaths, config: Config, name: str, *, ask: Ask, say: Say, audit: AuditLog,
                          launcher: Launcher, from_address: str) -> bool:
    """Replace a jump host's key, switching over only once a connection with the new one works.

    Args:
        paths: The instance's paths.
        config: The instance's configuration.
        name: The jump host.
        ask: Asks the person a question and returns the answer.
        say: Prints one line for the person.
        audit: The audit log.
        launcher: Opens channels; tests replace it.
        from_address: The address the target sees the gate machine connect from, written into the key's `from=`.

    Returns:
        True when the new key is in use; False when it does not work yet, so the old one stays.

    Raises:
        RuntimeError: When the name is not a jump host of the instance.
    """
    if name not in config.jump_hosts:
        raise RuntimeError(f'{name} is not a jump host of this instance')
    key = paths.jump_key(name)
    new = key.with_name(key.name + '.new')
    public = make_key(new, name)
    say(f'Add this line to ~/.ssh/authorized_keys of the jump user on {name}, beside the old one:')
    say(f'restrict,port-forwarding,command="false",from="{from_address}" {public} shell-gate-mcp {name}')
    ask('Press Enter once it is added: ')
    jump = config.jump_hosts[name]
    argv = ssh_base(new, paths.known_hosts) + ['-p', str(jump.port), f'{jump.user}@{jump.host}', 'true']
    proc = await launcher(argv, b'', new_session=False)
    if await proc.wait() == 255:
        say(f'FAILED  the new key does not work yet, so the old one stays: '
            f'{describe_failure(await proc.stderr_text())}')
        return False
    os.replace(new, key)
    os.replace(new.with_name(new.name + '.pub'), key.with_name(key.name + '.pub'))
    say('The new key works and is now used. Remove the old line from the jump host.')
    audit.write('jump_rotate_key', jump_host=name, fingerprint=fingerprint(public), sudo_user=sudo_user())
    return True
