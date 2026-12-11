"""Tests for the instance's paths, which come from the user's records and never from `HOME` or `XDG_*`."""
import stat

import pytest

from shell_gate.paths import (
    InstancePaths,
    backup_copy,
    default_config,
    default_storage,
    expand_home,
    home_of_current_user,
    owner_only,
)
from tests.helpers import HOME, FakeClock


def test_paths_never_follow_home_or_xdg(monkeypatch, tmp_path):
    """Verify that the default paths come from the user's records, whatever `HOME` and `XDG_*` say."""
    monkeypatch.setenv('HOME', str(tmp_path / 'someone-else'))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg-config'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'xdg-state'))
    assert home_of_current_user() == HOME, 'the home folder comes from the system, not HOME'
    assert default_config() == HOME / '.config' / 'shell-gate' / 'config.yaml', default_config()
    assert default_storage() == HOME / '.local' / 'state' / 'shell-gate', default_storage()
    assert expand_home('~/x') == HOME / 'x', 'a ~ is read the same way'


def test_everything_sits_next_to_the_configuration_file(tmp_path):
    """Verify that the keys, host keys, tokens and packs sit next to the configuration file in use."""
    paths = InstancePaths(tmp_path / 'staging.yaml')
    assert paths.commands == tmp_path / 'commands' and paths.packs_lock == tmp_path / 'commands' / 'packs.lock'
    assert paths.known_hosts == tmp_path / 'known_hosts' and paths.tokens == tmp_path / 'tokens.yaml'
    assert paths.target_key('lxd-host') == tmp_path / 'keys' / 'target-lxd-host_ed25519'
    assert paths.jump_key('bastion') == tmp_path / 'keys' / 'jump-bastion_ed25519'
    assert (paths.tls_cert, paths.tls_key) == (tmp_path / 'keys' / 'tls_cert.pem', tmp_path / 'keys' / 'tls_key.pem')
    assert not paths.is_default, 'only the default file is the default instance'


def test_resolve_takes_a_path_or_the_default(tmp_path, monkeypatch):
    """Verify that `--config` may be relative, and leaving it out means the default file."""
    monkeypatch.chdir(tmp_path)
    assert InstancePaths.resolve('conf/staging.yaml').config == tmp_path / 'conf' / 'staging.yaml', 'made absolute'
    assert InstancePaths.resolve(None).is_default, 'no --config means the default file'


@pytest.mark.parametrize('text', ['jobs', '$HOME/jobs', '~other/jobs', ''])
def test_expand_home_refuses_other_forms(text):
    """Verify that only an absolute path or one starting with `~/` is taken."""
    with pytest.raises(ValueError):
        expand_home(text)


def test_owner_only(tmp_path):
    """Verify the check that a file or folder can be read only by its owner."""
    path = tmp_path / 'f'
    path.write_text('x')
    path.chmod(0o600)
    assert owner_only(path), '0600 is owner-only'
    path.chmod(0o640)
    assert not owner_only(path), 'a group bit is not owner-only'


def test_a_copy_of_each_applied_configuration(tmp_path):
    """Verify that a copy is written owner-only with its time in its name, and identical content is not copied again."""
    config = tmp_path / 'config.yaml'
    clock = FakeClock(1_796_218_756.0)
    first = backup_copy(config, b'listen: {}\n', clock=clock.time)
    assert first.name == 'config.yaml.20261202-133916.bak', first.name
    assert first.read_bytes() == b'listen: {}\n', first.read_bytes()
    assert stat.S_IMODE(first.stat().st_mode) == 0o600, oct(first.stat().st_mode)
    clock.advance(60)
    assert backup_copy(config, b'listen: {}\n', clock=clock.time) == first, 'identical content names the latest copy'
    second = backup_copy(config, b'listen: {port: 1}\n', clock=clock.time)
    assert second.name == 'config.yaml.20261202-134016.bak' and first.exists(), 'copies are never removed'
    clock.advance(60)
    assert backup_copy(config, b'listen: {}\n', clock=clock.time) not in (first, second), 'only the latest counts'


def test_a_lone_tilde_is_the_home_folder(tmp_path):
    """Verify that `~` alone is the home folder, the given one or the user's own."""
    assert expand_home('~', home=tmp_path) == tmp_path, 'a given home folder is used'
    assert expand_home('~') == HOME, 'with none given, the home folder comes from the system'
