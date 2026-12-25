"""The gate: every check of `run_command`, request keys, denials, approvals and the job tools."""
# pylint: disable=too-many-lines
import asyncio
import os
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from shell_gate.audit import AuditLog, utc_stamp
from shell_gate.config import Config, SshTarget
from shell_gate.hostkeys import fingerprint, pinned_keys
from shell_gate.jobs import ACTIVE, FINAL, Job, JobState, JobStore
from shell_gate.names import command_name_problem, new_job_id, request_key_problem
from shell_gate.output import read_page, read_tail, search, tail_block
from shell_gate.packs.catalog import Lookup, find_command, installed, list_packs, pack_commands
from shell_gate.packs.schema import ArgsValidator, args_size_problem, bad_characters, canonical, compact
from shell_gate.packs.validators import run_validator
from shell_gate.paths import InstancePaths
from shell_gate.runner import Runner

BUDGET_S = 30.0
HINT = ('shell-gate runs only named commands from installed packs, on the targets set up for them; anything else '
        'is outside this gate. Flow: list_packs → list_commands → describe_command → run_command → wait_job. '
        'For the full guide, call load_instructions.')
CHANGED = 'the command changed while it waited for approval'
RESTARTED = 'the server restarted'
FROM_GATE = 'cancelled on the gate machine'
BY_AGENT = 'cancelled by the agent'
WITHDRAWN = 'withdrawn by the agent'
CHANNEL_TITLES = {'telegram': 'Telegram', 'slack': 'Slack'}


class CallError(Exception):
    """A mistake in the call itself: every problem found, at most 10, and whether to add the hint."""

    def __init__(self, errors: list[str], hint: bool = False) -> None:
        """Keep the first 10 errors.

        Args:
            errors: Every error, in the layer's words.
            hint: Whether the answer adds the hint on what shell-gate runs.
        """
        super().__init__('; '.join(errors))
        self.errors = errors[:10]
        self.hint = hint


class Denied(Exception):
    """The gate saying no to a well-formed call."""

    def __init__(self, reason: str, hint: bool = False) -> None:
        """Keep the reason.

        Args:
            reason: Why the call is denied.
            hint: Whether the answer adds the hint on what shell-gate runs.
        """
        super().__init__(reason)
        self.reason = reason
        self.hint = hint


@dataclass
class _Reservation:
    fingerprint: str
    future: asyncio.Future[tuple[str, Any]]


def ago(seconds: float) -> str:
    """Return how long ago something happened, in its largest whole unit.

    Args:
        seconds: How long ago.

    Returns:
        The time, such as `5m ago`.
    """
    seconds = max(0, int(seconds))
    for size, unit in ((86400, 'd'), (3600, 'h'), (60, 'm')):
        if seconds >= size:
            return f'{seconds // size}{unit} ago'
    return f'{seconds}s ago'


def shown_args(args: Any) -> str:
    """Return arguments as compact JSON, each value cut at 300 characters with its full length.

    Args:
        args: A job's arguments.

    Returns:
        The JSON text.
    """
    if not isinstance(args, dict):
        return compact(args)
    shown = {}
    for name, value in args.items():
        text = value if isinstance(value, str) else compact(value)
        shown[name] = value if len(text) <= 300 else f'{text[:300]} [cut: {len(text):,} characters]'
    return compact(shown)


class Gate:  # pylint: disable=too-many-instance-attributes,too-many-public-methods
    """Checks every request, starts the jobs it allows, and answers the job tools."""

    def __init__(self, *, paths: InstancePaths, config: Config, store: JobStore, runner: Runner, audit: AuditLog,
                 clock: Callable[[], float] = time.time, console: Callable[[str], Any] = print,
                 environ: Mapping[str, str] | None = None) -> None:
        """Set up the gate over a job store and a runner.

        Args:
            paths: The instance's paths.
            config: The configuration; a reload replaces it.
            store: The job store.
            runner: Runs the jobs on their targets.
            audit: The audit log.
            clock: Returns the time jobs are stamped with; tests replace it.
            console: Prints a line on the server console.
            environ: The server's environment, from which validators get their variables; None uses `os.environ`.
        """
        self.paths = paths
        self.config = config
        self.store = store
        self.runner = runner
        self.audit = audit
        self.clock = clock
        self.console = console
        self.environ: Mapping[str, str] = os.environ if environ is None else environ
        self.notify_approval: Callable[[Job], Awaitable[None]] | None = None
        self.settle_approval: Callable[[Job], Awaitable[None]] | None = None
        self.keys: dict[tuple[str, str], _Reservation] = {}

    def _error(self, tool: str, token: str | None, errors: list[str], hint: bool = False, **fields: Any) -> CallError:
        """Log a refused call and return the error to raise.

        Args:
            tool: The tool called.
            token: The name of the token the call came with; None when there is none.
            errors: Every error, in the layer's words.
            hint: Whether the answer adds the hint on what shell-gate runs.
            **fields: More fields for the audit entry, such as the call itself.

        Returns:
            The error.
        """
        self.audit.try_write('refused_call', tool=tool, token=token, errors=errors[:10], **fields)
        return CallError(errors, hint)

    def _own(self, tool: str, token: str, job_id: str) -> Job:
        """Return a job of the token's, or refuse as if no such job existed.

        Args:
            tool: The tool called.
            token: The name of the token the call came with.
            job_id: The job's ID.

        Returns:
            The job.

        Raises:
            CallError: When the token has no such job.
        """
        job = self.store.get(job_id)
        if job is None or job.state.token != token:
            raise self._error(tool, token, [f"no such job '{job_id}'"], job=None)
        return job

    # Answers

    def _status(self, job: Job, tail: int, lines: bool = True) -> dict[str, Any]:
        """Return where a job stands, in `wait_job`'s shape.

        Args:
            job: The job.
            tail: How many of the last lines to add once it has ended.
            lines: Whether to add the last lines at all.

        Returns:
            The status and its times, the exit code, signal and reason once it has ended, and its last lines when asked
            for.
        """
        state = job.state
        now = self.clock()
        if state.status == 'pending_approval':
            return {'status': state.status, 'waited_s': int(now - state.requested)}
        if state.status == 'running':
            started = state.started if state.started is not None else state.requested
            answer: dict[str, Any] = {'status': 'running', 'elapsed_s': int(now - started), 'lines': job.lines,
                                      'last_output_s_ago': int(now - (state.last_output or started))}
            if state.connecting:
                answer['connecting'] = True
            if state.reconnecting:
                answer['reconnecting'] = True
            return answer
        head: dict[str, Any] = {'status': state.status}
        if state.exit_code is not None:
            head['exit_code'] = state.exit_code
        if state.started is not None and state.ended is not None:
            head['duration_s'] = round(state.ended - state.started)
        head['lines'] = job.lines
        if state.reason:
            head['reason'] = state.reason
        if state.status in ('cancelled', 'timed_out') and state.kill_confirmed is not None:
            head['kill_confirmed'] = state.kill_confirmed
        if not lines or state.started is None:
            return head
        return tail_block(job, head=head, tail=tail)

    async def _wait(self, job: Job, seconds: float) -> None:
        """Wait until a job ends, or the seconds pass.

        Args:
            job: The job.
            seconds: The most seconds to wait; none at all for 0 or less.
        """
        if job.state.status in FINAL or seconds <= 0:
            return
        try:
            await asyncio.wait_for(self.runner.ended(job.state.id).wait(), seconds)
        except asyncio.TimeoutError:
            pass

    def _pending_reason(self) -> str:
        """Return the reason a waiting job gives, naming every place it can be approved.

        Returns:
            The reason, such as `waiting for approval on Telegram or the gate machine`.
        """
        titles = [CHANNEL_TITLES[name] for name in ('telegram', 'slack') if name in self.config.approvals.channels]
        return 'waiting for approval on ' + ', '.join(titles + ['the gate machine']).replace(
            ', the gate machine', ' or the gate machine')

    async def _answer(self, job: Job, *, wait_s: float, tail: int, arrival: float, repeat: bool) -> dict[str, Any]:
        """Return `run_command`'s answer: wait for a running job within the budget, then say where it stands.

        Args:
            job: The job.
            wait_s: The most seconds the client asked to wait.
            tail: How many of the last lines to add once it has ended.
            arrival: When the call arrived, from the monotonic clock; the 30-second budget counts from it.
            repeat: Whether the call repeats an earlier one with the same key.

        Returns:
            The answer: the job's ID and decision, and where it stands.
        """
        state = job.state
        answer: dict[str, Any] = {'job_id': state.id, 'decision': state.decision}
        if repeat:
            answer['repeat'] = True
            answer['requested'] = utc_stamp(state.requested)
        if state.status == 'running':
            left = BUDGET_S - (time.monotonic() - arrival)
            await self._wait(job, min(wait_s, left))
        if state.status == 'pending_approval':
            answer.update({'status': 'pending_approval', 'reason': self._pending_reason(),
                           'waited_s': int(self.clock() - state.requested)})
            return answer
        answer.update(self._status(job, tail))
        if state.decision == 'denied' and state.extra.get('hint'):
            answer['hint'] = HINT
        return answer

    # run_command

    async def run_command(self, token: str, *, cmd: str, args: Any, request_key: Any, target: str | None = None,
                          wait_s: float = 5, tail: int = 20) -> dict[str, Any]:
        """Look the key up, run every check, start the job, and answer within the 30-second budget.

        Args:
            token: The name of the token the call came with.
            cmd: The command name, `namespace.command`.
            args: The command's arguments, checked against its schema.
            request_key: The key that makes a resend return the same job rather than run it again.
            target: The target to run on; None uses `default_target`.
            wait_s: The most seconds to wait for the job to end before answering.
            tail: How many of the last lines to add once it has ended.

        Returns:
            The answer: the job's ID and decision, and where it stands, marked as a repeat for a resend.

        Raises:
            CallError: When the call is malformed, or its request key holds another call.
        """
        arrival = time.monotonic()
        call = {'cmd': cmd, 'args': args, 'request_key': request_key, 'target': target}
        problem = request_key_problem(request_key)
        if problem:
            raise self._error('run_command', token, [problem], **call)
        fingerprint_text = canonical({'cmd': cmd, 'args': args, 'target': target})
        slot = (token, str(request_key))
        while True:
            reservation = self.keys.get(slot)
            if reservation is None:
                break
            kind, value = await asyncio.shield(reservation.future)
            if reservation.fingerprint == fingerprint_text:
                if kind == 'error':
                    raise value
                return await self._repeat(token, str(request_key), value, wait_s, tail, arrival)
            if kind == 'job':
                raise self._conflict(token, str(request_key), value, call)
        existing = self.store.by_key(token, str(request_key))
        if existing is not None:
            if existing.state.extra.get('fingerprint') == fingerprint_text:
                return await self._repeat(token, str(request_key), existing.state.id, wait_s, tail, arrival)
            raise self._conflict(token, str(request_key), existing.state.id, call)
        future: asyncio.Future[tuple[str, Any]] = asyncio.get_running_loop().create_future()
        self.keys[slot] = _Reservation(fingerprint_text, future)
        try:
            job = await self._check_and_start(token, call, fingerprint_text, arrival)
        except CallError as error:
            future.set_result(('error', error))
            del self.keys[slot]
            raise
        future.set_result(('job', job.state.id))
        del self.keys[slot]
        return await self._answer(job, wait_s=wait_s, tail=tail, arrival=arrival, repeat=False)

    def _conflict(self, token: str, key: str, job_id: str, call: dict[str, Any]) -> CallError:
        """Log a request key used for another call, and return the error to raise.

        Args:
            token: The name of the token the call came with.
            key: The request key.
            job_id: The job the key holds.
            call: The new call, for the audit log.

        Returns:
            The error.
        """
        self.audit.try_write('key_conflict', token=token, request_key=key, job=job_id)
        return self._error('run_command', token, [f"request_key: '{key}' was used for another call, job {job_id}"],
                           **call)

    async def _repeat(self, token: str, key: str, job_id: str, wait_s: float, tail: int,
                      arrival: float) -> dict[str, Any]:
        """Log a repeated call and answer with the job its key holds.

        Args:
            token: The name of the token the call came with.
            key: The request key.
            job_id: The job the key holds.
            wait_s: The most seconds the client asked to wait.
            tail: How many of the last lines to add once it has ended.
            arrival: When the call arrived, from the monotonic clock.

        Returns:
            The answer, marked as a repeat, with when the job was requested.
        """
        job = self.store.get(job_id)
        assert job is not None
        self.audit.try_write('repeat', token=token, request_key=key, job=job_id)
        return await self._answer(job, wait_s=wait_s, tail=tail, arrival=arrival, repeat=True)

    def _target_errors(self, target: str | None) -> tuple[str | None, list[str]]:
        """Return the target a call runs on, or None and the error that says why it has none.

        Args:
            target: The target the call named; None uses `default_target`.

        Returns:
            The target name and no error, or None and the error.
        """
        if target is None:
            if self.config.default_target is None:
                return None, ['target: no target given and no default_target set']
            return self.config.default_target, []
        if target not in self.config.targets:
            known = ', '.join(sorted(self.config.targets))
            return None, [f"target: unknown target '{target}'; known: {known}"[:300]]
        return target, []

    async def _check_and_start(self, token: str, call: dict[str, Any], fingerprint_text: str,
                               arrival: float) -> Job:
        """Run every check on a new call, record it as a job, and start it or ask for approval.

        Args:
            token: The name of the token the call came with.
            call: The call: `cmd`, `args`, `target` and `request_key`.
            fingerprint_text: The call as canonical JSON, which a resend with the same key must match.
            arrival: When the call arrived, from the monotonic clock; validators share what is left of the budget.

        Returns:
            The job: running, waiting for approval, or denied with why.

        Raises:
            CallError: When the command name or the arguments are malformed.
        """
        cmd, args = call['cmd'], call['args']
        rule = command_name_problem(cmd)
        if rule:
            raise self._error('run_command', token, [f"cmd: '{cmd}' is not a command name: {rule}"], hint=True, **call)
        config = self.config
        found = find_command(self.paths.commands, cmd, max_args_kb=config.limits.max_args_kb)
        base = {'token': token, 'call': call, 'fingerprint': fingerprint_text}
        try:
            command, meta = self._usable(found)
            override = config.overrides.execution.lookup(cmd)
            execution = override or command.execution
            if execution == 'disabled':
                raise Denied('disabled by local configuration')
            limit = (config.overrides.max_args_kb.lookup(cmd) or command.max_args_kb or meta.max_args_kb or
                     config.limits.max_args_kb)
            errors: list[str] = []
            size = args_size_problem(args, limit)
            if size:
                errors.append(size)
            else:
                errors += bad_characters(args) or ArgsValidator(command.args).errors(args)
            resolved, target_errors = self._target_errors(call['target'])
            errors += target_errors
            if errors:
                raise self._error('run_command', token, errors, **call)
            assert resolved is not None
            allowed = config.allowed_targets(cmd)
            if not allowed:
                raise Denied(f'no target group allows {cmd}')
            if resolved not in allowed:
                raise Denied(f"target '{resolved}' is not allowed for {cmd}; allowed: {', '.join(allowed)}")
            active = self.store.active_count(token)
            if active >= config.limits.active_jobs_per_token:
                raise Denied(f'the token has {active} active jobs, its limit; wait for one to end')
            if command.validate:
                verdict = await run_validator(
                    command, meta, args, limit_s=config.defaults.validator_timeout_s,
                    budget_s=BUDGET_S - (time.monotonic() - arrival), stderr_kb=config.limits.validator_stderr_kb,
                    environ=self.environ)
                if not verdict.accepted:
                    raise Denied(verdict.reason)
        except Denied as denial:
            return self._deny(denial, found, base)
        state = JobState(
            id=new_job_id(), token=token, request_key=call['request_key'], cmd=cmd, args=args, target=call['target'],
            target_name=resolved, requested=self.clock(), status='running', decision='allowed',
            timeout_s=command.timeout_s or config.defaults.timeout_s, execution=execution,
            execution_override=override is not None, pack=command.pack, pack_version=meta.version,
            pack_hash=found.pack_hash, group=config.group_of(cmd), extra={'fingerprint': fingerprint_text},
        )
        manual = execution == 'manual'
        state.decision = 'pending' if manual else 'allowed'
        fields = self._request_fields(state, command.manifest_hash)
        try:
            self.audit.write('requested', **fields)
        except OSError as error:
            self.console(f'the audit log could not be written, so the request was denied: {error}')
            return self._deny(Denied('the audit log could not be written'), found, base)
        if manual:
            state.status = 'pending_approval'
            job = self.store.create(state, request=call)
            if self.notify_approval is not None:
                await self.notify_approval(job)
            return job
        job = self.store.create(state, request=call)
        self._run(job, command)
        return job

    def _usable(self, found: Lookup) -> tuple[Any, Any]:
        """Return the command and pack a lookup found, or deny the call with why there are none.

        Args:
            found: The lookup.

        Returns:
            The command and its pack.

        Raises:
            Denied: When the command is missing, its pack is refused, or it is broken.
        """
        if found.status == 'missing':
            raise Denied(found.reason, hint=True)
        if found.status in ('refused', 'broken'):
            raise Denied(found.reason)
        assert found.command is not None and found.meta is not None
        return found.command, found.meta

    def _run(self, job: Job, command: Any) -> None:
        """Log a job as running and start it.

        Args:
            job: The job.
            command: The command it runs.
        """
        self.audit.try_write('running', job=job.state.id)
        self.runner.start(job, command)

    def _request_fields(self, state: JobState, manifest_hash: str) -> dict[str, Any]:
        """Return the fields of the `requested` audit entry.

        Args:
            state: The new job's state.
            manifest_hash: The hash of the command's manifest.

        Returns:
            The fields.
        """
        fields: dict[str, Any] = {
            'job': state.id, 'token': state.token, 'request_key': state.request_key, 'cmd': state.cmd,
            'args': state.args, 'target': state.target_name, 'target_given': state.target, 'decision': state.decision,
            'execution': state.execution, 'execution_override': state.execution_override,
            'command_hash': manifest_hash, 'pack': state.pack, 'pack_version': state.pack_version,
            'pack_hash': state.pack_hash,
        }
        target = self.config.targets.get(state.target_name)
        if isinstance(target, SshTarget):
            keys = pinned_keys(self.paths.known_hosts, target.host, target.port)
            fields['host_key'] = fingerprint(keys[0]) if keys else None
            fields['ssh'] = {'host': target.host, 'port': target.port, 'user': target.user, 'jump': target.jump}
        return fields

    def _deny(self, denial: Denied, found: Lookup, base: dict[str, Any]) -> Job:
        """Record a denied call as a job, log it, and return it.

        Args:
            denial: Why the call is denied.
            found: The lookup of the command.
            base: The token, the call and its fingerprint.

        Returns:
            The denied job.
        """
        call = base['call']
        now = self.clock()
        state = JobState(
            id=new_job_id(), token=base['token'], request_key=call['request_key'], cmd=call['cmd'], args=call['args'],
            target=call['target'], target_name=call['target'] or self.config.default_target or '', requested=now,
            status='denied', decision='denied', reason=denial.reason,
            extra={'fingerprint': base['fingerprint'], 'hint': denial.hint},
        )
        job = self.store.create(state, request=call)
        job.finish('denied', ended=now, reason=denial.reason)
        self.runner.ended(state.id).set()
        self.audit.try_write('denied', job=state.id, token=state.token, request_key=state.request_key,
                             cmd=state.cmd, args=state.args, target=state.target_name, reason=denial.reason,
                             pack_hash=found.pack_hash or None)
        return job

    # The job tools

    async def wait_job(self, token: str, *, job_id: str, wait_s: float = 30, tail: int = 20) -> dict[str, Any]:
        """Wait until the job ends or `wait_s` passes, then say where it stands.

        Args:
            token: The name of the token the call came with.
            job_id: The job's ID.
            wait_s: The most seconds to wait.
            tail: How many of the last lines to add once it has ended.

        Returns:
            Where the job stands, with its last lines once it has ended.

        Raises:
            CallError: When the token has no such job.
        """
        job = self._own('wait_job', token, job_id)
        if job.state.status in ACTIVE:
            await self._wait(job, wait_s)
        return self._status(job, tail)

    def read_output(self, token: str, *, job_id: str, cursor: int | None = None, max_lines: int | None = None,
                    tail: int | None = None) -> dict[str, Any]:
        """Return a page of a job's output, or its last lines.

        Args:
            token: The name of the token the call came with.
            job_id: The job's ID.
            cursor: The first line to return, counted from 1; None starts at the first.
            max_lines: The most lines to return; None returns up to 100.
            tail: How many of the last lines to return, in place of a page; None reads a page.

        Returns:
            The lines, the cursor to carry on from, and whether the output is done.

        Raises:
            CallError: When the token has no such job.
        """
        job = self._own('read_output', token, job_id)
        done = job.state.status in FINAL
        if tail is not None:
            return read_tail(job, head={}, tail=tail, done=done)
        return read_page(job, head={}, cursor=cursor or 1, max_lines=max_lines or 100, done=done)

    def search_output(self, token: str, *, job_id: str, pattern: str, ignore_case: bool = False,
                      max_matches: int = 100, cursor: int = 1) -> dict[str, Any]:
        """Return the lines of a job's output holding a plain text.

        Args:
            token: The name of the token the call came with.
            job_id: The job's ID.
            pattern: The text to look for, as plain text.
            ignore_case: Whether to match without regard to case.
            max_matches: The most matching lines to return.
            cursor: The first line to search, counted from 1.

        Returns:
            The matching lines, and the cursor to search on from.

        Raises:
            CallError: When the token has no such job.
        """
        job = self._own('search_output', token, job_id)
        return search(job, head={}, pattern=pattern, ignore_case=ignore_case, max_matches=max_matches, cursor=cursor,
                      done=job.state.status in FINAL, clock=time.monotonic)

    async def cancel_job(self, token: str, *, job_id: str) -> dict[str, Any]:
        """Stop a running job, or withdraw a waiting one, and answer with its final state.

        Args:
            token: The name of the token the call came with.
            job_id: The job's ID.

        Returns:
            The job's final state.

        Raises:
            CallError: When the token has no such job.
        """
        job = self._own('cancel_job', token, job_id)
        return await self._cancel(job, BY_AGENT, sudo_user=None, from_gate=False)

    async def cancel_from_gate(self, job_id: str, sudo_user: str | None) -> dict[str, Any]:
        """Stop or withdraw any job, as `shell-gate cancel` does.

        Args:
            job_id: The job's ID.
            sudo_user: The person who ran `shell-gate cancel` through `sudo`, for the audit log; None when no one did.

        Returns:
            The job's final state.

        Raises:
            CallError: When there is no such job.
        """
        job = self.store.get(job_id)
        if job is None:
            raise CallError([f"no such job '{job_id}'"])
        return await self._cancel(job, FROM_GATE, sudo_user=sudo_user, from_gate=True)

    async def _cancel(self, job: Job, reason: str, *, sudo_user: str | None, from_gate: bool) -> dict[str, Any]:
        """Stop a running job or withdraw a waiting one, and answer with its final state.

        Args:
            job: The job.
            reason: Why it is stopped, kept as the reason it ended.
            sudo_user: The person who ran `shell-gate cancel` through `sudo`; None when no one did.
            from_gate: Whether `shell-gate cancel` asked, rather than the agent.

        Returns:
            The job's final state, marked `already_ended` when it had ended already.
        """
        state = job.state
        if state.status in FINAL:
            return {**self._status(job, 0, lines=False), 'already_ended': True}
        if from_gate:
            self.audit.try_write('cancelled', job=state.id, by=self._server_user(), sudo_user=sudo_user)
        if state.status == 'pending_approval':
            if not from_gate:
                self.audit.try_write('withdrawn', job=state.id, token=state.token)
            self.runner.finish(job, 'cancelled', reason=reason if from_gate else WITHDRAWN)
            await self._settle(job)
            return self._status(job, 0, lines=False)
        try:
            await asyncio.wait_for(self.runner.stop(job, reason), BUDGET_S - 2)
        except asyncio.TimeoutError:
            self.runner.finish(job, 'cancelled', kill_confirmed=False,
                               reason=f'{reason}; the stop did not finish in time, so the command may still run')
        return self._status(job, 0, lines=False)

    @staticmethod
    def _server_user() -> str:
        """Return the user the server runs as, which the audit log names for what the gate machine does.

        Returns:
            The user name.
        """
        import pwd  # pylint: disable=import-outside-toplevel
        return pwd.getpwuid(os.getuid()).pw_name

    def list_jobs(self, token: str, *, statuses: list[str] | None = None, limit: int = 5,
                  since_m: int | None = None) -> dict[str, Any]:
        """Return the token's jobs, newest first, one line each.

        Args:
            token: The name of the token the call came with.
            statuses: Keep only the jobs in these states; None keeps every state.
            limit: The most jobs to list.
            since_m: Keep only the jobs requested in the last this many minutes; None keeps every one.

        Returns:
            The lines, and whether more jobs matched than `limit`.
        """
        now = self.clock()
        jobs = [job for job in self.store.of_token(token)
                if (statuses is None or job.state.status in statuses) and
                (since_m is None or job.state.requested >= now - since_m * 60)]
        lines = [self.job_line(job, now, job.state.request_key) for job in jobs[:limit]]
        return {'jobs': '\n'.join(lines), 'more': len(jobs) > limit}

    @staticmethod
    def job_line(job: Job, now: float, who: str) -> str:
        """Return one line about a job.

        Args:
            job: The job.
            now: The time now, which says how long ago it was requested.
            who: What the line shows after the time: the request key for the agent, the token name on the gate.

        Returns:
            The line: ID, status, command, target, age, `who` and arguments.
        """
        state = job.state
        return '  '.join([state.id, state.status, state.cmd, state.target_name, ago(now - state.requested), who,
                          shown_args(state.args)])

    # Discovery

    def list_packs(self) -> dict[str, Any]:
        """Return every installed pack, one line each.

        Returns:
            The lines.
        """
        lines = []
        for pack in list_packs(self.paths.commands):
            if pack.refused:
                lines.append(f'{pack.name}  refused  {pack.refused}')
            else:
                noun = 'command' if pack.count == 1 else 'commands'
                lines.append(f'{pack.name}  {pack.count} {noun}  {pack.description}')
        return {'packs': '\n'.join(lines)}

    def _state_line(self, found: Lookup) -> str:
        """Return one line about a command, with the state `run_command` would give it.

        Args:
            found: The lookup of the command.

        Returns:
            The line: name, state, and description or reason.
        """
        config = self.config
        if found.status == 'refused':
            return f"{found.name}  refused  {found.reason.split(': ', 1)[-1]}"
        if found.status == 'broken':
            return f'{found.name}  broken  {found.reason.splitlines()[0]}'
        assert found.command is not None
        execution = config.overrides.execution.lookup(found.name) or found.command.execution
        if execution == 'disabled':
            return f'{found.name}  disabled  disabled by local configuration'
        if not config.allowed_targets(found.name):
            return f'{found.name}  no-target  no target group allows it'
        return f'{found.name}  {execution}  {found.command.description}'

    def list_commands(self, pack: str | None = None) -> dict[str, Any]:
        """Return one pack's commands, or every command, one line each with the state `run_command` would give.

        Args:
            pack: The pack to list; None lists every pack.

        Returns:
            The lines.

        Raises:
            CallError: When the pack is not installed.
        """
        packs = installed(self.paths.commands)
        if pack is not None and pack not in packs:
            raise self._error('list_commands', None, [f"pack: unknown pack '{pack}'; installed: {', '.join(packs)}"],
                              hint=True)
        lines = []
        for name in [pack] if pack is not None else packs:
            for found in pack_commands(self.paths.commands, str(name), max_args_kb=self.config.limits.max_args_kb):
                lines.append(self._state_line(found))
        return {'commands': '\n'.join(lines)}

    def describe_command(self, cmds: list[str]) -> dict[str, Any]:
        """Describe up to 10 commands, with their targets and their exact schemas.

        Args:
            cmds: The command names, 1 to 10.

        Returns:
            Each command's description, targets and schema, or why it cannot run.

        Raises:
            CallError: When a name is not a command.
        """
        config = self.config
        found_all = []
        for name in cmds:
            found = find_command(self.paths.commands, name, max_args_kb=config.limits.max_args_kb)
            if command_name_problem(name) or found.status == 'missing':
                raise self._error('describe_command', None, [f"cmds: unknown command '{name}'"])
            found_all.append(found)
        described: list[dict[str, Any]] = []
        for found in found_all:
            if found.status == 'refused':
                described.append({'cmd': found.name, 'state': 'refused', 'reason': found.reason})
                continue
            if found.status == 'broken':
                described.append({'cmd': found.name, 'state': 'broken', 'error': found.reason})
                continue
            command = found.command
            assert command is not None
            lines = []
            for target in config.allowed_targets(found.name):
                mark = ' (default)' if target == config.default_target else ''
                description = config.targets[target].description if target in config.targets else ''
                lines.append(f'{target}{mark}  {description}')
            described.append({
                'cmd': found.name, 'description': command.description,
                'execution': config.overrides.execution.lookup(found.name) or command.execution,
                'timeout_s': command.timeout_s or config.defaults.timeout_s, 'targets': '\n'.join(lines),
                'args': command.args,
            })
        return {'commands': described}

    # Approvals

    async def _settle(self, job: Job) -> None:
        """Edit the approval messages about a decided job, when a hub is attached.

        Args:
            job: The decided job.
        """
        if self.settle_approval is not None:
            await self.settle_approval(job)

    def pending(self) -> list[Job]:
        """Return every job waiting for approval.

        Returns:
            The jobs, oldest first.
        """
        return sorted((job for job in self.store.load_all() if job.state.status == 'pending_approval'),
                      key=lambda job: job.state.requested)

    def active(self) -> list[Job]:
        """Return every running and waiting job, of every token.

        Returns:
            The jobs, oldest first.
        """
        return sorted((job for job in self.store.load_all() if job.state.status in ACTIVE),
                      key=lambda job: job.state.requested)

    def _decided(self, state: JobState) -> str:
        """Return why a job can no longer be decided.

        Args:
            state: The job's state.

        Returns:
            Who decided it and where, or how it ended.
        """
        approval = state.approval or {}
        if state.status == 'expired':
            return 'already expired'
        if approval.get('decision') in ('approved', 'rejected'):
            return f"already {approval['decision']} by {approval['by']} on {approval['where']}"
        return f'already {state.status}'

    async def decide(self, job_id: str, approve: bool, *, who: str, where: str, reason: str | None = None,
                     sudo_user: str | None = None) -> str:
        """Approve or reject a waiting job, once; check the command again before an approved job runs.

        Args:
            job_id: The job's ID.
            approve: Whether to approve; else reject.
            who: Who decided, for the audit log and the messages.
            where: Where it was decided: a channel name, or the gate machine.
            reason: Why the job was rejected, for the agent; None when no reason was given.
            sudo_user: The person who ran the command through `sudo`; None when no one did.

        Returns:
            `approved`, `rejected`, an approval that will not run because the command changed, or why the job can no
            longer be decided.

        Raises:
            CallError: When there is no such job.
        """
        job = self.store.get(job_id)
        if job is None:
            raise CallError([f"no such job '{job_id}'"])
        state = job.state
        if state.status != 'pending_approval':
            return self._decided(state)
        decision = 'approved' if approve else 'rejected'
        state.approval = {'decision': decision, 'by': who, 'where': where, 'time': self.clock(), 'reason': reason,
                          'sudo_user': sudo_user}
        job.save()
        self.audit.try_write(decision, job=state.id, by=who, where=where, reason=reason, sudo_user=sudo_user)
        if not approve:
            text = f'rejected by {who} on {where}' + (f': {reason}' if reason else '')
            self.runner.finish(job, 'rejected', reason=text)
            await self._settle(job)
            return 'rejected'
        found = find_command(self.paths.commands, state.cmd, max_args_kb=self.config.limits.max_args_kb)
        execution = None
        if found.status == 'ok' and found.command is not None:
            execution = self.config.overrides.execution.lookup(state.cmd) or found.command.execution
        if (found.status != 'ok' or found.pack_hash != state.pack_hash or execution != state.execution or
                self.config.group_of(state.cmd) != state.group):
            self.runner.finish(job, 'cancelled', reason=CHANGED)
            await self._settle(job)
            return f'approved, but {CHANGED}; it will not run'
        state.status = 'running'
        state.decision = 'allowed'
        job.save()
        self._run(job, found.command)
        await self._settle(job)
        return 'approved'

    async def expire_due(self) -> None:
        """End every request nobody decided in time."""
        minutes = self.config.approvals.expire_after_min
        for job in self.pending():
            if job.state.requested + minutes * 60 <= self.clock():
                self.audit.try_write('expired', job=job.state.id)
                self.runner.finish(job, 'expired',
                                   reason=f'nobody approved or rejected it within {minutes} minutes')
                await self._settle(job)

    async def recover(self) -> None:
        """At startup: end every waiting job, and follow every running one on from where it stopped."""
        for job in self.store.load_all():
            if job.state.status == 'pending_approval':
                self.audit.try_write('cancelled', job=job.state.id, reason=RESTARTED)
                self.runner.finish(job, 'cancelled', reason=RESTARTED)
                await self._settle(job)
            elif job.state.status == 'running':
                self.runner.resume(job)
