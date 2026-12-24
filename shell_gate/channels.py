"""How a channel to a target is opened: SSH with every option forced, or a local process for `self`."""
import asyncio
import os
import shlex
import signal
from asyncio.subprocess import Process
from pathlib import Path
from typing import Protocol

from shell_gate.config import JumpHost, SelfTarget, SshTarget
from shell_gate.paths import FIXED_PATH, InstancePaths

SSH_OPTIONS = (
    'GlobalKnownHostsFile=/dev/null', 'StrictHostKeyChecking=yes', 'UpdateHostKeys=no', 'VerifyHostKeyDNS=no',
    'BatchMode=yes', 'PermitLocalCommand=no', 'ForwardAgent=no', 'ForwardX11=no', 'ClearAllForwardings=yes',
    'ConnectTimeout=10', 'ServerAliveInterval=15', 'ServerAliveCountMax=3',
)
UNREACHABLE = ('Connection refused', 'Connection timed out', 'No route to host', 'Could not resolve hostname',
               'Network is unreachable', 'Operation timed out', 'Host is down')


def ssh_base(key: Path, known_hosts: Path) -> list[str]:
    """Return `ssh` with the layer's key, its own `known_hosts` and every forced option.

    Args:
        key: The private key to log in with.
        known_hosts: The layer's own `known_hosts` file.

    Returns:
        The command, with no host yet.
    """
    argv = ['ssh', '-F', 'none', '-i', str(key), '-o', 'IdentitiesOnly=yes', '-o', f'UserKnownHostsFile={known_hosts}']
    for option in SSH_OPTIONS:
        argv += ['-o', option]
    return argv


def jump_proxy(jump: JumpHost, paths: InstancePaths) -> str:
    """Return the `ProxyCommand` that reaches a jump host with its own key and the same forced options.

    Args:
        jump: The jump host.
        paths: The instance's paths, which place its key.

    Returns:
        The `ProxyCommand`, quoted for the shell.
    """
    argv = ssh_base(paths.jump_key(jump.name), paths.known_hosts)
    argv += ['-p', str(jump.port), '-W', '%h:%p', f'{jump.user}@{jump.host}']
    return shlex.join(argv)


def ssh_argv(target: SshTarget, paths: InstancePaths, jump: JumpHost | None, line: str,
             key: Path | None = None) -> list[str]:
    """Return the full `ssh` command for a target, with its command line last.

    Args:
        target: The SSH target.
        paths: The instance's paths, which place the keys and `known_hosts`.
        jump: The jump host to go through; None connects directly.
        line: The command line the target runs.
        key: The key to log in with; None uses the target's own.

    Returns:
        The command.
    """
    argv = ssh_base(key or paths.target_key(target.name), paths.known_hosts)
    if jump is not None:
        argv += ['-o', 'ProxyCommand=' + jump_proxy(jump, paths)]
    return argv + ['-p', str(target.port), f'{target.user}@{target.host}', line]


def self_argv(target: SelfTarget, line: str, *, own_user: str, home: Path, systemd_scope: bool) -> list[str]:
    """Return the local command for a `self` target: `sudo` for another user, `env -i`, then `/bin/sh -c`.

    Args:
        target: The `self` target.
        line: The command line to run.
        own_user: The user the server runs as; another `run_as` user goes through `sudo`.
        home: The `HOME` the command gets.
        systemd_scope: Whether to start it under `systemd-run --user --scope`, outside the server's own unit.

    Returns:
        The command.
    """
    argv = ['env', '-i', f'HOME={home}', f'PATH={FIXED_PATH}', '/bin/sh', '-c', line]
    if target.run_as != own_user:
        argv = ['sudo', '-n', '-u', target.run_as] + argv
    if systemd_scope:
        argv = ['systemd-run', '--user', '--scope', '--quiet'] + argv
    return argv


def under_systemd_service(cgroup_text: str) -> bool:
    """Return whether this process runs as a service of the user's own systemd manager.

    Args:
        cgroup_text: The contents of `/proc/self/cgroup`.

    Returns:
        True when it runs in a service under `user@<uid>.service`, not in the manager itself.
    """
    for line in cgroup_text.splitlines():
        parts = line.split(':', 2)[-1].strip('/').split('/')
        for index, part in enumerate(parts):
            if part.startswith('user@') and part.endswith('.service') and parts[-1].endswith('.service'):
                return index < len(parts) - 1
    return False


def needs_scope() -> bool:
    """Return whether `self` channels need a scope of their own, as when the server runs as a systemd user unit.

    Returns:
        True when it does; False too when the cgroup file cannot be read.
    """
    try:
        return under_systemd_service(Path('/proc/self/cgroup').read_text(encoding='utf-8'))
    except OSError:
        return False


def describe_failure(stderr: str, name: str | None = None) -> str:
    """Name an SSH failure in plain words, with SSH's own message next to it.

    Args:
        stderr: What `ssh` printed to stderr.
        name: The target, named in the advice when its key changed; None leaves it out.

    Returns:
        What went wrong in plain words, with the last line SSH printed.
    """
    lines = [line for line in stderr.strip().splitlines() if line.strip()]
    if not lines:
        return 'the connection failed with no message'
    last = lines[-1].strip()
    text = stderr
    if any(words in text for words in UNREACHABLE):
        return f'the target cannot be reached at that address and port: {last}'
    changed = 'Host key verification failed' in text and 'is known for' not in text
    if 'REMOTE HOST IDENTIFICATION HAS CHANGED' in text or changed:
        if name:
            return f'host key for {name} changed; run shell-gate target add {name} to confirm the new key: {last}'
        return f"the target's key changed; confirm it with shell-gate target add: {last}"
    if 'Host key verification failed' in text:
        return f'no host key is pinned for it; confirm one with shell-gate target add: {last}'
    if 'Permission denied (publickey' in text:
        return ('the key was refused: the authorized_keys line is missing for that user, or from= does not match '
                f'the address the target sees: {last}')
    if 'a password is required' in text or 'sudo:' in text:
        return f'the sudo rule for the run_as user is missing or asks for a password: {last}'
    return f'the connection failed: {last}'


class Proc(Protocol):
    """A channel process."""

    stdout: asyncio.StreamReader

    async def wait(self) -> int:
        """Wait for the process to end.

        Returns:
            Its exit code.
        """

    def kill(self) -> None:
        """End the channel."""

    async def stderr_text(self) -> str:
        """Return what the process printed to stderr.

        Returns:
            The text.
        """


class Launcher(Protocol):
    """Opens channels: the real one starts processes, the fake runner in the tests records them."""

    async def __call__(self, argv: list[str], stdin: bytes, *, new_session: bool) -> Proc:
        """Start a channel.

        Args:
            argv: The command to start.
            stdin: Bytes written to its stdin, which is then closed.
            new_session: Whether the process leads a session of its own, so a kill reaches its whole group.

        Returns:
            The channel.
        """


class Channel:
    """A channel process started by the real runner."""

    def __init__(self, process: Process, stdin: bytes, new_session: bool) -> None:
        """Start feeding stdin and collecting stderr.

        Args:
            process: The started process.
            stdin: Bytes written to its stdin, which is then closed.
            new_session: Whether the process leads a session of its own, so a kill reaches its whole group.
        """
        self.process = process
        self.new_session = new_session
        assert process.stdout is not None and process.stderr is not None
        self.stdout: asyncio.StreamReader = process.stdout
        self._stderr = asyncio.ensure_future(process.stderr.read())
        self._feeder = asyncio.ensure_future(self._feed(stdin))

    async def _feed(self, data: bytes) -> None:
        """Write the bytes to the process's stdin and close it, whether or not it still reads.

        Args:
            data: The bytes to write.
        """
        assert self.process.stdin is not None
        try:
            if data:
                self.process.stdin.write(data)
                await self.process.stdin.drain()
            self.process.stdin.close()
        except (BrokenPipeError, ConnectionResetError):
            pass

    @property
    def returncode(self) -> int | None:
        """Return the process's exit code once it has ended."""
        return self.process.returncode

    async def wait(self) -> int:
        """Wait for the process to end.

        Returns:
            Its exit code.
        """
        return await self.process.wait()

    def kill(self) -> None:
        """End the channel, and close the layer's end of it.

        A local channel gets TERM, which `sudo` passes on to the user it runs as. Its pipes are closed too, so the
        layer sees the channel end at once; a reader left behind under another user ends at its next write, or is
        replaced by the next reader.
        """
        try:
            if self.new_session:
                os.killpg(self.process.pid, signal.SIGTERM)
            else:
                self.process.kill()
        except (ProcessLookupError, PermissionError):
            pass
        transport = getattr(self.process, '_transport', None)
        if transport is not None:
            transport.close()

    async def stderr_text(self) -> str:
        """Return what the process printed to stderr, waiting a little for it to finish.

        Returns:
            The text, or nothing when it did not finish within 2 seconds.
        """
        try:
            data = await asyncio.wait_for(asyncio.shield(self._stderr), 2)
        except asyncio.TimeoutError:
            return ''
        return data.decode('utf-8', errors='replace')


class SubprocessLauncher:
    """The real runner: starts each channel as a process."""

    async def __call__(self, argv: list[str], stdin: bytes, *, new_session: bool) -> Channel:
        """Start a channel as a process.

        Args:
            argv: The command to start.
            stdin: Bytes written to its stdin, which is then closed.
            new_session: Whether the process leads a session of its own, so a kill reaches its whole group.

        Returns:
            The channel.

        Raises:
            OSError: When the process cannot be started.
        """
        process = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=new_session, limit=1 << 20,
        )
        return Channel(process, stdin, new_session)
