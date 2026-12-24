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
        """Return lines from `start`, numbered from 1.

        Args:
            start: The first line to return, counted from 1.
            count: The most lines to return.

        Returns:
            The lines, each as its stream and its text.
        """


def dumps(answer: dict[str, Any]) -> str:
    """Return an answer as compact JSON, text beyond ASCII sent as it is.

    Args:
        answer: The answer.

    Returns:
        The JSON text.
    """
    return json.dumps(answer, separators=(',', ':'), ensure_ascii=False)


def size(answer: dict[str, Any]) -> int:
    """Return the size of an answer as it is sent.

    Args:
        answer: The answer.

    Returns:
        The size in bytes, as UTF-8.
    """
    return len(dumps(answer).encode('utf-8'))


def _escaped(text: str) -> int:
    """Return how many bytes a text takes inside a JSON string.

    Args:
        text: The text.

    Returns:
        The size in bytes, as UTF-8, without the quotes.
    """
    return len(json.dumps(text, ensure_ascii=False).encode('utf-8')) - 2


def format_line(number: int, stream: str, text: str, cut: bool = True) -> str:
    """Return one output line as answers show it: its number, ` ` or `!`, and the line, cut at 4 KB.

    Args:
        number: The line's number.
        stream: The stream it came from: `o` for stdout, `e` for stderr, shown as `!`.
        text: The line.
        cut: Whether to cut a line longer than 4 KB.

    Returns:
        The line, as `<number><mark> <text>`.
    """
    mark = '!' if stream == 'e' else ' '
    data = text.encode('utf-8')
    if cut and len(data) > LINE_CUT:
        text = data[:LINE_CUT].decode('utf-8', errors='ignore') + f' [cut: {len(data):,} bytes]'
    return f'{number}{mark} {text}'


def _end(last: int | None) -> str:
    """Return the marker that ends a block of lines.

    Args:
        last: The number of the last line in the block; None when the block has none.

    Returns:
        `[end: line N]`, or `[end: no lines]`.
    """
    return f'[end: line {last}]' if last is not None else '[end: no lines]'


def _fit(head: dict[str, Any], key: str, numbered: list[tuple[int, str]], tail: dict[str, Any],
         keep_last: bool) -> tuple[list[tuple[int, str]], bool]:
    """Return as many lines as fit in 32 KB, from the start or from the end, and whether any were left out.

    Args:
        head: The fields that come before the lines in the answer.
        key: The field the lines go in.
        numbered: The lines to choose from, each with its number, in order.
        tail: The fields that come after the lines in the answer.
        keep_last: Whether to keep the last lines rather than the first.

    Returns:
        The lines chosen, in order, and whether any were left out.
    """
    def build(chosen: list[tuple[int, str]]) -> dict[str, Any]:
        """Return the answer with the chosen lines in it.

        Args:
            chosen: The lines, each with its number.

        Returns:
            The answer.
        """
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
    return chosen, len(chosen) < len(numbered)


def _block(chosen: list[tuple[int, str]]) -> str:
    """Return lines as one block of text, with the marker that ends it.

    Args:
        chosen: The lines, each with its number.

    Returns:
        The lines, one on each line, then the marker.
    """
    return '\n'.join([line for _, line in chosen] + [_end(chosen[-1][0] if chosen else None)])


def read_page(src: LineSource, *, head: dict[str, Any], cursor: int, max_lines: int, done: bool) -> dict[str, Any]:
    """Return the lines from `cursor` on, at most `max_lines`, within 32 KB, and where to carry on.

    Args:
        src: The job's output.
        head: The fields that come before the lines in the answer.
        cursor: The first line to return, counted from 1.
        max_lines: The most lines to return.
        done: Whether the job has ended, so no line will follow.

    Returns:
        The answer: the lines as `text`, the `cursor` to carry on from, whether the output is `done`, and whether lines
        were left out to fit. A single line too long to send is named, not sent.
    """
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
    """Return the last lines of the output, formatted, each with its number.

    Args:
        src: The job's output.
        tail: How many lines.

    Returns:
        The lines; none when `tail` is 0 or there is no output.
    """
    total = src.lines
    start = max(1, total - tail + 1)
    rows = src.read_lines(start, total - start + 1) if tail > 0 and total else []
    return [(start + index, format_line(start + index, stream, text)) for index, (stream, text) in enumerate(rows)]


def read_tail(src: LineSource, *, head: dict[str, Any], tail: int, done: bool) -> dict[str, Any]:
    """Return the last `tail` lines that fit, with the cursor after the output's last line.

    Args:
        src: The job's output.
        head: The fields that come before the lines in the answer.
        tail: How many of the last lines to return.
        done: Whether the job has ended, so no line will follow.

    Returns:
        The answer: the lines as `text`, the `cursor`, `done`, and whether lines were left out.
    """
    numbered = _last(src, tail)
    rest = {'cursor': src.lines + 1, 'done': done, 'truncated': False}
    chosen, truncated = _fit(head, 'text', numbered, rest, keep_last=True)
    return {**head, 'text': _block(chosen), 'cursor': src.lines + 1, 'done': done, 'truncated': truncated}


def tail_block(src: LineSource, *, head: dict[str, Any], tail: int) -> dict[str, Any]:
    """Return a final state with its last lines, as `wait_job` and `run_command` give it; none for `tail=0`.

    Args:
        src: The job's output.
        head: The job's final state, which the lines are added to.
        tail: How many of the last lines to add.

    Returns:
        The final state, with the lines as `tail` and whether lines were left out to fit.
    """
    if tail <= 0:
        return dict(head)
    numbered = _last(src, tail)
    chosen, truncated = _fit(head, 'tail', numbered, {'truncated': False}, keep_last=True)
    return {**head, 'tail': _block(chosen), 'truncated': truncated}


def search(src: LineSource, *, head: dict[str, Any], pattern: str, ignore_case: bool, max_matches: int, cursor: int,
           done: bool, clock: Callable[[], float], limit_s: float = 25.0) -> dict[str, Any]:
    """Return the lines from `cursor` on holding `pattern` as plain text, and the cursor to search on from.

    Args:
        src: The job's output.
        head: The fields that come before the matches in the answer.
        pattern: The text to look for, as plain text.
        ignore_case: Whether to match without regard to case.
        max_matches: The most matching lines to return.
        cursor: The first line to search, counted from 1.
        done: Whether the job has ended, so no line will follow.
        clock: Returns the time the search is timed by; tests replace it.
        limit_s: Seconds the search may take; it then stops and returns the cursor to carry on from.

    Returns:
        The answer: the matching lines as `matches`, the `cursor` to search on from, and whether the search stopped
        before the end.
    """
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
