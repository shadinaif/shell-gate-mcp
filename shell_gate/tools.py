"""The MCP tools the agent sees: their schemas, their descriptions, the instructions, and how each call is checked."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from shell_gate.gate import CallError, Gate
from shell_gate.jobs import STATES

INSTRUCTIONS = (
    'shell-gate runs named commands from installed packs on servers the engineer set up, after checking every '
    'call. It is the way to act on those servers; you never get a shell.\n'
    'Flow: list_packs → list_commands(pack=...) → describe_command(cmds=[...]) → run_command '
    '→ wait_job.\n'
    '- Start with list_packs, then list_commands with only the pack you need.\n'
    '- describe_command gives each command\'s arguments, its exact schema and the targets it may run on, the '
    'default marked; leave target out to use the default.\n'
    '- run_command answers with a job_id. Follow the job with wait_job until it ends; read_output and '
    'search_output read more of its output.\n'
    '- decision pending means a person is deciding: keep waiting with wait_job, and never ask again while it '
    'waits.\n'
    '- A denial is final: never rephrase or split a call to get around it.\n'
    '- Stop and ask the person when the command you need does not exist, is denied, or a job fails in a way you '
    'cannot explain.\n'
    'If your client loads tools on demand, load all of this server\'s tools in one search.'
)

LINES_HELP = ('Each line starts with its number; ! after it marks stderr; [cut: N bytes] marks a line cut at 4 KB. '
              'A block ends with [end: line N]; when that is missing the answer was cut on its way to you, so read '
              'again from the last line number you saw.')


@dataclass(frozen=True)
class Param:
    """One argument of a tool: its JSON type, bounds and description."""

    kind: str
    description: str
    required: bool = False
    minimum: int | None = None
    maximum: int | None = None
    min_items: int | None = None
    max_items: int | None = None
    enum: tuple[str, ...] | None = None
    pattern: str | None = None

    def schema(self) -> dict[str, Any]:
        """The JSON Schema of this argument."""
        result: dict[str, Any] = {'description': self.description}
        if self.kind == 'array':
            items: dict[str, Any] = {'type': 'string'}
            if self.enum:
                items['enum'] = list(self.enum)
            result.update(type='array', items=items)
            if self.min_items is not None:
                result['minItems'] = self.min_items
            if self.max_items is not None:
                result['maxItems'] = self.max_items
        else:
            result['type'] = self.kind
        if self.minimum is not None:
            result['minimum'] = self.minimum
        if self.maximum is not None:
            result['maximum'] = self.maximum
        if self.pattern is not None:
            result['pattern'] = self.pattern
        return result


JOB_ID = Param('string', 'The job id that run_command returned, such as j-0142.', required=True)
TAIL = Param('integer', 'How many last lines to return, 0 to 1,000; 20 when left out.', minimum=0, maximum=1000)


@dataclass(frozen=True)
class Tool:
    """One MCP tool."""

    name: str
    description: str
    params: dict[str, Param]

    def input_schema(self) -> dict[str, Any]:
        """The closed input schema the client sees."""
        return {
            'type': 'object',
            'additionalProperties': False,
            'properties': {name: param.schema() for name, param in self.params.items()},
            'required': [name for name, param in self.params.items() if param.required],
        }


TOOLS = (
    Tool('list_packs',
         'Call this first. Lists every installed pack, one line each: its name, how many commands it has, and its '
         'description. Flow: list_packs → list_commands(pack) → describe_command → run_command '
         '→ wait_job.', {}),
    Tool('list_commands',
         'Lists the commands of one pack, one line each: name, state and description. Pass the pack that '
         'list_packs named. The state is auto (runs at once) or manual (a person approves it), or refused, broken, '
         'disabled or no-target, which run_command refuses.',
         {'pack': Param('string', 'A pack name from list_packs; left out, every pack is listed.')}),
    Tool('describe_command',
         'Describes up to 10 commands in one call: description, execution, timeout_s, the targets each may run on '
         'with the default marked, and the exact argument schema run_command checks. Describe every command a task '
         'needs at once.',
         {'cmds': Param('array', 'Full command names, such as lxd.restart-instance; 1 to 10.', required=True,
                        min_items=1, max_items=10)}),
    Tool('load_instructions',
         "Returns this server's full guide, word for word. Call it when an answer's hint sends you here, or "
         'whenever you lack the details of how to use the gate.', {}),
    Tool('run_command',
         'Runs a command on a target. Answers with job_id, decision (allowed, pending or denied, with a reason) and '
         'the job after up to wait_s seconds. request_key names this one action, such as restart-web-k3f9: use a '
         'new key for every new action, asking again after a rejected, expired, cancelled or denied answer '
         'included; reuse a key only to resend the same call after a timeout or a dropped connection. After a '
         'timeout, first check list_jobs(statuses=["succeeded","running","pending_approval"]).',
         {'cmd': Param('string', 'The full command name, such as lxd.restart-instance.', required=True),
          'args': Param('object', "The command's arguments, as describe_command's schema gives them; {} for none.",
                        required=True),
          'request_key': Param('string', 'Your name for this action: 4-64 lowercase letters, digits, hyphens.',
                               required=True),
          'target': Param('string', 'A target from describe_command; left out, the default target.'),
          'wait_s': Param('integer', 'Seconds to wait for the job to end, 0 to 30; 5 when left out.',
                          minimum=0, maximum=30),
          'tail': TAIL}),
    Tool('read_output',
         "Reads a job's output from line cursor (1 by default), 100 lines unless max_lines (up to 1,000), or its "
         'last tail lines. ' + LINES_HELP + ' cursor is where to carry on; done means the job ended and all is '
         'read; truncated means 32 KB came first.',
         {'job_id': JOB_ID,
          'cursor': Param('integer', 'The first line to return, from 1.', minimum=1),
          'max_lines': Param('integer', 'How many lines, 1 to 1,000; 100 when left out.', minimum=1, maximum=1000),
          'tail': Param('integer', 'Return the last N lines instead, 0 to 1,000.', minimum=0, maximum=1000)}),
    Tool('search_output',
         "Finds the lines of a job's output that contain pattern, plain text and never a regular expression, from "
         'line cursor on, each with its line number; ! marks stderr. When truncated is true, search again with the '
         'cursor it returns. Read around a match with read_output(cursor=...).',
         {'job_id': JOB_ID,
          'pattern': Param('string', 'The plain text to find, such as E: or Traceback.', required=True),
          'ignore_case': Param('boolean', 'Match regardless of case.'),
          'max_matches': Param('integer', 'How many matches, 1 to 1,000; 100 when left out.', minimum=1,
                               maximum=1000),
          'cursor': Param('integer', 'The line to search from; 1 when left out.', minimum=1)}),
    Tool('wait_job',
         'Waits until a job ends or wait_s passes (30 by default, at most 30); never returns on new output. While '
         'it runs: elapsed_s, lines and last_output_s_ago, with connecting or reconnecting while its channel opens. '
         'pending_approval: a person is deciding, keep waiting. Once it ends: its status, exit_code or reason, and '
         'its last 20 lines in tail. wait_s=0 checks without waiting.',
         {'job_id': JOB_ID,
          'wait_s': Param('integer', 'Seconds to wait, 0 to 30; 30 when left out.', minimum=0, maximum=30),
          'tail': TAIL}),
    Tool('cancel_job',
         'Stops a running job, or withdraws one waiting for approval, and answers with its final state. '
         'kill_confirmed says whether the command was seen to end; already_ended means nothing was stopped.',
         {'job_id': JOB_ID}),
    Tool('list_jobs',
         'Lists your recent jobs, newest first, one line each: id, state, command, target, age, request key and '
         'arguments. 5 jobs unless limit says otherwise; more says older ones exist. Use it to find a job whose '
         'answer you lost.',
         {'statuses': Param('array', 'Only jobs in these states.', enum=STATES, min_items=1),
          'limit': Param('integer', 'How many jobs, 1 to 100; 5 when left out.', minimum=1, maximum=100),
          'since_m': Param('integer', 'Only jobs requested in the last this many minutes, 1 to 86,400.',
                           minimum=1, maximum=86400)}),
)

TOOLS_BY_NAME = {tool.name: tool for tool in TOOLS}

_JSON_TYPES: dict[str, tuple[type, ...]] = {
    'string': (str,), 'integer': (int,), 'boolean': (bool,), 'object': (dict,), 'array': (list,),
}


def check_call(tool: Tool, arguments: Any) -> dict[str, Any]:
    """Check a call against its tool's closed schema, every problem found in one refusal."""
    if not isinstance(arguments, dict):
        raise CallError(['the arguments must be a JSON object'])
    errors = []
    for name in arguments:
        if name not in tool.params:
            allowed = ', '.join(tool.params) or 'none'
            errors.append(f"unknown argument '{name}'; allowed: {allowed}")
    for name, param in tool.params.items():
        if name not in arguments:
            if param.required:
                errors.append(f"missing required argument '{name}'")
            continue
        value: Any = arguments[name]
        expected = _JSON_TYPES[param.kind]
        if isinstance(value, bool) and param.kind != 'boolean' or not isinstance(value, expected):
            if param.kind in ('object', 'array') and isinstance(value, str):
                errors.append(f'{name}: must be a JSON {param.kind}, not a string holding one')
            else:
                errors.append(f'{name}: must be {"an" if param.kind[0] in "aeiou" else "a"} {param.kind}')
            continue
        value = arguments[name]
        if param.minimum is not None and value < param.minimum:
            errors.append(f'{tool.name} {name} must be at least {param.minimum}')
        if param.maximum is not None and value > param.maximum:
            errors.append(f'{tool.name} {name} must be at most {param.maximum}')
        if param.kind == 'array':
            if param.min_items is not None and len(value) < param.min_items:
                errors.append(f'{name}: give at least {param.min_items}')
            if param.max_items is not None and len(value) > param.max_items:
                errors.append(f'{name}: at most {param.max_items}')
            for item in value:
                if not isinstance(item, str):
                    errors.append(f'{name}: every item must be a string')
                    break
                if param.enum and item not in param.enum:
                    errors.append(f"{name}: unknown value '{item}'; allowed: {', '.join(param.enum)}")
        if param.kind == 'string' and not value:
            errors.append(f'{name}: must not be empty')
    if errors:
        raise CallError(errors)
    return arguments


Handler = Callable[[Gate, str, dict[str, Any]], Awaitable[dict[str, Any]]]


async def _list_packs(gate: Gate, token: str, a: dict[str, Any]) -> dict[str, Any]:
    del token, a
    return gate.list_packs()


async def _list_commands(gate: Gate, token: str, a: dict[str, Any]) -> dict[str, Any]:
    del token
    return gate.list_commands(a.get('pack'))


async def _describe(gate: Gate, token: str, a: dict[str, Any]) -> dict[str, Any]:
    del token
    return gate.describe(list(dict.fromkeys(a['cmds'])))


async def _load_instructions(gate: Gate, token: str, a: dict[str, Any]) -> dict[str, Any]:
    del gate, token, a
    return {'instructions': INSTRUCTIONS}


async def _run_command(gate: Gate, token: str, a: dict[str, Any]) -> dict[str, Any]:
    return await gate.run_command(token, a['cmd'], a['args'], a['request_key'], a.get('target'),
                                  a.get('wait_s', 5), a.get('tail', 20))


async def _read_output(gate: Gate, token: str, a: dict[str, Any]) -> dict[str, Any]:
    return gate.read_output(token, a['job_id'], a.get('cursor'), a.get('tail'), a.get('max_lines'))


async def _search_output(gate: Gate, token: str, a: dict[str, Any]) -> dict[str, Any]:
    return await gate.search_output(token, a['job_id'], a['pattern'], a.get('ignore_case', False),
                                    a.get('max_matches', 100), a.get('cursor', 1))


async def _wait_job(gate: Gate, token: str, a: dict[str, Any]) -> dict[str, Any]:
    return await gate.wait_job(token, a['job_id'], a.get('wait_s', 30), a.get('tail', 20))


async def _cancel_job(gate: Gate, token: str, a: dict[str, Any]) -> dict[str, Any]:
    return await gate.cancel_job(token, a['job_id'], {'by': f'token {token}'})


async def _list_jobs(gate: Gate, token: str, a: dict[str, Any]) -> dict[str, Any]:
    return gate.list_jobs(token, a.get('statuses'), a.get('limit', 5), a.get('since_m'))


HANDLERS: dict[str, Handler] = {
    'list_packs': _list_packs, 'list_commands': _list_commands, 'describe_command': _describe,
    'load_instructions': _load_instructions, 'run_command': _run_command, 'read_output': _read_output,
    'search_output': _search_output, 'wait_job': _wait_job, 'cancel_job': _cancel_job, 'list_jobs': _list_jobs,
}


async def call_tool(gate: Gate, token: str, name: str, arguments: Any) -> tuple[dict[str, Any], bool]:
    """Run one tool call; return its answer and whether it is a refused call."""
    tool = TOOLS_BY_NAME.get(name)
    if tool is None:
        raise LookupError(name)
    try:
        checked = check_call(tool, arguments if arguments is not None else {})
    except CallError as error:
        gate.audit.try_write('refused_call', token=token, tool=name, errors=error.errors)
        return error.answer(), True
    try:
        return await HANDLERS[name](gate, token, checked), False
    except CallError as error:
        if name != 'run_command':
            gate.audit.try_write('refused_call', token=token, tool=name, errors=error.errors)
        return error.answer(), True
