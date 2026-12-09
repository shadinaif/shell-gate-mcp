"""Output lines in answers: one numbered block of text, never more than 32 KB per answer."""
from __future__ import annotations

import json
import time
from typing import Any

from shell_gate.jobs import Job

MAX_ANSWER = 32 * 1024
LINE_CUT = 4096
SEARCH_BUDGET_S = 25.0


def answer_text(answer: dict[str, Any]) -> str:
    """An answer exactly as it is sent: compact JSON, with text that is not ASCII sent as it is."""
    return json.dumps(answer, ensure_ascii=False, separators=(',', ':'))


def answer_size(answer: dict[str, Any]) -> int:
    """The size of an answer as sent, in bytes."""
    return len(answer_text(answer).encode('utf-8', 'surrogatepass'))


def format_line(number: int, stream: str, text: str, *, cut: bool = True) -> str:
    """One output line: its number, `!` for stderr or a space for stdout, a space, and the text as printed."""
    marker = '!' if stream == 'e' else ' '
    raw = text.encode('utf-8', 'surrogatepass')
    if cut and len(raw) > LINE_CUT:
        text = raw[:LINE_CUT].decode('utf-8', 'ignore') + f' [cut: {len(raw):,} bytes]'
    return f'{number}{marker} {text}'


def end_line(last: int | None) -> str:
    """The line that closes every block, so a block cut on its way to the model shows it was cut."""
    return f'[end: line {last}]' if last is not None else '[end: no lines]'


def _block(rows: list[tuple[int, str]]) -> str:
    texts = [text for _, text in rows]
    texts.append(end_line(rows[-1][0] if rows else None))
    return '\n'.join(texts)


def fit(head: dict[str, Any], key: str, rows: list[tuple[int, str]], tail: dict[str, Any], *,
        keep_last: bool) -> tuple[dict[str, Any], list[tuple[int, str]], bool]:
    """
    Build an answer within 32 KB: what the answer is, then the block, then where to carry on.

    When the lines do not fit, a page keeps its first lines and a tail keeps its last ones. Return the answer, the
    lines it holds and whether 32 KB came first.
    """
    def build(chosen: list[tuple[int, str]]) -> dict[str, Any]:
        answer = dict(head)
        answer[key] = _block(chosen)
        answer.update(tail)
        return answer

    answer = build(rows)
    if answer_size(answer) <= MAX_ANSWER:
        return answer, rows, False
    low, high = 0, len(rows) - 1
    while low < high:
        middle = (low + high + 1) // 2
        chosen = rows[len(rows) - middle:] if keep_last else rows[:middle]
        if answer_size(build(chosen)) <= MAX_ANSWER:
            low = middle
        else:
            high = middle - 1
    chosen = rows[len(rows) - low:] if keep_last else rows[:low]
    return build(chosen), chosen, True


def tail_rows(job: Job, count: int) -> list[tuple[int, str]]:
    """The last `count` lines, formatted, longer lines cut at 4 KB."""
    first = max(1, job.lines - count + 1)
    return [(n, format_line(n, s, t)) for n, s, t in job.read_lines(first, min(count, job.lines))]


def read_page(job: Job, cursor: int, max_lines: int, whole_line: bool) -> dict[str, Any]:
    """A `read_output` page from line `cursor` on; a single requested line is not cut at 4 KB."""
    rows = [(n, format_line(n, s, t, cut=not whole_line)) for n, s, t in job.read_lines(cursor, max_lines)]
    done = job.result is not None

    def carry(next_cursor: int, truncated: bool) -> dict[str, Any]:
        return {'cursor': next_cursor, 'done': done and next_cursor > job.lines, 'truncated': truncated}

    next_cursor = rows[-1][0] + 1 if rows else cursor
    answer, kept, truncated = fit({}, 'text', rows, carry(next_cursor, False), keep_last=False)
    if truncated:
        if not kept and rows:
            size = len(job.read_lines(cursor, 1)[0][2].encode('utf-8', 'surrogatepass'))
            answer = {'text': end_line(None), 'too_long': {'line': cursor, 'bytes': size}}
            answer.update(carry(cursor + 1, True))
            return answer
        answer, _, _ = fit({}, 'text', kept, carry(kept[-1][0] + 1, True), keep_last=False)
    return answer


def read_tail(job: Job, count: int) -> dict[str, Any]:
    """A `read_output` answer holding the last `count` lines, its cursor at the end, to follow from now on."""
    rows = tail_rows(job, count) if count else []
    done = job.result is not None
    carry = {'cursor': job.lines + 1, 'done': done, 'truncated': False}
    answer, _, truncated = fit({}, 'text', rows, carry, keep_last=True)
    if truncated:
        answer['truncated'] = True
    return answer


def search(job: Job, pattern: str, ignore_case: bool, max_matches: int, cursor: int,
           budget_s: float = SEARCH_BUDGET_S) -> dict[str, Any]:
    """Plain-text search from line `cursor` on, stopping at `max_matches`, 32 KB or 25 seconds."""
    needle = pattern.lower() if ignore_case else pattern
    started = time.monotonic()
    rows: list[tuple[int, str]] = []
    number = max(cursor, 1)
    truncated = False
    next_cursor = job.lines + 1
    while number <= job.lines:
        if time.monotonic() - started > budget_s:
            truncated = True
            next_cursor = number
            break
        batch = job.read_lines(number, 2000)
        for line_number, stream, text in batch:
            haystack = text.lower() if ignore_case else text
            if needle in haystack:
                if len(rows) == max_matches:
                    truncated = True
                    next_cursor = rows[-1][0] + 1
                    break
                rows.append((line_number, format_line(line_number, stream, text)))
        if truncated:
            break
        number += len(batch)
    answer, kept, cut = fit({}, 'matches', rows, {'cursor': next_cursor, 'truncated': truncated}, keep_last=False)
    if cut:
        carry = {'cursor': (kept[-1][0] + 1) if kept else max(cursor, 1), 'truncated': True}
        answer, _, _ = fit({}, 'matches', kept, carry, keep_last=False)
    return answer
