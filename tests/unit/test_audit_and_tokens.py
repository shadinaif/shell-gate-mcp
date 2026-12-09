"""Tests for the append-only audit log, its caps on refusals, and the client tokens."""
import json
import stat

import pytest

from shell_gate.audit import AuditLog, RefusalCap, utc_stamp
from shell_gate.tokens import TokenError, TokenStore
from tests.helpers import FakeClock


def read(path):
    """Return the audit log entries at a path."""
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]


def test_entries_are_json_lines_with_time_and_event(tmp_path, clock):
    """Verify that each entry is one JSON object on one line, with the time in UTC and named fields."""
    log = AuditLog(tmp_path / 'audit.log', clock=clock.time)
    log.write('requested', job='j-1', cmd='sample.echo', args={'text': 'a b "c"'})
    log.write('ended', job='j-1', status='succeeded')
    entries = read(tmp_path / 'audit.log')
    assert entries[0] == {'time': utc_stamp(clock.now), 'event': 'requested', 'job': 'j-1', 'cmd': 'sample.echo',
                          'args': {'text': 'a b "c"'}}, entries[0]
    assert entries[1]['status'] == 'succeeded', entries[1]
    assert utc_stamp(0) == '1970-01-01T00:00:00Z', 'times are written in UTC, to the second'


def test_every_line_is_valid_utf8_even_with_a_lone_surrogate(tmp_path):
    """Verify that a lone surrogate is written as its JSON escape, so the write never fails."""
    log = AuditLog(tmp_path / 'audit.log')
    log.write('refused_call', tool='run_command', args={'text': 'a\ud800b', 'word': 'مرحبا'})
    raw = (tmp_path / 'audit.log').read_bytes()
    raw.decode('utf-8')
    assert b'\\ud800' in raw, 'the lone surrogate must be written as its escape'
    assert 'مرحبا'.encode() in raw, 'text beyond ASCII is written as it is'


def test_the_log_is_reopened_for_every_entry(tmp_path):
    """Verify that after a rotation renames the file, the next entry starts a fresh `audit.log`."""
    path = tmp_path / 'audit.log'
    log = AuditLog(path)
    log.write('first')
    path.rename(tmp_path / 'audit.log.1')
    log.write('second')
    assert [entry['event'] for entry in read(path)] == ['second'], 'the new entry goes to a fresh file'
    assert [entry['event'] for entry in read(tmp_path / 'audit.log.1')] == ['first'], 'the moved file is left alone'


def test_the_log_is_owner_only(tmp_path):
    """Verify that a new audit log can be read only by its owner."""
    path = tmp_path / 'audit.log'
    AuditLog(path).write('first')
    assert stat.S_IMODE(path.stat().st_mode) == 0o600, oct(path.stat().st_mode)


def test_a_failed_write_raises_and_try_write_says_so(tmp_path):
    """Verify that a write that fails raises, so no log means no run, and `try_write` returns False instead."""
    log = AuditLog(tmp_path / 'missing' / 'audit.log')
    with pytest.raises(OSError):
        log.write('requested')
    assert log.try_write('requested') is False, 'try_write reports the failure'
    assert AuditLog(tmp_path / 'audit.log').try_write('requested') is True, 'try_write reports success'


def test_refusals_are_logged_up_to_60_a_minute_then_counted(tmp_path):
    """Verify that a kind of refusal is logged one by one up to 60 a minute, then by one line saying how many more."""
    wall = FakeClock()
    log = AuditLog(tmp_path / 'audit.log', clock=wall.time)
    cap = RefusalCap(log, 'connection_refused', clock=wall.time)
    logged = [cap.refuse(f'10.0.0.{n % 3}', reason='not in allow_from') for n in range(75)]
    assert logged.count(True) == 60 and logged[60:] == [False] * 15, 'the first 60 are logged, the rest counted'
    wall.advance(61)
    cap.flush()
    entries = read(tmp_path / 'audit.log')
    assert len(entries) == 61, len(entries)
    assert entries[0]['address'] == '10.0.0.0' and entries[0]['reason'] == 'not in allow_from', entries[0]
    assert entries[-1]['event'] == 'connection_refused_more', entries[-1]
    assert entries[-1]['count'] == 15 and entries[-1]['from'] == ['10.0.0.0', '10.0.0.1', '10.0.0.2'], entries[-1]


def test_a_new_minute_logs_again(tmp_path):
    """Verify that the cap starts over each minute, writing the count of the minute before first."""
    wall = FakeClock()
    log = AuditLog(tmp_path / 'audit.log', clock=wall.time)
    cap = RefusalCap(log, 'token_refused', clock=wall.time)
    for _ in range(61):
        cap.refuse('10.0.0.9', reason='unknown')
    wall.advance(60)
    assert cap.refuse('10.0.0.9', reason='unknown') is True, 'a new minute logs one by one again'
    events = [entry['event'] for entry in read(tmp_path / 'audit.log')]
    assert events[-2:] == ['token_refused_more', 'token_refused'], events[-3:]


def test_a_quiet_minute_writes_no_count(tmp_path):
    """Verify that a minute that stayed under the cap writes no extra line."""
    wall = FakeClock()
    log = AuditLog(tmp_path / 'audit.log', clock=wall.time)
    cap = RefusalCap(log, 'origin_refused', clock=wall.time)
    cap.refuse('10.0.0.9')
    wall.advance(120)
    cap.flush()
    assert [entry['event'] for entry in read(tmp_path / 'audit.log')] == ['origin_refused'], 'no count line'


def test_caps_are_kept_apart_by_kind(tmp_path):
    """Verify that a flood of one kind of refusal never hides another kind."""
    wall = FakeClock()
    log = AuditLog(tmp_path / 'audit.log', clock=wall.time)
    connections = RefusalCap(log, 'connection_refused', clock=wall.time)
    tokens = RefusalCap(log, 'token_refused', clock=wall.time)
    for _ in range(100):
        connections.refuse('203.0.113.9')
    assert tokens.refuse('10.0.0.5', reason='unknown') is True, 'another kind keeps its own cap'


def test_answers_are_capped_by_user(tmp_path):
    """Verify that a cap can count users rather than addresses, for answers from people not allowed."""
    wall = FakeClock()
    log = AuditLog(tmp_path / 'audit.log', clock=wall.time)
    cap = RefusalCap(log, 'answer_ignored', key='user', clock=wall.time)
    for _ in range(62):
        cap.refuse('99812', channel='telegram', reason='not allowed')
    wall.advance(60)
    cap.flush()
    last = read(tmp_path / 'audit.log')[-1]
    assert (last['event'], last['count'], last['from']) == ('answer_ignored_more', 2, ['99812']), last
    assert read(tmp_path / 'audit.log')[0]['user'] == '99812', 'the logged ones name the user'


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
