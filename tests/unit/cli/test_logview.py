"""Tests for `shell-gate log`: the readable view, its filters, rotated files, following, and the summary."""
# pylint: disable=unused-argument
import asyncio
import gzip
import json
import re

import pytest

from shell_gate.audit import AuditLog, utc_stamp
from shell_gate.cli.logview import entries, files, follow, readable, selected, since_seconds, summary
from tests.helpers import FakeClock

T0 = 1_800_000_000.0


def write(path, *lines):
    """Write audit log entries to a file."""
    path.write_text(''.join(json.dumps(line) + '\n' for line in lines), encoding='utf-8')


def entry(event, offset=0, **fields):
    """Return an audit log entry at a time after T0."""
    return {'time': utc_stamp(T0 + offset), 'event': event, **fields}


@pytest.mark.parametrize(('text', 'seconds'), [
    ('1d', 86400), ('7d', 604800), ('3h', 10800), ('30m', 1800), ('45s', 45),
])
def test_since(text, seconds):
    """Verify the forms `--since` takes."""
    assert since_seconds(text) == seconds, text


@pytest.mark.parametrize('text', ['1w', 'yesterday', '', '-1d', '1.5d'])
def test_since_refuses_other_forms(text):
    """Verify that anything else is refused."""
    with pytest.raises(ValueError):
        since_seconds(text)


def test_rotated_files_are_read_oldest_first(tmp_path):
    """Verify that rotated files next to `audit.log`, compressed ones included, are read in order, oldest first."""
    write(tmp_path / 'audit.log', entry('third', 20))
    write(tmp_path / 'audit.log.1', entry('second', 10))
    with gzip.open(tmp_path / 'audit.log.2.gz', 'wt', encoding='utf-8') as old:
        old.write(json.dumps(entry('first', 0)) + '\n')
    (tmp_path / 'other.log').write_text('x')
    assert [path.name for path in files(tmp_path)] == ['audit.log.2.gz', 'audit.log.1', 'audit.log'], files(tmp_path)
    assert [item['event'] for item in entries(tmp_path)] == ['first', 'second', 'third'], 'every rotated file is read'


def test_readable_lines_show_a_jobs_story(tmp_path):
    """Verify one readable line per event, with the arguments shown escaped."""
    lines = [
        readable(entry('requested', job='j-0142', cmd='sample.echo', args={'text': 'hi\u202e'}, target='here',
                       execution='manual', execution_override=False)),
        readable(entry('sent', 1, job='j-0142', channels=['telegram', 'slack'])),
        readable(entry('answer_ignored', 2, job='j-0142', channel='telegram', user='99812', reason='not allowed')),
        readable(entry('approved', 3, job='j-0142', where='slack', by='U04ABC (Shadi Naif)', sudo_user=None)),
        readable(entry('running', 3, job='j-0142')),
        readable(entry('ended', 75, job='j-0142', status='succeeded', exit_code=0)),
    ]
    assert lines[0].startswith('2027-01-15 08:00:00  j-0142  requested  sample.echo {"text":"hi\\u202e"}'), lines[0]
    assert lines[0].endswith('target: here  execution: manual'), lines[0]
    assert lines[1].endswith('sent  telegram, slack'), lines[1]
    assert lines[2].endswith('answer_ignored  telegram  user 99812 (not allowed)'), lines[2]
    assert lines[3].endswith('approved  slack  U04ABC (Shadi Naif)'), lines[3]
    assert lines[5].endswith('ended  succeeded  exit 0'), lines[5]


def test_a_decision_through_sudo_names_the_person():
    """Verify that a decision made through `sudo` shows the server's user and the person."""
    line = readable(entry('rejected', job='j-1', where='the gate machine', by='shellgate', sudo_user='alice',
                          reason='not now'))
    assert line.endswith('rejected  the gate machine  shellgate, through sudo by alice: not now'), line


def test_filters_by_job_denials_and_time(tmp_path):
    """Verify `--job`, `--denied` and `--since`."""
    items = [
        entry('requested', 0, job='j-1', cmd='a.b', args={}, target='t', execution='auto', execution_override=False),
        entry('denied', 100, job='j-2', cmd='a.c', args={}, target='t', reason='no'),
        entry('refused_call', 200, tool='run_command', errors=['cmd: bad'], token='vm'),
        entry('ended', 3600 * 30, job='j-1', status='succeeded', exit_code=0),
    ]
    now = T0 + 3600 * 31
    assert [item['job'] for item in selected(items, job='j-1')] == ['j-1', 'j-1'], 'one job'
    assert [item['event'] for item in selected(items, denied=True)] == ['denied', 'refused_call'], 'refusals'
    assert [item['event'] for item in selected(items, since=86400, now=now)] == ['ended'], 'the last day only'


async def test_follow_prints_new_events_and_survives_a_rotation(tmp_path):
    """Verify that `--follow` prints events as they are written, through a rotation that renames the file."""
    log = AuditLog(tmp_path / 'audit.log', clock=FakeClock().time)
    log.write('before')
    said = []
    stop = asyncio.Event()
    task = asyncio.create_task(follow(tmp_path, said.append, stop=stop, poll_s=0.02))
    await asyncio.sleep(0.1)
    log.write('one', job='j-1')
    await asyncio.sleep(0.1)
    (tmp_path / 'audit.log').rename(tmp_path / 'audit.log.1')
    log.write('two', job='j-1')
    await asyncio.sleep(0.15)
    stop.set()
    await task
    assert [line.split('  ')[2] for line in said] == ['one', 'two'], said


def test_summary_counts_what_deserves_attention():
    """Verify each row of `--summary`, with the commands, reasons, users, addresses and tokens behind its count."""
    protected = "validator: instance 'db-primary' is protected"
    missing = "command 'lxd.delete-instance' does not exist"
    unknown = "args: unknown argument 'instanse'; allowed: instance"
    authority = 'the TLS certificate is an authority: a copy of its key could sign ...'
    items = [entry('denied', job=f'j-{n}', cmd='lxd.apt-upgrade', reason=protected) for n in range(14)]
    items += [entry('denied', job=f'k-{n}', cmd='lxd.delete-instance', reason=missing) for n in range(9)]
    items += [entry('refused_call', tool='run_command', errors=[unknown]) for _ in range(3)]
    items += [entry('refused_call', tool='wait_job', errors=['wait_job wait_s must be at most 30'])]
    items += [entry('ended', job='r-1', status='rejected'), entry('ended', job='r-2', status='rejected')]
    items += [entry('ended', job='e-1', status='expired')]
    items += [entry('answer_ignored', channel='telegram', user='99812', reason='not allowed') for _ in range(2)]
    items += [entry('answer_ignored_more', channel='telegram', count=1, **{'from': ['99812']})]
    items += [entry('connection_refused', address='10.50.130.77', reason='not in allow_from') for _ in range(5)]
    items += [entry('dropped', channel='telegram', count=41, senders=3)]
    items += [entry('oversized', token='agent-vm', size=3_355_443, limit=1_048_576)]
    items += [entry('repeat', token='agent-vm', job='j-1'), entry('repeat', token='agent-vm', job='j-2'),
              entry('key_conflict', token='agent-vm', job='j-3')]
    items += [entry('ended', job='t-1', status='timed_out')]
    items += [entry('warning', text=authority) for _ in range(2)]
    rows = {}
    for line in summary(items):
        match = re.match(r'^(\S.*?)\s{2,}(\d+)\s{3}(.*)$', line)
        if match:
            rows[match.group(1)] = (int(match.group(2)), match.group(3))
    assert rows['Denied requests'] == (23, "lxd.apt-upgrade 14 (validator: instance 'db-primary' is protected)"), rows
    assert rows['Refused calls'] == (4, "run_command 3 (args: unknown argument 'instanse'; allowed: instance)"), rows
    assert rows['Rejected by a person'][0] == 2 and rows['Expired, nobody decided'][0] == 1, rows
    assert rows['Ignored approval answers'] == (3, 'telegram user 99812 (not allowed)'), rows
    assert rows['Refused connections'] == (5, 'from 10.50.130.77 (not in allow_from)'), rows
    assert rows['Dropped channel messages'] == (41, 'telegram 41 (from outside the configured chat)'), rows
    assert rows['Oversized requests'] == (1, 'agent-vm 1 (largest 3.2 MB, limit 1 MB)'), rows
    assert rows['Request keys'] == (3, 'agent-vm 2 repeated, 1 used for a different call'), rows
    assert rows['Timed out or lost jobs'][0] == 1, rows
    assert rows['Warnings'][0] == 2 and '(2 times)' in rows['Warnings'][1], rows
    text = '\n'.join(summary(items))
    assert 'lxd.delete-instance 9 (command' in text and 'wait_job 1 (wait_s must be at most 30)' in text, text


def test_a_quiet_period_says_so():
    """Verify that a summary with nothing to report says so."""
    assert summary([entry('ended', job='j-1', status='succeeded')]) == ['Nothing that deserves attention.'], 'quiet'


def test_rotated_files_alone_are_read_when_the_log_itself_is_gone(tmp_path):
    """Verify that the rotated files are still read when `audit.log` itself is missing, as just after a rotation."""
    write(tmp_path / 'audit.log.1', entry('only', 0))
    assert [path.name for path in files(tmp_path)] == ['audit.log.1'], files(tmp_path)
    assert files(tmp_path / 'missing') == [], 'a storage folder that does not exist has no files'


def test_lines_that_are_not_entries_are_skipped(tmp_path):
    """Verify that a cut line, or JSON that is not an object, is skipped and the entries around it are kept."""
    (tmp_path / 'audit.log').write_text(json.dumps(entry('first')) + '\n{"time": "2027-01\n[1, 2]\n' +
                                        json.dumps(entry('last', 5)) + '\n', encoding='utf-8')
    assert [item['event'] for item in entries(tmp_path)] == ['first', 'last'], list(entries(tmp_path))


def test_an_entry_with_no_readable_time_counts_as_oldest():
    """Verify that `--since` leaves out an entry whose time is missing or unreadable, rather than failing."""
    items = [{'event': 'odd'}, {'time': 'yesterday', 'event': 'odder'}, entry('kept', 100)]
    assert [item['event'] for item in selected(items, since=3600, now=T0 + 200)] == ['kept'], 'only the timed entry'


def test_the_other_kinds_of_line():
    """Verify the readable lines of a denial, a refused call, an ending with a reason, and any other event."""
    denied = readable(entry('denied', job='j-2', cmd='a.c', args={'name': 'db'}, target='t', reason='protected\x1b'))
    assert denied.endswith('denied  a.c {"name":"db"}  target: t  protected\\x1b'), denied
    refused = readable(entry('refused_call', tool='run_command', errors=['cmd: bad', 'args: worse'], token='vm'))
    assert refused.endswith('-  refused_call  run_command  cmd: bad; args: worse'), refused
    ended = readable(entry('ended', job='j-3', status='lost', exit_code=None, reason='its target was removed'))
    assert ended.endswith('j-3  ended  lost  its target was removed'), ended
    other = readable(entry('token_created', name='ci', note=None, scopes=['a']))
    assert other.endswith('-  token_created  name=ci  scopes=["a"]'), other
    bare = readable({'time': utc_stamp(T0), 'event': 'started'})
    assert bare == '2027-01-15 08:00:00  -  started', bare


async def test_follow_skips_a_line_that_is_not_json(tmp_path):
    """Verify that `--follow` skips a line it cannot read and keeps printing the ones after it."""
    path = tmp_path / 'audit.log'
    said = []
    stop = asyncio.Event()
    task = asyncio.create_task(follow(tmp_path, said.append, stop=stop, poll_s=0.02))
    await asyncio.sleep(0.05)
    path.write_text('not json\n' + json.dumps(entry('after', job='j-1')) + '\n', encoding='utf-8')
    await asyncio.sleep(0.1)
    stop.set()
    await task
    assert [line.split('  ')[2] for line in said] == ['after'], said
