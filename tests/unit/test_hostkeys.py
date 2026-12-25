"""Tests for the instance's pinned host keys and their fingerprints."""
# pylint: disable=use-implicit-booleaness-not-comparison
import base64
import hashlib

from shell_gate.hostkeys import fingerprint, pinned_keys, replace_keys
from tests.unit.cli.test_admin import HOST_KEY


def test_a_key_that_is_not_base64_still_gets_a_fingerprint():
    """Verify that text that does not decode as base64 is hashed as it is, rather than failing."""
    expected = 'SHA256:' + base64.b64encode(hashlib.sha256(b'not-base64!').digest()).decode().rstrip('=')
    assert fingerprint('ssh-ed25519 not-base64!') == expected, 'the text itself is hashed'


def test_an_empty_key_line_gets_the_fingerprint_of_nothing():
    """Verify that an empty line does not fail, and has the fingerprint of no bytes."""
    expected = 'SHA256:' + base64.b64encode(hashlib.sha256(b'').digest()).decode().rstrip('=')
    assert fingerprint('') == expected, 'an empty line is the hash of no bytes'


def test_no_known_hosts_file_means_no_pinned_keys(tmp_path):
    """Verify that a missing `known_hosts` pins nothing, and replacing keys in it starts a new file."""
    known = tmp_path / 'known_hosts'
    assert pinned_keys(known, '192.168.1.20', 22) == [], 'a missing file pins no keys'
    assert replace_keys(known, '192.168.1.20', 22, [f'192.168.1.20 {HOST_KEY}']) == f'192.168.1.20 {HOST_KEY}\n'


def test_replacing_keys_keeps_other_hosts_and_comments(tmp_path):
    """Verify that replacing a host's keys drops only its own lines, and keeps comments, blanks and other hosts."""
    known = tmp_path / 'known_hosts'
    known.write_text(f'# pinned by hand\n\n[192.168.1.20]:2222 {HOST_KEY}\n192.168.1.21 {HOST_KEY}\n')
    text = replace_keys(known, '192.168.1.20', 2222, ['[192.168.1.20]:2222 ssh-ed25519 AAAAnew'])
    assert text == f'# pinned by hand\n\n192.168.1.21 {HOST_KEY}\n[192.168.1.20]:2222 ssh-ed25519 AAAAnew\n', text
    assert pinned_keys(known, '192.168.1.20', 2222) == [HOST_KEY], 'pinned_keys reads the file as it is'
