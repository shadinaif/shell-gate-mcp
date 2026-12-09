"""Commands a person runs on the gate machine for keys, host keys, certificates and target tests."""
from __future__ import annotations

import asyncio
import datetime
import ipaddress
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from shell_gate.channels import (
    PLAIN_WORDS,
    channel_argv,
    close_channel,
    describe_failure,
    jump_proxy,
    open_channel,
    ssh_base,
    under_systemd_service,
)
from shell_gate.config import Config, JumpHost, SshTarget, Target
from shell_gate.hostkeys import fingerprint, host_pattern
from shell_gate.names import new_job_id
from shell_gate.runner import Runner
from shell_gate.wrapper import Frame, WrapperCall, read_frames

CERT_DAYS = 825
Ask = Callable[[str], bool]


class AdminError(Exception):
    """A command that cannot go ahead, with the reason in plain words."""


def _keys_dir(config: Config) -> Path:
    config.paths.keys.mkdir(mode=0o700, parents=True, exist_ok=True)
    return config.paths.keys


def make_key(path: Path, comment: str) -> str:
    """Create an ed25519 key pair with no passphrase, readable only by its owner; return the public key line."""
    if path.exists():
        raise AdminError(f'{path} already exists; use rotate-key to replace it')
    subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', comment, '-f', str(path)], check=True,
                   stdin=subprocess.DEVNULL)
    os.chmod(path, 0o600)
    return path.with_name(path.name + '.pub').read_text(encoding='utf-8').strip()


def target_init(config: Config, name: str) -> str:
    """Create an SSH target's key and return the `authorized_keys` line to add on the target."""
    if name not in config.targets or config.targets[name].protocol != 'ssh':
        raise AdminError(f'{name} is not an SSH target in {config.paths.config}')
    public = make_key(_keys_dir(config) / f'target-{name}_ed25519', f'shell-gate-mcp {name}')
    return f'restrict,from="<the address {name} sees this machine connect from>" {public}'


def jump_init(config: Config, name: str) -> str:
    """Create a jump host's key and return its line, which lets the key forward and nothing more."""
    if name not in config.jump_hosts:
        raise AdminError(f'{name} is not a jump host in {config.paths.config}')
    public = make_key(_keys_dir(config) / f'jump-{name}_ed25519', f'shell-gate-mcp {name}')
    return f'restrict,port-forwarding,command="false",from="<the address {name} sees>" {public}'


def scan_host_key(host: str, port: int) -> tuple[str, str]:
    """Make the first connection and return the host's ed25519 key, never trusting it before a person confirms."""
    done = subprocess.run(['ssh-keyscan', '-T', '10', '-t', 'ed25519', '-p', str(port), host], check=False,
                          capture_output=True, text=True)
    for row in done.stdout.splitlines():
        parts = row.split()
        if len(parts) >= 3 and not row.startswith('#'):
            return parts[1], parts[2]
    raise AdminError(f'no ed25519 host key from {host} port {port}: {done.stderr.strip() or "no answer"}')


def pin_host_key(config: Config, host: str, port: int, ask: Ask) -> str:
    """Show the host key's fingerprint and pin it in the instance's own `known_hosts` once the person confirms."""
    kind, key = scan_host_key(host, port)
    shown = fingerprint(key)
    if not ask(f'{host_pattern(host, port)} offers {kind} {shown}. Compare it with the key on the machine '
               '(ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub). Pin it? [y/N] '):
        raise AdminError('not pinned')
    path = config.paths.known_hosts
    pattern = host_pattern(host, port)
    rows = []
    if path.exists():
        rows = [row for row in path.read_text(encoding='utf-8').splitlines()
                if row.split(' ', 1)[0] not in (pattern,)]
    rows.append(f'{pattern} {kind} {key}')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        handle.write('\n'.join(rows) + '\n')
    return f'{kind} {shown}'


def tls_init(config: Config, names: list[str], ask: Ask) -> tuple[str, list[str]]:
    """Make a leaf certificate for the listen address and every name given, valid for 825 days; never an authority."""
    keys = _keys_dir(config)
    cert_path, key_path = keys / 'tls_cert.pem', keys / 'tls_key.pem'
    wanted = [config.listen.address] + [name for name in names if name != config.listen.address]
    if cert_path.exists() and not names:
        old = x509.load_pem_x509_certificate(cert_path.read_bytes())
        try:
            san = old.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            kept = [str(v) for v in san.get_values_for_type(x509.IPAddress)] + san.get_values_for_type(x509.DNSName)
            wanted += [name for name in kept if name not in wanted]
        except x509.ExtensionNotFound:
            pass
    if cert_path.exists() and not ask(f'This replaces {cert_path} and {key_path}. The new certificate names: '
                                      f'{", ".join(wanted)}. Go ahead? [y/N] '):
        raise AdminError('nothing changed')
    key = ec.generate_private_key(ec.SECP256R1())
    alt: list[x509.GeneralName] = []
    for name in wanted:
        try:
            alt.append(x509.IPAddress(ipaddress.ip_address(name)))
        except ValueError:
            alt.append(x509.DNSName(name))
    now = datetime.datetime.now(datetime.UTC)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'shell-gate-mcp')])
    public = key.public_key()
    cert = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(public)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=CERT_DAYS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                     data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
                                     encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName(alt), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(public), critical=False)
        .sign(key, hashes.SHA256())
    )
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as handle:
        handle.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert.fingerprint(hashes.SHA256()).hex(':'), wanted


async def _wrapper(config: Config, target: Target, call: WrapperCall, stdin: bytes = b'',
                   timeout_s: float = 30) -> tuple[list[Frame], str]:
    argv = channel_argv(config, target, call.command_line(), under_systemd_service())
    channel = await open_channel(argv, stdin)
    frames: list[Frame] = []

    async def collect() -> None:
        async for frame in read_frames(channel.stdout):
            frames.append(frame)

    try:
        await asyncio.wait_for(collect(), timeout_s)
    except asyncio.TimeoutError:
        pass
    await close_channel(channel.process)
    kind, text = await channel.failure()
    return frames, (f'{PLAIN_WORDS[kind]}: {text}' if kind else text)


async def target_test(config: Config, name: str) -> list[tuple[bool, str]]:
    """Check a target the way a job uses it: a quoted string, `exec`, a script, and a job outliving its channel."""
    target = config.targets.get(name)
    if target is None:
        raise AdminError(f'unknown target {name}')
    results: list[tuple[bool, str]] = []
    probe = "it's a \"test\" $HOME `x` \\ ;|&"
    frames, error = await _wrapper(config, target, WrapperCall('probe', 'j-probe', target.job_dir, probe=probe))
    found = [frame for frame in frames if frame.kind in ('PROBE', 'FAIL')]
    if not found:
        return [(False, f'no connection through the wrapper: {error}')]
    if found[0].kind == 'FAIL':
        return [(False, f'no bash 5 or newer: {found[0].text}')]
    fields = found[0].text.split(' value=', 1)
    results.append((True, f'connected; {fields[0]}'))
    results.append((len(fields) == 2 and fields[1] == probe,
                    'the shell passes a quoted string on exactly' if len(fields) == 2 and fields[1] == probe else
                    'the shell that parses the command line is not POSIX: a quoted test string arrived changed'))
    for label, call, stdin in (
            ('an exec command (true)', WrapperCall('start', new_job_id(), target.job_dir, timeout_s=30,
                                                   exec_items=('true',)), b''),
            ('a script (exit 0)', WrapperCall('start', new_job_id(), target.job_dir, timeout_s=30, script_len=7),
             b'exit 0\n')):
        frames, error = await _wrapper(config, target, call, stdin)
        exits = [frame.fields() for frame in frames if frame.kind == 'EXIT']
        fails = [Runner.fail_reason(frame.text) for frame in frames if frame.kind == 'FAIL']
        ok = bool(exits) and exits[0].get('code') == '0'
        results.append((ok, f'{label} ran' if ok else f'{label} failed: {"; ".join(fails) or error}'))
        await _wrapper(config, target, WrapperCall('clean', call.job_id, target.job_dir))
    job = new_job_id()
    await _wrapper(config, target, WrapperCall('start', job, target.job_dir, timeout_s=60,
                                               exec_items=('sleep', '30')), timeout_s=2)
    frames, error = await _wrapper(config, target, WrapperCall('read', job, target.job_dir), timeout_s=2)
    gone = [frame for frame in frames if frame.kind in ('GONE', 'NEVER', 'MISSING')]
    survived = not gone and any(frame.kind == 'STARTED' for frame in frames)
    results.append((survived, 'a job outlives its channel' if survived else
                    'a job did not survive its connection; with systemd, KillUserProcesses=yes in logind.conf does '
                    'this: exclude the user with KillExcludeUsers'))
    frames, error = await _wrapper(config, target, WrapperCall('stop', job, target.job_dir, reason='target test'))
    exits = [frame.fields() for frame in frames if frame.kind == 'EXIT']
    stopped = bool(exits) and exits[0].get('how') == 'stopped' and exits[0].get('kill_confirmed') == '1'
    results.append((stopped, 'the test job stopped through its keeper' if stopped else
                    f'the test job did not stop: {error or [f.kind for f in frames]}'))
    await _wrapper(config, target, WrapperCall('clean', job, target.job_dir))
    return results


JUMP_WARNING = ('the key for jump host {name} can run commands there; a copy of it could too. The line jump init '
                'prints allows forwarding only.')


def ssh_run(config: Config, key: Path, user: str, host: str, port: int, jump: JumpHost | None, command: str,
            timeout_s: float = 30) -> tuple[int, str]:
    """Run one command over SSH with every forced option; return SSH's exit code and what it said."""
    argv = ssh_base(config, key, port)
    if jump is not None:
        argv += ['-o', f'ProxyCommand={jump_proxy(config, jump)}']
    try:
        done = subprocess.run([*argv, '--', f'{user}@{host}', command], capture_output=True, timeout=timeout_s,
                              check=False, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 255, 'no answer within the time limit'
    return done.returncode, done.stderr.decode('utf-8', 'replace').strip()


def jump_test(config: Config, name: str) -> tuple[list[tuple[bool, str]], list[str]]:
    """Check a jump host's connection, that it forwards to its targets, and whether its key can run commands."""
    jump = config.jump_hosts.get(name)
    if jump is None:
        raise AdminError(f'unknown jump host {name}')
    key = config.paths.jump_key(name)
    code, said = ssh_run(config, key, jump.user, jump.host, jump.port, None, 'true')
    if code == 255:
        kind, text = describe_failure(said.encode())
        return [(False, f'jump host {name}: {PLAIN_WORDS[kind] if kind else "no connection"}: {text}')], []
    results = [(True, f'jump host {name}: connected')]
    warnings = [JUMP_WARNING.format(name=name)] if code == 0 else []
    for target in config.targets.values():
        if not isinstance(target, SshTarget) or target.jump != name:
            continue
        argv = [item for item in ssh_base(config, key, jump.port) if item != '-T']
        argv += ['-W', f'{target.host}:{target.port}', '--', f'{jump.user}@{jump.host}']
        try:
            done = subprocess.run(argv, capture_output=True, timeout=15, check=False, input=b'')
            banner = done.stdout
        except subprocess.TimeoutExpired as expired:
            banner = expired.stdout or b''
        ok = banner.startswith(b'SSH-')
        verdict = 'forwards' if ok else 'does not forward'
        results.append((ok, f'jump host {name} {verdict} to {target.name}'))
    return results, warnings


def rotate_key(config: Config, kind: str, name: str, ask: Ask, say: Callable[[str], None]) -> str:
    """Replace a target's or a jump host's key, switching over only once the new key works."""
    if kind == 'target':
        target = config.targets.get(name)
        if not isinstance(target, SshTarget):
            raise AdminError(f'{name} is not an SSH target')
        current = config.paths.target_key(name)
        user, host, port = target.user, target.host, target.port
        jump = config.jump_hosts.get(target.jump) if target.jump else None
        options = 'restrict'
    else:
        jump_host = config.jump_hosts.get(name)
        if jump_host is None:
            raise AdminError(f'{name} is not a jump host')
        current = config.paths.jump_key(name)
        user, host, port, jump = jump_host.user, jump_host.host, jump_host.port, None
        options = 'restrict,port-forwarding,command="false"'
    if not current.exists():
        raise AdminError(f'{name} has no key yet; run shell-gate {kind} init {name}')
    new = current.with_name(current.name + '.new')
    for stale in (new, new.with_name(new.name + '.pub')):
        stale.unlink(missing_ok=True)
    public = make_key(new, f'shell-gate-mcp {name}')
    say(f'Add this line to the {kind}\'s authorized_keys, beside the current one, with the address filled in:')
    say(f'{options},from="<the address {name} sees this machine connect from>" {public}')
    if not ask('Added it? The new key is tried before anything changes. [y/N] '):
        new.unlink()
        new.with_name(new.name + '.pub').unlink()
        raise AdminError('nothing changed; the current key stays')
    code, said = ssh_run(config, new, user, host, port, jump, 'true')
    if code == 255:
        new.unlink()
        new.with_name(new.name + '.pub').unlink()
        raise AdminError(f'the new key does not work yet, so nothing changed: {said}')
    os.replace(new, current)
    os.replace(new.with_name(new.name + '.pub'), current.with_name(current.name + '.pub'))
    say('Switched to the new key. Remove the old line from the authorized_keys file now.')
    return fingerprint(public.split()[1])


async def reach_all(config: Config) -> tuple[list[str], list[str]]:
    """What startup says about every jump host and SSH target: one line each, and the warnings to give."""
    lines: list[str] = []
    warnings: list[str] = []
    for name in config.jump_hosts:
        results, found = await asyncio.to_thread(jump_test, config, name)
        lines += [f"{'ok  ' if ok else 'FAIL'}  {text}" for ok, text in results]
        warnings += found
    names = [name for name, target in config.targets.items() if isinstance(target, SshTarget)]
    tested = await asyncio.gather(*(target_test(config, name) for name in names), return_exceptions=True)
    for name, outcome in zip(names, tested):
        if isinstance(outcome, BaseException):
            lines.append(f'FAIL  target {name}: {outcome}')
            continue
        lines += [f"{'ok  ' if ok else 'FAIL'}  target {name}: {text}" for ok, text in outcome]
    return lines, warnings
