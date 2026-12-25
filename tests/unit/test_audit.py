"""Tests for the append-only audit log and its caps on refusals."""
import json
import stat

import pytest

from shell_gate.audit import AuditLog, RefusalCap, utc_stamp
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
