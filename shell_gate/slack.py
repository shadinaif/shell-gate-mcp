"""The Slack channel: an app reached through Socket Mode, outgoing connections only."""
from __future__ import annotations

from typing import Any

from shell_gate.approvals import ChannelError, Hub, identity
from shell_gate.config import Channel

LIMIT = 3000


class Slack:
    """Requests with Approve and Reject buttons in the configured channel; a rejection reason in a text box."""

    name = 'slack'
    limit = LIMIT

    def __init__(self, channel: Channel, hub: Hub, web: Any = None, socket: Any = None) -> None:
        self.hub = hub
        self.channel = str(channel.settings['channel'])
        self.identity = identity(channel)
        if web is None:  # pragma: no cover - the real clients are replaced by fakes in the tests
            from slack_sdk.socket_mode.aiohttp import SocketModeClient  # pylint: disable=import-outside-toplevel
            from slack_sdk.web.async_client import AsyncWebClient  # pylint: disable=import-outside-toplevel
            web = AsyncWebClient(token=str(channel.settings['bot_token']))
            socket = SocketModeClient(app_token=str(channel.settings['app_token']), web_client=web)
        self.web = web
        self.socket = socket

    async def start(self) -> None:
        """Connect out through Socket Mode and listen for answers."""
        self.socket.socket_mode_request_listeners.append(self._request)
        try:
            await self.socket.connect()
        except Exception as error:  # pylint: disable=broad-exception-caught
            raise ChannelError(f'Socket Mode: {type(error).__name__}') from error

    async def stop(self) -> None:
        """Disconnect."""
        await self.socket.close()

    async def _request(self, client: Any, request: Any) -> None:
        from slack_sdk.socket_mode.response import SocketModeResponse  # pylint: disable=import-outside-toplevel
        await client.send_socket_mode_response(SocketModeResponse(envelope_id=request.envelope_id))
        try:
            await self.handle(request.type, request.payload)
        except ChannelError as error:
            self.hub.audit.try_write('channel_error', channel=self.name, error=str(error))

    async def _call(self, method: str, **params: Any) -> Any:
        try:
            return await getattr(self.web, method)(**params)
        except Exception as error:  # pylint: disable=broad-exception-caught
            response = getattr(error, 'response', None)
            detail = response.get('error') if response is not None and hasattr(response, 'get') else None
            raise ChannelError(f'{method}: {detail or type(error).__name__}') from error

    async def handle(self, kind: str, payload: dict[str, Any]) -> None:
        """One event: a button, a rejection's text box, or a message, which is dropped unless it is ours."""
        if kind == 'events_api':
            event = payload.get('event') or {}
            if event.get('type') == 'message' and event.get('channel') != self.channel and not event.get('bot_id'):
                self.hub.drop(self.name, str(event.get('user')))
            return
        if kind != 'interactive':
            return
        user = payload.get('user') or {}
        user_id, name = str(user.get('id')), str(user.get('name') or user.get('username') or user.get('id'))
        if payload.get('type') == 'view_submission':
            view = payload.get('view') or {}
            values = (view.get('state') or {}).get('values') or {}
            reason = ((values.get('reason') or {}).get('reason') or {}).get('value')
            reply = self.hub.answer(self.name, str(view.get('private_metadata')), False, user_id, name, reason)
            if reply:
                await self._call('chat_postEphemeral', channel=self.channel, user=user_id, text=reply)
            return
        if payload.get('type') != 'block_actions':
            return
        if (payload.get('channel') or {}).get('id') != self.channel:
            self.hub.drop(self.name, user_id)
            return
        action = (payload.get('actions') or [{}])[0]
        job_id = str(action.get('value'))
        if action.get('action_id') == 'reject' and self.hub.allowed(self.name, user_id):
            await self._call('views_open', trigger_id=payload.get('trigger_id'), view=_reject_view(job_id))
            return
        if action.get('action_id') not in ('approve', 'reject'):
            return
        reply = self.hub.answer(self.name, job_id, action.get('action_id') == 'approve', user_id, name)
        if reply:
            await self._call('chat_postEphemeral', channel=self.channel, user=user_id, text=reply)

    async def send(self, text: str, approvable: bool, job_id: str) -> dict[str, Any]:
        """Post a request as plain text, with Approve only when it is shown whole, and Reject always."""
        buttons = [{'type': 'button', 'action_id': 'approve', 'value': job_id, 'style': 'primary',
                    'text': {'type': 'plain_text', 'text': 'Approve'}}] if approvable else []
        buttons.append({'type': 'button', 'action_id': 'reject', 'value': job_id, 'style': 'danger',
                        'text': {'type': 'plain_text', 'text': 'Reject'}})
        blocks = [{'type': 'section', 'text': {'type': 'plain_text', 'text': text, 'emoji': False}},
                  {'type': 'actions', 'elements': buttons}]
        sent = await self._call('chat_postMessage', channel=self.channel, text=text, blocks=blocks)
        return {'ts': sent['ts']}

    async def edit(self, ref: dict[str, Any], text: str) -> None:
        """Replace a request's text, its buttons removed so they stop working."""
        shown = text[:LIMIT]
        await self._call('chat_update', channel=self.channel, ts=ref['ts'], text=shown,
                         blocks=[{'type': 'section', 'text': {'type': 'plain_text', 'text': shown, 'emoji': False}}])


def _reject_view(job_id: str) -> dict[str, Any]:
    return {
        'type': 'modal', 'callback_id': 'reject', 'private_metadata': job_id,
        'title': {'type': 'plain_text', 'text': 'Reject request'},
        'submit': {'type': 'plain_text', 'text': 'Reject'},
        'blocks': [{'type': 'input', 'block_id': 'reason', 'optional': True,
                    'label': {'type': 'plain_text', 'text': f'Why reject {job_id}?'},
                    'element': {'type': 'plain_text_input', 'action_id': 'reason'}}],
    }
