"""The layer's side of the wrapper: the command line, standard input, the frames and the output records."""
import asyncio
import shlex
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from shell_gate.packs.schema import compact

WRAPPER = (Path(__file__).parent / 'resources' / 'wrapper.sh').read_text()
BASH_CANDIDATES = ('/opt/homebrew/bin/bash', '/usr/local/bin/bash', '/usr/bin/bash', '/bin/bash')
FINDER = (
    "found=''; "
    f'for b in {" ".join(BASH_CANDIDATES)}; do '
    'if [ -x "$b" ]; then '
    'v=$("$b" -c \'echo "${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}.${BASH_VERSINFO[2]}"\' 2>/dev/null); '
    'case "$v" in [5-9].*|[1-9][0-9].*) w="$1"; shift; exec "$b" -c "$w" shell-gate "$@";; esac; '
    'found="$found $b:$v"; '
    'fi; done; '
    'echo "SG1 NOBASH5$found"; exit 1'
)


def value_text(value: Any) -> str:
    """Return a value as a command receives it: text as it is, numbers in decimal, booleans as words, JSON else.

    Args:
        value: An argument value, already checked against the schema.

    Returns:
        The value as text.
    """
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    return compact(value)


def arg_env(args: dict[str, Any]) -> dict[str, str]:
    """Return the `ARG_` variables for a command's arguments.

    Args:
        args: The command's arguments, by name.

    Returns:
        The value of each argument as text, under `ARG_` and its name in capitals.
    """
    return {f'ARG_{name.upper()}': value_text(value) for name, value in args.items()}


def fill_exec(elements: tuple[str, ...], args: dict[str, Any]) -> tuple[str, ...]:
    """Fill each placeholder element of an `exec` command with its argument's value as text.

    Args:
        elements: The `exec` list of the command, where a placeholder element names one argument.
        args: The command's arguments, by name.

    Returns:
        The elements, each placeholder replaced by its value.
    """
    filled = []
    for element in elements:
        if element.startswith('{') and element.endswith('}') and element[1:-1] in args:
            filled.append(value_text(args[element[1:-1]]))
        else:
            filled.append(element)
    return tuple(filled)


@dataclass
class WrapperCall:
    """One run of the wrapper on a target, in one of its modes."""

    mode: str
    job_id: str
    job_dir: str | None = None
    timeout_s: int = 0
    offset: int = 0
    reason: str = ''
    args: dict[str, Any] = field(default_factory=dict)
    exec: tuple[str, ...] = ()
    script: bytes | None = None
    probe: str = ''

    def command_line(self) -> str:
        """Return the one command line every protocol's shell parses once: `ARG_` variables first, all quoted.

        Returns:
            The command line.
        """
        assignments = [f'{name}={shlex.quote(value)}' for name, value in sorted(arg_env(self.args).items())]
        words = ['/bin/sh', '-c', FINDER, 'shell-gate', WRAPPER, self.mode, self.job_id, self.job_dir or '',
                 str(self.timeout_s), str(self.offset), self.reason, self.probe, '--', *self.exec]
        return ' '.join(assignments + [shlex.quote(word) for word in words])

    def stdin(self) -> bytes:
        """Return what the channel sends on standard input: for a start, the script after its length.

        Returns:
            The bytes; none for every mode but a start.
        """
        if self.mode != 'start':
            return b''
        script = self.script or b''
        return f'{len(script)}\n'.encode() + script


@dataclass
class Frame:
    """One message from the wrapper."""

    kind: str
    fields: list[str]
    data: bytes = b''

    @property
    def text(self) -> str:
        """Return the frame's fields as one text."""
        return ' '.join(self.fields)


async def read_frames(reader: asyncio.StreamReader) -> AsyncIterator[Frame]:
    """Read frames from a channel until it ends; lines that are not frames, such as a login's, are skipped.

    Args:
        reader: The channel's output: a target shell's stdout.

    Yields:
        Each frame, in order; a data frame cut short by the end yields what arrived of it.
    """
    while True:
        line = await reader.readline()
        if not line:
            return
        if not line.startswith(b'SG1 '):
            continue
        words = line[4:].decode('utf-8', errors='replace').split()
        if not words:
            continue
        kind, fields = words[0], words[1:]
        if kind == 'D':
            try:
                data = await reader.readexactly(int(fields[0]))
            except asyncio.IncompleteReadError as cut:
                if cut.partial:
                    yield Frame(kind, [str(len(cut.partial))], cut.partial)
                return
            yield Frame(kind, fields, data)
        else:
            yield Frame(kind, fields)


class OutputAssembler:
    """Turns tagged output records into whole lines, each with its stream, however the bytes are chunked."""

    def __init__(self) -> None:
        self.buffer = b''
        self.pending: dict[str, bytes] = {'o': b'', 'e': b''}

    def feed(self, data: bytes) -> list[tuple[str, str]]:
        """Take more bytes of `output` and return the lines they complete.

        Args:
            data: The next bytes of tagged output records, cut anywhere.

        Returns:
            The whole lines, each as its stream and its text.
        """
        self.buffer += data
        lines: list[tuple[str, str]] = []
        while b'\n' in self.buffer:
            record, self.buffer = self.buffer.split(b'\n', 1)
            if len(record) < 2 or record[:1] not in (b'o', b'e'):
                continue
            stream = record[:1].decode()
            chunk = record[3:]
            if record[1:2] == b'+':
                self.pending[stream] += chunk
                continue
            whole, self.pending[stream] = self.pending[stream] + chunk, b''
            lines.append((stream, whole.decode('utf-8', errors='replace')))
        return lines


@dataclass(frozen=True)
class ExitRecord:
    """The keeper's `exit` record."""

    how: str
    code: int | None
    signal: str | None
    kill_confirmed: bool
    time: int

    @classmethod
    def parse(cls, fields: list[str]) -> 'ExitRecord':
        """Read the record from an `EXIT` frame's fields.

        Args:
            fields: The fields of the frame after its kind.

        Returns:
            The record.
        """
        how, code, signal, confirmed, moment = (fields + ['-'] * 5)[:5]
        return cls(how=how, code=None if code == '-' else int(code), signal=None if signal == '-' else signal,
                   kill_confirmed=confirmed == '1', time=int(moment) if moment.isdigit() else 0)
