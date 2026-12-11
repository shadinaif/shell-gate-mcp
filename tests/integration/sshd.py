"""A throwaway OpenSSH server, run as the test user on a spare port, as test equipment for the integration tests."""
# pylint: disable=consider-using-with
import shutil
import socket
import subprocess
import time
from pathlib import Path

from tests.helpers import free_port, write_private

SSHD = shutil.which('sshd') or '/usr/sbin/sshd'


class Sshd:
    """An `sshd` that accepts only the keys a test adds, for the user running the tests, on 127.0.0.1."""

    def __init__(self, root: Path, env: dict[str, str] | None = None) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.port = free_port()
        self.host_key = root / 'host_key'
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(self.host_key)], check=True)
        self.authorized = write_private(root / 'authorized_keys', '')
        self.env = env if env is not None else {'LEAKED_BY_LOGIN': 'yes'}
        self.process: subprocess.Popen[bytes] | None = None

    @property
    def host_key_line(self) -> str:
        """Return the server's public host key, as `known_hosts` holds it after the host."""
        return ' '.join(self.host_key.with_suffix('.pub').read_text().split()[:2])

    def config(self) -> Path:
        """Write the server's configuration and return its path."""
        path = self.root / 'sshd_config'
        path.write_text('\n'.join([
            f'Port {self.port}',
            'ListenAddress 127.0.0.1',
            f'HostKey {self.host_key}',
            f'PidFile {self.root / "sshd.pid"}',
            f'AuthorizedKeysFile {self.authorized}',
            'StrictModes no',
            'UsePAM no',
            'PasswordAuthentication no',
            'KbdInteractiveAuthentication no',
            'PubkeyAuthentication yes',
            'AllowTcpForwarding yes',
            'LogLevel ERROR',
            'SetEnv ' + ' '.join(f'{name}={value}' for name, value in self.env.items()),
        ]) + '\n')
        return path

    def start(self) -> 'Sshd':
        """Start the server and wait until it accepts connections."""
        self.process = subprocess.Popen([SSHD, '-D', '-e', '-f', str(self.config())], stderr=subprocess.PIPE)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(('127.0.0.1', self.port), timeout=0.5):
                    return self
            except OSError:
                time.sleep(0.05)
        raise RuntimeError(f'sshd did not start on port {self.port}')  # pragma: no cover - a broken test set-up

    def stop(self) -> None:
        """Stop the server."""
        assert self.process is not None, 'the server was started'
        self.process.terminate()
        self.process.wait(timeout=10)
        assert self.process.stderr is not None, 'stderr is a pipe'
        self.process.stderr.close()
        self.process = None

    def restart(self, env: dict[str, str]) -> None:
        """Start the server again with another environment for its sessions, keeping its port, keys and settings."""
        self.stop()
        self.env = env
        self.start()

    def allow(self, line: str) -> None:
        """Add a line to the authorized keys."""
        with self.authorized.open('a') as keys:
            keys.write(line.strip() + '\n')

    def known_hosts_line(self) -> str:
        """Return the line that pins this server's host key."""
        return f'[127.0.0.1]:{self.port} {self.host_key_line}'
