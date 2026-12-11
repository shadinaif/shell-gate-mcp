"""Tests for the startup checks, with a fake system in place of the machine's users, sudo, bash and interfaces."""
# pylint: disable=redefined-outer-name,use-implicit-booleaness-not-comparison
import datetime
import ipaddress
import socket
import stat
import subprocess

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from shell_gate.startup import LOOPBACK_WARNING, SystemProbe, check_instance, platform_problem, wait_for_address
from tests.helpers import HOME, USER, make_cert, write_private
from tests.unit.rigs import FakeProbe

ED25519_LINE = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl'


def check(setup, probe=None, serving=False, reloading=False):
    """Run the startup checks on an instance and return the configuration and the report."""
    return check_instance(setup.paths, setup.raw, probe=probe or FakeProbe(), serving=serving, reloading=reloading)


def listen_warnings(report):
    """Return the warnings about the address and the certificate, leaving out those about `self` targets."""
    return [warning for warning in report.warnings if not warning.startswith('target ')]


def problems(setup, **kwargs):
    """Return the problems the startup checks find."""
    return check(setup, **kwargs)[1].problems


def listen(**changes):
    """Return a `listen` section with changes."""
    section = {'address': '127.0.0.1', 'port': 8750, 'allow_from': ['127.0.0.1'], 'tls': 'disabled'}
    section.update(changes)
    return section


def test_a_valid_instance_passes_with_the_loopback_warning(setup):
    """Verify that the sample instance passes, and a loopback address gives its warning every time."""
    config, report = check(setup)
    assert report.problems == [] and config is not None, report.problems
    assert listen_warnings(report) == [LOOPBACK_WARNING], report.warnings
    assert LOOPBACK_WARNING == (
        'This is allowed for development and testing purposes only. Having the client and the MCP server on the same '
        'machine will most likely defeat the purpose of the MCP server itself, and make it a burden: an extra, '
        'unneeded layer.'), 'the warning reads as the docs give it'


@pytest.mark.parametrize(('system', 'euid', 'message'), [
    ('Windows', 1000, 'shell-gate supports Linux and macOS only'),
    ('FreeBSD', 1000, 'shell-gate supports Linux and macOS only'),
    ('Linux', 0, 'shell-gate must not run as root'),
    ('Darwin', 0, 'shell-gate must not run as root'),
    ('Linux', 1000, None),
    ('Darwin', 501, None),
])
def test_platform_and_root(system, euid, message):
    """Verify that any system but Linux and macOS, and root, stop startup before any other check."""
    assert platform_problem(system, euid) == message, (system, euid)


@pytest.mark.parametrize('name', ['config', 'tokens', 'known_hosts'])
def test_files_holding_secrets_are_owner_only(setup, name):
    """Verify that the configuration, `tokens.yaml` and `known_hosts` are refused when others can read them."""
    path = getattr(setup.paths, name)
    path.chmod(0o644)
    assert f'{path} can be read by others than its owner; run chmod 600 {path}' in problems(setup), problems(setup)


def test_the_keys_folder_is_owner_only(setup):
    """Verify that `keys/` is refused when others can read it."""
    setup.paths.keys.chmod(0o755)
    keys = setup.paths.keys
    assert f'{keys} can be read by others than its owner; run chmod 700 {keys}' in problems(setup), problems(setup)


def test_the_configuration_must_not_sit_inside_commands(setup):
    """Verify that a configuration file inside `commands/` is refused, so nothing installed can touch it."""
    inside = setup.paths.commands / 'config.yaml'
    write_private(inside, setup.raw)
    setup.paths = type(setup.paths)(inside)
    assert 'config.yaml must not sit inside commands/ or the job folders' in problems(setup), problems(setup)


def ssh_setup(setup, pin=True, key=True, port=22):
    """Add an SSH target, with or without its key and pinned host key."""
    target = {'protocol': 'ssh', 'description': 'The LXD host.', 'host': '192.168.1.20', 'port': port,
              'user': 'shellgate'}
    setup.change(targets={'here': setup.config['targets']['here'], 'lxd-host': target},
                 target_groups={'all': ['here', 'lxd-host']})
    if key:
        write_private(setup.paths.target_key('lxd-host'), 'key')
    if pin:
        host = '192.168.1.20' if port == 22 else f'[192.168.1.20]:{port}'
        setup.paths.known_hosts.write_text(f'{host} {ED25519_LINE}\n')


def test_an_ssh_target_with_its_key_and_pinned_host_passes(setup):
    """Verify that an SSH target with its key and a pinned host key passes, on the default port and another one."""
    ssh_setup(setup)
    assert problems(setup) == [], problems(setup)
    ssh_setup(setup, port=2222)
    assert problems(setup) == [], 'a host key pinned with its port is found'


def test_an_ssh_target_without_its_key(setup):
    """Verify that an SSH target without its key stops startup, naming the command that creates it."""
    ssh_setup(setup, key=False)
    assert 'no key for lxd-host; run shell-gate target init lxd-host' in problems(setup), problems(setup)


def test_an_ssh_key_others_can_read(setup):
    """Verify that a key readable by anyone but its owner stops startup."""
    ssh_setup(setup)
    key = setup.paths.target_key('lxd-host')
    key.chmod(0o640)
    assert f'{key} can be read by others than its owner; run chmod 600 {key}' in problems(setup), problems(setup)


def test_an_ssh_target_without_a_pinned_host_key(setup):
    """Verify that an SSH target whose host key is not pinned stops startup, naming `target add`."""
    ssh_setup(setup, pin=False)
    assert 'no host key pinned for lxd-host; run shell-gate target add lxd-host' in problems(setup), problems(setup)


def test_a_jump_host_needs_its_key_and_host_key(setup):
    """Verify that a jump host without its key or its pinned host key stops startup, naming its own commands."""
    ssh_setup(setup)
    setup.change(jump_hosts={'bastion': {'host': '203.0.113.5', 'user': 'shellgate'}})
    found = problems(setup)
    assert 'no key for jump host bastion; run shell-gate jump init bastion' in found, found
    assert 'no host key pinned for jump host bastion; run shell-gate jump add bastion' in found, found


def test_a_self_target_whose_user_does_not_exist(setup):
    """Verify that a `run_as` naming no real user stops startup."""
    setup.change(targets={'here': {'protocol': 'self', 'description': 'x', 'run_as': 'ghost'}})
    assert "targets.here.run_as names user 'ghost', who does not exist" in problems(setup), problems(setup)


def test_a_self_target_as_another_user_needs_sudo(setup):
    """Verify that `sudo -n -u <user> true` must work for another `run_as` user."""
    setup.change(targets={'here': {'protocol': 'self', 'description': 'x', 'run_as': 'shellgate-local'}})
    assert problems(setup) == [], 'a working sudo rule passes'
    found = problems(setup, probe=FakeProbe(sudo=False))
    assert ('sudo -n -u shellgate-local true failed for targets.here: the sudo rule for the run_as user is missing '
            'or asks for a password') in found, found


def test_a_self_target_needs_bash_5(setup):
    """Verify that a `self` target with no bash 5 or newer in the fixed list stops startup, naming each bash found."""
    found = problems(setup, probe=FakeProbe(bashes=[('/bin/bash', '3.2.57')]))
    assert ('targets.here: no bash 5 or newer in /opt/homebrew/bin/bash, /usr/local/bin/bash, /usr/bin/bash and '
            '/bin/bash: found /bin/bash 3.2.57; install one with brew install bash, or link one into '
            '/usr/local/bin/bash') in found, found


def test_a_self_target_as_the_layers_own_user_warns(setup):
    """Verify that a `self` target running as the layer's own user gives its warning at every start."""
    warnings = check(setup)[1].warnings
    expected = "target here runs commands as shell-gate's own user"
    assert any(warning.startswith(expected) for warning in warnings), warnings


def test_an_address_not_yet_on_an_interface_is_waited_for(setup):
    """Verify that with every other check passing, an address on no interface is to be waited for, not refused."""
    setup.change(listen=listen(address='10.99.0.1', allow_from=['10.99.0.2']))
    config, report = check(setup, probe=FakeProbe(addresses=['127.0.0.1']))
    assert report.problems == [] and report.address_missing and config is not None, report


def test_an_address_missing_with_other_problems_stops_at_once(setup):
    """Verify that another broken check stops startup at once, naming the missing address too, without waiting."""
    setup.change(listen=listen(address='10.99.0.1'), default_target='nowhere')
    report = check(setup, probe=FakeProbe(addresses=['127.0.0.1']))[1]
    assert not report.address_missing, 'nothing waits while another check fails'
    assert 'listen.address 10.99.0.1 is not on any interface of this machine; found: 127.0.0.1' in report.problems


def test_tls_disabled_on_a_network_address_warns(setup):
    """Verify that TLS disabled on any address but a loopback one warns, and starts."""
    setup.change(listen=listen(address='10.0.1.5', allow_from=['10.0.1.9']))
    _, report = check(setup)
    assert report.problems == [], report.problems
    expected = ('TLS is disabled on 10.0.1.5: every token and job output crosses the network in plain text. This is '
                'safe only on a network where every machine is yours.')
    assert listen_warnings(report) == [expected], report.warnings


def test_tls_disabled_on_ipv6_loopback_gives_the_loopback_warning_only(setup):
    """Verify that `::1` counts as loopback, with no plain-text warning."""
    setup.change(listen=listen(address='::1', allow_from=['::1']))
    assert listen_warnings(check(setup)[1]) == [LOOPBACK_WARNING], check(setup)[1].warnings


def tls_setup(setup, address='10.50.130.1', **cert_args):
    """Place a certificate and key for `address` and turn TLS on."""
    make_cert(setup.paths.tls_cert, setup.paths.tls_key, cert_args.pop('names', [address]), **cert_args)
    setup.change(listen=listen(address=address, allow_from=['10.50.130.123'],
                               tls={'cert': 'keys/tls_cert.pem', 'key': 'keys/tls_key.pem'}))


def test_a_good_certificate_passes_quietly(setup):
    """Verify that a fresh leaf certificate naming the listen address passes with no warning."""
    tls_setup(setup)
    _, report = check(setup)
    assert (report.problems, listen_warnings(report)) == ([], []), report


def test_an_expired_certificate_stops_startup(setup):
    """Verify that an expired certificate stops startup, naming `tls init`."""
    tls_setup(setup, days_old=900, valid_days=825)
    found = problems(setup)
    assert any('has expired' in problem and 'shell-gate tls init' in problem for problem in found), found


def test_a_certificate_not_naming_the_address_stops_startup(setup):
    """Verify that a certificate that does not name the listen address stops startup."""
    tls_setup(setup, names=['gate.example.com'])
    found = problems(setup)
    assert any('does not name 10.50.130.1' in problem and 'shell-gate tls init' in problem for problem in found), found


def test_an_old_certificate_warns_and_starts(setup):
    """Verify that a certificate older than `warn_after_days` warns, naming its age and the limit, and starts."""
    tls_setup(setup, days_old=45)
    _, report = check(setup)
    assert report.problems == [], report.problems
    expected = ('the TLS certificate is 45 days old, past warn_after_days 30; run shell-gate tls init to make a new '
                'one')
    assert listen_warnings(report) == [expected], report.warnings


def test_an_authority_certificate_warns_and_starts(setup):
    """Verify that a certificate that can sign others warns, and the server still serves it."""
    tls_setup(setup, authority=True)
    _, report = check(setup)
    assert report.problems == [], report.problems
    expected = ('the TLS certificate is an authority: a copy of its key could sign a certificate for any site its '
                'clients visit; tls init makes one that cannot')
    assert listen_warnings(report) == [expected], report.warnings


def test_a_tls_key_others_can_read(setup):
    """Verify that the TLS private key must be readable only by its owner."""
    tls_setup(setup)
    setup.paths.tls_key.chmod(0o644)
    key = setup.paths.tls_key
    assert f'{key} can be read by others than its owner; run chmod 600 {key}' in problems(setup), problems(setup)


def test_a_missing_certificate(setup):
    """Verify that a certificate that cannot be read stops startup."""
    setup.change(listen=listen(tls={'cert': 'keys/none.pem', 'key': 'keys/none-key.pem'}))
    found = problems(setup)
    assert any(problem.startswith('the TLS certificate') and 'cannot be read' in problem for problem in found), found


def test_a_channel_whose_extra_is_missing(setup):
    """Verify that a listed channel whose extra is not installed stops startup, naming the install command."""
    setup.change(approvals={'channels': {'telegram': {'bot_token': '1:A', 'chat_id': 5, 'allowed_users': [7]}}})
    found = problems(setup, probe=FakeProbe(extras=['slack']))
    assert ('approvals.channels.telegram needs the telegram extra; install it with '
            "uv tool install 'shell-gate-mcp[telegram]'") in found, found


def test_the_storage_folder_is_owner_only_and_made_when_missing(setup, tmp_path):
    """Verify that a missing storage folder is created owner-only, and one others can read is refused."""
    fresh = tmp_path / 'fresh-state'
    setup.change(storage={'dir': str(fresh)})
    assert problems(setup) == [] and stat.S_IMODE(fresh.stat().st_mode) == 0o700, oct(fresh.stat().st_mode)
    fresh.chmod(0o755)
    assert f'{fresh} can be read by others than its owner; run chmod 700 {fresh}' in problems(setup), problems(setup)


def test_pack_problems_stop_startup(setup):
    """Verify that a broken pack is one of the problems startup reports."""
    (setup.paths.commands / 'sample' / '_tests').mkdir()
    setup.lock()
    assert 'sample/_tests: the only folder starting with _ is _helpers/' in problems(setup), problems(setup)


@pytest.mark.parametrize(('overrides', 'message'), [
    ({'execution': {'commands': {'sample.nope': 'manual'}}},
     "command_overrides.execution names 'sample.nope', which does not exist"),
    ({'execution': {'packs': {'lxd': 'manual'}}},
     "command_overrides.execution names pack 'lxd', which is not installed"),
    ({'targets': {'commands': {'other.nope': 'all'}}},
     "command_overrides.targets names 'other.nope', which does not exist"),
    ({'max_args_kb': {'packs': {'gone': 8}}},
     "command_overrides.max_args_kb names pack 'gone', which is not installed"),
])
def test_every_override_names_something_that_exists(setup, overrides, message):
    """Verify that a misspelled override can never quietly do nothing."""
    setup.change(command_overrides=overrides)
    assert message in problems(setup), problems(setup)


def test_a_pack_limit_above_the_instance_limit(setup):
    """Verify that a pack's `max_args_kb` above the instance's `limits.max_args_kb` is refused."""
    path = setup.paths.commands / 'sample' / 'pack.yaml'
    path.write_text(path.read_text() + 'max_args_kb: 16\n')
    setup.lock()
    setup.change(limits={'max_args_kb': 8})
    assert 'sample: max_args_kb is 16, above limits.max_args_kb 8' in problems(setup), problems(setup)


def test_a_taken_port_stops_a_server_only(setup):
    """Verify that the free port is checked only when starting a server."""
    assert problems(setup, probe=FakeProbe(free=False)) == [], 'pack install and reload do not need the port'
    found = problems(setup, probe=FakeProbe(free=False), serving=True)
    assert 'port 8750 on 127.0.0.1 is already in use' in found, found


def test_reload_does_not_check_the_packs_own_contents(setup):
    """Verify that a reload checks the configuration against the packs, but not the packs' own contents."""
    (setup.paths.commands / 'sample' / '_tests').mkdir()
    assert problems(setup, reloading=True) == [], 'a broken pack does not stop a reload'
    setup.change(command_overrides={'execution': {'commands': {'sample.nope': 'manual'}}})
    assert "command_overrides.execution names 'sample.nope', which does not exist" in problems(setup, reloading=True)


def test_every_problem_is_reported_in_one_pass(setup):
    """Verify that problems from the configuration, the packs and the targets are all reported together."""
    ssh_setup(setup, key=False, pin=False)
    (setup.paths.commands / 'sample' / '_tests').mkdir()
    setup.lock()
    setup.paths.tokens.chmod(0o644)
    found = problems(setup)
    assert len(found) == 4, found


def test_a_configuration_that_does_not_parse_reports_its_problems(setup):
    """Verify that the configuration's own problems are reported, with no configuration returned."""
    setup.change(default_target='nowhere')
    config, report = check(setup)
    assert config is None and "default_target names unknown target 'nowhere'" in report.problems, report.problems


async def test_waiting_for_an_address_that_appears(setup, clock):
    """Verify that startup says once that it waits, looks again every few seconds, and starts when it appears."""
    setup.change(listen=listen(address='10.99.0.1', allow_from=['10.99.0.2']))
    config, _ = check(setup)
    probe = FakeProbe(addresses=['127.0.0.1'])
    said = []

    async def sleep(seconds):
        clock.advance(seconds)
        if clock.now > 1_800_000_020:
            probe.addresses.add('10.99.0.1')

    problem = await wait_for_address(config, probe, say=said.append, clock=clock.time, sleep=sleep)
    assert problem is None, problem
    assert said[0] == 'listen.address 10.99.0.1 is not on any interface yet; waiting up to 5 minutes for it', said
    assert said[-1] == 'listen.address 10.99.0.1 appeared; starting', said
    assert len(said) == 2, 'it says it waits only once'


async def test_waiting_for_an_address_gives_up(setup, clock):
    """Verify that when `address_wait_min` passes, startup refuses, naming the address and the addresses found."""
    setup.change(listen=listen(address='10.99.0.1', allow_from=['10.99.0.2'], address_wait_min=2))
    config, _ = check(setup)

    async def sleep(seconds):
        clock.advance(seconds)

    problem = await wait_for_address(config, FakeProbe(addresses=['127.0.0.1', '::1']), say=lambda line: None,
                                     clock=clock.time, sleep=sleep)
    assert problem == 'listen.address 10.99.0.1 did not appear within 2 minutes; found: 127.0.0.1, ::1', problem
    assert clock.now >= 1_800_000_000 + 120, 'it waited the whole time'


def test_the_real_probe_sees_this_machine():
    """Verify that the real probe finds this machine's loopback address, its user, and a bash 5 in the fixed list."""
    probe = SystemProbe()
    assert '127.0.0.1' in probe.interface_addresses(), probe.interface_addresses()
    assert probe.own_user() == USER and probe.user_home(USER) == HOME, probe.own_user()
    assert probe.user_home('no-such-user-here') is None, 'an unknown user has no home'
    assert any(version.startswith('5.') for _, version in probe.local_bashes()), probe.local_bashes()
    assert probe.extra_installed('telegram') and probe.extra_installed('slack'), 'the tests install both extras'
    assert probe.port_free('127.0.0.1', 0), 'any free port can be listened on'


def bare_cert(setup, address='10.50.130.1', alt=None, constraints=True):
    """Place a certificate with only the extensions asked for, as a person might make by hand, and turn TLS on."""
    private = ec.generate_private_key(ec.SECP256R1())
    start = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, address)])
    builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(private.public_key())
               .serial_number(x509.random_serial_number()).not_valid_before(start)
               .not_valid_after(start + datetime.timedelta(days=90)))
    if alt is not None:
        builder = builder.add_extension(x509.SubjectAlternativeName(alt), critical=False)
    if constraints:
        builder = builder.add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    setup.paths.tls_cert.write_bytes(builder.sign(private, hashes.SHA256()).public_bytes(serialization.Encoding.PEM))
    write_private(setup.paths.tls_key, private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    setup.change(listen=listen(address=address, allow_from=['10.50.130.123'],
                               tls={'cert': 'keys/tls_cert.pem', 'key': 'keys/tls_key.pem'}))


def test_a_certificate_with_no_alternative_names_names_nothing(setup):
    """Verify that a certificate naming its address only as its common name stops startup, as clients ignore that."""
    bare_cert(setup)
    found = problems(setup)
    assert any('does not name 10.50.130.1' in problem for problem in found), found


def test_a_certificate_naming_the_address_among_others_passes(setup):
    """Verify that the address is found among several names, written as an IP address or as text."""
    bare_cert(setup, alt=[x509.IPAddress(ipaddress.ip_address('10.9.9.9')), x509.DNSName('gate.example.com'),
                          x509.IPAddress(ipaddress.ip_address('10.50.130.1'))])
    assert problems(setup) == [], problems(setup)
    bare_cert(setup, alt=[x509.DNSName('10.50.130.1')])
    assert problems(setup) == [], 'an address written as a DNS name is still its name'


def test_a_certificate_with_no_basic_constraints_is_not_an_authority(setup):
    """Verify that a certificate leaving out basic constraints and key usage is taken as unable to sign others."""
    bare_cert(setup, alt=[x509.IPAddress(ipaddress.ip_address('10.50.130.1'))], constraints=False)
    _, report = check(setup)
    assert (report.problems, listen_warnings(report)) == ([], []), report


def test_a_jump_host_with_its_key_and_host_key_passes(setup):
    """Verify that a jump host whose key and host key are in place passes."""
    ssh_setup(setup)
    setup.change(jump_hosts={'bastion': {'host': '203.0.113.5', 'user': 'shellgate'}})
    write_private(setup.paths.jump_key('bastion'), 'key')
    with setup.paths.known_hosts.open('a') as known:
        known.write(f'203.0.113.5 {ED25519_LINE}\n')
    assert problems(setup) == [], problems(setup)


def test_a_jump_key_others_can_read(setup):
    """Verify that a jump host's key readable by anyone but its owner stops startup."""
    ssh_setup(setup)
    setup.change(jump_hosts={'bastion': {'host': '203.0.113.5', 'user': 'shellgate'}})
    key = write_private(setup.paths.jump_key('bastion'), 'key')
    key.chmod(0o644)
    assert f'{key} can be read by others than its owner; run chmod 600 {key}' in problems(setup), problems(setup)


def test_bash_is_looked_for_once_for_every_self_target(setup):
    """Verify that two `self` targets look for bash once, and both pass with the bash 5 found."""
    class Counting(FakeProbe):
        """A probe that counts how often bash is looked for."""

        looked = 0

        def local_bashes(self):
            """Count a look and return the bash found."""
            self.looked += 1
            return super().local_bashes()

    setup.change(targets={'here': setup.config['targets']['here'],
                          'there': {'protocol': 'self', 'description': 'x', 'run_as': 'shellgate-local'}},
                 target_groups={'all': ['here', 'there']})
    probe = Counting()
    assert problems(setup, probe=probe) == [] and probe.looked == 1, probe.looked


def test_an_override_naming_an_installed_pack_passes(setup):
    """Verify that an override naming a pack that is installed is no problem."""
    setup.change(command_overrides={'execution': {'packs': {'sample': 'manual'}}})
    assert problems(setup) == [], problems(setup)


def test_a_channel_whose_extra_is_installed_passes(setup):
    """Verify that a listed channel whose extra is installed is no problem."""
    setup.change(approvals={'channels': {'telegram': {'bot_token': '1:A', 'chat_id': 5, 'allowed_users': [7]}}})
    assert problems(setup) == [], problems(setup)


def test_a_storage_folder_that_cannot_be_made(setup, tmp_path):
    """Verify that a storage folder that cannot be created stops startup, with the system's reason."""
    blocker = tmp_path / 'a-file'
    blocker.write_text('')
    setup.change(storage={'dir': str(blocker / 'state')})
    found = problems(setup)
    assert any(problem.startswith(f'the storage folder {blocker / "state"} could not be created: ')
               for problem in found), found


def test_a_storage_folder_that_cannot_be_written(setup, tmp_path):
    """Verify that an owner-only storage folder the layer cannot write to stops startup."""
    folder = tmp_path / 'read-only'
    folder.mkdir(mode=0o500)
    setup.change(storage={'dir': str(folder)})
    try:
        assert f'the storage folder {folder} is not writable' in problems(setup), problems(setup)
    finally:
        folder.chmod(0o700)


def test_the_configuration_must_not_sit_inside_the_job_folders(setup):
    """Verify that a configuration file inside the job folders is refused, as jobs write there."""
    inside = setup.storage / 'jobs' / 'config.yaml'
    write_private(inside, setup.raw)
    setup.paths = type(setup.paths)(inside)
    assert 'config.yaml must not sit inside commands/ or the job folders' in problems(setup), problems(setup)


@pytest.mark.parametrize('changes', [
    {'listen': listen(address='gate.example.com')},
    {'listen': None},
])
def test_a_broken_configuration_with_no_usable_address_does_not_check_it(setup, changes):
    """Verify that a configuration that does not parse, and has no address to look for, reports its own problems."""
    setup.change(default_target='nowhere', **changes)
    config, report = check(setup, probe=FakeProbe(addresses=['127.0.0.1']))
    assert config is None and not any('not on any interface' in problem for problem in report.problems), report


def test_a_configuration_that_is_not_yaml_reports_its_problem(setup):
    """Verify that a file that is not YAML is reported, with no address looked for."""
    setup.paths.config.write_text('listen: [unclosed\n')
    config, report = check(setup)
    assert config is None and len(report.problems) == 1, report.problems


async def test_an_address_already_there_is_not_waited_for(setup, clock):
    """Verify that an address already on an interface, even listed after a scoped one, means no wait and no word."""
    config, _ = check(setup)
    said = []
    problem = await wait_for_address(config, FakeProbe(addresses=['fe80::1%eth0', '127.0.0.1']), say=said.append,
                                     clock=clock.time)
    assert problem is None and said == [], said


def test_the_real_probe_when_sudo_or_bash_cannot_run(monkeypatch):
    """Verify that the real probe answers no when `sudo` cannot run, and skips a bash that does not answer."""
    def refuse(argv, **kwargs):
        if argv[0] == 'sudo':
            raise FileNotFoundError(2, 'No such file or directory', 'sudo')
        raise subprocess.TimeoutExpired(argv, kwargs['timeout'])

    monkeypatch.setattr('shell_gate.startup.subprocess.run', refuse)
    probe = SystemProbe()
    assert probe.sudo_works('shellgate-local') is False, 'no sudo means the rule does not work'
    assert probe.local_bashes() == [], 'a bash that does not answer is not counted'


def test_the_real_probe_runs_sudo_without_a_password(monkeypatch):
    """Verify that the real probe asks `sudo -n -u <user> true`, and takes exit 0 as the rule working."""
    seen = []

    def run(argv, **_kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, b'', b'')

    monkeypatch.setattr('shell_gate.startup.subprocess.run', run)
    assert SystemProbe().sudo_works('shellgate-local') is True and seen == [['sudo', '-n', '-u', 'shellgate-local',
                                                                             'true']], seen


def test_the_real_probe_sees_a_taken_port():
    """Verify that the real probe tells a port something already listens on."""
    with socket.socket() as taken:
        taken.bind(('127.0.0.1', 0))
        taken.listen()
        assert SystemProbe().port_free('127.0.0.1', taken.getsockname()[1]) is False, 'a taken port is not free'


def test_an_address_missing_with_a_problem_outside_the_configuration_stops_at_once(setup):
    """Verify that a missing address beside a problem the configuration itself does not have is named at once."""
    setup.change(listen=listen(address='10.99.0.1', allow_from=['10.99.0.2']))
    setup.paths.keys.chmod(0o755)
    report = check(setup, probe=FakeProbe(addresses=['127.0.0.1']))[1]
    assert not report.address_missing, 'nothing waits while another check fails'
    assert report.problems[-1] == 'listen.address 10.99.0.1 is not on any interface of this machine; found: 127.0.0.1'


async def test_an_interface_address_that_cannot_be_read_is_compared_as_text(setup, clock):
    """Verify that an interface address the layer cannot read as one is compared as text, rather than failing."""
    setup.change(listen=listen(address='10.99.0.1', allow_from=['10.99.0.2'], address_wait_min=1))
    config, _ = check(setup)

    async def sleep(seconds):
        clock.advance(seconds)

    found = await wait_for_address(config, FakeProbe(addresses=['not-an-address']), say=lambda line: None,
                                   clock=clock.time, sleep=sleep)
    assert found == 'listen.address 10.99.0.1 did not appear within 1 minute; found: not-an-address', found
