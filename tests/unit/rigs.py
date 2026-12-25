"""Rigs for the unit tests: a runner and a gate, each with a fake runner for its channels and a fake clock."""
# pylint: disable=unused-argument
import asyncio

import pytest

from shell_gate.audit import AuditLog
from shell_gate.config import parse_config
from shell_gate.gate import CallError, Gate
from shell_gate.jobs import JobState, JobStore
from shell_gate.packs.catalog import find_command
from shell_gate.runner import Runner
from tests.helpers import HOME, USER, data, exit_frame, out, proc, started


class Rig:
    """A runner with its store, its fake runner and a configuration the test may change, as a reload would."""

    def __init__(self, setup, launcher, clock):
        self.setup = setup
        self.launcher = launcher
        self.clock = clock
        self.config = parse_config(setup.raw, setup.paths)
        self.store = JobStore(setup.storage / 'jobs')
        self.runner = Runner(
            store=self.store, config=lambda: self.config, paths=setup.paths, launcher=launcher,
            audit=AuditLog(setup.storage / 'audit.log', clock=clock.time), clock=clock.time, sleep=clock.sleep,
            systemd_scope=False,
        )

    def reload(self, **changes):
        """Change the configuration the runner sees."""
        self.setup.change(**changes)
        self.config = parse_config(self.setup.raw, self.setup.paths)

    def job(self, cmd='sample.slow', args=None, target='here', timeout_s=60, status='running', **more):
        """Create a job that is about to run."""
        state = JobState(id=f'j-{len(self.store.load_all()):012x}', token='agent-vm', request_key='key-0001', cmd=cmd,
                         args=args if args is not None else {'seconds': 1}, target=None, target_name=target,
                         requested=self.clock.now, status=status, timeout_s=timeout_s, **more)
        return self.store.create(state, request={})

    def command(self, cmd='sample.slow'):
        """Return a sample command."""
        return find_command(self.setup.paths.commands, cmd, max_args_kb=64).command

    async def run(self, job, cmd='sample.slow'):
        """Start a job and wait for it to end."""
        self.runner.start(job, self.command(cmd))
        await self.ended(job)
        return job.state

    async def ended(self, job, seconds=5):
        """Wait for a job to reach a final state."""
        await asyncio.wait_for(self.runner.ended(job.state.id).wait(), seconds)


class GateRig:
    """A gate with a real runner, a fake runner for its channels, and the instance's files on disk."""

    def __init__(self, setup, launcher, clock):
        self.setup = setup
        self.launcher = launcher
        self.clock = clock
        self.console = []
        self.announced = []
        self.settled = []
        self.store = JobStore(setup.storage / 'jobs')
        self.audit = AuditLog(setup.storage / 'audit.log', clock=clock.time)
        config = parse_config(setup.raw, setup.paths)
        self.runner = Runner(store=self.store, config=lambda: self.gate.config, paths=setup.paths, launcher=launcher,
                             audit=self.audit, clock=clock.time, sleep=clock.sleep, systemd_scope=False)
        self.gate = Gate(paths=setup.paths, config=config, store=self.store, runner=self.runner, audit=self.audit,
                         clock=clock.time, console=self.console.append, environ={})
        self.gate.notify_approval = self.announce
        self.gate.settle_approval = self.settle

    async def announce(self, job):
        """Record a job sent for approval."""
        self.announced.append(job.state.id)

    async def settle(self, job):
        """Record a job whose approval messages are edited."""
        self.settled.append(job.state.id)

    def reload(self, **changes):
        """Change the configuration and apply it, as `shell-gate reload` does."""
        self.setup.change(**changes)
        self.gate.config = parse_config(self.setup.raw, self.setup.paths)

    def quick(self, *lines, code=0):
        """Script the next job to print some lines and exit at once."""
        self.launcher.on('start', proc(started(), data(*[out(line) for line in lines]), exit_frame(code=code)))

    async def run(self, token='agent-vm', **arguments):
        """Call `run_command` with sensible defaults for the arguments a test does not care about."""
        arguments.setdefault('cmd', 'sample.echo')
        arguments.setdefault('args', {'text': 'hi'})
        arguments.setdefault('request_key', 'key-0001')
        return await self.gate.run_command(token, **arguments)

    async def error(self, token='agent-vm', **arguments):
        """Call `run_command` expecting an error, and return the error."""
        with pytest.raises(CallError) as caught:
            await self.run(token, **arguments)
        return caught.value


class FakeProbe:
    """The machine as the startup checks see it, set by each test."""

    def __init__(self, addresses=('127.0.0.1', '::1', '10.50.130.1', '10.0.1.5'), sudo=True,
                 bashes=(('/usr/bin/bash', '5.2.21'),), extras=('telegram', 'slack'), free=True):
        self.addresses = set(addresses)
        self.users = {USER: HOME, 'shellgate-local': HOME}
        self.sudo = sudo
        self.bashes = list(bashes)
        self.extras = set(extras)
        self.free = free

    def interface_addresses(self):
        """Return the addresses on the machine's interfaces."""
        return set(self.addresses)

    def user_home(self, name):
        """Return a user's home folder, or None when there is no such user."""
        return self.users.get(name)

    def own_user(self):
        """Return the user the layer runs as."""
        return USER

    def sudo_works(self, user):
        """Return whether `sudo -n -u <user> true` works."""
        return self.sudo

    def local_bashes(self):
        """Return each bash found in the fixed list, with its version."""
        return list(self.bashes)

    def extra_installed(self, channel):
        """Return whether a channel's extra is installed."""
        return channel in self.extras

    def port_free(self, address, port):
        """Return whether the port can be listened on."""
        return self.free
