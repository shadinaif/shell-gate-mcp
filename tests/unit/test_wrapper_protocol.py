"""Tests for the layer's side of the wrapper: the command line, standard input, the frames and the output records."""
import asyncio
import shlex

import pytest

from shell_gate.wrapper import (
    BASH_CANDIDATES,
    FINDER,
    WRAPPER,
    ExitRecord,
    OutputAssembler,
    WrapperCall,
    arg_env,
    fill_exec,
    read_frames,
)


def words(call):
    """Return the command line of a call split as a POSIX shell splits it."""
    return shlex.split(call.command_line())


def test_the_command_line_holds_its_arg_variables_and_nothing_else():
    """Verify that the only assignments on the command line are the `ARG_` variables, which come first."""
    call = WrapperCall(mode='start', job_id='j-0123456789ab', timeout_s=600,
                       args={'instance': 'web', 'count': 3, 'force': False})
    parts = words(call)
    assert parts[:3] == ['ARG_COUNT=3', 'ARG_FORCE=false', 'ARG_INSTANCE=web'], parts[:3]
    assert parts[3:5] == ['/bin/sh', '-c'] and parts[5] == FINDER, 'a POSIX snippet finds bash 5 next'
    assert parts[6:8] == ['shell-gate', WRAPPER], 'the wrapper travels whole as one argument'
    assert parts[8:15] == ['start', 'j-0123456789ab', '', '600', '0', '', ''], parts[8:15]


def test_every_element_is_quoted():
    """Verify that `web; rm -rf /` arrives as one harmless argument, in an exec element and an `ARG_` variable alike."""
    call = WrapperCall(mode='start', job_id='j-0123456789ab', timeout_s=60, args={'text': 'web; rm -rf /'},
                       exec=('echo', 'web; rm -rf /', '$(id)', "it's"))
    parts = words(call)
    assert parts[0] == 'ARG_TEXT=web; rm -rf /', parts[0]
    assert parts[-5:] == ['--', 'echo', 'web; rm -rf /', '$(id)', "it's"], parts[-5:]
    assert "'web; rm -rf /'" in call.command_line(), 'the value is quoted with shlex.quote'


def test_the_job_settings_travel_as_arguments():
    """Verify that the mode, the job_dir, the offset, a stop's reason and a probe's test string are arguments."""
    call = WrapperCall(mode='stop', job_id='j-0123456789ab', job_dir='/srv/my jobs', offset=4096,
                       reason='cancelled on the gate machine', probe='a b')
    assert words(call)[-8:] == ['stop', 'j-0123456789ab', '/srv/my jobs', '0', '4096',
                                'cancelled on the gate machine', 'a b', '--'], words(call)[-8:]


def test_a_script_arrives_on_stdin_after_its_length():
    """Verify that a script travels on standard input, after its length, never on the command line."""
    script = b'set -euo pipefail\necho "$ARG_X"\n'
    call = WrapperCall(mode='start', job_id='j-0123456789ab', timeout_s=60, args={'x': 'y'}, script=script)
    assert call.stdin() == f'{len(script)}\n'.encode() + script, call.stdin()
    assert 'pipefail' not in call.command_line(), 'the script never travels in the command line'


def test_an_exec_command_sends_an_empty_script():
    """Verify that an `exec` command still sends a length, of nothing, so the starter reads one stream one way."""
    call = WrapperCall(mode='start', job_id='j-0123456789ab', timeout_s=60, exec=('true',))
    assert call.stdin() == b'0\n', call.stdin()
    assert WrapperCall(mode='read', job_id='j-0123456789ab').stdin() == b'', 'a reader reads nothing on stdin'


def test_values_arrive_as_text():
    """Verify that a string arrives as it is, an integer in decimal, a boolean as a word and a list as compact JSON."""
    env = arg_env({'name': 'web', 'count': 12, 'force': True, 'items': ['a', 'b'], 'opts': {'verbose': False},
                   'word': 'مرحبا'})
    assert env == {'ARG_NAME': 'web', 'ARG_COUNT': '12', 'ARG_FORCE': 'true', 'ARG_ITEMS': '["a","b"]',
                   'ARG_OPTS': '{"verbose":false}', 'ARG_WORD': 'مرحبا'}, env


def test_an_argument_left_out_has_no_variable():
    """Verify that an argument the agent left out gets no variable at all."""
    assert arg_env({}) == {}, 'no argument, no variable'


def test_exec_placeholders_fill_whole_elements():
    """Verify that each placeholder is replaced by its value as text, and other elements stay as written."""
    filled = fill_exec(('lxc', 'restart', '{instance}', '--timeout', '{count}', '{force}'),
                       {'instance': 'web', 'count': 30, 'force': True})
    assert filled == ('lxc', 'restart', 'web', '--timeout', '30', 'true'), filled


def test_the_finder_tries_the_fixed_list_in_order():
    """Verify that bash is found through one fixed list, by full path, Homebrew first."""
    assert BASH_CANDIDATES == ('/opt/homebrew/bin/bash', '/usr/local/bin/bash', '/usr/bin/bash', '/bin/bash')
    positions = [FINDER.index(f' {path}') for path in BASH_CANDIDATES]
    assert positions == sorted(positions), 'the finder must try the list in order'


async def frames_of(*chunks):
    """Feed chunks to a stream, end it, and return every frame read from it."""
    reader = asyncio.StreamReader()
    for chunk in chunks:
        reader.feed_data(chunk)
    reader.feed_eof()
    return [frame async for frame in read_frames(reader)]


async def test_frames_are_told_apart_from_output():
    """Verify that frames carry the wrapper's messages and the output bytes apart, whatever the output holds."""
    payload = b'o. SG1 EXIT exited 0 - 1 0\ne. not a frame\n'
    found = await frames_of(b'SG1 HELLO\nSG1 STARTED 10 900 11 901 boot\n',
                            f'SG1 D {len(payload)}\n'.encode() + payload, b'SG1 EXIT exited 0 - 1 1800000000\n')
    assert [frame.kind for frame in found] == ['HELLO', 'STARTED', 'D', 'EXIT'], [frame.kind for frame in found]
    assert found[1].fields == ['10', '900', '11', '901', 'boot'], found[1].fields
    assert found[2].data == payload, 'output that looks like a frame stays output'


async def test_a_data_frame_split_across_reads():
    """Verify that a data frame arriving in pieces is read whole."""
    found = await frames_of(b'SG1 D 10\nabc', b'defg', b'hij', b'SG1 GONE 1 0 same\n')
    assert found[0].data == b'abcdefghij' and found[1].kind == 'GONE', found


async def test_a_data_frame_cut_by_a_broken_channel_keeps_what_arrived():
    """Verify that a channel breaking inside a data frame delivers the bytes that did arrive, and nothing more."""
    found = await frames_of(b'SG1 D 10\nabc')
    assert len(found) == 1 and found[0].data == b'abc', found


async def test_other_lines_are_ignored():
    """Verify that lines a login prints before the wrapper starts are not frames."""
    found = await frames_of(b'Welcome to the host\n', b'SG1 HELLO\n', b'stray text\n')
    assert [frame.kind for frame in found] == ['HELLO'], found


async def test_an_empty_frame_line_is_skipped():
    """Verify that a line holding only the frame mark, with no kind, is skipped and the frames after it still read."""
    found = await frames_of(b'SG1 \n', b'SG1 HELLO\n')
    assert [frame.kind for frame in found] == ['HELLO'], found


async def test_a_data_frame_cut_before_any_byte_gives_no_frame():
    """Verify that a channel breaking right after a data frame's header delivers no empty data frame."""
    found = await frames_of(b'SG1 HELLO\n', b'SG1 D 10\n')
    assert [frame.kind for frame in found] == ['HELLO'], found


def test_a_record_that_is_not_tagged_output_is_skipped():
    """Verify that a record with no stream tag, such as a stray empty line, is skipped and the next one kept."""
    lines = OutputAssembler().feed(b'\nx. stray\no. kept\n')
    assert lines == [('o', 'kept')], lines


def test_output_records_become_lines_with_their_stream():
    """Verify that tagged records become whole lines, a long line's continuations joined, whatever the chunking."""
    assembler = OutputAssembler()
    stream = b'o. first\ne+ long part one, \no. second\ne. part two\n'
    got = []
    for byte in range(len(stream)):
        got += assembler.feed(stream[byte:byte + 1])
    assert got == [('o', 'first'), ('o', 'second'), ('e', 'long part one, part two')], got


def test_output_that_is_not_utf8_is_kept_readable():
    """Verify that bytes that are not UTF-8 are replaced rather than lost or crashing the follower."""
    assert OutputAssembler().feed(b'o. bad \xff byte\n') == [('o', 'bad � byte')], 'replaced, not dropped'


def test_an_empty_line_is_a_line():
    """Verify that an empty line printed by the command is kept as a line."""
    assert OutputAssembler().feed(b'o. \ne. \n') == [('o', ''), ('e', '')], 'empty lines are kept'


@pytest.mark.parametrize(('fields', 'expected'), [
    (['exited', '0', '-', '1', '1800000000'], ('exited', 0, None, True)),
    (['exited', '-', 'KILL', '1', '1800000000'], ('exited', None, 'KILL', True)),
    (['timed_out', '-', 'TERM', '0', '1800000000'], ('timed_out', None, 'TERM', False)),
    (['stopped', '-', 'KILL', '1', '1800000000'], ('stopped', None, 'KILL', True)),
])
def test_exit_records(fields, expected):
    """Verify that an `exit` record gives how the job ended, its code or signal and whether the kill was confirmed."""
    record = ExitRecord.parse(fields)
    assert (record.how, record.code, record.signal, record.kill_confirmed) == expected, record
    assert record.time == 1800000000, record.time
