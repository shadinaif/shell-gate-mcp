"""The MCP tools the agent sees: their schemas, the guidance, the layer's own checks of their arguments."""
import json
from typing import Any

from mcp import types

from shell_gate.gate import HINT, CallError, Gate
from shell_gate.jobs import STATES
from shell_gate.output import dumps

INSTRUCTIONS = (
    'shell-gate runs named commands from installed packs on servers set up for them, and nothing else: use it '
    'whenever the work needs one of those servers.\n'
    'Flow: list_packs → list_commands(pack=...) → describe_command(cmds=[...]) → run_command → wait_job.\n'
    '- Start with list_packs, then list the commands of the one pack you need.\n'
    '- describe_command gives each command\'s exact arguments, its timeout_s and the targets it may run on; leave '
    'target out to use the one marked (default).\n'
    '- run_command answers with a job id. Follow a job that has not ended with wait_job until it ends; read more of '
    'its output with read_output or search_output.\n'
    '- decision pending means a person is deciding: keep following the job with wait_job, and do not ask again.\n'
    '- A denial is final: tell the person its reason, and never reword a call to get around it.\n'
    '- An error is a mistake in the call: fix what it names and call again.\n'
    '- When a command you need is missing, denied or rejected, or the right one is unclear, stop and ask the person.\n'
    "If your client loads tools on demand, load all of this server's tools in one search."
)


def _int(description: str, minimum: int, maximum: int | None = None) -> dict[str, Any]:
    """Return the schema of a whole-number argument.

    Args:
        description: What the argument is, as the client reads it.
        minimum: The smallest value allowed.
        maximum: The largest value allowed; None sets no top.

    Returns:
        The schema.
    """
    schema: dict[str, Any] = {'type': 'integer', 'description': description, 'minimum': minimum}
    if maximum is not None:
        schema['maximum'] = maximum
    return schema


def _text(description: str) -> dict[str, Any]:
    """Return the schema of a text argument.

    Args:
        description: What the argument is, as the client reads it.

    Returns:
        The schema.
    """
    return {'type': 'string', 'description': description}


def _schema(properties: dict[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    """Return a tool's input schema, which refuses arguments it does not name.

    Args:
        properties: The schema of each argument, by name.
        required: The arguments that must be given.

    Returns:
        The schema.
    """
    schema: dict[str, Any] = {'type': 'object', 'additionalProperties': False, 'properties': properties}
    if required:
        schema['required'] = list(required)
    return schema


JOB_ID = _text('The job id an earlier answer gave, such as j-3f9a1c2b7d4e.')
TAIL = _int('How many of the last lines to return, from 0 to 1000; 20 when left out.', 0, 1000)
WAIT = _int('How long to wait for the job to end, from 0 to 30 seconds.', 0, 30)

SPECS: dict[str, tuple[str, dict[str, Any]]] = {
    'list_packs': (
        'Call this first: list every installed pack, one line each, with how many commands it has. Flow: '
        'list_packs → list_commands(pack) → describe_command → run_command → wait_job.',
        _schema({}),
    ),
    'list_commands': (
        'List the commands of the pack list_packs named, one line each: name, state and description. The state is '
        'auto or manual, or refused, broken, disabled or no-target when run_command would refuse it.',
        _schema({'pack': _text('The pack whose commands to list, as list_packs names it; leave out for every pack.')}),
    ),
    'describe_command': (
        'Describe up to 10 commands: description, execution, timeout_s, the targets each may run on, one line each '
        'with the default marked, and the exact JSON Schema of its args. An unknown name refuses the whole call.',
        _schema({'cmds': {'type': 'array', 'items': {'type': 'string'}, 'minItems': 1, 'maxItems': 10,
                          'description': 'The full names of 1 to 10 commands, such as lxd.restart-instance.'}},
                ('cmds',)),
    ),
    'load_instructions': (
        "Return this server's full guide, word for word: call it when an answer's hint sends you here, or when you "
        'lack the details of how to use the gate.',
        _schema({}),
    ),
    'run_command': (
        'Run a command: answers with job_id, decision (allowed, pending or denied) and, as wait_job does, the final '
        'state and last lines, or the running status. request_key names one action: write a new one for every new '
        'action, asking again included, and resend the same key only when resending the same call after a timeout '
        'or a dropped connection. After a timeout, first check '
        'list_jobs(statuses=["succeeded", "running", "pending_approval"]).',
        _schema({
            'cmd': _text('The full name of the command, such as lxd.restart-instance.'),
            'args': {'description': "The command's arguments, as an object matching describe_command's schema."},
            'request_key': _text('4 to 64 lowercase letters, digits and hyphens naming this one action, such as '
                                 'restart-web-k3f9.'),
            'target': _text('The target to run on, as describe_command lists it; leave out for the default.'),
            'wait_s': _int('How long to wait for the job to end, from 0 to 30 seconds; 5 when left out.', 0, 30),
            'tail': TAIL,
        }, ('cmd', 'args', 'request_key')),
    ),
    'read_output': (
        "Read a job's output from line cursor on, 100 lines unless max_lines says otherwise, or its last tail lines. "
        'Each line starts with its number, then a space for stdout or ! for stderr; [cut: N bytes] marks a line cut '
        'at 4 KB. A block without its [end: line N] was cut on the way: read again from the last line seen. '
        'truncated means the answer reached 32 KB; carry on from cursor.',
        _schema({
            'job_id': JOB_ID,
            'cursor': _int('The first line to return, from 1.', 1),
            'max_lines': _int('How many lines to return, from 1 to 1000; 100 when left out.', 1, 1000),
            'tail': _int('Return the last lines instead, from 0 to 1000; not with cursor or max_lines.', 0, 1000),
        }, ('job_id',)),
    ),
    'search_output': (
        "Find the lines of a job's output that hold a plain text, never a regular expression, each with its line "
        'number. truncated means there is more: search again from cursor. Read around a match with read_output.',
        _schema({
            'job_id': JOB_ID,
            'pattern': _text('The plain text to look for.'),
            'ignore_case': {'type': 'boolean', 'description': 'Match regardless of case.'},
            'max_matches': _int('How many matches to return, from 1 to 1000; 100 when left out.', 1, 1000),
            'cursor': _int('The first line to search, from 1.', 1),
        }, ('job_id', 'pattern')),
    ),
    'wait_job': (
        'Wait until a job ends or wait_s passes, 30 seconds at most. While it runs: its status, elapsed_s, lines and '
        'last_output_s_ago, with connecting or reconnecting while its channel opens; pending_approval while a person '
        'decides. Once ended: its final state and last 20 lines, or tail lines. wait_s=0 checks without waiting.',
        _schema({'job_id': JOB_ID, 'wait_s': _int('How long to wait, from 0 to 30 seconds; 30 when left out.', 0, 30),
                 'tail': TAIL}, ('job_id',)),
    ),
    'cancel_job': (
        'Stop a running job, or withdraw one waiting for approval, and answer with its final state. kill_confirmed '
        'says whether the command was seen to end; already_ended means there was nothing to stop.',
        _schema({'job_id': JOB_ID}, ('job_id',)),
    ),
    'list_jobs': (
        'List your recent jobs, newest first, one line each: id, state, command, target, when, request key and '
        'arguments. Use it to find a job again, such as after a timeout. more says whether there are older ones.',
        _schema({
            'statuses': {'type': 'array', 'items': {'type': 'string', 'enum': list(STATES)},
                         'description': 'Only jobs in these states.'},
            'limit': _int('How many jobs to list, from 1 to 100; 5 when left out.', 1, 100),
            'since_m': _int('Only jobs requested in the last this many minutes, from 1 to 86400.', 1, 86400),
        }),
    ),
}

TOOLS = [types.Tool(name=name, description=description, inputSchema=schema)
         for name, (description, schema) in SPECS.items()]
RANGES = {
    'wait_s': (0, 30), 'tail': (0, 1000), 'max_lines': (1, 1000), 'cursor': (1, None), 'max_matches': (1, 1000),
    'limit': (1, 100),
}


def _number_errors(tool: str, key: str, value: Any) -> list[str]:
    """Return what is wrong with a whole-number argument, if anything.

    Args:
        tool: The tool called, which some messages name.
        key: The argument name, which sets the range allowed.
        value: The value given.

    Returns:
        The error, or none when the value is good.
    """
    if not isinstance(value, int) or isinstance(value, bool):
        return [f'{key} must be a whole number']
    if key == 'since_m':
        return [] if 1 <= value <= 86400 else ['since_m must be from 1 to 86400']
    low, high = RANGES[key]
    if value < low:
        return [f'{key} must be at least {low}']
    if high is not None and value > high:
        return [f'{tool} wait_s must be at most 30' if key == 'wait_s' else f'{key} must be at most {high}']
    return []


def check_call(tool: str, arguments: Any) -> list[str]:
    """Return every mistake in a tool's own arguments, in the layer's words.

    Args:
        tool: The tool called; it must be one the server lists.
        arguments: The arguments as the client sent them.

    Returns:
        At most 10 errors; none when the arguments are good.
    """
    if not isinstance(arguments, dict):
        return ['arguments must be an object']
    schema = SPECS[tool][1]
    properties = schema['properties']
    errors = [f"unknown argument '{key}'; allowed: {', '.join(sorted(properties))}"
              for key in arguments if key not in properties]
    errors += [f'{key} is required' for key in schema.get('required', []) if key not in arguments]
    for key, value in arguments.items():
        if key not in properties:
            continue
        kind = properties[key].get('type')
        if kind == 'integer':
            errors += _number_errors(tool, key, value)
        elif kind == 'string' and not isinstance(value, str):
            errors.append(f'{key} must be text')
        elif kind == 'boolean' and not isinstance(value, bool):
            errors.append(f'{key} must be true or false')
        elif key == 'cmds' and not (isinstance(value, list) and 1 <= len(value) <= 10 and
                                    all(isinstance(item, str) for item in value)):
            errors.append('cmds must list 1 to 10 command names')
        elif key == 'statuses':
            if not isinstance(value, list):
                errors.append('statuses must be a list of job states')
            else:
                errors += [f"statuses: unknown state '{item}'; known: {', '.join(STATES)}"
                           for item in value if item not in STATES]
        elif key == 'args' and not isinstance(value, dict):
            errors.append(_args_error(value))
    if tool == 'search_output' and arguments.get('pattern') == '':
        errors.append('pattern must not be empty')
    if tool == 'read_output' and 'tail' in arguments:
        errors += [f'{key} and tail cannot be given together' for key in ('cursor', 'max_lines') if key in arguments]
    return errors[:10]


def _args_error(value: Any) -> str:
    """Return why `args` is refused when it is not an object.

    Args:
        value: The `args` value given.

    Returns:
        The error.
    """
    if isinstance(value, str):
        try:
            if isinstance(json.loads(value), dict):
                return 'args must be an object, not a string holding JSON'
        except ValueError:
            pass
    return 'args must be an object'


async def _dispatch(gate: Gate, token: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Run a tool whose arguments passed the check, and return its answer.

    Args:
        gate: The gate that runs the calls.
        token: The name of the token the call came with.
        tool: The tool called.
        arguments: The checked arguments.

    Returns:
        The tool's answer.
    """
    if tool == 'list_packs':
        return gate.list_packs()
    if tool == 'list_commands':
        return gate.list_commands(pack=arguments.get('pack'))
    if tool == 'describe_command':
        return gate.describe_command(cmds=arguments['cmds'])
    if tool == 'load_instructions':
        return {'instructions': INSTRUCTIONS}
    if tool == 'run_command':
        return await gate.run_command(token, **arguments)
    if tool == 'read_output':
        return gate.read_output(token, **arguments)
    if tool == 'search_output':
        return gate.search_output(token, **arguments)
    if tool == 'wait_job':
        return await gate.wait_job(token, **arguments)
    if tool == 'cancel_job':
        return await gate.cancel_job(token, **arguments)
    return gate.list_jobs(token, **arguments)


async def call_tool(gate: Gate, token: str, tool: str, arguments: Any) -> tuple[bool, str]:
    """Run a tool and return whether it was an error, and its one text block of compact JSON.

    Args:
        gate: The gate that runs the calls.
        token: The name of the token the call came with.
        tool: The tool called.
        arguments: The arguments as the client sent them, not yet checked.

    Returns:
        Whether the answer is an error, and the answer as compact JSON.

    Raises:
        ValueError: When the tool is not one the server lists.
    """
    if tool not in SPECS:
        raise ValueError(f'unknown tool {tool}')
    errors = check_call(tool, arguments)
    if errors:
        gate.audit.try_write('refused_call', tool=tool, token=token, errors=errors, arguments=arguments)
        return True, dumps({'errors': errors})
    try:
        return False, dumps(await _dispatch(gate, token, tool, arguments))
    except CallError as error:
        answer: dict[str, Any] = {'errors': error.errors}
        if error.hint:
            answer['hint'] = HINT
        return True, dumps(answer)
