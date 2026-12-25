"""Following jobs through their wrapper: the first channel, reconnecting, the last look, stops and clean-up."""
import asyncio
import os
import pwd
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from shell_gate.audit import AuditLog
from shell_gate.config import Config, SshTarget, Target
from shell_gate.jobs import FINAL, Job, JobStore
from shell_gate.packs.catalog import Command
from shell_gate.paths import InstancePaths, home_of
from shell_gate.transport import Launcher, Proc, describe_failure, needs_scope, self_argv, ssh_argv
from shell_gate.wrapper import ExitRecord, Frame, OutputAssembler, WrapperCall, fill_exec, read_frames

NOT_STARTED = 'the connection broke before the command started'
KEEPER_KILLED = "the job's keeper was killed"
KEEPER_KILLED_EARLY = "the job's keeper was killed before the command started"
REBOOTED = 'the target rebooted'
REMOVED = 'its target was removed'
MOVED = 'its files were not found where the target now points'
READER_GRACE_S = 3.0
UNKNOWN_START = ('the target could not be reached; whether the command started is unknown, and if it did, its keeper '
                 'stops it at the deadline')
KEEPER_STOPS = 'the target could not be reached at the deadline; its keeper on the target stops the command'


@dataclass
class Outcome:
    """How a channel ended."""

    kind: str
    words: str = ''
    frame: Frame | None = None
    hello: bool = False


@dataclass
class Stop:
    """What a stopper reported."""

    confirmed: bool
    words: str = ''
    record: ExitRecord | None = None


@dataclass
class _Follow:
    """What the runner holds for a job it follows."""

    assembler: OutputAssembler = field(default_factory=OutputAssembler)
    channel: Proc | None = None
    task: asyncio.Task[None] | None = None
    stop_wanted: asyncio.Event = field(default_factory=asyncio.Event)


class Runner:  # pylint: disable=too-many-instance-attributes
    """Starts and follows every job on its target, through each protocol's channel."""

    def __init__(self, *, store: JobStore, config: Callable[[], Config], paths: InstancePaths, launcher: Launcher,
                 audit: AuditLog, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, systemd_scope: bool | None = None,
                 reconnect_s: float = 30.0) -> None:
        """Set up the runner; no job runs until `start` or `resume`.

        Args:
            store: The job store.
            config: Returns the configuration now, so a reload applies to the next channel.
            paths: The instance's paths, which place the keys and `known_hosts`.
            launcher: Opens channels; tests replace it.
            audit: The audit log.
            clock: Returns the time jobs are timed by; tests replace it.
            sleep: Waits between two reconnects; tests replace it.
            systemd_scope: Whether `self` channels start in a systemd scope of their own; None finds out from how the
                server runs.
            reconnect_s: Seconds between two tries to reach a target again after a channel broke.
        """
        self.store = store
        self.config = config
        self.paths = paths
        self.launcher = launcher
        self.audit = audit
        self.clock = clock
        self.sleep = sleep
        self.scope = needs_scope() if systemd_scope is None else systemd_scope
        self.reconnect_s = reconnect_s
        self.own_user = pwd.getpwuid(os.getuid()).pw_name
        self.follows: dict[str, _Follow] = {}
        self.events: dict[str, asyncio.Event] = {}
        self.background: set[asyncio.Task[Any]] = set()
        self.cleaning: set[str] = set()

    def ended(self, job_id: str) -> asyncio.Event:
        """Return the event set once a job reaches a final state.

        Args:
            job_id: The job's ID.

        Returns:
            The job's event, already set when it has ended.
        """
        event = self.events.setdefault(job_id, asyncio.Event())
        job = self.store.get(job_id)
        if job is not None and job.state.status in FINAL:
            event.set()
        return event

    def _target(self, name: str) -> Target | None:
        """Return a target from the configuration now, or None once it was removed.

        Args:
            name: The target name.

        Returns:
            The target, or None when the configuration has no such target.
        """
        return self.config().targets.get(name)

    def job_dir(self, target_name: str) -> str | None:
        """Return the `job_dir` a target sets, or None for its default.

        Args:
            target_name: The target name.

        Returns:
            `job_dir` as written, or None.
        """
        target = self._target(target_name)
        return target.job_dir if target is not None else None

    def argv(self, target_name: str, call: WrapperCall, key: Path | None = None) -> list[str]:
        """Return the command that opens a channel to a target for one wrapper call.

        Args:
            target_name: The target name.
            call: The wrapper call the channel carries.
            key: The key to log in with; None uses the target's own.

        Returns:
            The `ssh` command for an SSH target, the local command for a `self` one.

        Raises:
            LookupError: When the configuration has no such target.
        """
        target = self._target(target_name)
        if target is None:
            raise LookupError(f'unknown target {target_name}')
        line = call.command_line()
        if isinstance(target, SshTarget):
            jump = self.config().jump_hosts.get(target.jump) if target.jump else None
            return ssh_argv(target, self.paths, jump, line, key)
        home = home_of(target.run_as) or Path('/')
        return self_argv(target, line, own_user=self.own_user, home=home, systemd_scope=self.scope)

    async def open(self, target_name: str, call: WrapperCall, key: Path | None = None) -> Proc:
        """Open a channel to a target for one wrapper call.

        Args:
            target_name: The target name.
            call: The wrapper call the channel carries.
            key: The key to log in with; None uses the target's own.

        Returns:
            The channel.

        Raises:
            LookupError: When the configuration has no such target.
            OSError: When it cannot be started.
        """
        target = self._target(target_name)
        new_session = target is not None and target.protocol == 'self'
        return await self.launcher(self.argv(target_name, call, key), call.stdin(), new_session=new_session)

    def _spawn(self, coroutine: Awaitable[Any]) -> asyncio.Task[Any]:
        """Run a coroutine in the background, keeping its task until it ends.

        Args:
            coroutine: The coroutine.

        Returns:
            The task.
        """
        task = asyncio.ensure_future(coroutine)
        self.background.add(task)
        task.add_done_callback(self.background.discard)
        return task

    def start(self, job: Job, command: Command) -> None:
        """Start a job on its target and follow it until it ends.

        Args:
            job: The approved job.
            command: The command it runs.
        """
        state = job.state
        state.status = 'running'
        state.started = state.started or self.clock()
        state.connecting = True
        job.save()
        script = (command.folder / command.script).read_bytes() if command.script else None
        exec_line = fill_exec(command.exec, state.args) if command.exec else ()
        call = WrapperCall(mode='start', job_id=state.id, job_dir=self.job_dir(state.target_name),
                           timeout_s=state.timeout_s, args=state.args, exec=exec_line, script=script)
        follow = self.follows.setdefault(state.id, _Follow())
        follow.task = self._spawn(self._guarded(job, call))

    def resume(self, job: Job) -> None:
        """Follow a job found running at startup, from where it stopped.

        Args:
            job: The running job.
        """
        follow = self.follows.setdefault(job.state.id, _Follow())
        held = job.state.extra.get('held')
        if held:
            follow.assembler.buffer = held['buffer'].encode('latin-1')
            follow.assembler.pending = {stream: held[stream].encode('latin-1') for stream in ('o', 'e')}
        follow.task = self._spawn(self._guarded(job, None))
        if job.state.stopping:
            self._spawn(self.stop(job, job.state.stopping))

    async def _guarded(self, job: Job, call: WrapperCall | None) -> None:
        """Follow a job, failing it with the error when following it breaks.

        Args:
            job: The job.
            call: The wrapper call that starts it; None for a job resumed at startup.
        """
        try:
            await self._follow(job, call)
        except Exception as error:  # pylint: disable=broad-exception-caught
            if job.state.status not in FINAL:
                self.finish(job, 'failed', reason=f'the layer could not follow the job: {error}')

    def _final(self, job: Job) -> bool:
        """Return whether a job is in a final state.

        Args:
            job: The job.

        Returns:
            True when it has ended.
        """
        return job.state.status in FINAL

    async def _follow(self, job: Job, call: WrapperCall | None) -> None:
        """Follow a job until it ends, reaching its target again each time a channel breaks.

        Args:
            job: The job.
            call: The wrapper call that starts it; None for a job resumed at startup.
        """
        if call is not None:
            outcome = await self._channel(job, call)
            if outcome.kind == 'unreachable':
                self.finish(job, 'failed', reason=outcome.words)
                return
        else:
            outcome = Outcome('broken')
        while not self._final(job):
            if outcome.kind in ('broken', 'unreachable'):
                outcome = await self._reconnect(job)
                continue
            if outcome.kind == 'gone':
                await self._gone(job, outcome.frame)
                return
            self._finish_frame(job, outcome)
            return

    def _finish_frame(self, job: Job, outcome: Outcome) -> None:
        """End a job from the frame that ended its channel: no Bash 5, a failure, or an exit.

        Args:
            job: The job.
            outcome: The channel's outcome, which holds the frame.
        """
        frame = outcome.frame
        assert frame is not None
        if frame.kind == 'NOBASH5':
            found = ', '.join(item.replace(':', ' ', 1) for item in frame.fields) or 'no bash'
            self.finish(job, 'failed', reason=f'no bash 5 or newer on {job.state.target_name}: found {found}; '
                                              'install bash 5 or newer, such as with brew install bash on a Mac, '
                                              'or link one into /usr/local/bin/bash')
        elif frame.kind == 'FAIL':
            self.finish(job, 'failed', reason=frame.text)
        elif frame.kind == 'NOKEEPER':
            self.finish(job, 'failed', reason=NOT_STARTED)
        else:
            self.finish(job, 'lost', reason=MOVED)

    async def _gone(self, job: Job, frame: Frame | None) -> None:
        """Handle a keeper reported gone: the job never ran, is lost, or has its group stopped at the deadline.

        Args:
            job: The job.
            frame: The `GONE` frame, whose fields say whether the job ran.
        """
        assert frame is not None
        if job.state.stopping:
            await self.ended(job.state.id).wait()
            return
        ran, group, boot = (frame.fields + ['0', '0', 'same'])[:3]
        if ran != '1':
            self.finish(job, 'failed', reason=KEEPER_KILLED_EARLY)
            return
        if group != '1':
            job.state.left_on_target = True
            self.finish(job, 'lost', reason=REBOOTED if boot == 'changed' else KEEPER_KILLED)
            return
        follow = self.follows.setdefault(job.state.id, _Follow())
        remaining = self._deadline(job) - self.clock()
        if remaining > 0 and not job.state.stopping:
            waiter = asyncio.ensure_future(follow.stop_wanted.wait())
            sleeper = asyncio.ensure_future(self.sleep(remaining))
            await asyncio.wait({waiter, sleeper}, return_when=asyncio.FIRST_COMPLETED)
            waiter.cancel()
            sleeper.cancel()
        if job.state.stopping or self._final(job):
            await self.ended(job.state.id).wait()
            return
        result = await self._stopper(job, 'the job reached its timeout_s with its keeper gone')
        if not self._final(job):
            reason = f'reached its timeout_s of {job.state.timeout_s} seconds'
            if not result.confirmed:
                reason += f'; the command may still be running: {result.words}'
            self.finish(job, 'timed_out', kill_confirmed=result.confirmed, reason=reason)

    def _deadline(self, job: Job) -> float:
        """Return when a job's timeout runs out, from when it started or else was requested.

        Args:
            job: The job.

        Returns:
            The time, in seconds since the epoch.
        """
        return (job.state.started or job.state.requested) + job.state.timeout_s

    async def _reconnect(self, job: Job) -> Outcome:
        """Reach the target of a running job again until a channel opens, and return its outcome.

        Args:
            job: The job.

        Returns:
            The outcome of the channel that opened, or an end once the job is final.
        """
        state = job.state
        state.reconnecting = True
        job.save()
        first = True
        while True:
            if not first:
                await self.sleep(max(0.0, min(self.reconnect_s, self._deadline(job) - self.clock())))
            first = False
            if self._final(job):
                return Outcome('ended')
            if self._target(state.target_name) is None:
                self.finish(job, 'lost', reason=REMOVED)
                return Outcome('ended')
            last = self.clock() >= self._deadline(job)
            call = WrapperCall(mode='read', job_id=state.id, job_dir=self.job_dir(state.target_name),
                               offset=state.offset)
            outcome = await self._channel(job, call)
            if outcome.kind not in ('unreachable', 'broken') or self._final(job):
                return outcome
            if outcome.kind == 'broken' and not last:
                continue
            if last:
                lead = KEEPER_STOPS if state.keeper is not None else UNKNOWN_START
                self.finish(job, 'timed_out', kill_confirmed=False, reason=f'{lead}: {outcome.words}')
                return Outcome('ended')

    async def _channel(self, job: Job, call: WrapperCall) -> Outcome:
        """Open one channel for a job and follow its frames until it ends.

        Args:
            job: The job.
            call: The wrapper call the channel carries.

        Returns:
            How the channel ended: with a final frame, `GONE`, the job already final, broken after the wrapper spoke, or
            the target unreachable.
        """
        state = job.state
        follow = self.follows.setdefault(state.id, _Follow())
        try:
            proc = await self.open(state.target_name, call)
        except (OSError, LookupError) as error:
            return Outcome('unreachable', words=f'the channel could not be opened: {error}')
        follow.channel = proc
        hello = False
        try:
            async for frame in read_frames(proc.stdout):
                if self._final(job):
                    return Outcome('ended')
                if frame.kind == 'HELLO':
                    hello = True
                    state.reconnecting = False
                    self._sweep(state.target_name)
                elif frame.kind == 'STARTED':
                    self._started(job, frame)
                elif frame.kind == 'D':
                    self._data(job, follow, frame.data)
                elif frame.kind == 'EXIT':
                    self._exit(job, ExitRecord.parse(frame.fields))
                    return Outcome('ended')
                elif frame.kind in ('GONE', 'NOKEEPER', 'MISSING', 'FAIL', 'NOBASH5'):
                    return Outcome('gone' if frame.kind == 'GONE' else 'frame', frame=frame, hello=hello)
        finally:
            follow.channel = None
        await proc.wait()
        words = describe_failure(await proc.stderr_text(), state.target_name)
        if self._final(job):
            return Outcome('ended')
        return Outcome('broken' if hello else 'unreachable', words=words, hello=hello)

    def _started(self, job: Job, frame: Frame) -> None:
        """Record the keeper and the process group a `STARTED` frame names.

        Args:
            job: The job.
            frame: The `STARTED` frame.
        """
        state = job.state
        keeper, keeper_start, group, group_start, boot = (frame.fields + [''] * 5)[:5]
        state.keeper = [int(keeper), keeper_start]
        state.group_leader = [int(group), group_start]
        state.boot = boot
        state.connecting = False
        job.save()

    def _data(self, job: Job, follow: _Follow, data: bytes) -> None:
        """Add the lines new output completes, and keep what is held back for the next channel.

        Args:
            job: The job.
            follow: What the runner follows the job with, which holds the output assembler.
            data: The bytes of a `D` frame.
        """
        state = job.state
        job.append_lines(follow.assembler.feed(data))
        state.offset += len(data)
        state.last_output = self.clock()
        assembler = follow.assembler
        state.extra['held'] = {'buffer': assembler.buffer.decode('latin-1'),
                               'o': assembler.pending['o'].decode('latin-1'),
                               'e': assembler.pending['e'].decode('latin-1')}
        job.save()

    def _exit(self, job: Job, record: ExitRecord, confirmed: bool | None = None) -> None:
        """End a job from its exit record.

        Args:
            job: The job.
            record: The exit record.
            confirmed: Whether the kill is known to have worked, in place of the record's own word; None keeps it.
        """
        state = job.state
        kill_confirmed = record.kill_confirmed if confirmed is None else confirmed
        if state.stopping or record.how == 'stopped':
            self.finish(job, 'cancelled', kill_confirmed=kill_confirmed, signal=record.signal,
                        reason=state.stopping or 'stopped on the target')
        elif record.how == 'timed_out':
            self.finish(job, 'timed_out', kill_confirmed=kill_confirmed, signal=record.signal,
                        reason=f'reached its timeout_s of {state.timeout_s} seconds')
        elif record.signal:
            self.finish(job, 'failed', signal=record.signal, reason=f'the command was ended by signal {record.signal}')
        elif record.code == 0:
            self.finish(job, 'succeeded', exit_code=0)
        else:
            self.finish(job, 'failed', exit_code=record.code)
        self._spawn(self._clean(job))

    def finish(self, job: Job, status: str, *, exit_code: int | None = None, signal: str | None = None,
               kill_confirmed: bool | None = None, reason: str = '') -> None:
        """Put a job in its final state, log it, and wake everyone waiting for it.

        Args:
            job: The job.
            status: The final status.
            exit_code: The command's exit code, when it exited.
            signal: The signal that ended the command, when one did.
            kill_confirmed: Whether the command is known to be gone after a kill; None when nothing was killed.
            reason: Why the job ended this way; an empty reason keeps the one already set.
        """
        if job.state.status in FINAL:
            return
        job.state.extra.pop('held', None)
        job.finish(status, ended=self.clock(), exit_code=exit_code, signal=signal, kill_confirmed=kill_confirmed,
                   reason=reason)
        self.audit.try_write('ended', job=job.state.id, status=status, exit_code=exit_code, signal=signal,
                             kill_confirmed=kill_confirmed, reason=job.state.reason)
        self.ended(job.state.id).set()
        follow = self.follows.get(job.state.id)
        if follow is not None:
            follow.stop_wanted.set()
            if follow.channel is not None:
                follow.channel.kill()

    async def _clean(self, job: Job) -> None:
        """Remove a job's folder on its target, or mark it to be removed the next time the target is reached.

        Args:
            job: The ended job.
        """
        state = job.state
        self.cleaning.add(state.id)
        try:
            proc = await self.open(state.target_name, WrapperCall(mode='clean', job_id=state.id,
                                                                  job_dir=self.job_dir(state.target_name)))
            kinds = [frame.kind async for frame in read_frames(proc.stdout)]
            await proc.wait()
        except (OSError, LookupError):
            kinds = []
        finally:
            self.cleaning.discard(state.id)
        state.left_on_target = 'CLEANED' not in kinds and 'MISSING' not in kinds
        job.save()

    def _sweep(self, target: str) -> None:
        """Clean up the folders jobs left behind on a target, now that it is reached.

        Args:
            target: The target name.
        """
        for job in self.store.load_all():
            state = job.state
            if (state.left_on_target and state.target_name == target and state.status in FINAL and
                    state.id not in self.cleaning):
                self._spawn(self._clean(job))

    async def _stopper(self, job: Job, reason: str) -> Stop:
        """Open a second channel that asks a job's keeper to stop it, and return how it went.

        Args:
            job: The job.
            reason: Why the job is stopped.

        Returns:
            Whether the keeper stopped the job, why not when it did not, and the exit record it sent.
        """
        state = job.state
        call = WrapperCall(mode='stop', job_id=state.id, job_dir=self.job_dir(state.target_name), reason=reason)
        if self._target(state.target_name) is None:
            return Stop(False, REMOVED)
        try:
            proc = await self.open(state.target_name, call)
        except (OSError, LookupError) as error:
            return Stop(False, f'the second channel could not be opened: {error}')
        record = None
        result: Stop | None = None
        async for frame in read_frames(proc.stdout):
            if frame.kind == 'EXIT':
                record = ExitRecord.parse(frame.fields)
            elif frame.kind == 'STOP':
                kind, confirmed = (frame.fields + ['none', '0'])[:2]
                words = {
                    'timeout': 'the stopper got no exit record within 15 seconds',
                    'group': "the command's group did not end",
                    'missing': MOVED,
                }.get(kind, '')
                result = Stop(confirmed == '1', words if confirmed != '1' else '', record)
        await proc.wait()
        if result is None:
            return Stop(False, describe_failure(await proc.stderr_text(), state.target_name), record)
        return result

    async def stop(self, job: Job, reason: str) -> None:
        """Stop a running job through its keeper over a second channel, recording the stop first.

        Args:
            job: The running job.
            reason: Why it is stopped, kept as the reason it ended.
        """
        state = job.state
        if state.status != 'running':
            return
        state.stopping = reason
        job.save()
        follow = self.follows.setdefault(state.id, _Follow())
        follow.stop_wanted.set()
        result = await self._stopper(job, reason)
        if follow.channel is not None and not self._final(job):
            try:
                await asyncio.wait_for(self.ended(state.id).wait(), READER_GRACE_S)
            except asyncio.TimeoutError:
                pass
        if self._final(job):
            return
        if result.record is not None:
            self._exit(job, result.record, confirmed=result.confirmed and result.record.kill_confirmed)
            return
        text = reason if result.confirmed else f'{reason}; the command may still be running: {result.words}'
        self.finish(job, 'cancelled', kill_confirmed=result.confirmed, reason=text)

    async def shutdown(self) -> None:
        """Close every channel, as a server stop does, leaving every job running on its target."""
        for follow in self.follows.values():
            if follow.channel is not None:
                follow.channel.kill()
        tasks = [task for task in self.background if not task.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
