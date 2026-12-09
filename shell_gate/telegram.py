"""The Telegram channel: a bot reached through long polling, outgoing connections only."""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from typing import Any

import httpx

from shell_gate.approvals import ChannelError, Hub, describe_pairing, identity, new_code
from shell_gate.config import Channel

API = 'https://api.telegram.org'
LIMIT = 4096
RETRY_S = 5.0


class TelegramApi:
    """The Bot API's methods, plain JSON over HTTPS."""

    def __init__(self, token: str, client: httpx.AsyncClient | None = None, base: str = API) -> None:
        self.url = f'{base}/bot{token}'
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(40.0))

    async def call(self, method: str, **params: Any) -> Any:
        """Call one method; a failure names the method and what Telegram said, never the token."""
        try:
            response = await self.client.post(f'{self.url}/{method}', json=params)
            data = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise ChannelError(f'{method}: {type(error).__name__}') from error
        if not isinstance(data, dict) or not data.get('ok'):
            description = data.get('description') if isinstance(data, dict) else None
            raise ChannelError(f'{method}: {description or "refused"}')
        return data.get('result')

    async def close(self) -> None:
        """Close the HTTP client."""
        await self.client.aclose()


class Telegram:
    """Requests with Approve and Reject buttons in the configured chat; answers only from `allowed_users`."""

    name = 'telegram'
    limit = LIMIT

    def __init__(self, channel: Channel, hub: Hub, api: TelegramApi | None = None) -> None:
        self.hub = hub
        self.chat_id = channel.settings['chat_id']
        self.api = api or TelegramApi(str(channel.settings['bot_token']))
        self.identity = identity(channel)
        self.task: asyncio.Task[None] | None = None
        self.username = ''

    async def start(self) -> None:
        """Learn the bot's name, then read updates until stopped."""
        me = await self.api.call('getMe')
        self.username = str(me.get('username', '')) if isinstance(me, dict) else ''
        self.task = asyncio.get_running_loop().create_task(self._poll())

    async def stop(self) -> None:
        """Stop reading updates."""
        if self.task is not None:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
        await self.api.close()

    async def _poll(self) -> None:
        offset = 0
        while True:
            try:
                updates = await self.api.call('getUpdates', offset=offset, timeout=25,
                                              allowed_updates=['message', 'callback_query'])
            except ChannelError as error:
                self.hub.audit.try_write('channel_error', channel=self.name, error=str(error))
                await asyncio.sleep(RETRY_S)
                continue
            for update in updates or []:
                offset = max(offset, int(update.get('update_id', 0)) + 1)
                try:
                    await self.handle(update)
                except ChannelError as error:
                    self.hub.audit.try_write('channel_error', channel=self.name, error=str(error))

    def _ours(self, chat: dict[str, Any]) -> bool:
        return str(chat.get('id')) == str(self.chat_id)

    async def handle(self, update: dict[str, Any]) -> None:
        """One update: a button pressed, a reply giving a rejection reason, a pairing code, or anything else."""
        query = update.get('callback_query')
        if isinstance(query, dict):
            await self._button(query)
            return
        message = update.get('message')
        if not isinstance(message, dict):
            return
        chat = message.get('chat') or {}
        sender = message.get('from') or {}
        text = str(message.get('text') or '')
        if text.startswith('/start') and self.hub.paired(text, sender, chat):
            await self.api.call('sendMessage', chat_id=chat.get('id'), text='Paired. Check the gate machine.')
            return
        if not self._ours(chat):
            self.hub.drop(self.name, str(sender.get('id')))
            return
        replied = message.get('reply_to_message') or {}
        job_id = self.hub.find(self.name, 'message_id', replied.get('message_id')) if replied else None
        if job_id is None or not text:
            return
        reply = self.hub.answer(self.name, job_id, False, str(sender.get('id')), _name(sender), text)
        if reply:
            await self.api.call('sendMessage', chat_id=chat.get('id'), text=reply,
                                reply_parameters={'message_id': message.get('message_id')})

    async def _button(self, query: dict[str, Any]) -> None:
        message = query.get('message') or {}
        sender = query.get('from') or {}
        if not self._ours(message.get('chat') or {}):
            self.hub.drop(self.name, str(sender.get('id')))
            return
        action, _, job_id = str(query.get('data', '')).partition(':')
        if action not in ('a', 'r') or not job_id:
            return
        reply = self.hub.answer(self.name, job_id, action == 'a', str(sender.get('id')), _name(sender))
        if reply:
            await self.api.call('answerCallbackQuery', callback_query_id=query.get('id'), text=reply[:200],
                                show_alert=True)

    async def send(self, text: str, approvable: bool, job_id: str) -> dict[str, Any]:
        """Post a request as plain text, with Approve only when it is shown whole, and Reject always."""
        buttons = [{'text': 'Approve', 'callback_data': f'a:{job_id}'}] if approvable else []
        buttons.append({'text': 'Reject', 'callback_data': f'r:{job_id}'})
        sent = await self.api.call('sendMessage', chat_id=self.chat_id, text=text,
                                   reply_markup={'inline_keyboard': [buttons]})
        return {'message_id': sent.get('message_id') if isinstance(sent, dict) else None}

    async def edit(self, ref: dict[str, Any], text: str) -> None:
        """Replace a request's text, its buttons removed so they stop working."""
        await self.api.call('editMessageText', chat_id=self.chat_id, message_id=ref.get('message_id'),
                            text=text[:LIMIT], reply_markup={'inline_keyboard': []})


def _name(sender: dict[str, Any]) -> str:
    name = ' '.join(str(sender.get(k)) for k in ('first_name', 'last_name') if sender.get(k))
    return name or str(sender.get('username') or sender.get('id'))


def links(username: str, code: str) -> list[str]:
    """The two links that send a pairing code to the bot in one tap: a private chat, and a group to pick."""
    raw = code.replace('-', '')
    return [f'https://t.me/{username}?start={raw}', f'https://t.me/{username}?startgroup={raw}']


async def whoami_alone(token: str, say: Callable[[str], None], api: TelegramApi | None = None,
                       wait_s: float = 300) -> list[str] | None:
    """
    Pair with a code when no server reads the bot: print the code and links, and wait for that exact code.

    Every other message is ignored, whoever sends it, even one sent first, so a stranger's message is never taken
    for the person's own.
    """
    telegram = api or TelegramApi(token)
    try:
        me = await telegram.call('getMe')
        code = new_code()
        say(f'Code {code}. Send it to the bot, in one tap:')
        for link in links(str(me.get('username', '')), code):
            say(f'  {link}')
        backlog = await telegram.call('getUpdates', offset=-1, timeout=0)
        offset = (int(backlog[-1]['update_id']) + 1) if backlog else 0
        deadline = asyncio.get_running_loop().time() + wait_s
        raw = code.replace('-', '')
        while asyncio.get_running_loop().time() < deadline:
            updates = await telegram.call('getUpdates', offset=offset, timeout=5, allowed_updates=['message'])
            for update in updates or []:
                offset = max(offset, int(update['update_id']) + 1)
                message = update.get('message') or {}
                if raw in str(message.get('text', '')).replace('-', '').split():
                    await telegram.call('getUpdates', offset=offset, timeout=0)
                    return describe_pairing({'sender': message.get('from') or {}, 'chat': message.get('chat') or {}})
        return None
    finally:
        await telegram.close()


def read_token(raw: Any) -> str | None:
    """The `bot_token` of the `telegram` entry, read on its own, whatever else the entry lacks."""
    try:
        token = raw['approvals']['channels']['telegram']['bot_token']
    except (KeyError, TypeError):
        return None
    return str(token) if token else None
