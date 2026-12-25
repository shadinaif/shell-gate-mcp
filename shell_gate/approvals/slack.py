"""The Slack channel: a Slack app reached through Socket Mode, outgoing connections only."""
import hashlib
from typing import Any

from shell_gate.approvals.hub import Hub
from shell_gate.config import SlackChannel


def _section(text: str) -> dict[str, Any]:
    """Return a Block Kit section of plain text, with no emoji shortcodes turned into pictures.

    Args:
        text: The text of the section.

    Returns:
        The section block.
    """
    return {'type': 'section', 'text': {'type': 'plain_text', 'text': text, 'emoji': False}}


class Slack:
    """Posts requests with Approve and Reject buttons in the configured channel, and reads answers from there only."""

    name = 'slack'
    title = 'Slack'
    limit = 3000

    def __init__(self, channel: SlackChannel, web: Any = None, socket: Any = None) -> None:
        """Set up the channel; nothing connects until `start`.

        Args:
            channel: The channel's settings from `config.yaml`.
            web: The Slack Web API client; None makes one from the bot token.
            socket: The Socket Mode client; None until `start` connects.
        """
        self.channel = channel
        if web is None:
            from slack_sdk.web.async_client import AsyncWebClient  # pylint: disable=import-outside-toplevel
            web = AsyncWebClient(token=channel.bot_token)
        self.web = web
        self.socket = socket
        self.identity = hashlib.sha256(
            f'{channel.bot_token}\n{channel.app_token}\n{channel.channel}'.encode()).hexdigest()
        self.hub: Hub | None = None

    @property
    def allowed(self) -> tuple[str, ...]:
        """Return the member IDs of the people allowed to answer."""
        return self.channel.allowed_users

    def attach(self, hub: Hub) -> None:
        """Remember the hub answers go to.

        Args:
            hub: The hub that takes the answers.
        """
        self.hub = hub

    async def start(self) -> None:  # pragma: no cover - needs Slack's own servers
        """Connect through Socket Mode."""
        from slack_sdk.socket_mode.aiohttp import SocketModeClient  # pylint: disable=import-outside-toplevel
        from slack_sdk.socket_mode.response import SocketModeResponse  # pylint: disable=import-outside-toplevel
        client = SocketModeClient(app_token=self.channel.app_token, web_client=self.web)

        async def listener(socket_client: Any, request: Any) -> None:
            """Acknowledge one Socket Mode request and pass on what it holds.

            Args:
                socket_client: The Socket Mode client the request came through.
                request: The request: an interaction, or an event such as a message.
            """
            await socket_client.send_socket_mode_response(SocketModeResponse(envelope_id=request.envelope_id))
            if request.type == 'interactive':
                await self.handle(request.payload)
            elif request.type == 'events_api':
                event = request.payload.get('event', {})
                if event.get('channel') != self.channel.channel and self.hub is not None and event.get('user'):
                    self.hub.dropped(self.name, str(event.get('user')))

        client.socket_mode_request_listeners.append(listener)
        await client.connect()  # type: ignore[no-untyped-call]
        self.socket = client

    async def stop(self) -> None:  # pragma: no cover - needs Slack's own servers
        """Disconnect."""
        if self.socket is not None:
            await self.socket.close()

    async def post(self, job_id: str, text: str, approve: bool) -> tuple[str, str]:
        """Post a request as plain text, with Reject, and Approve when it may be approved here.

        Args:
            job_id: The job asking for approval; the buttons carry it.
            text: The request as people read it.
            approve: Whether to show Approve; Reject is always shown.

        Returns:
            The message's channel ID and timestamp, which `edit` takes.
        """
        buttons = [{'type': 'button', 'action_id': 'approve', 'value': job_id, 'style': 'primary',
                    'text': {'type': 'plain_text', 'text': 'Approve'}}] if approve else []
        buttons.append({'type': 'button', 'action_id': 'reject', 'value': job_id, 'style': 'danger',
                        'text': {'type': 'plain_text', 'text': 'Reject'}})
        sent = await self.web.api_call('chat.postMessage', json={
            'channel': self.channel.channel, 'text': text,
            'blocks': [_section(text), {'type': 'actions', 'elements': buttons}],
        })
        return str(sent['channel']), str(sent['ts'])

    async def edit(self, handle: tuple[str, str], text: str) -> None:
        """Edit a request's message and remove its buttons.

        Args:
            handle: The message's channel ID and timestamp, as `post` returned them.
            text: The new text.
        """
        channel, ts = handle
        await self.web.api_call('chat.update', json={'channel': channel, 'ts': ts, 'text': text,
                                                     'blocks': [_section(text[:self.limit])]})

    def _reply(self, user: str) -> Any:
        """Return a function that answers a person with a message only they see.

        Args:
            user: The person's member ID.

        Returns:
            A coroutine function that sends one message to the person.
        """
        async def reply(text: str) -> None:
            """Send the message.

            Args:
                text: The message.
            """
            await self.web.api_call('chat.postEphemeral', json={'channel': self.channel.channel, 'user': user,
                                                                'text': text})
        return reply

    async def handle(self, payload: dict[str, Any]) -> None:
        """Take one interaction: a button press in the configured channel, or the reason typed for a rejection.

        Args:
            payload: The interaction's payload, as Slack sent it.
        """
        hub = self.hub
        assert hub is not None
        user = payload.get('user', {})
        user_id = str(user.get('id'))
        user_name = str(user.get('username') or user.get('name') or '')
        if payload.get('type') == 'block_actions':
            if payload.get('channel', {}).get('id') != self.channel.channel:
                hub.dropped(self.name, user_id)
                return
            for action in payload.get('actions', []):
                job_id = str(action.get('value'))
                if action.get('action_id') == 'approve':
                    await hub.answer(self.name, user_id=user_id, user_name=user_name, job_id=job_id, approve=True,
                                     reason=None, reply=self._reply(user_id))
                elif action.get('action_id') == 'reject':
                    await self._ask_reason(payload, job_id)
        elif payload.get('type') == 'view_submission':
            view = payload.get('view', {})
            values = view.get('state', {}).get('values', {})
            reason = values.get('reason', {}).get('reason', {}).get('value') or None
            await hub.answer(self.name, user_id=user_id, user_name=user_name, job_id=str(view.get('private_metadata')),
                             approve=False, reason=reason, reply=self._reply(user_id))

    async def _ask_reason(self, payload: dict[str, Any], job_id: str) -> None:
        """Open a form that asks for the reason of a rejection.

        Args:
            payload: The Reject press, whose trigger ID opens the form.
            job_id: The job being rejected; the form carries it.
        """
        await self.web.api_call('views.open', json={'trigger_id': payload.get('trigger_id'), 'view': {
            'type': 'modal', 'callback_id': 'reject', 'private_metadata': job_id,
            'title': {'type': 'plain_text', 'text': 'Reject'},
            'submit': {'type': 'plain_text', 'text': 'Reject'},
            'blocks': [{'type': 'input', 'block_id': 'reason', 'optional': True,
                        'label': {'type': 'plain_text', 'text': 'Reason, for the agent'},
                        'element': {'type': 'plain_text_input', 'action_id': 'reason'}}],
        }})
