"""Approval channels: each request brought to where the person is, every answer checked by the layer."""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from shell_gate.audit import AuditLog, RefusalCap, console
from shell_gate.config import Channel
from shell_gate.escape import escape
from shell_gate.jobs import Job
from shell_gate.schema import compact

VALUE_CUT = 300
EXTRAS = {'telegram': ('httpx',), 'slack': ('slack_sdk', 'aiohttp')}
PAIRING_S = 300
CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


class ChannelError(Exception):
    """A channel's service could not be reached or refused a call."""


class Adapter(Protocol):
    """What every channel offers the layer; it only carries messages, the layer decides."""

    name: str
    limit: int
    identity: str

    async def start(self) -> None:
        """Connect out to the service and start reading answers."""

    async def stop(self) -> None:
        """Stop reading answers."""

    async def send(self, text: str, approvable: bool, job_id: str) -> dict[str, Any]:
        """Post a request; return what is needed to edit it later."""

    async def edit(self, ref: dict[str, Any], text: str) -> None:
        """Replace a request's text, its buttons removed."""


def missing_extra(name: str) -> str | None:
    """The install command a listed channel needs, or None when its libraries are there."""
    if all(importlib.util.find_spec(module) is not None for module in EXTRAS[name]):
        return None
    return f"uv tool install 'shell-gate-mcp[{name}]'"


def identity(channel: Channel) -> str:
    """What a channel is: its tokens and its chat or channel, so a moved channel is told from the same one."""
    parts = [str(channel.settings.get(key)) for key in sorted(channel.settings)]
    return hashlib.sha256('\0'.join([channel.name, *parts]).encode()).hexdigest()[:16]


@dataclass
class Rendered:
    """A request as one channel shows it, and whether it can be approved there."""

    text: str
    approvable: bool


def render(job: Job, limit: int, expire_min: int) -> Rendered:
    """
    The exact command, arguments and target, as plain text, every value escaped and cut at 300 characters.

    Each value is counted as the agent sent it, before escaping, so a cut falls on a whole character. A request with
    a cut value, or one too long for the app's message, has no Approve button: it is approved on the gate machine.
    """
    request = job.request
    lines = [f'Approval request {job.id}', f"from {escape(request['token'])}",
             f"command: {escape(request['cmd'])}", f"target: {escape(str(request['target']))}"]
    cut = False
    args = request['args'] if isinstance(request['args'], dict) else {}
    lines.append('arguments:' if args else 'arguments: none')
    for name, value in args.items():
        text = value if isinstance(value, str) else compact(value)
        if len(text) > VALUE_CUT:
            cut = True
            shown = f'{escape(text[:VALUE_CUT])} ... [cut: {len(text):,} characters in all]'
        else:
            shown = escape(text)
        lines.append(f'  {escape(str(name))}: {shown}')
    lines.append(f'Expires {expire_min} minutes after it was asked.')
    gate_line = f'Approve it on the gate machine: shell-gate pending, then shell-gate approve {job.id}'
    if cut:
        lines.append('Some values are cut. ' + gate_line + '. Reject works here.')
    text = '\n'.join(lines)
    if len(text) > limit:
        tail = f'\n[cut: {len(text) - limit + 200:,} characters missing] {gate_line}. Reject works here.'
        text = text[:max(0, limit - len(tail))] + tail
        cut = True
    return Rendered(text, not cut)


def outcome(job: Job) -> str:
    """How a waiting request ended: who decided, where and when, or why it ended without a decision."""
    approval = job.state.get('approval') or {}
    when = approval.get('at', '')
    who = approval.get('by', '')
    if job.status == 'pending_approval':
        return ''
    decision = approval.get('decision')
    if decision == 'approved':
        text = f'Approved by {who} at {when}.'
        if job.status == 'cancelled':
            text += f" Not run: {(job.result or {}).get('reason', '')}."
        return text
    reason = (job.result or {}).get('reason', '')
    if job.status == 'rejected':
        return f'{reason[:1].upper()}{reason[1:]} (at {when}).'
    return f'{job.status.capitalize()} at {when}: {reason}.'


@dataclass
class Pairing:
    """A `shell-gate channel whoami telegram` run waiting for its code."""

    code: str
    expires: float
    found: asyncio.Future[dict[str, Any]] = field(default_factory=lambda: asyncio.get_running_loop().create_future())


def new_code() -> str:
    """A short random code, such as 4F7Q-92KD."""
    raw = ''.join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return f'{raw[:4]}-{raw[4:]}'


class Hub:
    """Every channel in use, the requests they carry, and the checks on every answer."""

    def __init__(self, gate: Callable[[], Any], audit: AuditLog) -> None:
        self.gate = gate
        self.audit = audit
        self.adapters: dict[str, Adapter] = {}
        self.ignored = RefusalCap(audit, event='ignored_answer')
        self.dropped: dict[str, tuple[int, set[str]]] = {}
        self.dropped_since = time.monotonic()
        self.pairings: dict[str, Pairing] = {}

    async def apply(self, channels: dict[str, Channel], build: Callable[[Channel, Hub], Adapter]) -> None:
        """Start the channels listed, stop those no longer listed, and restart a channel that moved."""
        for name, adapter in list(self.adapters.items()):
            wanted = channels.get(name)
            if wanted is None or identity(wanted) != adapter.identity:
                await adapter.stop()
                del self.adapters[name]
        for name, channel in channels.items():
            if name in self.adapters:
                continue
            adapter = build(channel, self)
            try:
                await adapter.start()
            except ChannelError as error:
                self._loud(name, f'cannot start: {error}')
            self.adapters[name] = adapter

    async def stop(self) -> None:
        """Stop every channel."""
        for adapter in self.adapters.values():
            await adapter.stop()
        self.adapters.clear()

    def _loud(self, channel: str, message: str) -> None:
        console(f'approval channel {channel}: {message}')
        self.audit.try_write('channel_error', channel=channel, error=message)

    async def announce(self, job: Job) -> None:
        """Send a request to every channel; a failed delivery is logged loudly and the request still waits."""
        config = self.gate().config
        messages: dict[str, Any] = {}
        for name, adapter in self.adapters.items():
            rendered = render(job, adapter.limit, config.expire_after_min)
            try:
                ref = await adapter.send(rendered.text, rendered.approvable, job.id)
            except ChannelError as error:
                self._loud(name, f'request {job.id} not delivered: {error}')
                continue
            messages[name] = {'ref': ref, 'identity': adapter.identity, 'approvable': rendered.approvable,
                              'text': rendered.text}
        job.state['messages'] = messages
        job.save_state()

    async def settle(self, job: Job) -> None:
        """Edit every message about a request that ended; a message on a removed or moved channel is left as it is."""
        for name, message in (job.state.get('messages') or {}).items():
            adapter = self.adapters.get(name)
            if adapter is None or adapter.identity != message['identity']:
                continue
            try:
                await adapter.edit(message['ref'], f"{message['text']}\n\n{outcome(job)}")
            except ChannelError as error:
                self._loud(name, f'request {job.id} not updated: {error}')

    def allowed(self, channel: str, user: str) -> bool:
        """Whether a person is in the channel's `allowed_users` as it is now, so a reload applies at once."""
        listed = self.gate().config.channels.get(channel)
        return listed is not None and user in listed.allowed_users

    def answer(self, channel: str, job_id: str, approve: bool, user: str, name: str,
               reason: str | None = None) -> str | None:
        """
        Check one answer and act on it; return what the person who pressed is told, or None for no reply.

        An answer from someone not allowed is logged one by one up to 60 a minute for each channel, then counted,
        and only the logged ones get a reply.
        """
        gate = self.gate()
        if not self.allowed(channel, user):
            logged = self.ignored.refuse(channel, '-', channel=channel, user=user, name=name, job=job_id,
                                         reason='not allowed')
            return 'You are not allowed to answer approval requests here.' if logged else None
        job = gate.store.jobs.get(job_id)
        if job is None:
            return f'No request {job_id} is waiting.'
        if job.status != 'pending_approval':
            approval = job.state.get('approval') or {}
            self.audit.try_write('ignored_answer', job=job_id, channel=channel, user=user, name=name,
                                 reason=f'already {job.status}')
            decided_by = f" by {approval['by']}" if approval.get('by') else ''
            return f'{job_id} is already {job.status}{decided_by}.'
        message = (job.state.get('messages') or {}).get(channel) or {}
        if approve and not message.get('approvable'):
            return f'This request is cut here: approve {job_id} on the gate machine, after shell-gate pending.'
        by = {'by': f'{name} ({channel} user {user})', 'channel': channel, 'user': user}
        result = gate.decide(job_id, approve, by, reason)
        return f"{job_id}: {result['status']}" + (f" ({result['reason']})" if result.get('reason') else '')

    def find(self, channel: str, ref_key: str, value: Any) -> str | None:
        """The waiting job whose message on a channel has the given reference, such as a reply's message id."""
        for job in self.gate().pending():
            message = (job.state.get('messages') or {}).get(channel)
            if message and message['ref'].get(ref_key) == value:
                return str(job.id)
        return None

    def drop(self, channel: str, sender: str) -> None:
        """Count a message from outside the configured chat; one line an hour says how many, from how many."""
        count, senders = self.dropped.get(channel, (0, set()))
        senders.add(sender)
        self.dropped[channel] = (count + 1, senders)

    def flush(self, now: float | None = None) -> None:
        """Write the hourly line of dropped messages, and the minute lines of ignored answers."""
        self.ignored.flush()
        now = time.monotonic() if now is None else now
        if now - self.dropped_since < 3600:
            return
        self.dropped_since = now
        for channel, (count, senders) in self.dropped.items():
            self.audit.try_write('dropped_messages', channel=channel, count=count, senders=len(senders))
        self.dropped.clear()

    def start_pairing(self) -> Pairing:
        """A new pairing code, which works once and for 5 minutes."""
        pairing = Pairing(new_code(), time.monotonic() + PAIRING_S)
        self.pairings[pairing.code.replace('-', '')] = pairing
        return pairing

    def paired(self, text: str, sender: dict[str, Any], chat: dict[str, Any]) -> bool:
        """Whether a message carries a waiting pairing code; it then completes that pairing, once."""
        for key, pairing in list(self.pairings.items()):
            if time.monotonic() > pairing.expires:
                del self.pairings[key]
                continue
            if key in text.replace('-', '').split() and not pairing.found.done():
                pairing.found.set_result({'sender': sender, 'chat': chat})
                return True
        return False

    async def wait_pairing(self, code: str) -> dict[str, Any] | None:
        """Wait for a pairing code's message until it expires."""
        pairing = self.pairings.get(code.replace('-', ''))
        if pairing is None:
            return None
        try:
            return await asyncio.wait_for(asyncio.shield(pairing.found), max(0.0, pairing.expires - time.monotonic()))
        except asyncio.TimeoutError:
            return None
        finally:
            self.pairings.pop(code.replace('-', ''), None)


def describe_pairing(found: dict[str, Any]) -> list[str]:
    """The lines `whoami` prints: the sender's ID, name and username, and a group's ID and title."""
    sender, chat = found['sender'], found['chat']
    name = ' '.join(str(sender.get(k)) for k in ('first_name', 'last_name') if sender.get(k))
    user = f" (@{sender['username']})" if sender.get('username') else ''
    lines = [f"{sender.get('id')}  {escape(name)}{escape(user)}"]
    if chat.get('type') in ('group', 'supergroup'):
        lines.append(f"{chat.get('id')}  {escape(str(chat.get('title', '')))}")
    return lines
