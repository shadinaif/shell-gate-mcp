"""Tests for reading the audit log: rotated files, the readable view, following it, and the summary."""
import gzip
import json
import os
import threading
import time

import pytest

from shell_gate import cli, logview
from shell_gate.audit import AuditLog
from shell_gate.usedby import UsedBy, UsedByError


def entry(event, **fields):
    """One log line."""
    return json.dumps({'time': '2026-12-01T10:00:00Z', 'event': event, **fields}) + '\n'


def test_rotated_files_in_order(tmp_path):
    """Verify that rotated files, plain and compressed, numbered and dated, are read oldest first."""
    (tmp_path / 'audit.log-20261101').write_text(entry('a'))
    (tmp_path / 'audit.log.2.gz').write_bytes(gzip.compress(entry('b').encode()))
    (tmp_path / 'audit.log.1').write_text(entry('c') + 'not json\n' + '[1, 2]\n')
    (tmp_path / 'audit.log').write_text(entry('d'))
    (tmp_path / 'other.log').write_text(entry('x'))
    events = [e['event'] for e in logview.entries(tmp_path / 'audit.log')]
    assert events == ['a', 'b', 'c', 'd'], events
    assert list(logview.entries(tmp_path / 'missing' / 'audit.log')) == [], 'no folder, no entries'
    later = logview.since('1d')
    assert list(logview.entries(tmp_path / 'audit.log', later)) == [], '--since leaves out older entries'
    with pytest.raises(ValueError):
        logview.since('5y')


def test_readable_view():
    """Verify that a line shows its time, job and event, with text the layer did not write escaped."""
    line = logview.readable(json.loads(entry('requested', job='j-1', args={'x': ['\x1b', 2, None]})))
    assert line == '10:00:00  j-1             requested     args: {x: [\\x1b, 2, null]}', line
    assert logview.selected({'event': 'refused_call'}, None, True) and not logview.selected({'event': 'x'}, 'j', False)


def test_follow_across_a_rotation(tmp_path):
    """Verify that follow shows new entries as they come, and carries on into a fresh audit.log after a rename."""
    path = tmp_path / 'audit.log'
    shown = []
    rounds = iter(range(60))
    keep = threading.Event()

    def keep_going():
        return next(rounds, None) is not None and not keep.is_set()

    thread = threading.Thread(target=logview.follow, args=(path, shown.append, keep_going, 0.02))
    thread.start()
    time.sleep(0.05)
    log = AuditLog(path)
    log.write('first')
    time.sleep(0.1)
    os.rename(path, tmp_path / 'audit.log.1')
    log.write('second')
    time.sleep(0.2)
    log.write('third')
    time.sleep(0.2)
    keep.set()
    thread.join()
    assert [line.split()[2] for line in shown] == ['first', 'second', 'third'], shown


def test_summary():
    """Verify that the summary counts each kind of event worth a look, naming what lies behind it."""
    rows = [
        entry('requested', decision='denied', cmd='lxd.apt-upgrade', reason='instance is protected'),
        entry('requested', decision='denied', cmd='lxd.apt-upgrade', reason='instance is protected'),
        entry('refused_call', tool='run_command', errors=["args: unknown argument 'instanse'"]),
        entry('refused_call', tool='run_command', errors=['x'], key_conflict=True, token='agent-vm'),
        entry('repeat', token='agent-vm'),
        entry('ended', status='rejected'), entry('ended', status='expired'),
        entry('ended', status='timed_out', cmd='lxd.x'),
        entry('ignored_answer', channel='telegram', user='99812', reason='not allowed'),
        entry('ignored_answer_more', channel='telegram', count=3),
        entry('refused', kind='not_in_allow_from', address='10.50.130.77'),
        entry('refused_more', kind='not_in_allow_from', addresses={'10.50.130.77': 4}),
        entry('refused', kind='origin', address='x'),
        entry('dropped_messages', channel='telegram', count=41),
        entry('oversized', token='agent-vm', size=3200000),
        entry('warning', message='the TLS certificate is an authority'),
        entry('warning', message='the TLS certificate is an authority'),
    ]
    found = logview.summary(json.loads(row) for row in rows)
    text = '\n'.join(found)
    for expected in ('Denied requests              2   lxd.apt-upgrade 2 (instance is protected)',
                     "run_command 2 (args: unknown argument 'instanse', x)",
                     'Rejected by a person         1', 'Expired, nobody decided      1',
                     'Ignored approval answers     4   telegram 3 (past the cap)',
                     'Refused connections          5   from 10.50.130.77 5 (not in allow_from)',
                     'Dropped channel messages    41', 'agent-vm 1 (largest 3,200,000 bytes)',
                     'agent-vm 2 (used for a different call 1, repeated 1)',
                     'Timed out or lost jobs       1   lxd.x 1 (timed_out)',
                     'the TLS certificate is an authority (2 times)'):
        assert expected in text, f'{expected!r} should be in:\n{text}'


def test_log_command(instance, capsys, monkeypatch):
    """Verify that shell-gate log --summary and --follow run from the command line."""
    storage = instance.tmp / 'state'
    storage.mkdir(mode=0o700)
    AuditLog(storage / 'audit.log').write('requested', decision='denied', cmd='a.b', reason='no')
    argv = ['--config', str(instance.paths.config), 'log']
    assert cli.main([*argv, '--summary', '--since', '1h']) == 0
    assert 'Denied requests              1   a.b 1 (no)' in capsys.readouterr().out
    monkeypatch.setattr(logview, 'follow', lambda path, show: show('followed'))
    assert cli.main([*argv, '--follow']) == 0 and capsys.readouterr().out.endswith('followed\n')


def test_used_by_guard(tmp_path, monkeypatch):
    """Verify that a helper's guard accepts a listed command and raises, naming the file, for any other."""
    helpers = tmp_path / 'lxd' / '_helpers'
    helpers.mkdir(parents=True)
    (helpers / 'instances.yaml').write_text('[lxd.apt-upgrade]\n')
    helper = str(helpers / 'instances.py')
    monkeypatch.setenv('LAYER_COMMAND', 'lxd.apt-upgrade')
    assert UsedBy(helper).commands == ('lxd.apt-upgrade',), 'a listed command passes'
    monkeypatch.setenv('LAYER_COMMAND', 'lxd.restart-instance')
    with pytest.raises(UsedByError) as caught:
        UsedBy(helper)
    assert str(caught.value) == ("command 'lxd.restart-instance' uses lxd/_helpers/instances.py but is not listed in "
                                 'lxd/_helpers/instances.yaml'), caught.value
    monkeypatch.delenv('LAYER_COMMAND')
    with pytest.raises(UsedByError):
        UsedBy(helper)
    monkeypatch.setenv('LAYER_COMMAND', 'lxd.apt-upgrade')
    (helpers / 'instances.yaml').write_text('[unclosed\n')
    with pytest.raises(UsedByError):
        UsedBy(helper)
