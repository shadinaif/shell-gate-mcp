"""`shell-gate serve`: the startup checks, then the server, its channels, its control socket and its upkeep."""
import asyncio
import contextlib
import fcntl
import os
import pwd
import signal
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any

import uvicorn

from shell_gate.approvals.hub import Adapter, Hub
from shell_gate.audit import AuditLog, RefusalCap
from shell_gate.cli.admin import reach_all
from shell_gate.config import Config, ConfigError, SlackChannel, TelegramChannel, parse_config
from shell_gate.escape import escape
from shell_gate.gate import CallError, Gate
from shell_gate.jobs import JobStore
from shell_gate.paths import InstancePaths, backup_copy
from shell_gate.runner import Runner
from shell_gate.server.control import ControlServer
from shell_gate.server.front import Front, ListenError, build_mcp, listening_socket, session_manager, tls_context
from shell_gate.server.tokens import TokenStore
from shell_gate.startup import Probe, Report, SystemProbe, certificate_checks, check_instance, wait_for_address
from shell_gate.transport import SubprocessLauncher

HOUSEKEEPING_S = 5.0
CLEAN_UP_S = 86400.0


def say(line: str) -> None:
    """Print a line on the console.

    Args:
        line: The line to print.
    """
    print(line, flush=True)


def complain(line: str) -> None:
    """Print a line on the console's error stream.

    Args:
        line: The line to print.
    """
    print(line, file=sys.stderr, flush=True)


def listen_shape(config: Config) -> dict[str, Any]:
    """Return the parts of `listen` and `storage` a reload cannot change, to compare two configurations.

    Args:
        config: The configuration.

    Returns:
        The listen address, port, wait and TLS files, and the storage folder.
    """
    listen = config.listen
    tls = None if listen.tls is None else [str(listen.tls.cert), str(listen.tls.key), listen.tls.warn_after_days]
    return {'listen': {'address': listen.address, 'port': listen.port, 'address_wait_min': listen.address_wait_min,
                       'tls': tls}, 'storage': str(config.storage.dir)}


def restart_needed(before: dict[str, Any], after: dict[str, Any]) -> str | None:
    """Return the first change a reload refuses, naming it, or None.

    Args:
        before: The running configuration, as `listen_shape` returns it.
        after: The new configuration, as `listen_shape` returns it.

    Returns:
        The refusal, or None when a reload can apply the change.
    """
    for key in ('address', 'port', 'address_wait_min', 'tls'):
        if before['listen'].get(key) != after['listen'].get(key):
            return f'listen.{key} changed; a change to listen takes a restart'
    if before.get('storage') != after.get('storage'):
        return 'storage.dir changed; a change to storage takes a restart'
    return None


def build_adapter(name: str, channel: Any) -> Adapter:
    """Return the adapter for a configured channel.

    Args:
        name: The channel kind, `telegram` or `slack`.
        channel: The channel's settings from `config.yaml`.

    Returns:
        The adapter, not yet started.
    """
    if name == 'telegram':
        from shell_gate.approvals.telegram import Telegram  # pylint: disable=import-outside-toplevel
        assert isinstance(channel, TelegramChannel)
        return Telegram(channel)
    from shell_gate.approvals.slack import Slack  # pylint: disable=import-outside-toplevel
    assert isinstance(channel, SlackChannel)
    return Slack(channel)


class _Server(uvicorn.Server):
    """uvicorn's server, with `TERM` and `INT` left to the layer.

    uvicorn raises a signal it caught again once it has stopped serving, which ends the process before the layer can
    close its channels and log that it stopped.
    """

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        """Leave the signals to the layer.

        Yields:
            Nothing: the server installs no signal handler of its own.
        """
        yield


class Instance:  # pylint: disable=too-many-instance-attributes
    """One running server: the gate, its runner, its channels, its control socket and its HTTP front."""

    def __init__(self, paths: InstancePaths, config: Config, audit: AuditLog) -> None:
        """Build the gate, its runner and its hub; nothing runs until the server starts.

        Args:
            paths: The instance's paths.
            config: The configuration every startup check passed.
            audit: The instance's audit log.
        """
        self.paths = paths
        self.audit = audit
        storage = config.storage.dir
        self.store = JobStore(storage / 'jobs')
        self.runner = Runner(store=self.store, config=lambda: self.gate.config, paths=paths,
                             launcher=SubprocessLauncher(), audit=audit)
        self.gate = Gate(paths=paths, config=config, store=self.store, runner=self.runner, audit=audit,
                         console=say)
        self.hub = Hub(audit=audit, gate=self.gate)
        self.gate.notify_approval = self.hub.announce
        self.gate.settle_approval = self.hub.settle
        self.server = build_mcp(self.gate)
        self.manager = session_manager(self.server)
        self.front = Front(self.manager.handle_request, tokens=TokenStore(paths.tokens), audit=audit,
                           max_request_kb=lambda: self.gate.config.limits.max_request_kb)
        self.refused = RefusalCap(audit, 'connection_refused')
        tls = config.listen.tls
        self.tls = tls_context(tls.cert, tls.key) if tls is not None else None
        self.control = ControlServer(storage / 'control.sock', self.handle, audit=audit)
        self.adapters: dict[str, Adapter] = {}
        self.whoami_bot = ''
        self.uvicorn: uvicorn.Server | None = None

    async def apply_channels(self, config: Config) -> None:
        """Start, keep or stop each channel so they match a configuration.

        Args:
            config: The configuration whose channels should run.
        """
        current: dict[str, Adapter] = {}
        for name, channel in config.approvals.channels.items():
            fresh = build_adapter(name, channel)
            old = self.adapters.get(name)
            if old is not None and old.identity == fresh.identity:
                old.channel = channel  # type: ignore[attr-defined]
                current[name] = old
                continue
            if old is not None:
                await old.stop()
            current[name] = fresh
        for name, old in self.adapters.items():
            if name not in current:
                await old.stop()
        self.hub.apply(current)
        for name, adapter in current.items():
            if self.adapters.get(name) is not adapter:
                await adapter.start()
        self.adapters = current

    async def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        """Answer a command from the gate machine.

        Args:
            request: The request read from `control.sock`, whose `op` names what to do.

        Returns:
            The answer; an `error` field says why the request was refused.
        """
        op = request.get('op')
        sudo_user = request.get('sudo_user')
        me = pwd.getpwuid(os.getuid()).pw_name
        try:
            if op == 'ping':
                return {'ok': True, **listen_shape(self.gate.config)}
            if op == 'pending':
                now = time.time()
                return {'jobs': [{'job': job.state.id, 'token': job.state.token, 'cmd': job.state.cmd,
                                  'target': job.state.target_name, 'args': job.state.args,
                                  'waited_s': int(now - job.state.requested)} for job in self.gate.pending()]}
            if op == 'jobs':
                now = time.time()
                return {'lines': [escape(Gate.job_line(job, now, job.state.token)) for job in self.gate.active()]}
            if op in ('approve', 'reject'):
                outcome = await self.gate.decide(str(request.get('job')), op == 'approve', who=me,
                                                 where='the gate machine', reason=request.get('reason'),
                                                 sudo_user=sudo_user)
                return {'outcome': outcome}
            if op == 'cancel':
                jobs = [job.state.id for job in self.gate.active()] if request.get('all') else [str(request.get('job'))]
                results = []
                for job_id in jobs:
                    results.append({'job': job_id, **await self.gate.cancel_from_gate(job_id, sudo_user)})
                return {'results': results}
            if op == 'reload':
                return await self.reload(Path(str(request.get('copy'))), sudo_user)
            if op == 'whoami_start':
                return await self.whoami_start()
            if op == 'whoami_wait':
                found = await self.hub.wait_pairing(str(request.get('code')), 330)
                return {'user': found['user'], 'chat': found.get('chat')}
        except CallError as error:
            return {'error': '; '.join(error.errors)}
        except LookupError as error:
            return {'error': str(error)}
        return {'error': f'unknown request {op!r}'}

    async def whoami_start(self) -> dict[str, Any]:
        """Start a pairing for `whoami` through the running Telegram channel.

        Returns:
            The code and the two links that send it, or an error when Telegram is not configured.
        """
        adapter = self.adapters.get('telegram')
        if adapter is None:
            return {'error': 'no telegram channel'}
        me = await adapter.api.call('getMe')  # type: ignore[attr-defined]
        code = self.hub.start_pairing()
        plain = code.replace('-', '')
        return {'code': code, 'links': [f"https://t.me/{me['username']}?start={plain}",
                                        f"https://t.me/{me['username']}?startgroup={plain}"]}

    async def reload(self, copy: Path, sudo_user: str | None) -> dict[str, Any]:
        """Load the copy `shell-gate reload` checked and wrote, and apply it, or refuse and change nothing.

        Args:
            copy: The checked copy of the configuration.
            sudo_user: The person who ran `shell-gate reload` through `sudo`, for the audit log; None when no one did.

        Returns:
            The warnings of the checks when it was applied, or an error saying why nothing changed.
        """
        try:
            raw = copy.read_bytes()
            config = parse_config(raw, self.paths)
        except (OSError, ConfigError) as error:
            return {'error': f'the copy {copy} cannot be loaded, so nothing changed: {error}'}
        refusal = restart_needed(listen_shape(self.gate.config), listen_shape(config))
        if refusal:
            return {'error': refusal}
        report = Report()
        certificate_checks(config, report)
        if report.problems:
            return {'error': '; '.join(report.problems)}
        if self.tls is not None and config.listen.tls is not None:
            self.tls.load_cert_chain(str(config.listen.tls.cert), str(config.listen.tls.key))
        for warning in report.warnings:
            self.audit.try_write('warning', text=warning)
            say(f'warning: {warning}')
        self.gate.config = config
        await self.apply_channels(config)
        self.audit.try_write('reload_applied', copy=str(copy), sudo_user=sudo_user)
        return {'ok': True, 'warnings': report.warnings}

    async def housekeeping(self) -> None:
        """Expire requests, write the counts that are due, and clean old job folders up once a day."""
        last_clean = time.monotonic()
        while True:
            await asyncio.sleep(HOUSEKEEPING_S)
            await self.gate.expire_due()
            self.hub.flush()
            self.front.flush()
            self.refused.flush()
            if time.monotonic() - last_clean >= CLEAN_UP_S:
                last_clean = time.monotonic()
                self.clean_up()

    def stop(self) -> None:
        """Stop serving, as on `TERM` from a service manager or `INT` from a terminal; the rest closes down after."""
        if self.uvicorn is not None:
            self.uvicorn.should_exit = True

    def clean_up(self) -> None:
        """Remove finished job folders older than `keep_jobs_days`, and log how many."""
        removed = self.store.remove_finished(self.gate.config.storage.keep_jobs_days, time.time())
        self.audit.try_write('cleanup', removed=removed)

    async def run(self) -> int:
        """Start everything, serve until stopped, then close every channel, leaving every job running.

        Returns:
            0 after a stop, 1 when the server could not start listening.
        """
        config = self.gate.config
        listen = config.listen
        try:
            sock = listening_socket(listen.address, listen.port, allow_from=lambda: self.gate.config.listen.allow_from,
                                    refused=self.refused)
        except ListenError as error:
            complain(str(error))
            return 1
        await self.apply_channels(config)
        results = await reach_all(self.paths, config, launcher=self.runner.launcher, say=say, audit=self.audit)
        for name, ok in results.items():
            if not ok:
                say(f'target {name} cannot be used now; its jobs fail until it can')
        self.clean_up()
        await self.gate.recover()
        await self.control.start()
        tls = self.tls
        settings = uvicorn.Config(self.front, lifespan='off', loop='asyncio', http='h11', log_level='warning',
                                  access_log=False, ssl_context_factory=(lambda _c, _d: tls) if tls else None,
                                  timeout_graceful_shutdown=5)
        self.uvicorn = _Server(settings)
        loop = asyncio.get_running_loop()
        for number in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(number, self.stop)
        keeper = asyncio.ensure_future(self.housekeeping())
        scheme = 'https' if tls else 'http'
        host = f'[{listen.address}]' if ':' in listen.address else listen.address
        self.audit.try_write('serving', address=listen.address, port=listen.port)
        say(f'serving on {scheme}://{host}:{listen.port}/mcp')
        try:
            async with self.manager.run():
                await self.uvicorn.serve(sockets=[sock])
        finally:
            for number in (signal.SIGTERM, signal.SIGINT):
                loop.remove_signal_handler(number)
            keeper.cancel()
            await asyncio.gather(keeper, return_exceptions=True)
            await self.runner.shutdown()
            await self.control.stop()
            for adapter in self.adapters.values():
                await adapter.stop()
            self.audit.try_write('stopped')
        return 0


def lock_storage(folder: Path) -> IO[str] | None:
    """Hold the storage folder's lock for as long as the server runs; None when another server holds it.

    Args:
        folder: The storage folder.

    Returns:
        The open lock file, to keep open, or None when another server holds the lock.
    """
    handle = (folder / 'server.lock').open('w')
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


async def serve(paths: InstancePaths, probe: Probe | None = None) -> int:
    """Run every startup check, wait for the address when it is the only thing missing, then serve.

    Args:
        paths: The instance's paths.
        probe: Reports on the machine for the startup checks; None uses the real one.

    Returns:
        The exit code: the server's own, or 1 when the configuration cannot be read, a startup check or the wait
        fails, or another server holds the storage folder.
    """
    probe = probe or SystemProbe()
    try:
        raw = paths.config.read_bytes()
    except OSError as error:
        complain(f'the configuration file {paths.config} cannot be read: {error}')
        return 1
    config, report = check_instance(paths, raw, probe=probe, serving=True)
    if config is not None and report.address_missing and not report.problems:
        audit = AuditLog(config.storage.dir / 'audit.log')

        def tell(line: str) -> None:
            """Print a line about the wait and write it to the audit log.

            Args:
                line: The line.
            """
            say(line)
            audit.try_write('waiting', text=line)

        refusal = await wait_for_address(config, probe, say=tell)
        if refusal:
            report.problems.append(refusal)
        else:
            config, report = check_instance(paths, raw, probe=probe, serving=True)
    if report.problems or config is None:
        for problem in report.problems:
            complain(problem)
        if config is not None:
            AuditLog(config.storage.dir / 'audit.log').try_write('startup_refused', problems=report.problems)
        return 1
    lock = lock_storage(config.storage.dir)
    if lock is None:
        complain(f'another shell-gate server is using {config.storage.dir}')
        return 1
    audit = AuditLog(config.storage.dir / 'audit.log')
    backup_copy(paths.config, raw)
    for warning in report.warnings:
        say(f'warning: {warning}')
        audit.try_write('warning', text=warning)
    try:
        return await Instance(paths, config, audit).run()
    finally:
        lock.close()
