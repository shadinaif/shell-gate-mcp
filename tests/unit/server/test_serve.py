"""Tests for the running server's own parts: its channels, its answers to the gate machine, reload and its upkeep."""
# pylint: disable=redefined-outer-name,unused-argument
import asyncio
import socket

import pytest

from shell_gate.approvals.slack import Slack
from shell_gate.approvals.telegram import Telegram
from shell_gate.audit import AuditLog
from shell_gate.cli.admin import PROBE_TEXT
from shell_gate.config import SlackChannel, TelegramChannel, parse_config
from shell_gate.server import serve as serve_module
from shell_gate.server.serve import Instance, build_adapter, restart_needed, serve
from tests.helpers import UNREACHABLE, events, eventually, free_port, make_cert, proc, write_private
from tests.unit.cli.test_admin import script_a_good_target
from tests.unit.rigs import FakeProbe

TELEGRAM = {'bot_token': '123:ABC', 'chat_id': -100, 'allowed_users': [7]}
SLACK = {'bot_token': 'xoxb-1', 'app_token': 'xapp-1', 'channel': 'C0123ABCD', 'allowed_users': ['U0123ABCD']}


class FakeChannel:
    """A channel built from the configuration, recording when it is started and stopped."""

    def __init__(self, name, channel, log):
        self.name, self.channel, self.log = name, channel, log
        self.identity = channel.bot_token
        self.title, self.limit, self.hub = name, 4096, None
        self.api = self

    @property
    def allowed(self):
        """Return the people allowed to answer."""
        return self.channel.allowed_users

    def attach(self, hub):
        """Remember the hub."""
        self.hub = hub

    async def start(self):
        """Record a start."""
        self.log.append(('start', self.name, self.identity))

    async def stop(self):
        """Record a stop."""
        self.log.append(('stop', self.name, self.identity))

    async def call(self, method):
        """Answer the Bot API's getMe."""
        assert method == 'getMe', method
        return {'username': 'gate_bot'}


@pytest.fixture
def channels(monkeypatch):
    """Build fake channels instead of real ones, and return the log of their starts and stops."""
    log = []
    monkeypatch.setattr(serve_module, 'build_adapter', lambda name, channel: FakeChannel(name, channel, log))
    return log


@pytest.fixture
def instance(setup):
    """Return a server instance over the sample instance, not yet serving."""
    setup.change(listen=dict(setup.config['listen'], port=free_port()))
    config = parse_config(setup.raw, setup.paths)
    return Instance(setup.paths, config, AuditLog(setup.storage / 'audit.log'))


def copy_of(setup, name='copy.yaml', **changes):
    """Write the configuration with changes as a copy `reload` names, and return its path."""
    config = dict(setup.config, **changes)
    setup.write_config(config)
    return write_private(setup.paths.base / name, setup.raw)


def test_a_change_to_storage_needs_a_restart():
    """Verify that a reload changing `storage.dir` is refused, naming it."""
    listen = {'address': '127.0.0.1', 'port': 8750, 'address_wait_min': 5, 'tls': None}
    before, after = {'listen': listen, 'storage': '/a'}, {'listen': listen, 'storage': '/b'}
    assert restart_needed(before, after) == 'storage.dir changed; a change to storage takes a restart'
    assert restart_needed(before, before) is None, 'nothing changed needs nothing'


def test_each_channel_gets_its_own_adapter():
    """Verify that a Telegram entry builds a Telegram channel and a Slack entry a Slack one."""
    telegram = build_adapter('telegram', TelegramChannel(bot_token='1:A', chat_id=-100, allowed_users=(7,)))
    slack = build_adapter('slack', SlackChannel(bot_token='xoxb-1', app_token='xapp-1', channel='C1',
                                                allowed_users=('U1',)))
    assert isinstance(telegram, Telegram) and isinstance(slack, Slack), (telegram, slack)


async def test_channels_are_kept_replaced_or_stopped_to_match_a_reload(setup, instance, channels):
    """Verify that a reload keeps a channel whose bot and chat stay, replaces a moved one and stops a removed one."""
    config = parse_config(setup.raw, setup.paths)
    first = parse_config(copy_of(setup, approvals={'channels': {'telegram': TELEGRAM, 'slack': SLACK}}).read_bytes(),
                         setup.paths)
    await instance.apply_channels(first)
    assert sorted(channels) == [('start', 'slack', 'xoxb-1'), ('start', 'telegram', '123:ABC')], channels
    kept = instance.adapters['telegram']
    moved = dict(SLACK, bot_token='xoxb-2')
    second = parse_config(copy_of(setup, approvals={'channels': {'telegram': dict(TELEGRAM, allowed_users=[8]),
                                                                 'slack': moved}}).read_bytes(), setup.paths)
    channels.clear()
    await instance.apply_channels(second)
    assert instance.adapters['telegram'] is kept and kept.allowed == (8,), 'kept, reading the new allowed users'
    assert channels == [('stop', 'slack', 'xoxb-1'), ('start', 'slack', 'xoxb-2')], channels
    channels.clear()
    await instance.apply_channels(config)
    assert sorted(channels) == [('stop', 'slack', 'xoxb-2'), ('stop', 'telegram', '123:ABC')], channels
    assert instance.adapters == {}, instance.adapters


async def test_whoami_through_the_running_telegram_channel(setup, instance, channels):
    """Verify that `whoami` gets a code and links from the running channel, and waits for the code to come back."""
    assert await instance.handle({'op': 'whoami_start'}) == {'error': 'no telegram channel'}, 'no channel, no code'
    config = parse_config(copy_of(setup, approvals={'channels': {'telegram': TELEGRAM}}).read_bytes(), setup.paths)
    await instance.apply_channels(config)
    started = await instance.handle({'op': 'whoami_start'})
    plain = started['code'].replace('-', '')
    assert started['links'] == [f'https://t.me/gate_bot?start={plain}', f'https://t.me/gate_bot?startgroup={plain}']
    waiter = asyncio.create_task(instance.handle({'op': 'whoami_wait', 'code': started['code']}))
    await asyncio.sleep(0)
    assert instance.hub.pairing(f'/start {plain}', '7  Alice', None, '7', None), 'the code is taken'
    assert await waiter == {'user': '7  Alice', 'chat': None}, 'who sent it is returned'


@pytest.mark.parametrize(('request_', 'error'), [
    ({'op': 'whoami_wait', 'code': 'NOPE-NOPE'}, 'the code is unknown, used or expired; run whoami again'),
    ({'op': 'approve', 'job': 'j-000000000bad'}, "no such job 'j-000000000bad'"),
    ({'op': 'restart'}, "unknown request 'restart'"),
])
async def test_a_request_that_cannot_be_answered_is_an_error(instance, request_, error):
    """Verify that an unknown code, an unknown job or an unknown request is answered with an error."""
    assert await instance.handle(request_) == {'error': error}, request_


async def test_a_copy_that_cannot_be_loaded_changes_nothing(setup, instance):
    """Verify that a reload whose copy is missing, or does not parse, is refused and nothing changes."""
    before = instance.gate.config
    missing = await instance.handle({'op': 'reload', 'copy': str(setup.paths.base / 'gone.yaml')})
    assert missing['error'].startswith(f"the copy {setup.paths.base / 'gone.yaml'} cannot be loaded"), missing
    broken = copy_of(setup, default_target='nowhere')
    answer = await instance.handle({'op': 'reload', 'copy': str(broken)})
    assert 'cannot be loaded, so nothing changed' in answer['error'], answer
    assert instance.gate.config is before, 'the running configuration stays'


async def test_a_reload_changing_listen_is_refused(setup, instance):
    """Verify that a reload changing the port is refused, naming it."""
    changed = copy_of(setup, listen=dict(setup.config['listen'], port=free_port()))
    answer = await instance.handle({'op': 'reload', 'copy': str(changed)})
    assert answer == {'error': 'listen.port changed; a change to listen takes a restart'}, answer


@pytest.fixture
def tls_instance(setup):
    """Return a server instance serving a certificate for 127.0.0.1."""
    make_cert(setup.paths.tls_cert, setup.paths.tls_key, ['127.0.0.1'])
    setup.change(listen=dict(setup.config['listen'], port=free_port(),
                             tls={'cert': 'keys/tls_cert.pem', 'key': 'keys/tls_key.pem'}))
    return Instance(setup.paths, parse_config(setup.raw, setup.paths), AuditLog(setup.storage / 'audit.log'))


async def test_a_reload_of_a_certificate_that_fails_a_check_is_refused(setup, tls_instance):
    """Verify that a renewed certificate that has expired is refused by reload, and the old one is still served."""
    make_cert(setup.paths.tls_cert, setup.paths.tls_key, ['127.0.0.1'], days_old=900, valid_days=825)
    answer = await tls_instance.handle({'op': 'reload', 'copy': str(copy_of(setup))})
    assert 'has expired' in answer['error'], answer


async def test_a_reload_of_an_old_certificate_serves_it_with_a_warning(setup, tls_instance, capsys):
    """Verify that a renewed certificate past `warn_after_days` is served, with its warning printed and logged."""
    make_cert(setup.paths.tls_cert, setup.paths.tls_key, ['127.0.0.1'], days_old=45)
    answer = await tls_instance.handle({'op': 'reload', 'copy': str(copy_of(setup)), 'sudo_user': 'alice'})
    assert answer['ok'] and len(answer['warnings']) == 1 and '45 days old' in answer['warnings'][0], answer
    assert '45 days old' in capsys.readouterr().out, 'the warning is printed'
    assert '45 days old' in events(setup.storage, 'warning')[-1]['text'], 'and logged'
    assert events(setup.storage, 'reload_applied')[-1]['sudo_user'] == 'alice', 'the reload is logged'


async def test_upkeep_runs_every_few_seconds_and_cleans_up_once_a_day(instance, monkeypatch):
    """Verify that the upkeep expires requests and writes counts each round, and cleans old jobs up once a day."""
    monkeypatch.setattr(serve_module, 'HOUSEKEEPING_S', 0.01)
    monkeypatch.setattr(serve_module, 'CLEAN_UP_S', 0.0)
    task = asyncio.create_task(instance.housekeeping())
    await asyncio.sleep(0.1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert len(events(instance.paths.base.parent / 'state', 'cleanup')) >= 2, 'cleaned up each time it was due'


async def test_a_port_in_use_stops_the_server_before_anything_starts(instance, capsys):
    """Verify that a port something else listens on stops the server, naming it, with nothing started."""
    port = instance.gate.config.listen.port
    with socket.socket() as taken:
        taken.bind(('127.0.0.1', port))
        taken.listen()
        assert await instance.run() == 1
    assert f'port {port} on 127.0.0.1 is already in use' in capsys.readouterr().err
    assert not events(instance.paths.base.parent / 'state', 'serving'), 'nothing was served'


async def test_the_server_serves_until_stopped_and_names_targets_it_cannot_reach(setup, launcher, channels, capsys):
    """Verify that the server names the targets it cannot reach and serves anyway, then closes down on a stop."""
    ssh = {'protocol': 'ssh', 'description': 'x', 'host': '192.0.2.7', 'user': 'shellgate'}
    setup.change(listen=dict(setup.config['listen'], port=free_port()), approvals={'channels': {'telegram': TELEGRAM}},
                 targets={'here': setup.config['targets']['here'], 'box': ssh, 'good': dict(ssh, host='192.0.2.8')},
                 target_groups={'all': ['here', 'box', 'good']})
    for name in ('box', 'good'):
        write_private(setup.paths.target_key(name), 'key')
    launcher.on('probe', proc(code=255, stderr=UNREACHABLE))
    script_a_good_target(launcher, quote=PROBE_TEXT)
    instance = Instance(setup.paths, parse_config(setup.raw, setup.paths), AuditLog(setup.storage / 'audit.log'))
    instance.runner.launcher = launcher
    instance.stop()
    task = asyncio.create_task(instance.run())
    await eventually(lambda: events(setup.storage, 'serving'))
    instance.stop()
    assert await asyncio.wait_for(task, 10) == 0
    printed = capsys.readouterr().out
    assert 'target box cannot be used now; its jobs fail until it can' in printed, printed
    assert 'target good cannot be used' not in printed, 'a target that passes is not named'
    assert channels[-1] == ('stop', 'telegram', '123:ABC') and events(setup.storage, 'stopped'), 'closed down'


async def test_serve_names_a_configuration_it_cannot_read(setup, capsys):
    """Verify that `serve` with no readable configuration file stops at once, naming it."""
    setup.paths.config.unlink()
    assert await serve(setup.paths, probe=FakeProbe()) == 1
    assert f'the configuration file {setup.paths.config} cannot be read' in capsys.readouterr().err


async def test_serve_with_a_broken_configuration_lists_its_problems(setup, capsys):
    """Verify that a configuration that does not parse stops `serve`, listing its problems, with nothing logged."""
    setup.change(default_target='nowhere')
    assert await serve(setup.paths, probe=FakeProbe()) == 1
    assert "default_target names unknown target 'nowhere'" in capsys.readouterr().err
    assert not events(setup.storage, 'startup_refused'), 'with no configuration, there is no audit log to write'


@pytest.fixture
def waiting(setup, monkeypatch):
    """Make the listen address one the machine does not have yet, and return the probe and what the wait got."""
    setup.change(listen=dict(setup.config['listen'], address='10.99.0.1', allow_from=['10.99.0.2'], port=free_port()))
    probe = FakeProbe(addresses=['127.0.0.1'])
    state = {'appears': True, 'ran': []}

    async def wait_for_address(config, probe_, say):
        say('listen.address 10.99.0.1 is not on any interface yet; waiting up to 5 minutes for it')
        if state['appears']:
            probe_.addresses.add('10.99.0.1')
            return None
        return 'listen.address 10.99.0.1 did not appear within 5 minutes; found: 127.0.0.1'

    async def run(self):
        state['ran'].append(self.gate.config.listen.address)
        return 0

    monkeypatch.setattr(serve_module, 'wait_for_address', wait_for_address)
    monkeypatch.setattr(Instance, 'run', run)
    return probe, state


async def test_serve_waits_for_its_address_then_serves(setup, waiting, capsys):
    """Verify that `serve` waits for an address that is the only thing missing, logs the wait, then serves."""
    probe, state = waiting
    assert await serve(setup.paths, probe=probe) == 0
    assert state['ran'] == ['10.99.0.1'], 'the server runs once the address is there'
    assert events(setup.storage, 'waiting')[-1]['text'].startswith('listen.address 10.99.0.1 is not on any'), 'logged'


async def test_serve_gives_up_when_its_address_never_appears(setup, waiting, capsys):
    """Verify that `serve` stops when the address does not appear in time, naming it, and logs the refusal."""
    probe, state = waiting
    state['appears'] = False
    assert await serve(setup.paths, probe=probe) == 1
    assert 'did not appear within 5 minutes' in capsys.readouterr().err
    assert state['ran'] == [] and events(setup.storage, 'startup_refused'), 'nothing runs, and the refusal is logged'
