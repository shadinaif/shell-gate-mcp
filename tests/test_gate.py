"""Tests for the gate end to end on a `self` target: checks, keys, jobs, approvals, stops and restarts."""
# pylint: disable=protected-access
import asyncio
import json
import os
import signal
import time

import pytest

from shell_gate.gate import HINT, CallError
from tests.conftest import eventually

TOKEN = 'agent-vm'


async def run(gate, cmd, args=None, key=None, **extra):
    """Call run_command the way the tool does, with defaults for what the test does not care about."""
    return await gate.run_command(TOKEN, cmd, {} if args is None else args, key or f'k-{time.time_ns()}',
                                  extra.get('target'), extra.get('wait_s', 5), extra.get('tail', 20))


async def test_exec_command_runs(gate):
    """Verify that an exec command runs on the target and answers with its output within wait_s."""
    answer = await run(gate, 'sample.echo', {'text': 'hello world'})
    assert answer['decision'] == 'allowed' and answer['status'] == 'succeeded', answer
    assert answer['exit_code'] == 0 and answer['tail'] == '1  hello world\n[end: line 1]', answer
    assert list(answer)[:3] == ['job_id', 'decision', 'status'], 'what the answer is comes first'


async def test_values_arrive_as_text(gate):
    """Verify that booleans, arrays and objects reach a script as text, and nothing else of the layer does."""
    answer = await run(gate, 'sample.group.nested', {'flag': True, 'items': ['a', 'b c']})
    assert answer['tail'] == '1  flag=true items=["a","b c"]\n[end: line 1]', answer
    left_out = await run(gate, 'sample.group.nested', {})
    assert 'flag=unset items=unset' in left_out['tail'], 'an argument left out has no variable at all'


async def test_failure_and_stderr(gate):
    """Verify that a non-zero exit fails the job with its code, and stderr lines are marked with !."""
    answer = await run(gate, 'sample.fail')
    assert answer['status'] == 'failed' and answer['exit_code'] == 3, answer
    lines = answer['tail'].splitlines()
    assert lines[-1] == '[end: line 2]', 'the block ends with its end line'
    assert sorted(line[1:] for line in lines[:-1]) == ['  about to fail', '! E: something broke'], \
        'the stdout line has a space and the stderr line a !; the order between the two streams is only about kept'


async def test_quoting_stops_a_second_command(gate, instance):
    """Verify that every value is quoted, so a value with shell syntax arrives as one harmless argument."""
    schema_file = instance.sample / 'echo' / 'command.yaml'
    schema_file.write_text(schema_file.read_text().replace("'^[a-z0-9 -]{1,40}$'", "'^.{1,300}$'"))
    marker = instance.tmp / 'pwned'
    answer = await run(gate, 'sample.echo', {'text': f"web; touch {marker}; echo '$(id)'"})
    assert answer['status'] == 'succeeded', answer
    assert not marker.exists(), 'the value never became a second command'
    assert f"web; touch {marker}; echo '$(id)'" in answer['tail'], 'the value arrived as it was sent'


async def test_slow_job_and_following(gate):
    """Verify that a slow job answers running, then wait_job, read_output and search_output follow it."""
    answer = await run(gate, 'sample.slow', {'seconds': 3}, wait_s=1)
    assert answer['status'] == 'running' and 'elapsed_s' in answer and 'tail' not in answer, answer
    job = answer['job_id']
    status = await gate.wait_job(TOKEN, job, 0, 0)
    assert status['status'] == 'running', 'wait_s=0 checks without waiting'
    final = await gate.wait_job(TOKEN, job, 30, 20)
    assert final['status'] == 'succeeded' and final['lines'] == 3, final
    page = gate.read_output(TOKEN, job, 3, None, 1)
    assert page == {'text': '3  end\n[end: line 3]', 'cursor': 4, 'done': True, 'truncated': False}, page
    found = await gate.search_output(TOKEN, job, 'STDERR', True, 100, 1)
    assert found['matches'].endswith('! to stderr\n[end: line ' + found['matches'][0] + ']'), found
    assert found['cursor'] == 4 and found['truncated'] is False, found


async def test_wait_zero_answers_once_started(gate):
    """Verify that wait_s=0 answers as soon as the job has started, while it still runs."""
    answer = await run(gate, 'sample.slow', {'seconds': 5}, wait_s=0)
    assert answer['status'] == 'running' and 'connecting' not in answer, answer
    await gate.cancel_job(TOKEN, answer['job_id'], {'by': 'test'})


async def test_denials_are_jobs(gate):
    """Verify that a denial makes a job that ends at once as denied, with its reason, and a hint when it fits."""
    answer = await run(gate, 'sample.nope')
    assert answer['decision'] == 'denied' and answer['reason'] == "command 'sample.nope' does not exist", answer
    assert answer['hint'] == HINT, 'a command that does not exist carries the hint'
    status = await gate.wait_job(TOKEN, answer['job_id'], 0, 20)
    assert status == {'status': 'denied', 'reason': "command 'sample.nope' does not exist"}, 'no lines, no tail'
    listed = gate.list_jobs(TOKEN, ['denied'], 5, None)
    assert answer['job_id'] in listed['jobs'], 'list_jobs lists the denied job'
    cancelled = await gate.cancel_job(TOKEN, answer['job_id'], {})
    assert cancelled['already_ended'] is True, 'nothing was stopped'
    assert gate.store.active_count(TOKEN) == 0, 'a denial never counts towards the active jobs'


async def test_errors_make_no_job(gate):
    """Verify that a mistake in the call is an error listing every problem, and makes no job."""
    before = len(gate.store.jobs)
    with pytest.raises(CallError) as caught:
        await run(gate, 'sample.echo', {'instanse': 'Web_1'}, target='lab')
    errors = caught.value.errors
    assert "args: unknown argument 'instanse'; allowed: text" in errors, errors
    assert "args: missing required argument 'text'" in errors, errors
    assert "target: unknown target 'lab'; known: here" in errors, errors
    assert len(gate.store.jobs) == before, 'an error makes no job'
    with pytest.raises(CallError) as caught:
        await run(gate, 'ls -la')
    assert caught.value.hint and caught.value.answer()['hint'] == HINT, 'a name that breaks the rules carries the hint'


async def test_nul_and_surrogate_refused_before_validator(gate, instance):
    """Verify that a NUL or lone surrogate is an error naming the argument, the validator never runs."""
    marker = instance.tmp / 'validator-ran'
    validator = instance.sample / 'checked' / 'validate_args.py'
    validator.write_text(f'open({str(marker)!r}, "w").close()\n' + validator.read_text())
    for value in ('a\x00b', 'a\ud800b'):
        with pytest.raises(CallError) as caught:
            await run(gate, 'sample.checked', {'word': value})
        assert caught.value.errors[0].startswith('args.word: holds'), caught.value.errors
    assert not marker.exists(), 'the validator never ran'
    log = (gate.config.storage_dir / 'audit.log').read_bytes()
    assert b'\\ud800' in log and log.decode('utf-8'), 'the log holds the escape and stays valid UTF-8'


async def test_request_key_repeat_and_conflict(gate):
    """Verify that resending a call with its key returns the same job, and another call with it is an error."""
    first = await run(gate, 'sample.echo', {'text': 'one'}, key='echo-one-1')
    again = await gate.run_command(TOKEN, 'sample.echo', {'text': 'one'}, 'echo-one-1', None, 5, 20)
    assert again['job_id'] == first['job_id'] and again['repeat'] is True and 'requested' in again, again
    assert len([j for j in gate.store.jobs.values() if j.request['request_key'] == 'echo-one-1']) == 1, 'ran once'
    with pytest.raises(CallError) as caught:
        await gate.run_command(TOKEN, 'sample.echo', {'text': 'two'}, 'echo-one-1', None, 5, 20)
    assert first['job_id'] in caught.value.errors[0], 'the error names the job holding the key'
    with pytest.raises(CallError):
        await gate.run_command(TOKEN, 'sample.echo', {'text': 'one'}, 'echo-one-1', 'here', 5, 20)
    other = await gate.run_command('other-token', 'sample.echo', {'text': 'one'}, 'echo-one-1', None, 5, 20)
    assert other['job_id'] != first['job_id'], 'the same key under another token name starts its own job'


async def test_request_key_json_sameness(gate):
    """Verify that key order and number spelling make the same call, while true for 1 is another call."""
    first = await run(gate, 'sample.group.nested', {'flag': True, 'items': ['a']}, key='nested-same-1')
    same = await run(gate, 'sample.group.nested', {'items': ['a'], 'flag': True}, key='nested-same-1')
    assert same['job_id'] == first['job_id'] and same['repeat'], 'key order does not matter'
    slow = await run(gate, 'sample.slow', {'seconds': 0}, key='slow-same-1')
    again = await run(gate, 'sample.slow', {'seconds': 0.0}, key='slow-same-1')
    assert again['job_id'] == slow['job_id'], '0.0 is the same number as 0'
    with pytest.raises(CallError):
        await run(gate, 'sample.group.nested', {'flag': 1, 'items': ['a']}, key='nested-same-1')


async def test_concurrent_same_key_starts_one_job(gate):
    """Verify that two calls with one key at the same moment start one job, the second waiting for the first."""
    results = await asyncio.gather(*(gate.run_command(TOKEN, 'sample.checked', {'word': 'same'}, 'same-moment-1',
                                                      None, 5, 20) for _ in range(2)))
    assert results[0]['job_id'] == results[1]['job_id'], results
    assert sum(1 for r in results if r.get('repeat')) == 1, 'exactly one is the repeat'


async def test_error_frees_key_denial_keeps_it(gate):
    """Verify that a key whose call ended in an error is free again, while a denied call's key returns the denial."""
    with pytest.raises(CallError):
        await run(gate, 'sample.echo', {'text': 'BAD'}, key='free-again-1')
    answer = await run(gate, 'sample.echo', {'text': 'good'}, key='free-again-1')
    assert answer['status'] == 'succeeded', 'the freed key runs a corrected call'
    denied = await run(gate, 'sample.checked', {'word': 'forbidden'}, key='denied-kept-1')
    again = await run(gate, 'sample.checked', {'word': 'forbidden'}, key='denied-kept-1')
    assert again['job_id'] == denied['job_id'] and again['decision'] == 'denied' and again['repeat'], again


async def test_validator(gate, monkeypatch):
    """Verify that a validator denies with its stderr, accepts with exit 0, and gets the variables its pack names."""
    denied = await run(gate, 'sample.checked', {'word': 'forbidden'})
    assert denied['reason'] == "word 'forbidden' is protected", denied
    accepted = await run(gate, 'sample.checked', {'word': 'fine'})
    assert accepted['status'] == 'succeeded', accepted
    monkeypatch.setenv('SAMPLE_PROTECTED', 'secret,hidden')
    by_env = await run(gate, 'sample.checked', {'word': 'hidden'})
    assert by_env['decision'] == 'denied', 'a variable the pack names reaches the validator'
    assert not list(gate.config.paths.commands.rglob('__pycache__')), 'python -B leaves the pack unchanged'


async def test_validator_limits(gate, instance):
    """Verify that a slow validator is stopped and denied, and a long stderr keeps only its last part."""
    validator = instance.sample / 'checked' / 'validate_args.py'
    validator.write_text('import sys, time\nsys.stderr.write("x" * 9000 + "END")\nsys.exit(4)\n')
    long = await run(gate, 'sample.checked', {'word': 'any'})
    assert long['reason'].startswith('[cut: 4,907 bytes before]') and long['reason'].endswith('END'), long['reason']
    validator.write_text('import sys\nsys.exit(5)\n')
    silent = await run(gate, 'sample.checked', {'word': 'any'})
    assert silent['reason'] == 'validator exited 5 without giving a reason', silent
    validator.write_text('import time\ntime.sleep(20)\n')
    started = time.monotonic()
    slow = await run(gate, 'sample.checked', {'word': 'any'})
    assert slow['reason'] == 'validator timed out after 5 s' and time.monotonic() - started < 8, slow


async def test_helper_guard(gate, instance):
    """Verify that a helper used by a command its usage list does not name denies that command."""
    (instance.sample / '_helpers' / 'words.yaml').write_text('[sample.echo]\n')
    answer = await run(gate, 'sample.checked', {'word': 'fine'})
    assert answer['decision'] == 'denied', answer
    assert "command 'sample.checked' uses sample/_helpers/words.py but is not listed" in answer['reason'], answer


async def test_listing_states(make_gate, instance):
    """Verify that list_commands shows the state run_command would answer with, in the documented order."""
    gate = await make_gate(target_groups={'local': ['here'], 'none': ['here']},
                           command_overrides={'execution': {'commands': {'sample.echo': 'disabled'}}})
    (instance.sample / 'fail' / 'command.yaml').write_text('description: [broken\n')
    rows = gate.list_commands('sample')['commands'].splitlines()
    states = {row.split('  ')[0]: row.split('  ')[1] for row in rows}
    assert states['sample.echo'] == 'disabled' and states['sample.fail'] == 'broken', states
    assert states['sample.manual'] == 'manual' and states['sample.slow'] == 'auto', states
    disabled = await run(gate, 'sample.echo', {'text': 'x'})
    assert disabled['reason'] == 'disabled by local configuration', disabled
    with pytest.raises(CallError) as caught:
        gate.list_commands('nope')
    assert caught.value.hint, 'an unknown pack carries the hint'


async def test_no_target_and_refused(make_gate, instance):
    """Verify that a command no group allows shows no-target, and a pack with changed files shows refused."""
    gate = await make_gate(default_group=None, target_groups={'local': ['here']},
                           command_overrides={'targets': {'commands': {'sample.echo': 'local'}}})
    states = dict(row.split('  ')[:2] for row in gate.list_commands(None)['commands'].splitlines())
    assert states['sample.echo'] == 'auto' and states['sample.slow'] == 'no-target', states
    nowhere = await run(gate, 'sample.slow', {'seconds': 0})
    assert nowhere['reason'] == 'no target group allows sample.slow', nowhere
    instance.lock({'sample': {'source': 'https://x#sample', 'version': '0.1.0', 'hash': 'sha256:0'}})
    assert gate.list_packs()['packs'].startswith('sample  refused'), 'the pack is listed as refused'
    refused = await run(gate, 'sample.echo', {'text': 'x'})
    assert refused['reason'] == 'pack sample: files no longer match packs.lock', refused


async def test_describe(gate):
    """Verify that describe_command gives the exact schema and the targets, and refuses an unknown name."""
    described = gate.describe(['sample.echo'])['commands'][0]
    assert described['targets'] == 'here (default)  This machine.' and described['timeout_s'] == 30, described
    assert described['args']['properties']['text']['pattern'] == '^[a-z0-9 -]{1,40}$', 'the schema is exact'
    with pytest.raises(CallError):
        gate.describe(['sample.echo', 'sample.nope'])


async def test_active_job_limit(make_gate):
    """Verify that a token past its active jobs limit is denied, and waiting jobs count."""
    gate = await make_gate(limits={'active_jobs_per_token': 1})
    waiting = await run(gate, 'sample.manual')
    assert waiting['decision'] == 'pending', waiting
    over = await run(gate, 'sample.echo', {'text': 'x'})
    assert over['decision'] == 'denied' and '1 of your jobs are active' in over['reason'], over


async def test_approval_flow(gate):
    """Verify that a manual command waits, runs once approved, and a rejected one ends with the reason."""
    first = await run(gate, 'sample.manual')
    assert first['decision'] == 'pending' and first['status'] == 'pending_approval', first
    assert first['reason'] == 'waiting for approval on the gate machine', first
    assert [job.id for job in gate.pending()] == [first['job_id']], 'shell-gate pending lists it'
    assert gate.decide(first['job_id'], True, {'by': 'tester'}) == {'status': 'running'}
    done = await gate.wait_job(TOKEN, first['job_id'], 10, 20)
    assert done['status'] == 'succeeded' and 'approved' in done['tail'], done
    assert 'error' in gate.decide(first['job_id'], True, {'by': 'tester'}), 'a decided job is never decided again'
    second = await run(gate, 'sample.manual')
    gate.decide(second['job_id'], False, {'by': 'tester'}, 'not now')
    rejected = await gate.wait_job(TOKEN, second['job_id'], 0, 20)
    assert rejected == {'status': 'rejected', 'reason': 'rejected by tester: not now'}, rejected


async def test_changed_while_waiting(gate, instance):
    """Verify that a pack changed while a job waits cancels it at approval instead of running it."""
    waiting = await run(gate, 'sample.manual')
    (instance.sample / 'manual' / 'command.yaml').write_text(
        (instance.sample / 'manual' / 'command.yaml').read_text().replace('approved', 'changed'))
    gate.decide(waiting['job_id'], True, {'by': 'tester'})
    status = await gate.wait_job(TOKEN, waiting['job_id'], 0, 20)
    assert status == {'status': 'cancelled', 'reason': 'the command changed while it waited for approval'}, status


async def test_withdraw_and_expire(gate):
    """Verify that the agent can withdraw a waiting job, and one nobody decides expires."""
    waiting = await run(gate, 'sample.manual')
    withdrawn = await gate.cancel_job(TOKEN, waiting['job_id'], {'by': 'token agent-vm'})
    assert withdrawn == {'status': 'cancelled', 'reason': 'withdrawn by the agent'}, withdrawn
    job = gate.store.jobs[(await run(gate, 'sample.manual'))['job_id']]
    gate._end_waiting(job, 'expired', 'nobody approved or rejected it within 30 minutes', {})
    assert job.status == 'expired', 'an expired job has ended'


async def test_cancel_running(gate):
    """Verify that cancel_job stops a running command through its keeper, with kill_confirmed."""
    answer = await run(gate, 'sample.slow', {'seconds': 40}, wait_s=1)
    started = time.monotonic()
    cancelled = await gate.cancel_job(TOKEN, answer['job_id'], {'by': 'test'})
    assert cancelled['status'] == 'cancelled' and cancelled['kill_confirmed'] is True, cancelled
    assert time.monotonic() - started < 5, 'the stop is quick'
    assert 'lines' not in cancelled, 'cancel_job answers with no lines'


async def test_timeout_by_keeper(gate, instance):
    """Verify that the keeper stops a command at its timeout_s, and the job ends as timed_out."""
    command = instance.sample / 'slow' / 'command.yaml'
    command.write_text(command.read_text().replace('timeout_s: 60', 'timeout_s: 1'))
    answer = await run(gate, 'sample.slow', {'seconds': 30}, wait_s=10)
    assert answer['status'] == 'timed_out' and answer['kill_confirmed'] is True, answer


async def test_whose_jobs(gate):
    """Verify that another token's job reads exactly like one that does not exist."""
    answer = await run(gate, 'sample.echo', {'text': 'mine'})
    for job_id in (answer['job_id'], 'j-000000000000'):
        with pytest.raises(CallError) as caught:
            await gate.wait_job('someone-else', job_id, 0, 0)
        assert caught.value.errors == [f"no such job '{job_id}'"], caught.value.errors


async def test_restart_follows_and_cancels(make_gate, gate):
    """Verify that a restart follows a running job on and ends a waiting one as cancelled."""
    running = await run(gate, 'sample.slow', {'seconds': 3}, wait_s=1)
    waiting = await run(gate, 'sample.manual')
    await gate.stop()
    second = await make_gate()
    status = await second.wait_job(TOKEN, running['job_id'], 30, 20)
    assert status['status'] == 'succeeded' and status['lines'] == 3, status
    ended = await second.wait_job(TOKEN, waiting['job_id'], 0, 0)
    assert ended == {'status': 'cancelled', 'reason': 'the server restarted'}, ended
    repeat = await second.run_command(TOKEN, 'sample.manual', {}, waiting_key(second, waiting['job_id']), None, 5, 0)
    assert repeat['job_id'] == waiting['job_id'] and repeat['repeat'], 'the old key returns the old job'


def waiting_key(gate, job_id):
    """The request key a job was asked with."""
    return gate.store.jobs[job_id].request['request_key']


async def test_keeper_killed_while_running(gate):
    """Verify that a keeper killed while its command runs is reported, and the command stopped by a cancel."""
    answer = await run(gate, 'sample.slow', {'seconds': 40}, wait_s=1)
    job = gate.store.jobs[answer['job_id']]
    keeper = int(job.state['started']['keeper'].split(':')[0])
    os.kill(keeper, signal.SIGKILL)
    await eventually(lambda: job.state.get('keeper_gone'), 10)
    assert job.state.get('keeper_gone'), 'the reader reported the keeper gone'
    cancelled = await gate.cancel_job(TOKEN, job.id, {'by': 'test'})
    assert cancelled['status'] == 'cancelled' and cancelled['kill_confirmed'] is True, cancelled
    assert 'group was stopped directly' in cancelled['reason'], cancelled


async def test_command_killed_from_outside(gate):
    """Verify that a command killed with KILL from outside ends as failed, naming the signal, not lost."""
    answer = await run(gate, 'sample.slow', {'seconds': 40}, wait_s=1)
    job = gate.store.jobs[answer['job_id']]
    group = int(job.state['started']['group'].split(':')[0])
    os.kill(group, signal.SIGKILL)
    status = await gate.wait_job(TOKEN, job.id, 15, 0)
    assert status['status'] == 'failed' and status['signal'] == 'KILL', status


async def test_audit_log_lines(gate):
    """Verify that the request line records the token, key, definition hashes and execution, as JSON Lines."""
    answer = await run(gate, 'sample.echo', {'text': 'logged'}, key='audit-line-1')
    entries = [json.loads(row) for row in (gate.config.storage_dir / 'audit.log').read_text().splitlines()]
    requested = [e for e in entries if e['event'] == 'requested' and e.get('job') == answer['job_id']][0]
    for field in ('token', 'request_key', 'cmd', 'args', 'target', 'command_hash', 'pack_hash', 'execution'):
        assert field in requested, f'{field} is in the request line'
    assert [e['event'] for e in entries if e.get('job') == answer['job_id']] == ['requested', 'running', 'ended']
