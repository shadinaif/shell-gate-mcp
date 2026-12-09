"""Fixtures shared by the unit and the integration tests."""
# pylint: disable=redefined-outer-name
import pytest

from tests.helpers import FakeClock, FakeLauncher, Setup


@pytest.fixture
def setup(tmp_path):
    """Return an instance on disk whose configuration passes every check, with both fixture packs installed."""
    instance = Setup(tmp_path)
    instance.install('sample', 'other')
    return instance


@pytest.fixture
def clock():
    """Return a fake clock."""
    return FakeClock()


@pytest.fixture
def launcher():
    """Return a fake runner that records every channel and answers from its script."""
    return FakeLauncher()
