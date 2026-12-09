"""Tests for output pages, answer sizes, the guidance's sizes and the tools' own argument checks."""
import json
from pathlib import Path

import pytest

from shell_gate.gate import HINT, CallError, json_answer
from shell_gate.jobs import Job
from shell_gate.output import MAX_ANSWER, answer_size, format_line, read_page, read_tail, search
from shell_gate.tools import INSTRUCTIONS, TOOLS, TOOLS_BY_NAME, check_call
from shell_gate.wrapper import OutputAssembler


def make_job(tmp_path: Path, lines, name='j-000000000001'):
    """A finished job holding the given (stream, text) lines."""
    folder = tmp_path / name
    folder.mkdir()
    job = Job(folder, {'job_id': folder.name, 'token': 't', 'requested_at': 0}, {})
    job.append_lines(lines)
    job.result = {'status': 'succeeded'}
    return job


def test_line_layout():
    """Verify that a line carries its number, ! for stderr, and keeps its spacing; a long one is cut with its size."""
    assert format_line(7, 'o', '  indented') == '7    indented', 'stdout gets a space and keeps the indentation'
    assert format_line(8, 'e', 'E: x') == '8! E: x', 'stderr gets !'
    cut = format_line(9, 'o', 'y' * 5000)
    assert cut.endswith(' [cut: 5,000 bytes]') and len(cut) < 4200, 'a line over 4 KB is cut, saying its length'


def test_page_and_end_line(tmp_path):
    """Verify that a page ends with its end line, and cursor, done and truncated come after the block."""
    job = make_job(tmp_path, [('o', f'line {n}') for n in range(1, 251)])
    page = read_page(job, 1, 100, False)
    assert list(page) == ['text', 'cursor', 'done', 'truncated'], 'what to carry on with comes last'
    assert page['text'].endswith('100  line 100\n[end: line 100]') and page['cursor'] == 101, page['cursor']
    assert page['done'] is False, 'lines are left to read'
    last = read_page(job, 201, 100, False)
    assert last['cursor'] == 251 and last['done'] is True, 'the last page of an ended job is done'
    tail = read_tail(job, 3)
    assert tail['text'] == '248  line 248\n249  line 249\n250  line 250\n[end: line 250]', tail
    assert read_tail(job, 0)['text'] == '[end: no lines]' and read_tail(job, 0)['cursor'] == 251, 'tail=0'


def test_answers_stay_under_32_kb(tmp_path):
    """Verify that a page of long lines stops at 32 KB with truncated and the cursor to carry on from."""
    job = make_job(tmp_path, [('o', 'z' * 3000) for _ in range(50)])
    page = read_page(job, 1, 1000, False)
    assert answer_size(page) <= MAX_ANSWER and page['truncated'] is True, answer_size(page)
    assert page['cursor'] == page['text'].count('\n') + 1, 'the cursor follows the last line held'
    quotes = make_job(tmp_path, [('o', '"' * 20000)], 'j-000000000002')
    whole = read_page(quotes, 1, 1, True)
    assert whole['too_long'] == {'line': 1, 'bytes': 20000}, 'a line JSON doubles past 32 KB cannot be read whole'
    plain = make_job(tmp_path, [('o', 'a' * 32000)], 'j-000000000003')
    assert read_page(plain, 1, 1, True)['text'].startswith('1  ' + 'a' * 100), 'a 32,000 plain line reads whole'


def test_search_pages(tmp_path):
    """Verify that following search_output's cursor returns every match once and in order."""
    job = make_job(tmp_path, [('o', 'match' if n % 3 == 0 else 'other') for n in range(1, 301)])
    found, cursor = [], 1
    while True:
        answer = search(job, 'MATCH', True, 7, cursor)
        found += [int(row.split('  ')[0]) for row in answer['matches'].splitlines()[:-1]]
        cursor = answer['cursor']
        if not answer['truncated']:
            break
    assert found == list(range(3, 301, 3)), 'every match once, in order'
    assert cursor == 301, 'the last cursor is the line after the last line'
    slow = search(job, 'match', False, 1000, 1, budget_s=-1)
    assert slow['truncated'] is True and slow['cursor'] == 1, 'a search past its time says where to read on'


def test_assembler_reassembles_chunks():
    """Verify that the taggers' chunked records become whole lines, and an unfinished record waits for its end."""
    assembler = OutputAssembler()
    lines = assembler.feed(b'o+abc\ne.err\no+def\no.ghi\ne.par')
    assert lines == [('e', 'err'), ('o', 'abcdefghi')], lines
    assert assembler.offset == len(b'o+abc\ne.err\no+def\no.ghi\n'), 'the offset counts only whole records'
    assert assembler.feed(b'tial\n') == [('e', 'partial')], 'a record split across reads is joined'


def test_guidance_sizes():
    """Verify that the instructions stay within 2,000 characters and every tool description within 600."""
    assert len(INSTRUCTIONS) <= 2000, len(INSTRUCTIONS)
    for tool in TOOLS:
        assert len(tool.description) <= 600, (tool.name, len(tool.description))
        for name, param in tool.params.items():
            assert '\n' not in param.description, f'{tool.name}.{name} has a one-line description'
    assert len(HINT) <= 300, len(HINT)
    assert 'load all of this server' in INSTRUCTIONS, 'the load-on-demand line is kept'
    assert TOOLS_BY_NAME['list_packs'].description.startswith('Call this first'), 'list_packs says to call it first'


def test_tool_argument_checks():
    """Verify that a tool call is checked against its closed schema, every problem in one refusal."""
    with pytest.raises(CallError) as caught:
        check_call(TOOLS_BY_NAME['wait_job'], {'jobid': 'x', 'wait_s': 31, 'tail': 'all'})
    errors = caught.value.errors
    assert "unknown argument 'jobid'; allowed: job_id, wait_s, tail" in errors, errors
    assert "missing required argument 'job_id'" in errors and 'wait_job wait_s must be at most 30' in errors, errors
    assert 'tail: must be an integer' in errors, errors
    with pytest.raises(CallError) as caught:
        check_call(TOOLS_BY_NAME['run_command'], {'cmd': 'a.b', 'args': '{"x": 1}', 'request_key': 'abcd'})
    assert 'args: must be a JSON object, not a string holding one' in caught.value.errors, caught.value.errors
    assert check_call(TOOLS_BY_NAME['list_jobs'], {'statuses': ['running']}) == {'statuses': ['running']}
    with pytest.raises(CallError):
        check_call(TOOLS_BY_NAME['list_jobs'], {'statuses': ['sleeping'], 'limit': True})


def test_answers_are_compact_json():
    """Verify that answers are compact JSON with text that is not ASCII sent as it is."""
    assert json_answer({'a': 'مرحبا', 'b': 1}) == '{"a":"مرحبا","b":1}'
    assert json.loads(json_answer({'x': [1, 2]})) == {'x': [1, 2]}, 'it is JSON'
