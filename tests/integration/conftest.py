"""Fixtures for the integration tests: a real `sshd`, a separate `run_as` user, and a gate driving the real wrapper."""
# pylint: disable=redefined-outer-name
import asyncio
import os
import pwd
import subprocess
import time
from itertools import count
from pathlib import Path

import pytest

from shell_gate.audit import AuditLog
from shell_gate.cli.admin import target_init
from shell_gate.config import parse_config
from shell_gate.gate import Gate
from shell_gate.jobs import JobStore
from shell_gate.runner import Runner
from shell_gate.transport import SubprocessLauncher
from tests.helpers import UNREACHABLE, USER, Call, FakeProc, Setup, base_config
from tests.integration.sshd import Sshd

RUN_AS = os.environ.get('SHELL_GATE_TEST_RUN_AS', 'shellgate-test')
FINAL = ('succeeded', 'failed', 'cancelled', 'timed_out', 'lost', 'denied', 'rejected', 'expired')

pytestmark = pytest.mark.integration


def run_as_ready() -> bool:
    """Return whether the separate `run_as` user exists, with a home folder, and `sudo -n -u` works for it."""
    try:
        home = Path(pwd.getpwnam(RUN_AS).pw_dir)
    except KeyError:  # pragma: no cover - only on a machine without the test user
        return False
    done = subprocess.run(['sudo', '-n', '-u', RUN_AS, 'true'], capture_output=True, check=False)
    return done.returncode == 0 and home.is_dir()


@pytest.fixture(scope='session')
def sshd(tmp_path_factory):
    """Return a running `sshd` for this user, for the whole session."""
    server = Sshd(tmp_path_factory.mktemp('sshd')).start()
    yield server
    server.stop()


@pytest.fixture(scope='session')
def run_as():
    """Return the separate `run_as` user, or skip when the machine has none set up for the tests."""
    if not run_as_ready():  # pragma: no cover - only on a machine without the test user
        pytest.skip(f'no {RUN_AS} user with a passwordless sudo rule; run scripts/test-user.sh once to make it')
    return RUN_AS


class RecordingLauncher:
    """The real runner, recording every channel, with switches that make the target unreachable or cut a script."""

    def __init__(self):
        self.inner = SubprocessLauncher()
        self.opened = []
        self.unreachable_until = 0.0
        self.cut_script = False

    async def __call__(self, argv, stdin, *, new_session):
        call = Call(list(argv), stdin, new_session)
        if time.monotonic() < self.unreachable_until:
            self.opened.append((call, None))
            return FakeProc(code=255, stderr=UNREACHABLE)
        if call.mode == 'start' and self.cut_script:
            self.cut_script = False
            length, _, script = stdin.partition(b'\n')
            stdin = length + b'\n' + script[:len(script) // 2]
        proc = await self.inner(argv, stdin, new_session=new_session)
        self.opened.append((call, proc))
        return proc

    def of(self, mode):
        """Return the processes opened in a mode, in order."""
        return [proc for call, proc in self.opened if call.mode == mode]


class Lab:
    """An instance whose targets are this machine over SSH, as this user, and as a separate user, with a real gate."""

    def __init__(self, root, sshd, run_as=None):
        self.root = root
        self.sshd = sshd
        self.run_as = run_as
        self.keys = count()
        self.jobs_dir = {'ssh': root / 'ssh-jobs', 'self': root / 'self-jobs'}
        for folder in self.jobs_dir.values():
            folder.mkdir(mode=0o700, parents=True)
        targets = {
            'ssh': {'protocol': 'ssh', 'description': 'This machine over SSH.', 'host': '127.0.0.1',
                    'port': sshd.port, 'user': USER, 'job_dir': str(self.jobs_dir['ssh'])},
            'self': {'protocol': 'self', 'description': 'This machine as this user.', 'run_as': USER,
                     'job_dir': str(self.jobs_dir['self'])},
        }
        if run_as:  # pragma: no branch - the other user is missing only on a machine without it
            targets['other'] = {'protocol': 'self', 'description': 'This machine as another user.', 'run_as': run_as}
        config = base_config(root / 'instance' / 'state', targets=targets, target_groups={'all': sorted(targets)},
                             default_target='self')
        self.setup = Setup(root / 'instance', config)
        self.setup.install('sample', 'other', 'tough')
        self.audit = AuditLog(self.setup.storage / 'audit.log')
        config = parse_config(self.setup.raw, self.setup.paths)
        target_init(self.setup.paths, config, 'ssh', from_address='127.0.0.1', say=self.authorize, audit=self.audit)
        self.setup.paths.known_hosts.write_text(sshd.known_hosts_line() + '\n')
        self.launcher = RecordingLauncher()
        self.store = JobStore(self.setup.storage / 'jobs')
        self.gate = None
        self.runner = None
        self.boot(config)

    def authorize(self, line):
        """Add the `authorized_keys` line `target init` prints to the test server."""
        if line.startswith('restrict'):
            self.sshd.allow(line)

    def boot(self, config=None):
        """Start a gate and a runner, as a server start does."""
        config = config or parse_config(self.setup.raw, self.setup.paths)
        self.runner = Runner(store=self.store, config=lambda: self.gate.config, paths=self.setup.paths,
                             launcher=self.launcher, audit=self.audit, reconnect_s=1.0)
        self.gate = Gate(paths=self.setup.paths, config=config, store=self.store, runner=self.runner,
                         audit=self.audit, console=print, environ={})

    def reload(self, **changes):
        """Change the configuration and apply it to the running gate."""
        self.setup.change(**changes)
        self.gate.config = parse_config(self.setup.raw, self.setup.paths)

    async def start(self, target, cmd, args=None, wait_s=0):
        """Ask for a command on a target and return the answer."""
        answer = await self.gate.run_command('agent-vm', cmd=cmd, args=args if args is not None else {},
                                             request_key=f'lab-key-{next(self.keys):04d}', target=target,
                                             wait_s=wait_s)
        assert answer['decision'] == 'allowed', answer
        return answer

    async def final(self, job_id, seconds=40, tail=1000):
        """Wait for a job to end and return its final state."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            answer = await self.gate.wait_job('agent-vm', job_id=job_id, wait_s=1, tail=tail)
            if answer['status'] in FINAL:
                return answer
        raise AssertionError(f'{job_id} did not end within {seconds} s: {answer}')  # pragma: no cover - a failing test

    async def run(self, target, cmd, args=None, seconds=40):
        """Run a command to its end and return its final state."""
        answer = await self.start(target, cmd, args)
        return await self.final(answer['job_id'], seconds)

    def state(self, job_id):
        """Return a job's state as kept on the gate machine."""
        return self.store.get(job_id).state

    def folder(self, target, job_id):
        """Return a job's folder on its target."""
        if target == 'other':
            return Path(pwd.getpwnam(self.run_as).pw_dir) / '.shell-gate' / 'jobs' / job_id
        return self.jobs_dir[target] / job_id

    def as_target(self, target, script):
        """Run a shell script as the target's user and return what it printed."""
        argv = ['bash', '-c', script]
        if target == 'other':
            argv = ['sudo', '-n', '-u', self.run_as] + argv
        return subprocess.run(argv, capture_output=True, text=True, check=False).stdout

    def alive(self, target, pid):
        """Return whether a process of the target's user is alive."""
        return self.as_target(target, f'kill -0 {pid} 2>/dev/null && echo yes').strip() == 'yes'

    def signal(self, target, pid, name):
        """Send a signal to a process, or a group when `pid` is negative, as the target's user."""
        self.as_target(target, f'kill -{name} -- {pid}')

    async def until(self, check, seconds=20):
        """Wait until `check()` is true."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if check():
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f'{check} never became true within {seconds} s')  # pragma: no cover - a failing test


@pytest.fixture
async def lab(tmp_path, sshd):
    """Return a lab with every target; at the end, every job still running is stopped and the runner shut down."""
    created = Lab(tmp_path, sshd, run_as=RUN_AS if run_as_ready() else None)
    yield created
    created.launcher.unreachable_until = 0.0
    for job in created.gate.active():  # pragma: no cover - only when a test leaves a job running
        await created.gate.cancel_from_gate(job.state.id, sudo_user=None)
    await created.runner.shutdown()
    opened = [proc.wait() for _, proc in created.launcher.opened if proc is not None]
    await asyncio.wait_for(asyncio.gather(*opened), 20)


@pytest.fixture(params=['ssh', 'self', 'other'])
def target(request, lab):
    """Run a test against every protocol's wrapper: SSH, `self` as this user, and `self` as another user."""
    if request.param == 'other' and lab.run_as is None:  # pragma: no cover - only without the test user
        pytest.skip(f'no {RUN_AS} user with a passwordless sudo rule; run scripts/test-user.sh once to make it')
    return request.param
