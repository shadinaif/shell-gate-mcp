"""Approval channels: how a request is shown, and the hub that sends it and checks every answer."""
import asyncio
import inspect
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from shell_gate.audit import AuditLog, RefusalCap, utc_stamp
from shell_gate.escape import escape
from shell_gate.jobs import Job
from shell_gate.packs.schema import compact

VALUE_CUT = 300
PAIRING_S = 300.0
CODE_LETTERS = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


class Adapter(Protocol):
    """One channel, such as Telegram or Slack, behind one interface."""

    name: str
    title: str
    limit: int
    identity: str

    @property
    def allowed(self) -> tuple[str, ...]:
        """Return the IDs of the people allowed to answer."""

    def attach(self, hub: 'Hub') -> None:
        """Remember the hub answers go to.

        Args:
            hub: The hub that takes the answers.
        """

    async def start(self) -> None:
        """Start reading the channel."""

    async def stop(self) -> None:
        """Stop reading the channel."""

    async def post(self, job_id: str, text: str, approve: bool) -> Any:
        """Post a request and return a handle to its message.

        Args:
            job_id: The job asking for approval; the buttons carry it.
            text: The request as people read it.
            approve: Whether to show Approve; Reject is always shown.

        Returns:
            The handle `edit` takes.
        """

    async def edit(self, handle: Any, text: str) -> None:
        """Edit a request's message, removing its buttons.

        Args:
            handle: The handle `post` returned.
            text: The new text.
        """


def _value(value: Any) -> tuple[str, bool]:
    """Return an argument value as a message shows it, escaped and cut, and whether it was cut.

    Args:
        value: The argument value.

    Returns:
        The value as shown, and whether it was cut.
    """
    text = value if isinstance(value, str) else compact(value)
    if len(text) <= VALUE_CUT:
        return escape(text), False
    return f'{escape(text[:VALUE_CUT])} [cut: {len(text):,} characters]', True


def render(job: Job, limit: int) -> tuple[str, bool]:
    """Return a request's message, escaped and cut to fit, and whether it may be approved in the channel.

    Args:
        job: The job waiting for approval.
        limit: The most characters the channel's messages hold.

    Returns:
        The message, and False when part of it was cut, so it may only be rejected there.
    """
    state = job.state
    lines = [f'shell-gate: approval needed for {state.id}', f'from {state.token}', f'command: {state.cmd}',
             f'target: {state.target_name}', 'args:']
    cut = False
    for name, value in (state.args or {}).items():
        shown, was_cut = _value(value)
        cut = cut or was_cut
        lines.append(f'  {escape(str(name))}: {shown}')
    if cut:
        lines.append(f'Approve it on the gate machine with shell-gate approve {state.id}, after shell-gate pending '
                     'shows it whole.')
    text = '\n'.join(lines)
    if len(text) > limit:
        note = ('\n[cut to fit: {missing:,} characters missing; approve it on the gate machine with '
                f'shell-gate approve {state.id}]')
        room = limit - len(note.format(missing=len(text)))
        kept = text[:max(room, 0)]
        text = kept + note.format(missing=len(text) - len(kept))
        cut = True
    return text, not cut


def status_line(job: Job) -> str:
    """Return the line every message about a decided job is edited to show.

    Args:
        job: The decided job.

    Returns:
        Who decided and where, or how the job ended.
    """
    state = job.state
    approval = state.approval or {}
    when = utc_stamp(approval.get('time') or state.ended or time.time())
    if approval.get('decision') == 'approved' and state.status != 'cancelled':
        return f"approved by {approval['by']} on {approval['where']} at {when}"
    if state.status == 'rejected':
        return f'{state.reason} at {when}'
    if state.status == 'expired':
        return f'expired: {state.reason}'
    return f'{state.status}: {state.reason}'


@dataclass
class _Post:
    channel: str
    identity: str
    handle: Any
    text: str


@dataclass
class _Pairing:
    code: str
    expires: float
    future: asyncio.Future[dict[str, Any]] = field(default_factory=lambda: asyncio.get_running_loop().create_future())


class Hub:  # pylint: disable=too-many-instance-attributes
    """Sends requests to every channel, checks every answer, and keeps every message in step."""

    def __init__(self, *, audit: AuditLog, gate: Any, clock: Callable[[], float] = time.time) -> None:
        """Start with no channel; `apply` gives it its channels.

        Args:
            audit: The audit log every request, answer and refusal goes to.
            gate: The gate that decides a job once an answer holds.
            clock: Returns the time answers and pairing codes are timed by; tests replace it.
        """
        self.audit = audit
        self.gate = gate
        self.clock = clock
        self.adapters: dict[str, Adapter] = {}
        self.posts: dict[str, list[_Post]] = {}
        self.caps: dict[str, RefusalCap] = {}
        self.dropped_count: dict[str, int] = {}
        self.dropped_senders: dict[str, set[str]] = {}
        self.hour_start: float | None = None
        self.pairings: dict[str, _Pairing] = {}

    def apply(self, adapters: dict[str, Adapter]) -> None:
        """Use these channels from now on; a channel removed or moved is never edited or read again.

        Args:
            adapters: The channels to use, by name.
        """
        self.adapters = dict(adapters)
        for adapter in adapters.values():
            adapter.attach(self)

    def _cap(self, channel: str) -> RefusalCap:
        """Return the cap on logged ignored answers of a channel, making it on first use.

        Args:
            channel: The channel name.

        Returns:
            The channel's cap.
        """
        if channel not in self.caps:
            self.caps[channel] = RefusalCap(self.audit, 'answer_ignored', key='user', clock=self.clock)
        return self.caps[channel]

    async def announce(self, job: Job) -> None:
        """Send a request to every channel, logging where it went and every channel that could not be reached.

        Args:
            job: The job waiting for approval.
        """
        sent = []
        for name, adapter in self.adapters.items():
            text, approvable = render(job, adapter.limit)
            try:
                handle = await adapter.post(job.state.id, text, approvable)
            except Exception as error:  # pylint: disable=broad-exception-caught
                self.audit.try_write('delivery_failed', job=job.state.id, channel=name, error=str(error))
                self.gate.console(f'the request {job.state.id} could not be sent to {name}: {error}')
                continue
            self.posts.setdefault(job.state.id, []).append(_Post(name, adapter.identity, handle, text))
            sent.append(name)
        if sent:
            self.audit.try_write('sent', job=job.state.id, channels=sent)

    async def settle(self, job: Job) -> None:
        """Edit every message about a decided job on the channels it went to, unless they were removed or moved.

        Args:
            job: The decided job.
        """
        line = status_line(job)
        for post in self.posts.pop(job.state.id, []):
            adapter = self.adapters.get(post.channel)
            if adapter is None or adapter.identity != post.identity:
                continue
            try:
                await adapter.edit(post.handle, f'{post.text}\n\n{line}')
            except Exception as error:  # pylint: disable=broad-exception-caught
                self.audit.try_write('delivery_failed', job=job.state.id, channel=post.channel, error=str(error))

    async def answer(self, channel: str, *, user_id: str, user_name: str, job_id: str, approve: bool,
                     reason: str | None, reply: Callable[[str], Any]) -> None:
        """Check an answer from a channel, and decide the job when it holds.

        Args:
            channel: The channel the answer came from.
            user_id: The sender's ID in that channel, checked against its allowed users.
            user_name: The sender's name, for the audit log and the edited messages.
            job_id: The job answered.
            approve: Whether the answer approves; else it rejects.
            reason: Why the job was rejected, for the agent; None when no reason was given.
            reply: Answers the sender in the channel, with a function or a coroutine function.
        """
        adapter = self.adapters.get(channel)
        if adapter is None:
            return
        if str(user_id) not in {str(user) for user in adapter.allowed}:
            if self._cap(channel).refuse(str(user_id), channel=channel, reason='not allowed', job=job_id):
                await _call(reply, 'you may not answer requests here')
            return
        job = self.gate.store.get(job_id)
        if job is None:
            await _call(reply, f'no such job {job_id}')
            return
        if job.state.status != 'pending_approval':
            self.audit.try_write('answer_ignored', job=job_id, channel=channel, user=str(user_id),
                                 reason='already decided')
            await _call(reply, f'{job_id} is {await self.gate.decide(job_id, approve, who="", where="")}')
            return
        if approve and not render(job, adapter.limit)[1]:
            await _call(reply, f'this request was cut to fit; approve it on the gate machine with '
                               f'shell-gate approve {job_id}')
            return
        outcome = await self.gate.decide(job_id, approve, who=f'{user_id} ({user_name})', where=channel,
                                         reason=reason)
        await _call(reply, outcome)

    def dropped(self, channel: str, sender: str) -> None:
        """Count a message from outside a channel's configured chat; nothing else is done with it.

        Args:
            channel: The channel name.
            sender: The sender's ID.
        """
        if self.hour_start is None:
            self.hour_start = self.clock()
        self.dropped_count[channel] = self.dropped_count.get(channel, 0) + 1
        self.dropped_senders.setdefault(channel, set()).add(str(sender))

    def flush(self) -> None:
        """Write the counts that are due: answers past their cap each minute, dropped messages each hour."""
        for cap in self.caps.values():
            cap.flush()
        if self.hour_start is not None and self.clock() - self.hour_start >= 3600:
            for channel, count in self.dropped_count.items():
                self.audit.try_write('dropped', channel=channel, count=count,
                                     senders=len(self.dropped_senders.get(channel, ())))
            self.dropped_count, self.dropped_senders, self.hour_start = {}, {}, None

    def start_pairing(self) -> str:
        """Start a `whoami` run and return its code, which works once, for 5 minutes.

        Returns:
            The code, as `XXXX-XXXX`.
        """
        code = ''.join(secrets.choice(CODE_LETTERS) for _ in range(8))
        shown = f'{code[:4]}-{code[4:]}'
        self.pairings[code] = _Pairing(code=code, expires=self.clock() + PAIRING_S)
        return shown

    def pairing(self, text: str, user: str, chat: str | None, user_id: str, chat_id: str | None) -> bool:
        """Take a `/start` message holding a waiting run's code; return whether it was one.

        Args:
            text: The message's text.
            user: The sender, as `ID  Name (@username)`.
            chat: The group, as `ID  Title`, when the message came from one; None otherwise.
            user_id: The sender's ID, for the audit log.
            chat_id: The chat's ID, for the audit log; None when there is none.

        Returns:
            True when the message held a live code, which it then uses up.
        """
        words = text.split()
        if len(words) != 2 or not words[0].split('@')[0] == '/start':
            return False
        found = self.pairings.get(words[1].replace('-', '').upper())
        if found is None or found.future.done() or self.clock() > found.expires:
            return False
        found.future.set_result({'user': user, 'chat': chat})
        self.audit.try_write('whoami', user_id=user_id, chat_id=chat_id)
        return True

    async def wait_pairing(self, code: str, timeout_s: float) -> dict[str, Any]:
        """Wait for the message holding a code, and return who sent it, and from which group.

        Args:
            code: The code `whoami` printed, with or without its dash.
            timeout_s: Seconds to wait this time; the code lives on until it expires.

        Returns:
            The sender as `ID  Name (@username)`, and the group as `ID  Title`, or None for a private chat.

        Raises:
            LookupError: When the code is unknown, used or expired.
            TimeoutError: When no message holds it within `timeout_s`.
        """
        key = code.replace('-', '').upper()
        found = self.pairings.get(key)
        if found is None or self.clock() > found.expires:
            self.pairings.pop(key, None)
            raise LookupError('the code is unknown, used or expired; run whoami again')
        try:
            return await asyncio.wait_for(asyncio.shield(found.future), timeout_s)
        finally:
            if found.future.done() or self.clock() > found.expires:
                self.pairings.pop(key, None)


async def _call(reply: Callable[[str], Any], text: str) -> None:
    """Send a reply, whether the channel answers with a function or a coroutine function.

    Args:
        reply: Answers the sender in the channel.
        text: The reply.
    """
    result = reply(text)
    if inspect.isawaitable(result):
        await result
