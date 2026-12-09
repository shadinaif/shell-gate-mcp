"""The `shell-gate` command: the server, and every command a person runs on the gate machine."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import pwd
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from shell_gate import admin, control, logview, packadmin, tokens
from shell_gate.audit import AuditError, AuditLog
from shell_gate.config import Config, ConfigError, load_config
from shell_gate.paths import InstancePaths, default_config_path, default_storage_dir, expand_home, home_of_current_user
from shell_gate.serve import serve
from shell_gate.startup import backup_copy, check_instance, platform_problem
from shell_gate.telegram import read_token, whoami_alone
from shell_gate.yamlio import loads


def _ask(prompt: str) -> bool:
    try:
        return input(prompt).strip().lower() in ('y', 'yes')
    except EOFError:
        return False


def _say(text: str) -> None:
    print(text)


class Context:
    """One command's instance: its paths, configuration and audit log, and who ran it."""

    def __init__(self, config_path: str | None) -> None:
        path = expand_home(config_path, home_of_current_user()) if config_path else default_config_path()
        self.paths = InstancePaths(Path(os.path.abspath(path)))
        self._config: Config | None = None
        self.sudo_user = os.environ.get('SUDO_USER') if 'SUDO_USER' in os.environ else None

    @property
    def config(self) -> Config:
        """The configuration file, loaded and checked."""
        if self._config is None:
            self._config = load_config(self.paths)
        return self._config

    def audit(self) -> AuditLog:
        """The instance's audit log, every line naming the server's user and any `sudo` user."""
        actor = {'user': pwd.getpwuid(os.getuid()).pw_name}
        if self.sudo_user:
            actor['sudo_user'] = self.sudo_user
        storage = self.config.storage_dir
        storage.mkdir(parents=True, exist_ok=True, mode=0o700)
        return AuditLog(storage / 'audit.log', actor)

    def send(self, request: dict[str, Any], timeout_s: float = 60.0,
             storage: Path | None = None) -> dict[str, Any] | None:
        """One request to the running server through `control.sock`."""
        if self.sudo_user:
            request['sudo_user'] = self.sudo_user
        folder = storage if storage is not None else self.config.storage_dir
        return control.send(folder / 'control.sock', request, timeout_s)


def _not_running(context: Context) -> int:
    print(f'no shell-gate server is running for {context.paths.config}; nothing changed', file=sys.stderr)
    return 1


def cmd_serve(context: Context, args: argparse.Namespace) -> int:
    """Run the server in the foreground."""
    del args
    return asyncio.run(serve(context.paths))


def cmd_check(context: Context, args: argparse.Namespace) -> int:
    """Run every startup check and report the result, without starting a server."""
    del args
    result = check_instance(context.paths)
    for warning in result.warnings:
        print(f'warning: {warning}')
    for problem in result.problems:
        print(f'problem: {problem}')
    if result.address_missing and result.config is not None:
        print(f'note: listen.address {result.config.listen.address} is not on any interface now')
    print('all checks passed' if not result.problems else f'{len(result.problems)} problems')
    return 1 if result.problems else 0


def cmd_token(context: Context, args: argparse.Namespace) -> int:
    """Create, list or revoke client tokens."""
    path = context.paths.tokens
    if args.action == 'list':
        for entry in tokens.read_tokens(path):
            state = f'revoked {entry.revoked}' if entry.revoked else 'in use'
            print(f'{entry.name}  created {entry.created}  {state}')
        return 0
    audit = context.audit()
    if args.action == 'create':
        value = tokens.create(path, args.name)
        audit.write('token_create', token=args.name)
        print(value)
        print('This token is shown once. Put it in the client\'s user-level settings, never in a project file.',
              file=sys.stderr)
        return 0
    tokens.revoke(path, args.name)
    audit.write('token_revoke', token=args.name)
    print(f'revoked {args.name}; its running jobs carry on')
    return 0


def _print_lines(answer: dict[str, Any] | None, context: Context) -> int:
    if answer is None:
        return _not_running(context)
    if 'error' in answer:
        print(answer['error'], file=sys.stderr)
        return 1
    for line in answer.get('lines', []):
        print(line)
    return 0


def cmd_pending(context: Context, args: argparse.Namespace) -> int:
    """The jobs waiting for a decision."""
    del args
    return _print_lines(context.send({'op': 'pending'}), context)


def cmd_jobs(context: Context, args: argparse.Namespace) -> int:
    """Every running and waiting job, of every token."""
    del args
    return _print_lines(context.send({'op': 'jobs'}), context)


def cmd_decide(context: Context, args: argparse.Namespace) -> int:
    """Approve or reject a waiting job."""
    request: dict[str, Any] = {'op': args.command, 'job': args.job}
    if getattr(args, 'reason', None):
        request['reason'] = args.reason
    answer = context.send(request)
    if answer is None:
        return _not_running(context)
    if 'error' in answer:
        print(answer['error'], file=sys.stderr)
        return 1
    print(f"{args.job}: {answer.get('status')}" + (f" ({answer['reason']})" if answer.get('reason') else ''))
    return 0


def cmd_cancel(context: Context, args: argparse.Namespace) -> int:
    """Stop one job, or every running and waiting job, as cancel_job does."""
    if not args.all and not args.job:
        print('give a job id, or --all', file=sys.stderr)
        return 2
    answer = context.send({'op': 'cancel', 'job': args.job, 'all': args.all})
    if answer is None:
        return _not_running(context)
    for result in answer.get('results', []):
        print(json.dumps(result, ensure_ascii=False))
    return 0


def cmd_reload(context: Context, args: argparse.Namespace) -> int:
    """Check `config.yaml` as it is now and have the running server apply exactly what was checked."""
    del args
    result = check_instance(context.paths, with_packs=False)
    if result.problems or result.config is None:
        print('nothing changed; the running server keeps its configuration:', file=sys.stderr)
        for problem in result.problems:
            print(f'  - {problem}', file=sys.stderr)
        return 1
    copy = backup_copy(result.config)
    answer = context.send({'op': 'reload', 'copy': str(copy)})
    if answer is None:
        return _not_running(context)
    if 'error' in answer:
        print(answer['error'], file=sys.stderr)
        return 1
    for warning in answer.get('warnings', []):
        print(f'warning: {warning}')
    print(answer.get('ok'))
    return 0


def cmd_target(context: Context, args: argparse.Namespace) -> int:
    """Set up and test targets."""
    config = context.config
    audit = context.audit()
    if args.action == 'init':
        line = admin.target_init(config, args.name)
        audit.write('target_init', target=args.name)
        print('Add this line to the target user\'s ~/.ssh/authorized_keys, with the address filled in:')
        print(line)
        return 0
    if args.action == 'add':
        target = config.targets.get(args.name)
        if target is None or target.protocol != 'ssh':
            print(f'{args.name} is not an SSH target', file=sys.stderr)
            return 1
        shown = admin.pin_host_key(config, target.host, target.port, _ask)
        audit.write('target_add', target=args.name, host_key=shown)
        print(f'pinned {shown} for {args.name}')
        return 0
    if args.action == 'rotate-key':
        digest = admin.rotate_key(config, 'target', args.name, _ask, _say)
        audit.write('target_rotate_key', target=args.name, key=digest)
        return 0
    results = asyncio.run(admin.target_test(config, args.name))
    failed = 0
    for ok, text in results:
        print(f"{'ok  ' if ok else 'FAIL'}  {text}")
        failed += 0 if ok else 1
    audit.try_write('target_test', target=args.name, results=[{'ok': ok, 'text': text} for ok, text in results])
    return 1 if failed else 0


def cmd_jump(context: Context, args: argparse.Namespace) -> int:
    """Set up jump hosts."""
    config = context.config
    audit = context.audit()
    if args.action == 'init':
        line = admin.jump_init(config, args.name)
        audit.write('jump_init', jump=args.name)
        print('Add this line to the jump user\'s ~/.ssh/authorized_keys, with the address filled in:')
        print(line)
        return 0
    if args.action == 'rotate-key':
        digest = admin.rotate_key(config, 'jump', args.name, _ask, _say)
        audit.write('jump_rotate_key', jump=args.name, key=digest)
        return 0
    if args.action == 'test':
        results, warnings = admin.jump_test(config, args.name)
        for ok, text in results:
            print(f"{'ok  ' if ok else 'FAIL'}  {text}")
        for warning in warnings:
            print(f'warning: {warning}')
            audit.try_write('warning', message=warning)
        audit.try_write('jump_test', jump=args.name, results=[{'ok': ok, 'text': text} for ok, text in results])
        return 0 if all(ok for ok, _ in results) else 1
    jump = config.jump_hosts.get(args.name)
    if jump is None:
        print(f'{args.name} is not a jump host', file=sys.stderr)
        return 1
    shown = admin.pin_host_key(config, jump.host, jump.port, _ask)
    audit.write('jump_add', jump=args.name, host_key=shown)
    print(f'pinned {shown} for jump host {args.name}')
    return 0


def cmd_tls(context: Context, args: argparse.Namespace) -> int:
    """Make the TLS certificate and key."""
    config = context.config
    digest, names = admin.tls_init(config, args.name or [], _ask)
    context.audit().write('tls_init', fingerprint=digest, names=names)
    print(f'wrote keys/tls_cert.pem and keys/tls_key.pem, naming: {", ".join(names)}')
    print('Add to listen in config.yaml:\n  tls:\n    cert: keys/tls_cert.pem\n    key: keys/tls_key.pem')
    print('Then run shell-gate reload, or start the server.')
    return 0


def cmd_pack(context: Context, args: argparse.Namespace) -> int:
    """Install, update, list and remove packs."""
    config = context.config
    if args.action == 'list':
        for row in packadmin.list_packs(config):
            print(row)
        return 0
    audit = context.audit()
    try:
        if args.action == 'install':
            done = packadmin.install(config, args.source, _ask, _say)
            audit.write('pack_install', **{k: v for k, v in done.items() if v is not None})
            print(f"installed {done['pack']} {done['version']}")
        elif args.action == 'update':
            done = packadmin.update(config, args.source, args.ref, _ask, _say)
            audit.write('pack_update', **{k: v for k, v in done.items() if v is not None})
            print(f"updated {done['pack']} to {done['version']}")
        else:
            packadmin.remove(config, args.source, _ask, _say)
            audit.write('pack_remove', pack=args.source)
            print(f'removed {args.source}')
    except packadmin.PackError as error:
        audit.try_write(f'pack_{args.action}_refused', source=args.source, problems=error.problems)
        for problem in error.problems:
            print(problem, file=sys.stderr)
        return 1
    return 0


def cmd_log(context: Context, args: argparse.Namespace) -> int:
    """Show the audit log for a person, one readable line per event, or what deserves attention; it only reads."""
    path = context.config.storage_dir / 'audit.log'
    start = logview.since(args.since) if args.since else None
    if args.summary:
        for row in logview.summary(logview.entries(path, start)):
            print(row)
        return 0
    for entry in logview.entries(path, start):
        if logview.selected(entry, args.job, args.denied):
            print(logview.readable(entry))
    if args.follow:
        logview.follow(path, print)
    return 0


def cmd_channel(context: Context, args: argparse.Namespace) -> int:
    """Find a person's Telegram ID, and a group's, with a pairing code that works once and for 5 minutes."""
    del args
    raw = loads(context.paths.config.read_bytes(), str(context.paths.config))
    try:
        storage = context.config.storage_dir
    except ConfigError:
        text = ((raw or {}).get('storage') or {}).get('dir') if isinstance(raw, dict) else None
        storage = expand_home(str(text), home_of_current_user()) if text else default_storage_dir()
    started = context.send({'op': 'whoami_start'}, storage=storage)
    if started is not None and 'code' in started:
        print(f"Code {started['code']}. Send it to the bot, in one tap:")
        for link in started['links']:
            print(f'  {link}')
        answer = context.send({'op': 'whoami_wait', 'code': started['code']}, timeout_s=320, storage=storage)
        if answer is None or 'error' in answer:
            print((answer or {}).get('error', 'the server stopped'), file=sys.stderr)
            return 1
        lines = list(answer['lines'])
    else:
        token = read_token(raw)
        if token is None:
            print('no bot_token in approvals.channels.telegram', file=sys.stderr)
            return 1
        found = asyncio.run(whoami_alone(token, print))
        if found is None:
            print('the code expired after 5 minutes; run whoami again', file=sys.stderr)
            return 1
        lines = found
        storage.mkdir(parents=True, exist_ok=True, mode=0o700)
        AuditLog(storage / 'audit.log', {'user': pwd.getpwuid(os.getuid()).pw_name}).try_write(
            'whoami', channel='telegram', found=lines)
    for line in lines:
        print(line)
    print('Check it is you, then add the ID to allowed_users (and a group ID to chat_id).')
    return 0


def parser() -> argparse.ArgumentParser:
    """Every command and its arguments."""
    top = argparse.ArgumentParser(prog='shell-gate', description='A gate, not a shell.')
    top.add_argument('--config', help='the configuration file of the instance; ~/.config/shell-gate/config.yaml '
                                      'when left out')
    sub = top.add_subparsers(dest='command', required=True)

    def add(name: str, handler: Callable[[Context, argparse.Namespace], int], text: str) -> argparse.ArgumentParser:
        command = sub.add_parser(name, help=text)
        command.add_argument('--config', default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        command.set_defaults(handler=handler)
        return command

    add('serve', cmd_serve, 'run the server in the foreground')
    add('check', cmd_check, 'run every startup check without starting')
    add('reload', cmd_reload, 'check config.yaml and apply it to the running server')
    token = add('token', cmd_token, 'client tokens')
    token.add_argument('action', choices=('create', 'list', 'revoke'))
    token.add_argument('name', nargs='?')
    add('pending', cmd_pending, 'jobs waiting for a decision')
    add('jobs', cmd_jobs, 'every running and waiting job')
    approve = add('approve', cmd_decide, 'approve a waiting job')
    approve.add_argument('job')
    reject = add('reject', cmd_decide, 'reject a waiting job')
    reject.add_argument('job')
    reject.add_argument('--reason')
    cancel = add('cancel', cmd_cancel, 'stop a job, or every running and waiting job')
    cancel.add_argument('job', nargs='?')
    cancel.add_argument('--all', action='store_true')
    target = add('target', cmd_target, 'set up and test targets')
    target.add_argument('action', choices=('init', 'add', 'test', 'rotate-key'))
    target.add_argument('name')
    jump = add('jump', cmd_jump, 'set up jump hosts')
    jump.add_argument('action', choices=('init', 'add', 'test', 'rotate-key'))
    jump.add_argument('name')
    tls = add('tls', cmd_tls, 'make the TLS certificate')
    tls.add_argument('action', choices=('init',))
    tls.add_argument('--name', action='append', help='a name or address clients use; repeat for each')
    pack = add('pack', cmd_pack, 'install, update, list and remove packs')
    pack.add_argument('action', choices=('install', 'update', 'list', 'remove'))
    pack.add_argument('source', nargs='?', help='<repository>[@<tag or commit>]#<pack> to install, or a pack name')
    pack.add_argument('ref', nargs='?', help='for update: the tag or commit to update a pack from git to')
    channel = add('channel', cmd_channel, 'approval channels')
    channel.add_argument('action', choices=('whoami',))
    channel.add_argument('name', choices=('telegram',))
    log = add('log', cmd_log, 'show the audit log')
    log.add_argument('--job')
    log.add_argument('--denied', action='store_true')
    log.add_argument('--since')
    log.add_argument('--follow', action='store_true')
    log.add_argument('--summary', action='store_true')
    return top


def main(argv: Sequence[str] | None = None) -> int:
    """Run one `shell-gate` command and return its exit code."""
    problem = platform_problem()
    if problem:
        print(problem, file=sys.stderr)
        return 1
    args = parser().parse_args(argv)
    if args.command == 'token' and args.action != 'list' and not args.name:
        print('give the token name', file=sys.stderr)
        return 2
    if args.command == 'pack' and args.action != 'list' and not args.source:
        print('give <repository>[@<tag or commit>]#<pack> to install, or the pack name', file=sys.stderr)
        return 2
    context = Context(args.config)
    try:
        return int(args.handler(context, args))
    except ConfigError as error:
        print('the configuration has problems:', file=sys.stderr)
        for item in error.problems:
            print(f'  - {item}', file=sys.stderr)
        return 1
    except (admin.AdminError, tokens.TokenError, AuditError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':  # pragma: no cover - run only as a script, the tests call main
    sys.exit(main())
