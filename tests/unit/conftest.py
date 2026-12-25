"""Fixtures for the unit tests alone."""
import pytest


@pytest.fixture(autouse=True)
def short_reader_grace(monkeypatch):
    """Shorten the wait for a reader's last output after a stop, which runs on real time, not the fake clock."""
    monkeypatch.setattr('shell_gate.runner.READER_GRACE_S', 0.1)
