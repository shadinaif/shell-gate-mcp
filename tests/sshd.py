"""A throwaway OpenSSH server, run as the test's own user on a spare port: test equipment, never the layer."""
from __future__ import annotations

import re
import shutil
import socket
import subprocess
import time
from pathlib import Path

SSHD = shutil.which('sshd') or '/usr/sbin/sshd'


class Sshd:
    """An `sshd` that accepts only the keys written to its own authorized_keys file."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.host_key = folder / 'host_ed25519'
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(self.host_key)], check=True)
        self.authorized = folder / 'authorized_keys'
        self.authorized.write_text('')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            self.port = int(sock.getsockname()[1])
        config = folder / 'sshd_config'
        config.write_text('\n'.join([
            f'Port {self.port}', 'ListenAddress 127.0.0.1', f'HostKey {self.host_key}',
            f'PidFile {folder / "sshd.pid"}', f'AuthorizedKeysFile {self.authorized}',
            'PasswordAuthentication no', 'KbdInteractiveAuthentication no', 'UsePAM no', 'StrictModes no',
            'AllowTcpForwarding yes', 'LogLevel ERROR',
        ]) + '\n')
        self.process = subprocess.Popen(  # pylint: disable=consider-using-with
            [SSHD, '-D', '-f', str(config), '-E', str(folder / 'sshd.log')],
        )
        for _ in range(100):
            with socket.socket() as sock:
                if sock.connect_ex(('127.0.0.1', self.port)) == 0:
                    return
            time.sleep(0.05)
        raise RuntimeError('sshd did not start')  # pragma: no cover - only when this machine's sshd is broken

    def allow(self, line: str) -> None:
        """Add one authorized_keys line, with the gate machine's address filled in."""
        line = re.sub(r'from="[^"]*"', 'from="127.0.0.1"', line)
        with self.authorized.open('a') as handle:
            handle.write(line + '\n')

    def clear(self) -> None:
        """Forget every authorized key."""
        self.authorized.write_text('')

    def stop(self) -> None:
        """Stop the server."""
        self.process.terminate()
        self.process.wait()
