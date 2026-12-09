"""`shell-gate log`: the audit log for a person, rotated files included; it only ever reads."""
from __future__ import annotations

import gzip
import json
import os
import re
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from shell_gate.escape import escape

ROTATED = re.compile(r'audit\.log(?:\.(\d+)|-(\d{8,14}))(\.gz)?\Z')


def since(text: str) -> datetime:
    """A period such as `30m`, `12h` or `7d`, as the time it starts."""
    units = {'m': 'minutes', 'h': 'hours', 'd': 'days'}
    if not text or text[-1] not in units or not text[:-1].isdigit():
        raise ValueError(f'--since takes a number and m, h or d, such as 1d, not {text!r}')
    return datetime.now(UTC) - timedelta(**{units[text[-1]]: int(text[:-1])})


def files(path: Path) -> list[Path]:
    """The rotated files next to `audit.log`, oldest first, then `audit.log` itself."""
    dated: list[tuple[str, Path]] = []
    numbered: list[tuple[int, Path]] = []
    for item in path.parent.iterdir() if path.parent.is_dir() else []:
        match = ROTATED.match(item.name)
        if match and match.group(1):
            numbered.append((int(match.group(1)), item))
        elif match:
            dated.append((match.group(2), item))
    ordered = [item for _, item in sorted(dated)] + [item for _, item in sorted(numbered, reverse=True)]
    return ordered + ([path] if path.exists() else [])


def _lines(path: Path) -> Iterator[str]:
    opener = gzip.open if path.suffix == '.gz' else open
    with opener(path, 'rt', encoding='utf-8', errors='replace') as handle:
        yield from handle


def entries(path: Path, start: datetime | None = None) -> Iterator[dict[str, Any]]:
    """Every entry, from the oldest rotated file to `audit.log`, from `start` on when given."""
    for item in files(path):
        for row in _lines(item):
            entry = _parse(row)
            if entry is not None and (start is None or _time(entry) >= start):
                yield entry


def _parse(row: str) -> dict[str, Any] | None:
    try:
        entry = json.loads(row)
    except ValueError:
        return None
    return entry if isinstance(entry, dict) and 'time' in entry and 'event' in entry else None


def _time(entry: dict[str, Any]) -> datetime:
    return datetime.strptime(entry['time'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=UTC)


def for_person(value: Any) -> str:
    """A logged value for a person: text escaped, so it can never make the terminal show something it is not."""
    if isinstance(value, str):
        return escape(value)
    if isinstance(value, dict):
        return '{' + ', '.join(f'{escape(str(k))}: {for_person(v)}' for k, v in value.items()) + '}'
    if isinstance(value, list):
        return '[' + ', '.join(for_person(v) for v in value) + ']'
    return json.dumps(value)


def readable(entry: dict[str, Any]) -> str:
    """One entry as one readable line."""
    rest = {k: v for k, v in entry.items() if k not in ('time', 'event', 'job')}
    details = '  '.join(f'{k}: {for_person(v)}' for k, v in rest.items())
    return f"{entry['time'][11:19]}  {escape(str(entry.get('job', '-'))):14}  {escape(str(entry['event'])):<12}  " \
           f'{details}'.rstrip()


def selected(entry: dict[str, Any], job: str | None, denied: bool) -> bool:
    """Whether an entry passes the filters."""
    if job and entry.get('job') != job:
        return False
    return not denied or entry.get('decision') == 'denied' or entry.get('event') == 'refused_call'


def follow(path: Path, show: Callable[[str], None], keep_going: Callable[[], bool] = lambda: True,
           pause_s: float = 0.5) -> None:
    """Show new entries as they are appended, carrying on into a fresh `audit.log` after a rotation."""
    handle = None
    inode = None
    existed = path.exists()
    while keep_going():
        if handle is None and path.exists():
            handle = path.open(encoding='utf-8', errors='replace')
            inode = os.fstat(handle.fileno()).st_ino
            if existed:
                handle.seek(0, os.SEEK_END)
        if handle is not None:
            for row in handle.readlines():
                entry = _parse(row)
                if entry is not None:
                    show(readable(entry))
            if path.exists() and path.stat().st_ino != inode:
                handle.close()
                handle = path.open(encoding='utf-8', errors='replace')
                inode = os.fstat(handle.fileno()).st_ino
        time.sleep(pause_s)
    if handle is not None:
        handle.close()


class Tally:
    """Counts of one kind of event, by what lies behind them."""

    def __init__(self) -> None:
        self.total = 0
        self.by: Counter[str] = Counter()
        self.why: dict[str, Counter[str]] = defaultdict(Counter)

    def add(self, key: str, reason: str = '', count: int = 1) -> None:
        """Count one or more events behind a key, with their reason."""
        self.total += count
        self.by[key] += count
        if reason:
            self.why[key][reason] += count


def summary(found: Iterator[dict[str, Any]]) -> list[str]:
    """What deserves attention over a period: each count with the commands, reasons and addresses behind it."""
    tallies = {label: Tally() for label in (
        'Denied requests', 'Refused calls', 'Rejected by a person', 'Expired, nobody decided',
        'Ignored approval answers', 'Refused connections', 'Dropped channel messages', 'Oversized requests',
        'Request keys', 'Timed out or lost jobs', 'Warnings')}
    largest: dict[str, int] = {}
    for entry in found:
        event = entry['event']
        if event == 'requested' and entry.get('decision') == 'denied':
            tallies['Denied requests'].add(str(entry.get('cmd')), str(entry.get('reason', ''))[:80])
        elif event == 'refused_call':
            errors = entry.get('errors') or ['']
            if entry.get('key_conflict'):
                tallies['Request keys'].add(str(entry.get('token')), 'used for a different call')
            tallies['Refused calls'].add(str(entry.get('tool')), str(errors[0])[:80])
        elif event == 'repeat':
            tallies['Request keys'].add(str(entry.get('token')), 'repeated')
        elif event == 'ended' and entry.get('status') == 'rejected':
            tallies['Rejected by a person'].add('-')
        elif event == 'ended' and entry.get('status') == 'expired':
            tallies['Expired, nobody decided'].add('-')
        elif event == 'ended' and entry.get('status') in ('timed_out', 'lost'):
            tallies['Timed out or lost jobs'].add(str(entry.get('cmd')), str(entry.get('status')))
        elif event == 'ignored_answer':
            who = f"{entry.get('channel')} user {entry.get('user')}"
            tallies['Ignored approval answers'].add(who, str(entry.get('reason', '')))
        elif event == 'ignored_answer_more':
            count = int(entry.get('count', 0))
            tallies['Ignored approval answers'].add(str(entry.get('channel')), 'past the cap', count)
        elif event == 'refused' and entry.get('kind') == 'not_in_allow_from':
            tallies['Refused connections'].add(f"from {entry.get('address')}", 'not in allow_from')
        elif event == 'refused_more' and entry.get('kind') == 'not_in_allow_from':
            for address, count in (entry.get('addresses') or {}).items():
                tallies['Refused connections'].add(f'from {address}', 'not in allow_from', int(count))
        elif event == 'dropped_messages':
            tallies['Dropped channel messages'].add(str(entry.get('channel')), 'from outside the configured chat',
                                                    int(entry.get('count', 0)))
        elif event == 'oversized':
            token = str(entry.get('token'))
            tallies['Oversized requests'].add(token)
            largest[token] = max(largest.get(token, 0), int(entry.get('size', 0)))
        elif event == 'warning':
            tallies['Warnings'].add(str(entry.get('message', ''))[:90])
    rows = []
    for label, tally in tallies.items():
        details = []
        for key, count in tally.by.most_common(5):
            if label == 'Oversized requests':
                details.append(f'{key} {count} (largest {largest[key]:,} bytes)')
            elif label == 'Warnings':
                details.append(f'{key} ({count} times)')
            elif label in ('Rejected by a person', 'Expired, nobody decided'):
                continue
            else:
                reasons = ', '.join(f'{r} {n}' if label == 'Request keys' else r
                                    for r, n in tally.why[key].most_common(2))
                details.append(f'{key} {count}' + (f' ({reasons})' if reasons else ''))
        first = details[0] if details else ''
        rows.append(f'{label:<26}{tally.total:>4}   {escape(first)}'.rstrip())
        rows.extend(f'{"":<33}{escape(more)}' for more in details[1:])
    return rows
