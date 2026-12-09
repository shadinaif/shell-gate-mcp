"""Argument validators: run as separate processes with the layer's own Python, a clean environment and a time limit."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shell_gate.paths import home_of_current_user
from shell_gate.wrapper import FIXED_PATH


@dataclass(frozen=True)
class Verdict:
    """Whether a validator accepted the arguments, and the reason when it did not."""

    accepted: bool
    reason: str = ''


def keep_last(data: bytearray, limit: int) -> tuple[bytes, int]:
    """The last `limit` bytes, and how many came before them."""
    if len(data) <= limit:
        return bytes(data), 0
    return bytes(data[-limit:]), len(data) - limit


def validator_env(command: str, namespace_dir: Path, names: tuple[str, ...]) -> dict[str, str]:
    """Only `HOME`, the fixed `PATH`, `PYTHONPATH`, `LAYER_COMMAND` and the variables its pack names."""
    env = {
        'HOME': str(home_of_current_user()),
        'PATH': FIXED_PATH,
        'PYTHONPATH': str(namespace_dir),
        'LAYER_COMMAND': command,
    }
    for name in names:
        if name in os.environ:
            env[name] = os.environ[name]
    return env


async def run_validator(path: Path, command: str, namespace_dir: Path, env_names: tuple[str, ...], args: Any,
                        limit_s: float, budget_s: float, stderr_kb: int) -> Verdict:
    """
    Run one validator on the arguments: exit 0 accepts, anything else denies with its stderr as the reason.

    It runs with `python -B`, so it never writes compiled files into the pack, and it gets the shorter of its own
    limit and what is left of the call's budget; when either runs out it is stopped with its whole process group.
    """
    process = await asyncio.create_subprocess_exec(
        sys.executable, '-B', str(path),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        env=validator_env(command, namespace_dir, env_names), cwd=str(path.parent), start_new_session=True,
    )
    limit = stderr_kb * 1024
    collected = bytearray()
    total = 0

    async def feed_and_read() -> None:
        nonlocal total
        assert process.stdin is not None and process.stderr is not None
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            process.stdin.write(json.dumps(args, ensure_ascii=False).encode('utf-8', 'surrogatepass'))
            await process.stdin.drain()
            process.stdin.close()
        while chunk := await process.stderr.read(65536):
            total += len(chunk)
            collected.extend(chunk)
            if len(collected) > limit:
                del collected[:-limit]
        await process.wait()

    wait_s = min(limit_s, budget_s)
    try:
        await asyncio.wait_for(feed_and_read(), max(wait_s, 0.01))
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        await process.wait()
        if budget_s < limit_s:
            return Verdict(False, "validator did not finish within run_command's 30-second budget")
        return Verdict(False, f'validator timed out after {limit_s:g} s')
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    if process.returncode == 0:
        return Verdict(True)
    text = bytes(collected).decode('utf-8', 'replace').strip()
    before = total - len(collected)
    if not text:
        return Verdict(False, f'validator exited {process.returncode} without giving a reason')
    if before > 0:
        text = f'[cut: {before:,} bytes before]\n{text}'
    return Verdict(False, text)
