"""The append-only audit log, and the caps on refusals made before a token is accepted."""
import json
import os
import time
from pathlib import Path
from typing import Any, Callable


def utc_stamp(moment: float) -> str:
    """Return a time in UTC, to the second, as the log writes it.

    Args:
        moment: Seconds since the epoch.

    Returns:
        The time as `YYYY-MM-DDTHH:MM:SSZ`.
    """
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(moment))


class AuditLog:
    """The audit log: opened, appended to and closed for every entry, so a rotation that renames it just works."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        """Use an audit log file; it is opened for each entry.

        Args:
            path: The log file; it is made, private to its owner, on the first entry.
            clock: Returns the time of an entry; tests replace it.
        """
        self.path = path
        self.clock = clock

    def write(self, event: str, **fields: Any) -> None:
        """Append one entry, raising when it cannot be written: no log, no run.

        Args:
            event: The kind of entry.
            **fields: The rest of the entry, as JSON values.

        Raises:
            OSError: When the log cannot be opened or written.
        """
        entry = {'time': utc_stamp(self.clock()), 'event': event, **fields}
        data = _escape_surrogates(json.dumps(entry, ensure_ascii=False, default=str)).encode('utf-8')
        descriptor = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(descriptor, data + b'\n')
        finally:
            os.close(descriptor)

    def try_write(self, event: str, **fields: Any) -> bool:
        """Append one entry and return whether it was written.

        Args:
            event: The kind of entry.
            **fields: The rest of the entry, as JSON values.

        Returns:
            True when the entry was written, False when the log could not be.
        """
        try:
            self.write(event, **fields)
        except OSError:
            return False
        return True


def _escape_surrogates(line: str) -> str:
    """Write each lone surrogate as its JSON escape, so every line is valid UTF-8.

    Args:
        line: One JSON line, which may hold lone surrogates from undecodable text.

    Returns:
        The line with each lone surrogate as `\\uXXXX`.
    """
    return ''.join(f'\\u{ord(char):04x}' if 0xD800 <= ord(char) <= 0xDFFF else char for char in line)


class RefusalCap:
    """Logs one kind of refusal one by one up to a limit a minute, then counts the rest in one line."""

    def __init__(self, log: AuditLog, event: str, *, key: str = 'address', limit: int = 60,
                 clock: Callable[[], float] = time.monotonic) -> None:
        """Start with no refusal counted.

        Args:
            log: The audit log the refusals go to.
            event: The kind of entry; the summary line is this with `_more` added.
            key: The field the refused value is written under.
            limit: The most refusals logged one by one in a minute.
            clock: Returns the time a refusal is counted at; tests replace it.
        """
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
        """Write the summary and start over when the minute is over.

        Args:
            now: The time, from the clock.
        """
        if self.start is not None and now >= self.start + 60:
            self.flush()

    def refuse(self, value: str, **fields: Any) -> bool:
        """Count one refusal, and return whether it was logged on its own line.

        Args:
            value: What was refused, such as an address; the summary names each one.
            **fields: The rest of the entry.

        Returns:
            True when it was logged on its own line; False when only the minute's summary counts it.
        """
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
