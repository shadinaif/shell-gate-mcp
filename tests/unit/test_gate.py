"""Tests for the gate: every check of `run_command`, request keys, denials, approvals and the job tools."""
# pylint: disable=redefined-outer-name,too-many-lines,use-implicit-booleaness-not-comparison
import asyncio
import json
import shutil
import textwrap

import pytest

from shell_gate import gate as gate_module
from shell_gate.audit import AuditLog
from shell_gate.config import parse_config
from shell_gate.gate import HINT, CallError
from tests.helpers import USER, data, events, exit_frame, frame, out, proc, started
from tests.unit.rigs import GateRig


@pytest.fixture
def rig(setup, launcher, clock):
    """Return a gate over the sample packs, with a `self` target as this user."""
    return GateRig(setup, launcher, clock)


async def test_a_quick_command_answers_with_its_ending(rig):
    """Verify that a command ending within `wait_s` answers with its final state and last lines at once."""
    rig.quick('hi')
    answer = await rig.run()
    assert answer['decision'] == 'allowed' and answer['status'] == 'succeeded', answer
    assert answer['job_id'].startswith('j-') and answer['exit_code'] == 0 and answer['lines'] == 1, answer
    assert answer['tail'] == '1  hi\n[end: line 1]', answer['tail']
    assert list(answer)[:2] == ['job_id', 'decision'], 'what the answer is comes first'


async def test_a_slow_command_answers_with_its_running_status(rig):
    """Verify that a job still running when `wait_s` passes answers with a short status and no output."""
    rig.launcher.on('start', proc(started(), data(out('start')), hang=True))
    answer = await rig.run(cmd='sample.slow', args={'seconds': 100}, wait_s=0)
    assert answer['status'] == 'running' and 'tail' not in answer, answer
    assert set(answer) >= {'job_id', 'decision', 'status', 'elapsed_s', 'lines', 'last_output_s_ago'}, answer


async def test_wait_s_zero_answers_once_the_job_has_started(rig):
    """Verify that `wait_s=0` answers as soon as the job has started."""
    rig.launcher.on('start', proc(started(), hang=True))
    answer = await rig.run(wait_s=0)
    assert (answer['decision'], answer['status']) == ('allowed', 'running'), answer


async def test_a_larger_tail_returns_a_short_listing_whole(rig):
    """Verify that `tail` asks for more lines, and an output shorter than it comes back from its first line."""
    rig.quick(*[f'row {n}' for n in range(1, 14)])
    answer = await rig.run(tail=200)
    assert answer['tail'].startswith('1  row 1\n') and answer['tail'].endswith('[end: line 13]'), answer['tail']


async def test_the_audit_log_records_the_request_in_full(rig):
    """Verify that the request's line holds who asked, what, where, the definition used and the effective execution."""
    rig.quick('hi')
    answer = await rig.run(args={'text': 'hi'}, request_key='say-hi-0001')
    line = events(rig.setup.storage, 'requested')[-1]
    assert line['job'] == answer['job_id'] and line['token'] == 'agent-vm', line
    assert (line['cmd'], line['args'], line['request_key'], line['target']) == (
        'sample.echo', {'text': 'hi'}, 'say-hi-0001', 'here'), line
    assert (line['decision'], line['execution'], line['execution_override']) == ('allowed', 'auto', False), line
    assert line['pack'] == 'sample' and line['pack_version'] == '0.1.0', line
    assert line['pack_hash'].startswith('sha256:') and line['command_hash'].startswith('sha256:'), line
    assert events(rig.setup.storage, 'running')[-1]['job'] == answer['job_id'], 'the start is logged'


async def test_an_ssh_target_logs_its_host_key_and_settings(rig):
    """Verify that a request for an SSH target records the host key fingerprint and the SSH settings that applied."""
    rig.setup.paths.known_hosts.write_text(
        '[192.0.2.7]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl\n')
    rig.reload(targets={'here': rig.setup.config['targets']['here'], 'box': {
        'protocol': 'ssh', 'description': 'A server.', 'host': '192.0.2.7', 'port': 2222, 'user': 'shellgate'}},
        target_groups={'all': ['here', 'box']})
    rig.quick('hi')
    await rig.run(target='box')
    line = events(rig.setup.storage, 'requested')[-1]
    assert line['host_key'].startswith('SHA256:'), line
    assert line['ssh'] == {'host': '192.0.2.7', 'port': 2222, 'user': 'shellgate', 'jump': None}, line['ssh']


@pytest.mark.parametrize('cmd', ['ls -la', 'restart-instance', '../../etc', 'Sample.echo'])
async def test_a_command_name_breaking_the_rules_is_an_error_with_a_hint(rig, cmd):
    """Verify that a `cmd` breaking the name rules is an error, naming the rule, with the hint, and no job."""
    error = await rig.error(cmd=cmd)
    assert error.errors[0].startswith(f"cmd: '{cmd}' is not a command name"), error.errors
    assert error.hint, 'an agent that does not know the gate gets the hint'
    assert rig.store.load_all() == [], 'an error makes no job'
    refused = events(rig.setup.storage, 'refused_call')[-1]
    assert refused['tool'] == 'run_command' and 'job' not in refused, refused


async def test_a_command_that_does_not_exist_is_denied_with_a_job_and_the_hint(rig):
    """Verify that a valid name with no command is a denial, with a job id, its reason and the hint."""
    answer = await rig.run(cmd='sample.delete-everything')
    assert (answer['decision'], answer['status']) == ('denied', 'denied'), answer
    assert answer['reason'] == "command 'sample.delete-everything' does not exist", answer['reason']
    assert answer['hint'] == HINT and answer['job_id'].startswith('j-'), answer
    assert len(HINT) <= 300 and 'load_instructions' in HINT, HINT


async def test_a_denial_is_a_job_that_ends_at_once(rig):
    """Verify that a denied request is a job every job tool knows, that never counts as active."""
    answer = await rig.run(cmd='sample.nope')
    job_id = answer['job_id']
    waited = await rig.gate.wait_job('agent-vm', job_id=job_id, wait_s=0)
    assert (waited['status'], waited['lines']) == ('denied', 0) and 'tail' not in waited, waited
    assert waited['reason'] == "command 'sample.nope' does not exist", waited
    cancelled = await rig.gate.cancel_job('agent-vm', job_id=job_id)
    assert cancelled['already_ended'] is True and cancelled['status'] == 'denied', cancelled
    listed = rig.gate.list_jobs('agent-vm', statuses=['denied'])
    assert job_id in listed['jobs'], listed
    assert rig.store.active_count('agent-vm') == 0, 'a denial never counts towards the active jobs'
    assert events(rig.setup.storage, 'denied')[-1]['job'] == job_id, 'its one line carries its job id'
    assert not (rig.store.get(job_id).folder / 'output.jsonl').exists() or rig.store.get(job_id).lines == 0, 'no output'


async def test_a_refused_pack_is_denied(rig):
    """Verify that a command of a pack whose files changed is denied, naming the pack."""
    path = rig.setup.paths.commands / 'sample' / 'echo' / 'command.yaml'
    path.write_text(path.read_text() + '\n')
    answer = await rig.run()
    assert answer['reason'] == "pack 'sample' is refused: files no longer match packs.lock", answer


async def test_a_broken_command_is_denied_with_its_error(rig):
    """Verify that a broken `command.yaml` is denied with the loader's error."""
    rig.setup.lock(local=True)
    path = rig.setup.paths.commands / 'sample' / 'echo' / 'command.yaml'
    path.write_text(path.read_text().replace('execution: auto', 'execution: later'))
    answer = await rig.run()
    assert answer['reason'] == 'sample.echo: execution must be manual or auto', answer


async def test_a_disabled_command_is_denied_not_missing(rig):
    """Verify that a command disabled by an override is refused with that reason, not as missing."""
    rig.reload(command_overrides={'execution': {'commands': {'sample.echo': 'disabled'}}})
    answer = await rig.run()
    assert (answer['decision'], answer['reason']) == ('denied', 'disabled by local configuration'), answer


async def test_errors_name_every_problem_at_once(rig):
    """Verify that an unknown argument, a missing one and an unknown target come back in one answer."""
    error = await rig.error(cmd='sample.checked', args={'nmae': 'Web_1'}, target='lab')
    assert error.errors == [
        "args: unknown argument 'nmae'; allowed: name",
        "args: missing required argument 'name'",
        "target: unknown target 'lab'; known: here",
    ], error.errors
    assert not error.hint, 'a well-known command gets no hint'


async def test_no_target_and_no_default_target(rig):
    """Verify that a call without a target, with no `default_target` set, is refused as an error."""
    config = dict(rig.setup.config)
    del config['default_target']
    rig.setup.write_config(config)
    rig.gate.config = parse_config(rig.setup.raw, rig.setup.paths)
    error = await rig.error()
    assert error.errors == ['target: no target given and no default_target set'], error.errors


async def test_args_larger_than_the_limit_are_an_error(rig):
    """Verify that `args` over the command's size limit is refused, naming both sizes."""
    error = await rig.error(args={'text': 'x' * (70 * 1024)})
    assert error.errors == ['args: 70 KB, at most 64 KB'], error.errors


async def test_a_lower_limit_set_by_the_pack_and_an_override_raising_it(rig):
    """Verify that a command's own limit applies, and an override beats every other limit."""
    rig.setup.lock(local=True)
    path = rig.setup.paths.commands / 'sample' / 'echo' / 'command.yaml'
    path.write_text(path.read_text() + 'max_args_kb: 1\n')
    assert (await rig.error(args={'text': 'x' * 2000})).errors == ['args: 2 KB, at most 1 KB'], 'the lower limit'
    rig.reload(command_overrides={'max_args_kb': {'commands': {'sample.echo': 200}}})
    rig.quick('ok')
    assert (await rig.run(args={'text': 'é' * 40000}))['decision'] == 'allowed', 'the override raised it'


async def test_a_nul_or_lone_surrogate_is_an_error_before_the_validator(rig, tmp_path):
    """Verify that a NUL or a lone surrogate is refused, naming the argument, before the validator runs."""
    marker = tmp_path / 'ran'
    path = rig.setup.paths.commands / 'sample' / 'checked' / 'check.py'
    path.write_text(f'open({str(marker)!r}, "w").close()\n')
    rig.setup.lock()
    error = await rig.error(cmd='sample.checked', args={'name': 'a\x00b'})
    assert error.errors[0] == 'args.name: holds a NUL character (\\u0000)', error.errors
    surrogate = await rig.error(cmd='sample.checked', args={'name': '\ud800'}, request_key='key-0002')
    assert surrogate.errors[0] == 'args.name: holds a lone surrogate (\\ud800)', surrogate.errors
    assert not marker.exists(), 'the validator must never see such a value'
    raw = (rig.setup.storage / 'audit.log').read_bytes()
    raw.decode('utf-8')
    assert b'\\ud800' in raw, 'the log line holds the escape'


async def test_a_target_outside_the_group_is_denied_naming_the_allowed_ones(rig):
    """Verify that a known target the command may not use is denied, naming the targets it may use."""
    rig.reload(
        targets={'here': rig.setup.config['targets']['here'],
                 'there': {'protocol': 'self', 'description': 'Also here.', 'run_as': USER}},
        target_groups={'all': ['here'], 'others': ['there']},
    )
    answer = await rig.run(target='there')
    assert answer['reason'] == "target 'there' is not allowed for sample.echo; allowed: here", answer


async def test_a_default_target_outside_the_group_is_denied_too(rig):
    """Verify that a call without a target is refused, never sent elsewhere, when `default_target` is not allowed."""
    rig.reload(
        targets={'here': rig.setup.config['targets']['here'],
                 'there': {'protocol': 'self', 'description': 'Also here.', 'run_as': USER}},
        target_groups={'all': ['here'], 'others': ['there']},
        command_overrides={'targets': {'commands': {'sample.echo': 'others'}}},
    )
    answer = await rig.run()
    assert answer['reason'] == "target 'here' is not allowed for sample.echo; allowed: there", answer


async def test_a_command_no_group_allows_is_denied(rig):
    """Verify that without a `default_group` or an override, a command may run nowhere."""
    config = dict(rig.setup.config)
    del config['default_group']
    rig.setup.write_config(config)
    rig.gate.config = parse_config(rig.setup.raw, rig.setup.paths)
    answer = await rig.run()
    assert answer['reason'] == 'no target group allows sample.echo', answer


async def test_the_active_jobs_limit(rig):
    """Verify that a token at its limit of active jobs is denied, saying how many are active, and others are not."""
    rig.reload(limits={'active_jobs_per_token': 2})
    for number in range(2):
        rig.launcher.on('start', proc(started(keeper=100 + number), hang=True))
        await rig.run(cmd='sample.slow', args={'seconds': 100}, request_key=f'slow-000{number}', wait_s=0)
    answer = await rig.run(request_key='slow-0002')
    assert answer['reason'] == 'the token has 2 active jobs, its limit; wait for one to end', answer
    rig.quick('ok')
    assert (await rig.run('other-client', request_key='slow-0002'))['decision'] == 'allowed', 'limits are per token'


async def test_a_validator_denial(rig):
    """Verify that a validator saying no denies the request with its reason."""
    answer = await rig.run(cmd='sample.checked', args={'name': 'db-primary'})
    assert (answer['decision'], answer['reason']) == ('denied', "name 'db-primary' is protected"), answer


async def test_validator_env_comes_from_the_servers_environment(rig):
    """Verify that the gate passes the server's own environment to the validator, for the names its pack lists."""
    rig.gate.environ = {'SAMPLE_PROTECTED': 'web'}
    answer = await rig.run(cmd='sample.checked', args={'name': 'web'})
    assert answer['reason'] == "name 'web' is protected", answer


async def test_a_validator_past_the_budget_denies_and_makes_no_running_job(rig, monkeypatch):
    """Verify that a validator still running when the budget runs out is stopped, and the request denied."""
    monkeypatch.setattr(gate_module, 'BUDGET_S', 1.0)
    path = rig.setup.paths.commands / 'sample' / 'checked' / 'check.py'
    path.write_text('import time\ntime.sleep(10)\n')
    rig.setup.lock()
    rig.reload(defaults={'validator_timeout_s': 30})
    answer = await rig.run(cmd='sample.checked', args={'name': 'web'})
    assert answer['reason'] == "validator did not finish within run_command's 30-second budget", answer
    assert not rig.launcher.calls, 'no job ran'


async def test_a_slow_connection_past_the_budget_answers_connecting(rig, monkeypatch):
    """Verify that a job whose channel is still opening when the budget runs out is `running` with `connecting`."""
    monkeypatch.setattr(gate_module, 'BUDGET_S', 0.5)
    rig.launcher.on('start', proc(2.0, started(), exit_frame()))
    answer = await rig.run(wait_s=30)
    assert (answer['status'], answer.get('connecting')) == ('running', True), answer
    final = await rig.gate.wait_job('agent-vm', job_id=answer['job_id'], wait_s=5)
    assert final['status'] == 'succeeded', 'the job is followed as usual once the channel opens'


async def test_no_log_no_run(rig):
    """Verify that a request whose audit line cannot be written is denied, and the failure reported on the console."""
    rig.gate.audit = AuditLog(rig.setup.storage / 'gone' / 'audit.log')
    answer = await rig.run()
    assert (answer['decision'], answer['reason']) == ('denied', 'the audit log could not be written'), answer
    assert any('audit log' in line for line in rig.console), rig.console
    assert not rig.launcher.calls, 'nothing ran'


async def test_a_resent_call_returns_the_same_job(rig):
    """Verify that the same call with the same key returns its job with `repeat`, and runs nothing again."""
    rig.quick('hi')
    first = await rig.run(request_key='restart-web-k3f9')
    again = await rig.run(request_key='restart-web-k3f9')
    assert again['job_id'] == first['job_id'] and again['repeat'] is True, again
    assert again['requested'].endswith('Z'), 'when it was requested is said'
    assert len(rig.launcher.of('start')) == 1, 'the command ran once'
    assert events(rig.setup.storage, 'repeat')[-1]['job'] == first['job_id'], 'a repeat is logged'


async def test_spacing_key_order_and_number_forms_never_matter(rig):
    """Verify that a resent call compares `args` as JSON values: key order, spacing and 2.0 for 2 are the same call."""
    rig.launcher.on('start', proc(started(), hang=True))
    first = await rig.run(cmd='sample.items', args={'items': ['a'], 'opts': {'verbose': True}},
                          request_key='same-call-1', wait_s=0)
    reordered = json.loads('{ "opts" : {"verbose": true}, "items" : ["a"] }')
    again = await rig.run(cmd='sample.items', args=reordered, request_key='same-call-1', wait_s=0)
    assert again['job_id'] == first['job_id'] and again['repeat'], 'key order and spacing never matter'
    rig.launcher.on('start', proc(started(keeper=200), hang=True))
    number = await rig.run(cmd='sample.slow', args={'seconds': 2}, request_key='same-call-2', wait_s=0)
    written = await rig.run(cmd='sample.slow', args={'seconds': 2.0}, request_key='same-call-2', wait_s=0)
    assert written['job_id'] == number['job_id'] and written['repeat'], 'a number equals itself however written'


async def test_a_key_reused_for_another_call_is_an_error_naming_the_job(rig):
    """Verify that a key used before for different `args`, `cmd` or `target` is an error naming that call's job."""
    rig.quick('hi')
    first = await rig.run(args={'text': 'hi'}, request_key='reused-key-1')
    for changes in ({'args': {'text': 'bye'}}, {'cmd': 'sample.slow', 'args': {'seconds': 1}}, {'target': 'here'}):
        error = await rig.error(request_key='reused-key-1', **changes)
        assert error.errors == [
            f"request_key: 'reused-key-1' was used for another call, job {first['job_id']}"], error.errors
    assert events(rig.setup.storage, 'key_conflict'), 'a conflict is logged'


async def test_true_is_never_1(rig):
    """Verify that a value of another type is another call."""
    rig.launcher.on('start', proc(started(), hang=True))
    await rig.run(cmd='sample.items', args={'items': ['a'], 'opts': {'verbose': True}}, request_key='types-0001',
                  wait_s=0)
    error = await rig.error(cmd='sample.items', args={'items': ['a'], 'opts': {'verbose': 1}}, request_key='types-0001')
    assert 'was used for another call' in error.errors[0], error.errors


async def test_an_error_frees_its_key_and_a_denial_keeps_it(rig):
    """Verify that a key whose call ended in an error is free again, while a denied call's key returns the denial."""
    await rig.error(args={'nope': 1}, request_key='first-try-1')
    rig.quick('hi')
    assert (await rig.run(request_key='first-try-1'))['decision'] == 'allowed', 'the key was freed by the error'
    denied = await rig.run(cmd='sample.nope', request_key='denied-key-1')
    again = await rig.run(cmd='sample.nope', request_key='denied-key-1')
    assert (again['job_id'], again['decision'], again['repeat']) == (denied['job_id'], 'denied', True), again


async def test_the_same_key_under_two_tokens_starts_two_jobs(rig):
    """Verify that a key belongs to the token's name."""
    rig.quick('a')
    rig.quick('b')
    first = await rig.run('agent-vm', request_key='shared-key-1')
    second = await rig.run('ci', request_key='shared-key-1')
    assert first['job_id'] != second['job_id'] and 'repeat' not in second, second


async def test_two_calls_with_one_key_at_once_start_one_job(rig):
    """Verify that a key is reserved in one step, so two identical calls sent together start one job."""
    rig.launcher.on('start', proc(0.2, started(), exit_frame()))
    first, second = await asyncio.gather(rig.run(request_key='together-1'), rig.run(request_key='together-1'))
    assert first['job_id'] == second['job_id'], (first, second)
    assert [first.get('repeat'), second.get('repeat')].count(True) == 1, 'one of them is the repeat'
    assert len(rig.launcher.of('start')) == 1, 'one job ran'


async def test_a_repeat_waits_for_the_first_calls_validator(rig):
    """Verify that a repeat arriving while the first call's validator runs waits for it and answers with its job."""
    path = rig.setup.paths.commands / 'sample' / 'checked' / 'check.py'
    path.write_text('import time\ntime.sleep(1)\n')
    rig.setup.lock()
    rig.quick('web')
    first = asyncio.create_task(rig.run(cmd='sample.checked', args={'name': 'web'}, request_key='slow-check-1'))
    await asyncio.sleep(0.2)
    again = await rig.run(cmd='sample.checked', args={'name': 'web'}, request_key='slow-check-1')
    assert again['job_id'] == (await first)['job_id'] and again['repeat'] is True, again


async def test_a_target_named_or_left_out_are_two_calls(rig):
    """Verify that a target named in one call and left out in the other are compared as sent."""
    rig.quick('x')
    await rig.run(request_key='target-key-1')
    error = await rig.error(request_key='target-key-1', target='here')
    assert 'was used for another call' in error.errors[0], error.errors


@pytest.mark.parametrize('key', [None, 'Restart-web', 'a' * 65, 'ab'])
async def test_a_bad_request_key_is_an_error(rig, key):
    """Verify that a missing key, or one breaking its rule, is an error and nothing else runs."""
    error = await rig.error(request_key=key)
    assert error.errors[0].startswith('request_key'), error.errors
    assert not rig.store.load_all(), 'no job'


async def test_a_manual_command_waits_for_approval(rig):
    """Verify that a manual command answers `pending` at once, whatever `wait_s` says, and is sent for approval."""
    answer = await rig.run(cmd='sample.manual', args={}, wait_s=30)
    assert (answer['decision'], answer['status']) == ('pending', 'pending_approval'), answer
    assert answer['reason'] == 'waiting for approval on the gate machine', answer['reason']
    assert rig.announced == [answer['job_id']], 'the request is sent to the channels'
    waited = await rig.gate.wait_job('agent-vm', job_id=answer['job_id'], wait_s=0)
    assert waited['status'] == 'pending_approval' and 'waited_s' in waited, waited


async def test_the_pending_reason_names_the_channels(rig):
    """Verify that a pending answer says where the request went."""
    rig.reload(approvals={'channels': {
        'telegram': {'bot_token': '1:A', 'chat_id': 5, 'allowed_users': [7]},
        'slack': {'bot_token': 'b', 'app_token': 'a', 'channel': 'C1', 'allowed_users': ['U1']}}})
    answer = await rig.run(cmd='sample.manual', args={})
    assert answer['reason'] == 'waiting for approval on Telegram, Slack or the gate machine', answer['reason']


async def test_an_override_can_make_a_command_manual_or_auto(rig):
    """Verify that the effective execution follows the overrides, and the log says an override set it."""
    rig.reload(command_overrides={'execution': {'packs': {'sample': 'manual'}, 'commands': {'sample.manual': 'auto'}}})
    assert (await rig.run(request_key='echo-0001'))['decision'] == 'pending', "the pack's override applies"
    rig.quick('approved')
    assert (await rig.run(cmd='sample.manual', args={}, request_key='manual-0001'))['decision'] == 'allowed', 'auto'
    assert events(rig.setup.storage, 'requested')[-1]['execution_override'] is True, 'the override is logged'


async def test_an_approved_job_runs(rig):
    """Verify that a job approved on the gate machine runs, and the decision is logged with who and where."""
    answer = await rig.run(cmd='sample.manual', args={})
    rig.quick('approved')
    outcome = await rig.gate.decide(answer['job_id'], True, who='shellgate', where='the gate machine',
                                    sudo_user='alice')
    assert outcome == 'approved', outcome
    final = await rig.gate.wait_job('agent-vm', job_id=answer['job_id'], wait_s=5)
    assert final['status'] == 'succeeded', final
    approved = events(rig.setup.storage, 'approved')[-1]
    assert (approved['by'], approved['where'], approved['sudo_user']) == ('shellgate', 'the gate machine', 'alice')
    assert rig.settled == [answer['job_id']], 'every message about it is edited'


async def test_a_rejected_job_carries_who_and_why(rig):
    """Verify that a rejection ends the job with who rejected it, where and their reason."""
    answer = await rig.run(cmd='sample.manual', args={})
    await rig.gate.decide(answer['job_id'], False, who='shellgate', where='the gate machine',
                          reason='not during business hours')
    final = await rig.gate.wait_job('agent-vm', job_id=answer['job_id'], wait_s=0)
    assert final['status'] == 'rejected' and final['lines'] == 0, final
    assert final['reason'] == 'rejected by shellgate on the gate machine: not during business hours', final['reason']


async def test_a_job_is_decided_once(rig):
    """Verify that a second decision changes nothing and says who decided first."""
    answer = await rig.run(cmd='sample.manual', args={})
    await rig.gate.decide(answer['job_id'], False, who='alice', where='telegram')
    outcome = await rig.gate.decide(answer['job_id'], True, who='bob', where='slack')
    assert outcome == 'already rejected by alice on telegram', outcome
    assert not rig.launcher.calls, 'nothing ran'


async def test_a_changed_command_is_not_run_after_approval(rig):
    """Verify that a job whose pack, execution or group changed while it waited ends `cancelled`, never running."""
    answer = await rig.run(cmd='sample.manual', args={})
    rig.reload(command_overrides={'targets': {'packs': {'sample': 'all'}}}, target_groups={'all': ['here']})
    path = rig.setup.paths.commands / 'sample' / 'manual' / 'command.yaml'
    path.write_text(path.read_text() + '\n')
    rig.setup.lock()
    await rig.gate.decide(answer['job_id'], True, who='alice', where='telegram')
    final = await rig.gate.wait_job('agent-vm', job_id=answer['job_id'], wait_s=0)
    assert (final['status'], final['reason']) == ('cancelled', 'the command changed while it waited for approval')
    assert not rig.launcher.calls, 'the changed command never ran'


async def test_a_group_whose_members_changed_still_runs(rig):
    """Verify that the target group is compared by its name, so changing its members is no change."""
    answer = await rig.run(cmd='sample.manual', args={})
    rig.reload(targets={'here': rig.setup.config['targets']['here'],
                        'there': {'protocol': 'self', 'description': 'x', 'run_as': USER}},
               target_groups={'all': ['here', 'there']})
    rig.quick('approved')
    await rig.gate.decide(answer['job_id'], True, who='alice', where='telegram')
    assert (await rig.gate.wait_job('agent-vm', job_id=answer['job_id'], wait_s=5))['status'] == 'succeeded'


async def test_an_unanswered_request_expires(rig):
    """Verify that a request nobody decides on in time ends as `expired`, and its messages are edited."""
    answer = await rig.run(cmd='sample.manual', args={})
    rig.clock.advance(30 * 60 + 1)
    await rig.gate.expire_due()
    final = await rig.gate.wait_job('agent-vm', job_id=answer['job_id'], wait_s=0)
    assert (final['status'], final['reason']) == ('expired', 'nobody approved or rejected it within 30 minutes')
    assert rig.settled == [answer['job_id']] and events(rig.setup.storage, 'expired'), 'edited and logged'
    assert await rig.gate.decide(answer['job_id'], True, who='alice', where='telegram') == 'already expired', 'dead'


async def test_the_agent_can_withdraw_a_waiting_request(rig):
    """Verify that `cancel_job` on a waiting job ends it `cancelled`, without `kill_confirmed`, editing its messages."""
    answer = await rig.run(cmd='sample.manual', args={})
    cancelled = await rig.gate.cancel_job('agent-vm', job_id=answer['job_id'])
    assert cancelled['status'] == 'cancelled' and 'kill_confirmed' not in cancelled, cancelled
    assert rig.settled == [answer['job_id']], 'its messages are edited'
    assert events(rig.setup.storage, 'withdrawn')[-1]['job'] == answer['job_id'], 'the withdrawal is logged'


async def test_cancel_job_stops_a_running_job(rig):
    """Verify that `cancel_job` answers once the job has ended, with `kill_confirmed`."""
    rig.launcher.on('start', proc(started(), data(out('working')), hang=True))
    rig.launcher.on('stop', proc(exit_frame(how='stopped', code=None, signal='TERM'), frame('STOP', 'keeper', '1')))
    answer = await rig.run(cmd='sample.slow', args={'seconds': 100}, wait_s=0)
    cancelled = await rig.gate.cancel_job('agent-vm', job_id=answer['job_id'])
    assert (cancelled['status'], cancelled['kill_confirmed'], cancelled['lines']) == ('cancelled', True, 1), cancelled
    assert 'tail' not in cancelled, 'cancel_job answers with no lines'


async def test_cancel_job_on_an_ended_job(rig):
    """Verify that a job that had already ended is left as it was, and the answer says so."""
    rig.quick('done')
    answer = await rig.run()
    cancelled = await rig.gate.cancel_job('agent-vm', job_id=answer['job_id'])
    assert (cancelled['status'], cancelled['already_ended']) == ('succeeded', True), cancelled


async def test_another_tokens_job_is_no_such_job(rig):
    """Verify that every job tool answers a job of another token exactly as an id that does not exist."""
    rig.quick('secret')
    answer = await rig.run('agent-vm')
    for call in (lambda job: rig.gate.wait_job('ci', job_id=job, wait_s=0),
                 lambda job: rig.gate.cancel_job('ci', job_id=job)):
        for job_id in (answer['job_id'], 'j-999999999999'):
            with pytest.raises(CallError) as caught:
                await call(job_id)
            assert caught.value.errors == [f"no such job '{job_id}'"], caught.value.errors
    for job_id in (answer['job_id'], 'j-999999999999'):
        with pytest.raises(CallError) as caught:
            rig.gate.read_output('ci', job_id=job_id, cursor=1)
        assert caught.value.errors == [f"no such job '{job_id}'"], caught.value.errors
    assert rig.gate.list_jobs('ci')['jobs'] == '', 'another token sees none of them'


async def test_a_new_token_of_the_same_name_takes_over_the_jobs(rig):
    """Verify that a job belongs to the token's name, so a replaced token keeps following its jobs."""
    rig.quick('mine')
    answer = await rig.run('agent-vm')
    waited = await rig.gate.wait_job('agent-vm', job_id=answer['job_id'], wait_s=0)
    assert waited['status'] == 'succeeded', 'jobs are found by the name the token holds'


async def test_read_output_and_search_output(rig):
    """Verify that `read_output` pages a job's lines and `search_output` finds matches in them."""
    rig.quick(*[f'{"E: broken" if n == 7 else "fine"} {n}' for n in range(1, 21)])
    answer = await rig.run()
    page = rig.gate.read_output('agent-vm', job_id=answer['job_id'], cursor=5, max_lines=3)
    assert page['text'] == '5  fine 5\n6  fine 6\n7  E: broken 7\n[end: line 7]' and page['cursor'] == 8, page
    tail = rig.gate.read_output('agent-vm', job_id=answer['job_id'], tail=2)
    assert tail['text'] == '19  fine 19\n20  fine 20\n[end: line 20]' and tail['done'] is True, tail
    found = rig.gate.search_output('agent-vm', job_id=answer['job_id'], pattern='e: BROKEN', ignore_case=True)
    assert found['matches'] == '7  E: broken 7\n[end: line 7]' and found['cursor'] == 21, found


async def test_wait_job_returns_when_the_job_ends(rig):
    """Verify that `wait_job` waits for the end, and then returns the final state and the last lines."""
    rig.launcher.on('start', proc(started(), data(out('one')), 0.3, data(out('two')), exit_frame(code=4)))
    answer = await rig.run(cmd='sample.slow', args={'seconds': 1}, wait_s=0)
    final = await rig.gate.wait_job('agent-vm', job_id=answer['job_id'], wait_s=5)
    assert (final['status'], final['exit_code'], final['lines']) == ('failed', 4, 2), final
    assert final['tail'] == '1  one\n2  two\n[end: line 2]', final['tail']


async def test_wait_job_returns_a_short_status_while_running(rig):
    """Verify that a running job gives its state, elapsed time, line count and quiet time, and no lines."""
    rig.launcher.on('start', proc(started(), data(out('one')), hang=True))
    answer = await rig.run(cmd='sample.slow', args={'seconds': 100}, wait_s=0)
    await asyncio.sleep(0.05)
    rig.clock.advance(12)
    status = await rig.gate.wait_job('agent-vm', job_id=answer['job_id'], wait_s=0)
    assert status == {'status': 'running', 'elapsed_s': 12, 'lines': 1, 'last_output_s_ago': 12}, status


async def test_list_jobs(rig):
    """Verify one line per job, newest first, with filters, a limit and `more`, and long values cut."""
    for number in range(7):
        rig.quick(f'{number}')
        await rig.run(args={'text': f'run {number}'}, request_key=f'list-key-{number}')
        rig.clock.advance(60)
    listed = rig.gate.list_jobs('agent-vm')
    lines = listed['jobs'].split('\n')
    assert len(lines) == 5 and listed['more'] is True, listed
    assert lines[0].split('  ')[1:5] == ['succeeded', 'sample.echo', 'here', '1m ago'], lines[0]
    assert lines[0].endswith('list-key-6  {"text":"run 6"}'), lines[0]
    assert len(rig.gate.list_jobs('agent-vm', limit=100)['jobs'].split('\n')) == 7, 'limit raises the count'
    assert len(rig.gate.list_jobs('agent-vm', since_m=3)['jobs'].split('\n')) == 3, 'since_m limits by time'
    assert rig.gate.list_jobs('agent-vm', statuses=['running'])['jobs'] == '', 'statuses filters'
    rig.quick('long')
    await rig.run(args={'text': 'x' * 5000}, request_key='long-value-1')
    line = rig.gate.list_jobs('agent-vm', limit=1)['jobs']
    assert '[cut: 5,000 characters]' in line and len(line) < 600, line


async def test_list_packs_and_list_commands(rig):
    """Verify the one-line listings, and that each command shows the state `run_command` would answer with."""
    packs = rig.gate.list_packs()['packs'].split('\n')
    assert packs == ['other  1 command  A second pack in the same repository.',
                     'sample  8 commands  Harmless commands that use every feature of a pack once.'], packs
    config = dict(rig.setup.config)
    del config['default_group']
    config['command_overrides'] = {'execution': {'commands': {'sample.echo': 'disabled'}},
                                   'targets': {'commands': {'sample.fail': 'all'}}}
    rig.setup.write_config(config)
    rig.gate.config = parse_config(rig.setup.raw, rig.setup.paths)
    listing = dict(line.split('  ', 1) for line in rig.gate.list_commands(pack='sample')['commands'].split('\n'))
    assert listing['sample.echo'] == 'disabled  disabled by local configuration', 'disabled comes before no-target'
    assert listing['sample.fail'] == 'auto  Print to both streams, then exit with the code given.', 'its own group'
    assert listing['sample.slow'] == 'no-target  no target group allows it', listing['sample.slow']
    assert sorted(listing) == ['sample.checked', 'sample.echo', 'sample.env', 'sample.fail', 'sample.group.nested',
                               'sample.items', 'sample.manual', 'sample.slow'], 'only the pack asked for'


async def test_list_commands_shows_refused_and_broken_first(rig):
    """Verify that a refused pack's commands show `refused` and a broken command `broken` with its first error line."""
    path = rig.setup.paths.commands / 'sample' / 'echo' / 'command.yaml'
    path.write_text(path.read_text().replace('execution: auto', 'execution: later'))
    listing = dict(line.split('  ', 1) for line in rig.gate.list_commands()['commands'].split('\n'))
    assert listing['sample.echo'] == 'refused  files no longer match packs.lock', listing['sample.echo']
    rig.setup.lock(local=True)
    listing = dict(line.split('  ', 1) for line in rig.gate.list_commands()['commands'].split('\n'))
    assert listing['sample.echo'] == 'broken  sample.echo: execution must be manual or auto', listing['sample.echo']
    assert listing['other.hello'].startswith('auto  '), 'every pack is listed when pack is left out'


async def test_list_commands_of_an_unknown_pack(rig):
    """Verify that an unknown `pack` is refused, naming the installed ones, with the hint."""
    with pytest.raises(CallError) as caught:
        rig.gate.list_commands(pack='lxd')
    assert caught.value.errors == ["pack: unknown pack 'lxd'; installed: other, sample"], caught.value.errors
    assert caught.value.hint, 'an unknown pack carries the hint'


async def test_describe_command(rig):
    """Verify that `describe_command` gives each command's details, its targets and its exact schema."""
    described = rig.gate.describe_command(cmds=['sample.slow', 'sample.manual'])['commands']
    slow = described[0]
    assert (slow['cmd'], slow['execution'], slow['timeout_s']) == ('sample.slow', 'auto', 3600), slow
    assert slow['targets'] == 'here (default)  This machine.', slow['targets']
    assert slow['args']['properties']['seconds']['maximum'] == 3600, 'the schema is sent exactly'
    assert described[1]['timeout_s'] == 600, "the instance's default applies when the command sets none"


async def test_describe_command_refuses_the_whole_call_for_an_unknown_name(rig):
    """Verify that an unknown name refuses the whole call, naming it, so a partial answer never looks complete."""
    with pytest.raises(CallError) as caught:
        rig.gate.describe_command(cmds=['sample.echo', 'sample.nope'])
    assert caught.value.errors == ["cmds: unknown command 'sample.nope'"], caught.value.errors


async def test_describe_command_of_broken_and_refused_commands(rig):
    """Verify that a broken command gives the loader's whole error, and a command of a refused pack says so."""
    rig.setup.lock(local=True)
    path = rig.setup.paths.commands / 'sample' / 'echo' / 'command.yaml'
    path.write_text(path.read_text().replace('execution: auto', 'execution: later') + 'colour: red\n')
    broken = rig.gate.describe_command(cmds=['sample.echo'])['commands'][0]
    assert broken == {'cmd': 'sample.echo', 'state': 'broken', 'error': (
        "sample.echo: unknown field 'colour' in command.yaml\nsample.echo: execution must be manual or auto")}, broken
    rig.setup.lock()
    path.write_text(path.read_text() + '\n')
    refused = rig.gate.describe_command(cmds=['sample.echo'])['commands'][0]
    assert refused == {'cmd': 'sample.echo', 'state': 'refused',
                       'reason': "pack 'sample' is refused: files no longer match packs.lock"}, refused


async def test_jobs_and_cancel_from_the_gate_machine(rig):
    """Verify that the gate machine sees every token's running and waiting jobs, and stops one as `cancel_job` does."""
    rig.launcher.on('start', proc(started(), hang=True))
    running = await rig.run('agent-vm', cmd='sample.slow', args={'seconds': 100}, wait_s=0)
    waiting = await rig.run('ci', cmd='sample.manual', args={})
    assert sorted(job.state.id for job in rig.gate.active()) == sorted([running['job_id'], waiting['job_id']])
    rig.launcher.on('stop', proc(exit_frame(how='stopped', code=None, signal='TERM'), frame('STOP', 'keeper', '1')))
    stopped = await rig.gate.cancel_from_gate(running['job_id'], sudo_user='alice')
    assert (stopped['status'], stopped['kill_confirmed']) == ('cancelled', True), stopped
    withdrawn = await rig.gate.cancel_from_gate(waiting['job_id'], sudo_user=None)
    assert withdrawn['status'] == 'cancelled', withdrawn
    final = await rig.gate.wait_job('agent-vm', job_id=running['job_id'], wait_s=0)
    assert final['reason'] == 'cancelled on the gate machine', final
    line = [entry for entry in events(rig.setup.storage, 'cancelled') if entry['job'] == running['job_id']][-1]
    assert line['sudo_user'] == 'alice', line


async def test_a_restart_cancels_waiting_jobs_and_follows_running_ones(rig, setup, launcher, clock):
    """Verify that at the next start, a waiting job ends `the server restarted` and a running job is followed on."""
    rig.launcher.on('start', proc(started(), hang=True))
    running = await rig.run(cmd='sample.slow', args={'seconds': 100}, wait_s=0, request_key='run-0001')
    waiting = await rig.run(cmd='sample.manual', args={}, request_key='wait-0001')
    await rig.runner.shutdown()
    again = GateRig(setup, launcher, clock)
    launcher.on('read', proc(exit_frame()))
    await again.gate.recover()
    final = await again.gate.wait_job('agent-vm', job_id=running['job_id'], wait_s=5)
    assert final['status'] == 'succeeded', final
    gone = await again.gate.wait_job('agent-vm', job_id=waiting['job_id'], wait_s=0)
    assert (gone['status'], gone['reason']) == ('cancelled', 'the server restarted'), gone
    assert again.settled == [waiting['job_id']], 'its messages are edited'


async def test_a_validator_sees_the_arguments_the_agent_sent(rig, tmp_path):
    """Verify that the arguments validated are exactly those the agent sent, which are also the ones logged and run."""
    seen = tmp_path / 'seen.json'
    path = rig.setup.paths.commands / 'sample' / 'checked' / 'check.py'
    path.write_text(textwrap.dedent(f"""
        import sys
        open({str(seen)!r}, 'w').write(sys.stdin.read())
    """))
    rig.setup.lock()
    rig.quick('web')
    await rig.run(cmd='sample.checked', args={'name': 'web'})
    assert json.loads(seen.read_text()) == {'name': 'web'}, seen.read_text()
    assert rig.launcher.of('start')[0].words[-1] == 'web', 'the same value runs'


def test_arguments_that_are_not_an_object_are_shown_as_compact_json():
    """Verify that arguments that are not an object, which a job line may still hold, are shown as compact JSON."""
    assert gate_module.shown_args(['a', 1]) == '["a",1]', 'a list is shown whole'
    assert gate_module.shown_args({'text': 'hi'}) == '{"text":"hi"}', 'an object is shown value by value'


async def test_a_repeat_that_waited_for_a_failed_call_gets_the_same_error(rig, monkeypatch):
    """Verify that a repeat arriving while the first call is still being checked gets that call's error, if it fails."""
    async def slow_refusal(*_args):
        await asyncio.sleep(0.05)
        raise CallError(['target: the check failed late'])

    monkeypatch.setattr(rig.gate, '_check_and_start', slow_refusal)
    first, second = await asyncio.gather(rig.error(request_key='late-error-1'), rig.error(request_key='late-error-1'))
    assert first is second, 'the repeat gets the very error the first call raised'
    assert first.errors == ['target: the check failed late'], first.errors


async def test_another_call_with_a_key_still_being_checked_is_a_conflict(rig):
    """Verify that a different call sent with a key whose first call is still being checked waits, then conflicts."""
    path = rig.setup.paths.commands / 'sample' / 'checked' / 'check.py'
    path.write_text('import time\ntime.sleep(0.5)\n')
    rig.setup.lock()
    rig.quick('web')
    first = asyncio.create_task(rig.run(cmd='sample.checked', args={'name': 'web'}, request_key='busy-key-1'))
    await asyncio.sleep(0.1)
    error = await rig.error(cmd='sample.checked', args={'name': 'db'}, request_key='busy-key-1')
    job_id = (await first)['job_id']
    assert error.errors == [f"request_key: 'busy-key-1' was used for another call, job {job_id}"], error.errors
    assert events(rig.setup.storage, 'key_conflict')[-1]['job'] == job_id, 'the conflict is logged'


async def test_a_manual_command_waits_even_with_no_channel_to_tell(rig):
    """Verify that with no approval channels at all, a manual command still waits, to be decided on the gate machine."""
    rig.gate.notify_approval = None
    rig.gate.settle_approval = None
    answer = await rig.run(cmd='sample.manual', args={})
    assert answer['status'] == 'pending_approval', answer
    assert await rig.gate.decide(answer['job_id'], False, who='shellgate', where='the gate machine') == 'rejected'
    assert rig.announced == [] and rig.settled == [], 'there was no channel to tell'


async def test_cancel_on_the_gate_machine_of_an_unknown_job(rig):
    """Verify that `shell-gate cancel` with an id that is no job is refused, naming it."""
    with pytest.raises(CallError) as caught:
        await rig.gate.cancel_from_gate('j-000000000bad', sudo_user=None)
    assert caught.value.errors == ["no such job 'j-000000000bad'"], caught.value.errors


async def test_a_stop_that_does_not_finish_in_time_ends_the_job_unconfirmed(rig, monkeypatch):
    """Verify that a cancel whose stop outlasts the budget ends the job `cancelled`, saying it may still run."""
    async def never(*_args):
        await asyncio.Event().wait()

    rig.launcher.on('start', proc(started(), hang=True))
    running = await rig.run(cmd='sample.slow', args={'seconds': 100}, wait_s=0)
    monkeypatch.setattr(rig.runner, 'stop', never)
    monkeypatch.setattr(gate_module, 'BUDGET_S', 2.05)
    answer = await rig.gate.cancel_job('agent-vm', job_id=running['job_id'])
    assert (answer['status'], answer['kill_confirmed']) == ('cancelled', False), answer
    expected = 'cancelled by the agent; the stop did not finish in time, so the command may still run'
    assert answer['reason'] == expected, answer['reason']


async def test_a_refused_pack_is_listed_with_its_reason(rig):
    """Verify that `list_packs` shows a pack the lock refuses, with why, next to the usable ones."""
    path = rig.setup.paths.commands / 'sample' / 'echo' / 'command.yaml'
    path.write_text(path.read_text() + '\n')
    packs = rig.gate.list_packs()['packs'].split('\n')
    assert packs == ['other  1 command  A second pack in the same repository.',
                     'sample  refused  files no longer match packs.lock'], packs


async def test_deciding_an_unknown_job_is_refused(rig):
    """Verify that approving an id that is no job is refused, naming it."""
    with pytest.raises(CallError) as caught:
        await rig.gate.decide('j-000000000bad', True, who='shellgate', where='the gate machine')
    assert caught.value.errors == ["no such job 'j-000000000bad'"], caught.value.errors


async def test_deciding_a_withdrawn_job_says_how_it_ended(rig):
    """Verify that an answer to a request the agent withdrew says the job was cancelled."""
    answer = await rig.run(cmd='sample.manual', args={})
    await rig.gate.cancel_job('agent-vm', job_id=answer['job_id'])
    assert await rig.gate.decide(answer['job_id'], True, who='alice', where='telegram') == 'already cancelled'


async def test_approving_a_command_since_removed_does_not_run_it(rig):
    """Verify that a request approved after its command was removed ends `cancelled`, and nothing runs."""
    answer = await rig.run(cmd='sample.manual', args={})
    shutil.rmtree(rig.setup.paths.commands / 'sample')
    rig.setup.lock()
    outcome = await rig.gate.decide(answer['job_id'], True, who='alice', where='telegram')
    assert outcome == 'approved, but the command changed while it waited for approval; it will not run', outcome
    assert rig.launcher.of('start') == [], 'nothing ran'


async def test_a_restart_leaves_ended_jobs_as_they_are(rig, setup, launcher, clock):
    """Verify that at the next start, a job that had already ended is neither followed nor changed."""
    rig.quick('done')
    ended = await rig.run()
    await rig.runner.shutdown()
    again = GateRig(setup, launcher, clock)
    await again.gate.recover()
    final = await again.gate.wait_job('agent-vm', job_id=ended['job_id'], wait_s=0)
    assert final['status'] == 'succeeded' and again.settled == [], final
    assert launcher.of('read') == [], 'an ended job is not followed'


async def test_another_call_waiting_on_a_key_whose_first_call_failed_runs_as_a_new_call(rig, monkeypatch):
    """Verify that a different call waiting on a key whose first call ended in an error is checked as a new call."""
    real = rig.gate._check_and_start  # pylint: disable=protected-access

    async def first_fails(token, call, fingerprint_text, arrival):
        if call['args'] == {'text': 'bad'}:
            await asyncio.sleep(0.05)
            raise CallError(['args.text: the check failed late'])
        return await real(token, call, fingerprint_text, arrival)

    monkeypatch.setattr(rig.gate, '_check_and_start', first_fails)
    rig.quick('good')
    failed, ran = await asyncio.gather(rig.error(args={'text': 'bad'}, request_key='shared-key-2'),
                                       rig.run(args={'text': 'good'}, request_key='shared-key-2'))
    assert failed.errors == ['args.text: the check failed late'], failed.errors
    assert ran['status'] == 'succeeded' and 'repeat' not in ran, ran


async def test_only_requests_past_their_time_expire(rig):
    """Verify that the upkeep ends a request older than `expire_after_min` and leaves a newer one waiting."""
    old = await rig.run(cmd='sample.manual', args={}, request_key='old-request-1')
    rig.clock.advance(20 * 60)
    new = await rig.run(cmd='sample.manual', args={}, request_key='new-request-1')
    rig.clock.advance(10 * 60 + 1)
    await rig.gate.expire_due()
    assert (await rig.gate.wait_job('agent-vm', job_id=old['job_id'], wait_s=0))['status'] == 'expired', 'past 30 min'
    waiting = await rig.gate.wait_job('agent-vm', job_id=new['job_id'], wait_s=0)
    assert waiting['status'] == 'pending_approval', 'a newer request still waits'
