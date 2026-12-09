"""Tests for reading the configuration file: YAML 1.2, closed sections, and every problem at once."""
import pytest

from shell_gate.config import ConfigError, parse_config
from shell_gate.paths import InstancePaths
from shell_gate.yamlio import dump
from tests.conftest import base_config


def parse(tmp_path, text):
    """Parse configuration text for an instance in the test folder."""
    return parse_config(text.encode() if isinstance(text, str) else text, InstancePaths(tmp_path / 'config.yaml'))


def problems(tmp_path, data):
    """The problems a configuration has."""
    with pytest.raises(ConfigError) as caught:
        parse(tmp_path, dump(data))
    return caught.value.problems


def test_valid_config_loads(tmp_path):
    """Verify that a valid configuration loads with its defaults filled in."""
    config = parse(tmp_path, dump(base_config(tmp_path)))
    assert config.timeout_s == 600 and config.validator_timeout_s == 5, 'the defaults apply'
    assert config.active_jobs_per_token == 20 and config.max_args_kb == 64, 'the limits apply'
    assert config.allowed_targets('sample.echo') == ['here'], 'default_group allows the self target'


def test_yaml_12_words(tmp_path):
    """Verify that tls: disabled loads as the word, while off and false are refused, never read as booleans."""
    text = dump(base_config(tmp_path))
    assert parse(tmp_path, text).listen.tls is None, 'tls: disabled is the word'
    for value in ('off', 'false'):
        with pytest.raises(ConfigError) as caught:
            parse(tmp_path, text.replace('tls: disabled', f'tls: {value}'))
        assert 'listen.tls must be disabled or {cert, key}' in caught.value.problems, f'tls: {value} is refused'


def test_every_problem_at_once(tmp_path):
    """Verify that unknown fields, bad numbers and unknown names are all reported in one pass."""
    data = base_config(tmp_path, colour='blue', defaults={'timeout_s': 0, 'validator_timeout_s': 31},
                       limits={'max_args_kb': 2048, 'validator_stderr_kb': 10241}, default_target='nowhere')
    data['listen']['allow_from'] = []
    data['targets']['here']['extra'] = 1
    found = problems(tmp_path, data)
    expected = [
        'colour is not a known field',
        'defaults.timeout_s must be a whole number of at least 1',
        'validator_timeout_s must be at most 30',
        'limits.validator_stderr_kb must be at most 10240',
        'limits.max_args_kb 2048 is above limits.max_request_kb 1024',
        'default_target names unknown target nowhere',
        'listen.allow_from must not be empty',
        'targets.here.extra is not a known field',
    ]
    for message in expected:
        assert message in found, f'{message!r} should be among {found}'


def test_listen_rules(tmp_path):
    """Verify that an address that listens everywhere and allow_from entries that are networks are refused."""
    data = base_config(tmp_path)
    data['listen'].update(address='0.0.0.0', allow_from=['10.0.0.0/8'])
    del data['listen']['tls']
    found = problems(tmp_path, data)
    assert any('listens everywhere' in p for p in found), found
    assert any('10.0.0.0/8 is not an exact address' in p for p in found), found
    assert 'listen.tls is required: disabled, or {cert, key}' in found, found


def test_overrides_and_storage(tmp_path):
    """Verify that override values, override groups and max_args_kb above max_request_kb are refused."""
    data = base_config(tmp_path, command_overrides={
        'execution': {'commands': {'sample.echo': 'sometimes'}},
        'targets': {'packs': {'sample': 'nogroup'}},
        'max_args_kb': {'commands': {'sample.echo': 2048}},
        'colours': {},
    })
    del data['storage']
    found = problems(tmp_path, data)
    assert 'command_overrides.execution.commands.sample.echo must be manual, auto or disabled' in found, found
    assert 'command_overrides.targets.packs.sample names unknown group nogroup' in found, found
    assert ('command_overrides.max_args_kb for sample.echo is 2048, above limits.max_request_kb 1024' in found), found
    assert any('colours is not a known sub-section' in p for p in found), found
    assert 'storage.dir is required with any configuration file but the default' in found, found


def test_override_order(tmp_path):
    """Verify that a command's override beats its pack's, which beats the default group."""
    data = base_config(tmp_path, target_groups={'local': ['here'], 'other': ['here']}, command_overrides={
        'targets': {'packs': {'sample': 'other'}, 'commands': {'sample.echo': 'local'}},
        'execution': {'packs': {'sample': 'manual'}},
    })
    config = parse(tmp_path, dump(data))
    assert config.group_of('sample.echo') == 'local', 'the command override wins'
    assert config.group_of('sample.slow') == 'other', 'the pack override beats default_group'
    assert config.execution_overrides.lookup('sample.slow') == 'manual', 'the pack execution override applies'


def test_channels_need_users(tmp_path):
    """Verify that a channel without allowed_users, or an unknown channel, is refused."""
    data = base_config(tmp_path, approvals={'channels': {
        'telegram': {'bot_token': 'x', 'chat_id': 1, 'allowed_users': []}, 'matrix': {}}})
    found = problems(tmp_path, data)
    assert 'approvals.channels.telegram.allowed_users must not be empty' in found, found
    assert any('matrix is not a known channel' in p for p in found), found


def test_ssh_target_fields(tmp_path):
    """Verify that an SSH target needs host and user, a jump that exists, and a job_dir that is absolute or ~/."""
    data = base_config(tmp_path, targets={'box': {'protocol': 'ssh', 'description': 'A box.', 'jump': 'bastion',
                                                  'job_dir': 'relative/path'}})
    found = problems(tmp_path, data)
    assert 'targets.box.host is required' in found and 'targets.box.user is required' in found, found
    assert 'targets.box.jump names unknown jump host bastion' in found, found
    assert 'targets.box.job_dir must be an absolute path or start with ~/' in found, found


def test_not_yaml(tmp_path):
    """Verify that a file that is not YAML is refused, naming the file."""
    with pytest.raises(ConfigError) as caught:
        parse(tmp_path, 'listen: [unclosed')
    assert 'not valid YAML' in caught.value.problems[0], caught.value.problems
