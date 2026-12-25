"""Tests for approval channels: how a request is shown, the hub that checks every answer, Telegram and Slack."""
# pylint: disable=redefined-outer-name,unused-argument,use-implicit-booleaness-not-comparison
import asyncio
import json

import httpx
import pytest

from shell_gate.approvals.hub import Hub, render
from shell_gate.approvals.slack import Slack
from shell_gate.approvals.telegram import Telegram, TelegramApi, read_token, whoami_alone
from shell_gate.config import SlackChannel, TelegramChannel
from tests.helpers import events, eventually
from tests.unit.rigs import GateRig


class FakeAdapter:
    """A channel that records what the hub posts and edits."""

    def __init__(self, name='telegram', title='Telegram', limit=4096, allowed=('7',), identity='one'):
        self.name, self.title, self.limit, self.allowed, self.identity = name, title, limit, allowed, identity
        self.posts, self.edits = [], []
        self.fail = False
        self.hub = None

    def attach(self, hub):
        """Remember the hub that answers go to."""
        self.hub = hub

    async def start(self):
        """Start nothing."""

    async def stop(self):
        """Stop nothing."""

    async def post(self, job_id, text, approve):
        """Record a request message."""
        if self.fail:
            raise OSError('the service cannot be reached')
        self.posts.append((job_id, text, approve))
        return len(self.posts)

    async def edit(self, handle, text):
        """Record an edit."""
        self.edits.append((handle, text))


@pytest.fixture
def rig(setup, launcher, clock):
    """Return a gate with a hub wired to it, as the server wires them."""
    gate_rig = GateRig(setup, launcher, clock)
    hub = Hub(audit=gate_rig.audit, gate=gate_rig.gate, clock=clock.time)
    gate_rig.gate.notify_approval = hub.announce
    gate_rig.gate.settle_approval = hub.settle
    gate_rig.hub = hub
    return gate_rig


async def waiting(rig, args=None, cmd='sample.manual', key='manual-0001'):
    """Ask for a manual command and return its job id."""
    answer = await rig.run(cmd=cmd, args=args if args is not None else {}, request_key=key)
    assert answer['decision'] == 'pending', answer
    return answer['job_id']


async def manual_echo(rig, text, key='manual-echo-1'):
    """Ask for `sample.echo` made manual, with a given text, and return its job id."""
    rig.reload(command_overrides={'execution': {'commands': {'sample.echo': 'manual'}}})
    return await waiting(rig, {'text': text}, cmd='sample.echo', key=key)


async def test_a_request_shows_the_token_command_args_and_target(rig):
    """Verify that a request names the token that asked, and shows the exact command, arguments and target."""
    job_id = await manual_echo(rig, 'hello')
    text, approve = render(rig.store.get(job_id), limit=4096)
    assert approve, 'a short request can be approved in the channel'
    for part in ('from agent-vm', 'sample.echo', 'target: here', 'text: hello', job_id):
        assert part in text, f'{part!r} missing from {text!r}'


async def test_invisible_characters_are_escaped_in_a_request(rig):
    """Verify that the agent's words cannot disguise what a person approves."""
    job_id = await manual_echo(rig, 'safe\u202eefas\x1b[2K')
    text, _ = render(rig.store.get(job_id), limit=4096)
    assert 'safe\\u202eefas\\x1b[2K' in text and '\u202e' not in text and '\x1b' not in text, text


async def test_a_value_over_300_characters_is_cut_and_cannot_be_approved_in_the_channel(rig):
    """Verify that a long value is cut at 300 characters, with its full length, and the request has no Approve."""
    job_id = await manual_echo(rig, 'v' * 500)
    text, approve = render(rig.store.get(job_id), limit=4096)
    assert not approve, 'a cut request is approved on the gate machine only'
    assert 'v' * 300 + ' [cut: 500 characters]' in text and 'v' * 301 not in text, text
    assert 'shell-gate approve' in text, 'the message says where to approve it'


async def test_300_invisible_characters_are_not_cut(rig):
    """Verify that the cut counts the value as sent, so 300 invisible characters show whole, as 300 escapes."""
    job_id = await manual_echo(rig, '\u200b' * 300)
    text, approve = render(rig.store.get(job_id), limit=4096)
    assert approve and text.count('\\u200b') == 300, text


async def test_an_array_is_one_value_shown_as_compact_json(rig):
    """Verify that an array argument is one value, its compact JSON, cut as a whole."""
    rig.reload(command_overrides={'execution': {'commands': {'sample.items': 'manual'}}})
    job_id = await waiting(rig, {'items': ['a', 'b']}, cmd='sample.items')
    text, _ = render(rig.store.get(job_id), limit=4096)
    assert 'items: ["a","b"]' in text, text


async def test_a_message_over_the_apps_limit_is_cut_saying_how_much_is_missing(rig):
    """Verify that a request whose values are each short but whose message passes the app's limit is cut to fit."""
    job_id = await manual_echo(rig, 'w' * 250)
    text, approve = render(rig.store.get(job_id), limit=300)
    assert len(text) <= 300 and not approve, len(text)
    assert 'characters missing' in text and 'shell-gate approve' in text, text


async def test_announce_posts_everywhere_and_logs_where(rig):
    """Verify that a request goes to every channel, with Approve and Reject, and the log says where it went."""
    telegram, slack = FakeAdapter(), FakeAdapter('slack', 'Slack', identity='two')
    rig.hub.apply({'telegram': telegram, 'slack': slack})
    job_id = await waiting(rig)
    assert telegram.posts[0][0] == job_id and telegram.posts[0][2] is True, telegram.posts
    assert slack.posts and events(rig.setup.storage, 'sent')[-1]['channels'] == ['telegram', 'slack'], 'logged'


async def test_a_failed_delivery_is_logged_loudly_and_the_request_still_waits(rig):
    """Verify that a channel that cannot be reached is logged, and the request waits on the others."""
    broken, slack = FakeAdapter(), FakeAdapter('slack', 'Slack', identity='two')
    broken.fail = True
    rig.hub.apply({'telegram': broken, 'slack': slack})
    job_id = await waiting(rig)
    failed = events(rig.setup.storage, 'delivery_failed')[-1]
    assert (failed['job'], failed['channel']) == (job_id, 'telegram') and 'cannot be reached' in failed['error']
    assert slack.posts and rig.store.get(job_id).state.status == 'pending_approval', 'it still waits'
    assert any('telegram' in line for line in rig.console), 'the failure is loud on the console too'


async def test_an_answer_from_an_allowed_user_decides(rig):
    """Verify that an allowed user's Approve runs the job, and every message about it is edited."""
    telegram, slack = FakeAdapter(), FakeAdapter('slack', 'Slack', identity='two')
    rig.hub.apply({'telegram': telegram, 'slack': slack})
    job_id = await waiting(rig)
    rig.quick('approved')
    replies = []
    await rig.hub.answer('telegram', user_id='7', user_name='Alice Smith (@alice)', job_id=job_id, approve=True,
                         reason=None, reply=replies.append)
    assert rig.store.get(job_id).state.status in ('running', 'succeeded'), rig.store.get(job_id).state
    assert telegram.edits and slack.edits, 'every channel shows who decided'
    assert 'approved by 7 (Alice Smith (@alice)) on telegram' in telegram.edits[0][1], telegram.edits[0][1]
    assert replies == ['approved'], replies


async def test_an_answer_from_someone_not_allowed_is_ignored_logged_and_told(rig):
    """Verify that an answer from someone not in `allowed_users` changes nothing, is logged, and gets a reply."""
    rig.hub.apply({'telegram': FakeAdapter()})
    job_id = await waiting(rig)
    replies = []
    await rig.hub.answer('telegram', user_id='99812', user_name='mallory', job_id=job_id, approve=True, reason=None,
                         reply=replies.append)
    assert rig.store.get(job_id).state.status == 'pending_approval', 'nothing was decided'
    line = events(rig.setup.storage, 'answer_ignored')[-1]
    assert (line['user'], line['channel'], line['reason']) == ('99812', 'telegram', 'not allowed'), line
    assert replies == ['you may not answer requests here'], replies


async def test_answers_from_people_not_allowed_are_capped(rig):
    """Verify that past 60 a minute, answers from people not allowed are counted, and only logged ones get a reply."""
    rig.hub.apply({'telegram': FakeAdapter()})
    job_id = await waiting(rig)
    replies = []
    for _ in range(65):
        await rig.hub.answer('telegram', user_id='99812', user_name='m', job_id=job_id, approve=True, reason=None,
                             reply=replies.append)
    assert len(events(rig.setup.storage, 'answer_ignored')) == 60 and len(replies) == 60, len(replies)
    rig.clock.advance(61)
    rig.hub.flush()
    assert events(rig.setup.storage, 'answer_ignored_more')[-1]['count'] == 5, 'the rest are counted'


async def test_allowed_users_are_read_as_they_are_now(rig):
    """Verify that a reload adding someone lets them answer jobs already waiting, and removing someone stops them."""
    old = FakeAdapter(allowed=('7',))
    rig.hub.apply({'telegram': old})
    job_id = await waiting(rig)
    rig.hub.apply({'telegram': FakeAdapter(allowed=('8',))})
    replies = []
    await rig.hub.answer('telegram', user_id='7', user_name='a', job_id=job_id, approve=False, reason=None,
                         reply=replies.append)
    assert rig.store.get(job_id).state.status == 'pending_approval', 'a removed user is stopped at once'
    await rig.hub.answer('telegram', user_id='8', user_name='b', job_id=job_id, approve=False, reason=None,
                         reply=replies.append)
    assert rig.store.get(job_id).state.status == 'rejected', 'an added user can answer at once'


async def test_a_button_on_a_job_already_decided(rig):
    """Verify that a button pressed on a job already decided runs nothing, and the person is told its state."""
    rig.hub.apply({'telegram': FakeAdapter(allowed=('7', '8'))})
    job_id = await waiting(rig)
    await rig.hub.answer('telegram', user_id='7', user_name='alice', job_id=job_id, approve=False, reason=None,
                         reply=lambda text: None)
    replies = []
    await rig.hub.answer('telegram', user_id='8', user_name='bob', job_id=job_id, approve=True, reason=None,
                         reply=replies.append)
    assert replies == [f'{job_id} is already rejected by 7 (alice) on telegram'], replies
    assert events(rig.setup.storage, 'answer_ignored')[-1]['reason'] == 'already decided', 'logged'
    assert not rig.launcher.calls, 'nothing ran'


async def test_approve_on_a_cut_request_is_refused(rig):
    """Verify that an Approve for a request cut in the channel is refused, even if a forged button sends one."""
    rig.hub.apply({'telegram': FakeAdapter()})
    job_id = await manual_echo(rig, 'v' * 500)
    replies = []
    await rig.hub.answer('telegram', user_id='7', user_name='alice', job_id=job_id, approve=True, reason=None,
                         reply=replies.append)
    assert rig.store.get(job_id).state.status == 'pending_approval', 'it waits for the gate machine'
    assert 'shell-gate approve' in replies[0], replies
    await rig.hub.answer('telegram', user_id='7', user_name='alice', job_id=job_id, approve=False, reason='no',
                         reply=replies.append)
    assert rig.store.get(job_id).state.status == 'rejected', 'Reject still works'


async def test_a_removed_or_moved_channel_is_left_as_it_is(rig):
    """Verify that a reload removing a channel, or moving it, leaves its messages unedited and ignores its answers."""
    old = FakeAdapter(identity='one')
    rig.hub.apply({'telegram': old})
    job_id = await waiting(rig)
    moved = FakeAdapter(identity='moved')
    rig.hub.apply({'telegram': moved})
    await rig.gate.decide(job_id, False, who='shellgate', where='the gate machine')
    assert old.edits == [] and moved.edits == [], 'messages of a moved channel are never edited again'


async def test_withdraw_expire_and_restart_edit_the_messages(rig):
    """Verify that a withdrawn request's messages are edited to say so."""
    telegram = FakeAdapter()
    rig.hub.apply({'telegram': telegram})
    job_id = await waiting(rig)
    await rig.gate.cancel_job('agent-vm', job_id=job_id)
    assert 'withdrawn by the agent' in telegram.edits[-1][1], telegram.edits


async def test_dropped_messages_are_counted_once_an_hour(rig):
    """Verify that messages from outside the configured chat are only counted, with one line an hour."""
    for sender in ('1', '2', '1'):
        rig.hub.dropped('telegram', sender)
    rig.clock.advance(3601)
    rig.hub.flush()
    line = events(rig.setup.storage, 'dropped')[-1]
    assert (line['channel'], line['count'], line['senders']) == ('telegram', 3, 2), line
    rig.hub.flush()
    assert len(events(rig.setup.storage, 'dropped')) == 1, 'a quiet hour writes nothing'


async def test_an_expired_request_is_edited_to_say_why(rig):
    """Verify that a request nobody answered in time has its messages edited to say it expired, and why."""
    telegram = FakeAdapter()
    rig.hub.apply({'telegram': telegram})
    await waiting(rig)
    rig.clock.advance(30 * 60 + 1)
    await rig.gate.expire_due()
    expected = '\n\nexpired: nobody approved or rejected it within 30 minutes'
    assert telegram.edits[-1][1].endswith(expected), telegram.edits


async def test_a_failed_edit_is_logged_and_the_decision_stands(rig):
    """Verify that a message that cannot be edited is logged, and the decision it would have shown still holds."""
    class Unreachable(FakeAdapter):
        """A channel whose messages cannot be edited."""

        async def edit(self, handle, text):
            """Fail to edit."""
            raise OSError('the service cannot be reached')

    rig.hub.apply({'telegram': Unreachable()})
    job_id = await waiting(rig)
    await rig.gate.decide(job_id, False, who='shellgate', where='the gate machine')
    failed = events(rig.setup.storage, 'delivery_failed')[-1]
    assert (failed['job'], failed['channel']) == (job_id, 'telegram') and 'cannot be reached' in failed['error']
    assert rig.store.get(job_id).state.status == 'rejected', 'the decision holds whatever the channel does'


async def test_an_answer_from_a_channel_no_longer_configured_is_ignored(rig):
    """Verify that an answer arriving from a channel a reload removed decides nothing and gets no reply."""
    rig.hub.apply({'telegram': FakeAdapter()})
    job_id = await waiting(rig)
    rig.hub.apply({})
    replies = []
    await rig.hub.answer('telegram', user_id='7', user_name='alice', job_id=job_id, approve=True, reason=None,
                         reply=replies.append)
    assert rig.store.get(job_id).state.status == 'pending_approval' and replies == [], 'nothing was decided'


async def test_an_answer_about_an_unknown_job_says_so(rig):
    """Verify that an allowed user answering about a job that does not exist is told so."""
    rig.hub.apply({'telegram': FakeAdapter()})
    replies = []
    await rig.hub.answer('telegram', user_id='7', user_name='alice', job_id='j-000000000bad', approve=True,
                         reason=None, reply=replies.append)
    assert replies == ['no such job j-000000000bad'], replies


@pytest.mark.parametrize('text', ['/start', '/start AAAA BBBB', '/stop ABCDEFGH', 'hello there'])
def test_only_start_with_one_code_is_a_pairing_message(rig, text):
    """Verify that a message is taken as a pairing only when it is `/start` followed by exactly one code."""
    assert rig.hub.pairing(text, user='7  alice', chat=None, user_id='7', chat_id=None) is False, text


class FakeTelegram:
    """The Bot API, faked: records every call and returns what a test scripted."""

    def __init__(self, updates=(), clock=None):
        self.calls = []
        self.updates = list(updates)
        self.clock = clock
        self.sent = 0

    async def call(self, method, **params):
        """Record a call and answer it."""
        self.calls.append((method, params))
        if method == 'getMe':
            return {'id': 42, 'username': 'gate_bot'}
        if method == 'getUpdates':
            batch, self.updates = self.updates, []
            if not batch:
                if self.clock is not None:
                    self.clock.advance(params.get('timeout', 0))
                await asyncio.sleep(0.01)
            return batch
        if method == 'sendMessage':
            self.sent += 1
            return {'message_id': 1000 + self.sent, 'chat': {'id': params['chat_id']}}
        return True

    def of(self, method):
        """Return the calls of one method."""
        return [params for name, params in self.calls if name == method]


def message(chat_id, user_id, text, chat_type='private', title=None, reply_to=None):
    """Return a Telegram update holding a message."""
    chat = {'id': chat_id, 'type': chat_type}
    if title:
        chat['title'] = title
    body = {'message_id': 9, 'chat': chat, 'text': text,
            'from': {'id': user_id, 'first_name': 'Alice', 'last_name': 'Smith', 'username': 'alice'}}
    if reply_to:
        body['reply_to_message'] = {'message_id': reply_to, 'chat': chat}
    return {'update_id': 1, 'message': body}


def press(chat_id, user_id, data):
    """Return a Telegram update holding a button press."""
    return {'update_id': 2, 'callback_query': {
        'id': 'cb-1', 'data': data, 'from': {'id': user_id, 'first_name': 'Alice', 'username': 'alice'},
        'message': {'message_id': 5, 'chat': {'id': chat_id, 'type': 'group'}}}}


@pytest.fixture
def telegram(rig):
    """Return a Telegram channel over a fake Bot API, wired to the hub."""
    api = FakeTelegram()
    channel = Telegram(TelegramChannel(bot_token='1:A', chat_id=-100, allowed_users=(7,)), api=api)
    rig.hub.apply({'telegram': channel})
    return channel, api


async def test_telegram_posts_with_buttons_as_plain_text(rig, telegram):
    """Verify that a request is sent as plain text, never formatting, with an Approve and a Reject button."""
    channel, api = telegram
    job_id = await waiting(rig)
    sent = api.of('sendMessage')[0]
    assert sent['chat_id'] == -100 and 'parse_mode' not in sent, sent
    buttons = [button['callback_data'] for row in sent['reply_markup']['inline_keyboard'] for button in row]
    assert buttons == [f'approve:{job_id}', f'reject:{job_id}'], buttons
    assert channel.limit == 4096, "Telegram's own limit"


async def test_telegram_a_cut_request_has_only_reject(rig, telegram):
    """Verify that a cut request has Reject and no Approve button."""
    _, api = telegram
    job_id = await manual_echo(rig, 'v' * 400)
    sent = api.of('sendMessage')[-1]
    buttons = [button['callback_data'] for row in sent['reply_markup']['inline_keyboard'] for button in row]
    assert buttons == [f'reject:{job_id}'], buttons


async def test_telegram_button_press_decides_and_answers_the_press(rig, telegram):
    """Verify that a press in the configured chat by an allowed user decides, and the press gets its answer."""
    channel, api = telegram
    job_id = await waiting(rig)
    await channel.handle(press(-100, 7, f'reject:{job_id}'))
    assert rig.store.get(job_id).state.status == 'rejected', rig.store.get(job_id).state
    assert api.of('answerCallbackQuery')[-1]['text'] == 'rejected', api.of('answerCallbackQuery')
    assert api.of('editMessageText'), 'the request message is edited'


async def test_telegram_a_reply_rejects_with_a_reason(rig, telegram):
    """Verify that a reply to the request message rejects it, with the reply as the reason."""
    channel, api = telegram
    job_id = await waiting(rig)
    assert api.sent == 1, 'one request message was sent'
    await channel.handle(message(-100, 7, 'not during business hours', chat_type='group', reply_to=1001))
    state = rig.store.get(job_id).state
    assert state.status == 'rejected' and 'not during business hours' in state.reason, state


async def test_telegram_drops_messages_from_outside_the_chat_silently(rig, telegram):
    """Verify that a direct message or another chat's press gets no reply and is only counted."""
    channel, api = telegram
    job_id = await waiting(rig)
    await channel.handle(message(555, 99812, 'hello bot'))
    await channel.handle(press(-200, 7, f'approve:{job_id}'))
    assert api.of('sendMessage')[1:] == [] and api.of('answerCallbackQuery') == [], 'no reply of any kind'
    assert rig.store.get(job_id).state.status == 'pending_approval', 'nothing decided'
    rig.clock.advance(3601)
    rig.hub.flush()
    assert events(rig.setup.storage, 'dropped')[-1]['count'] == 2, 'both are counted'


async def test_telegram_pairing_through_the_running_server(rig, telegram):
    """Verify that while `whoami` waits, `/start` with its code is accepted from a private chat, and nothing else."""
    channel, _ = telegram
    code = rig.hub.start_pairing()
    waiter = asyncio.create_task(rig.hub.wait_pairing(code, timeout_s=5))
    await channel.handle(message(555, 1, '/start WRONG000'))
    await channel.handle(message(555, 2, 'hi'))
    await channel.handle(message(555, 123456789, f'/start {code.replace("-", "")}'))
    found = await waiter
    assert found['user'] == '123456789  Alice Smith (@alice)' and found.get('chat') is None, found
    again = rig.hub.start_pairing()
    assert again != code, 'each run has its own code'
    with pytest.raises(LookupError):
        await rig.hub.wait_pairing(code, timeout_s=0.1)


async def test_telegram_pairing_from_a_group_prints_the_group(rig, telegram):
    """Verify that a code sent through the group link also prints the group's ID and title."""
    channel, _ = telegram
    code = rig.hub.start_pairing()
    waiter = asyncio.create_task(rig.hub.wait_pairing(code, timeout_s=5))
    await channel.handle(message(-1001234567890, 7, f'/start@gate_bot {code.replace("-", "")}', chat_type='supergroup',
                                 title='Ops approvals'))
    found = await waiter
    assert found['chat'] == '-1001234567890  Ops approvals', found
    assert events(rig.setup.storage, 'whoami')[-1]['user_id'] == '7', 'the run is logged with the IDs it printed'


async def test_telegram_pairing_expires_after_5_minutes(rig, telegram):
    """Verify that a code works for 5 minutes only."""
    channel, _ = telegram
    code = rig.hub.start_pairing()
    rig.clock.advance(301)
    await channel.handle(message(555, 7, f'/start {code.replace("-", "")}'))
    with pytest.raises(LookupError):
        await rig.hub.wait_pairing(code, timeout_s=0.1)


async def test_whoami_without_a_server(clock):
    """Verify that `whoami` alone ignores every message without its code, even one sent first, and prints the sender."""
    api = FakeTelegram()
    said = []

    async def deliver():
        await asyncio.sleep(0.05)
        code = next(line for line in said if line.startswith('code: ')).split(': ')[1].replace('-', '')
        api.updates = [message(555, 1, 'me first!'), message(555, 2, '/start WRONG123'),
                       message(555, 123456789, f'/start {code}')]

    task = asyncio.create_task(deliver())
    found = await whoami_alone(api, say=said.append, clock=clock.time)
    await task
    assert found['user'] == '123456789  Alice Smith (@alice)', found
    assert any(line.startswith('https://t.me/gate_bot?start=') for line in said), said
    assert any(line.startswith('https://t.me/gate_bot?startgroup=') for line in said), said


async def test_whoami_without_a_server_expires(clock):
    """Verify that `whoami` alone gives up after 5 minutes."""
    api = FakeTelegram(clock=clock)
    with pytest.raises(TimeoutError):
        await whoami_alone(api, say=lambda line: None, clock=clock.time)
    assert clock.now >= 1_800_000_300, 'it waits 5 minutes before giving up'


async def test_the_bot_api_is_reached_over_https_with_the_token_in_the_path():
    """Verify that the Bot API client posts JSON to the method's URL and returns its result."""
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={'ok': True, 'result': {'id': 42, 'username': 'gate_bot'}})

    api = TelegramApi('123:ABC', client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert (await api.call('getMe'))['username'] == 'gate_bot', 'the result is returned'
    assert str(seen[0].url) == 'https://api.telegram.org/bot123:ABC/getMe', seen[0].url


async def test_a_bot_api_error_is_raised():
    """Verify that a refusal by the Bot API raises with its description."""
    api = TelegramApi('123:ABC', client=httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(401, json={'ok': False, 'description': 'Unauthorized'}))))
    with pytest.raises(RuntimeError) as caught:
        await api.call('getMe')
    assert 'Unauthorized' in str(caught.value), str(caught.value)


class FakeSlackWeb:
    """Slack's Web API, faked: records every call."""

    def __init__(self):
        self.calls = []

    async def api_call(self, method, json=None):  # pylint: disable=redefined-outer-name
        """Record a call and answer it."""
        self.calls.append((method, json or {}))
        if method == 'chat.postMessage':
            return {'ok': True, 'channel': json['channel'], 'ts': f'{len(self.calls)}.0'}
        return {'ok': True}

    def of(self, method):
        """Return the calls of one method."""
        return [params for name, params in self.calls if name == method]


def action(channel, user, action_id, job_id):
    """Return a Socket Mode payload for a button press."""
    return {'type': 'block_actions', 'trigger_id': 'trig-1', 'user': {'id': user, 'username': 'alice', 'name': 'alice'},
            'channel': {'id': channel}, 'message': {'ts': '3.0'},
            'actions': [{'action_id': action_id, 'value': job_id}]}


@pytest.fixture
def slack(rig):
    """Return a Slack channel over a fake Web API, wired to the hub."""
    web = FakeSlackWeb()
    channel = Slack(SlackChannel(bot_token='xoxb-1', app_token='xapp-1', channel='C0123ABCD',
                                 allowed_users=('U0123ABCD',)), web=web)
    rig.hub.apply({'slack': channel})
    return channel, web


async def test_slack_posts_plain_text_with_buttons(rig, slack):
    """Verify that a request is posted as plain text with Approve and Reject buttons."""
    _, web = slack
    job_id = await waiting(rig)
    posted = web.of('chat.postMessage')[0]
    assert posted['channel'] == 'C0123ABCD', posted
    text_blocks = [block for block in posted['blocks'] if block['type'] == 'section']
    assert all(block['text']['type'] == 'plain_text' for block in text_blocks), 'never read as formatting'
    actions = [element['action_id'] for block in posted['blocks'] if block['type'] == 'actions'
               for element in block['elements']]
    assert actions == ['approve', 'reject'], actions
    assert json.dumps(posted).count(job_id) >= 2, 'each button carries its job'


async def test_slack_approve_and_reject_with_a_reason(rig, slack):
    """Verify that Approve decides at once, and Reject opens a text box whose reason reaches the agent."""
    channel, web = slack
    job_id = await waiting(rig)
    await channel.handle(action('C0123ABCD', 'U0123ABCD', 'reject', job_id))
    view = web.of('views.open')[-1]['view']
    assert view['private_metadata'] == job_id, view
    await channel.handle({'type': 'view_submission', 'user': {'id': 'U0123ABCD', 'username': 'alice'},
                          'view': {'private_metadata': job_id, 'callback_id': 'reject',
                                   'state': {'values': {'reason': {'reason': {'value': 'wrong instance'}}}}}})
    state = rig.store.get(job_id).state
    assert state.status == 'rejected' and 'wrong instance' in state.reason, state


async def test_slack_drops_actions_from_another_channel(rig, slack):
    """Verify that a press from outside the configured channel gets no reply and is only counted."""
    channel, web = slack
    job_id = await waiting(rig)
    await channel.handle(action('C9999', 'U0123ABCD', 'approve', job_id))
    assert web.of('chat.postEphemeral') == [] and rig.store.get(job_id).state.status == 'pending_approval', web.calls
    rig.clock.advance(3601)
    rig.hub.flush()
    assert events(rig.setup.storage, 'dropped')[-1]['channel'] == 'slack', 'counted for slack'


async def test_slack_tells_a_user_who_may_not_answer(rig, slack):
    """Verify that a press from someone not allowed is answered privately and logged."""
    channel, web = slack
    job_id = await waiting(rig)
    await channel.handle(action('C0123ABCD', 'U999', 'approve', job_id))
    assert web.of('chat.postEphemeral')[-1]['text'] == 'you may not answer requests here', web.calls
    assert events(rig.setup.storage, 'answer_ignored')[-1]['user'] == 'U999', 'logged'


async def test_telegram_polls_for_updates_until_stopped(rig, telegram, monkeypatch):
    """Verify that the channel reads updates by long polling, from the offset after the last one, until stopped."""
    channel, api = telegram
    monkeypatch.setattr('shell_gate.approvals.telegram.RETRY_S', 0.01)
    job_id = await waiting(rig)
    rig.quick('approved')
    api.updates = [dict(press(-100, 7, f'approve:{job_id}'), update_id=41)]
    await channel.start()
    await eventually(lambda: rig.store.get(job_id).state.status != 'pending_approval')
    await channel.stop()
    assert rig.store.get(job_id).state.status in ('running', 'succeeded'), 'the press read by polling decided'
    offsets = [params['offset'] for params in api.of('getUpdates')]
    assert offsets[0] == 0 and offsets[-1] == 42, offsets


async def test_telegram_stopping_a_channel_that_never_started(telegram):
    """Verify that stopping a channel that never polled, as a reload removing it before it started, does nothing."""
    channel, api = telegram
    await channel.stop()
    assert channel.task is None and api.calls == [], api.calls


async def test_telegram_unreachable_is_logged_once_and_polling_carries_on(rig, telegram, monkeypatch):
    """Verify that a Bot API that cannot be reached is logged and shown once, and polling carries on when it is back."""
    channel, api = telegram
    monkeypatch.setattr('shell_gate.approvals.telegram.RETRY_S', 0.01)
    real = api.call
    failures = [OSError('network down'), OSError('network down')]

    async def flaky(method, **params):
        if method == 'getUpdates' and failures:
            raise failures.pop()
        return await real(method, **params)

    api.call = flaky
    await channel.start()
    await eventually(lambda: not failures and api.of('getUpdates'))
    await channel.stop()
    assert [line['error'] for line in events(rig.setup.storage, 'channel_failed')] == ['network down'], 'logged once'
    assert rig.console == ['the Telegram channel cannot be reached: network down'], rig.console
    assert api.of('getUpdates'), 'polling carried on once the API was back'


async def test_telegram_updates_that_are_neither_a_press_nor_a_message_are_ignored(rig, telegram):
    """Verify that another kind of update, such as an edited message, changes nothing and gets no answer."""
    channel, api = telegram
    await channel.handle({'update_id': 3, 'edited_message': {'chat': {'id': -100}, 'text': 'changed'}})
    assert api.calls == [], api.calls


async def test_telegram_a_message_that_answers_no_request_is_ignored(rig, telegram):
    """Verify that a message in the chat that is not a reply to a request decides nothing and gets no answer."""
    channel, api = telegram
    job_id = await waiting(rig)
    posted = len(api.calls)
    await channel.handle(message(-100, 7, 'looks fine to me', chat_type='group'))
    await channel.handle(message(-100, 7, 'unrelated', chat_type='group', reply_to=1))
    assert rig.store.get(job_id).state.status == 'pending_approval' and len(api.calls) == posted, api.calls


@pytest.mark.parametrize(('raw', 'token'), [
    (b'approvals:\n  channels:\n    telegram:\n      bot_token: "123:ABC"\n', '123:ABC'),
    (b'approvals:\n  channels:\n    telegram:\n      chat_id: 1\n', None),
    (b'approvals:\n  channels:\n    telegram:\n      bot_token: ""\n', None),
    (b'approvals: [1, 2]\n', None),
    (b'listen: [unclosed\n', None),
])
def test_the_bot_token_is_read_from_whatever_the_telegram_entry_holds(raw, token):
    """Verify that `whoami` finds the bot token in a configuration that is otherwise incomplete, or says it has none."""
    assert read_token(raw) == token, raw


def test_slack_reaches_slack_through_its_own_client_by_default():
    """Verify that a Slack channel built from the configuration alone uses Slack's own Web API client with its token."""
    from slack_sdk.web.async_client import AsyncWebClient  # pylint: disable=import-outside-toplevel
    channel = Slack(SlackChannel(bot_token='xoxb-1', app_token='xapp-1', channel='C0123ABCD',
                                 allowed_users=('U0123ABCD',)))
    assert isinstance(channel.web, AsyncWebClient) and channel.web.token == 'xoxb-1', channel.web


async def test_slack_ignores_other_actions_and_other_interactions(rig, slack):
    """Verify that a button that is neither Approve nor Reject, or another kind of interaction, changes nothing."""
    channel, web = slack
    job_id = await waiting(rig)
    posted = len(web.calls)
    await channel.handle(action('C0123ABCD', 'U0123ABCD', 'details', job_id))
    await channel.handle({'type': 'shortcut', 'user': {'id': 'U0123ABCD'}, 'callback_id': 'x'})
    assert rig.store.get(job_id).state.status == 'pending_approval' and len(web.calls) == posted, web.calls
