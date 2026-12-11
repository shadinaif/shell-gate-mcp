"""Tests for reading and checking the instance's configuration file."""
# pylint: disable=redefined-outer-name,use-implicit-booleaness-not-comparison
import copy
import json

import pytest

from shell_gate.config import ConfigError, SelfTarget, SshTarget, parse_config
from shell_gate.paths import InstancePaths, default_storage
from tests.helpers import HOME, USER, base_config


@pytest.fixture
def paths(tmp_path):
    """Return the paths of an instance whose configuration file is not the default one."""
    return InstancePaths(tmp_path / 'config.yaml')


def parse(paths, config):
    """Parse a configuration given as a dict."""
    return parse_config(json.dumps(config).encode(), paths)


def problems(paths, config):
    """Return every problem found in a configuration given as a dict, failing when there is none."""
    with pytest.raises(ConfigError) as caught:
        parse(paths, config)
    return caught.value.problems


def with_value(config, dotted, value):
    """Return a copy of `config` with the setting at a dotted path set to `value`."""
    changed = copy.deepcopy(config)
    *parents, last = dotted.split('.')
    node = changed
    for part in parents:
        node = node.setdefault(part, {})
    node[last] = value
    return changed


def test_a_valid_configuration_gets_every_default(paths, tmp_path):
    """Verify that a minimal configuration loads, with every optional setting at its documented default."""
    config = parse(paths, base_config(tmp_path / 'state'))
    assert config.listen.port == 8750, 'the port defaults to 8750'
    assert config.listen.address_wait_min == 5, 'address_wait_min defaults to 5'
    assert config.listen.tls is None, 'tls: disabled loads as no TLS'
    assert config.listen.allow_from == ('127.0.0.1',), 'allow_from keeps its exact addresses'
    assert config.defaults.timeout_s == 600, 'timeout_s defaults to 600'
    assert config.defaults.validator_timeout_s == 5, 'validator_timeout_s defaults to 5'
    assert config.limits.active_jobs_per_token == 20, 'active_jobs_per_token defaults to 20'
    assert config.limits.max_request_kb == 1024, 'max_request_kb defaults to 1024'
    assert config.limits.max_args_kb == 64, 'max_args_kb defaults to 64'
    assert config.limits.validator_stderr_kb == 4, 'validator_stderr_kb defaults to 4'
    assert config.storage.keep_jobs_days == 30, 'keep_jobs_days defaults to 30'
    assert config.approvals.expire_after_min == 30, 'expire_after_min defaults to 30'
    assert config.approvals.channels == {}, 'no channel is used unless it is listed'
    assert config.raw == json.dumps(base_config(tmp_path / 'state')).encode(), 'the bytes read are kept as they are'


def test_targets_jump_hosts_and_groups_load(paths, tmp_path):
    """Verify that SSH and `self` targets, jump hosts, groups and defaults load as written."""
    raw = base_config(
        tmp_path / 'state',
        targets={
            'lxd-host': {'protocol': 'ssh', 'description': 'The LXD host.', 'host': '192.168.1.20',
                         'user': 'shellgate'},
            'backup-box': {
                'protocol': 'ssh', 'description': 'Backups.', 'host': '10.0.4.17', 'port': 2222, 'user': 'shellgate',
                'jump': 'bastion', 'job_dir': '/var/lib/shell-gate/jobs',
            },
            'laptop': {'protocol': 'self', 'description': 'This laptop.', 'run_as': USER, 'job_dir': '~/jobs'},
        },
        jump_hosts={'bastion': {'host': '203.0.113.5', 'user': 'shellgate'}},
        target_groups={'lxd-hosts': ['lxd-host'], 'backups': ['backup-box'], 'repos': ['laptop']},
        default_target='lxd-host',
        default_group='lxd-hosts',
    )
    config = parse(paths, raw)
    lxd = config.targets['lxd-host']
    assert isinstance(lxd, SshTarget) and lxd.protocol == 'ssh', 'an ssh target loads as one'
    assert (lxd.port, lxd.jump, lxd.job_dir) == (22, None, None), 'port defaults to 22, with no jump or job_dir'
    assert config.targets['backup-box'].jump == 'bastion', 'a jump names its jump host'
    laptop = config.targets['laptop']
    assert isinstance(laptop, SelfTarget) and laptop.run_as == USER, 'a self target keeps its run_as'
    assert config.jump_hosts['bastion'].port == 22, 'a jump host port defaults to 22'
    assert config.target_groups['repos'] == ('laptop',), 'a group lists its targets'
    assert (config.default_target, config.default_group) == ('lxd-host', 'lxd-hosts'), 'the defaults load'


NUMBER_SETTINGS = [
    'defaults.timeout_s', 'defaults.validator_timeout_s', 'limits.active_jobs_per_token', 'limits.max_request_kb',
    'limits.max_args_kb', 'limits.validator_stderr_kb', 'listen.port', 'listen.address_wait_min',
    'approvals.expire_after_min', 'storage.keep_jobs_days',
]


@pytest.mark.parametrize('setting', NUMBER_SETTINGS)
@pytest.mark.parametrize('value', [0, -1, 1.5, 'ten', True, None])
def test_every_number_setting_is_a_whole_number_of_at_least_1(paths, tmp_path, setting, value):
    """Verify that 0, a negative number, a fraction, a word, a boolean and null are refused, naming the setting."""
    raw = with_value(base_config(tmp_path / 'state'), setting, value)
    found = problems(paths, raw)
    assert f'{setting} must be a whole number of at least 1' in found, f'{setting}={value!r}: got {found}'


def test_warn_after_days_is_checked_like_every_number(paths, tmp_path):
    """Verify that a `warn_after_days` of 0 or 366 is refused, and 1 and 365 pass."""
    tls = {'cert': 'keys/tls_cert.pem', 'key': 'keys/tls_key.pem'}
    for days in (0, 366):
        raw = with_value(base_config(tmp_path / 'state'), 'listen.tls', dict(tls, warn_after_days=days))
        assert 'listen.tls.warn_after_days must be from 1 to 365' in problems(paths, raw), f'{days} must be refused'
    for days in (1, 365):
        raw = with_value(base_config(tmp_path / 'state'), 'listen.tls', dict(tls, warn_after_days=days))
        assert parse(paths, raw).listen.tls.warn_after_days == days, f'{days} must pass'


@pytest.mark.parametrize(('setting', 'value', 'message'), [
    ('listen.port', 65536, 'listen.port must be at most 65535'),
    ('defaults.validator_timeout_s', 31, 'defaults.validator_timeout_s must be at most 30'),
    ('limits.validator_stderr_kb', 10241, 'limits.validator_stderr_kb must be at most 10240'),
    ('listen.address_wait_min', 61, 'listen.address_wait_min must be from 1 to 60'),
])
def test_upper_bounds(paths, tmp_path, setting, value, message):
    """Verify each setting's highest value: one more is refused with its own message."""
    assert message in problems(paths, with_value(base_config(tmp_path / 'state'), setting, value)), message


@pytest.mark.parametrize(('setting', 'value'), [
    ('listen.port', 65535), ('defaults.validator_timeout_s', 30), ('limits.validator_stderr_kb', 10240),
    ('listen.address_wait_min', 60), ('storage.keep_jobs_days', 3650),
])
def test_highest_values_pass(paths, tmp_path, setting, value):
    """Verify that each setting's highest allowed value, or a very large one where there is no limit, passes."""
    parse(paths, with_value(base_config(tmp_path / 'state'), setting, value))


def test_max_args_kb_above_max_request_kb_is_refused(paths, tmp_path):
    """Verify that `limits.max_args_kb` above `limits.max_request_kb` is refused, naming both."""
    raw = with_value(base_config(tmp_path / 'state'), 'limits', {'max_args_kb': 2048, 'max_request_kb': 1024})
    assert 'limits.max_args_kb is 2048, above limits.max_request_kb 1024' in problems(paths, raw), 'both are named'


def test_override_max_args_kb_above_max_request_kb_is_refused(paths, tmp_path):
    """Verify that a `command_overrides.max_args_kb` above `limits.max_request_kb` is refused, naming both."""
    raw = base_config(tmp_path / 'state', command_overrides={'max_args_kb': {'commands': {'infra.upgrade': 2048}}})
    found = problems(paths, raw)
    assert 'command_overrides.max_args_kb for infra.upgrade is 2048, above limits.max_request_kb 1024' in found, found


@pytest.mark.parametrize(('tls', 'message'), [
    (False, 'tls must be disabled or {cert, key}'),
    ('off', 'tls must be disabled or {cert, key}'),
    ('enabled', 'tls must be disabled or {cert, key}'),
    ({'cert': 'keys/tls_cert.pem'}, 'listen.tls needs key'),
    ({'cert': 'a', 'key': 'b', 'extra': 1}, "listen.tls: unknown field 'extra'"),
])
def test_tls_is_disabled_or_a_certificate(paths, tmp_path, tls, message):
    """Verify that `tls: false`, a bare `off` and anything but `disabled` or `{cert, key}` are refused."""
    assert message in problems(paths, with_value(base_config(tmp_path / 'state'), 'listen.tls', tls)), message


def test_tls_must_be_chosen(paths, tmp_path):
    """Verify that leaving `tls` out stops startup: plain HTTP is never chosen by default."""
    raw = base_config(tmp_path / 'state')
    del raw['listen']['tls']
    assert 'listen needs tls' in problems(paths, raw), 'a missing tls choice must be refused'


def test_tls_paths_are_relative_to_the_configuration_file(paths, tmp_path):
    """Verify that the certificate and key paths are read from the configuration file's folder."""
    raw = with_value(base_config(tmp_path / 'state'), 'listen.tls', {'cert': 'keys/c.pem', 'key': '/abs/k.pem'})
    tls = parse(paths, raw).listen.tls
    assert tls.cert == paths.base / 'keys' / 'c.pem', 'a relative path sits next to the configuration file'
    assert str(tls.key) == '/abs/k.pem', 'an absolute path stays as it is'
    assert tls.warn_after_days == 30, 'warn_after_days defaults to 30'


@pytest.mark.parametrize(('address', 'message'), [
    ('0.0.0.0', 'listen.address 0.0.0.0 listens everywhere'),
    ('::', 'listen.address :: listens everywhere'),
    ('gate.example.com', 'listen.address must be an IP address'),
])
def test_listen_address(paths, tmp_path, address, message):
    """Verify that an address that listens everywhere, or a name, is refused."""
    assert message in problems(paths, with_value(base_config(tmp_path / 'state'), 'listen.address', address)), message


def test_listen_address_is_required(paths, tmp_path):
    """Verify that `address` has no default."""
    raw = base_config(tmp_path / 'state')
    del raw['listen']['address']
    assert 'listen needs address' in problems(paths, raw), 'a missing address must be refused'


@pytest.mark.parametrize(('allow_from', 'message'), [
    ([], 'listen.allow_from must list at least one address'),
    (['10.0.0.0/24'], "listen.allow_from: '10.0.0.0/24' is a network, not an exact address"),
    (['not-an-address'], "listen.allow_from: 'not-an-address' is not an IP address"),
    ('10.0.0.1', 'listen.allow_from must be a list of addresses'),
])
def test_allow_from_lists_exact_addresses(paths, tmp_path, allow_from, message):
    """Verify that an empty list, a network or anything but exact addresses is refused."""
    raw = with_value(base_config(tmp_path / 'state'), 'listen.allow_from', allow_from)
    assert message in problems(paths, raw), message


def test_allow_from_accepts_ipv6(paths, tmp_path):
    """Verify that exact IPv6 addresses are allowed."""
    raw = with_value(base_config(tmp_path / 'state'), 'listen.allow_from', ['::1', 'fd00::5'])
    assert parse(paths, raw).listen.allow_from == ('::1', 'fd00::5'), 'IPv6 addresses load'


@pytest.mark.parametrize(('section', 'field_path'), [
    ('', 'colour'), ('listen', 'listen.colour'), ('defaults', 'defaults.colour'), ('limits', 'limits.colour'),
    ('storage', 'storage.colour'), ('approvals', 'approvals.colour'),
])
def test_unknown_fields_are_refused(paths, tmp_path, section, field_path):
    """Verify that an unknown field is refused in every section, naming it."""
    raw = base_config(tmp_path / 'state')
    node = raw if not section else raw.setdefault(section, {})
    node['colour'] = 'blue'
    where = section or 'config.yaml'
    message = f"{where}: unknown field 'colour'"
    assert message in problems(paths, raw), f'{field_path} must be refused as {message!r}'


def test_storage_dir_is_required_but_for_the_default_file(paths, tmp_path):
    """Verify that a configuration file other than the default must set `storage.dir`."""
    raw = base_config(tmp_path / 'state', storage={})
    assert 'storage.dir is required with any configuration file but the default' in problems(paths, raw), 'needed'


def test_storage_dir_takes_a_home_path(paths, tmp_path):
    """Verify that `storage.dir` may start with `~/`, read from the user's records."""
    raw = base_config(tmp_path / 'state', storage={'dir': '~/.local/state/shell-gate-staging'})
    config = parse(paths, raw)
    assert config.storage.dir.name == 'shell-gate-staging' and config.storage.dir.is_absolute(), 'expanded'


@pytest.mark.parametrize(('target', 'message'), [
    ({'protocol': 'telnet', 'description': 'x'}, 'targets.box.protocol must be ssh or self'),
    ({'protocol': 'ssh', 'description': 'x', 'user': 'u'}, 'targets.box needs host'),
    ({'protocol': 'ssh', 'description': 'x', 'host': 'h'}, 'targets.box needs user'),
    ({'protocol': 'ssh', 'host': 'h', 'user': 'u'}, 'targets.box needs description'),
    ({'protocol': 'ssh', 'description': 'x', 'host': 'h', 'user': 'u', 'key': 'k'}, "targets.box: unknown field 'key'"),
    ({'protocol': 'ssh', 'description': 'x', 'host': 'h', 'user': 'u', 'run_as': 'u'},
     "targets.box: unknown field 'run_as'"),
    ({'protocol': 'self', 'description': 'x'}, 'targets.box needs run_as'),
    ({'protocol': 'self', 'description': 'x', 'run_as': 'u', 'host': 'h'}, "targets.box: unknown field 'host'"),
    ({'protocol': 'ssh', 'description': 'x', 'host': 'h', 'user': 'u', 'job_dir': 'jobs'},
     'targets.box.job_dir must be an absolute path or start with ~/'),
    ({'protocol': 'self', 'description': 'x', 'run_as': 'u', 'job_dir': '$HOME/jobs'},
     'targets.box.job_dir must be an absolute path or start with ~/'),
    ({'protocol': 'ssh', 'description': 'x', 'host': 'h', 'user': 'u', 'jump': 'nowhere'},
     "targets.box.jump names unknown jump host 'nowhere'"),
    ({'protocol': 'ssh', 'description': 'x', 'host': 'h', 'user': 'u', 'port': 0},
     'targets.box.port must be a whole number of at least 1'),
    ({'protocol': 'ssh', 'description': 'two\nlines', 'host': 'h', 'user': 'u'},
     'targets.box.description must be one line of at most 120 characters'),
])
def test_target_definitions(paths, tmp_path, target, message):
    """Verify that each target needs a known protocol and its own fields, and nothing else."""
    raw = base_config(tmp_path / 'state', targets={'box': target}, target_groups={'all': ['box']}, default_target='box')
    assert message in problems(paths, raw), message


def test_target_names_follow_the_name_rule(paths, tmp_path):
    """Verify that a target's name follows the same rules as a namespace."""
    raw = base_config(
        tmp_path / 'state',
        targets={'Lab_1': {'protocol': 'self', 'description': 'x', 'run_as': USER}},
        target_groups={'all': ['Lab_1']}, default_target=None,
    )
    found = problems(paths, raw)
    assert any(problem.startswith("targets: 'Lab_1'") for problem in found), f'the bad name is named: {found}'


@pytest.mark.parametrize(('jump', 'message'), [
    ({'user': 'u'}, 'jump_hosts.bastion needs host'),
    ({'host': 'h'}, 'jump_hosts.bastion needs user'),
    ({'host': 'h', 'user': 'u', 'protocol': 'ssh'}, "jump_hosts.bastion: unknown field 'protocol'"),
])
def test_jump_host_definitions(paths, tmp_path, jump, message):
    """Verify that a jump host needs its host and user, and nothing it does not use."""
    raw = base_config(tmp_path / 'state', jump_hosts={'bastion': jump})
    assert message in problems(paths, raw), message


@pytest.mark.parametrize(('changes', 'message'), [
    ({'target_groups': {'all': ['nowhere']}}, "target_groups.all names unknown target 'nowhere'"),
    ({'target_groups': {'all': []}}, 'target_groups.all must list at least one target'),
    ({'default_target': 'nowhere'}, "default_target names unknown target 'nowhere'"),
    ({'default_group': 'nowhere'}, "default_group names unknown group 'nowhere'"),
    ({'target_groups': {'all': ['here'], 'mixed': ['all']}}, "target_groups.mixed names unknown target 'all'"),
])
def test_groups_and_defaults_name_what_exists(paths, tmp_path, changes, message):
    """Verify that groups name only known targets, and the defaults a known target and group."""
    assert message in problems(paths, base_config(tmp_path / 'state', **changes)), message


def test_a_jump_host_is_never_a_target(paths, tmp_path):
    """Verify that a group cannot hold a jump host: rules name targets only."""
    raw = base_config(
        tmp_path / 'state', jump_hosts={'bastion': {'host': 'h', 'user': 'u'}},
        target_groups={'all': ['here', 'bastion']},
    )
    assert "target_groups.all names unknown target 'bastion'" in problems(paths, raw), 'a jump host is not a target'


@pytest.mark.parametrize(('overrides', 'message'), [
    ({'execution': {'commands': {'sample.echo': 'off'}}},
     'command_overrides.execution for sample.echo must be manual, auto or disabled'),
    ({'execution': {'packs': {'sample': 'approve'}}},
     'command_overrides.execution for sample must be manual, auto or disabled'),
    ({'restrictions': {}}, "command_overrides: unknown field 'restrictions'"),
    ({'execution': {'groups': {}}}, "command_overrides.execution: unknown field 'groups'"),
    ({'targets': {'packs': {'sample': 'nowhere'}}},
     "command_overrides.targets for sample names unknown group 'nowhere'"),
    ({'max_args_kb': {'packs': {'sample': 0}}},
     'command_overrides.max_args_kb for sample must be a whole number of at least 1'),
])
def test_override_sections(paths, tmp_path, overrides, message):
    """Verify that overrides take only known sub-sections, known values and known groups."""
    assert message in problems(paths, base_config(tmp_path / 'state', command_overrides=overrides)), message


def test_overrides_load_and_resolve_command_before_pack(paths, tmp_path):
    """Verify that a command's override beats its pack's, for execution, targets and size limits alike."""
    raw = base_config(
        tmp_path / 'state',
        target_groups={'all': ['here'], 'other': ['here']},
        command_overrides={
            'execution': {'packs': {'sample': 'manual'}, 'commands': {'sample.echo': 'auto'}},
            'targets': {'packs': {'sample': 'other'}, 'commands': {'sample.fail': 'all'}},
            'max_args_kb': {'packs': {'sample': 8}, 'commands': {'sample.echo': 128}},
        },
    )
    overrides = parse(paths, raw).overrides
    assert overrides.execution.lookup('sample.echo') == 'auto', "the command's entry beats its pack's"
    assert overrides.execution.lookup('sample.slow') == 'manual', "the pack's entry applies to its other commands"
    assert overrides.execution.lookup('other.hello') is None, 'no override for another pack'
    assert overrides.targets.lookup('sample.fail') == 'all', "a command's group beats its pack's"
    assert overrides.targets.lookup('sample.slow') == 'other', "the pack's group applies to its other commands"
    assert overrides.max_args_kb.lookup('sample.echo') == 128, 'an override may raise the limit'
    assert overrides.max_args_kb.lookup('sample.slow') == 8, "the pack's limit applies to its other commands"


def test_allowed_targets_come_from_the_group(paths, tmp_path):
    """Verify that a command may run on its override's group, or else on `default_group`, and nowhere without one."""
    raw = base_config(
        tmp_path / 'state',
        targets={
            'a': {'protocol': 'self', 'description': 'A.', 'run_as': USER},
            'b': {'protocol': 'self', 'description': 'B.', 'run_as': USER},
        },
        target_groups={'first': ['a'], 'both': ['a', 'b']},
        default_target='a', default_group='first',
        command_overrides={'targets': {'packs': {'other': 'both'}}},
    )
    config = parse(paths, raw)
    assert config.group_of('sample.echo') == 'first', 'default_group applies without an override'
    assert config.allowed_targets('other.hello') == ('a', 'b'), "the pack's override replaces the group"
    no_default = dict(raw, default_group=None)
    del no_default['default_group']
    assert parse(paths, no_default).allowed_targets('sample.echo') == (), 'nothing is allowed until allowed'


@pytest.mark.parametrize(('channels', 'message'), [
    ({'teams': {}}, "approvals.channels: unknown channel 'teams'"),
    ({'telegram': {'bot_token': 't', 'chat_id': 1, 'allowed_users': []}},
     'approvals.channels.telegram.allowed_users must not be empty'),
    ({'telegram': {'bot_token': 't', 'chat_id': 1}}, 'approvals.channels.telegram needs allowed_users'),
    ({'telegram': {'bot_token': 't', 'allowed_users': [1]}}, 'approvals.channels.telegram needs chat_id'),
    ({'telegram': {'bot_token': 't', 'chat_id': 1, 'allowed_users': ['alice']}},
     'approvals.channels.telegram.allowed_users lists user IDs, never usernames'),
    ({'slack': {'bot_token': 'b', 'channel': 'C1', 'allowed_users': ['U1']}},
     'approvals.channels.slack needs app_token'),
    ({'slack': {'bot_token': 'b', 'app_token': 'a', 'channel': 'C1', 'allowed_users': ['U1'], 'admins': []}},
     "approvals.channels.slack: unknown field 'admins'"),
])
def test_channels(paths, tmp_path, channels, message):
    """Verify that every listed channel is known, has every field and a non-empty list of user IDs."""
    raw = base_config(tmp_path / 'state', approvals={'channels': channels})
    assert message in problems(paths, raw), message


def test_channels_load(paths, tmp_path):
    """Verify that both channels load with their fields."""
    raw = base_config(tmp_path / 'state', approvals={'expire_after_min': 10, 'channels': {
        'telegram': {'bot_token': '123:ABC', 'chat_id': -1001234567890, 'allowed_users': [123456789]},
        'slack': {'bot_token': 'xoxb-1', 'app_token': 'xapp-1', 'channel': 'C0123ABCD', 'allowed_users': ['U0123ABCD']},
    }})
    approvals = parse(paths, raw).approvals
    assert approvals.expire_after_min == 10, 'expire_after_min loads'
    assert approvals.channels['telegram'].chat_id == -1001234567890, 'a group chat id is negative'
    assert approvals.channels['slack'].allowed_users == ('U0123ABCD',), 'Slack member IDs load'


def test_every_problem_is_reported_at_once(paths, tmp_path):
    """Verify that a configuration with several problems reports each of them, not only the first."""
    raw = base_config(tmp_path / 'state', default_target='nowhere', colour='blue')
    raw['listen']['port'] = 0
    raw['listen']['tls'] = False
    found = problems(paths, raw)
    for message in ("default_target names unknown target 'nowhere'", "config.yaml: unknown field 'colour'",
                    'listen.port must be a whole number of at least 1', 'tls must be disabled or {cert, key}'):
        assert message in found, f'{message!r} missing from {found}'


@pytest.mark.parametrize('raw', [b'- a list\n', b'just text\n', b'', b'a: [1, 2\n'])
def test_a_file_that_is_not_a_mapping_is_refused(paths, raw):
    """Verify that a file that does not load, or is not a mapping of sections, is refused."""
    with pytest.raises(ConfigError) as caught:
        parse_config(raw, paths)
    assert caught.value.problems and caught.value.problems[0].startswith('config.yaml'), caught.value.problems


SLACK = {'bot_token': 'b', 'app_token': 'a', 'channel': 'C1'}


@pytest.mark.parametrize(('changes', 'message'), [
    ({'limits': [1]}, 'limits must be a mapping'),
    ({'listen': None}, 'config.yaml needs listen'),
    ({'targets': ['here']}, 'targets must be a mapping of names to targets'),
    ({'targets': {'here': 'self'}}, 'targets.here must be a mapping'),
    ({'jump_hosts': ['bastion']}, 'jump_hosts must be a mapping of names to jump hosts'),
    ({'jump_hosts': {'Bad Name': {'host': '192.0.2.1', 'user': 'jump'}}}, "jump_hosts: 'Bad Name' "),
    ({'target_groups': ['all']}, 'target_groups must be a mapping of names to lists of targets'),
    ({'target_groups': {'all': ['here'], 'Bad Name': ['here']}}, "target_groups: 'Bad Name' "),
    ({'approvals': {'channels': ['telegram']}}, 'approvals.channels must be a mapping'),
    ({'approvals': {'channels': {'telegram': {'bot_token': 't', 'chat_id': '-100', 'allowed_users': [1]}}}},
     'approvals.channels.telegram.chat_id must be a chat ID'),
    ({'approvals': {'channels': {'telegram': {'bot_token': 't', 'chat_id': True, 'allowed_users': [1]}}}},
     'approvals.channels.telegram.chat_id must be a chat ID'),
    ({'approvals': {'channels': {'slack': dict(SLACK, allowed_users='U1')}}},
     'approvals.channels.slack.allowed_users must be a list of user IDs'),
    ({'approvals': {'channels': {'slack': dict(SLACK, allowed_users=['U1', 7])}}},
     'approvals.channels.slack.allowed_users lists member IDs, such as U0123ABCD'),
    ({'storage': {'dir': 'state'}}, 'storage.dir must be an absolute path or start with ~/'),
])
def test_sections_of_the_wrong_shape_are_refused(paths, tmp_path, changes, message):
    """Verify that a section, or an entry in one, of the wrong shape is refused, naming what is wrong."""
    found = problems(paths, base_config(tmp_path / 'state', **changes))
    assert any(problem.startswith(message) for problem in found), found


def test_allow_from_is_required(paths, tmp_path):
    """Verify that `allow_from` has no default: the clients allowed are always named."""
    raw = base_config(tmp_path / 'state')
    del raw['listen']['allow_from']
    assert 'listen needs allow_from' in problems(paths, raw), 'a missing allow_from must be refused'


def test_a_missing_listen_section_is_named_once(paths, tmp_path):
    """Verify that leaving `listen` out is one problem, rather than one for each of its fields."""
    found = problems(paths, base_config(tmp_path / 'state', listen=None))
    assert [problem for problem in found if 'listen' in problem] == ['config.yaml needs listen'], found


def test_no_targets_and_no_groups_load_as_none(paths, tmp_path):
    """Verify that a configuration with no targets or groups loads, with nothing any command may run on."""
    raw = base_config(tmp_path / 'state', targets=None, target_groups=None, default_target=None, default_group=None)
    config = parse(paths, raw)
    assert (config.targets, config.target_groups) == ({}, {}), config
    assert config.allowed_targets('sample.echo') == (), 'nothing is allowed with no targets'


def test_tls_paths_may_start_with_home(paths, tmp_path):
    """Verify that the certificate and key may sit under the home folder, written with `~/`."""
    raw = with_value(base_config(tmp_path / 'state'), 'listen.tls', {'cert': '~/tls/c.pem', 'key': '~/tls/k.pem'})
    tls = parse(paths, raw).listen.tls
    assert (tls.cert, tls.key) == (HOME / 'tls' / 'c.pem', HOME / 'tls' / 'k.pem'), tls


def test_the_default_file_keeps_its_storage_in_the_default_place(tmp_path, monkeypatch):
    """Verify that the default configuration file may leave `storage.dir` out, keeping state in its default place."""
    monkeypatch.setattr('shell_gate.paths.default_config', lambda: tmp_path / 'config.yaml')
    default = InstancePaths.resolve(None)
    assert default.is_default, 'the paths are those of the default file'
    config = parse(default, base_config(tmp_path / 'state', storage={}))
    assert config.storage.dir == default_storage(), config.storage.dir
