"""The append-only audit log, and the caps on refusals logged before a token is accepted."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

CAP_PER_MINUTE = 60


class AuditError(Exception):
    """An entry that could not be written; whatever asked for it must not go ahead."""


def now_iso() -> str:
    """The current time in UTC, to the second, as the log writes it."""
    return datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def _escape_surrogates(text: str) -> str:
    return ''.join(f'\\u{ord(c):04x}' if '\ud800' <= c <= '\udfff' else c for c in text)


def encode_entry(entry: dict[str, Any]) -> str:
    """
    One JSON Lines entry, always valid UTF-8.

    Text that is not ASCII is written as it is; a lone surrogate, which UTF-8 cannot write, appears only inside a
    JSON string, so it is written as its JSON escape there.
    """
    return _escape_surrogates(json.dumps(entry, ensure_ascii=False, separators=(', ', ': ')))


def console(message: str) -> None:
    """Say something on the server's console."""
    print(message, file=sys.stderr, flush=True)


class AuditLog:
    """Opens `audit.log`, appends one entry and closes it for every event, so a rotation by rename just works."""

    def __init__(self, path: Path, actor: dict[str, str] | None = None) -> None:
        self.path = path
        self.actor = actor or {}
        self._lock = threading.Lock()

    def write(self, event: str, **fields: Any) -> None:
        """Append one event; raise `AuditError` when it cannot be written."""
        entry: dict[str, Any] = {'time': now_iso(), 'event': event}
        entry.update(self.actor)
        entry.update({key: value for key, value in fields.items() if value is not None})
        line = encode_entry(entry) + '\n'
        with self._lock:
            try:
                fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                try:
                    os.write(fd, line.encode('utf-8'))
                finally:
                    os.close(fd)
            except OSError as error:
                console(f'audit log {self.path} cannot be written: {error.strerror}')
                raise AuditError(f'the audit log cannot be written: {error.strerror}') from error

    def try_write(self, event: str, **fields: Any) -> bool:
        """Append one event where a failure must not stop anything else; say so on the console instead."""
        try:
            self.write(event, **fields)
        except AuditError:
            return False
        return True


@dataclass
class _Window:
    start: float
    logged: int = 0
    extra: int = 0
    addresses: Counter[str] = field(default_factory=Counter)


class RefusalCap:
    """Logs refusals of one kind one by one up to 60 a minute, then one line a minute saying how many more."""

    def __init__(self, log: AuditLog, clock: Callable[[], float] = time.monotonic, event: str = 'refused') -> None:
        self.log = log
        self.clock = clock
        self.event = event
        self.windows: dict[str, _Window] = {}
        self._lock = threading.Lock()

    def refuse(self, kind: str, address: str, **fields: Any) -> bool:
        """Record one refusal of a kind, such as `not_in_allow_from`, `origin` or `bad_token`."""
        with self._lock:
            now = self.clock()
            self._flush_locked(now)
            window = self.windows.setdefault(kind, _Window(now))
            if window.logged < CAP_PER_MINUTE:
                window.logged += 1
                log_it = True
            else:
                window.extra += 1
                window.addresses[address] += 1
                log_it = False
        if log_it:
            self.log.try_write(self.event, kind=kind, address=address, **fields)
        return log_it

    def flush(self) -> None:
        """Close every window older than a minute, writing its summary line when refusals went past the cap."""
        with self._lock:
            self._flush_locked(self.clock())

    def _flush_locked(self, now: float) -> None:
        for kind, window in list(self.windows.items()):
            if now - window.start < 60:
                continue
            del self.windows[kind]
            if window.extra:
                self.log.try_write(
                    f'{self.event}_more', kind=kind, count=window.extra,
                    addresses=dict(window.addresses.most_common(20)),
                )
