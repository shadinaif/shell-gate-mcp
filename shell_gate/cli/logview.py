"""`shell-gate log`: the audit log for a person, filtered, followed, and summed up. It only ever reads."""
import asyncio
import calendar
import gzip
import json
import re
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

from shell_gate.escape import escape
from shell_gate.packs.schema import compact

UNITS = {'d': 86400, 'h': 3600, 'm': 60, 's': 1}
ROTATED = re.compile(r'^audit\.log\.(\d+)(\.gz)?$')


def since_seconds(text: str) -> int:
    """Return how far back `--since` reaches, from forms such as `1d`, `3h`, `30m` or `45s`.

    Args:
        text: The `--since` value.

    Returns:
        The number of seconds.

    Raises:
        ValueError: When the text is not a number followed by `d`, `h`, `m` or `s`.
    """
    match = re.fullmatch(r'(\d+)([dhms])', text)
    if not match:
        raise ValueError(f'--since takes a number and d, h, m or s, such as 1d or 30m, not {text!r}')
    return int(match.group(1)) * UNITS[match.group(2)]


def files(storage: Path) -> list[Path]:
    """Return `audit.log` and the files a rotation renamed beside it, oldest first.

    Args:
        storage: The storage folder that holds `audit.log`.

    Returns:
        The files; none when the storage folder does not exist.
    """
    rotated = []
    for path in storage.iterdir() if storage.is_dir() else []:
        match = ROTATED.match(path.name)
        if match:
            rotated.append((int(match.group(1)), path))
    found = [path for _, path in sorted(rotated, reverse=True)]
    if (storage / 'audit.log').exists():
        found.append(storage / 'audit.log')
    return found


def _lines(path: Path) -> Iterator[str]:
    """Yield the lines of a log file, compressed or not, with undecodable bytes replaced.

    Args:
        path: The log file; a `.gz` one is read through gzip.

    Yields:
        Each line, with its line ending.
    """
    if path.suffix == '.gz':
        with gzip.open(path, 'rt', encoding='utf-8', errors='replace') as handle:
            yield from handle
    else:
        with path.open(encoding='utf-8', errors='replace') as handle:
            yield from handle


def entries(storage: Path) -> Iterator[dict[str, Any]]:
    """Return every entry, oldest first, rotated files included.

    Args:
        storage: The storage folder that holds `audit.log`.

    Yields:
        Each entry that is a JSON object; other lines are skipped.
    """
    for path in files(storage):
        for line in _lines(path):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                yield entry


def _moment(entry: dict[str, Any]) -> float:
    """Return an entry's time in seconds since the epoch, or 0 when it has none that can be read.

    Args:
        entry: The log entry.

    Returns:
        The time.
    """
    try:
        return float(calendar.timegm(time.strptime(entry['time'], '%Y-%m-%dT%H:%M:%SZ')))
    except (KeyError, ValueError):
        return 0.0


def _args(args: Any) -> str:
    """Return a command's arguments as one line of JSON, escaped for the terminal.

    Args:
        args: The arguments.

    Returns:
        The line.
    """
    return escape(compact(args))


def _who(entry: dict[str, Any]) -> str:
    """Return who did what an entry records, and who ran `sudo` for them.

    Args:
        entry: The log entry.

    Returns:
        The text, such as `alice, through sudo by bob`.
    """
    text = str(entry.get('by', ''))
    if entry.get('sudo_user'):
        text += f", through sudo by {entry['sudo_user']}"
    return text


def _details(entry: dict[str, Any]) -> str:
    """Return what matters about an entry, after its time, job and event.

    Args:
        entry: The log entry.

    Returns:
        The details, which depend on the event.
    """
    event = entry.get('event')
    if event == 'requested':
        text = f"{entry.get('cmd')} {_args(entry.get('args'))}  target: {entry.get('target')}  " \
               f"execution: {entry.get('execution')}"
        return text + (' (override)' if entry.get('execution_override') else '')
    if event == 'denied':
        return f"{entry.get('cmd')} {_args(entry.get('args'))}  target: {entry.get('target')}  " \
               f"{escape(str(entry.get('reason', '')))}"
    if event == 'sent':
        return ', '.join(entry.get('channels', []))
    if event == 'answer_ignored':
        return f"{entry.get('channel')}  user {entry.get('user')} ({entry.get('reason')})"
    if event in ('approved', 'rejected'):
        text = f"{entry.get('where')}  {_who(entry)}"
        return text + (f": {escape(str(entry['reason']))}" if entry.get('reason') else '')
    if event == 'ended':
        text = str(entry.get('status'))
        if entry.get('exit_code') is not None:
            text += f"  exit {entry['exit_code']}"
        if entry.get('reason'):
            text += f"  {escape(str(entry['reason']))}"
        return text
    if event == 'refused_call':
        return f"{entry.get('tool')}  {escape('; '.join(entry.get('errors', [])))}"
    rest = {key: value for key, value in entry.items() if key not in ('time', 'event', 'job')}
    return '  '.join(f'{key}={escape(value if isinstance(value, str) else compact(value))}'
                     for key, value in rest.items() if value is not None)


def readable(entry: dict[str, Any]) -> str:
    """Return one entry as one readable line: time, job, event and what matters about it.

    Args:
        entry: The log entry.

    Returns:
        The line.
    """
    stamp = str(entry.get('time', '')).replace('T', ' ').rstrip('Z')
    parts = [stamp, str(entry.get('job') or '-'), str(entry.get('event'))]
    details = _details(entry)
    if details:
        parts.append(details)
    return '  '.join(parts)


def selected(items: Iterable[dict[str, Any]], *, job: str | None = None, denied: bool = False,
             since: int | None = None, now: float | None = None) -> list[dict[str, Any]]:
    """Return the entries of one job, the refusals only, or those of a recent period.

    Args:
        items: The entries, oldest first.
        job: Keep only the entries of this job; None keeps every job.
        denied: Keep only denials and refused calls.
        since: Keep only the entries of the last this many seconds; None keeps every one.
        now: The time `since` counts back from; None uses the time now.

    Returns:
        The entries kept, in their order.
    """
    start = (now if now is not None else time.time()) - since if since is not None else None
    found = []
    for entry in items:
        if job is not None and entry.get('job') != job:
            continue
        if denied and entry.get('event') not in ('denied', 'refused_call'):
            continue
        if start is not None and _moment(entry) < start:
            continue
        found.append(entry)
    return found


async def follow(storage: Path, say: Callable[[str], Any], *, stop: asyncio.Event, poll_s: float = 0.5) -> None:
    """Print new entries as they are written, carrying on through a rotation that renames the file.

    Args:
        storage: The storage folder that holds `audit.log`.
        say: Prints one readable line.
        stop: Ends the following once set.
        poll_s: Seconds between two looks at the file.
    """
    path = storage / 'audit.log'
    position = path.stat().st_size if path.exists() else 0
    inode = path.stat().st_ino if path.exists() else None
    buffer = ''
    while not stop.is_set():
        if path.exists():
            info = path.stat()
            if info.st_ino != inode:
                inode, position, buffer = info.st_ino, 0, ''
            if info.st_size > position:
                with path.open(encoding='utf-8', errors='replace') as handle:
                    handle.seek(position)
                    buffer += handle.read()
                    position = handle.tell()
                *complete, buffer = buffer.split('\n')
                for line in complete:
                    try:
                        say(readable(json.loads(line)))
                    except ValueError:
                        continue
        try:
            await asyncio.wait_for(stop.wait(), poll_s)
        except asyncio.TimeoutError:
            pass


def _mb(size: float) -> str:
    """Return a size in MB, to one decimal, with `.0` left out.

    Args:
        size: The size in bytes.

    Returns:
        The size, such as `2.5 MB`.
    """
    text = f'{size / 1048576:.1f}'
    return (text[:-2] if text.endswith('.0') else text) + ' MB'


def _row(label: str, count: int, details: list[str]) -> list[str]:
    """Return the lines of one row of the summary: its label and count, then one detail on each line.

    Args:
        label: What the row counts.
        count: How many there were.
        details: What is behind the count, one item each.

    Returns:
        The lines.
    """
    lines = [f'{label:<25}{count:>5}   {details[0] if details else ""}']
    lines += [f'{"":<33}{detail}' for detail in details[1:]]
    return lines


def _grouped(items: list[dict[str, Any]], key: str, text: Callable[[dict[str, Any]], str]) -> list[str]:
    """Return a detail for each value of a field, most common first, with its count and commonest reason.

    Args:
        items: The entries to group.
        key: The field to group them by.
        text: Returns the reason an entry shows.

    Returns:
        The details, one for each value.
    """
    counts = Counter(str(item.get(key)) for item in items)
    details = []
    for name, count in counts.most_common():
        reasons = Counter(text(item) for item in items if str(item.get(key)) == name)
        details.append(f'{name} {count} ({reasons.most_common(1)[0][0]})')
    return details


def summary(items: Iterable[dict[str, Any]]) -> list[str]:
    """Count the events that deserve a look, with the commands, reasons, addresses and tokens behind each count.

    Args:
        items: The entries to count.

    Returns:
        The lines of the summary, or one line saying there is nothing to look at.
    """
    by_event: dict[str, list[dict[str, Any]]] = {}
    for entry in items:
        by_event.setdefault(str(entry.get('event')), []).append(entry)
    ended = by_event.get('ended', [])
    rows: list[str] = []
    denied = by_event.get('denied', [])
    if denied:
        rows += _row('Denied requests', len(denied), _grouped(denied, 'cmd', lambda item: str(item.get('reason'))))
    refused = by_event.get('refused_call', [])
    if refused:
        def first(item: dict[str, Any]) -> str:
            """Return a refused call's first error, without the tool name it starts with.

            Args:
                item: The `refused_call` entry.

            Returns:
                The error.
            """
            error = str((item.get('errors') or [''])[0])
            return error.removeprefix(f"{item.get('tool')} ")
        rows += _row('Refused calls', len(refused), _grouped(refused, 'tool', first))
    for status, label in (('rejected', 'Rejected by a person'), ('expired', 'Expired, nobody decided')):
        count = sum(1 for item in ended if item.get('status') == status)
        if count:
            rows += _row(label, count, [])
    ignored = by_event.get('answer_ignored', [])
    more = sum(int(item.get('count', 0)) for item in by_event.get('answer_ignored_more', []))
    if ignored or more:
        common = Counter(f"{item.get('channel')} user {item.get('user')} ({item.get('reason')})"
                         for item in ignored).most_common()
        rows += _row('Ignored approval answers', len(ignored) + more, [text for text, _ in common])
    refused_connections = by_event.get('connection_refused', [])
    more = sum(int(item.get('count', 0)) for item in by_event.get('connection_refused_more', []))
    if refused_connections or more:
        common = Counter(f"from {item.get('address')} ({item.get('reason')})"
                         for item in refused_connections).most_common()
        rows += _row('Refused connections', len(refused_connections) + more, [text for text, _ in common])
    dropped = by_event.get('dropped', [])
    if dropped:
        per: Counter[str] = Counter()
        for item in dropped:
            per[str(item.get('channel'))] += int(item.get('count', 0))
        rows += _row('Dropped channel messages', sum(per.values()),
                     [f'{name} {count} (from outside the configured chat)' for name, count in per.most_common()])
    oversized = by_event.get('oversized', [])
    if oversized:
        details = []
        for token, count in Counter(str(item.get('token')) for item in oversized).most_common():
            mine = [item for item in oversized if str(item.get('token')) == token]
            largest = max(int(item.get('size', 0)) for item in mine)
            limit = int(mine[0].get('limit', 0))
            details.append(f'{token} {count} (largest {_mb(largest)}, limit {_mb(limit)})')
        rows += _row('Oversized requests', len(oversized), details)
    repeats, conflicts = by_event.get('repeat', []), by_event.get('key_conflict', [])
    if repeats or conflicts:
        tokens = sorted({str(item.get('token')) for item in repeats + conflicts})
        details = [f'{token} {sum(1 for item in repeats if item.get("token") == token)} repeated, '
                   f'{sum(1 for item in conflicts if item.get("token") == token)} used for a different call'
                   for token in tokens]
        rows += _row('Request keys', len(repeats) + len(conflicts), details)
    troubled = sum(1 for item in ended if item.get('status') in ('timed_out', 'lost'))
    if troubled:
        rows += _row('Timed out or lost jobs', troubled, [])
    warnings = by_event.get('warning', [])
    if warnings:
        counts = Counter(str(item.get('text', '')).split(':', maxsplit=1)[0] for item in warnings)
        rows += _row('Warnings', len(warnings), [f'{text} ({count} times)' for text, count in counts.most_common()])
    return rows or ['Nothing that deserves attention.']
