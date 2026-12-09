"""Tests for the approval channels, with Telegram's and Slack's services replaced by fakes."""
# pylint: disable=redefined-outer-name,protected-access
import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from shell_gate import approvals
from shell_gate.approvals import ChannelError, Hub, identity, missing_extra, render
from shell_gate.audit import AuditLog
from shell_gate.config import Channel
from shell_gate.gate import Gate
from shell_gate.serve import Instance as Running
from shell_gate.slack import Slack
from shell_gate.telegram import Telegram, TelegramApi, links, read_token, whoami_alone
from tests.conftest import eventually

TOKEN = 'agent-vm'
CHAT = -100123
ALICE = {'id': 111, 'first_name': 'Alice', 'last_name': 'Smith', 'username': 'alice'}
MALLORY = {'id': 999, 'first_name': 'Mallory'}


class FakeTelegram:
    """Telegram's Bot API, in memory: records every call and serves queued updates."""

    def __init__(self):
        self.calls = []
        self.updates = []
        self.fail = set()
        self.next_id = 100

    def handler(self, request):
        """Answer one API call."""
        method = request.url.path.rsplit('/', 1)[1]
        params = json.loads(request.content or b'{}')
        self.calls.append((method, params))
        if method in self.fail:
            return httpx.Response(200, json={'ok': False, 'description': 'Bad Request: chat not found'})
        if method == 'getMe':
            return httpx.Response(200, json={'ok': True, 'result': {'username': 'gate_bot'}})
        if method == 'getUpdates':
            batch, self.updates = self.updates, []
            return httpx.Response(200, json={'ok': True, 'result': batch})
        if method == 'sendMessage':
            self.next_id += 1
            return httpx.Response(200, json={'ok': True, 'result': {'message_id': self.next_id}})
        return httpx.Response(200, json={'ok': True, 'result': True})

    async def waiting(self, request):
        """Answer like a long poll: an empty getUpdates waits a moment first."""
        if request.url.path.endswith('/getUpdates') and not self.updates:
            await asyncio.sleep(0.05)
        return self.handler(request)

    def api(self):
        """A Bot API client that talks to this fake."""
        return TelegramApi('123:secret', httpx.AsyncClient(transport=httpx.MockTransport(self.waiting)))

    def sent(self, method):
        """The parameters of every call of one method."""
        return [params for name, params in self.calls if name == method]


class FakeSlack:
    """Slack's web and Socket Mode clients, in memory."""

    def __init__(self):
        self.calls = []
        self.socket_mode_request_listeners = []
        self.fail_connect = False

    def __getattr__(self, method):
        async def call(**params):
            self.calls.append((method, params))
            if params.get('channel') == 'BROKEN':
                raise RuntimeError('refused')
            return {'ts': f'{len(self.calls)}.0'}
        return call

    async def connect(self):
        """Connect, or fail as asked."""
        if self.fail_connect:
            raise OSError('no network')

    async def close(self):
        """Disconnect."""

    async def send_socket_mode_response(self, response):
        """Acknowledge an envelope."""
        self.calls.append(('ack', {'envelope_id': response.envelope_id}))


TELEGRAM = {'telegram': {'bot_token': '123:secret', 'chat_id': CHAT, 'allowed_users': [111]}}
SLACK = {'slack': {'bot_token': 'xoxb-1', 'app_token': 'xapp-1', 'channel': 'C1', 'allowed_users': ['U1']}}


async def wire(instance, **changes):
    """A gate with both channels listed, their services faked, its hub wired in before the gate starts."""
    telegram, slack = FakeTelegram(), FakeSlack()
    config = instance.config(approvals={'channels': {**TELEGRAM, **SLACK}}, **changes)
    config.storage_dir.mkdir(mode=0o700, exist_ok=True)
    gate = Gate(config, AuditLog(config.storage_dir / 'audit.log'), systemd=False)
    hub = Hub(lambda: gate, gate.audit)

    def build(channel, owner):
        if channel.name == 'telegram':
            return Telegram(channel, owner, telegram.api())
        return Slack(channel, owner, slack, slack)

    await hub.apply(gate.config.channels, build)
    gate.notify_approval, gate.settle_approval = hub.announce, hub.settle
    await gate.start()
    return SimpleNamespace(gate=gate, hub=hub, telegram=telegram, slack=slack, build=build)


@pytest.fixture
async def wired(instance):
    """A wired gate, stopped at the end of the test."""
    made = await wire(instance)
    yield made
    await made.gate.stop()
    await made.hub.stop()


async def ask(gate, args=None, cmd='sample.manual'):
    """A waiting request, returned as its job."""
    answer = await gate.run_command(TOKEN, cmd, args or {}, f'k-{time.time_ns()}', None, 5, 0)
    return gate.store.jobs[answer['job_id']]


def press(job, user=None, chat=CHAT, action='a'):
    """A Telegram button press."""
    user = user or ALICE
    return {'update_id': 1, 'callback_query': {'id': 'q1', 'from': user, 'data': f'{action}:{job.id}',
                                               'message': {'message_id': 101, 'chat': {'id': chat}}}}


async def settled(gate):
    """Wait for every channel edit the gate started."""
    await asyncio.gather(*gate.settling)


async def test_request_reaches_every_channel(wired):
    """Verify that a request names the token, command, target and arguments, with both buttons, on each channel."""
    job = await ask(wired.gate)
    text = wired.telegram.sent('sendMessage')[0]['text']
    assert f'Approval request {job.id}' in text and 'from agent-vm' in text and 'command: sample.manual' in text
    buttons = wired.telegram.sent('sendMessage')[0]['reply_markup']['inline_keyboard'][0]
    assert [b['text'] for b in buttons] == ['Approve', 'Reject'], buttons
    slack_post = [params for method, params in wired.slack.calls if method == 'chat_postMessage'][0]
    assert slack_post['blocks'][0]['text']['type'] == 'plain_text', 'Slack never reads the request as formatting'
    assert set(job.state['messages']) == {'telegram', 'slack'}, job.state['messages']
    assert wired.gate.approval_where() == 'waiting for approval on Slack, Telegram or the gate machine'


async def test_approve_on_telegram(wired):
    """Verify that an allowed user's Approve runs the job, and every channel's message shows who decided."""
    job = await ask(wired.gate)
    channel = wired.hub.adapters['telegram']
    await channel.handle(press(job))
    assert wired.telegram.sent('answerCallbackQuery')[-1]['text'] == f'{job.id}: running'
    status = await wired.gate.wait_job(TOKEN, job.id, 10, 5)
    assert status['status'] == 'succeeded', status
    await settled(wired.gate)
    edited = wired.telegram.sent('editMessageText')[-1]
    assert 'Approved by Alice Smith (telegram user 111)' in edited['text'], edited
    assert edited['reply_markup'] == {'inline_keyboard': []}, 'the buttons stop working'
    assert any(method == 'chat_update' for method, _ in wired.slack.calls), 'the Slack message is edited too'
    await channel.handle(press(job))
    assert 'is already succeeded' in wired.telegram.sent('answerCallbackQuery')[-1]['text'], 'a button works once'


async def test_strangers_and_other_chats(wired):
    """Verify that someone not allowed is refused and logged, and messages from other chats are only counted."""
    job = await ask(wired.gate)
    channel = wired.hub.adapters['telegram']
    await channel.handle(press(job, user=MALLORY))
    assert 'not allowed' in wired.telegram.sent('answerCallbackQuery')[-1]['text']
    assert job.status == 'pending_approval', 'the job still waits'
    before = len(wired.telegram.calls)
    await channel.handle(press(job, chat=555))
    await channel.handle({'update_id': 2, 'message': {'chat': {'id': 555}, 'from': MALLORY, 'text': 'hi'}})
    assert len(wired.telegram.calls) == before, 'no reply to anything from outside the chat'
    wired.hub.flush(time.monotonic() + 3601)
    log = [json.loads(row) for row in (wired.gate.config.storage_dir / 'audit.log').read_text().splitlines()]
    dropped = [entry for entry in log if entry['event'] == 'dropped_messages']
    assert dropped and dropped[0]['count'] == 2 and dropped[0]['senders'] == 2, dropped
    assert any(entry['event'] == 'ignored_answer' and entry['user'] == '999' for entry in log), 'logged by ID'
    for _ in range(70):
        wired.hub.answer('telegram', job.id, True, '999', 'Mallory')
    assert wired.hub.answer('telegram', job.id, True, '999', 'Mallory') is None, 'past 60 a minute, no reply'


async def test_reject_with_reason_by_reply(wired):
    """Verify that a reply to a request from an allowed user rejects it with that reason, and a Reject button too."""
    job = await ask(wired.gate)
    message_id = job.state['messages']['telegram']['ref']['message_id']
    reply = {'update_id': 3, 'message': {'message_id': 7, 'chat': {'id': CHAT}, 'from': ALICE,
                                         'text': 'not during business hours',
                                         'reply_to_message': {'message_id': message_id}}}
    await wired.hub.adapters['telegram'].handle(reply)
    status = await wired.gate.wait_job(TOKEN, job.id, 0, 0)
    assert status['status'] == 'rejected' and 'not during business hours' in status['reason'], status
    other = await ask(wired.gate)
    await wired.hub.adapters['telegram'].handle(press(other, action='r'))
    assert other.status == 'rejected', other.status
    chatting = {'update_id': 4, 'message': {'chat': {'id': CHAT}, 'from': ALICE, 'text': 'just chatting'}}
    await wired.hub.adapters['telegram'].handle(chatting)
    await wired.hub.adapters['telegram'].handle({'update_id': 5})
    await wired.hub.adapters['telegram'].handle(press(other, action='x'))


async def test_cut_requests_approve_on_the_gate(instance):
    """Verify that a value over 300 characters is cut, with no Approve button, and a crafted Approve is refused."""
    schema = instance.sample / 'echo' / 'command.yaml'
    schema.write_text(schema.read_text().replace("'^[a-z0-9 -]{1,40}$'", "'^.+$'"))
    wired = await wire(instance, command_overrides={'execution': {'commands': {'sample.echo': 'manual'}}})
    job = await ask(wired.gate, {'text': 'x' * 4500 + '\u202e'}, 'sample.echo')
    sent = wired.telegram.sent('sendMessage')[-1]
    assert '[cut: 4,501 characters in all]' in sent['text'] and len(sent['text']) <= 4096, sent['text'][-300:]
    assert [b['text'] for b in sent['reply_markup']['inline_keyboard'][0]] == ['Reject'], 'no Approve button'
    await wired.hub.adapters['telegram'].handle(press(job))
    assert 'approve' in wired.telegram.sent('answerCallbackQuery')[-1]['text'] and job.status == 'pending_approval'
    long = render(job, 200, 30)
    assert long.text.count('[cut:') >= 1 and not long.approvable and len(long.text) <= 200, long.text
    await wired.gate.stop()
    await wired.hub.stop()


async def test_withdraw_expire_restart(wired):
    """Verify that withdrawal, expiry and a restart each edit the request's messages and end the job."""
    withdrawn = await ask(wired.gate)
    await wired.gate.cancel_job(TOKEN, withdrawn.id, {'by': 'token agent-vm'})
    await settled(wired.gate)
    assert 'withdrawn by the agent' in wired.telegram.sent('editMessageText')[-1]['text']
    expiring = await ask(wired.gate)
    wired.gate._end_waiting(expiring, 'expired', 'nobody approved or rejected it within 30 minutes', {})
    await settled(wired.gate)
    assert 'Expired at' in wired.telegram.sent('editMessageText')[-1]['text']
    waiting = await ask(wired.gate)
    await wired.gate.stop()
    second = Gate(wired.gate.config, wired.gate.audit, systemd=False)
    hub = Hub(lambda: second, second.audit)
    await hub.apply(second.config.channels, wired.build)
    second.settle_approval = hub.settle
    await second.start()
    await settled(second)
    assert second.store.jobs[waiting.id].status == 'cancelled', 'an approval never carries over a restart'
    assert 'the server restarted' in wired.telegram.sent('editMessageText')[-1]['text']
    await second.stop()
    await hub.stop()


async def test_moved_channel_and_failures(wired, monkeypatch):
    """Verify that a moved channel's messages are left as they are, and a failed delivery is logged loudly."""
    job = await ask(wired.gate)
    moved = {'telegram': Channel('telegram', {'bot_token': '123:secret', 'chat_id': 42}, ('111',))}
    await wired.hub.apply(moved, wired.build)
    before = len(wired.telegram.sent('editMessageText'))
    await wired.gate.cancel_job(TOKEN, job.id, {'by': 'test'})
    await settled(wired.gate)
    assert len(wired.telegram.sent('editMessageText')) == before, 'a moved channel is never edited again'
    wired.telegram.fail.update({'sendMessage', 'editMessageText'})
    failed = await ask(wired.gate)
    assert 'telegram' not in failed.state['messages'] and failed.status == 'pending_approval', failed.state
    failed.state['messages']['telegram'] = {'ref': {'message_id': 1}, 'identity': wired.hub.adapters['telegram']
                                            .identity, 'approvable': True, 'text': 'x'}
    await wired.gate.cancel_job(TOKEN, failed.id, {'by': 'test'})
    await settled(wired.gate)
    log = (wired.gate.config.storage_dir / 'audit.log').read_text()
    assert 'not delivered' in log and 'not updated' in log, 'each failure is logged'
    monkeypatch.setattr(approvals.importlib.util, 'find_spec', lambda name: None)
    assert missing_extra('slack') == "uv tool install 'shell-gate-mcp[slack]'"


async def test_slack_flow(wired):
    """Verify that Slack's buttons approve, Reject opens a text box whose reason rejects, and strangers are dropped."""
    slack = wired.hub.adapters['slack']
    job = await ask(wired.gate)
    approve = {'type': 'block_actions', 'user': {'id': 'U1', 'name': 'bob'}, 'channel': {'id': 'C1'},
               'trigger_id': 't1', 'actions': [{'action_id': 'approve', 'value': job.id}]}
    await slack._request(wired.slack, SimpleNamespace(envelope_id='e1', type='interactive', payload=approve))
    assert ('ack', {'envelope_id': 'e1'}) in wired.slack.calls, 'every envelope is acknowledged'
    assert job.status in ('running', 'succeeded'), job.status
    other = await ask(wired.gate)
    await slack.handle('interactive', {**approve, 'actions': [{'action_id': 'reject', 'value': other.id}]})
    assert [m for m, _ in wired.slack.calls][-1] == 'views_open', 'Reject opens a text box'
    submit = {'type': 'view_submission', 'user': {'id': 'U1', 'name': 'bob'}, 'view': {
        'private_metadata': other.id, 'state': {'values': {'reason': {'reason': {'value': 'too risky'}}}}}}
    await slack.handle('interactive', submit)
    assert other.status == 'rejected' and 'too risky' in other.result['reason'], other.result
    third = await ask(wired.gate)
    await slack.handle('interactive', {**approve, 'user': {'id': 'U9'}, 'actions': [
        {'action_id': 'reject', 'value': third.id}]})
    assert third.status == 'pending_approval', 'someone not allowed gets no text box and decides nothing'
    calls = len(wired.slack.calls)
    await slack.handle('interactive', {**approve, 'channel': {'id': 'C9'}})
    await slack.handle('events_api', {'event': {'type': 'message', 'channel': 'D1', 'user': 'U7'}})
    await slack.handle('events_api', {'event': {'type': 'message', 'channel': 'C1', 'user': 'U7'}})
    await slack.handle('interactive', {'type': 'shortcut'})
    await slack.handle('hello', {})
    await slack.handle('interactive', {**approve, 'actions': [{'action_id': 'other', 'value': third.id}]})
    assert len(wired.slack.calls) == calls, 'nothing from another channel gets a reply'
    assert wired.hub.dropped['slack'][0] == 2, wired.hub.dropped
    slack.channel = 'BROKEN'
    await slack._request(wired.slack, SimpleNamespace(envelope_id='e2', type='interactive', payload={
        **approve, 'channel': {'id': 'BROKEN'}, 'actions': [{'action_id': 'approve', 'value': 'j-000000000000'}]}))
    assert 'channel_error' in (wired.gate.config.storage_dir / 'audit.log').read_text()


async def test_slack_start_failure(make_gate):
    """Verify that a channel that cannot connect is logged loudly, and the server carries on."""
    gate = await make_gate(approvals={'channels': SLACK})
    fake = FakeSlack()
    fake.fail_connect = True
    hub = Hub(lambda: gate, gate.audit)
    await hub.apply(gate.config.channels, lambda channel, owner: Slack(channel, owner, fake, fake))
    assert 'cannot start' in (gate.config.storage_dir / 'audit.log').read_text()
    await hub.stop()


async def test_telegram_polling(wired):
    """Verify that the channel reads updates by long polling, and a failed poll is logged and retried."""
    channel = wired.hub.adapters['telegram']
    job = await ask(wired.gate)
    wired.telegram.updates = [{**press(job), 'update_id': 50}]
    await eventually(lambda: job.status != 'pending_approval')
    assert job.status != 'pending_approval', 'the update was read'
    await eventually(lambda: any(p.get('offset') == 51 for p in wired.telegram.sent('getUpdates')))
    assert any(p.get('offset') == 51 for p in wired.telegram.sent('getUpdates')), 'the offset moves on'
    wired.telegram.fail.add('getUpdates')
    await asyncio.sleep(0.2)
    assert 'getUpdates' in (wired.gate.config.storage_dir / 'audit.log').read_text()
    assert channel.username == 'gate_bot'


async def test_pairing(wired):
    """Verify that a pairing code from any chat completes once, printing the sender and the group."""
    pairing = wired.hub.start_pairing()
    raw = pairing.code.replace('-', '')
    assert links('gate_bot', pairing.code) == [f'https://t.me/gate_bot?start={raw}',
                                               f'https://t.me/gate_bot?startgroup={raw}']
    waiting = asyncio.get_running_loop().create_task(wired.hub.wait_pairing(pairing.code))
    channel = wired.hub.adapters['telegram']
    await channel.handle({'update_id': 9, 'message': {'chat': {'id': -5, 'type': 'group', 'title': 'Ops'},
                                                      'from': ALICE, 'text': f'/start@gate_bot {raw}'}})
    found = approvals.describe_pairing(await waiting)
    assert found == ['111  Alice Smith (@alice)', '-5  Ops'], found
    assert await wired.hub.wait_pairing(pairing.code) is None, 'the code works once'
    stale = wired.hub.start_pairing()
    stale.expires = 0
    assert not wired.hub.paired(f'/start {stale.code}', ALICE, {}), 'an expired code is refused'


async def test_whoami_without_server():
    """Verify that whoami alone ignores every message without its code, even one sent first, and prints the sender."""
    fake = FakeTelegram()
    said = []
    fake.updates = [{'update_id': 1, 'message': {'from': MALLORY, 'chat': {'id': 1}, 'text': 'first!'}}]
    original = fake.handler

    def handler(request):
        response = original(request)
        if said and not fake.updates and len(said) == 3:
            code = said[0].split()[1].replace('-', '').rstrip('.')
            fake.updates = [{'update_id': 2, 'message': {'from': MALLORY, 'chat': {'id': 2}, 'text': 'hello'}},
                            {'update_id': 3, 'message': {'from': ALICE, 'chat': {'id': 3, 'type': 'private'},
                                                         'text': f'/start {code}'}}]
            said.append('queued')
        return response

    fake.handler = handler
    api = TelegramApi('t', httpx.AsyncClient(transport=httpx.MockTransport(fake.waiting)))
    lines = await whoami_alone('t', said.append, api, wait_s=5)
    assert lines == ['111  Alice Smith (@alice)'], (lines, said)
    expired = await whoami_alone('t', print, FakeTelegram().api(), wait_s=0)
    assert expired is None


def test_tokens_and_identity():
    """Verify that whoami reads only bot_token, and a channel's identity changes when it moves."""
    assert read_token({'approvals': {'channels': {'telegram': {'bot_token': 'abc', 'allowed_users': []}}}}) == 'abc'
    assert read_token({'approvals': {}}) is None and read_token(None) is None
    one = Channel('telegram', {'bot_token': 'a', 'chat_id': 1}, ('1',))
    assert identity(one) == identity(Channel('telegram', {'bot_token': 'a', 'chat_id': 1}, ('2',))), \
        'a change of allowed_users is not a move'
    assert identity(one) != identity(Channel('telegram', {'bot_token': 'a', 'chat_id': 2}, ('1',)))


async def test_api_errors():
    """Verify that a failed API call names the method and never the token."""
    def broken(request):
        raise httpx.ConnectError('down', request=request)
    api = TelegramApi('123:secret', httpx.AsyncClient(transport=httpx.MockTransport(broken)))
    with pytest.raises(ChannelError) as caught:
        await api.call('getMe')
    assert 'getMe' in str(caught.value) and 'secret' not in str(caught.value)
    await api.close()


async def test_control_whoami(wired, instance):
    """Verify that whoami through a running server pairs through its Telegram channel."""
    running = Running(instance.paths, wired.gate.config, wired.gate.audit)
    running.gate, running.hub = wired.gate, wired.hub
    started = await running.control({'op': 'whoami_start'})
    raw = started['code'].replace('-', '')
    waiting = asyncio.get_running_loop().create_task(running.control({'op': 'whoami_wait', 'code': started['code']}))
    await asyncio.sleep(0.05)
    start_message = {'chat': {'id': 111, 'type': 'private'}, 'from': ALICE, 'text': f'/start {raw}'}
    await wired.hub.adapters['telegram'].handle({'update_id': 9, 'message': start_message})
    assert (await waiting)['lines'] == ['111  Alice Smith (@alice)']
    assert 'error' in await running.control({'op': 'whoami_wait', 'code': 'NOPE-NOPE'})
    del wired.hub.adapters['telegram']
    assert await running.control({'op': 'whoami_start'}) == {'error': 'no telegram channel'}
