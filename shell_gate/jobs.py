"""The job folders on the gate machine: the request, the state, every output line and the result."""
import dataclasses
import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ACTIVE = ('running', 'pending_approval')
FINAL = ('rejected', 'expired', 'denied', 'succeeded', 'failed', 'cancelled', 'timed_out', 'lost')
STATES = ('pending_approval', 'rejected', 'expired', 'denied', 'running', 'succeeded', 'failed', 'cancelled',
          'timed_out', 'lost')


@dataclass
class JobState:  # pylint: disable=too-many-instance-attributes
    """Everything the layer keeps about a job between calls and across restarts."""

    id: str
    token: str
    request_key: str
    cmd: str
    args: Any
    target: str | None
    target_name: str
    requested: float
    status: str = 'running'
    decision: str = 'allowed'
    reason: str = ''
    exit_code: int | None = None
    signal: str | None = None
    kill_confirmed: bool | None = None
    started: float | None = None
    ended: float | None = None
    lines: int = 0
    offset: int = 0
    last_output: float | None = None
    timeout_s: int = 600
    execution: str = 'auto'
    execution_override: bool = False
    pack: str = ''
    pack_version: str = ''
    pack_hash: str = ''
    group: str | None = None
    keeper: list[Any] | None = None
    group_leader: list[Any] | None = None
    boot: str | None = None
    stopping: str | None = None
    connecting: bool = False
    reconnecting: bool = False
    left_on_target: bool = False
    approvable: bool = True
    approval: dict[str, Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def _write_json(path: Path, data: Any) -> None:
    """Write a JSON file readable only by its owner, replacing it in one step.

    Args:
        path: The file to write.
        data: The value to write.
    """
    temporary = path.with_name(f'.{path.name}.tmp')
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, ensure_ascii=False)
    os.replace(temporary, path)


class Job:
    """One job's folder: `request.json`, `state.json`, `output.jsonl` and `result.json`."""

    def __init__(self, folder: Path, state: JobState) -> None:
        """Take a job folder and index its output lines.

        Args:
            folder: The job's folder.
            state: The job's state, as kept in `state.json`.
        """
        self.folder = folder
        self.state = state
        self.offsets: list[int] = []
        self._index()

    @property
    def output(self) -> Path:
        """Return the job's output file."""
        return self.folder / 'output.jsonl'

    def _index(self) -> None:
        """Index the output's lines, dropping any written after the last saved state, as before a crash."""
        self.offsets = []
        if not self.output.exists():
            self.state.lines = 0
            return
        position = 0
        with self.output.open('rb') as handle:
            for line in handle:
                if len(self.offsets) == self.state.lines:
                    break
                self.offsets.append(position)
                position += len(line)
        if self.output.stat().st_size != position:
            with self.output.open('r+b') as handle:
                handle.truncate(position)
        self.state.lines = len(self.offsets)

    @property
    def lines(self) -> int:
        """Return how many output lines the job has."""
        return self.state.lines

    def save(self) -> None:
        """Write the state to disk."""
        _write_json(self.folder / 'state.json', dataclasses.asdict(self.state))

    def append_lines(self, lines: list[tuple[str, str]]) -> None:
        """Add output lines, numbered on from the last one.

        Args:
            lines: The new lines, each as its stream (`o` or `e`) and its text.
        """
        if not lines:
            return
        position = self.output.stat().st_size if self.output.exists() else 0
        rows = []
        for stream, text in lines:
            number = self.state.lines + 1
            row = (json.dumps({'n': number, 's': stream, 't': text}, ensure_ascii=False) + '\n').encode()
            self.offsets.append(position)
            position += len(row)
            rows.append(row)
            self.state.lines = number
        descriptor = os.open(self.output, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(descriptor, b''.join(rows))
        finally:
            os.close(descriptor)
        self.save()

    def read_lines(self, start: int, count: int) -> list[tuple[str, str]]:
        """Return up to `count` lines from line `start`, numbered from 1.

        Args:
            start: The first line to return, counted from 1.
            count: The most lines to return.

        Returns:
            The lines, each as its stream and its text; none past the last line.
        """
        if count <= 0 or start > self.state.lines or start < 1:
            return []
        found = []
        with self.output.open('rb') as handle:
            handle.seek(self.offsets[start - 1])
            for _ in range(min(count, self.state.lines - start + 1)):
                row = json.loads(handle.readline())
                found.append((row['s'], row['t']))
        return found

    def finish(self, status: str, *, ended: float, exit_code: int | None = None, signal: str | None = None,
               kill_confirmed: bool | None = None, reason: str = '') -> None:
        """Set a final state and write `result.json`, which repeats any approval decision.

        Args:
            status: The final status, one of the final job states.
            ended: When the job ended, in seconds since the epoch.
            exit_code: The command's exit code, when it exited.
            signal: The signal that ended the command, when one did.
            kill_confirmed: Whether the command is known to be gone after a kill; None when nothing was killed.
            reason: Why the job ended this way; an empty reason keeps the one already set.
        """
        state = self.state
        state.status, state.ended, state.exit_code = status, ended, exit_code
        state.signal, state.kill_confirmed = signal, kill_confirmed
        if reason:
            state.reason = reason
        state.connecting = state.reconnecting = False
        self.save()
        result = {'status': status, 'exit_code': exit_code, 'signal': signal, 'kill_confirmed': kill_confirmed,
                  'duration_s': round(ended - state.started) if state.started is not None else None,
                  'reason': state.reason, 'approval': state.approval}
        _write_json(self.folder / 'result.json', result)


class JobStore:
    """Every job folder kept, read once at start and kept in memory."""

    def __init__(self, folder: Path) -> None:
        """Read every job folder kept, making the folder first if it is missing.

        Args:
            folder: The folder the job folders sit in.
        """
        self.folder = folder
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.jobs: dict[str, Job] = {}
        known = {item.name for item in dataclasses.fields(JobState)}
        for path in sorted(folder.iterdir()):
            state_file = path / 'state.json'
            if not state_file.is_file():
                continue
            data = json.loads(state_file.read_text(encoding='utf-8'))
            state = JobState(**{key: value for key, value in data.items() if key in known})
            self.jobs[state.id] = Job(path, state)

    def create(self, state: JobState, *, request: Any) -> Job:
        """Make a job's folder with its request and state.

        Args:
            state: The new job's state, whose ID names its folder.
            request: The call as it came, kept in `request.json`.

        Returns:
            The new job.
        """
        path = self.folder / state.id
        path.mkdir(mode=0o700)
        _write_json(path / 'request.json', request)
        job = Job(path, state)
        job.save()
        self.jobs[state.id] = job
        return job

    def get(self, job_id: str) -> Job | None:
        """Return a job by its id.

        Args:
            job_id: The job's ID.

        Returns:
            The job, or None when there is no such job.
        """
        return self.jobs.get(job_id)

    def load_all(self) -> list[Job]:
        """Return every job kept.

        Returns:
            The jobs.
        """
        return list(self.jobs.values())

    def of_token(self, token: str) -> list[Job]:
        """Return a token name's jobs, newest first.

        Args:
            token: The token name.

        Returns:
            The jobs, newest first.
        """
        return sorted((job for job in self.jobs.values() if job.state.token == token),
                      key=lambda job: job.state.requested, reverse=True)

    def active_count(self, token: str) -> int:
        """Return how many of a token name's jobs run or wait for approval.

        Args:
            token: The token name.

        Returns:
            How many.
        """
        return sum(1 for job in self.jobs.values() if job.state.token == token and job.state.status in ACTIVE)

    def by_key(self, token: str, key: str) -> Job | None:
        """Return the job a token name's request key holds.

        Args:
            token: The token name.
            key: The request key.

        Returns:
            The job, or None when the key holds none.
        """
        for job in self.jobs.values():
            if job.state.token == token and job.state.request_key == key:
                return job
        return None

    def remove_finished(self, days: int, now: float) -> int:
        """Remove the folders of jobs that ended more than `days` ago, and return how many.

        Args:
            days: How many days a finished job is kept.
            now: The time now, in seconds since the epoch.

        Returns:
            How many job folders were removed.
        """
        removed = 0
        for job in list(self.jobs.values()):
            state = job.state
            ended = state.ended if state.ended is not None else state.requested
            if state.status in FINAL and ended < now - days * 86400:
                shutil.rmtree(job.folder, ignore_errors=True)
                del self.jobs[state.id]
                removed += 1
        return removed
