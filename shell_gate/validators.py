"""Running a command's argument validator: a separate process, in a clean environment, within its limits."""
import asyncio
import os
import signal
import sys
from asyncio.subprocess import Process
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from shell_gate.packs import Command, PackMeta
from shell_gate.paths import FIXED_PATH, home_of_current_user
from shell_gate.schema import compact

BUDGET_REASON = "validator did not finish within run_command's 30-second budget"


@dataclass(frozen=True)
class Verdict:
    """Whether a validator accepted the arguments, and why not."""

    accepted: bool
    reason: str = ''


def validator_env(command: Command, meta: PackMeta, environ: Mapping[str, str]) -> dict[str, str]:
    """Return the only environment a validator gets."""
    env = {
        'HOME': str(home_of_current_user()),
        'PATH': FIXED_PATH,
        'PYTHONPATH': str(command.pack_folder),
        'LAYER_COMMAND': command.name,
    }
    env.update({name: environ[name] for name in meta.validator_env if name in environ})
    return env


class _Tail:
    """Keeps the last bytes of a stream as they arrive, and counts the rest."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.kept = b''
        self.total = 0

    async def read(self, stream: asyncio.StreamReader) -> None:
        """Read the stream to its end."""
        while chunk := await stream.read(65536):
            self.total += len(chunk)
            self.kept = (self.kept + chunk)[-self.limit:]

    def text(self) -> str:
        """Return what was kept, with a marker for what came before."""
        before = self.total - len(self.kept)
        body = self.kept.decode('utf-8', errors='replace').rstrip()
        return f'[cut: {before:,} bytes before]\n{body}' if before else body


def _kill(process: Process) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


async def run_validator(command: Command, meta: PackMeta, args: Any, *, limit_s: float, budget_s: float,
                        stderr_kb: int, environ: Mapping[str, str]) -> Verdict:
    """Run a validator with the arguments as JSON on stdin; exit 0 accepts, anything else denies with its stderr."""
    script = command.folder / str(command.validate)
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable, '-B', str(script), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE, env=validator_env(command, meta, environ), cwd=str(command.folder),
            start_new_session=True,
        )
    except OSError as error:
        return Verdict(False, f'validator could not start: {error}')
    assert process.stdin is not None and process.stderr is not None
    tail = _Tail(stderr_kb * 1024)
    reader = asyncio.ensure_future(tail.read(process.stderr))
    try:
        process.stdin.write(compact(args).encode('utf-8'))
        await process.stdin.drain()
        process.stdin.close()
    except (BrokenPipeError, ConnectionResetError):
        pass
    wait_s = max(0.0, min(limit_s, budget_s))
    try:
        code = await asyncio.wait_for(process.wait(), wait_s)
    except asyncio.TimeoutError:
        _kill(process)
        await process.wait()
        reader.cancel()
        if budget_s < limit_s:
            return Verdict(False, BUDGET_REASON)
        return Verdict(False, f'validator timed out after {limit_s:g} s')
    finally:
        _kill(process)
    await reader
    if code == 0:
        return Verdict(True)
    reason = tail.text()
    return Verdict(False, reason or f'validator exited {code} without giving a reason')
