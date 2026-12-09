"""Jobs on the gate machine: their folders, states, output lines, and the request keys that name them."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from shell_gate.names import JOB_ID

ACTIVE = ('pending_approval', 'running')
FINAL = ('succeeded', 'failed', 'cancelled', 'timed_out', 'lost', 'denied', 'rejected', 'expired')
STATES = ACTIVE + FINAL


def _write_json(path: Path, data: Any) -> None:
    """Write a small JSON file whole, through a temporary file and a rename, so no reader sees half of it."""
    tmp = path.with_name(path.name + '.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, ensure_ascii=True, separators=(',', ':'))
    os.replace(tmp, path)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding='utf-8'))


@dataclass
class Job:
    """One job: the request as it was made, where it stands now, and its output lines."""

    folder: Path
    request: dict[str, Any]
    state: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] | None = None
    line_offsets: list[int] = field(default_factory=list)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    ended: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def id(self) -> str:
        """The job id."""
        return str(self.request['job_id'])

    @property
    def token(self) -> str:
        """The name of the token that asked."""
        return str(self.request['token'])

    @property
    def status(self) -> str:
        """The job's state."""
        if self.result is not None:
            return str(self.result['status'])
        return str(self.state.get('status', 'running'))

    @property
    def is_active(self) -> bool:
        """Whether the job runs or waits for approval."""
        return self.status in ACTIVE

    @property
    def lines(self) -> int:
        """How many output lines the job has."""
        return len(self.line_offsets)

    def save_state(self) -> None:
        """Keep where the job stands on disk, so a restarted server knows it too."""
        _write_json(self.folder / 'state.json', self.state)
        self.notify()

    def notify(self) -> None:
        """Wake everyone waiting for a change to this job."""
        self.changed.set()
        self.changed = asyncio.Event()

    def append_lines(self, lines: list[tuple[str, str]]) -> None:
        """Add output lines, numbered from 1, each with its stream."""
        if not lines:
            return
        path = self.folder / 'output.jsonl'
        with path.open('ab') as handle:
            position = handle.tell()
            for stream, text in lines:
                number = len(self.line_offsets) + 1
                record = json.dumps({'n': number, 's': stream, 't': text}, ensure_ascii=False,
                                    separators=(',', ':')).encode('utf-8', 'surrogateescape') + b'\n'
                handle.write(record)
                self.line_offsets.append(position)
                position += len(record)
        self.state['lines'] = len(self.line_offsets)
        self.state['last_output_at'] = time.time()

    def read_lines(self, first: int, count: int) -> list[tuple[int, str, str]]:
        """Lines `first` to `first + count - 1`, numbered from 1, as (number, stream, text)."""
        if count <= 0 or first > len(self.line_offsets):
            return []
        result = []
        with (self.folder / 'output.jsonl').open('rb') as handle:
            handle.seek(self.line_offsets[first - 1])
            for number in range(first, min(first + count, len(self.line_offsets) + 1)):
                record = json.loads(handle.readline())
                result.append((number, record['s'], record['t']))
        return result

    def finish(self, result: dict[str, Any]) -> bool:
        """Record the job's final state once; a second ending is ignored. Return whether this one counted."""
        if self.result is not None:
            return False
        self.result = result
        _write_json(self.folder / 'result.json', result)
        self.state['status'] = result['status']
        _write_json(self.folder / 'state.json', self.state)
        self.ended.set()
        self.notify()
        return True


class JobStore:
    """Every job folder the gate machine keeps, and the request keys their jobs hold."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.jobs: dict[str, Job] = {}

    def load(self) -> None:
        """Read every kept job folder, so a restarted server knows every job and every key in use."""
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        for folder in sorted(self.root.iterdir()):
            if not JOB_ID.match(folder.name) or not (folder / 'request.json').is_file():
                continue
            request = _read_json(folder / 'request.json')
            state = _read_json(folder / 'state.json') if (folder / 'state.json').is_file() else {}
            result = _read_json(folder / 'result.json') if (folder / 'result.json').is_file() else None
            job = Job(folder, request, state, result)
            self._index_output(job)
            if result is not None:
                job.ended.set()
            self.jobs[job.id] = job

    @staticmethod
    def _index_output(job: Job) -> None:
        path = job.folder / 'output.jsonl'
        if not path.exists():
            return
        keep = job.state.get('lines')
        offsets: list[int] = []
        with path.open('rb') as handle:
            position = 0
            for record in handle:
                if keep is not None and len(offsets) >= keep:
                    break
                offsets.append(position)
                position += len(record)
        if keep is not None and position < path.stat().st_size:
            with path.open('r+b') as handle:
                handle.truncate(position)
        job.line_offsets = offsets

    def create(self, job_id: str, request: dict[str, Any], state: dict[str, Any]) -> Job:
        """Make a new job's folder, readable only by the server's user, with its request and its state."""
        folder = self.root / job_id
        folder.mkdir(mode=0o700)
        _write_json(folder / 'request.json', request)
        job = Job(folder, request, dict(state))
        _write_json(folder / 'state.json', job.state)
        self.jobs[job_id] = job
        return job

    def get(self, job_id: str, token: str | None) -> Job | None:
        """A job by id, only for the token name that owns it; None for an unknown id and another token's job."""
        job = self.jobs.get(job_id)
        if job is None or (token is not None and job.token != token):
            return None
        return job

    def active_count(self, token: str) -> int:
        """How many of a token's jobs run or wait for approval."""
        return sum(1 for job in self.jobs.values() if job.token == token and job.is_active)

    def of_token(self, token: str) -> list[Job]:
        """A token's jobs, newest first."""
        found = [job for job in self.jobs.values() if job.token == token]
        return sorted(found, key=lambda job: job.request['requested_at'], reverse=True)

    def remove_finished(self, older_than_s: float) -> int:
        """Remove the folders of finished jobs that ended longer ago than given; never an active job."""
        cutoff = time.time() - older_than_s
        removed = 0
        for job in list(self.jobs.values()):
            if job.result is None or job.result.get('ended_at', time.time()) > cutoff:
                continue
            shutil.rmtree(job.folder, ignore_errors=True)
            del self.jobs[job.id]
            removed += 1
        return removed
