"""`shell-gate serve`: check everything, then serve the MCP endpoint and `control.sock` until stopped."""
from __future__ import annotations

import asyncio
import fcntl
import os
import pwd
import ssl
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

import uvicorn

from shell_gate.admin import reach_all
from shell_gate.approvals import Adapter, Hub, describe_pairing
from shell_gate.audit import AuditLog, RefusalCap, console
from shell_gate.channels import under_systemd_service
from shell_gate.config import Channel as ChannelConfig
from shell_gate.config import Config, ConfigError, parse_config
from shell_gate.control import ControlServer
from shell_gate.escape import escape
from shell_gate.gate import Gate, ago, short_args
from shell_gate.jobs import Job
from shell_gate.paths import InstancePaths
from shell_gate.server import Front, allowed, listening_socket, session_manager, tls_context
from shell_gate.startup import backup_copy, certificate_checks, check_instance, interface_addresses
from shell_gate.telegram import Telegram, links

ADDRESS_LOOK_S = 3.0
HOUSEKEEPING_S = 10.0
CLEAN_UP_S = 86400.0


def lock_storage(storage: Path) -> TextIO | None:
    """Hold the storage folder's lock for as long as the server runs; None when another server holds it."""
    handle = (storage / 'server.lock').open('a')
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def build_channel(channel: ChannelConfig, hub: Hub) -> Adapter:
    """The adapter of a listed channel."""
    if channel.name == 'telegram':
        return Telegram(channel, hub)
    from shell_gate.slack import Slack  # pylint: disable=import-outside-toplevel
    return Slack(channel, hub)


def job_line(job: Job, with_token: bool) -> str:
    """One job, the way `shell-gate jobs` and `pending` show it, its arguments escaped."""
    request = job.request
    args = short_args(request['args']) if isinstance(request['args'], dict) else str(request['args'])
    who = f"  {request['token']}" if with_token else ''
    return (f"{job.id}  {job.status}  {request['cmd']}  {request.get('target') or '-'}  "
            f"{ago(time.time() - request['requested_at'])}{who}  {escape(args)}")


class Instance:
    """A running server: its gate, its endpoint and its control socket."""

    def __init__(self, paths: InstancePaths, config: Config, audit: AuditLog) -> None:
        self.paths = paths
        self.audit = audit
        self.gate = Gate(config, audit, under_systemd_service())
        self.hub = Hub(lambda: self.gate, audit)
        self.gate.notify_approval = self.hub.announce
        self.gate.settle_approval = self.hub.settle
        self.tls: ssl.SSLContext | None = None
        self.user = pwd.getpwuid(os.getuid()).pw_name

    def _by(self, request: dict[str, Any]) -> dict[str, str]:
        by = {'by': self.user}
        if request.get('sudo_user'):
            by['sudo_user'] = str(request['sudo_user'])
        return by

    async def control(self, request: dict[str, Any]) -> dict[str, Any]:
        """One request from a command on the gate machine."""
        op = request.get('op')
        gate = self.gate
        if op == 'pending':
            return {'lines': [job_line(job, True) for job in gate.pending()]}
        if op == 'jobs':
            return {'lines': [job_line(job, True) for job in gate.all_active()]}
        if op in ('approve', 'reject'):
            return gate.decide(str(request.get('job')), op == 'approve', self._by(request), request.get('reason'))
        if op == 'cancel':
            jobs = gate.all_active() if request.get('all') else [gate.store.jobs.get(str(request.get('job')))]
            results = []
            for job in jobs:
                if job is None:
                    results.append({'job': request.get('job'), 'error': f"no such job '{request.get('job')}'"})
                    continue
                answer = await gate.cancel_job(None, job.id, self._by(request))
                results.append({'job': job.id, **answer})
            return {'results': results}
        if op == 'reload':
            return await self.reload(Path(str(request.get('copy'))), self._by(request))
        if op == 'whoami_start':
            telegram = self.hub.adapters.get('telegram')
            if not isinstance(telegram, Telegram):
                return {'error': 'no telegram channel'}
            pairing = self.hub.start_pairing()
            return {'code': pairing.code, 'links': links(telegram.username, pairing.code)}
        if op == 'whoami_wait':
            found = await self.hub.wait_pairing(str(request.get('code')))
            if found is None:
                return {'error': 'the code expired after 5 minutes, or was used; run whoami again'}
            lines = describe_pairing(found)
            self.audit.try_write('whoami', channel='telegram', found=lines, **self._by(request))
            return {'lines': lines}
        return {'error': f'unknown request {op!r}'}

    async def reload(self, copy: Path, by: dict[str, str]) -> dict[str, Any]:
        """Apply the copy `shell-gate reload` checked, never `config.yaml` itself."""
        try:
            raw = copy.read_bytes()
        except OSError as error:
            return {'error': f'the copy {copy} cannot be read: {error.strerror}; nothing changed'}
        try:
            new = parse_config(raw, self.paths)
        except ConfigError as error:
            return {'error': 'nothing changed:\n' + '\n'.join(error.problems)}
        old = self.gate.config
        refused = []
        if (new.listen.address, new.listen.port, new.listen.address_wait_min) != (
                old.listen.address, old.listen.port, old.listen.address_wait_min) or new.listen.tls != old.listen.tls:
            refused.append('listen (other than allow_from and the certificate files) changes only with a restart')
        if (new.storage_dir, new.keep_jobs_days) != (old.storage_dir, old.keep_jobs_days):
            refused.append('storage changes only with a restart')
        if refused:
            return {'error': 'nothing changed: ' + '; '.join(refused)}
        warnings: list[str] = []
        if self.tls is not None and new.listen.tls is not None:
            problems: list[str] = []
            certificate_checks(new, problems, warnings)
            if problems:
                return {'error': 'nothing changed:\n' + '\n'.join(problems)}
            self.tls.load_cert_chain(str(new.paths.base / new.listen.tls.cert),
                                     str(new.paths.base / new.listen.tls.key))
        self.gate.config = new
        await self.hub.apply(new.channels, build_channel)
        for warning in warnings:
            self.audit.try_write('warning', message=warning)
        self.audit.try_write('reload', copy=str(copy), **by)
        return {'ok': f'applied {copy.name}', 'warnings': warnings}


async def _wait_for_address(config: Config, audit: AuditLog, clock: Callable[[], float] = time.monotonic) -> bool:
    address = config.listen.address
    message = f'listen.address {address} is not on any network interface yet; waiting up to ' \
              f'{config.listen.address_wait_min} minutes for it to appear'
    console(message)
    audit.try_write('waiting_for_address', address=address)
    deadline = clock() + config.listen.address_wait_min * 60
    while clock() < deadline:
        await asyncio.sleep(ADDRESS_LOOK_S)
        if address in interface_addresses():
            console(f'{address} appeared; starting')
            audit.try_write('address_appeared', address=address)
            return True
    found = ', '.join(sorted(interface_addresses()))
    console(f'listen.address {address} did not appear within {config.listen.address_wait_min} minutes; '
            f'the addresses found are: {found}')
    return False


async def serve(paths: InstancePaths, started: Callable[[uvicorn.Server, Instance], None] | None = None) -> int:
    """Run every check, then serve until stopped; return the exit code. `started` gets the running server."""
    result = check_instance(paths)
    if result.problems or result.config is None:
        console('shell-gate cannot start:')
        for problem in result.problems:
            console(f'  - {problem}')
        return 1
    config = result.config
    audit = AuditLog(config.storage_dir / 'audit.log')
    lock = lock_storage(config.storage_dir)
    if lock is None:
        console(f'another shell-gate server is using {config.storage_dir}')
        return 1
    try:
        if result.address_missing and not await _wait_for_address(config, audit):
            return 1
        instance = Instance(paths, config, audit)
        caps = RefusalCap(audit)
        try:
            sock = listening_socket(config.listen.address, config.listen.port,
                                    lambda address: _allowed(instance, address),
                                    lambda address: caps.refuse('not_in_allow_from', address))
        except OSError as error:
            console(str(error.strerror or error))
            return 1
        reached, more_warnings = await reach_all(config)
        for line in reached:
            console(line)
        if reached:
            audit.try_write('reach', results=reached)
        for warning in result.warnings + more_warnings:
            console(f'warning: {warning}')
            audit.try_write('warning', message=warning)
        copy = backup_copy(config)
        audit.write('started', config_copy=copy.name, address=config.listen.address, port=config.listen.port)
        await instance.hub.apply(config.channels, build_channel)
        await instance.gate.start()
        instance.gate.clean_up()
        manager = session_manager(lambda: instance.gate)
        front = Front(lambda: instance.gate.config, audit, caps, manager)
        control = ControlServer(config.storage_dir / 'control.sock', instance.control,
                                lambda uid: _refused(audit, uid))
        await control.start()
        server_config = uvicorn.Config(front, loop='asyncio', http='h11', lifespan='off', log_level='warning',
                                       access_log=False, timeout_graceful_shutdown=5)
        server_config.load()
        if config.listen.tls is not None:
            instance.tls = tls_context(str(paths.base / config.listen.tls.cert),
                                       str(paths.base / config.listen.tls.key))
            server_config.ssl = instance.tls
        scheme = 'https' if instance.tls else 'http'
        console(f'shell-gate serving {scheme}://{config.listen.address}:{config.listen.port}/mcp')
        housekeeping = asyncio.get_running_loop().create_task(_housekeeping(instance, caps))
        try:
            async with manager.run():
                server = uvicorn.Server(server_config)
                if started is not None:
                    started(server, instance)
                await server.serve(sockets=[sock])
        finally:
            housekeeping.cancel()
            await control.stop()
            await instance.gate.stop()
            await instance.hub.stop()
            caps.flush()
            audit.try_write('stopped')
        return 0
    finally:
        lock.close()


def _refused(audit: AuditLog, uid: int | None) -> None:
    audit.try_write('control_refused', uid=uid)


def _allowed(instance: Instance, address: str) -> bool:
    return allowed(lambda: instance.gate.config, address)


async def _housekeeping(instance: Instance, caps: RefusalCap) -> None:
    """Every few seconds, write the refusal and channel counts due; once a day, clean up old job folders."""
    last_clean = time.monotonic()
    while True:
        await asyncio.sleep(HOUSEKEEPING_S)
        caps.flush()
        instance.hub.flush()
        if time.monotonic() - last_clean > CLEAN_UP_S:
            last_clean = time.monotonic()
            instance.gate.clean_up()
