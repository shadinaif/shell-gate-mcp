"""The gate itself: every check a request passes, its job, approvals, and the answers every tool gives."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any

from shell_gate.audit import AuditError, AuditLog, now_iso
from shell_gate.config import Config, SshTarget, Target
from shell_gate.hostkeys import fingerprints
from shell_gate.jobs import FINAL, Job, JobStore
from shell_gate.names import command_name_problems, new_job_id, request_key_problem
from shell_gate.output import fit, read_page, read_tail, search, tail_rows
from shell_gate.packs import Catalog, Command, Pack, effective_execution, effective_max_args_kb, scan
from shell_gate.runner import Runner, target_snapshot
from shell_gate.schema import args_errors, bad_characters, canonical, compact, cut
from shell_gate.validators import run_validator
from shell_gate.wrapper import arg_env

BUDGET_S = 30.0
HINT = ('shell-gate runs only named commands from installed packs, on the targets set up for them; anything else is '
        'outside this gate. Flow: list_packs → list_commands → describe_command → run_command '
        '→ wait_job. For the full guide, call load_instructions.')
CHANGED_WHILE_WAITING = 'the command changed while it waited for approval'
NEVER_RAN = ('denied', 'rejected', 'expired')


class CallError(Exception):
    """A call that does not fit the tool's contract: answered with `isError` and every problem found."""

    def __init__(self, errors: list[str], hint: bool = False) -> None:
        super().__init__('; '.join(errors))
        self.errors = [cut(error) for error in errors][:10]
        self.hint = hint

    def answer(self) -> dict[str, Any]:
        """The refusal as it is sent."""
        result: dict[str, Any] = {'errors': self.errors}
        if self.hint:
            result['hint'] = HINT
        return result


@dataclass
class KeyEntry:
    """A request key a token used: the call it was used for, and the job it made, or the checks still running."""

    fingerprint: tuple[Any, ...]
    job_id: str | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass
class Resolved:
    """A command found on disk, with its pack."""

    pack: Pack
    command: Command


def ago(seconds: float) -> str:
    """How long ago, the short way: `4m ago`."""
    seconds = max(0, int(seconds))
    for size, unit in ((86400, 'd'), (3600, 'h'), (60, 'm')):
        if seconds >= size * (2 if unit != 'm' else 1):
            return f'{seconds // size}{unit} ago'
    return f'{seconds}s ago'


def short_args(args: dict[str, Any]) -> str:
    """Arguments as compact JSON, each value, an array or an object as a whole, cut at 300 characters."""
    shown = {}
    for name, value in args.items():
        text = value if isinstance(value, str) else compact(value)
        if len(text) > 300:
            shown[name] = f'{text[:300]}... [cut: {len(text):,} characters]'
        else:
            shown[name] = value
    return compact(shown)


def command_hash(command: Command) -> str:
    """The hash of the `command.yaml` used, so the log shows exactly which definition ran."""
    return 'sha256:' + hashlib.sha256((command.folder / 'command.yaml').read_bytes()).hexdigest()


class Gate:
    """One instance's gate: configuration, packs, jobs, keys and approvals."""

    def __init__(self, config: Config, audit: AuditLog, systemd: bool,
                 notify_approval: Callable[[Job], Awaitable[None]] | None = None) -> None:
        self.config = config
        self.audit = audit
        self.store = JobStore(config.storage_dir / 'jobs')
        self.runner = Runner(lambda: self.config, audit, systemd)
        self.runner.leftovers = self._leftovers
        self.keys: dict[tuple[str, str], KeyEntry] = {}
        self.expiry: dict[str, asyncio.Task[None]] = {}
        self.notify_approval = notify_approval
        self.settle_approval: Callable[[Job], Coroutine[Any, Any, None]] | None = None
        self.settling: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------------ start and stop

    async def start(self) -> None:
        """Load every kept job; follow running ones again and end waiting ones, before any request is accepted."""
        self.store.load()
        for job in self.store.jobs.values():
            self.keys[(job.token, job.request['request_key'])] = KeyEntry(self._fingerprint_of(job), job.id)
            self.keys[(job.token, job.request['request_key'])].done.set()
            if job.result is not None:
                continue
            if job.status == 'pending_approval':
                job.state['approval'] = {'decision': 'cancelled', 'at': now_iso()}
                self.runner.finish(job, 'cancelled', reason='the server restarted')
                self.audit.try_write('restart_cancelled', job=job.id)
                self._settled(job)
            elif job.state.get('run_started_at') is None:
                self.runner.finish(job, 'failed', reason='the server stopped before the command started')
            else:
                self.audit.try_write('followed_again', job=job.id)
                self.runner.resume(job)

    async def stop(self) -> None:
        """Stop following jobs; every command runs on, and the next start follows it again."""
        for task in self.expiry.values():
            task.cancel()
        await asyncio.gather(*self.settling, return_exceptions=True)
        await self.runner.shutdown()

    def clean_up(self) -> int:
        """Remove finished job folders older than `keep_jobs_days`, freeing their keys, and log how many."""
        before = set(self.store.jobs)
        removed = self.store.remove_finished(self.config.keep_jobs_days * 86400)
        gone = before - set(self.store.jobs)
        for key, entry in list(self.keys.items()):
            if entry.job_id in gone:
                del self.keys[key]
        self.audit.try_write('clean_up', removed=removed)
        return removed

    def _leftovers(self, target: str) -> list[Job]:
        return [job for job in self.store.jobs.values()
                if job.result is not None and job.state.get('left_on_target') and job.request.get('target') == target]

    @staticmethod
    def _fingerprint_of(job: Job) -> tuple[Any, ...]:
        request = job.request
        return request['cmd'], canonical(request['args']), request.get('target_sent')

    # ------------------------------------------------------------------ discovery

    def catalog(self) -> Catalog:
        """The packs as they are on disk now, so an edit to a local pack applies on the next call."""
        return scan(self.config)

    def command_state(self, catalog: Catalog, name: str) -> tuple[str, str]:
        """The state `list_commands` shows, the one `run_command` would answer with first, and its detail."""
        pack = catalog.packs[name.split('.', 1)[0]]
        if pack.refused:
            return 'refused', pack.refused
        problems = pack.problems + pack.broken.get(name, [])
        if problems:
            return 'broken', problems[0]
        command = pack.commands[name]
        execution, _ = effective_execution(self.config, command)
        if execution == 'disabled':
            return 'disabled', 'disabled by local configuration'
        if not self.config.allowed_targets(name):
            return 'no-target', 'no target group allows it'
        return execution, command.description

    def list_packs(self) -> dict[str, Any]:
        """Every installed pack, one line each."""
        catalog = self.catalog()
        rows = []
        for pack in catalog.packs.values():
            if pack.refused:
                rows.append(f'{pack.name}  refused  {pack.refused}')
            elif pack.problems:
                rows.append(f'{pack.name}  broken  {pack.problems[0]}')
            else:
                count = len(pack.commands) + len(pack.broken)
                rows.append(f"{pack.name}  {count} command{'s' if count != 1 else ''}  {pack.description}")
        return {'packs': '\n'.join(rows)}

    def list_commands(self, pack: str | None) -> dict[str, Any]:
        """The commands of one pack, or of all, one line each with their state."""
        catalog = self.catalog()
        if pack is not None and pack not in catalog.packs:
            installed = ', '.join(catalog.packs) or 'none'
            raise CallError([f"pack: unknown pack '{pack}'; installed: {installed}"], hint=True)
        rows = []
        for item in catalog.packs.values():
            if pack is not None and item.name != pack:
                continue
            for name in sorted(list(item.commands) + list(item.broken)):
                state, detail = self.command_state(catalog, name)
                if state in ('manual', 'auto'):
                    rows.append(f'{name}  {state}  {detail}')
                else:
                    rows.append(f'{name}  {state}  {detail.splitlines()[0] if detail else ""}'.rstrip())
        return {'commands': '\n'.join(rows)}

    def describe(self, names: list[str]) -> dict[str, Any]:
        """Up to 10 commands, each with its description, execution, timeout, targets and exact schema."""
        catalog = self.catalog()
        unknown = []
        for name in names:
            pack = catalog.packs.get(name.split('.', 1)[0])
            if pack is None or (name not in pack.commands and name not in pack.broken):
                unknown.append(name)
        if unknown:
            raise CallError([f"cmds: unknown command '{name}'" for name in unknown])
        described: list[dict[str, Any]] = []
        for name in names:
            pack = catalog.packs[name.split('.', 1)[0]]
            state, detail = self.command_state(catalog, name)
            if state in ('refused', 'broken'):
                described.append({'cmd': name, 'state': state,
                                  'error': '\n'.join(pack.problems + pack.broken.get(name, [])) or detail})
                continue
            command = pack.commands[name]
            lines = []
            for target in self.config.allowed_targets(name):
                mark = ' (default)' if target == self.config.default_target else ''
                lines.append(f'{target}{mark}  {self.config.targets[target].description}')
            entry: dict[str, Any] = {
                'cmd': name, 'description': command.description, 'execution': state,
                'timeout_s': command.timeout_s or self.config.timeout_s, 'targets': '\n'.join(lines),
                'args': command.schema,
            }
            described.append(entry)
        return {'commands': described}

    # ------------------------------------------------------------------ run_command

    async def run_command(self, token: str, cmd: str, args: Any, request_key: str, target: str | None,
                          wait_s: int, tail: int) -> dict[str, Any]:
        """Look the key up, run every check in order, start the job, and wait up to `wait_s` for it to end."""
        arrived = time.monotonic()
        problem = request_key_problem(request_key)
        if problem:
            self._log_error(token, 'run_command', [problem], cmd=cmd, request_key=request_key)
            raise CallError([f'request_key: {problem}'])
        fingerprint = (cmd, canonical(args), target)
        key = (token, request_key)
        entry = self.keys.get(key)
        if entry is not None:
            return await self._repeat(token, entry, fingerprint, request_key, arrived, wait_s, tail)
        entry = KeyEntry(fingerprint)
        self.keys[key] = entry
        try:
            job = await self._checks(token, cmd, args, request_key, target, arrived)
        except BaseException:
            del self.keys[key]
            entry.done.set()
            raise
        entry.job_id = job.id
        entry.done.set()
        return await self._answer_run(job, arrived, wait_s, tail)

    async def _repeat(self, token: str, entry: KeyEntry, fingerprint: tuple[Any, ...], request_key: str,
                      arrived: float, wait_s: int, tail: int) -> dict[str, Any]:
        if entry.fingerprint != fingerprint:
            holder = f'job {entry.job_id}' if entry.job_id else 'a call still in its checks'
            message = f"request_key: '{request_key}' was used for a different call, {holder}; use a new key"
            self._log_error(token, 'run_command', [message], request_key=request_key, key_conflict=True)
            raise CallError([message])
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(entry.done.wait(), max(0.0, BUDGET_S - (time.monotonic() - arrived)))
        if entry.job_id is None:
            raise CallError(['request_key: the first call with this key is still in its checks; resend it'])
        job = self.store.jobs[entry.job_id]
        self.audit.try_write('repeat', job=job.id, token=token, request_key=request_key)
        answer = await self._answer_run(job, arrived, wait_s, tail)
        answer = {'job_id': answer.pop('job_id'), 'decision': answer.pop('decision'), 'repeat': True,
                  'requested': job.request['time'], **answer}
        return answer

    async def _checks(self, token: str, cmd: str, args: Any, request_key: str, target_sent: str | None,
                      arrived: float) -> Job:
        base = {'token': token, 'request_key': request_key, 'cmd': cmd, 'args': args, 'target_sent': target_sent}
        problems = command_name_problems(cmd)
        if problems:
            self._log_error(token, 'run_command', [f"cmd: '{cmd}' is not a command name"], cmd=cmd)
            raise CallError([f"cmd: '{cmd}' is not a command name"] + [f'cmd: {p}' for p in problems[:3]], hint=True)
        catalog = self.catalog()
        pack = catalog.packs.get(cmd.split('.', 1)[0])
        folder = self.config.paths.commands.joinpath(*cmd.split('.'))
        if pack is None or not (folder / 'command.yaml').is_file():
            return self._deny(base, f"command '{cmd}' does not exist", hint=True)
        if pack.refused:
            return self._deny(base, pack.refused)
        broken = pack.problems + pack.broken.get(cmd, [])
        if broken:
            return self._deny(base, 'command is broken: ' + '; '.join(broken))
        command = pack.commands[cmd]
        execution, overridden = effective_execution(self.config, command)
        if execution == 'disabled':
            return self._deny(base, 'disabled by local configuration')
        errors = []
        limit_kb = effective_max_args_kb(self.config, pack, command)
        size = len(compact(args).encode('utf-8', 'surrogatepass'))
        if size > limit_kb * 1024:
            errors.append(f'args: {(size + 1023) // 1024} KB, at most {limit_kb} KB')
        else:
            bad = bad_characters(args)
            errors.extend(bad)
            if not bad:
                errors.extend(args_errors(command.schema, args))
        target_name = target_sent if target_sent is not None else self.config.default_target
        if target_sent is not None and target_sent not in self.config.targets:
            known = ', '.join(self.config.targets) or 'none'
            errors.append(f"target: unknown target '{target_sent}'; known: {known}")
        elif target_name is None:
            errors.append('target: no target given and no default_target set')
        if errors:
            self._log_error(token, 'run_command', errors, cmd=cmd, args=args, request_key=request_key)
            raise CallError(errors)
        assert target_name is not None
        allowed = self.config.allowed_targets(cmd)
        if target_name not in allowed:
            if not allowed:
                return self._deny(base, f'no target group allows {cmd}')
            return self._deny(base, f"target '{target_name}' is not allowed for {cmd}; allowed: {', '.join(allowed)}")
        active = self.store.active_count(token)
        if active >= self.config.active_jobs_per_token:
            return self._deny(base, f'{active} of your jobs are active, the limit is '
                                    f'{self.config.active_jobs_per_token}; wait for one to end')
        if command.validate:
            remaining = BUDGET_S - (time.monotonic() - arrived)
            verdict = await run_validator(command.folder / command.validate, cmd, pack.folder, pack.validator_env,
                                          args, self.config.validator_timeout_s, remaining,
                                          self.config.validator_stderr_kb)
            if not verdict.accepted:
                return self._deny(base, verdict.reason)
        target = self.config.targets[target_name]
        request = self._request(base, command, pack, execution, overridden, target)
        job_id = new_job_id()
        request['job_id'] = job_id
        try:
            self.audit.write('requested', job=job_id, **self._log_fields(request), decision=(
                'pending' if execution == 'manual' else 'allowed'))
        except AuditError as error:
            return self._deny(base, str(error), log=False)
        if execution == 'manual':
            job = self.store.create(job_id, request, {'status': 'pending_approval', 'lines': 0})
            await self._ask_approval(job)
            return job
        job = self.store.create(job_id, request, {'status': 'running', 'lines': 0})
        self._run(job, command)
        return job

    def _request(self, base: dict[str, Any], command: Command, pack: Pack, execution: str, overridden: bool,
                 target: Target) -> dict[str, Any]:
        request = dict(base)
        request.update(
            time=now_iso(), requested_at=time.time(), target=target.name, target_def=target_snapshot(target),
            execution=execution, execution_overridden=overridden, command_hash=command_hash(command),
            pack=pack.name, pack_version=pack.version, pack_hash=pack.hash,
            group=self.config.group_of(command.name),
            timeout_s=command.timeout_s or self.config.timeout_s,
        )
        if isinstance(target, SshTarget):
            request['host_key'] = fingerprints(self.config.paths.known_hosts, target.host, target.port)
            request['ssh'] = {'host': target.host, 'port': target.port, 'user': target.user, 'jump': target.jump}
        return request

    @staticmethod
    def _log_fields(request: dict[str, Any]) -> dict[str, Any]:
        keep = ('token', 'request_key', 'cmd', 'args', 'target', 'execution', 'execution_overridden',
                'command_hash', 'pack', 'pack_version', 'pack_hash', 'host_key', 'ssh')
        return {key: request[key] for key in keep if key in request}

    def _deny(self, base: dict[str, Any], reason: str, *, hint: bool = False, log: bool = True) -> Job:
        job_id = new_job_id()
        request = dict(base, job_id=job_id, time=now_iso(), requested_at=time.time(),
                       target=base['target_sent'] or self.config.default_target, hint=hint)
        if log:
            self.audit.try_write('requested', job=job_id, token=base['token'], request_key=base['request_key'],
                                 cmd=base['cmd'], args=base['args'], target=request['target'], decision='denied',
                                 reason=reason)
        job = self.store.create(job_id, request, {'status': 'denied', 'lines': 0})
        job.finish({'status': 'denied', 'reason': reason, 'ended_at': time.time()})
        return job

    def _log_error(self, token: str, tool: str, errors: list[str], **fields: Any) -> None:
        self.audit.try_write('refused_call', token=token, tool=tool, errors=errors, **fields)

    def _run(self, job: Job, command: Command) -> None:
        script = (command.folder / command.script).read_bytes() if command.script else None
        exec_items: tuple[str, ...] = ()
        if command.exec is not None:
            args = job.request['args']
            items = []
            for item in command.exec:
                if item.startswith('{') and item.endswith('}') and item[1:-1] in args:
                    value = args[item[1:-1]]
                    items.append(('true' if value else 'false') if isinstance(value, bool) else str(value))
                else:
                    items.append(item)
            exec_items = tuple(items)
        self.audit.try_write('running', job=job.id, token=job.token, cmd=job.request['cmd'],
                             target=job.request['target'])
        self.runner.start(job, script, exec_items, arg_env(job.request['args']))

    async def _answer_run(self, job: Job, arrived: float, wait_s: int, tail: int) -> dict[str, Any]:
        if job.status == 'denied':
            decision = 'denied'
        else:
            decision = 'pending' if job.request.get('execution') == 'manual' else 'allowed'
        if decision == 'allowed':
            remaining = BUDGET_S - (time.monotonic() - arrived)
            if wait_s == 0:
                await self.wait_for(job, remaining, require_started=True)
            else:
                await self.wait_for(job, min(float(wait_s), remaining))
        answer: dict[str, Any] = {'job_id': job.id, 'decision': decision}
        answer.update(self.job_answer(job, tail))
        if job.status == 'pending_approval':
            answer['reason'] = self.approval_where()
        if job.request.get('hint'):
            answer['hint'] = HINT
        return answer

    async def wait_for(self, job: Job, seconds: float, require_started: bool = False) -> None:
        """Wait until the job ends, or `seconds` pass; with `require_started`, until it has started."""
        deadline = time.monotonic() + max(0.0, seconds)
        while job.result is None:
            if require_started and job.state.get('started') is not None:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            changed = job.changed
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(changed.wait(), remaining)

    def approval_where(self) -> str:
        """Where a waiting request went."""
        places = [name.capitalize() for name in self.config.channels] + ['the gate machine']
        where = places[0] if len(places) == 1 else ', '.join(places[:-1]) + ' or ' + places[-1]
        return f'waiting for approval on {where}'

    # ------------------------------------------------------------------ answers

    def job_answer(self, job: Job, tail: int) -> dict[str, Any]:
        """Where a job stands, in `wait_job`'s shape: a short status while it runs, its ending and last lines after."""
        now = time.time()
        status = job.status
        if status == 'pending_approval':
            return {'status': status, 'waited_s': int(now - job.request['requested_at'])}
        if status == 'running':
            started = job.state.get('run_started_at') or job.request['requested_at']
            last = job.state.get('last_output_at') or started
            answer: dict[str, Any] = {'status': status, 'elapsed_s': int(now - started), 'lines': job.lines,
                                      'last_output_s_ago': int(now - last)}
            if job.state.get('connecting'):
                answer['connecting'] = True
            if job.state.get('reconnecting'):
                answer['reconnecting'] = True
            return answer
        assert job.result is not None
        head: dict[str, Any] = {'status': status}
        for key in ('exit_code', 'signal', 'reason', 'kill_confirmed', 'duration_s'):
            if key in job.result:
                head[key] = job.result[key]
        if status in NEVER_RAN or (status == 'cancelled' and job.state.get('run_started_at') is None):
            return head
        head['lines'] = job.lines
        if tail <= 0:
            return head
        answer, _, _ = fit(head, 'tail', tail_rows(job, tail), {}, keep_last=True)
        return answer

    def get_job(self, token: str, job_id: str) -> Job:
        """A job of this token, or the same error for an unknown id and another token's job."""
        job = self.store.get(job_id, token)
        if job is None:
            raise CallError([f"no such job '{job_id}'"])
        return job

    async def wait_job(self, token: str, job_id: str, wait_s: int, tail: int) -> dict[str, Any]:
        """Block until the job ends or `wait_s` passes; never on new output."""
        job = self.get_job(token, job_id)
        await self.wait_for(job, float(wait_s))
        return self.job_answer(job, tail)

    def read_output(self, token: str, job_id: str, cursor: int | None, tail: int | None,
                    max_lines: int | None) -> dict[str, Any]:
        """A page of lines from `cursor`, or the last `tail` lines."""
        job = self.get_job(token, job_id)
        errors = []
        if cursor is not None and tail is not None:
            errors.append('cursor and tail together are refused; give one')
        if max_lines is not None and tail is not None:
            errors.append('max_lines and tail together are refused; give one')
        if errors:
            raise CallError(errors)
        if tail is not None:
            return read_tail(job, tail)
        return read_page(job, cursor or 1, max_lines or 100, whole_line=max_lines == 1 and cursor is not None)

    async def search_output(self, token: str, job_id: str, pattern: str, ignore_case: bool, max_matches: int,
                            cursor: int) -> dict[str, Any]:
        """Plain-text search through the output, off the event loop."""
        job = self.get_job(token, job_id)
        return await asyncio.to_thread(search, job, pattern, ignore_case, max_matches, cursor)

    async def cancel_job(self, token: str | None, job_id: str, by: dict[str, str]) -> dict[str, Any]:
        """Stop a running job or withdraw a waiting one, and answer with its final state."""
        job = self.store.get(job_id, token)
        if job is None:
            raise CallError([f"no such job '{job_id}'"])
        on_gate = token is None
        if job.result is not None:
            answer = self.job_answer(job, 0)
            answer.pop('lines', None)
            answer['already_ended'] = True
            return answer
        reason = 'cancelled on the gate machine' if on_gate else 'cancelled by the agent'
        if job.status == 'pending_approval':
            self._end_waiting(job, 'cancelled', 'withdrawn on the gate machine' if on_gate else
                              'withdrawn by the agent', by)
        else:
            self.audit.try_write('cancel', job=job.id, **by)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.runner.stop(job, reason, by), 28)
        answer = self.job_answer(job, 0)
        answer.pop('lines', None)
        return answer

    def list_jobs(self, token: str, statuses: list[str] | None, limit: int, since_m: int | None) -> dict[str, Any]:
        """The caller's recent jobs, newest first, one line each with their arguments."""
        now = time.time()
        rows = []
        jobs = self.store.of_token(token)
        if statuses:
            jobs = [job for job in jobs if job.status in statuses]
        if since_m is not None:
            jobs = [job for job in jobs if now - job.request['requested_at'] <= since_m * 60]
        for job in jobs[:limit]:
            request = job.request
            args = short_args(request['args']) if isinstance(request['args'], dict) else compact(request['args'])
            rows.append(f"{job.id}  {job.status}  {request['cmd']}  {request.get('target') or '-'}  "
                        f"{ago(now - request['requested_at'])}  {request['request_key']}  {args}")
        return {'jobs': '\n'.join(rows), 'more': len(jobs) > limit}

    # ------------------------------------------------------------------ approvals

    async def _ask_approval(self, job: Job) -> None:
        self.audit.try_write('sent', job=job.id, channels=list(self.config.channels) or ['gate machine'])
        minutes = self.config.expire_after_min
        self.expiry[job.id] = asyncio.get_running_loop().create_task(self._expire(job, minutes))
        if self.notify_approval is not None:
            await self.notify_approval(job)

    async def _expire(self, job: Job, minutes: int) -> None:
        await asyncio.sleep(minutes * 60)
        if job.status == 'pending_approval':
            self._end_waiting(job, 'expired', f'nobody approved or rejected it within {minutes} minutes', {})

    def _end_waiting(self, job: Job, status: str, reason: str, by: dict[str, str]) -> None:
        task = self.expiry.pop(job.id, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        job.state['approval'] = {'decision': status, 'reason': reason, 'at': now_iso(), **by}
        self.runner.finish(job, status, reason=reason)
        self._settled(job)

    def _settled(self, job: Job) -> None:
        """Edit every channel's message about a request that is no longer waiting."""
        if self.settle_approval is None:
            return
        task = asyncio.get_running_loop().create_task(self.settle_approval(job))
        self.settling.add(task)
        task.add_done_callback(self.settling.discard)

    def pending(self) -> list[Job]:
        """Every job waiting for a decision, oldest first."""
        jobs = [job for job in self.store.jobs.values() if job.status == 'pending_approval']
        return sorted(jobs, key=lambda job: job.request['requested_at'])

    def decide(self, job_id: str, approve: bool, by: dict[str, str], reason: str | None = None) -> dict[str, Any]:
        """Approve or reject a waiting job; anything but a waiting job is left as it is and its state said."""
        job = self.store.jobs.get(job_id)
        if job is None:
            return {'error': f"no such job '{job_id}'"}
        if job.status != 'pending_approval':
            decided = (job.result or {}).get('approval', {})
            return {'error': f'{job_id} is {job.status}, not waiting for approval', 'decided': decided}
        if not approve:
            text = f'rejected by {by.get("by", "a person")}' + (f': {reason}' if reason else '')
            self.audit.try_write('rejected', job=job.id, reason=reason, **by)
            self._end_waiting(job, 'rejected', text, by)
            return {'status': 'rejected'}
        self.audit.try_write('approved', job=job.id, **by)
        task = self.expiry.pop(job.id, None)
        if task is not None:
            task.cancel()
        catalog = self.catalog()
        pack = catalog.packs.get(job.request['pack'])
        command = pack.commands.get(job.request['cmd']) if pack else None
        if pack is None or command is None or pack.refused or pack.hash != job.request['pack_hash'] or \
                effective_execution(self.config, command)[0] != job.request['execution'] or \
                self.config.group_of(command.name) != job.request['group'] or \
                job.request['target'] not in self.config.targets:
            job.state['approval'] = {'decision': 'approved', 'at': now_iso(), **by}
            self.runner.finish(job, 'cancelled', reason=CHANGED_WHILE_WAITING)
            self._settled(job)
            return {'status': 'cancelled', 'reason': CHANGED_WHILE_WAITING}
        job.state['approval'] = {'decision': 'approved', 'at': now_iso(), **by}
        job.state['status'] = 'running'
        job.save_state()
        self._run(job, command)
        self._settled(job)
        return {'status': 'running'}

    def all_active(self) -> list[Job]:
        """Every running and waiting job, of every token, oldest first."""
        jobs = [job for job in self.store.jobs.values() if job.is_active]
        return sorted(jobs, key=lambda job: job.request['requested_at'])


def json_answer(answer: dict[str, Any]) -> str:
    """Compact JSON with text that is not ASCII as it is."""
    return json.dumps(answer, ensure_ascii=False, separators=(',', ':'))


__all__ = ['Gate', 'CallError', 'FINAL', 'HINT', 'json_answer']
