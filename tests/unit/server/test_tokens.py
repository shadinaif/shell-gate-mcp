"""Tests for the client tokens."""
import stat

import pytest

from shell_gate.server.tokens import TokenError, TokenStore


def test_tokens_are_shown_once_and_kept_only_as_hashes(tmp_path):
    """Verify that a new token has 256 random bits, and only its hash is written, in an owner-only file."""
    store = TokenStore(tmp_path / 'tokens.yaml')
    token = store.create('agent-vm')
    assert len(token) >= 43, 'a token carries 256 random bits'
    text = (tmp_path / 'tokens.yaml').read_text()
    assert token not in text and 'agent-vm' in text, 'only the name and a hash are written'
    assert stat.S_IMODE((tmp_path / 'tokens.yaml').stat().st_mode) == 0o600, 'the file is owner-only'
    assert store.identify(token) == ('valid', 'agent-vm'), 'the token is recognised by its hash'


def test_unknown_and_revoked_tokens(tmp_path):
    """Verify that a revoked token is known by its name, and an unknown one by nothing."""
    store = TokenStore(tmp_path / 'tokens.yaml')
    token = store.create('agent-vm')
    other = store.create('ci')
    store.revoke('agent-vm')
    assert store.identify(token) == ('revoked', 'agent-vm'), 'a revoked token is named'
    assert store.identify('not-a-token') == ('unknown', None), 'an unknown token has no name'
    assert store.identify(other) == ('valid', 'ci'), 'revoking one token leaves the others working'


def test_a_name_in_use_is_refused_until_revoked(tmp_path):
    """Verify that `token create` refuses a name a token in use holds, and takes it once that token is revoked."""
    store = TokenStore(tmp_path / 'tokens.yaml')
    old = store.create('agent-vm')
    with pytest.raises(TokenError) as caught:
        store.create('agent-vm')
    assert str(caught.value) == "a token named 'agent-vm' is in use; revoke it first", str(caught.value)
    store.revoke('agent-vm')
    new = store.create('agent-vm')
    assert store.identify(new) == ('valid', 'agent-vm') and store.identify(old) == ('revoked', 'agent-vm'), 'rotated'


def test_revoking_an_unknown_name_is_refused(tmp_path):
    """Verify that revoking a name with no token in use says so."""
    with pytest.raises(TokenError) as caught:
        TokenStore(tmp_path / 'tokens.yaml').revoke('nobody')
    assert str(caught.value) == "no token named 'nobody' is in use", str(caught.value)


def test_a_bad_token_name_is_refused(tmp_path):
    """Verify that a token's name follows the name rules."""
    with pytest.raises(TokenError):
        TokenStore(tmp_path / 'tokens.yaml').create('Agent VM')


def test_records_list_every_token(tmp_path):
    """Verify that the store lists each token's name, when it was made and whether it was revoked."""
    store = TokenStore(tmp_path / 'tokens.yaml')
    store.create('a')
    store.create('b')
    store.revoke('a')
    records = {record.name: record for record in store.records()}
    assert records['a'].revoked is not None and records['b'].revoked is None, records
    assert records['b'].created.endswith('Z'), records['b'].created


def test_tokens_are_read_on_every_use(tmp_path):
    """Verify that a token revoked by another process stops working at once, with no reload."""
    path = tmp_path / 'tokens.yaml'
    server = TokenStore(path)
    token = TokenStore(path).create('agent-vm')
    assert server.identify(token) == ('valid', 'agent-vm'), 'a token made by another process is seen at once'
    TokenStore(path).revoke('agent-vm')
    assert server.identify(token) == ('revoked', 'agent-vm'), 'a revocation by another process applies at once'
