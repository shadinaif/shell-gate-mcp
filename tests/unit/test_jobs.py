"""Tests for the job folders kept on the gate machine."""
import json
import stat

from shell_gate.jobs import JobState, JobStore


def new_state(job_id='j-000000000001', token='agent-vm', key='key-0001', status='running', requested=1000.0, **more):
    """Return the state of a job, with the fields a test does not care about filled in."""
    return JobState(id=job_id, token=token, request_key=key, cmd='sample.echo', args={'text': 'hi'}, target=None,
                    target_name='here', requested=requested, status=status, **more)


def test_a_job_folder_holds_the_request_and_its_state(tmp_path):
    """Verify that a new job writes `request.json`, the call as sent, in a folder only its owner can read."""
    store = JobStore(tmp_path / 'jobs')
    job = store.create(new_state(), request={'cmd': 'sample.echo', 'args': {'text': 'hi'}, 'request_key': 'key-0001'})
    assert stat.S_IMODE(job.folder.stat().st_mode) == 0o700, oct(job.folder.stat().st_mode)
    assert json.loads((job.folder / 'request.json').read_text()) == {
        'cmd': 'sample.echo', 'args': {'text': 'hi'}, 'request_key': 'key-0001'}, 'the call is kept as sent'
    assert store.get('j-000000000001').state.status == 'running', 'the job is found by its id'
    assert store.get('j-999999999999') is None, 'an unknown id is no job'


def test_output_lines_are_kept_with_their_stream_and_number(tmp_path):
    """Verify that every output line is kept in `output.jsonl`, with its stream and sequence number."""
    job = JobStore(tmp_path / 'jobs').create(new_state(), request={})
    job.append_lines([('o', 'one'), ('e', 'two'), ('o', 'مرحبا')])
    rows = [json.loads(line) for line in (job.folder / 'output.jsonl').read_text(encoding='utf-8').splitlines()]
    assert rows == [{'n': 1, 's': 'o', 't': 'one'}, {'n': 2, 's': 'e', 't': 'two'}, {'n': 3, 's': 'o', 't': 'مرحبا'}]
    assert job.lines == 3 and job.state.lines == 3, 'the count is kept in the state'
    assert job.read_lines(2, 5) == [('e', 'two'), ('o', 'مرحبا')], 'lines are read from a given number'


def test_the_state_survives_a_restart(tmp_path):
    """Verify that a job's state, its offset included, is read back by a new store, as after a restart."""
    store = JobStore(tmp_path / 'jobs')
    job = store.create(new_state(), request={})
    job.append_lines([('o', 'a'), ('o', 'b')])
    job.state.offset = 12
    job.save()
    again = JobStore(tmp_path / 'jobs').get(job.state.id)
    assert (again.state.offset, again.lines) == (12, 2), again.state


def test_lines_written_past_the_saved_state_are_dropped_on_load(tmp_path):
    """Verify that output written after the last saved state, such as just before a crash, is dropped on load."""
    store = JobStore(tmp_path / 'jobs')
    job = store.create(new_state(), request={})
    job.append_lines([('o', 'a')])
    with (job.folder / 'output.jsonl').open('a', encoding='utf-8') as extra:
        extra.write(json.dumps({'n': 2, 's': 'o', 't': 'after the crash'}) + '\n')
    again = JobStore(tmp_path / 'jobs').get(job.state.id)
    assert again.lines == 1 and again.read_lines(1, 10) == [('o', 'a')], 'the reader reads those bytes again'


def test_finish_writes_the_result(tmp_path):
    """Verify that a final state writes `result.json`, with the decision of an approval when there was one."""
    job = JobStore(tmp_path / 'jobs').create(new_state(started=1000.0), request={})
    job.state.approval = {'decision': 'approved', 'by': 'U04ABC (Shadi Naif)', 'where': 'slack', 'time': 1001.0}
    job.finish('failed', ended=1610.0, exit_code=100)
    result = json.loads((job.folder / 'result.json').read_text())
    assert result['status'] == 'failed' and result['exit_code'] == 100 and result['duration_s'] == 610, result
    assert result['approval']['where'] == 'slack', 'the decision is repeated in the result'
    assert job.state.status == 'failed' and job.state.ended == 1610.0, job.state


def test_jobs_of_a_token_newest_first(tmp_path):
    """Verify that a token's jobs are listed newest first, and another token's never."""
    store = JobStore(tmp_path / 'jobs')
    store.create(new_state('j-000000000001', requested=1.0), request={})
    store.create(new_state('j-000000000002', requested=3.0), request={})
    store.create(new_state('j-000000000003', token='other', requested=2.0), request={})
    assert [job.state.id for job in store.of_token('agent-vm')] == ['j-000000000002', 'j-000000000001']


def test_active_jobs_are_running_or_waiting(tmp_path):
    """Verify that only running jobs and jobs waiting for approval count as active; a denial never does."""
    store = JobStore(tmp_path / 'jobs')
    for number, status in enumerate(['running', 'pending_approval', 'denied', 'succeeded', 'running']):
        store.create(new_state(f'j-00000000000{number}', key=f'key-000{number}', status=status), request={})
    assert store.active_count('agent-vm') == 3, 'two running and one waiting'
    assert store.active_count('other') == 0, 'another token has none'


def test_a_key_finds_its_job(tmp_path):
    """Verify that a request key finds its job within the token's name only."""
    store = JobStore(tmp_path / 'jobs')
    store.create(new_state(key='restart-web-k3f9'), request={})
    assert store.by_key('agent-vm', 'restart-web-k3f9').state.id == 'j-000000000001', 'found'
    assert store.by_key('ci', 'restart-web-k3f9') is None, "another token's key is another key"


def test_clean_up_removes_only_old_finished_jobs(tmp_path):
    """Verify that finished folders older than `keep_jobs_days` are removed, and running or waiting ones never."""
    store = JobStore(tmp_path / 'jobs')
    day = 86400.0
    old_done = store.create(new_state('j-000000000001', key='k-001', status='running', started=0.0), request={})
    old_done.finish('succeeded', ended=1.0, exit_code=0)
    store.create(new_state('j-000000000002', key='k-002', status='running', requested=0.0), request={})
    store.create(new_state('j-000000000003', key='k-003', status='pending_approval', requested=0.0), request={})
    recent = store.create(new_state('j-000000000004', key='k-004', status='running', started=0.0), request={})
    recent.finish('failed', ended=29 * day, exit_code=1)
    removed = store.remove_finished(30, now=31 * day)
    assert removed == 1, removed
    assert store.get('j-000000000001') is None and not old_done.folder.exists(), 'the old finished job is gone'
    remaining = sorted(job.state.id for job in store.load_all())
    assert remaining == ['j-000000000002', 'j-000000000003', 'j-000000000004'], remaining
    assert store.by_key('agent-vm', 'k-001') is None, "a removed job's key is free again"


def test_adding_no_lines_changes_nothing(tmp_path):
    """Verify that adding an empty batch of lines writes no file and keeps the count."""
    job = JobStore(tmp_path / 'jobs').create(new_state(), request={})
    job.append_lines([])
    assert not (job.folder / 'output.jsonl').exists() and job.lines == 0, 'nothing is written for no lines'


def test_a_folder_with_no_state_is_not_a_job(tmp_path):
    """Verify that a folder or file in the job store with no `state.json`, such as one left half made, is skipped."""
    store = JobStore(tmp_path / 'jobs')
    store.create(new_state(), request={})
    (tmp_path / 'jobs' / 'j-half-made').mkdir()
    (tmp_path / 'jobs' / 'stray.txt').write_text('')
    again = JobStore(tmp_path / 'jobs')
    assert [job.state.id for job in again.load_all()] == ['j-000000000001'], 'only the real job is read'
