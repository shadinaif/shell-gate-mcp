"""Tests for how a channel is opened: the forced SSH options, jump hosts, the `self` command and its scope."""
# pylint: disable=redefined-outer-name
import asyncio
import shlex
import types

import pytest

from shell_gate.config import JumpHost, SelfTarget, SshTarget
from shell_gate.paths import FIXED_PATH, InstancePaths
from shell_gate.transport import (
    Channel,
    SubprocessLauncher,
    describe_failure,
    jump_proxy,
    needs_scope,
    self_argv,
    ssh_argv,
    under_systemd_service,
)

FORCED = [
    '-F', 'none', '-o', 'IdentitiesOnly=yes', '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'StrictHostKeyChecking=yes',
    '-o', 'UpdateHostKeys=no', '-o', 'VerifyHostKeyDNS=no', '-o', 'BatchMode=yes', '-o', 'PermitLocalCommand=no',
    '-o', 'ForwardAgent=no', '-o', 'ForwardX11=no', '-o', 'ClearAllForwardings=yes', '-o', 'ConnectTimeout=10',
    '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3',
]


@pytest.fixture
def paths(tmp_path):
    """Return an instance's paths."""
    return InstancePaths(tmp_path / 'config.yaml')


def pairs(argv):
    """Return the options of an `ssh` argument list, as (flag, value) pairs."""
    return [(argv[n], argv[n + 1]) for n in range(1, len(argv) - 1) if argv[n].startswith('-') and argv[n] != '--']


def test_every_forced_option_is_on_the_command_line(paths):
    """Verify that the layer's key, its own known_hosts and every forced option are always given."""
    target = SshTarget(name='lxd-host', description='x', host='192.168.1.20', port=2222, user='shellgate', jump=None,
                       job_dir=None)
    argv = ssh_argv(target, paths, None, 'LINE')
    assert argv[0] == 'ssh' and argv[-1] == 'LINE', argv
    options = pairs(argv)
    for flag, value in zip(FORCED[::2], FORCED[1::2]):
        assert (flag, value) in options, f'{flag} {value} must be forced'
    assert ('-i', str(paths.keys / 'target-lxd-host_ed25519')) in options, 'the target key is used'
    assert ('-o', f'UserKnownHostsFile={paths.known_hosts}') in options, "the instance's own known_hosts is used"
    assert ('-p', '2222') in options and argv[-2] == 'shellgate@192.168.1.20', argv[-3:]
    assert not any(flag == '-o' and value.startswith('ProxyCommand') for flag, value in options), 'no jump'


def test_a_jump_host_is_reached_with_its_own_key_and_the_same_options(paths):
    """Verify that a target with a `jump` reaches it with the jump host's key, its pinned host key and every option."""
    target = SshTarget(name='backup-box', description='x', host='10.0.4.17', port=22, user='shellgate', jump='bastion',
                       job_dir=None)
    jump = JumpHost(name='bastion', host='203.0.113.5', port=2200, user='gate')
    argv = ssh_argv(target, paths, jump, 'LINE')
    proxy = [value for flag, value in pairs(argv) if flag == '-o' and value.startswith('ProxyCommand=')]
    assert len(proxy) == 1, argv
    assert proxy[0] == 'ProxyCommand=' + jump_proxy(jump, paths), proxy[0]
    inner = shlex.split(jump_proxy(jump, paths))
    assert inner[0] == 'ssh' and inner[-3:] == ['-W', '%h:%p', 'gate@203.0.113.5'], inner
    inner_options = pairs(inner)
    for flag, value in zip(FORCED[::2], FORCED[1::2]):
        assert (flag, value) in inner_options, f'{flag} {value} must be forced on the jump too'
    assert ('-i', str(paths.keys / 'jump-bastion_ed25519')) in inner_options, "the jump host's own key is used"
    assert ('-o', f'UserKnownHostsFile={paths.known_hosts}') in inner_options, 'its host key is pinned the same way'
    assert ('-p', '2200') in inner_options, 'the jump host port is used'


def test_a_jump_host_path_with_a_space_is_quoted(tmp_path):
    """Verify that the jump connection is quoted for the shell that runs it, so a path with a space still works."""
    paths = InstancePaths(tmp_path / 'my config' / 'config.yaml')
    jump = JumpHost(name='bastion', host='203.0.113.5', port=22, user='gate')
    inner = shlex.split(jump_proxy(jump, paths))
    assert str(paths.keys / 'jump-bastion_ed25519') in inner, inner


def test_a_self_target_as_another_user(tmp_path):
    """Verify that a `self` channel for another user goes through `sudo -n -u` and `env -i` with HOME and the PATH."""
    target = SelfTarget(name='laptop', description='x', run_as='shellgate-local', job_dir=None)
    argv = self_argv(target, 'LINE', own_user='alice', home=tmp_path / 'home', systemd_scope=False)
    assert argv == ['sudo', '-n', '-u', 'shellgate-local', 'env', '-i', f'HOME={tmp_path / "home"}',
                    f'PATH={FIXED_PATH}', '/bin/sh', '-c', 'LINE'], argv


def test_a_self_target_as_the_layers_own_user(tmp_path):
    """Verify that a `self` channel as the layer's own user is the same command without `sudo`."""
    target = SelfTarget(name='laptop', description='x', run_as='alice', job_dir=None)
    argv = self_argv(target, 'LINE', own_user='alice', home=tmp_path, systemd_scope=False)
    assert argv == ['env', '-i', f'HOME={tmp_path}', f'PATH={FIXED_PATH}', '/bin/sh', '-c', 'LINE'], argv


def test_under_systemd_each_self_channel_gets_its_own_scope(tmp_path):
    """Verify that under systemd, a `self` channel starts through `systemd-run --user --scope --quiet`."""
    target = SelfTarget(name='laptop', description='x', run_as='shellgate-local', job_dir=None)
    argv = self_argv(target, 'LINE', own_user='alice', home=tmp_path, systemd_scope=True)
    assert argv[:4] == ['systemd-run', '--user', '--scope', '--quiet'] and argv[4:7] == ['sudo', '-n', '-u'], argv


@pytest.mark.parametrize(('cgroup', 'expected'), [
    ('0::/user.slice/user-1000.slice/user@1000.service/app.slice/shell-gate.service\n', True),
    ('0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-gnome-terminal.scope\n', False),
    ('0::/user.slice/user-1000.slice/session-3.scope\n', False),
    ('0::/system.slice/shell-gate.service\n', False),
    ('0::/\n', False),
    ('', False),
])
def test_the_layer_tells_it_runs_as_a_user_service_from_its_control_group(cgroup, expected):
    """Verify that only a service under the user's own systemd manager counts as running under systemd."""
    assert under_systemd_service(cgroup) is expected, cgroup


@pytest.mark.parametrize(('stderr', 'words'), [
    ('ssh: connect to host 192.0.2.7 port 22: Connection refused', 'cannot be reached at that address and port'),
    ('ssh: connect to host 192.0.2.7 port 22: Connection timed out', 'cannot be reached at that address and port'),
    ('ssh: connect to host 192.0.2.7 port 22: No route to host', 'cannot be reached at that address and port'),
    ('ssh: Could not resolve hostname nowhere: Name or service not known',
     'cannot be reached at that address and port'),
    ('@@@@\n@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n@@@@\nHost key verification failed.',
     "the target's key changed; confirm it with shell-gate target add"),
    ('No ED25519 host key is known for [127.0.0.1]:2222 and you have requested strict checking.\n'
     'Host key verification failed.', 'no host key is pinned for it; confirm one with shell-gate target add'),
    ('shellgate@192.0.2.7: Permission denied (publickey).',
     'the key was refused: the authorized_keys line is missing for that user, or from= does not match'),
])
def test_failures_are_named_in_plain_words_with_ssh_s_own_message(stderr, words):
    """Verify that each SSH failure is named in plain words, with SSH's own message next to it."""
    described = describe_failure(stderr)
    assert words in described, described
    assert stderr.splitlines()[-1] in described, 'the SSH message itself is kept'


def test_an_unknown_failure_keeps_the_message():
    """Verify that a failure with no plain words of its own still shows SSH's message."""
    assert describe_failure('kex_exchange_identification: read: Connection reset by peer') == (
        'the connection failed: kex_exchange_identification: read: Connection reset by peer')
    assert describe_failure('') == 'the connection failed with no message', 'an empty message still says something'


def test_a_control_group_that_cannot_be_read_needs_no_scope(monkeypatch):
    """Verify that a system with no readable `/proc/self/cgroup`, such as macOS, is taken as not under systemd."""
    class Missing:
        """A path that cannot be read."""

        def __init__(self, *parts):
            self.parts = parts

        def read_text(self, encoding=None):
            """Fail as a missing file does."""
            raise FileNotFoundError(2, 'No such file or directory', encoding)

    monkeypatch.setattr('shell_gate.transport.Path', Missing)
    assert needs_scope() is False, 'an unreadable control group means no scope'


async def test_a_channel_carries_its_output_and_stderr():
    """Verify that a channel delivers what the process read on stdin to its stdout, and what it printed to stderr."""
    channel = await SubprocessLauncher()(['sh', '-c', 'cat; echo oops >&2'], b'hello\n', new_session=False)
    assert await channel.stdout.read() == b'hello\n', 'stdin reaches the process'
    assert await channel.wait() == 0 and channel.returncode == 0, 'the exit code is kept'
    assert await channel.stderr_text() == 'oops\n', 'stderr is kept'


async def test_a_process_that_closes_its_stdin_early_is_not_an_error():
    """Verify that a process closing stdin before reading it all ends normally, with the broken pipe ignored.

    The process reads one byte before it closes stdin, so the close always comes once the layer has started writing
    more than a pipe holds, and the write fails with a broken pipe. A process closing stdin before the first write
    lets that write be dropped without any error, so the test would not always reach the broken pipe.
    """
    channel = await SubprocessLauncher()(['sh', '-c', 'head -c 1 >/dev/null; exec 0<&-; echo done'], b'x' * 1_000_000,
                                         new_session=True)
    assert await channel.wait() == 0, 'the process ended on its own'
    assert await channel.stdout.read() == b'done\n', 'its output still arrives'
    await asyncio.wait_for(channel._feeder, 5)  # pylint: disable=protected-access


async def test_killing_a_channel_with_no_transport_of_its_own():
    """Verify that a channel whose process object keeps no transport is still killed without error."""
    killed = []
    stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
    stdout.feed_eof()
    stderr.feed_eof()
    stdin = types.SimpleNamespace(close=lambda: None)
    process = types.SimpleNamespace(stdout=stdout, stderr=stderr, stdin=stdin, pid=0, kill=lambda: killed.append(1))
    channel = Channel(process, b'', new_session=False)
    channel.kill()
    assert killed == [1], 'the process is killed'
    await channel._feeder  # pylint: disable=protected-access


async def test_stderr_that_does_not_end_gives_nothing_after_two_seconds():
    """Verify that a process still holding stderr open after two seconds gives no stderr text, instead of a hang."""
    channel = await SubprocessLauncher()(['sh', '-c', 'echo partial >&2; sleep 30'], b'', new_session=True)
    assert await channel.stderr_text() == '', 'nothing is returned while stderr stays open'
    channel.kill()
    await channel.wait()
