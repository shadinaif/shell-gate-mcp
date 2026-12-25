"""Tests for the `shell-gate` command line, with the running server faked behind `control.sock`."""
# pylint: disable=redefined-outer-name,unused-argument
import pytest

from shell_gate.cli import main as cli
from shell_gate.server.control import NotRunning
from shell_gate.server.tokens import TokenStore
from tests.helpers import events


class FakeServer:
    """The running server as `control.sock` reaches it: records requests and answers from a script."""

    def __init__(self, running=True, answers=None):
        self.running = running
        self.requests = []
        self.answers = answers or {}

    def send(self, path, request, timeout=None):
        """Answer a request, or fail as a server that is not running does."""
        if not self.running:
            raise NotRunning('the server is not running')
        self.requests.append((path, request))
        answer = self.answers.get(request['op'], {'ok': True})
        return answer(request) if callable(answer) else answer


@pytest.fixture
def server(monkeypatch):
    """Return a fake running server wired into the command line."""
    fake = FakeServer()
    monkeypatch.setattr(cli, 'send', fake.send)
    monkeypatch.delenv('SUDO_USER', raising=False)
    return fake


def run(setup, *argv):
    """Run `shell-gate` against an instance's configuration file and return its exit code."""
    return cli.main(['--config', str(setup.paths.config), *argv])


def test_token_create_prints_the_token_once_and_logs_its_name(setup, capsys, server):
    """Verify that `token create` prints the new token once, and the log names the token but never holds it."""
    assert run(setup, 'token', 'create', 'agent-vm') == 0
    printed = capsys.readouterr().out
    token = next(word for word in printed.split() if len(word) >= 43)
    assert TokenStore(setup.paths.tokens).identify(token) == ('valid', 'agent-vm'), printed
    line = events(setup.storage, 'token_create')[-1]
    assert line['name'] == 'agent-vm' and token not in (setup.storage / 'audit.log').read_text(), line


def test_token_list_and_revoke(setup, capsys, server):
    """Verify that `token list` shows each token's state, and `token revoke` refuses new requests from it at once."""
    run(setup, 'token', 'create', 'agent-vm')
    run(setup, 'token', 'create', 'ci')
    assert run(setup, 'token', 'revoke', 'ci') == 0
    capsys.readouterr()
    run(setup, 'token', 'list')
    listing = capsys.readouterr().out
    assert 'agent-vm' in listing and 'ci' in listing and 'revoked' in listing, listing
    assert events(setup.storage, 'token_revoke')[-1]['name'] == 'ci', 'the revocation is logged'


def test_a_token_command_that_fails_says_why(setup, capsys, server):
    """Verify that a refused token command exits non-zero with its reason."""
    run(setup, 'token', 'create', 'agent-vm')
    assert run(setup, 'token', 'create', 'agent-vm') == 1
    assert "a token named 'agent-vm' is in use; revoke it first" in capsys.readouterr().err


@pytest.mark.parametrize(('argv', 'expected'), [
    (['approve', 'j-123'], {'op': 'approve', 'job': 'j-123', 'sudo_user': 'alice'}),
    (['reject', 'j-123', '--reason', 'not during business hours'],
     {'op': 'reject', 'job': 'j-123', 'reason': 'not during business hours', 'sudo_user': 'alice'}),
    (['reject', 'j-123'], {'op': 'reject', 'job': 'j-123', 'reason': None, 'sudo_user': 'alice'}),
    (['cancel', 'j-123'], {'op': 'cancel', 'job': 'j-123', 'all': False, 'sudo_user': 'alice'}),
    (['cancel', '--all'], {'op': 'cancel', 'job': None, 'all': True, 'sudo_user': 'alice'}),
    (['pending'], {'op': 'pending', 'sudo_user': 'alice'}),
    (['jobs'], {'op': 'jobs', 'sudo_user': 'alice'}),
])
def test_commands_reach_the_server_with_the_sudo_user(setup, server, monkeypatch, argv, expected):
    """Verify that each command sends its request, naming the person who used `sudo`, to that instance's socket."""
    monkeypatch.setenv('SUDO_USER', 'alice')
    assert run(setup, *argv) == 0
    path, sent = server.requests[-1]
    assert sent == expected, sent
    assert path == setup.storage / 'control.sock', 'the socket in the storage folder the configuration names'


def test_cancel_needs_a_job_or_all(setup, server, capsys):
    """Verify that `cancel` with neither a job id nor `--all` is a usage error."""
    with pytest.raises(SystemExit) as caught:
        run(setup, 'cancel')
    assert caught.value.code == 2, caught.value.code


@pytest.mark.parametrize('argv', [['pending'], ['approve', 'j-1'], ['reject', 'j-1'], ['jobs'], ['cancel', '--all']])
def test_with_no_server_running_they_say_so_and_change_nothing(setup, server, capsys, argv):
    """Verify that the commands that need the server say it is not running, and exit non-zero."""
    server.running = False
    assert run(setup, *argv) == 1
    assert 'the server is not running' in capsys.readouterr().err


def test_pending_shows_requests_escaped(setup, server, capsys):
    """Verify that `shell-gate pending` shows what the agent wrote with invisible characters escaped."""
    server.answers['pending'] = {'jobs': [{'job': 'j-1', 'token': 'agent-vm', 'cmd': 'sample.echo', 'target': 'here',
                                           'args': {'text': 'safe\u202e\x1b[2K'}, 'waited_s': 61}]}
    assert run(setup, 'pending') == 0
    printed = capsys.readouterr().out
    assert 'j-1' in printed and 'agent-vm' in printed and 'safe\\u202e\\x1b[2K' in printed, printed
    assert '\u202e' not in printed and '\x1b' not in printed, 'nothing reaches the terminal unescaped'


def test_jobs_prints_one_line_each(setup, server, capsys):
    """Verify that `shell-gate jobs` prints each running and waiting job with its token and escaped arguments."""
    line = 'j-7f3a9c  running  lxd.apt-upgrade  lxd-host  4m ago  agent-vm  {"x":"\\u202e"}'
    server.answers['jobs'] = {'lines': [line]}
    run(setup, 'jobs')
    assert 'j-7f3a9c  running' in capsys.readouterr().out, 'the lines are printed'


def test_an_error_from_the_server_is_shown(setup, server, capsys):
    """Verify that a refusal from the server, such as an unknown job, exits non-zero with its reason."""
    server.answers['approve'] = {'error': "no such job 'j-9'"}
    assert run(setup, 'approve', 'j-9') == 1
    assert "no such job 'j-9'" in capsys.readouterr().err


def test_check_reports_problems_and_warnings(setup, capsys, server):
    """Verify that `shell-gate check` runs the startup checks without serving, and exits non-zero on a problem."""
    assert run(setup, 'check') == 0, capsys.readouterr()
    assert 'This is allowed for development and testing purposes only' in capsys.readouterr().out, 'warnings shown'
    setup.change(default_target='nowhere')
    assert run(setup, 'check') == 1
    assert "default_target names unknown target 'nowhere'" in capsys.readouterr().err


def test_reload_checks_then_names_a_copy_to_the_server(setup, capsys, server):
    """Verify that `reload` checks the file, writes the copy of those bytes, and names that copy to the server."""
    assert run(setup, 'reload') == 0, capsys.readouterr()
    copies = sorted(setup.paths.base.glob('config.yaml.*.bak'))
    assert len(copies) == 1 and copies[0].read_bytes() == setup.raw, copies
    reload = [request for _, request in server.requests if request['op'] == 'reload'][-1]
    assert reload['copy'] == str(copies[0]), reload
    assert events(setup.storage, 'reload')[-1]['copy'] == str(copies[0]), 'the reload is logged'


def test_a_broken_reload_lists_every_problem_and_changes_nothing(setup, capsys, server):
    """Verify that a `reload` of a broken file lists every problem, makes no copy and tells the server nothing."""
    setup.change(default_target='nowhere', colour='red')
    assert run(setup, 'reload') == 1
    err = capsys.readouterr().err
    assert "default_target names unknown target 'nowhere'" in err and "unknown field 'colour'" in err, err
    assert not list(setup.paths.base.glob('config.yaml.*.bak')), 'no copy of a failed reload'
    assert not [request for _, request in server.requests if request['op'] == 'reload'], 'the server is not told'


def test_reload_refuses_a_change_to_listen_or_storage(setup, capsys, server):
    """Verify that `reload` refuses a change it cannot apply, naming it, except `allow_from` and the certificate."""
    server.answers['reload'] = {'error': 'listen.port changed; a change to listen takes a restart'}
    listen = dict(setup.config['listen'], port=9999)
    setup.change(listen=listen)
    assert run(setup, 'reload') == 1
    assert 'listen.port changed; a change to listen takes a restart' in capsys.readouterr().err


def test_reload_with_no_server_changes_nothing(setup, capsys, server):
    """Verify that a `reload` with no server running says so and writes no copy."""
    server.running = False
    assert run(setup, 'reload') == 1
    assert 'the server is not running' in capsys.readouterr().err
    assert not list(setup.paths.base.glob('config.yaml.*.bak')), 'no copy'


def test_log_prints_the_readable_view(setup, capsys, server):
    """Verify that `shell-gate log` prints the audit log for a person, filtered as asked."""
    run(setup, 'token', 'create', 'agent-vm')
    capsys.readouterr()
    assert run(setup, 'log') == 0
    assert 'token_create' in capsys.readouterr().out, 'the readable view is printed'
    assert run(setup, 'log', '--denied', '--since', '1d') == 0
    assert capsys.readouterr().out == '', 'no denial yet'
    assert run(setup, 'log', '--summary', '--since', '7d') == 0
    assert 'Nothing that deserves attention.' in capsys.readouterr().out


def test_log_refuses_a_bad_since(setup, capsys, server):
    """Verify that `--since` in another form is refused."""
    assert run(setup, 'log', '--since', 'yesterday') == 1
    assert '--since' in capsys.readouterr().err


def test_a_command_run_by_root_is_refused(setup, capsys, server, monkeypatch):
    """Verify that every command refuses to run as root, as the server does."""
    monkeypatch.setattr(cli.os, 'geteuid', lambda: 0)
    assert run(setup, 'pending') == 1
    assert 'shell-gate must not run as root' in capsys.readouterr().err


def test_without_config_the_default_instance_is_used(monkeypatch, server):
    """Verify that without `--config`, every command works on the default instance."""
    seen = []
    monkeypatch.setattr(cli, 'run_command', lambda paths, args: seen.append(paths) or 0)
    cli.main(['pending'])
    assert seen and seen[0].is_default, seen


def test_a_question_with_no_one_to_answer_is_no(monkeypatch):
    """Verify that a question asked with standard input closed, as from a script, gets an empty answer: no."""
    def closed(question):
        raise EOFError

    monkeypatch.setattr('builtins.input', closed)
    assert cli.ask('Replace them? [y/N] ') == '', 'a closed input answers nothing'


def test_a_configuration_that_cannot_be_read_or_parsed_is_named(setup, capsys, server):
    """Verify that a command needing the configuration says when it is missing, or lists every problem in it."""
    setup.change(default_target='nowhere')
    assert run(setup, 'pending') == 1
    assert "default_target names unknown target 'nowhere'" in capsys.readouterr().err
    setup.paths.config.unlink()
    assert run(setup, 'pending') == 1
    assert f'the configuration file {setup.paths.config} cannot be read: ' in capsys.readouterr().err


def test_pending_shows_arguments_that_are_not_an_object(setup, server, capsys):
    """Verify that `pending` shows arguments that are not an object as compact JSON, escaped."""
    server.answers['pending'] = {'jobs': [{'job': 'j-1', 'token': 'agent-vm', 'cmd': 'sample.echo', 'target': 'here',
                                           'args': ['a\u202e'], 'waited_s': 5}]}
    assert run(setup, 'pending') == 0
    assert capsys.readouterr().out.rstrip().endswith('["a\\u202e"]'), 'shown whole and escaped'


def test_the_source_address_is_the_one_this_machine_uses():
    """Verify that the `from=` address is the one this machine uses toward the host, or a placeholder for none."""
    source_address = cli._source_address  # pylint: disable=protected-access
    assert source_address('127.0.0.1') == '127.0.0.1', 'loopback is reached from loopback'
    assert source_address('no.such.host.invalid') == '<the address the machine sees>', 'a name that resolves to nothing'


def test_reload_shows_the_servers_warnings(setup, capsys, server):
    """Verify that `reload` prints each warning the running server gives about the new configuration."""
    server.answers['reload'] = {'ok': True, 'warnings': ['the TLS certificate is 45 days old']}
    assert run(setup, 'reload') == 0
    assert 'warning: the TLS certificate is 45 days old' in capsys.readouterr().out


class Recorder:
    """Stand-ins for the set-up functions, recording each call and answering as told."""

    def __init__(self, result=True, error=None):
        self.calls = []
        self.result = result
        self.error = error

    def sync(self, name):
        """Return a function recording a call to `name`."""
        def call(*args, **kwargs):
            self.calls.append((name, args[2], kwargs.get('from_address')))
            if self.error:
                raise self.error
            return self.result
        return call

    def coroutine(self, name):
        """Return a coroutine function recording a call to `name`."""
        async def call(*args, **kwargs):
            return self.sync(name)(*args, **kwargs)
        return call


@pytest.fixture
def admin_calls(monkeypatch):
    """Replace every set-up function with a recorder, and return it."""
    from shell_gate.cli import admin  # pylint: disable=import-outside-toplevel
    recorder = Recorder()
    for name in ('target_init', 'jump_init'):
        monkeypatch.setattr(admin, name, recorder.sync(name))
    for name in ('target_add', 'target_test', 'rotate_key', 'jump_add', 'jump_test', 'jump_rotate_key'):
        monkeypatch.setattr(admin, name, recorder.coroutine(name))
    return recorder


@pytest.mark.parametrize(('argv', 'call'), [
    (['target', 'init', 'here', '--from', '10.0.0.9'], ('target_init', 'here', '10.0.0.9')),
    (['target', 'add', 'here'], ('target_add', 'here', None)),
    (['target', 'test', 'here'], ('target_test', 'here', None)),
    (['target', 'rotate-key', 'here', '--from', '10.0.0.9'], ('rotate_key', 'here', '10.0.0.9')),
    (['jump', 'init', 'bastion', '--from', '10.0.0.9'], ('jump_init', 'bastion', '10.0.0.9')),
    (['jump', 'add', 'bastion'], ('jump_add', 'bastion', None)),
    (['jump', 'test', 'bastion'], ('jump_test', 'bastion', None)),
    (['jump', 'rotate-key', 'bastion', '--from', '10.0.0.9'], ('jump_rotate_key', 'bastion', '10.0.0.9')),
])
def test_target_and_jump_commands_run_their_step(setup, server, admin_calls, argv, call):
    """Verify that each `target` and `jump` command runs its own step, with the address given by `--from`."""
    assert run(setup, *argv) == 0
    assert admin_calls.calls == [call], admin_calls.calls
    admin_calls.result = False
    expected = 0 if argv[1] == 'init' else 1
    assert run(setup, *argv) == expected, 'a step that fails exits non-zero'


def test_without_from_the_address_this_machine_uses_is_named(setup, server, admin_calls, monkeypatch):
    """Verify that `init` without `--from` names the address this machine uses toward the target or jump host."""
    ssh = {'protocol': 'ssh', 'description': 'x', 'host': '192.0.2.7', 'user': 'shellgate'}
    setup.change(targets={'here': setup.config['targets']['here'], 'box': ssh}, target_groups={'all': ['here', 'box']},
                 jump_hosts={'bastion': {'host': '192.0.2.8', 'user': 'shellgate'}})
    seen = []
    monkeypatch.setattr(cli, '_source_address', lambda host: seen.append(host) or '10.1.1.1')
    run(setup, 'target', 'init', 'box')
    run(setup, 'jump', 'init', 'bastion')
    run(setup, 'target', 'init', 'here')
    run(setup, 'jump', 'init', 'nowhere')
    assert seen == ['192.0.2.7', '192.0.2.8', '127.0.0.1', '127.0.0.1'], seen
    assert [call[2] for call in admin_calls.calls] == ['10.1.1.1'] * 4, admin_calls.calls


def test_a_refused_set_up_step_says_why(setup, server, admin_calls, capsys):
    """Verify that a set-up step that refuses, such as for an unknown target, exits non-zero with its reason."""
    admin_calls.error = RuntimeError('nowhere is not a target of this instance')
    assert run(setup, 'target', 'add', 'nowhere') == 1
    assert 'nowhere is not a target of this instance' in capsys.readouterr().err


@pytest.fixture
def pack_calls(monkeypatch):
    """Replace the pack commands with recorders, and return the calls made."""
    from shell_gate.cli import packadmin  # pylint: disable=import-outside-toplevel
    calls = []
    monkeypatch.setattr(packadmin, 'install', lambda paths, config, source, **kwargs: calls.append(('install', source)))
    monkeypatch.setattr(packadmin, 'update', lambda paths, config, name, ref, **kwargs: calls.append(
        ('update', name, ref)) or True)
    monkeypatch.setattr(packadmin, 'remove',
                        lambda paths, config, name, **kwargs: calls.append(('remove', name)) or True)
    return calls


def test_pack_commands_run_their_step(setup, server, pack_calls, capsys):
    """Verify that `pack install`, `update`, `list` and `remove` each run their step, and exit by its result."""
    assert run(setup, 'pack', 'install', './packs#lxd') == 1, 'an install not confirmed exits non-zero'
    assert run(setup, 'pack', 'update', 'sample', '--ref', 'v0.2.0') == 0
    assert run(setup, 'pack', 'remove', 'other') == 0
    assert pack_calls == [('install', './packs#lxd'), ('update', 'sample', 'v0.2.0'), ('remove', 'other')], pack_calls
    capsys.readouterr()
    assert run(setup, 'pack', 'list') == 0
    assert 'sample  0.1.0  https://example.test/packs#sample  v0.1.0  matches packs.lock' in capsys.readouterr().out


def test_a_refused_pack_command_says_why(setup, server, capsys):
    """Verify that a pack command that refuses exits non-zero with its reason."""
    assert run(setup, 'pack', 'remove', 'lxd') == 1
    assert 'lxd is not installed' in capsys.readouterr().err


TELEGRAM = {'channels': {'telegram': {'bot_token': '123:ABC', 'chat_id': -100, 'allowed_users': [7]}}}


def test_whoami_through_the_running_server(setup, server, capsys):
    """Verify that `whoami` pairs through the running server's channel when there is one, printing who sent the code."""
    setup.change(approvals=TELEGRAM)
    server.answers['whoami_start'] = {'code': 'ABCD-EFGH', 'links': ['https://t.me/gate_bot?start=ABCDEFGH']}
    server.answers['whoami_wait'] = {'user': '7  Alice (@alice)', 'chat': '-100  Ops'}
    assert run(setup, 'channel', 'whoami', 'telegram') == 0
    expected = ['code: ABCD-EFGH', 'https://t.me/gate_bot?start=ABCDEFGH', '7  Alice (@alice)', '-100  Ops']
    assert capsys.readouterr().out.split('\n')[:4] == expected, 'the code, its links, then who sent it'
    waits = [request for _, request in server.requests if request['op'] == 'whoami_wait']
    assert waits and waits[0]['code'] == 'ABCD-EFGH', server.requests


def test_whoami_through_the_running_server_from_a_private_chat(setup, server, capsys):
    """Verify that a code sent from a private chat prints only the sender."""
    setup.change(approvals=TELEGRAM)
    server.answers['whoami_start'] = {'code': 'ABCD-EFGH', 'links': []}
    server.answers['whoami_wait'] = {'user': '7  Alice (@alice)', 'chat': None}
    assert run(setup, 'channel', 'whoami', 'telegram') == 0
    assert capsys.readouterr().out == 'code: ABCD-EFGH\n7  Alice (@alice)\n'


@pytest.fixture
def alone(monkeypatch):
    """Replace the Bot API and the pairing run without a server, and return what each call got and should give."""
    from shell_gate.approvals import telegram  # pylint: disable=import-outside-toplevel
    found = {'user': '7  Alice', 'chat': None, 'user_id': '7', 'chat_id': '7'}
    state = {'tokens': [], 'found': found, 'expired': False}

    async def whoami_alone(api, say):
        if state['expired']:
            raise TimeoutError('the code expired after 5 minutes; run whoami again')
        return state['found']

    monkeypatch.setattr(telegram, 'TelegramApi', state['tokens'].append)
    monkeypatch.setattr(telegram, 'whoami_alone', whoami_alone)
    return state


def test_whoami_with_no_server_reads_the_bot_itself(setup, server, alone, capsys):
    """Verify that with no server running, `whoami` reads the bot itself with the configured token, and logs it."""
    setup.change(approvals=TELEGRAM)
    server.running = False
    alone['found'] = {'user': '7  Alice', 'chat': '-100  Ops', 'user_id': '7', 'chat_id': '-100'}
    assert run(setup, 'channel', 'whoami', 'telegram') == 0
    assert capsys.readouterr().out == '7  Alice\n-100  Ops\n'
    assert alone['tokens'] == ['123:ABC'], alone['tokens']
    assert events(setup.storage, 'whoami')[-1]['chat_id'] == '-100', 'the run is logged'


def test_whoami_while_the_configuration_is_still_incomplete(setup, server, alone, capsys):
    """Verify that `whoami` works from the bot token alone while the rest of the Telegram entry is still missing."""
    setup.change(approvals={'channels': {'telegram': {'bot_token': '123:ABC'}}})
    assert run(setup, 'channel', 'whoami', 'telegram') == 0
    assert capsys.readouterr().out == '7  Alice\n', 'the sender is printed'
    assert not events(setup.storage, 'whoami'), 'nothing is logged without a configuration that loads'


def test_whoami_with_a_server_that_has_no_telegram_channel(setup, server, alone, capsys):
    """Verify that when the running server answers without a code, `whoami` reads the bot itself."""
    setup.change(approvals=TELEGRAM)
    server.answers['whoami_start'] = {'error': 'no telegram channel'}
    assert run(setup, 'channel', 'whoami', 'telegram') == 0
    assert alone['tokens'] == ['123:ABC'], 'the bot is read directly'


def test_whoami_without_a_token_or_in_time_says_why(setup, server, alone, capsys):
    """Verify that `whoami` with no bot token configured, or whose code expires, exits non-zero saying why."""
    assert run(setup, 'channel', 'whoami', 'telegram') == 1
    assert 'the configuration has no approvals.channels.telegram.bot_token to read' in capsys.readouterr().err
    setup.change(approvals=TELEGRAM)
    server.running = False
    alone['expired'] = True
    assert run(setup, 'channel', 'whoami', 'telegram') == 1
    assert 'the code expired after 5 minutes' in capsys.readouterr().err


def test_log_follow_runs_until_interrupted(setup, server, capsys, monkeypatch):
    """Verify that `log --follow` prints what is there, then follows until Control-C, and exits 0."""
    from shell_gate.cli import logview  # pylint: disable=import-outside-toplevel
    followed = []

    async def follow(storage, say, stop):
        followed.append(storage)
        raise KeyboardInterrupt

    monkeypatch.setattr(logview, 'follow', follow)
    assert run(setup, 'log', '--follow') == 0
    assert followed == [setup.storage], followed
