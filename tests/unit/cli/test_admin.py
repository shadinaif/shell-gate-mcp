"""Tests for the commands that set up keys, host keys, certificates and targets, with fakes for every connection."""
# pylint: disable=redefined-outer-name,unused-argument,use-implicit-booleaness-not-comparison
import datetime
import ipaddress
import stat

import pytest
from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID

from shell_gate.audit import AuditLog
from shell_gate.cli.admin import (
    PROBE_TEXT,
    jump_add,
    jump_init,
    jump_rotate_key,
    jump_test,
    reach_all,
    rotate_key,
    scan_host_key,
    target_add,
    target_init,
    target_test,
    tls_command,
    tls_init,
)
from shell_gate.config import parse_config
from shell_gate.hostkeys import fingerprint, pinned_keys
from tests.helpers import UNREACHABLE, events, exit_frame, frame, free_port, make_cert, proc, started, write_private

HOST_KEY = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl'
SSH_TARGET = {'protocol': 'ssh', 'description': 'The LXD host.', 'host': '192.168.1.20', 'user': 'shellgate'}


class Console:
    """What a command prints, and the answers a person gives to its questions."""

    def __init__(self, *answers):
        self.lines = []
        self.answers = list(answers)
        self.questions = []

    def say(self, line):
        """Record a printed line."""
        self.lines.append(line)

    def ask(self, question):
        """Record a question and give the next answer."""
        self.questions.append(question)
        return self.answers.pop(0)

    @property
    def text(self):
        """Return everything printed."""
        return '\n'.join(self.lines)


@pytest.fixture
def ssh(setup):
    """Return the instance with an SSH target `lxd-host` added to its configuration, and its parsed configuration."""
    setup.change(targets={'here': setup.config['targets']['here'], 'lxd-host': SSH_TARGET},
                 target_groups={'all': ['here', 'lxd-host']},
                 jump_hosts={'bastion': {'host': '203.0.113.5', 'user': 'shellgate'}})
    return setup, parse_config(setup.raw, setup.paths), AuditLog(setup.storage / 'audit.log')


def test_target_init_creates_the_key_and_prints_the_line(ssh):
    """Verify that `target init` writes an owner-only key without a passphrase and prints a restricted line."""
    setup, config, audit = ssh
    console = Console()
    target_init(setup.paths, config, 'lxd-host', from_address='192.168.1.10', say=console.say, audit=audit)
    key = setup.paths.target_key('lxd-host')
    assert stat.S_IMODE(key.stat().st_mode) == 0o600, oct(key.stat().st_mode)
    public = key.with_name(key.name + '.pub').read_text().strip()
    assert f'restrict,from="192.168.1.10" {public.rsplit(" ", 1)[0]} shell-gate-mcp lxd-host' in console.text, console
    line = events(setup.storage, 'target_init')[-1]
    assert line['target'] == 'lxd-host' and line['fingerprint'].startswith('SHA256:'), line


def test_target_init_never_overwrites_a_key(ssh):
    """Verify that `target init` refuses to replace a key that exists, pointing at `rotate-key`."""
    setup, config, audit = ssh
    write_private(setup.paths.target_key('lxd-host'), 'old')
    with pytest.raises(RuntimeError) as caught:
        target_init(setup.paths, config, 'lxd-host', from_address='192.168.1.10', say=print, audit=audit)
    assert 'shell-gate target rotate-key lxd-host' in str(caught.value), str(caught.value)


def test_target_init_refuses_an_unknown_or_self_target(ssh):
    """Verify that `target init` works on SSH targets of the configuration only."""
    setup, config, audit = ssh
    for name in ('nowhere', 'here'):
        with pytest.raises(RuntimeError):
            target_init(setup.paths, config, name, from_address='192.168.1.10', say=print, audit=audit)


def test_jump_init_prints_a_forward_only_line(ssh):
    """Verify that `jump init` prints a line that lets the key forward and run nothing."""
    setup, config, audit = ssh
    console = Console()
    jump_init(setup.paths, config, 'bastion', from_address='192.168.1.10', say=console.say, audit=audit)
    public = setup.paths.jump_key('bastion').with_suffix('.pub').read_text().split()
    assert (f'restrict,port-forwarding,command="false",from="192.168.1.10" {public[0]} {public[1]} '
            'shell-gate-mcp bastion') in console.text, console.text
    assert events(setup.storage, 'jump_init')[-1]['jump_host'] == 'bastion', 'logged'


def test_fingerprints_and_pinned_keys(tmp_path):
    """Verify that host key fingerprints are SHA256 as SSH shows them, and pinned keys are found with their port."""
    assert fingerprint(HOST_KEY) == 'SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU', fingerprint(HOST_KEY)
    known = tmp_path / 'known_hosts'
    known.write_text(f'192.168.1.20 {HOST_KEY}\n[192.168.1.20]:2222 {HOST_KEY}\n# a comment\n')
    assert pinned_keys(known, '192.168.1.20', 22) == [HOST_KEY], 'the default port is written bare'
    assert pinned_keys(known, '192.168.1.20', 2222) == [HOST_KEY], 'another port is written in brackets'
    assert pinned_keys(known, '192.168.1.21', 22) == [], 'another host has none'


async def test_target_add_pins_the_key_after_a_yes(ssh):
    """Verify that `target add` shows the fingerprint, waits for a yes, saves the key and logs its fingerprint."""
    setup, config, audit = ssh

    async def scan(host, port, jump):
        assert (host, port, jump) == ('192.168.1.20', 22, None), (host, port, jump)
        return [f'192.168.1.20 {HOST_KEY}']

    console = Console('y')
    assert await target_add(setup.paths, config, 'lxd-host', ask=console.ask, say=console.say, audit=audit, scan=scan)
    assert fingerprint(HOST_KEY) in console.text, console.text
    assert pinned_keys(setup.paths.known_hosts, '192.168.1.20', 22) == [HOST_KEY], 'the key is pinned'
    assert events(setup.storage, 'target_add')[-1]['fingerprint'] == fingerprint(HOST_KEY), 'logged'


async def test_target_add_without_a_yes_changes_nothing(ssh):
    """Verify that a person who does not confirm leaves `known_hosts` as it was."""
    setup, config, audit = ssh

    async def scan(host, port, jump):
        return [f'192.168.1.20 {HOST_KEY}']

    assert not await target_add(setup.paths, config, 'lxd-host', ask=Console('n').ask, say=print, audit=audit,
                                scan=scan)
    assert setup.paths.known_hosts.read_text() == '', 'nothing pinned'


async def test_target_add_replaces_a_changed_key(ssh):
    """Verify that confirming a new key replaces the old one for that host, and keeps other hosts."""
    setup, config, audit = ssh
    other = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJ5cNGs6MeRfY0tAKYAUnkrJh4xP9chmL4H1W2t2dbdz'
    setup.paths.known_hosts.write_text(f'192.168.1.20 {other}\n10.0.0.1 {other}\n')

    async def scan(host, port, jump):
        return [f'192.168.1.20 {HOST_KEY}']

    await target_add(setup.paths, config, 'lxd-host', ask=Console('y').ask, say=print, audit=audit, scan=scan)
    assert pinned_keys(setup.paths.known_hosts, '192.168.1.20', 22) == [HOST_KEY], 'the old key is gone'
    assert pinned_keys(setup.paths.known_hosts, '10.0.0.1', 22) == [other], 'other hosts keep theirs'


def test_tls_init_makes_a_leaf_that_signs_nothing(tmp_path):
    """Verify the certificate `tls init` makes: 825 days, its names, a leaf that can sign no other certificate."""
    cert_path, key_path = tmp_path / 'tls_cert.pem', tmp_path / 'tls_key.pem'
    names = tls_init(cert_path, key_path, ['10.50.130.1', 'gate.example.com', '203.0.113.7'])
    assert names == ['10.50.130.1', 'gate.example.com', '203.0.113.7'], names
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    life = cert.not_valid_after_utc - cert.not_valid_before_utc
    assert life == datetime.timedelta(days=825), life
    alt = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert alt.get_values_for_type(x509.IPAddress) == [ipaddress.ip_address('10.50.130.1'),
                                                       ipaddress.ip_address('203.0.113.7')], alt
    assert alt.get_values_for_type(x509.DNSName) == ['gate.example.com'], alt
    basic = cert.extensions.get_extension_for_class(x509.BasicConstraints)
    assert basic.value.ca is False and basic.critical, basic
    usage = cert.extensions.get_extension_for_class(x509.KeyUsage).value
    assert usage.digital_signature and not usage.key_cert_sign and not usage.crl_sign, usage
    extended = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert list(extended) == [ExtendedKeyUsageOID.SERVER_AUTH], list(extended)
    cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier)
    cert.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier)
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600, oct(key_path.stat().st_mode)


def test_tls_command_prints_the_lines_for_config(setup):
    """Verify that `tls init` never writes `config.yaml`: it prints the `tls:` lines with paths next to it."""
    before = setup.raw
    console = Console()
    config = parse_config(setup.raw, setup.paths)
    audit = AuditLog(setup.storage / 'audit.log')
    assert tls_command(setup.paths, config, [], ask=console.ask, say=console.say, audit=audit)
    assert setup.raw == before, 'config.yaml is written by hand only'
    assert 'cert: keys/tls_cert.pem' in console.text and 'key: keys/tls_key.pem' in console.text, console.text
    assert 'names: 127.0.0.1' in console.text, 'every name the certificate holds is printed'
    assert events(setup.storage, 'tls_init')[-1]['fingerprint'].startswith('SHA256:'), 'logged with a fingerprint'


def test_renewing_keeps_the_names_unless_new_ones_are_given(setup):
    """Verify that running `tls init` again shows what it replaces, waits for a yes and keeps the names."""
    config = parse_config(setup.raw, setup.paths)
    audit = AuditLog(setup.storage / 'audit.log')
    tls_command(setup.paths, config, ['gate.example.com'], ask=Console().ask, say=print, audit=audit)
    console = Console('y')
    assert tls_command(setup.paths, config, [], ask=console.ask, say=console.say, audit=audit)
    assert str(setup.paths.tls_cert) in console.text and 'gate.example.com' in console.text, console.text
    assert 'shell-gate reload' in console.text, 'it ends by saying to run reload'
    cert = x509.load_pem_x509_certificate(setup.paths.tls_cert.read_bytes())
    alt = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert alt.get_values_for_type(x509.DNSName) == ['gate.example.com'], 'the names are kept'
    replaced = Console('y')
    tls_command(setup.paths, config, ['other.example.com'], ask=replaced.ask, say=replaced.say, audit=audit)
    cert = x509.load_pem_x509_certificate(setup.paths.tls_cert.read_bytes())
    alt = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert alt.get_values_for_type(x509.DNSName) == ['other.example.com'], 'new names replace the old ones'
    assert ipaddress.ip_address('127.0.0.1') in alt.get_values_for_type(x509.IPAddress), 'the listen address stays'


def test_renewing_without_a_yes_changes_nothing(setup):
    """Verify that a renewal refused by the person leaves both files as they were."""
    config = parse_config(setup.raw, setup.paths)
    audit = AuditLog(setup.storage / 'audit.log')
    tls_command(setup.paths, config, [], ask=Console().ask, say=print, audit=audit)
    before = setup.paths.tls_cert.read_bytes()
    assert not tls_command(setup.paths, config, [], ask=Console('n').ask, say=print, audit=audit)
    assert setup.paths.tls_cert.read_bytes() == before, 'nothing replaced'


def prepared(setup, launcher, name='lxd-host'):
    """Return the arguments for a `target test` of an SSH target with its key and pinned host key."""
    write_private(setup.paths.target_key('lxd-host'), 'key')
    setup.paths.known_hosts.write_text(f'192.168.1.20 {HOST_KEY}\n')
    return parse_config(setup.raw, setup.paths), name


def script_a_good_target(launcher, quote='quoted test string'):
    """Script every channel of a target test that passes."""
    launcher.on('probe', proc(frame('HELLO'), frame('PROBE', '/bin/bash'), frame('QUOTE', quote.encode().hex())))
    launcher.on('start', proc(started(), exit_frame()), proc(started(), exit_frame()),
                proc(started(keeper=7100, group=7101), hang=True))
    launcher.on('status', proc(frame('STATUS', '1', '1', '0')))
    launcher.on('stop', proc(exit_frame(how='stopped', code=None, signal='TERM'), frame('STOP', 'keeper', '1')))
    launcher.on('clean', proc(frame('CLEANED')), proc(frame('CLEANED')), proc(frame('CLEANED')))


async def run_test(ssh, launcher, name='lxd-host'):
    """Run `target test` and return its result and what it printed."""
    setup, _, audit = ssh
    config, name = prepared(setup, launcher, name)
    console = Console()
    ok = await target_test(setup.paths, config, name, launcher=launcher, say=console.say, audit=audit,
                           probe_text='quoted test string')
    return ok, console.text


async def test_target_test_passes_on_a_good_target(ssh, launcher):
    """Verify every step of `target test` on a target that passes, and that it is logged but makes no job."""
    script_a_good_target(launcher)
    ok, text = await run_test(ssh, launcher)
    assert ok, text
    modes = [call.mode for call in launcher.calls]
    assert modes[:4] == ['probe', 'start', 'start', 'start'], modes
    assert launcher.of('start')[0].words[-2:] == ['--', 'true'], 'the exec kind runs true'
    assert launcher.of('start')[1].stdin == b'7\nexit 0\n', 'the script kind runs exit 0'
    assert launcher.of('start')[2].words[-2:] == ['sleep', '300'], 'the test job is a sleep under a keeper'
    assert 'status' in modes and 'stop' in modes, 'it checks the job outlived its channel, then stops it'
    assert launcher.of('probe')[0].wrapper_args[6] == 'quoted test string', 'the quoted string travels'
    line = events(ssh[0].storage, 'target_test')[-1]
    assert (line['target'], line['ok']) == ('lxd-host', True), line
    assert not (ssh[0].storage / 'jobs').exists() or not list((ssh[0].storage / 'jobs').iterdir()), 'no job is made'


@pytest.mark.parametrize(('script', 'words'), [
    (lambda launcher: launcher.on('probe', proc(code=255, stderr=UNREACHABLE)),
     'the target cannot be reached at that address and port'),
    (lambda launcher: launcher.on('probe', proc(code=255, stderr='Host key verification failed.')),
     'confirm it with shell-gate target add'),
    (lambda launcher: launcher.on('probe', proc(code=255, stderr='shellgate@h: Permission denied (publickey).')),
     'the key was refused'),
    (lambda launcher: launcher.on('probe', proc(frame('NOBASH5', '/bin/bash:3.2.57'), code=1)),
     'scripts cannot run on this target: no bash 5 or newer'),
    (lambda launcher: launcher.on('probe', proc(frame('HELLO'), frame('FAIL', 'job_dir ~/.shell-gate/jobs can be '
                                                                      'read by others'), code=1)),
     'job_dir ~/.shell-gate/jobs can be read by others'),
    (lambda launcher: launcher.on('probe', proc(frame('HELLO'), frame('PROBE', '/usr/bin/fish'),
                                                frame('QUOTE', 'quoted'.encode().hex()))),
     'the shell that parses the command line, /usr/bin/fish, did not read a quoted test string exactly'),
])
async def test_each_failure_is_named_in_plain_words(ssh, launcher, script, words):
    """Verify that each way a target can fail `target test` is named in plain words, and logged."""
    script(launcher)
    ok, text = await run_test(ssh, launcher)
    assert not ok and words in text, text
    assert events(ssh[0].storage, 'target_test')[-1]['ok'] is False, 'the failure is logged'


async def test_a_target_that_kills_a_sessions_processes(ssh, launcher):
    """Verify that a test job gone once its first channel closed fails with its own line naming the fix."""
    script_a_good_target(launcher)
    launcher.scripts['status'] = []
    launcher.on('status', proc(frame('STATUS', '0', '0', '0')))
    ok, text = await run_test(ssh, launcher)
    assert not ok, text
    assert 'did not survive its connection' in text and 'KillUserProcesses=yes' in text, text
    assert 'KillExcludeUsers' in text, 'the fix is named'


async def test_a_test_job_that_does_not_stop(ssh, launcher):
    """Verify that a stopper that saw no `exit` within 15 seconds fails the test, saying which."""
    script_a_good_target(launcher)
    launcher.scripts['stop'] = []
    launcher.on('stop', proc(frame('STOP', 'timeout', '0')))
    ok, text = await run_test(ssh, launcher)
    assert not ok and 'the test job did not stop: the stopper got no exit record within 15 seconds' in text, text


async def test_a_self_target_test_names_a_failing_sudo(setup, launcher):
    """Verify that a `self` target as another user whose sudo rule asks for a password says so."""
    setup.change(targets={'here': {'protocol': 'self', 'description': 'x', 'run_as': 'shellgate-local'}})
    config = parse_config(setup.raw, setup.paths)
    launcher.on('probe', proc(code=1, stderr='sudo: a password is required'))
    console = Console()
    ok = await target_test(setup.paths, config, 'here', launcher=launcher, say=console.say,
                           audit=AuditLog(setup.storage / 'audit.log'), probe_text='quoted test string')
    assert not ok and 'the sudo rule for the run_as user is missing or asks for a password' in console.text, console


async def test_rotate_key_switches_only_once_the_new_key_works(ssh, launcher):
    """Verify that `rotate-key` keeps the old key until a connection with the new one passes, then replaces it."""
    setup, config, audit = ssh
    write_private(setup.paths.target_key('lxd-host'), 'old key')
    setup.paths.known_hosts.write_text(f'192.168.1.20 {HOST_KEY}\n')
    launcher.on('probe', proc(code=255, stderr='Permission denied (publickey).'))
    console = Console('')
    assert not await rotate_key(setup.paths, config, 'lxd-host', ask=console.ask, say=console.say, audit=audit,
                                launcher=launcher, from_address='192.168.1.10')
    assert setup.paths.target_key('lxd-host').read_text() == 'old key', 'a failed rotation keeps the old key'
    new_key = str(setup.paths.target_key('lxd-host')) + '.new'
    assert new_key in launcher.of('probe')[0].argv, 'the test used the new key'
    launcher.on('probe', proc(frame('HELLO'), frame('PROBE', '/bin/bash'),
                              frame('QUOTE', 'quoted test string'.encode().hex())))
    again = Console('')
    assert await rotate_key(setup.paths, config, 'lxd-host', ask=again.ask, say=again.say, audit=audit,
                            launcher=launcher, from_address='192.168.1.10')
    assert setup.paths.target_key('lxd-host').read_text() != 'old key', 'the new key took over'
    assert 'restrict,from="192.168.1.10"' in again.text, 'the new line is printed to add on the target'
    assert events(setup.storage, 'target_rotate_key')[-1]['fingerprint'].startswith('SHA256:'), 'logged'


def test_jump_init_works_on_jump_hosts_only_and_never_overwrites_a_key(ssh):
    """Verify that `jump init` refuses a name that is no jump host, and a key that exists, pointing at rotate-key."""
    setup, config, audit = ssh
    with pytest.raises(RuntimeError) as caught:
        jump_init(setup.paths, config, 'lxd-host', from_address='192.168.1.10', say=print, audit=audit)
    assert str(caught.value) == 'lxd-host is not a jump host of this instance', str(caught.value)
    write_private(setup.paths.jump_key('bastion'), 'old')
    with pytest.raises(RuntimeError) as caught:
        jump_init(setup.paths, config, 'bastion', from_address='192.168.1.10', say=print, audit=audit)
    assert 'shell-gate jump rotate-key bastion' in str(caught.value), str(caught.value)


async def test_jump_add_pins_the_key_after_a_yes(ssh):
    """Verify that `jump add` shows the jump host's key, pins it after a yes, and logs it; a no saves nothing."""
    setup, config, audit = ssh

    async def scan(host, port, jump):
        assert (host, port, jump) == ('203.0.113.5', 22, None), (host, port, jump)
        return [f'203.0.113.5 {HOST_KEY}']

    assert not await jump_add(setup.paths, config, 'bastion', ask=Console('n').ask, say=print, audit=audit, scan=scan)
    assert pinned_keys(setup.paths.known_hosts, '203.0.113.5', 22) == [], 'a no saves nothing'
    assert await jump_add(setup.paths, config, 'bastion', ask=Console('y').ask, say=print, audit=audit, scan=scan)
    assert pinned_keys(setup.paths.known_hosts, '203.0.113.5', 22) == [HOST_KEY], 'the key is pinned'
    assert events(setup.storage, 'jump_add')[-1]['fingerprint'] == fingerprint(HOST_KEY), 'logged'
    with pytest.raises(RuntimeError):
        await jump_add(setup.paths, config, 'nowhere', ask=Console('y').ask, say=print, audit=audit, scan=scan)


async def test_a_host_that_offers_no_key_pins_nothing(ssh):
    """Verify that a host that cannot be reached, scanned for real, offers no key, and nothing is asked or saved."""
    setup, config, audit = ssh
    port = free_port()
    lines = await scan_host_key(setup.paths, '127.0.0.1', port, None)
    assert lines == [], lines
    setup.change(targets={'here': setup.config['targets']['here'],
                          'lxd-host': dict(SSH_TARGET, host='127.0.0.1', port=port)})
    config = parse_config(setup.raw, setup.paths)
    console = Console()
    assert not await target_add(setup.paths, config, 'lxd-host', ask=console.ask, say=console.say, audit=audit)
    assert console.lines == [f'lxd-host at 127.0.0.1 port {port} offered no host key; check that it can be reached']


def test_a_certificate_made_by_hand_keeps_its_names_and_gains_the_address(setup):
    """Verify that renewing a certificate that does not name the listen address adds it first, keeping the others."""
    make_cert(setup.paths.tls_cert, setup.paths.tls_key, ['gate.example.com'])
    console = Console('y')
    assert tls_command(setup.paths, parse_config(setup.raw, setup.paths), [], ask=console.ask, say=console.say,
                       audit=AuditLog(setup.storage / 'audit.log'))
    assert 'names: 127.0.0.1, gate.example.com' in console.text, console.text


@pytest.mark.parametrize(('change', 'words'), [
    (lambda launcher: launcher.scripts.update(start=[proc(code=255, stderr=UNREACHABLE)]),
     'FAILED  a command, as exec runs one: the target cannot be reached'),
    (lambda launcher: launcher.scripts.update(start=[proc(started(), exit_frame(code=127), stderr='true: not found')]),
     'FAILED  a command, as exec runs one: the exec kind did not run: the connection failed: true: not found'),
    (lambda launcher: launcher.scripts.update(start=[proc(started(), exit_frame()), proc(started(), exit_frame()),
                                                     proc(frame('HELLO'), frame('NOKEEPER'))]),
     'FAILED  a job outlives its connection and stops: the test job did not start'),
    (lambda launcher: launcher.scripts.update(start=[proc(started(), exit_frame()), proc(started(), exit_frame()),
                                                     proc(code=255, stderr=UNREACHABLE)]),
     'FAILED  a job outlives its connection and stops: the target cannot be reached'),
    (lambda launcher: launcher.scripts.update(stop=[proc(code=255, stderr=UNREACHABLE)]),
     'FAILED  a job outlives its connection and stops: the test job did not stop: the target cannot be reached'),
    (lambda launcher: launcher.scripts.update(stop=[proc(frame('STOP', 'group', '0'))]),
     "FAILED  a job outlives its connection and stops: the test job did not stop: the command's group did not end"),
])
async def test_each_later_step_of_target_test_names_its_failure(ssh, launcher, change, words):
    """Verify that a failure after the probe, in the exec, script or survival step, is named with its step."""
    script_a_good_target(launcher)
    change(launcher)
    ok, text = await run_test(ssh, launcher)
    assert not ok and words in text, text


async def test_target_test_of_an_unknown_target(ssh, launcher):
    """Verify that `target test` of a name that is no target is refused."""
    setup, config, audit = ssh
    with pytest.raises(RuntimeError) as caught:
        await target_test(setup.paths, config, 'nowhere', launcher=launcher, say=print, audit=audit)
    assert str(caught.value) == 'nowhere is not a target of this instance', str(caught.value)


@pytest.mark.parametrize(('script', 'ok', 'words'), [
    (proc(code=1, stderr=''), True, 'ok      jump host bastion takes its key and runs no command'),
    (proc(code=0), True, 'the key for jump host bastion can run commands there'),
    (proc(code=255, stderr=UNREACHABLE), False, 'FAILED  jump host bastion: the target cannot be reached'),
])
async def test_jump_test(ssh, launcher, script, ok, words):
    """Verify that `jump test` passes a forward-only key, warns about one that runs commands, and names a fault."""
    setup, config, audit = ssh
    launcher.on('', script)
    console = Console()
    assert await jump_test(setup.paths, config, 'bastion', launcher=launcher, say=console.say, audit=audit) is ok
    assert words in console.text, console.text
    assert events(setup.storage, 'jump_test')[-1]['ok'] is ok, 'every test is logged'
    with pytest.raises(RuntimeError):
        await jump_test(setup.paths, config, 'nowhere', launcher=launcher, say=print, audit=audit)


async def test_reach_all_tests_every_jump_host_and_ssh_target(ssh, launcher):
    """Verify that the reach check tests each jump host and each SSH target, each line marked with its name."""
    setup, _, audit = ssh
    config, _ = prepared(setup, launcher)
    launcher.on('', proc(code=1))
    script_a_good_target(launcher, quote=PROBE_TEXT)
    console = Console()
    assert await reach_all(setup.paths, config, launcher=launcher, say=console.say, audit=audit) == {'lxd-host': True}
    assert console.lines[0] == 'bastion: ok      jump host bastion takes its key and runs no command', console.lines
    assert all(line.startswith('lxd-host: ') for line in console.lines[1:]), console.lines


async def test_jump_rotate_key_switches_only_once_the_new_key_works(ssh, launcher):
    """Verify that a jump host's key is replaced only once a connection with the new one works."""
    setup, config, audit = ssh
    write_private(setup.paths.jump_key('bastion'), 'old key')
    launcher.on('', proc(code=255, stderr='shellgate@h: Permission denied (publickey).'))
    console = Console('')
    assert not await jump_rotate_key(setup.paths, config, 'bastion', ask=console.ask, say=console.say, audit=audit,
                                     launcher=launcher, from_address='192.168.1.10')
    assert setup.paths.jump_key('bastion').read_text() == 'old key', 'a failed rotation keeps the old key'
    assert 'FAILED  the new key does not work yet, so the old one stays: the key was refused' in console.text
    launcher.on('', proc(code=1))
    again = Console('')
    assert await jump_rotate_key(setup.paths, config, 'bastion', ask=again.ask, say=again.say, audit=audit,
                                 launcher=launcher, from_address='192.168.1.10')
    assert setup.paths.jump_key('bastion').read_text() != 'old key', 'the new key took over'
    assert 'restrict,port-forwarding,command="false",from="192.168.1.10"' in again.text, again.text
    assert events(setup.storage, 'jump_rotate_key')[-1]['fingerprint'].startswith('SHA256:'), 'logged'
    with pytest.raises(RuntimeError):
        await jump_rotate_key(setup.paths, config, 'nowhere', ask=again.ask, say=print, audit=audit,
                              launcher=launcher, from_address='192.168.1.10')


async def test_a_scan_through_a_jump_host_goes_through_it_and_reads_every_key(ssh, monkeypatch):
    """Verify that scanning a host behind a jump host goes through it with its own key, and reads each key offered."""
    setup, config, _ = ssh
    seen = []

    class Finished:
        """A finished `ssh` process."""

        async def wait(self):
            """Return at once."""
            return 255

    async def run(*argv, **kwargs):
        seen.append(argv)
        found = next(word for word in argv if word.startswith('UserKnownHostsFile=')).split('=', 1)[1]
        with open(found, 'w', encoding='utf-8') as known:
            known.write(f'\n10.0.0.2 {HOST_KEY}\n10.0.0.2 ecdsa-sha2-nistp256 AAAAE2Vj\n')
        return Finished()

    monkeypatch.setattr('shell_gate.cli.admin.asyncio.create_subprocess_exec', run)
    lines = await scan_host_key(setup.paths, '10.0.0.2', 2222, config.jump_hosts['bastion'])
    assert lines == [f'[10.0.0.2]:2222 {HOST_KEY}', '[10.0.0.2]:2222 ecdsa-sha2-nistp256 AAAAE2Vj'], lines
    proxy = next(word for word in seen[0] if word.startswith('ProxyCommand='))
    assert str(setup.paths.jump_key('bastion')) in proxy and '203.0.113.5' in proxy, proxy
