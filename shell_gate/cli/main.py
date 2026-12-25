"""The `shell-gate` command line."""
import argparse
import asyncio
import os
import platform
import socket
import sys
from typing import Any

from shell_gate.audit import AuditLog
from shell_gate.config import Config, ConfigError, SshTarget, parse_config
from shell_gate.escape import escape
from shell_gate.packs.schema import compact
from shell_gate.paths import InstancePaths, backup_copy
from shell_gate.server.control import NotRunning, send
from shell_gate.startup import SystemProbe, check_instance, platform_problem


class Refused(Exception):
    """A command that cannot be done, with the reason to print."""


def say(line: str) -> None:
    """Print a line.

    Args:
        line: The line to print.
    """
    print(line, flush=True)


def ask(question: str) -> str:
    """Ask the person a question and return the answer.

    Args:
        question: The question, printed before the answer is read.

    Returns:
        The answer, or an empty one when stdin has ended.
    """
    try:
        return input(question)
    except EOFError:
        return ''


def parser() -> argparse.ArgumentParser:
    """Return the command line's parser.

    Returns:
        The parser.
    """
    root = argparse.ArgumentParser(prog='shell-gate', description='A gate, not a shell, for an AI agent.')
    root.add_argument('--config', help='the configuration file of the instance; the default one when left out')
    sub = root.add_subparsers(dest='command', required=True)
    sub.add_parser('serve', help='run the server in the foreground')
    sub.add_parser('check', help='run the startup checks without serving')
    sub.add_parser('reload', help='check config.yaml and apply it to the running server')
    sub.add_parser('pending', help='list the jobs waiting for a decision')
    sub.add_parser('jobs', help='list every running and waiting job')
    approve = sub.add_parser('approve', help='approve a waiting job')
    approve.add_argument('job')
    reject = sub.add_parser('reject', help='reject a waiting job')
    reject.add_argument('job')
    reject.add_argument('--reason')
    cancel = sub.add_parser('cancel', help='stop a running job, or withdraw a waiting one')
    cancel.add_argument('job', nargs='?')
    cancel.add_argument('--all', action='store_true')
    token = sub.add_parser('token', help='client tokens').add_subparsers(dest='action', required=True)
    token.add_parser('create').add_argument('name')
    token.add_parser('revoke').add_argument('name')
    token.add_parser('list')
    for kind in ('target', 'jump'):
        group = sub.add_parser(kind, help=f'set up a {kind}').add_subparsers(dest='action', required=True)
        for action in ('init', 'add', 'test', 'rotate-key'):
            step = group.add_parser(action)
            step.add_argument('name')
            if action in ('init', 'rotate-key'):
                step.add_argument('--from', dest='from_address',
                                  help='the address the machine sees the gate machine connect from')
    tls = sub.add_parser('tls', help='the TLS certificate').add_subparsers(dest='action', required=True)
    tls.add_parser('init').add_argument('--name', action='append', default=[])
    pack = sub.add_parser('pack', help='command packs').add_subparsers(dest='action', required=True)
    pack.add_parser('install').add_argument('source')
    pack_update = pack.add_parser('update')
    pack_update.add_argument('name')
    pack_update.add_argument('--ref')
    pack.add_parser('list')
    pack.add_parser('remove').add_argument('name')
    channel = sub.add_parser('channel', help='approval channels').add_subparsers(dest='action', required=True)
    channel.add_parser('whoami').add_argument('app', choices=['telegram'])
    log = sub.add_parser('log', help='the audit log, for a person')
    log.add_argument('--job')
    log.add_argument('--denied', action='store_true')
    log.add_argument('--since')
    log.add_argument('--follow', action='store_true')
    log.add_argument('--summary', action='store_true')
    return root


def _config(paths: InstancePaths) -> Config:
    """Read the instance's configuration, or refuse with every problem it has.

    Args:
        paths: The instance's paths.

    Returns:
        The configuration.

    Raises:
        Refused: When the file cannot be read or has problems, with every one of them.
    """
    try:
        return parse_config(paths.config.read_bytes(), paths)
    except OSError as error:
        raise Refused(f'the configuration file {paths.config} cannot be read: {error}') from error
    except ConfigError as error:
        raise Refused('\n'.join(error.problems)) from error


def _audit(config: Config) -> AuditLog:
    """Return the instance's audit log, making its folder first.

    Args:
        config: The instance's configuration.

    Returns:
        The audit log.
    """
    config.storage.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    return AuditLog(config.storage.dir / 'audit.log')


def _server(config: Config, request: dict[str, Any], timeout: float | None = 60) -> dict[str, Any]:
    """Send a request to the running server and return its answer, or refuse with the error it gives.

    Args:
        config: The instance's configuration, which places `control.sock`.
        request: The request; the person who ran `sudo`, if anyone, is added to it.
        timeout: Seconds to wait for the answer; None waits as long as it takes.

    Returns:
        The server's answer.

    Raises:
        Refused: When no server runs, or it answers with an error.
    """
    request = dict(request, sudo_user=os.environ.get('SUDO_USER') or None)
    try:
        answer = send(config.storage.dir / 'control.sock', request, timeout)
    except NotRunning as error:
        raise Refused(str(error)) from error
    if 'error' in answer:
        raise Refused(str(answer['error']))
    return answer


def _shown(args: Any) -> str:
    """Return a job's arguments as one line, with what the agent wrote escaped.

    Args:
        args: The job's arguments.

    Returns:
        The line, as `name: value` pairs for an object.
    """
    if not isinstance(args, dict):
        return escape(compact(args))
    return ', '.join(f'{escape(str(name))}: {escape(value if isinstance(value, str) else compact(value))}'
                     for name, value in args.items())


def _source_address(host: str) -> str:
    """Return the address this machine uses to reach a host, which `from=` names unless NAT changes it.

    Args:
        host: The host name or address to reach.

    Returns:
        The address, or a placeholder to fill in when no route to the host is known.
    """
    try:
        family = socket.AF_INET6 if ':' in host else socket.AF_INET
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.connect((host, 22))
            return str(probe.getsockname()[0])
    except OSError:
        return '<the address the machine sees>'


def _token(paths: InstancePaths, args: argparse.Namespace) -> int:
    """Run `shell-gate token` and return its exit code.

    Args:
        paths: The instance's paths.
        args: The parsed command line.

    Returns:
        0 when it worked.

    Raises:
        Refused: When the command cannot be done, with the reason to print.
    """
    from shell_gate.server.tokens import TokenError, TokenStore  # pylint: disable=import-outside-toplevel
    store = TokenStore(paths.tokens)
    config = _config(paths)
    audit = _audit(config)
    sudo_user = os.environ.get('SUDO_USER') or None
    try:
        if args.action == 'create':
            value = store.create(args.name)
            audit.write('token_create', name=args.name, sudo_user=sudo_user)
            say(f'The token for {args.name}, shown this once:')
            say(value)
        elif args.action == 'revoke':
            store.revoke(args.name)
            audit.write('token_revoke', name=args.name, sudo_user=sudo_user)
            say(f'Revoked {args.name}.')
        else:
            for record in store.records():
                state = f'revoked {record.revoked}' if record.revoked else 'in use'
                say(f'{record.name}  created {record.created}  {state}')
    except TokenError as error:
        raise Refused(str(error)) from error
    return 0


def _reload(paths: InstancePaths) -> int:
    """Run `shell-gate reload` and return its exit code.

    Args:
        paths: The instance's paths.

    Returns:
        0 when the server applied the configuration.

    Raises:
        Refused: When the command cannot be done, with the reason to print.
    """
    from shell_gate.server.serve import listen_shape, restart_needed  # pylint: disable=import-outside-toplevel
    raw = paths.config.read_bytes()
    config, report = check_instance(paths, raw, probe=SystemProbe(), serving=False, reloading=True)
    if report.problems or config is None:
        raise Refused('\n'.join(report.problems))
    running = _server(config, {'op': 'ping'})
    if 'listen' in running:
        refusal = restart_needed({'listen': running['listen'], 'storage': running['storage']}, listen_shape(config))
        if refusal:
            raise Refused(refusal)
    copy = backup_copy(paths.config, raw)
    answer = _server(config, {'op': 'reload', 'copy': str(copy)})
    _audit(config).write('reload', copy=str(copy), sudo_user=os.environ.get('SUDO_USER') or None)
    for warning in answer.get('warnings', []):
        say(f'warning: {warning}')
    say(f'Reloaded from {copy}.')
    return 0


def _check(paths: InstancePaths) -> int:
    """Run `shell-gate check` and return its exit code.

    Args:
        paths: The instance's paths.

    Returns:
        0 when every check passed.

    Raises:
        Refused: When a check failed, with every problem.
    """
    _, report = check_instance(paths, paths.config.read_bytes(), probe=SystemProbe(), serving=False)
    for warning in report.warnings:
        say(f'warning: {warning}')
    if report.problems:
        raise Refused('\n'.join(report.problems))
    say('Every check passed.')
    return 0


def _gate_commands(paths: InstancePaths, args: argparse.Namespace) -> int:
    """Run `pending`, `jobs`, `approve`, `reject` or `cancel` and return its exit code.

    Args:
        paths: The instance's paths.
        args: The parsed command line.

    Returns:
        0 when it worked.

    Raises:
        Refused: When the command cannot be done, with the reason to print.
    """
    config = _config(paths)
    if args.command == 'pending':
        for job in _server(config, {'op': 'pending'}).get('jobs', []):
            say(f"{job['job']}  from {job['token']}  {job['cmd']}  on {job['target']}  waiting {job['waited_s']}s  "
                f"{_shown(job['args'])}")
    elif args.command == 'jobs':
        for line in _server(config, {'op': 'jobs'}).get('lines', []):
            say(line)
    elif args.command == 'approve':
        say(str(_server(config, {'op': 'approve', 'job': args.job}).get('outcome', '')))
    elif args.command == 'reject':
        say(str(_server(config, {'op': 'reject', 'job': args.job, 'reason': args.reason}).get('outcome', '')))
    else:
        answer = _server(config, {'op': 'cancel', 'job': args.job, 'all': args.all}, timeout=None)
        for result in answer.get('results', []):
            extra = f"  kill_confirmed: {str(result['kill_confirmed']).lower()}" if 'kill_confirmed' in result else ''
            say(f"{result['job']}  {result['status']}{extra}")
    return 0


def _setup_command(paths: InstancePaths, args: argparse.Namespace) -> int:
    """Run `shell-gate target` or `shell-gate jump` and return its exit code.

    Args:
        paths: The instance's paths.
        args: The parsed command line.

    Returns:
        0 when it worked, 1 when it failed or the person said no.

    Raises:
        Refused: When the command cannot be done, with the reason to print.
    """
    from shell_gate.cli import admin  # pylint: disable=import-outside-toplevel
    from shell_gate.transport import SubprocessLauncher  # pylint: disable=import-outside-toplevel
    config = _config(paths)
    audit = _audit(config)
    launcher = SubprocessLauncher()
    name = args.name
    try:
        if args.command == 'target':
            target = config.targets.get(name)
            host = target.host if isinstance(target, SshTarget) else '127.0.0.1'
            address = getattr(args, 'from_address', None) or _source_address(host)
            if args.action == 'init':
                admin.target_init(paths, config, name, from_address=address, say=say, audit=audit)
                return 0
            if args.action == 'add':
                return 0 if asyncio.run(admin.target_add(paths, config, name, ask=ask, say=say, audit=audit)) else 1
            if args.action == 'test':
                ok = asyncio.run(admin.target_test(paths, config, name, launcher=launcher, say=say, audit=audit))
                return 0 if ok else 1
            return 0 if asyncio.run(admin.rotate_key(paths, config, name, ask=ask, say=say, audit=audit,
                                                     launcher=launcher, from_address=address)) else 1
        jump = config.jump_hosts.get(name)
        address = getattr(args, 'from_address', None) or _source_address(jump.host if jump else '127.0.0.1')
        if args.action == 'init':
            admin.jump_init(paths, config, name, from_address=address, say=say, audit=audit)
            return 0
        if args.action == 'add':
            return 0 if asyncio.run(admin.jump_add(paths, config, name, ask=ask, say=say, audit=audit)) else 1
        if args.action == 'test':
            ok = asyncio.run(admin.jump_test(paths, config, name, launcher=launcher, say=say, audit=audit))
            return 0 if ok else 1
        return 0 if asyncio.run(admin.jump_rotate_key(paths, config, name, ask=ask, say=say, audit=audit,
                                                      launcher=launcher, from_address=address)) else 1
    except RuntimeError as error:
        raise Refused(str(error)) from error


def _pack(paths: InstancePaths, args: argparse.Namespace) -> int:
    """Run `shell-gate pack` and return its exit code.

    Args:
        paths: The instance's paths.
        args: The parsed command line.

    Returns:
        0 when it worked, 1 when it failed or the person said no.

    Raises:
        Refused: When the command cannot be done, with the reason to print.
    """
    from shell_gate.cli import packadmin  # pylint: disable=import-outside-toplevel
    config = _config(paths)
    audit = _audit(config)
    try:
        if args.action == 'install':
            return 0 if packadmin.install(paths, config, args.source, ask=ask, say=say, audit=audit) else 1
        if args.action == 'update':
            return 0 if packadmin.update(paths, config, args.name, ref=args.ref, ask=ask, say=say, audit=audit) else 1
        if args.action == 'list':
            for line in packadmin.list_installed(paths):
                say(line)
            return 0
        return 0 if packadmin.remove(paths, config, args.name, ask=ask, say=say, audit=audit) else 1
    except packadmin.PackAdminError as error:
        raise Refused(str(error)) from error


def _whoami(paths: InstancePaths) -> int:
    """Run `shell-gate channel whoami` and return its exit code.

    Args:
        paths: The instance's paths.

    Returns:
        0 when the person was found.

    Raises:
        Refused: When the command cannot be done, with the reason to print.
    """
    from shell_gate.approvals.telegram import (  # pylint: disable=import-outside-toplevel
        TelegramApi,
        read_token,
        whoami_alone,
    )
    raw = paths.config.read_bytes()
    config: Config | None
    try:
        config = parse_config(raw, paths)
    except ConfigError:
        config = None
    if config is not None and 'telegram' in config.approvals.channels:
        try:
            started = _server(config, {'op': 'whoami_start'})
        except Refused:
            started = {}
        if 'code' in started:
            say(f"code: {started['code']}")
            for link in started['links']:
                say(link)
            found = _server(config, {'op': 'whoami_wait', 'code': started['code']}, timeout=None)
            say(found['user'])
            if found.get('chat'):
                say(found['chat'])
            return 0
    token = read_token(raw)
    if token is None:
        raise Refused('the configuration has no approvals.channels.telegram.bot_token to read')
    try:
        found = asyncio.run(whoami_alone(TelegramApi(token), say=say))
    except TimeoutError as error:
        raise Refused(str(error)) from error
    say(found['user'])
    if found.get('chat'):
        say(found['chat'])
    if config is not None:
        _audit(config).try_write('whoami', user_id=found.get('user_id'), chat_id=found.get('chat_id'))
    return 0


def _log(paths: InstancePaths, args: argparse.Namespace) -> int:
    """Run `shell-gate log` and return its exit code.

    Args:
        paths: The instance's paths.
        args: The parsed command line.

    Returns:
        0 when it worked.

    Raises:
        Refused: When the command cannot be done, with the reason to print.
    """
    from shell_gate.cli import logview  # pylint: disable=import-outside-toplevel
    config = _config(paths)
    try:
        since = logview.since_seconds(args.since) if args.since else None
    except ValueError as error:
        raise Refused(str(error)) from error
    items = logview.selected(logview.entries(config.storage.dir), job=args.job, denied=args.denied, since=since)
    if args.summary:
        for line in logview.summary(items):
            say(line)
        return 0
    for entry in items:
        say(logview.readable(entry))
    if args.follow:
        try:
            asyncio.run(logview.follow(config.storage.dir, say, stop=asyncio.Event()))
        except KeyboardInterrupt:
            pass
    return 0


def run_command(paths: InstancePaths, args: argparse.Namespace) -> int:
    """Run one command on an instance.

    Args:
        paths: The instance's paths.
        args: The parsed command line.

    Returns:
        The command's exit code.

    Raises:
        Refused: When the command cannot be done, with the reason to print.
    """
    command = args.command
    if command == 'serve':
        from shell_gate.server.serve import serve  # pylint: disable=import-outside-toplevel
        return asyncio.run(serve(paths))
    if command == 'check':
        return _check(paths)
    if command == 'reload':
        return _reload(paths)
    if command in ('pending', 'jobs', 'approve', 'reject', 'cancel'):
        return _gate_commands(paths, args)
    if command == 'token':
        return _token(paths, args)
    if command in ('target', 'jump'):
        return _setup_command(paths, args)
    if command == 'tls':
        from shell_gate.cli.admin import tls_command  # pylint: disable=import-outside-toplevel
        config = _config(paths)
        return 0 if tls_command(paths, config, args.name, ask=ask, say=say, audit=_audit(config)) else 1
    if command == 'pack':
        return _pack(paths, args)
    if command == 'channel':
        return _whoami(paths)
    return _log(paths, args)


def main(argv: list[str] | None = None) -> int:
    """Run the command line and return its exit code.

    Args:
        argv: The arguments after the program name; None reads them from `sys.argv`.

    Returns:
        0 when the command worked, else 1 or what the command returned.
    """
    root = parser()
    args = root.parse_args(argv)
    if args.command == 'cancel' and not args.job and not args.all:
        root.error('cancel needs a job id or --all')
    problem = platform_problem(platform.system(), os.geteuid())
    if problem:
        print(problem, file=sys.stderr)
        return 1
    try:
        return run_command(InstancePaths.resolve(args.config), args)
    except Refused as error:
        print(error, file=sys.stderr)
        return 1
