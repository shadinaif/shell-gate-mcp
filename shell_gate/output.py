"""Answers that carry output lines: one numbered block, lines cut at 4 KB, every answer within 32 KB."""
import json
from collections.abc import Callable
from typing import Any, Protocol

ANSWER_LIMIT = 32 * 1024
LINE_CUT = 4096
BATCH = 1000


class LineSource(Protocol):
    """A job's output as answers read it."""

    @property
    def lines(self) -> int:
        """Return how many lines there are."""

    def read_lines(self, start: int, count: int) -> list[tuple[str, str]]:
        """Return lines from `start`, numbered from 1."""


def dumps(answer: dict[str, Any]) -> str:
    """Return an answer as compact JSON, text beyond ASCII sent as it is."""
    return json.dumps(answer, separators=(',', ':'), ensure_ascii=False)


def size(answer: dict[str, Any]) -> int:
    """Return the size of an answer as it is sent."""
    return len(dumps(answer).encode('utf-8'))


def _escaped(text: str) -> int:
    return len(json.dumps(text, ensure_ascii=False).encode('utf-8')) - 2


def format_line(number: int, stream: str, text: str, cut: bool = True) -> str:
    """Return one output line as answers show it: its number, ` ` or `!`, and the line, cut at 4 KB."""
    mark = '!' if stream == 'e' else ' '
    data = text.encode('utf-8')
    if cut and len(data) > LINE_CUT:
        text = data[:LINE_CUT].decode('utf-8', errors='ignore') + f' [cut: {len(data):,} bytes]'
    return f'{number}{mark} {text}'


def _end(last: int | None) -> str:
    return f'[end: line {last}]' if last is not None else '[end: no lines]'


def _fit(head: dict[str, Any], key: str, numbered: list[tuple[int, str]], tail: dict[str, Any],
         keep_last: bool) -> tuple[list[tuple[int, str]], bool]:
    """Return as many lines as fit in 32 KB, from the start or from the end, and whether any were left out."""
    def build(chosen: list[tuple[int, str]]) -> dict[str, Any]:
        block = '\n'.join([line for _, line in chosen] + [_end(chosen[-1][0] if chosen else None)])
        return {**head, key: block, **tail}

    room = ANSWER_LIMIT - size(build([])) - 16
    chosen: list[tuple[int, str]] = []
    order = reversed(numbered) if keep_last else iter(numbered)
    for item in order:
        cost = _escaped(item[1]) + 2
        if cost > room:
            break
        room -= cost
        chosen.append(item)
    if keep_last:
        chosen.reverse()
    while chosen and size(build(chosen)) > ANSWER_LIMIT:
        chosen = chosen[1:] if keep_last else chosen[:-1]
    return chosen, len(chosen) < len(numbered)


def _block(chosen: list[tuple[int, str]]) -> str:
    return '\n'.join([line for _, line in chosen] + [_end(chosen[-1][0] if chosen else None)])


def read_page(src: LineSource, *, head: dict[str, Any], cursor: int, max_lines: int, done: bool) -> dict[str, Any]:
    """Return the lines from `cursor` on, at most `max_lines`, within 32 KB, and where to carry on."""
    rows = src.read_lines(cursor, max_lines)
    tail = {'cursor': 0, 'done': False, 'truncated': False}
    if max_lines == 1 and rows:
        stream, text = rows[0]
        whole = format_line(cursor, stream, text, cut=False)
        answer = {**head, 'text': f'{whole}\n{_end(cursor)}', 'cursor': cursor + 1,
                  'done': done and cursor >= src.lines, 'truncated': False}
        if size(answer) <= ANSWER_LIMIT:
            return answer
        length = len(text.encode('utf-8'))
        mark = '!' if stream == 'e' else ' '
        note = f'{cursor}{mark} [this line is {length:,} bytes: it cannot be read whole through the gate]'
        return {**head, 'text': f'{note}\n{_end(cursor)}', 'cursor': cursor + 1,
                'done': done and cursor >= src.lines, 'truncated': False}
    numbered = [(cursor + index, format_line(cursor + index, stream, text))
                for index, (stream, text) in enumerate(rows)]
    tail['cursor'] = cursor + len(numbered)
    chosen, truncated = _fit(head, 'text', numbered, tail, keep_last=False)
    following = chosen[-1][0] + 1 if chosen else cursor
    return {**head, 'text': _block(chosen), 'cursor': following, 'done': done and following > src.lines,
            'truncated': truncated}


def _last(src: LineSource, tail: int) -> list[tuple[int, str]]:
    total = src.lines
    start = max(1, total - tail + 1)
    rows = src.read_lines(start, total - start + 1) if tail > 0 and total else []
    return [(start + index, format_line(start + index, stream, text)) for index, (stream, text) in enumerate(rows)]


def read_tail(src: LineSource, *, head: dict[str, Any], tail: int, done: bool) -> dict[str, Any]:
    """Return the last `tail` lines that fit, with the cursor after the output's last line."""
    numbered = _last(src, tail)
    rest = {'cursor': src.lines + 1, 'done': done, 'truncated': False}
    chosen, truncated = _fit(head, 'text', numbered, rest, keep_last=True)
    return {**head, 'text': _block(chosen), 'cursor': src.lines + 1, 'done': done, 'truncated': truncated}


def tail_block(src: LineSource, *, head: dict[str, Any], tail: int) -> dict[str, Any]:
    """Return a final state with its last lines, as `wait_job` and `run_command` give it; none for `tail=0`."""
    if tail <= 0:
        return dict(head)
    numbered = _last(src, tail)
    chosen, truncated = _fit(head, 'tail', numbered, {'truncated': False}, keep_last=True)
    return {**head, 'tail': _block(chosen), 'truncated': truncated}


def search(src: LineSource, *, head: dict[str, Any], pattern: str, ignore_case: bool, max_matches: int, cursor: int,
           done: bool, clock: Callable[[], float], limit_s: float = 25.0) -> dict[str, Any]:
    """Return the lines from `cursor` on holding `pattern` as plain text, and the cursor to search on from."""
    del done
    wanted = pattern.casefold() if ignore_case else pattern
    started = clock()
    matches: list[tuple[int, str]] = []
    position = cursor
    more = False
    stopped_at: int | None = None
    while position <= src.lines and not more:
        if clock() - started > limit_s:
            stopped_at = position
            break
        rows = src.read_lines(position, BATCH)
        if not rows:
            break
        for index, (stream, text) in enumerate(rows):
            number = position + index
            haystack = text.casefold() if ignore_case else text
            if wanted in haystack:
                if len(matches) == max_matches:
                    more = True
                    break
                matches.append((number, format_line(number, stream, text)))
        position += len(rows)
    rest = {'cursor': 0, 'truncated': False}
    chosen, cut = _fit(head, 'matches', matches, rest, keep_last=False)
    if cut or more:
        following = chosen[-1][0] + 1 if chosen else cursor
        truncated = True
    elif stopped_at is not None:
        following, truncated = stopped_at, True
    else:
        following, truncated = src.lines + 1, False
    return {**head, 'matches': _block(chosen), 'cursor': following, 'truncated': truncated}
