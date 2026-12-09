"""Following jobs: opening channels to a job's wrapper, reading its output, reconnecting, stopping and ending it."""
from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from shell_gate.audit import AuditLog, console
from shell_gate.channels import PLAIN_WORDS, ChannelProcess, channel_argv, close_channel, kill_channel, open_channel
from shell_gate.config import Config, Target
from shell_gate.jobs import Job
from shell_gate.wrapper import Frame, OutputAssembler, WrapperCall, read_frames

RECONNECT_S = 30.0
NEVER_STARTED = 'the connection broke before the command started'
KEEPER_KILLED_BEFORE = "the job's keeper was killed before the command started"
KEEPER_KILLED = "the job's keeper was killed"
REBOOTED = 'the target rebooted'
UNKNOWN_START = ('the target could not be reached; whether the command started is unknown, '
                 'and if it did, its keeper stops it at the deadline')
FAIL_WORDS = {
    'jobdir_create': 'the default job_dir could not be created',
    'jobdir_missing': 'the job_dir the target sets does not exist; create it beforehand',
    'jobdir_link': 'job_dir is a link',
    'jobdir_not_folder': 'job_dir is not a folder',
    'jobdir_owner': 'job_dir belongs to another user',
    'jobdir_open': 'job_dir can be read by others',
    'jobdir_not_writable': 'no file can be created in job_dir',
    'jobfolder_exists': "the job's folder already exists on the target",
}


@dataclass
class Outcome:
    """How one channel ended: the job finished, the channel broke, it never connected, or the keeper is gone."""

    kind: str
    detail: str = ''
    frames: int = 0


def target_snapshot(target: Target) -> dict[str, Any]:
    """The parts of a target's definition that say where a job's files live."""
    fields: dict[str, Any] = {'protocol': target.protocol, 'job_dir': target.job_dir}
    if target.protocol == 'ssh':
        fields.update(host=target.host, port=target.port, user=target.user)
    else:
        fields.update(run_as=target.run_as)
    return fields


class Runner:
    """Runs and follows every job's command on its target."""

    def __init__(self, config: Callable[[], Config], audit: AuditLog, systemd: bool) -> None:
        self._config = config
        self.audit = audit
        self.systemd = systemd
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.channels: dict[str, ChannelProcess] = {}
        self.cleaning: set[asyncio.Task[None]] = set()
        self.swept: dict[str, float] = {}
        self.leftovers: Callable[[str], list[Job]] = lambda target: []

    @property
    def config(self) -> Config:
        """The configuration in force now."""
        return self._config()

    def start(self, job: Job, script: bytes | None, exec_items: tuple[str, ...], args_env: dict[str, str]) -> None:
        """Start a job's command through its first channel, and follow it until it ends."""
        now = time.time()
        job.state.update(status='running', connecting=True, reconnecting=False, run_started_at=now,
                         deadline_at=now + job.request['timeout_s'], offset=0, pending={'o': '', 'e': ''},
                         started=None, lines=0)
        job.save_state()
        call = WrapperCall('start', job.id, job.request['target_def']['job_dir'], timeout_s=job.request['timeout_s'],
                           script_len=len(script or b''), args=args_env, exec_items=exec_items)
        self._spawn(job, call, script or b'')

    def resume(self, job: Job) -> None:
        """Follow a running job again, after a restart, from where the layer stopped reading."""
        self._spawn(job, None, b'')

    def _spawn(self, job: Job, call: WrapperCall | None, stdin: bytes) -> None:
        task = asyncio.get_running_loop().create_task(self._guarded(job, call, stdin))
        self.tasks[job.id] = task
        task.add_done_callback(lambda _: self.tasks.pop(job.id, None))

    async def _guarded(self, job: Job, call: WrapperCall | None, stdin: bytes) -> None:
        """Follow a job; an error the layer did not expect ends it loudly as failed, never leaves it running."""
        try:
            await self._drive(job, call, stdin)
        except Exception as error:  # pylint: disable=broad-exception-caught
            console(f'following {job.id} failed: {type(error).__name__}: {error}')
            self.finish(job, 'failed', reason=f'the layer could not follow the job: {type(error).__name__}: {error}')

    def _target(self, job: Job) -> Target | None:
        return self.config.targets.get(job.request['target'])

    async def _drive(self, job: Job, call: WrapperCall | None, stdin: bytes) -> None:
        first = call is not None
        while job.result is None:
            target = self._target(job)
            if target is None:
                self.finish(job, 'lost', reason='its target was removed while it ran')
                return
            outcome = await self._channel(job, target, call or self._read_call(job), stdin)
            call, stdin = None, b''
            if job.result is not None:
                return
            if outcome.kind == 'orphan':
                await self._orphan(job, target)
                return
            if outcome.kind == 'refused' and first and outcome.frames == 0:
                self.finish(job, 'failed', reason=outcome.detail)
                return
            first = False
            job.state.update(reconnecting=True, connecting=False, channel_error=outcome.detail or None)
            job.save_state()
            remaining = job.state['deadline_at'] - time.time()
            if remaining <= 0:
                await self._last_look(job)
                return
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(job.ended.wait(), min(RECONNECT_S, remaining))

    async def _last_look(self, job: Job) -> None:
        target = self._target(job)
        if target is None:
            self.finish(job, 'lost', reason='its target was removed while it ran')
            return
        outcome = await self._channel(job, target, self._read_call(job), b'')
        if job.result is not None:
            return
        if outcome.kind == 'orphan':
            await self._orphan(job, target)
            return
        if job.state.get('started') is None:
            reason = UNKNOWN_START
        else:
            reason = 'the target could not be reached at the deadline; its keeper on the target stops the command'
        if outcome.detail:
            reason += f' ({outcome.detail})'
        self.finish(job, 'timed_out', kill_confirmed=False, reason=reason)

    def _read_call(self, job: Job) -> WrapperCall:
        return WrapperCall('read', job.id, job.request['target_def']['job_dir'], offset=int(job.state.get('offset', 0)))

    async def _channel(self, job: Job, target: Target, call: WrapperCall, stdin: bytes) -> Outcome:
        """Run one channel to the wrapper, handling every frame; return how the channel ended."""
        argv = channel_argv(self.config, target, call.command_line(), self.systemd)
        try:
            channel = await open_channel(argv, stdin)
        except OSError as error:
            return Outcome('refused', f'the channel could not be opened: {error.strerror}')
        self.channels[job.id] = channel
        pending = job.state.get('pending') or {'o': '', 'e': ''}
        assembler = OutputAssembler(int(job.state.get('offset', 0)),
                                    {key: value.encode('latin-1') for key, value in pending.items()})
        frames = 0
        outcome: Outcome | None = None
        try:
            async for frame in read_frames(channel.stdout):
                frames += 1
                if frames == 1:
                    self.sweep(target.name)
                if job.result is not None:
                    break
                outcome = self._frame(job, frame, assembler)
                if outcome is not None:
                    break
        finally:
            self.channels.pop(job.id, None)
            await close_channel(channel.process)
        if outcome is not None:
            outcome.frames = frames
            return outcome
        kind, text = await channel.failure()
        if kind is not None:
            return Outcome('refused', f'{PLAIN_WORDS[kind]}: {text}', frames)
        return Outcome('broken', text, frames)

    def _frame(self, job: Job, frame: Frame, assembler: OutputAssembler) -> Outcome | None:
        if frame.kind == 'D':
            lines = assembler.feed(frame.data)
            job.append_lines(lines)
            job.state['offset'] = assembler.offset
            job.state['pending'] = {key: value.decode('latin-1') for key, value in assembler.pending.items()}
            job.save_state()
            return None
        if frame.kind == 'STARTED':
            job.state.update(started=frame.fields(), connecting=False, reconnecting=False)
            job.save_state()
            return None
        if frame.kind == 'EXIT':
            self._ending(job, frame.fields())
            return Outcome('final')
        if frame.kind == 'NEVER':
            self.finish(job, 'failed', reason=NEVER_STARTED, clean=True)
            return Outcome('final')
        if frame.kind == 'MISSING':
            if job.state.get('started') is None:
                self.finish(job, 'failed', reason=NEVER_STARTED)
            else:
                self.finish(job, 'lost', reason='its files were not found where the target now points')
            return Outcome('final')
        if frame.kind == 'GONE':
            return self._gone(job, frame.fields())
        if frame.kind == 'FAIL':
            self.finish(job, 'failed', reason=self.fail_reason(frame.text))
            return Outcome('final')
        return None

    @staticmethod
    def fail_reason(text: str) -> str:
        """A wrapper's failure in plain words."""
        code, _, rest = text.partition(' ')
        if code == 'nobash':
            found = rest.strip() or 'none'
            return ('no bash 5 or newer on the target; found: ' + found +
                    '; install a newer one, such as with brew install bash')
        words = FAIL_WORDS.get(code, code)
        return f'{words}: {rest}' if rest else words

    def _gone(self, job: Job, fields: dict[str, str]) -> Outcome:
        if fields.get('ran') == '0':
            self.finish(job, 'failed', reason=KEEPER_KILLED_BEFORE, clean=True)
            return Outcome('final')
        if fields.get('group') == '1':
            return Outcome('orphan')
        reason = REBOOTED if fields.get('boot') == 'changed' else KEEPER_KILLED
        if job.state.get('stopping'):
            self.finish(job, 'cancelled', kill_confirmed=True, reason=job.state['stopping']['reason'], clean=True)
        else:
            self.finish(job, 'lost', reason=reason, clean=True)
        return Outcome('final')

    def _ending(self, job: Job, fields: dict[str, str]) -> None:
        how = fields.get('how', '')
        confirmed = fields.get('kill_confirmed') == '1'
        stopping = job.state.get('stopping')
        if stopping:
            self.finish(job, 'cancelled', kill_confirmed=confirmed, reason=stopping['reason'], clean=True)
        elif how == 'timed_out':
            self.finish(job, 'timed_out', kill_confirmed=confirmed,
                        reason=f"reached its timeout_s of {job.request['timeout_s']} seconds", clean=True)
        elif how == 'stopped':
            self.finish(job, 'cancelled', kill_confirmed=confirmed, reason='stopped on the target', clean=True)
        elif how in ('failed', 'never'):
            self.finish(job, 'failed', reason="the job's keeper could not start the command", clean=True)
        elif fields.get('signal'):
            self.finish(job, 'failed', signal=fields['signal'], reason=f"ended by signal {fields['signal']}",
                        clean=True)
        else:
            code = int(fields.get('code') or 0)
            self.finish(job, 'succeeded' if code == 0 else 'failed', exit_code=code, clean=True)

    async def _orphan(self, job: Job, target: Target) -> None:
        """A keeper is gone while its command's group lives: stop the group when the deadline passes."""
        job.state.update(keeper_gone=True, reconnecting=False)
        job.save_state()
        remaining = job.state['deadline_at'] - time.time()
        if remaining > 0:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(job.ended.wait(), remaining)
        if job.result is None:
            await self._stop_through(job, target, 'deadline', 'timed_out')

    async def stop(self, job: Job, reason: str, by: dict[str, str]) -> None:
        """Stop a running job through its keeper over a second channel, recording first that it is being stopped."""
        if job.result is not None:
            return
        job.state['stopping'] = {'reason': reason, 'at': time.time(), **by}
        job.save_state()
        target = self._target(job)
        if target is None:
            self.finish(job, 'cancelled', kill_confirmed=False, reason=f'{reason}; its target was removed')
            return
        stopping = asyncio.get_running_loop().create_task(self._stop_through(job, target, reason, 'cancelled'))
        ended = asyncio.get_running_loop().create_task(job.ended.wait())
        await asyncio.wait({stopping, ended}, return_when=asyncio.FIRST_COMPLETED)
        ended.cancel()
        if not stopping.done():
            stopping.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await stopping

    async def _stop_through(self, job: Job, target: Target, reason: str, status: str) -> None:
        call = WrapperCall('stop', job.id, job.request['target_def']['job_dir'], reason=reason)
        argv = channel_argv(self.config, target, call.command_line(), self.systemd)
        label = job.state['stopping']['reason'] if status == 'cancelled' else (
            f"reached its timeout_s of {job.request['timeout_s']} seconds")
        try:
            channel = await open_channel(argv, b'')
        except OSError as error:
            self.finish(job, status, kill_confirmed=False, reason=f'{label}; the second channel failed: {error}')
            return
        result: Frame | None = None
        try:
            async for frame in read_frames(channel.stdout):
                if frame.kind in ('EXIT', 'STOP', 'NEVER', 'MISSING', 'GONE'):
                    result = frame
                    break
        finally:
            await close_channel(channel.process)
        if job.result is not None:
            return
        if result is None:
            kind, text = await channel.failure()
            words = PLAIN_WORDS[kind] if kind else 'the second channel broke'
            self.finish(job, status, kill_confirmed=False, reason=f'{label}; {words}: {text}')
        elif result.kind == 'EXIT':
            if status == 'cancelled':
                self._ending(job, result.fields())
            else:
                self.finish(job, status, kill_confirmed=result.fields().get('kill_confirmed') == '1', reason=label,
                            clean=True)
        elif result.kind == 'STOP':
            fields = result.fields()
            detail = label
            if fields.get('why') == 'no_exit':
                detail += '; the keeper did not confirm the stop within 15 seconds'
            elif fields.get('why') == 'keeper_gone':
                detail += "; the job's keeper was gone, so its group was stopped directly"
            self.finish(job, status, kill_confirmed=fields.get('confirmed') == '1', reason=detail,
                        clean=fields.get('why') != 'no_exit')
        elif result.kind == 'NEVER':
            self.finish(job, status, kill_confirmed=True, reason=f'{label}; the command never started', clean=True)
        elif result.kind == 'MISSING':
            self.finish(job, status, kill_confirmed=False,
                        reason=f'{label}; its files were not found where the target now points')
        else:
            self.finish(job, status, kill_confirmed=True, reason=label, clean=True)
        channel_open = self.channels.get(job.id)
        if channel_open is not None:
            kill_channel(channel_open.process)

    def finish(self, job: Job, status: str, *, exit_code: int | None = None, signal: str | None = None,
               reason: str | None = None, kill_confirmed: bool | None = None, clean: bool = False) -> None:
        """Record a job's final state once, log it, and remove its folder on the target when it is done there."""
        now = time.time()
        started = job.state.get('run_started_at')
        result: dict[str, Any] = {'status': status, 'ended_at': now}
        if exit_code is not None:
            result['exit_code'] = exit_code
        if signal is not None:
            result['signal'] = signal
        if reason is not None:
            result['reason'] = reason
        if kill_confirmed is not None and status in ('cancelled', 'timed_out'):
            result['kill_confirmed'] = kill_confirmed
        if started is not None:
            result['duration_s'] = int(round(now - started))
        if job.state.get('approval'):
            result['approval'] = job.state['approval']
        if started is not None and job.result is None:
            job.state['left_on_target'] = True
        if not job.finish(result):
            return
        self.audit.try_write('ended', job=job.id, token=job.token, cmd=job.request['cmd'],
                             target=job.request['target'], **{k: v for k, v in result.items() if k != 'ended_at'})
        channel = self.channels.get(job.id)
        if channel is not None:
            kill_channel(channel.process)
        if clean:
            task = asyncio.get_running_loop().create_task(self._clean(job))
            self.cleaning.add(task)
            task.add_done_callback(self.cleaning.discard)

    async def _clean(self, job: Job) -> None:
        """Remove a job's folder on its target, unless the target now points somewhere else."""
        target = self._target(job)
        if target is None or target_snapshot(target) != job.request['target_def']:
            return
        call = WrapperCall('clean', job.id, job.request['target_def']['job_dir'])
        try:
            channel = await open_channel(channel_argv(self.config, target, call.command_line(), self.systemd), b'')
        except OSError:
            return
        try:
            async for frame in read_frames(channel.stdout):
                if frame.kind == 'CLEANED':
                    job.state['left_on_target'] = False
                    job.save_state()
                    break
        finally:
            await close_channel(channel.process)

    def sweep(self, target: str) -> None:
        """Remove the folders jobs left on a target the layer reaches again, at most once a minute per target."""
        now = time.monotonic()
        if now - self.swept.get(target, -60.0) < 60:
            return
        self.swept[target] = now
        for job in self.leftovers(target):
            task = asyncio.get_running_loop().create_task(self._clean(job))
            self.cleaning.add(task)
            task.add_done_callback(self.cleaning.discard)

    async def shutdown(self) -> None:
        """Stop following: every command runs on, detached, and the next start follows it again."""
        for channel in list(self.channels.values()):
            kill_channel(channel.process)
        pending = list(self.tasks.values()) + list(self.cleaning)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
