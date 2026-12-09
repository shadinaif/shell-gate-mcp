"""The wrapper's command line, and the framed stream it sends back over a channel."""
from __future__ import annotations

import asyncio
import json
import shlex
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from importlib.resources import files
from typing import Any

FIXED_PATH = ('/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/local/sbin:/usr/bin:/usr/sbin:/bin:/sbin:'
              '/snap/bin')
BASH_CANDIDATES = ('/opt/homebrew/bin/bash', '/usr/local/bin/bash', '/usr/bin/bash', '/bin/bash')
DEFAULT_JOB_DIR = '~/.shell-gate/jobs'
NO_BASH_EXIT = 97

_BASH_LIST = ' '.join(BASH_CANDIDATES)
FINDER = (
    f'B=;for b in {_BASH_LIST};do if [ -x "$b" ]&&"$b" -c \'[ "${{BASH_VERSINFO[0]}}" -ge 5 ]\' 2>/dev/null;'
    'then B=$b;break;fi;done;'
    'if [ -z "$B" ];then printf \'SG1 FAIL nobash\';'
    f'for b in {_BASH_LIST};do [ -x "$b" ]&&printf \' %s=%s\' "$b" "$("$b" -c \'echo $BASH_VERSION\' 2>/dev/null)";'
    f'done;echo;exit {NO_BASH_EXIT};fi;'
)


def wrapper_source() -> str:
    """The wrapper's bash code, which ships with the engine and travels with every job."""
    return files('shell_gate').joinpath('wrapper.sh').read_text(encoding='utf-8')


def arg_value(value: Any) -> str:
    """Every value arrives as text: a string as it is, a number in decimal, a boolean as true or false, else JSON."""
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def arg_env(args: dict[str, Any]) -> dict[str, str]:
    """The `ARG_` variables of a command: the argument's name in uppercase after the prefix."""
    return {f'ARG_{name.upper()}': arg_value(value) for name, value in args.items()}


@dataclass(frozen=True)
class WrapperCall:
    """One run of the wrapper on a channel, in one of its modes."""

    mode: str
    job_id: str
    job_dir: str | None
    timeout_s: int = 0
    script_len: int = 0
    offset: int = 0
    reason: str = ''
    args: dict[str, str] = field(default_factory=dict)
    exec_items: tuple[str, ...] = ()
    probe: str = ''

    def command_line(self) -> str:
        """One command line, the same for every protocol, which a POSIX shell parses once."""
        env: dict[str, str] = {}
        env.update(self.args)
        env.update({
            'SG_MODE': self.mode,
            'SG_JOB': self.job_id,
            'SG_JOBDIR': self.job_dir or DEFAULT_JOB_DIR,
            'SG_JOBDIR_DEFAULT': '0' if self.job_dir else '1',
            'SG_TIMEOUT': str(self.timeout_s),
            'SG_LEN': str(self.script_len),
            'SG_OFFSET': str(self.offset),
            'SG_REASON': self.reason,
            'SG_PROBE': self.probe,
        })
        assigns = ' '.join(f'{name}={shlex.quote(value)}' for name, value in env.items())
        trailing = ' '.join(shlex.quote(item) for item in ('shell-gate', *self.exec_items))
        return f'{FINDER}{assigns} "$B" -c {shlex.quote(wrapper_source())} {trailing}'


@dataclass(frozen=True)
class Frame:
    """One message from the wrapper: its kind, its text, and the bytes of a data frame."""

    kind: str
    text: str = ''
    data: bytes = b''

    def fields(self) -> dict[str, str]:
        """The `key=value` words of the frame's text."""
        result = {}
        for word in self.text.split(' '):
            if '=' in word:
                key, value = word.split('=', 1)
                result[key] = value
        return result


async def read_frames(stream: asyncio.StreamReader) -> AsyncIterator[Frame]:
    """Every frame the wrapper sends, until the stream ends; anything else on the stream is skipped."""
    while True:
        try:
            line = await stream.readline()
        except (ValueError, asyncio.LimitOverrunError):
            continue
        if not line:
            return
        if not line.startswith(b'SG1 '):
            continue
        body = line[4:].rstrip(b'\n').decode('utf-8', 'replace')
        kind, _, text = body.partition(' ')
        if kind == 'D':
            try:
                size = int(text)
                data = await stream.readexactly(size)
            except (ValueError, asyncio.IncompleteReadError):
                return
            yield Frame('D', data=data)
            continue
        yield Frame(kind, text)


@dataclass
class OutputAssembler:
    """Turns the taggers' records back into whole lines, and knows the offset up to which all is consumed."""

    offset: int = 0
    pending: dict[str, bytes] = field(default_factory=lambda: {'o': b'', 'e': b''})
    _partial: bytes = b''

    def feed(self, data: bytes) -> list[tuple[str, str]]:
        """Take the next bytes of `output`, and return every line completed by them, as (stream, text)."""
        buffer = self._partial + data
        lines: list[tuple[str, str]] = []
        start = 0
        while True:
            end = buffer.find(b'\n', start)
            if end < 0:
                break
            record = buffer[start:end]
            start = end + 1
            self.offset += len(record) + 1
            if len(record) < 2 or record[:1] not in (b'o', b'e'):
                continue
            stream = record[:1].decode()
            if record[1:2] == b'+':
                self.pending[stream] += record[2:]
                continue
            lines.append((stream, (self.pending[stream] + record[2:]).decode('utf-8', 'replace')))
            self.pending[stream] = b''
        self._partial = buffer[start:]
        return lines
