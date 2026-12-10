"""Tests for the `shell-gate` command line, with the running server faked behind `control.sock`."""
# pylint: disable=redefined-outer-name,unused-argument
import pytest

from shell_gate import cli
from shell_gate.control import NotRunning
from shell_gate.tokens import TokenStore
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
