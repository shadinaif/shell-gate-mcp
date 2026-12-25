"""Tests for the MCP tools: their schemas, the guidance and its sizes, and how every answer is sent."""
# pylint: disable=redefined-outer-name
import json

import pytest

from shell_gate.gate import HINT
from shell_gate.server.tools import INSTRUCTIONS, TOOLS, call_tool
from tests.helpers import PACK_REPO, events, proc, started
from tests.unit.rigs import GateRig

NAMES = ['list_packs', 'list_commands', 'describe_command', 'load_instructions', 'run_command', 'read_output',
         'search_output', 'wait_job', 'cancel_job', 'list_jobs']
CLIENTS = ['Claude', 'Cursor', 'Codex', 'VS Code', 'Copilot', 'Gemini', 'Windsurf']
FLOW = 'list_packs → list_commands(pack) → describe_command → run_command → wait_job'


@pytest.fixture
def rig(setup, launcher, clock):
    """Return a gate over the sample packs."""
    return GateRig(setup, launcher, clock)


async def call(rig, name, arguments, token='agent-vm'):
    """Call a tool and return whether it was an error and the decoded answer."""
    is_error, text = await call_tool(rig.gate, token, name, arguments)
    assert text == json.dumps(json.loads(text), separators=(',', ':'), ensure_ascii=False), 'compact JSON only'
    return is_error, json.loads(text)


def tool(name):
    """Return a tool's definition."""
    return next(item for item in TOOLS if item.name == name)


def closed(schema, where='input'):
    """Return every place in a schema where an object is not closed, or a property has no one-line description."""
    found = []
    if schema.get('type') == 'object':
        if schema.get('additionalProperties') is not False:
            found.append(where)
        for name, child in schema.get('properties', {}).items():
            description = child.get('description', '')
            if not description or '\n' in description:
                found.append(f'{where}.{name} description')
            found += closed(child, f'{where}.{name}')
    if schema.get('type') == 'array':
        found += closed(schema.get('items', {}), f'{where}[]')
    return found


def test_the_tools_are_these_ten():
    """Verify that the server has exactly these tools, and none that installs or changes a pack."""
    assert [item.name for item in TOOLS] == NAMES, [item.name for item in TOOLS]


@pytest.mark.parametrize('name', NAMES)
def test_every_schema_is_closed_and_described(name):
    """Verify that each input schema sets `additionalProperties: false` at every level and describes every field."""
    assert closed(tool(name).inputSchema) == [], closed(tool(name).inputSchema)


def test_the_schema_check_finds_an_open_object_and_a_missing_description():
    """Verify that the check above would catch an object left open and a field described badly, at any depth."""
    schema = {'type': 'object', 'additionalProperties': False, 'properties': {
        'items': {'type': 'array', 'description': 'Things.', 'items': {
            'type': 'object', 'properties': {'name': {'type': 'string', 'description': 'One\ntwo.'}}}},
    }}
    assert closed(schema) == ['input.items[]', 'input.items[].name description'], closed(schema)


@pytest.mark.parametrize('name', NAMES)
def test_no_tool_declares_an_output_schema_or_asks_to_be_loaded_upfront(name):
    """Verify that answers are text only, with no `outputSchema`, and no tool asks to be loaded upfront."""
    definition = tool(name)
    assert definition.outputSchema is None, f'{name} must not declare an outputSchema'
    meta = definition.meta or {}
    assert 'anthropic/alwaysLoad' not in meta, f'{name} must not ask to be loaded upfront'


@pytest.mark.parametrize('name', NAMES)
def test_tool_descriptions_hold_at_most_600_characters(name):
    """Verify that each tool description stays within 600 characters, so growth fails CI instead of costing quietly."""
    assert len(tool(name).description) <= 600, f'{name}: {len(tool(name).description)} characters'


def test_the_instructions_hold_at_most_2000_characters():
    """Verify the size of the instructions and that they carry the load-on-demand line for any client."""
    assert len(INSTRUCTIONS) <= 2000, len(INSTRUCTIONS)
    assert 'If your client loads tools on demand, load all of this server\'s tools in one search.' in INSTRUCTIONS
    assert 'list_packs' in INSTRUCTIONS and 'wait_job' in INSTRUCTIONS, 'the flow is in the instructions'


def test_the_hint_is_one_fixed_text_of_at_most_300_characters():
    """Verify that the hint is short and points to the full guide."""
    assert len(HINT) <= 300 and 'load_instructions' in HINT and FLOW.replace('(pack)', '') in HINT, HINT


def test_list_packs_says_to_call_it_first_with_the_flow():
    """Verify that `list_packs` begins with `Call this first` and gives the whole flow in one line."""
    description = tool('list_packs').description
    assert description.startswith('Call this first') and FLOW in description, description


def test_run_command_gives_the_one_rule_for_keys():
    """Verify that the rule for request keys sits in `run_command`'s description, and not in the instructions."""
    description = tool('run_command').description
    assert 'request_key' in description and 'list_jobs' in description, description
    assert 'succeeded' in description and 'pending_approval' in description, 'the check after a timeout is given'
    assert 'request_key' not in INSTRUCTIONS, 'the rule is never paid for twice'


def test_nothing_the_agent_reads_names_a_client():
    """Verify that the instructions, descriptions and hint name no client."""
    texts = [INSTRUCTIONS, HINT] + [item.description for item in TOOLS]
    texts += [json.dumps(item.inputSchema) for item in TOOLS]
    for text in texts:
        for client in CLIENTS:
            assert client not in text, f'{client} is named in {text[:80]!r}'


def test_the_test_packs_descriptions_are_short():
    """Verify that every description in the test packs is one line of at most 120 characters."""
    from shell_gate.yamlio import load_file  # pylint: disable=import-outside-toplevel
    for path in list(PACK_REPO.rglob('command.yaml')) + list(PACK_REPO.rglob('pack.yaml')):
        description = load_file(path)['description']
        assert len(description) <= 120 and '\n' not in description, f'{path}: {description!r}'


async def test_load_instructions_returns_the_instructions_word_for_word(rig):
    """Verify that `load_instructions` returns exactly what the server sends when a client connects."""
    is_error, answer = await call(rig, 'load_instructions', {})
    assert not is_error and answer == {'instructions': INSTRUCTIONS}, answer


async def test_a_successful_answer(rig):
    """Verify that a tool answers with one text block of compact JSON."""
    is_error, answer = await call(rig, 'list_packs', {})
    assert not is_error and answer['packs'].startswith('other  1 command'), answer


async def test_an_error_answer_carries_the_hint_when_the_agent_does_not_know_the_gate(rig):
    """Verify that `run_command(cmd="ls -la")` is an error with every problem and the hint."""
    is_error, answer = await call(rig, 'run_command', {'cmd': 'ls -la', 'args': {}, 'request_key': 'list-files-1'})
    assert is_error, 'a mistake in the call is an error'
    expected = "cmd: 'ls -la' is not a command name: a name has at least one dot, after its namespace"
    assert answer == {'errors': [expected],
                      'hint': HINT}, answer


async def test_a_denial_is_not_an_error(rig):
    """Verify that a denial answers normally, with its decision, reason and job id."""
    is_error, answer = await call(rig, 'run_command', {'cmd': 'sample.nope', 'args': {}, 'request_key': 'nope-0001'})
    assert not is_error and answer['decision'] == 'denied' and answer['job_id'].startswith('j-'), answer


@pytest.mark.parametrize(('name', 'arguments', 'error'), [
    ('wait_job', {'job_id': 'j-1', 'wait_s': 31}, 'wait_job wait_s must be at most 30'),
    ('run_command', {'cmd': 'sample.echo', 'args': {}, 'request_key': 'abcd', 'wait_s': 31},
     'run_command wait_s must be at most 30'),
    ('wait_job', {'job_id': 'j-1', 'timeout_s': 5}, "unknown argument 'timeout_s'; allowed: job_id, tail, wait_s"),
    ('wait_job', {}, 'job_id is required'),
    ('run_command', {'cmd': 'sample.echo', 'args': {}}, 'request_key is required'),
    ('read_output', {'job_id': 'j-1', 'cursor': 3, 'tail': 5}, 'cursor and tail cannot be given together'),
    ('read_output', {'job_id': 'j-1', 'max_lines': 3, 'tail': 5}, 'max_lines and tail cannot be given together'),
    ('read_output', {'job_id': 'j-1', 'max_lines': 1001}, 'max_lines must be at most 1000'),
    ('read_output', {'job_id': 'j-1', 'tail': 1001}, 'tail must be at most 1000'),
    ('read_output', {'job_id': 'j-1', 'cursor': 0}, 'cursor must be at least 1'),
    ('search_output', {'job_id': 'j-1', 'pattern': 'x', 'max_matches': 1001}, 'max_matches must be at most 1000'),
    ('search_output', {'job_id': 'j-1', 'pattern': ''}, 'pattern must not be empty'),
    ('list_jobs', {'limit': 101}, 'limit must be at most 100'),
    ('list_jobs', {'since_m': 86401}, 'since_m must be from 1 to 86400'),
    ('list_jobs', {'statuses': ['done']}, "statuses: unknown state 'done'; known: pending_approval, rejected, "
                                          'expired, denied, running, succeeded, failed, cancelled, timed_out, lost'),
    ('describe_command', {'cmds': []}, 'cmds must list 1 to 10 command names'),
    ('describe_command', {'cmds': [f'a.b{n}' for n in range(11)]}, 'cmds must list 1 to 10 command names'),
    ('run_command', {'cmd': 'sample.echo', 'args': '{"text": "hi"}', 'request_key': 'abcd'},
     'args must be an object, not a string holding JSON'),
    ('run_command', {'cmd': 'sample.echo', 'args': {}, 'request_key': 'abcd', 'tail': -1}, 'tail must be at least 0'),
    ('wait_job', {'job_id': 'j-1', 'wait_s': 'soon'}, 'wait_s must be a whole number'),
    ('wait_job', {'job_id': 'j-1', 'wait_s': True}, 'wait_s must be a whole number'),
    ('wait_job', {'job_id': 7}, 'job_id must be text'),
    ('search_output', {'job_id': 'j-1', 'pattern': 'x', 'ignore_case': 'yes'}, 'ignore_case must be true or false'),
    ('list_jobs', {'statuses': 'running'}, 'statuses must be a list of job states'),
    ('run_command', {'cmd': 'sample.echo', 'args': 'text=hi', 'request_key': 'abcd'}, 'args must be an object'),
    ('run_command', {'cmd': 'sample.echo', 'args': '["hi"]', 'request_key': 'abcd'}, 'args must be an object'),
    ('run_command', {'cmd': 'sample.echo', 'args': ['hi'], 'request_key': 'abcd'}, 'args must be an object'),
])
async def test_tool_arguments_are_checked_by_the_layer(rig, name, arguments, error):
    """Verify that each mistake in a tool's own arguments is an error with the layer's message, logged as a refusal."""
    is_error, answer = await call(rig, name, arguments)
    assert is_error and error in answer['errors'], answer
    refused = events(rig.setup.storage, 'refused_call')[-1]
    assert (refused['tool'], refused['token']) == (name, 'agent-vm') and error in refused['errors'], refused


async def test_every_tool_error_is_listed_at_once(rig):
    """Verify that several mistakes in one call come back together."""
    is_error, answer = await call(rig, 'read_output', {'job_id': 'j-1', 'cursor': 0, 'colour': 'red'})
    assert is_error and len(answer['errors']) == 2, answer


async def test_text_beyond_ascii_is_sent_as_it_is(rig):
    """Verify that the answer keeps Arabic text unescaped, as a test pins."""
    rig.quick('مرحبا')
    _, text = await call_tool(rig.gate, 'agent-vm', 'run_command',
                              {'cmd': 'sample.echo', 'args': {'text': 'مرحبا'}, 'request_key': 'arabic-0001'})
    assert 'مرحبا' in text and '\\u' not in text, text


async def test_a_job_tool_for_an_unknown_job(rig):
    """Verify that an unknown job id is an error naming it."""
    is_error, answer = await call(rig, 'wait_job', {'job_id': 'j-999', 'wait_s': 0})
    assert is_error and answer == {'errors': ["no such job 'j-999'"]}, answer


async def test_the_whole_flow_through_the_tools(rig):
    """Verify the calls an agent makes, in order: discover, describe, run, follow and read."""
    _, packs = await call(rig, 'list_packs', {})
    assert 'sample' in packs['packs'], packs
    _, commands = await call(rig, 'list_commands', {'pack': 'sample'})
    assert 'sample.slow  auto' in commands['commands'], commands
    _, described = await call(rig, 'describe_command', {'cmds': ['sample.slow']})
    assert described['commands'][0]['targets'] == 'here (default)  This machine.', described
    rig.launcher.on('start', proc(started(), hang=True))
    _, ran = await call(rig, 'run_command', {'cmd': 'sample.slow', 'args': {'seconds': 100}, 'request_key': 'slow-0001',
                                             'wait_s': 0})
    _, waited = await call(rig, 'wait_job', {'job_id': ran['job_id'], 'wait_s': 0, 'tail': 0})
    assert waited['status'] == 'running', waited
    _, listed = await call(rig, 'list_jobs', {'statuses': ['succeeded', 'running', 'pending_approval']})
    assert ran['job_id'] in listed['jobs'], listed
    _, page = await call(rig, 'read_output', {'job_id': ran['job_id']})
    assert page['text'] == '[end: no lines]' and page['done'] is False, page


@pytest.mark.parametrize('arguments', [['j-1'], 'j-1', None])
async def test_arguments_that_are_not_an_object_are_an_error(rig, arguments):
    """Verify that a call whose arguments are not an object is an error, rather than a crash."""
    is_error, answer = await call(rig, 'wait_job', arguments)
    assert is_error and answer == {'errors': ['arguments must be an object']}, answer


async def test_search_and_cancel_through_the_tools(rig):
    """Verify that `search_output` and `cancel_job` reach the gate and answer as it does."""
    rig.quick('alpha', 'beta')
    _, ran = await call(rig, 'run_command', {'cmd': 'sample.echo', 'args': {'text': 'hi'}, 'request_key': 'find-0001'})
    is_error, found = await call(rig, 'search_output', {'job_id': ran['job_id'], 'pattern': 'beta'})
    assert not is_error and found['matches'] == '2  beta\n[end: line 2]', found
    is_error, cancelled = await call(rig, 'cancel_job', {'job_id': ran['job_id']})
    assert not is_error and cancelled['already_ended'] is True, cancelled
