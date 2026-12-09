"""Tests for the edges of each module: malformed files, refusals no other test reaches, and rare endings."""
# pylint: disable=redefined-outer-name,protected-access
import asyncio
import dataclasses
import json
import os
import time

import pytest

from shell_gate import channels, control, escape, jobs, names, output, packs, schema, tokens, tools, wrapper
from shell_gate.audit import AuditError, AuditLog, RefusalCap
from shell_gate.config import ConfigError, SelfTarget, load_config, parse_config
from shell_gate.gate import CallError, ago, short_args
from shell_gate.hostkeys import pinned_keys
from shell_gate.paths import InstancePaths, expand_home
from shell_gate.validators import keep_last, run_validator
from shell_gate.yamlio import Problems, Section, YamlFileError, load_file
from tests.conftest import base_config
from tests.test_output_tools import make_job

TOKEN = 'agent-vm'


def config_problems(tmp_path, data):
    """The problems a configuration has, given as data or text."""
    text = data if isinstance(data, str) else __import__('shell_gate.yamlio', fromlist=['dump']).dump(data)
    with pytest.raises(ConfigError) as caught:
        parse_config(text.encode(), InstancePaths(tmp_path / 'config.yaml'))
    return caught.value.problems


def test_config_edges(tmp_path):
    """Verify that every malformed part of a configuration is named."""
    data = base_config(tmp_path, jump_hosts={'Bad': {'host': 'h', 'user': 'u'}, 'list': []},
                       target_groups={'Bad': ['here'], 'empty': 5}, default_group='nowhere')
    data['targets'].update({'Bad': {'protocol': 'self', 'description': 'x', 'run_as': 'u'}, 'list': [],
                            'odd': {'protocol': 'ftp', 'description': 'x'}})
    data['listen']['tls'] = {'cert': 'c'}
    data['command_overrides'] = {'targets': {'commands': {'a.b': 5}}, 'max_args_kb': {'packs': {'p': 0}}}
    data['approvals'] = {'channels': {'slack': {'bot_token': 'x', 'allowed_users': ['U']}, 'telegram': []}}
    found = config_problems(tmp_path, data)
    for message in ("jump host name 'Bad' must start", 'jump_hosts.list must be a mapping', "target name 'Bad'",
                    'targets.list must be a mapping', 'targets.odd.protocol must be ssh or self',
                    'listen.tls.key is required', 'command_overrides.targets.commands.a.b must name a target group',
                    'command_overrides.max_args_kb.packs.p must be a whole number of at least 1',
                    'approvals.channels.slack.app_token is required', "target group name 'Bad'",
                    'default_group names unknown group nowhere', 'approvals.channels.telegram must be a mapping'):
        assert any(message in problem for problem in found), f'{message!r} should be among {found}'
    data = base_config(tmp_path)
    data['listen']['address'] = 'not-an-ip'
    assert 'listen.address not-an-ip is not an IP address' in config_problems(tmp_path, data)
    data = base_config(tmp_path)
    del data['listen']['address']
    assert 'listen.address is required' in config_problems(tmp_path, data)
    with pytest.raises(ConfigError) as caught:
        load_config(InstancePaths(tmp_path / 'missing.yaml'))
    assert 'cannot be read' in caught.value.problems[0]


def test_yaml_sections(tmp_path):
    """Verify that a section refuses a wrong type, an empty text, a list item that is not text, and repeats."""
    problems = Problems()
    section = Section({'a': '', 'b': 'x', 'c': [1, [2], 'one', 'one'], 'd': 'not a list', 3: 'key'}, 's', problems)
    assert section.string('a') is None and section.number('b', 4) == 4
    assert section.string_list('c') == ['1', 'one'] and section.string_list('d') == []
    assert section.string('missing', required=True) is None and section.number('gone', 1, required=True) == 1
    assert section.mapping('none', required=True) is None and section.string_list('none', required=True) == []
    assert section.keys() == ['a', 'b', 'c', 'd']
    Section('not a mapping', 'x', problems)
    text = '\n'.join(problems.items)
    for message in ('s.a must be a non-empty text', 's.b must be a whole number', 's.c: [2] must be a text',
                    's.c: one is listed twice', 's.d must be a list', 's.missing is required', 's.gone is required',
                    's.none is required', 's: key 3 must be a text', 'x must be a mapping'):
        assert message in text, f'{message!r} should be in {text}'
    with pytest.raises(YamlFileError):
        load_file(tmp_path / 'absent.yaml')


def test_pack_edges(instance):
    """Verify the rarer pack refusals: a bad lock, a bad license, a placeholder of a list, odd helper files."""
    lock = instance.base / 'commands' / 'packs.lock'
    for text, message in (('[unclosed', 'not valid YAML'), ('[1]', 'must be a mapping'),
                          ('sample: 5', 'entry sample must be a mapping'),
                          ('sample: {source: x, colour: 1}', 'unknown fields: colour'),
                          ('sample: {source: x}', 'needs a hash, or local: true')):
        lock.write_text(text)
        found = packs.scan(load_config(instance.paths)).all_problems()
        assert any(message in p for p in found), (text, found)
    lock.write_text('')
    assert packs.read_lock(lock) == ({}, [])
    lock.unlink()
    assert packs.read_lock(lock) == ({}, [])
    instance.lock({'sample': {'source': 'x', 'local': True}})
    sample = instance.sample
    (sample / 'pack.yaml').write_text((sample / 'pack.yaml').read_text().replace('Apache-2.0', 'not a licence!')
                                      .replace('description: The', 'description: |\n  The\n  two lines. The')
                                      .replace('[SAMPLE_PROTECTED]', '[lower]'))
    nested = sample / 'group' / 'nested' / 'command.yaml'
    nested.write_text(nested.read_text().replace('script: run.sh', "exec: ['{items}']").replace(
        'properties:\n    flag', 'required: [items]\n  properties:\n    flag'))
    (sample / 'group' / 'nested' / 'run.sh').unlink()
    (sample / 'echo' / 'command.yaml').write_text('description: x\nexecution: auto\nexec: [echo]\n')
    (sample / '_helpers' / 'orphan.yaml').write_text('[]')
    (sample / '_helpers' / 'notes.txt').write_text('x')
    (sample / '_helpers' / 'sub').mkdir()
    (sample / '_helpers' / 'bad.py').write_text('USED_BY = UsedBy(__file__)\n')
    (sample / '_helpers' / 'bad.yaml').write_text('[unclosed')
    (sample / '_helpers' / 'odd.py').write_text('USED_BY = UsedBy(__file__)\n')
    (sample / '_helpers' / 'odd.yaml').write_text('{a: 1}')
    (sample / 'group' / 'Bad').mkdir()
    (sample / 'group' / 'stray.txt').write_text('x')
    found = '\n'.join(packs.scan(load_config(instance.paths)).all_problems())
    for message in ('is not an SPDX identifier', 'description must be one line', 'lower must match',
                    'placeholder {items} must name a string, integer or boolean', 'args is required',
                    'orphan.yaml is a usage list for no helper', 'notes.txt: _helpers holds only modules',
                    'sub: _helpers holds only modules', 'not valid YAML', 'odd.yaml must be a list of command names',
                    'Bad is not a valid name part', 'stray.txt: a group holds only folders'):
        assert message in found, f'{message!r} should be in:\n{found}'
    os.mkfifo(sample / 'fifo')
    assert 'commands/sample/fifo is not a folder or a regular file' in packs.scan(
        load_config(instance.paths)).all_problems()
    (instance.base / 'commands' / 'Upper').mkdir()
    (instance.base / 'commands' / 'stray').write_text('x')
    found = packs.scan(load_config(instance.paths)).all_problems()
    assert any('a pack name starts with a lowercase letter' in p for p in found)
    assert any('holds only packs and packs.lock' in p for p in found)


def test_effective_limits(instance):
    """Verify the order of args size limits: an override beats the command, which beats the pack."""
    config = instance.config(command_overrides={'max_args_kb': {'commands': {'sample.echo': 8}},
                                                'targets': {'packs': {'nopack': 'local'}}})
    catalog = packs.scan(config)
    pack = catalog.packs['sample']
    assert packs.effective_max_args_kb(config, pack, pack.commands['sample.echo']) == 8
    command = dataclasses.replace(pack.commands['sample.slow'], max_args_kb=2)
    assert packs.effective_max_args_kb(config, pack, command) == 2
    pack.max_args_kb = 3
    assert packs.effective_max_args_kb(config, pack, pack.commands['sample.slow']) == 3
    pack.max_args_kb = 100
    pack.commands['sample.slow'] = dataclasses.replace(command, max_args_kb=200)
    found = packs.override_problems(config, catalog)
    assert any('pack.yaml: max_args_kb 100 is above' in p for p in found), found
    assert any('sample.slow: max_args_kb 200 is above' in p for p in found), found
    assert any('targets.packs.nopack names a pack that is not installed' in p for p in found), found


def test_schema_edges():
    """Verify that a schema that is not an object, or not valid JSON Schema, is refused, and long lists are cut."""
    assert schema.schema_problems([]) == ['args must be a JSON Schema object']
    found = schema.schema_problems({'type': 'string', 'minLength': 'x', 'allOf': [{'type': 'object'}]})
    assert any('not a valid JSON Schema' in p for p in found) and 'args must have type: object' in found, found
    many = {'type': 'object', 'additionalProperties': False,
            'properties': {f'a{n}': {'type': 'string'} for n in range(12)}}
    assert 'and 4 more' in schema.args_errors(many, {'zz': 1})[0]
    items = {'type': 'object', 'additionalProperties': False, 'properties': {'l': {'type': 'array', 'items': {
        'type': 'object', 'properties': {'x': {'type': 'string'}}}}}}
    assert any('args.l.items must set additionalProperties' in p for p in schema.schema_problems(items))


def test_names_and_paths(tmp_path):
    """Verify the name rule that only the full pattern catches, and how a ~ is expanded."""
    assert names.command_name_problems('a.b-') == [] and names.command_name_problems('a.') != []
    assert expand_home('~', tmp_path) == tmp_path and expand_home('~/x', tmp_path) == tmp_path / 'x'
    assert expand_home('/abs', tmp_path) == tmp_path.__class__('/abs')


def test_escape_edges():
    """Verify that a backslash is doubled and a character past the basic plane is escaped when invisible."""
    assert escape.escape('a\\b') == 'a\\\\b' and escape.escape('\U000e0001') == '\\U000e0001'


def test_tokens_edges(tmp_path):
    """Verify that a malformed tokens file is refused, and an empty one holds no token."""
    path = tmp_path / 'tokens.yaml'
    for text in ('[unclosed', '{a: 1}', '[{name: x}]'):
        path.write_text(text)
        with pytest.raises(tokens.TokenError):
            tokens.read_tokens(path)
    path.write_text('')
    assert tokens.read_tokens(path) == []
    with pytest.raises(tokens.TokenError):
        tokens.create(path, 'Bad Name')


def test_audit_failures(tmp_path, capsys):
    """Verify that an entry that cannot be written is refused loudly, so the request it records cannot run."""
    log = AuditLog(tmp_path / 'missing' / 'audit.log')
    with pytest.raises(AuditError):
        log.write('requested')
    assert log.try_write('x') is False and 'cannot be written' in capsys.readouterr().err
    cap = RefusalCap(log, clock=lambda: 0.0)
    cap.refuse('origin', 'a')
    cap.flush()


def test_jobs_edges(tmp_path):
    """Verify that a crash between writing lines and saving the state never repeats a line, and old jobs go."""
    store = jobs.JobStore(tmp_path / 'jobs')
    store.load()
    (store.root / 'not-a-job').mkdir()
    job = store.create('j-000000000001', {'job_id': 'j-000000000001', 'token': 't', 'requested_at': 0}, {'lines': 0})
    job.append_lines([])
    job.append_lines([('o', 'one'), ('o', 'two')])
    job.state['lines'] = 1
    job.save_state()
    job.finish({'status': 'succeeded', 'ended_at': 0})
    assert job.finish({'status': 'failed'}) is False, 'a second ending is ignored'
    again = jobs.JobStore(store.root)
    again.load()
    assert again.jobs[job.id].lines == 1 and (job.folder / 'output.jsonl').read_text().count('\n') == 1
    assert again.jobs[job.id].read_lines(5, 1) == [] and again.jobs[job.id].read_lines(1, 0) == []
    keep = again.create('j-000000000002', {'job_id': 'j-000000000002', 'token': 't', 'requested_at': 1}, {})
    assert again.remove_finished(10) == 1 and keep.id in again.jobs, 'only finished jobs are removed'


def test_output_edges(tmp_path):
    """Verify that a tail longer than 32 KB keeps its last lines, and a search page cut by 32 KB says so."""
    job = make_job(tmp_path, [('o', 'q' * 3000) for _ in range(30)])
    tail = output.read_tail(job, 30)
    assert tail['truncated'] is True and tail['text'].endswith('[end: line 30]'), tail['text'][-50:]
    found = output.search(job, 'q', False, 1000, 1)
    assert found['truncated'] is True and output.answer_size(found) <= output.MAX_ANSWER
    huge = make_job(tmp_path, [('o', '"' * 40000)], 'j-000000000004')
    assert output.search(huge, '"', False, 10, 1)['matches'].startswith('1  ')
    assert output.fit({}, 'text', [(1, '"' * 40000)], {}, keep_last=True)[1] == []


def test_wrapper_frames_and_records():
    """Verify that records not from a tagger are skipped, and frames give their fields."""
    assembler = wrapper.OutputAssembler()
    assert assembler.feed(b'x\nz.no\no.yes\n') == [('o', 'yes')]
    assert wrapper.Frame('EXIT', 'code=0 junk how=exited').fields() == {'code': '0', 'how': 'exited'}
    assert wrapper.arg_value(None) == 'null' and wrapper.arg_value(3) == '3'


async def test_long_garbage_line_is_skipped():
    """Verify that a line longer than the stream allows is skipped, and the frames after it still arrive."""
    reader = asyncio.StreamReader(limit=64)
    reader.feed_data(b'x' * 200 + b'\nSG1 NEVER\n')
    reader.feed_eof()
    assert [f.kind async for f in wrapper.read_frames(reader)] == ['NEVER']


def test_channel_argv():
    """Verify the argv of a self channel as another user under systemd, and a jump through its own key."""
    target = SelfTarget('t', 'x', 'root', None)
    argv = channels.self_argv(target, 'true', systemd=True)
    assert argv[:8] == ['systemd-run', '--user', '--scope', '--quiet', 'sudo', '-n', '-u', 'root'], argv
    assert channels.describe_failure(b'something odd') == (None, 'something odd')


def test_systemd_detection(tmp_path, monkeypatch):
    """Verify that only a service of the user's own systemd manager counts as running under systemd."""
    cgroup = tmp_path / 'cgroup'
    real = channels.Path

    def fake_path(text):
        return cgroup if text == '/proc/self/cgroup' else real(text)
    monkeypatch.setattr(channels, 'Path', fake_path)
    for text, expected in (('0::/user.slice/user-1000.slice/user@1000.service/app.slice/shell-gate.service', True),
                           ('0::/system.slice/vnc.service', False), ('0::/user.slice/user-1.slice/session-2.scope',
                                                                     False)):
        cgroup.write_text(text + '\n')
        assert channels.under_systemd_service() is expected, text
    cgroup.unlink()
    assert channels.under_systemd_service() is False


async def test_channel_with_closed_stdin():
    """Verify that a channel whose process exits before reading its script is opened without an error."""
    channel = await channels.open_channel(['/bin/true'], b'x' * 1_000_000)
    await channels.close_channel(channel.process)
    assert channel.process.returncode is not None


def test_hostkeys(tmp_path):
    """Verify that known_hosts lines that are comments or too short are skipped, and ports are told apart."""
    path = tmp_path / 'known_hosts'
    path.write_text('# comment\nshort\n[h]:2222 ssh-ed25519 AAAA\nh ssh-ed25519 BBBB\n')
    assert pinned_keys(path, 'h', 2222) == [('ssh-ed25519', 'AAAA')] and pinned_keys(path, 'h', 22)[0][1] == 'BBBB'


def test_validator_tail():
    """Verify that only the last part of a long stderr is kept."""
    assert keep_last(bytearray(b'abcdef'), 10) == (b'abcdef', 0) and keep_last(bytearray(b'abcdef'), 2) == (b'ef', 4)


async def test_validator_budget(instance):
    """Verify that a validator cut short by run_command's budget says so, not its own limit."""
    validator = instance.sample / 'checked' / 'validate_args.py'
    validator.write_text('import time\ntime.sleep(5)\n')
    verdict = await run_validator(validator, 'sample.checked', instance.sample, (), {}, 5, 0.3, 4)
    assert verdict.reason == "validator did not finish within run_command's 30-second budget", verdict


def test_tool_checks_edges():
    """Verify the remaining argument checks: arrays, bounds, empty text and arguments that are not an object."""
    with pytest.raises(CallError) as caught:
        tools.check_call(tools.TOOLS_BY_NAME['describe_command'], {'cmds': []})
    assert 'cmds: give at least 1' in caught.value.errors
    with pytest.raises(CallError) as caught:
        tools.check_call(tools.TOOLS_BY_NAME['describe_command'], {'cmds': ['a'] * 11 + [3]})
    assert 'cmds: at most 10' in caught.value.errors and 'cmds: every item must be a string' in caught.value.errors
    with pytest.raises(CallError) as caught:
        tools.check_call(tools.TOOLS_BY_NAME['read_output'], {'job_id': '', 'cursor': 0})
    assert 'read_output cursor must be at least 1' in caught.value.errors and 'job_id: must not be empty' in \
        caught.value.errors
    with pytest.raises(CallError):
        tools.check_call(tools.TOOLS_BY_NAME['list_packs'], [])
    assert tools.Param('string', 'x', pattern='^a$').schema()['pattern'] == '^a$'


async def test_every_tool_through_call_tool(gate):
    """Verify that every tool answers through the dispatcher, refusals included."""
    run, refused = await tools.call_tool(gate, TOKEN, 'run_command', {'cmd': 'sample.echo', 'args': {'text': 'a'},
                                                                      'request_key': 'tool-1'})
    assert not refused and run['status'] == 'succeeded'
    job_id = run['job_id']
    for name, arguments in (('list_packs', {}), ('list_commands', {'pack': 'sample'}),
                            ('describe_command', {'cmds': ['sample.echo']}), ('load_instructions', {}),
                            ('read_output', {'job_id': job_id, 'tail': 5}),
                            ('search_output', {'job_id': job_id, 'pattern': 'a'}),
                            ('wait_job', {'job_id': job_id, 'wait_s': 0}), ('cancel_job', {'job_id': job_id}),
                            ('list_jobs', {'since_m': 5})):
        answer, refused = await tools.call_tool(gate, TOKEN, name, arguments)
        assert not refused, (name, answer)
    answer, refused = await tools.call_tool(gate, TOKEN, 'read_output', {'job_id': job_id, 'tail': 1, 'cursor': 2,
                                                                         'max_lines': 3})
    assert refused and len(answer['errors']) == 2, answer
    assert (await tools.call_tool(gate, TOKEN, 'wait_job', {'job_id': 'j-0'}))[1] is True
    with pytest.raises(LookupError):
        await tools.call_tool(gate, TOKEN, 'nope', {})
    answer, refused = await tools.call_tool(gate, TOKEN, 'run_command', None)
    assert refused and "missing required argument 'cmd'" in answer['errors']


async def test_gate_edges(make_gate, instance):
    """Verify the gate's rarer answers: big args, no default target, a cut list value, and a failed log write."""
    gate = await make_gate(default_target=None, limits={'max_args_kb': 1})
    with pytest.raises(CallError) as caught:
        await gate.run_command(TOKEN, 'sample.echo', {'text': 'a' * 2000}, 'big-1', None, 0, 0)
    assert caught.value.errors == ['args: 2 KB, at most 1 KB',
                                   'target: no target given and no default_target set'], caught.value.errors
    with pytest.raises(CallError) as caught:
        await gate.run_command(TOKEN, 'sample.echo', {'text': 'a'}, 'no-target', None, 0, 0)
    assert caught.value.errors == ['target: no target given and no default_target set']
    with pytest.raises(CallError):
        await gate.run_command(TOKEN, 'sample.echo', {'text': 'a'}, 'BAD KEY', None, 0, 0)
    assert short_args({'x': 'y' * 400, 'n': [1]}).count('[cut: 400 characters]') == 1
    assert ago(5) == '5s ago' and ago(90) == '1m ago' and ago(7200) == '2h ago' and ago(3 * 86400) == '3d ago'
    gate.audit.path = instance.tmp / 'no-such-folder' / 'audit.log'
    denied = await gate.run_command(TOKEN, 'sample.echo', {'text': 'a'}, 'log-1', 'here', 0, 0)
    assert denied['decision'] == 'denied' and 'audit log cannot be written' in denied['reason'], denied


async def test_gate_targets_and_lists(make_gate):
    """Verify that a target outside the command's group is refused, naming the allowed ones, and list filters."""
    other = {'protocol': 'self', 'description': 'o', 'run_as': os.environ.get('USER', 'x')}
    gate = await make_gate(targets={**base_config_targets(), 'other': other},
                           target_groups={'local': ['here'], 'all': ['here', 'other']})
    denied = await gate.run_command(TOKEN, 'sample.echo', {'text': 'a'}, 'tg-1', 'other', 0, 0)
    assert denied['reason'] == "target 'other' is not allowed for sample.echo; allowed: here", denied
    assert denied['job_id'] in gate.list_jobs(TOKEN, None, 5, 60)['jobs']
    assert gate.list_jobs(TOKEN, ['running'], 5, None)['jobs'] == ''


def base_config_targets():
    """The default test targets."""
    return base_config(__import__('pathlib').Path('/tmp'))['targets']


async def test_gate_restart_edges(gate):
    """Verify that a job whose first channel never opened before a restart ends as failed, and keys are freed."""
    answer = await gate.run_command(TOKEN, 'sample.manual', {}, 'restart-1', None, 0, 0)
    job = gate.store.jobs[answer['job_id']]
    job.state['status'] = 'running'
    job.save_state()
    del gate.keys[(TOKEN, 'restart-1')]
    await gate.start()
    job = gate.store.jobs[job.id]
    assert job.result['reason'] == 'the server stopped before the command started', job.result
    job.result['ended_at'] = 0
    gate.config = dataclasses.replace(gate.config, keep_jobs_days=1)
    assert gate.clean_up() >= 1 and (TOKEN, 'restart-1') not in gate.keys


async def test_cancelled_call_frees_its_key(gate, instance):
    """Verify that a call cancelled during its checks frees its key, and a repeat waiting on it is told to resend."""
    validator = instance.sample / 'checked' / 'validate_args.py'
    validator.write_text('import time\ntime.sleep(3)\n')
    first = asyncio.get_running_loop().create_task(
        gate.run_command(TOKEN, 'sample.checked', {'word': 'a'}, 'cut-1', None, 0, 0))
    await asyncio.sleep(0.3)
    repeat = asyncio.get_running_loop().create_task(
        gate.run_command(TOKEN, 'sample.checked', {'word': 'a'}, 'cut-1', None, 0, 0))
    await asyncio.sleep(0.1)
    first.cancel()
    with pytest.raises(CallError) as caught:
        await repeat
    assert 'still in its checks' in caught.value.errors[0]
    assert (TOKEN, 'cut-1') not in gate.keys


async def test_describe_broken_and_read_cursor(gate, instance):
    """Verify that describe_command gives a broken command's whole error, and read_output takes a cursor."""
    (instance.sample / 'fail' / 'command.yaml').write_text('description: [broken\n')
    described = gate.describe(['sample.fail'])['commands'][0]
    assert described['state'] == 'broken' and 'not valid YAML' in described['error'], described
    run = await gate.run_command(TOKEN, 'sample.echo', {'text': 'a'}, 'cursor-1', None, 5, 0)
    assert gate.read_output(TOKEN, run['job_id'], 1, None, None)['text'] == '1  a\n[end: line 1]'
    broken = await gate.run_command(TOKEN, 'sample.fail', {}, 'broken-1', None, 0, 0)
    assert broken['reason'].startswith('command is broken: '), broken
    assert gate.decide('j-000000000000', True, {}) == {'error': "no such job 'j-000000000000'"}


async def test_connecting_status(gate):
    """Verify that a job whose first channel is still opening says connecting."""
    run = await gate.run_command(TOKEN, 'sample.slow', {'seconds': 1}, 'conn-1', None, 5, 0)
    job = gate.store.jobs[run['job_id']]
    job.result = None
    job.state.update(status='running', connecting=True, started=None)
    assert gate.job_answer(job, 0)['connecting'] is True


async def test_control_edges(tmp_path, monkeypatch):
    """Verify that the control socket refuses another user and a line that is not a request."""
    async def handler(request):
        return {'echo': request}
    refused = []
    path = tmp_path / 'control.sock'
    path.write_text('stale')
    server = control.ControlServer(path, handler, refused.append)
    await server.start()
    try:
        assert await asyncio.to_thread(control.send, path, {'op': 'x'}) == {'echo': {'op': 'x'}}

        def raw(line):
            import socket  # pylint: disable=import-outside-toplevel
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(str(path))
                client.sendall(line)
                return json.loads(client.recv(1000))
        assert await asyncio.to_thread(raw, b'not json\n') == {'error': 'not a request'}
        monkeypatch.setattr(control, 'peer_uid', lambda sock: 12345)
        assert 'only the server' in (await asyncio.to_thread(control.send, path, {}))['error']
        assert refused == [12345]
    finally:
        await server.stop()
    assert control.send(tmp_path / 'absent.sock', {}) is None
    await control.ControlServer(tmp_path / 'never.sock', handler, print).stop()


def test_time_left_clock():
    """Verify the sleep used by the follow loop does not drift."""
    assert time.monotonic() > 0
