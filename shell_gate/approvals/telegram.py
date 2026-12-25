"""The Telegram channel: a bot reached through long polling, outgoing connections only."""
import asyncio
import hashlib
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import Any

from shell_gate.approvals.hub import CODE_LETTERS, PAIRING_S, Hub
from shell_gate.config import TelegramChannel

RETRY_S = 5.0
POLL_S = 25


class TelegramApi:
    """The Bot API over HTTPS."""

    def __init__(self, token: str, client: Any = None) -> None:
        """Use the Bot API of one bot.

        Args:
            token: The bot's token.
            client: The HTTP client; None makes one whose timeout outlasts a long poll.
        """
        import httpx  # pylint: disable=import-outside-toplevel
        self.base = f'https://api.telegram.org/bot{token}/'
        self.client = client or httpx.AsyncClient(timeout=POLL_S + 15)

    async def call(self, method: str, **params: Any) -> Any:
        """Call a Bot API method and return its result, raising with the API's own description.

        Args:
            method: The Bot API method.
            **params: The method's parameters, sent as JSON.

        Returns:
            The method's `result`.

        Raises:
            RuntimeError: When the API refuses the call, with its description.
        """
        response = await self.client.post(self.base + method, json=params)
        data = response.json()
        if not data.get('ok'):
            raise RuntimeError(f"Telegram refused {method}: {data.get('description', response.status_code)}")
        return data['result']


def person(sender: dict[str, Any]) -> str:
    """Return a sender as `ID  Name (@username)`, for a person to check it is them.

    Args:
        sender: The `from` of a message or button press.

    Returns:
        The ID, the name, and the username when there is one.
    """
    name = ' '.join(part for part in (sender.get('first_name'), sender.get('last_name')) if part)
    username = f" (@{sender['username']})" if sender.get('username') else ''
    return f"{sender.get('id')}  {name}{username}".rstrip()


def group_of(chat: dict[str, Any]) -> str | None:
    """Return a group's ID and title, when a message came from one.

    Args:
        chat: The `chat` of a message.

    Returns:
        The ID and title of a group or supergroup, or None for a private chat.
    """
    if chat.get('type') in ('group', 'supergroup'):
        return f"{chat.get('id')}  {chat.get('title', '')}".rstrip()
    return None


class Telegram:
    """Posts requests with Approve and Reject buttons in the configured chat, and reads answers from there only."""

    name = 'telegram'
    title = 'Telegram'
    limit = 4096

    def __init__(self, channel: TelegramChannel, api: Any = None) -> None:
        """Set up the channel; nothing is read until it starts.

        Args:
            channel: The channel's settings from `config.yaml`.
            api: The Bot API client; None makes one from the bot token.
        """
        self.channel = channel
        self.api = api or TelegramApi(channel.bot_token)
        self.identity = hashlib.sha256(f'{channel.bot_token}\n{channel.chat_id}'.encode()).hexdigest()
        self.hub: Hub | None = None
        self.messages: dict[int, str] = {}
        self.task: asyncio.Task[None] | None = None

    @property
    def allowed(self) -> tuple[str, ...]:
        """Return the IDs of the people allowed to answer."""
        return tuple(str(user) for user in self.channel.allowed_users)

    def attach(self, hub: Hub) -> None:
        """Remember the hub answers go to.

        Args:
            hub: The hub that takes the answers.
        """
        self.hub = hub

    async def start(self) -> None:
        """Start long polling."""
        self.task = asyncio.ensure_future(self._poll())

    async def stop(self) -> None:
        """Stop polling."""
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def _poll(self) -> None:
        offset = 0
        failing = False
        while True:
            try:
                updates = await self.api.call('getUpdates', offset=offset, timeout=POLL_S,
                                              allowed_updates=['message', 'callback_query'])
                failing = False
            except Exception as error:  # pylint: disable=broad-exception-caught
                if not failing and self.hub is not None:
                    self.hub.audit.try_write('channel_failed', channel=self.name, error=str(error))
                    self.hub.gate.console(f'the Telegram channel cannot be reached: {error}')
                failing = True
                await asyncio.sleep(RETRY_S)
                continue
            for update in updates:
                offset = max(offset, int(update['update_id']) + 1)
                await self.handle(update)

    async def post(self, job_id: str, text: str, approve: bool) -> tuple[int, int]:
        """Post a request as plain text, with Reject, and Approve when it may be approved here.

        Args:
            job_id: The job asking for approval; the buttons carry it.
            text: The request as people read it.
            approve: Whether to show Approve; Reject is always shown.

        Returns:
            The message's chat ID and message ID, which `edit` takes.
        """
        buttons = [{'text': 'Approve', 'callback_data': f'approve:{job_id}'}] if approve else []
        buttons.append({'text': 'Reject', 'callback_data': f'reject:{job_id}'})
        sent = await self.api.call('sendMessage', chat_id=self.channel.chat_id, text=text,
                                   reply_markup={'inline_keyboard': [buttons]})
        message_id = int(sent['message_id'])
        self.messages[message_id] = job_id
        return self.channel.chat_id, message_id

    async def edit(self, handle: tuple[int, int], text: str) -> None:
        """Edit a request's message and remove its buttons.

        Args:
            handle: The message's chat ID and message ID, as `post` returned them.
            text: The new text.
        """
        chat_id, message_id = handle
        await self.api.call('editMessageText', chat_id=chat_id, message_id=message_id, text=text[:self.limit],
                            reply_markup={'inline_keyboard': []})

    async def handle(self, update: dict[str, Any]) -> None:
        """Take one update: a button press or a reply in the configured chat, a pairing code, or else drop it.

        Args:
            update: The update, as `getUpdates` returned it.
        """
        hub = self.hub
        assert hub is not None
        press = update.get('callback_query')
        if press:
            sender = press.get('from', {})
            chat = press.get('message', {}).get('chat', {})
            if chat.get('id') != self.channel.chat_id:
                hub.dropped(self.name, str(sender.get('id')))
                return
            action, _, job_id = str(press.get('data', '')).partition(':')

            async def answer_press(text: str) -> None:
                """Answer the button press with a short notice only its sender sees.

                Args:
                    text: The notice, cut to the 200 characters Telegram allows.
                """
                await self.api.call('answerCallbackQuery', callback_query_id=press['id'], text=text[:200])

            await hub.answer(self.name, user_id=str(sender.get('id')), user_name=person(sender).split('  ', 1)[-1],
                             job_id=job_id, approve=action == 'approve', reason=None, reply=answer_press)
            return
        message = update.get('message')
        if not message:
            return
        sender = message.get('from', {})
        chat = message.get('chat', {})
        text = str(message.get('text', ''))
        if text.startswith('/start') and hub.pairing(text, person(sender), group_of(chat), str(sender.get('id')),
                                                     str(chat.get('id')) if group_of(chat) else None):
            return
        if chat.get('id') != self.channel.chat_id:
            hub.dropped(self.name, str(sender.get('id')))
            return
        replied = (message.get('reply_to_message') or {}).get('message_id')
        if replied in self.messages and text:
            async def answer_reply(words: str) -> None:
                """Answer the reply with a message in the chat.

                Args:
                    words: The message.
                """
                await self.api.call('sendMessage', chat_id=self.channel.chat_id, text=words,
                                    reply_to_message_id=message.get('message_id'))

            await hub.answer(self.name, user_id=str(sender.get('id')), user_name=person(sender).split('  ', 1)[-1],
                             job_id=self.messages[replied], approve=False, reason=text, reply=answer_reply)


async def whoami_alone(api: Any, say: Callable[[str], Any], clock: Callable[[], float] = time.time,
                       sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> dict[str, Any]:
    """Pair with a code when no running server reads the bot: print the code and links, wait for it, 5 minutes.

    Args:
        api: The Bot API client.
        say: Prints one line for the person.
        clock: Returns the time the 5 minutes count by; tests replace it.
        sleep: Unused: the long poll does the waiting.

    Returns:
        The sender as `person` shows them, the group as `group_of` shows it, and their two IDs.

    Raises:
        TimeoutError: When nobody sends the code within 5 minutes.
    """
    del sleep
    me = await api.call('getMe')
    code = ''.join(secrets.choice(CODE_LETTERS) for _ in range(8))
    say(f'code: {code[:4]}-{code[4:]}')
    say(f"https://t.me/{me['username']}?start={code}")
    say(f"https://t.me/{me['username']}?startgroup={code}")
    deadline = clock() + PAIRING_S
    offset = 0
    while clock() < deadline:
        updates = await api.call('getUpdates', offset=offset, timeout=int(min(POLL_S, max(1, deadline - clock()))),
                                 allowed_updates=['message'])
        for update in updates:
            offset = max(offset, int(update.get('update_id', 0)) + 1)
            message = update.get('message') or {}
            words = str(message.get('text', '')).split()
            if len(words) == 2 and words[0].split('@')[0] == '/start' and words[1].replace('-', '').upper() == code:
                return {'user': person(message.get('from', {})), 'chat': group_of(message.get('chat', {})),
                        'user_id': str(message.get('from', {}).get('id')),
                        'chat_id': str(message.get('chat', {}).get('id'))}
    raise TimeoutError('the code expired after 5 minutes; run whoami again')


def read_token(raw: bytes) -> str | None:
    """Return the bot token from a configuration's `telegram` entry, whatever else that entry lacks.

    Args:
        raw: The bytes of `config.yaml`.

    Returns:
        The token, or None when the file holds none that can be read.
    """
    from shell_gate.yamlio import YamlError, loads  # pylint: disable=import-outside-toplevel
    try:
        data = loads(raw)
    except YamlError:
        return None
    try:
        token = data['approvals']['channels']['telegram']['bot_token']
    except (KeyError, TypeError):
        return None
    return str(token) if token else None
