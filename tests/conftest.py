"""Shared fixtures: a throwaway instance with the sample pack and a `self` target as the test's own user."""
# pylint: disable=redefined-outer-name
from __future__ import annotations

import asyncio
import getpass
import shutil
import socket
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from shell_gate.audit import AuditLog
from shell_gate.config import load_config
from shell_gate.gate import Gate
from shell_gate.paths import InstancePaths
from shell_gate.yamlio import dump

FIXTURES = Path(__file__).parent / 'fixtures'
SAMPLE_REPO = FIXTURES / 'packs'


def free_port() -> int:
    """A port nothing listens on right now."""
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


def base_config(tmp_path: Path, **changes: Any) -> dict[str, Any]:
    """A configuration with one `self` target as the test's own user and its job_dir in a folder with a space."""
    job_dir = tmp_path / 'job dir'
    job_dir.mkdir(mode=0o700, exist_ok=True)
    config: dict[str, Any] = {
        'listen': {'address': '127.0.0.1', 'port': free_port(), 'allow_from': ['127.0.0.1'], 'tls': 'disabled'},
        'targets': {'here': {'protocol': 'self', 'description': 'This machine.', 'run_as': getpass.getuser(),
                             'job_dir': str(job_dir)}},
        'target_groups': {'local': ['here']},
        'default_target': 'here',
        'default_group': 'local',
        'storage': {'dir': str(tmp_path / 'state')},
    }
    config.update(changes)
    return {key: value for key, value in config.items() if value is not None}


class Instance:
    """A throwaway instance on disk: its configuration file, packs and storage."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.base = tmp_path / 'cfg'
        self.base.mkdir(mode=0o700)
        self.paths = InstancePaths(self.base / 'config.yaml')
        self.write(base_config(tmp_path))
        commands = self.base / 'commands'
        commands.mkdir(mode=0o700)
        shutil.copytree(SAMPLE_REPO / 'sample', commands / 'sample')
        self.lock({'sample': {'source': f'local:{SAMPLE_REPO}#sample', 'local': True, 'version': '0.1.0'}})

    def write(self, config: dict[str, Any]) -> None:
        """Write the configuration file, readable only by its owner."""
        self.paths.config.write_text(dump(config), encoding='utf-8')
        self.paths.config.chmod(0o600)

    def lock(self, entries: dict[str, Any]) -> None:
        """Write `packs.lock`."""
        (self.base / 'commands' / 'packs.lock').write_text(dump(entries), encoding='utf-8')

    @property
    def sample(self) -> Path:
        """The installed sample pack."""
        return self.base / 'commands' / 'sample'

    def config(self, **changes: Any) -> Any:
        """Rewrite the configuration with changes and load it."""
        self.write(base_config(self.tmp, **changes))
        return load_config(self.paths)


@pytest.fixture
def instance(tmp_path: Path) -> Instance:
    """A fresh instance with the sample pack installed as a local pack."""
    return Instance(tmp_path)


@pytest.fixture
async def make_gate(instance: Instance) -> AsyncIterator[Callable[..., Any]]:
    """Start gates on the instance, each stopped at the end of the test."""
    gates: list[Gate] = []

    async def start(**changes: Any) -> Gate:
        config = instance.config(**changes) if changes else load_config(instance.paths)
        config.storage_dir.mkdir(mode=0o700, exist_ok=True)
        gate = Gate(config, AuditLog(config.storage_dir / 'audit.log'), systemd=False)
        await gate.start()
        gates.append(gate)
        return gate

    yield start
    for gate in gates:
        await gate.stop()


@pytest.fixture
async def gate(make_gate: Callable[..., Any]) -> Gate:
    """A started gate on the default instance."""
    started: Gate = await make_gate()
    return started


async def eventually(check: Callable[[], Any], seconds: float = 5.0) -> Any:
    """Wait until a check passes or the time runs out, and return its last result."""
    deadline = time.monotonic() + seconds
    while not check() and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    return check()
