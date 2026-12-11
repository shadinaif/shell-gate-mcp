"""A `self` command against the way the server itself runs: in a terminal, and as a service that restarts."""
# pylint: disable=consider-using-with,redefined-outer-name
import fcntl
import os
import subprocess
import sys
import termios
import time
import uuid

import pytest

from tests.integration.conftest import RUN_AS, run_as_ready
from tests.integration.test_server_process import Served

pytestmark = pytest.mark.integration


def in_a_terminal():
    """Make the new process's session lead a terminal of its own, as a person's terminal does for the server."""
    os.setsid()  # pragma: no cover - runs in the new process before it starts, where coverage cannot see
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)  # pragma: no cover - runs in the new process before it starts


def test_a_self_command_has_no_terminal_while_the_server_runs_in_one(tmp_path):
    """Verify that a `self` command started while the server runs in a terminal has no terminal of its own."""
    leader, follower = os.openpty()
    served = Served(tmp_path / 'tty')
    done = served.cli('token', 'create', 'agent-vm')
    served.token = next(word for word in done.stdout.split() if len(word) >= 43)
    argv = [sys.executable, '-m', 'shell_gate', '--config', str(served.setup.paths.config), 'serve']
    served.process = subprocess.Popen(  # pylint: disable=subprocess-popen-preexec-fn
        argv, stdin=follower, stdout=follower, stderr=follower, preexec_fn=in_a_terminal)
    os.close(follower)
    try:
        deadline = time.monotonic() + 30
        while not (served.setup.storage / 'control.sock').exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        _, answer = served.tool('run_command', {'cmd': 'sample.env', 'args': {}, 'request_key': 'env-0001',
                                                'wait_s': 20, 'tail': 50})
        assert answer['status'] == 'succeeded' and 'tty=no' in answer['tail'], answer
    finally:
        served.stop()
        os.close(leader)


def user_systemd():
    """Return whether this user has a systemd manager of its own, as a laptop session or lingering gives."""
    try:
        done = subprocess.run(['systemctl', '--user', 'is-system-running'], capture_output=True, text=True,
                              check=False, timeout=10)
    except (OSError, subprocess.TimeoutExpired):  # pragma: no cover - only on a machine without systemctl
        return False
    return done.stdout.strip() in ('running', 'degraded')


@pytest.mark.skipif(not user_systemd(), reason='needs a user systemd manager, which CI turns on with lingering')
@pytest.mark.parametrize('kind', ['self', 'other'])
def test_a_self_job_survives_a_restart_of_the_service(tmp_path, kind):  # pragma: no cover - runs where systemd does
    """Verify that a `self` job outlives a restart of the server's systemd user unit, as this user and another."""
    if kind == 'other' and not run_as_ready():
        pytest.skip(f'no {RUN_AS} user on this machine')
    served = Served(tmp_path / 'service')
    if kind == 'other':
        served.setup.change(targets={'here': {'protocol': 'self', 'description': 'x', 'run_as': RUN_AS}})
    done = served.cli('token', 'create', 'agent-vm')
    served.token = next(word for word in done.stdout.split() if len(word) >= 43)
    unit = f'shell-gate-test-{uuid.uuid4().hex[:8]}'
    subprocess.run(['systemd-run', '--user', f'--unit={unit}', '--property=Restart=on-failure', '--quiet',
                    sys.executable, '-m', 'shell_gate', '--config', str(served.setup.paths.config), 'serve'],
                   check=True)
    try:
        deadline = time.monotonic() + 30
        while not (served.setup.storage / 'control.sock').exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        _, job = served.tool('run_command', {'cmd': 'tough.ticker', 'args': {'count': 40, 'pause': '0.1'},
                                             'request_key': 'ticker-0001', 'wait_s': 1})
        subprocess.run(['systemctl', '--user', 'restart', unit], check=True)
        time.sleep(2)
        _, final = served.tool('wait_job', {'job_id': job['job_id'], 'wait_s': 20})
        assert final['status'] == 'succeeded' and final['lines'] == 40, final
    finally:
        subprocess.run(['systemctl', '--user', 'stop', unit], check=False)
