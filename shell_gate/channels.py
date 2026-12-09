"""Channels: how the layer reaches a target's wrapper, an SSH connection or a local process as the `run_as` user."""
from __future__ import annotations

import asyncio
import contextlib
import os
import pwd
import shlex
import signal
from dataclasses import dataclass
from pathlib import Path

from shell_gate.config import Config, JumpHost, SelfTarget, SshTarget, Target
from shell_gate.wrapper import FIXED_PATH

SSH_OPTIONS = (
    '-o', 'IdentitiesOnly=yes',
    '-o', 'GlobalKnownHostsFile=/dev/null',
    '-o', 'StrictHostKeyChecking=yes',
    '-o', 'UpdateHostKeys=no',
    '-o', 'VerifyHostKeyDNS=no',
    '-o', 'BatchMode=yes',
    '-o', 'PermitLocalCommand=no',
    '-o', 'ForwardAgent=no',
    '-o', 'ForwardX11=no',
    '-o', 'ClearAllForwardings=yes',
    '-o', 'ConnectTimeout=10',
    '-o', 'ServerAliveInterval=15',
    '-o', 'ServerAliveCountMax=3',
)

CONNECT_FAILURES = (
    ('Host key verification failed', 'host key changed'),
    ('REMOTE HOST IDENTIFICATION HAS CHANGED', 'host key changed'),
    ('No ED25519 host key is known', 'host key not pinned'),
    ('host key is known', 'host key not pinned'),
    ('Permission denied', 'key refused'),
    ('Connection refused', 'no connection'),
    ('Connection timed out', 'no connection'),
    ('No route to host', 'no connection'),
    ('Could not resolve hostname', 'no connection'),
    ('Network is unreachable', 'no connection'),
    ('Operation timed out', 'no connection'),
    ('a password is required', 'sudo refused'),
    ('is not allowed to execute', 'sudo refused'),
    ('may not run sudo', 'sudo refused'),
    ('unknown user', 'sudo refused'),
)


def ssh_base(config: Config, key: Path, port: int) -> list[str]:
    """The forced options of every SSH connection: no configuration file, the layer's key, its pinned host keys."""
    return ['ssh', '-F', 'none', '-T', '-i', str(key), '-o', f'UserKnownHostsFile={config.paths.known_hosts}',
            *SSH_OPTIONS, '-p', str(port)]


def jump_proxy(config: Config, jump: JumpHost) -> str:
    """The jump connection, built by the layer itself with the jump host's own key and every forced option."""
    argv = ssh_base(config, config.paths.jump_key(jump.name), jump.port)
    argv = [item for item in argv if item != '-T'] + ['-W', '%h:%p', f'{jump.user}@{jump.host}']
    return ' '.join(shlex.quote(item) for item in argv)


def ssh_argv(config: Config, target: SshTarget, line: str) -> list[str]:
    """The `ssh` command that sends one wrapper command line to an SSH target."""
    argv = ssh_base(config, config.paths.target_key(target.name), target.port)
    if target.jump is not None:
        argv += ['-o', f'ProxyCommand={jump_proxy(config, config.jump_hosts[target.jump])}']
    return argv + ['--', f'{target.user}@{target.host}', line]


def under_systemd_service() -> bool:
    """Whether the server itself runs as a systemd service, told from its own control group."""
    try:
        text = Path('/proc/self/cgroup').read_text(encoding='utf-8')
    except OSError:
        return False
    for row in text.splitlines():
        parts = row.rsplit(':', 1)[-1].strip('/').split('/')
        in_user_manager = any(part.startswith('user@') and part.endswith('.service') for part in parts[:-1])
        if in_user_manager and parts[-1].endswith('.service'):
            return True
    return False


def self_argv(target: SelfTarget, line: str, systemd: bool) -> list[str]:
    """The local process that runs one wrapper command line as the `run_as` user, with only `HOME` and `PATH`."""
    home = pwd.getpwnam(target.run_as).pw_dir
    argv: list[str] = []
    if systemd:
        argv += ['systemd-run', '--user', '--scope', '--quiet']
    if pwd.getpwnam(target.run_as).pw_uid != os.getuid():
        argv += ['sudo', '-n', '-u', target.run_as]
    return argv + ['/usr/bin/env', '-i', f'HOME={home}', f'PATH={FIXED_PATH}', '/bin/sh', '-c', line]


def channel_argv(config: Config, target: Target, line: str, systemd: bool) -> list[str]:
    """The argv of a channel to any target."""
    if isinstance(target, SshTarget):
        return ssh_argv(config, target, line)
    return self_argv(target, line, systemd)


@dataclass
class ChannelProcess:
    """One open channel: its process and what it said on stderr."""

    process: asyncio.subprocess.Process
    stderr: bytearray
    collector: asyncio.Task[None]

    @property
    def stdout(self) -> asyncio.StreamReader:
        """The framed stream from the wrapper."""
        assert self.process.stdout is not None
        return self.process.stdout

    async def failure(self) -> tuple[str | None, str]:
        """What the channel said on stderr, read to its end first, in plain words."""
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(self.collector), 2)
        return describe_failure(bytes(self.stderr))


async def open_channel(argv: list[str], stdin: bytes) -> ChannelProcess:
    """Start a channel's process in a new session, with no terminal, and send it the script."""
    process = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=True, limit=1 << 20,
    )
    stderr = bytearray()
    channel = ChannelProcess(process, stderr, asyncio.get_running_loop().create_task(_collect(process, stderr)))
    assert process.stdin is not None
    try:
        if stdin:
            process.stdin.write(stdin)
            await process.stdin.drain()
        process.stdin.close()
    except (BrokenPipeError, ConnectionResetError):
        pass
    return channel


async def _collect(process: asyncio.subprocess.Process, sink: bytearray) -> None:
    assert process.stderr is not None
    while chunk := await process.stderr.read(4096):
        sink.extend(chunk)
        del sink[:-8192]


def kill_channel(process: asyncio.subprocess.Process) -> None:
    """
    End a channel's own processes, its process group, and never a job's keeper, which runs in a group of its own.

    The signal goes straight to the group: `Process.kill` would first poll the child and could take its exit status
    from the event loop's watcher.
    """
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)


async def close_channel(process: asyncio.subprocess.Process, wait_s: float = 5.0) -> None:
    """Kill a channel and wait a bounded time for it, since a process left holding its pipes would block the wait."""
    kill_channel(process)
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(process.wait(), wait_s)


def describe_failure(stderr: bytes) -> tuple[str | None, str]:
    """A channel failure in plain words, with the tool's own message beside it; the kind is None when unknown."""
    text = ' '.join(stderr.decode('utf-8', 'replace').split())[-400:]
    for marker, kind in CONNECT_FAILURES:
        if marker in text:
            return kind, text
    return None, text


PLAIN_WORDS = {
    'no connection': 'the target cannot be reached at that address and port',
    'host key changed': "the target's host key changed; confirm the new key with shell-gate target add",
    'host key not pinned': 'no host key is pinned for the target; run shell-gate target add',
    'key refused': 'the key was refused: the authorized_keys line is missing, or from= does not match',
    'sudo refused': 'sudo refused: the rule for the run_as user is missing or asks for a password',
}
