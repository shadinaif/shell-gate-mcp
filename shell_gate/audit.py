"""The append-only audit log, and the caps on refusals made before a token is accepted."""
import json
import os
import time
from pathlib import Path
from typing import Any, Callable


def utc_stamp(moment: float) -> str:
    """Return a time in UTC, to the second, as the log writes it."""
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(moment))


class AuditLog:
    """The audit log: opened, appended to and closed for every entry, so a rotation that renames it just works."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self.clock = clock

    def write(self, event: str, **fields: Any) -> None:
        """Append one entry, raising when it cannot be written: no log, no run."""
        entry = {'time': utc_stamp(self.clock()), 'event': event, **fields}
        data = _escape_surrogates(json.dumps(entry, ensure_ascii=False, default=str)).encode('utf-8')
        descriptor = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(descriptor, data + b'\n')
        finally:
            os.close(descriptor)

    def try_write(self, event: str, **fields: Any) -> bool:
        """Append one entry and return whether it was written."""
        try:
            self.write(event, **fields)
        except OSError:
            return False
        return True


def _escape_surrogates(line: str) -> str:
    """Write each lone surrogate as its JSON escape, so every line is valid UTF-8."""
    return ''.join(f'\\u{ord(char):04x}' if 0xD800 <= ord(char) <= 0xDFFF else char for char in line)


class RefusalCap:
    """Logs one kind of refusal one by one up to a limit a minute, then counts the rest in one line."""

    def __init__(self, log: AuditLog, event: str, *, key: str = 'address', limit: int = 60,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.log = log
        self.event = event
        self.key = key
        self.limit = limit
        self.clock = clock
        self.start: float | None = None
        self.logged = 0
        self.extra = 0
        self.sources: set[str] = set()
        self.extra_fields: dict[str, Any] = {}

    def _roll(self, now: float) -> None:
        if self.start is not None and now >= self.start + 60:
            self.flush()

    def refuse(self, value: str, **fields: Any) -> bool:
        """Count one refusal, and return whether it was logged on its own line."""
        now = self.clock()
        self._roll(now)
        if self.start is None:
            self.start = now
        if self.logged < self.limit:
            self.logged += 1
            self.log.try_write(self.event, **{self.key: value}, **fields)
            return True
        self.extra += 1
        self.sources.add(value)
        self.extra_fields = {name: fields[name] for name in ('channel',) if name in fields}
        return False

    def flush(self) -> None:
        """When the minute is over, write how many more there were and from where, and start over."""
        if self.start is None or self.clock() < self.start + 60:
            return
        if self.extra:
            self.log.try_write(f'{self.event}_more', count=self.extra, **{'from': sorted(self.sources)},
                               **self.extra_fields)
        self.start = None
        self.logged = 0
        self.extra = 0
        self.sources = set()
