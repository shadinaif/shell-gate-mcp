"""Tests for the startup checks, and a `self` target whose `run_as` is another user, reached through sudo."""
# pylint: disable=redefined-outer-name
import datetime
import os
import subprocess
import time

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from shell_gate import startup
from shell_gate.config import load_config
from shell_gate.startup import backup_copy, certificate_checks, check_instance, platform_problem
from tests.conftest import base_config

SUDO_NOBODY = subprocess.run(['sudo', '-n', '-u', 'nobody', 'true'], capture_output=True, check=False).returncode == 0


def test_platform(monkeypatch):
    """Verify that any system but Linux and macOS, and root, are refused before anything else."""
    assert platform_problem() is None, 'this machine is supported'
    monkeypatch.setattr(startup.platform, 'system', lambda: 'Windows')
    assert platform_problem() == 'shell-gate supports Linux and macOS only'
    monkeypatch.setattr(startup.platform, 'system', lambda: 'Darwin')
    monkeypatch.setattr(startup.os, 'geteuid', lambda: 0)
    assert platform_problem() == 'shell-gate must not run as root'
    assert check_instance(startup.InstancePaths(startup.Path('/nonexistent'))).problems == [
        'shell-gate must not run as root']


def test_files_and_targets(instance, monkeypatch):
    """Verify that readable keys and files, missing keys and host keys, and broken self targets are all reported."""
    data = base_config(instance.tmp, jump_hosts={'hop': {'host': '10.0.0.1', 'user': 'x'}})
    data['targets'].update({
        'box': {'protocol': 'ssh', 'description': 'A box.', 'host': '10.0.0.2', 'user': 'x', 'jump': 'hop'},
        'ghost': {'protocol': 'self', 'description': 'No such user.', 'run_as': 'no-such-user-xyz'},
        'other': {'protocol': 'self', 'description': 'Another user.', 'run_as': 'root'},
    })
    instance.write(data)
    keys = instance.base / 'keys'
    keys.mkdir(mode=0o755)
    (keys / 'target-box_ed25519').write_text('x')
    (keys / 'target-box_ed25519').chmod(0o644)
    instance.paths.tokens.write_text('[]')
    instance.paths.tokens.chmod(0o644)
    monkeypatch.setattr(startup.subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess(a, 1, b'', b'no'))
    found = check_instance(instance.paths).problems
    for message in (f'{keys} can be read by others', f'{keys / "target-box_ed25519"} can be read by others',
                    f'{instance.paths.tokens} can be read by others',
                    'no pinned host key for box; run shell-gate target add box',
                    'no key for jump host hop; run shell-gate jump init hop',
                    'no pinned host key for jump host hop; run shell-gate jump add hop',
                    'self target ghost: run_as user no-such-user-xyz does not exist',
                    'self target other: sudo -n -u root true failed'):
        assert any(problem.startswith(message) for problem in found), f'{message!r} should be among {found}'
    assert any('no bash 5 or newer' in problem for problem in found), 'with no bash 5, a self target is refused'


def test_config_inside_job_folders(instance):
    """Verify that a configuration file inside the job folders is refused."""
    jobs = instance.tmp / 'state' / 'jobs'
    jobs.mkdir(parents=True, mode=0o700)
    inside = jobs / 'config.yaml'
    data = base_config(instance.tmp)
    instance.write(data)
    inside.write_bytes(instance.paths.config.read_bytes())
    inside.chmod(0o600)
    found = check_instance(startup.InstancePaths(inside)).problems
    assert any('may not sit inside' in problem for problem in found), found


def _cert(path, key, *, names=('127.0.0.1',), days=30, age=0, ca=False):
    now = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=age)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'x')])
    builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
               .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=days)))
    if names:
        import ipaddress  # pylint: disable=import-outside-toplevel
        builder = builder.add_extension(x509.SubjectAlternativeName(
            [x509.IPAddress(ipaddress.ip_address(n)) for n in names]), critical=False)
    if ca:
        builder = builder.add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    path.write_bytes(builder.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM))


@pytest.mark.parametrize('kind, expected', [
    ('expired', ('problem', 'has expired')),
    ('other-name', ('problem', 'does not name the listen address')),
    ('no-names', ('problem', 'does not name the listen address')),
    ('old', ('warning', 'days old, past warn_after_days 30')),
    ('ca', ('warning', 'is an authority')),
    ('unreadable', ('problem', 'cannot be read')),
    ('no-key', ('problem', 'does not exist; run shell-gate tls init')),
    ('open-key', ('problem', 'can be read by others')),
])
def test_certificate_checks(instance, kind, expected):
    """Verify that each certificate problem stops startup, and an old one or an authority only warns."""
    keys = instance.base / 'keys'
    keys.mkdir(mode=0o700)
    key = ec.generate_private_key(ec.SECP256R1())
    (keys / 'tls_key.pem').write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                         serialization.NoEncryption()))
    (keys / 'tls_key.pem').chmod(0o600)
    options = {'expired': {'age': 40, 'days': 10}, 'other-name': {'names': ('10.1.1.1',)}, 'no-names': {'names': ()},
               'old': {'age': 45, 'days': 400}, 'ca': {'ca': True}}.get(kind, {})
    _cert(keys / 'tls_cert.pem', key, **options)
    if kind == 'unreadable':
        (keys / 'tls_cert.pem').write_text('not a certificate')
    if kind == 'no-key':
        (keys / 'tls_key.pem').unlink()
    if kind == 'open-key':
        (keys / 'tls_key.pem').chmod(0o644)
    data = base_config(instance.tmp)
    data['listen']['tls'] = {'cert': 'keys/tls_cert.pem', 'key': 'keys/tls_key.pem'}
    instance.write(data)
    problems, warnings = [], []
    certificate_checks(load_config(instance.paths), problems, warnings)
    found = problems if expected[0] == 'problem' else warnings
    assert any(expected[1] in item for item in found), (kind, problems, warnings)


def test_storage_checks(instance):
    """Verify that a storage folder others can read is refused, and a missing one is created owner-only."""
    config = load_config(instance.paths)
    storage = config.storage_dir
    problems = []
    startup.storage_checks(config, problems)
    assert problems == [] and (storage.stat().st_mode & 0o077) == 0, 'created, readable only by its owner'
    storage.chmod(0o755)
    startup.storage_checks(config, problems)
    assert any('can be read by others' in p for p in problems), problems
    blocked = instance.config(storage={'dir': '/proc/no-such-place/state'})
    problems = []
    startup.storage_checks(blocked, problems)
    assert any('cannot be created' in p for p in problems), problems


def test_backup_copies(instance):
    """Verify that a start keeps one copy per distinct configuration, owner-only, and reuses an identical one."""
    config = load_config(instance.paths)
    first = backup_copy(config)
    assert first.read_bytes() == config.raw and (first.stat().st_mode & 0o077) == 0
    assert backup_copy(config) == first, 'identical content is not copied again'
    time.sleep(1.1)
    changed = instance.config(defaults={'timeout_s': 30})
    assert backup_copy(changed) != first, 'new content gets a copy of its own'


@pytest.mark.skipif(not SUDO_NOBODY, reason='this user may not run commands as nobody through sudo')
async def test_run_as_another_user(make_gate, instance):
    """Verify that a self target as another user runs through sudo, with only HOME, the fixed PATH and ARG_ values."""
    job_dir = subprocess.run(['sudo', '-n', '-u', 'nobody', 'mktemp', '-d', '/tmp/sg-nobody-XXXXXX'],
                             capture_output=True, text=True, check=True).stdout.strip()
    try:
        data = base_config(instance.tmp)
        data['targets']['here'].update(run_as='nobody', job_dir=job_dir)
        instance.write(data)
        assert check_instance(instance.paths).problems == [], 'sudo -n -u nobody true works'
        gate = await make_gate(targets=data['targets'])
        answer = await gate.run_command('agent-vm', 'sample.group.nested', {'flag': False}, 'nobody-1', None, 10, 20)
        assert answer['status'] == 'succeeded' and 'flag=false' in answer['tail'], answer
        answer = await gate.run_command('agent-vm', 'sample.slow', {'seconds': 30}, 'nobody-2', None, 1, 0)
        stopped = await gate.cancel_job('agent-vm', answer['job_id'], {'by': 'test'})
        assert stopped['kill_confirmed'] is True, stopped
    finally:
        subprocess.run(['sudo', '-n', '-u', 'nobody', 'rm', '-rf', job_dir], check=False)
    assert os.getuid() != 0
