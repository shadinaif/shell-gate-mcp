"""Tests for answers that carry output: the numbered block, the 4 KB cut, the 32 KB cap, tails and search."""
import json

import pytest

from shell_gate.output import ANSWER_LIMIT, dumps, format_line, read_page, read_tail, search, tail_block
from tests.helpers import FakeClock


class Lines:
    """An output held in memory, read the way a job's output is read."""

    def __init__(self, items, clock=None, step=0.0):
        self.items = list(items)
        self.clock = clock
        self.step = step

    @property
    def lines(self):
        """Return how many lines the output has."""
        return len(self.items)

    def read_lines(self, start, count):
        """Return the lines from line `start`, numbered from 1, moving the fake clock when one is set."""
        if self.clock is not None:
            self.clock.advance(self.step)
        return self.items[start - 1:start - 1 + count]


def numbered(count, stream='o', text='line {n}'):
    """Return an output of `count` short lines."""
    return Lines((stream, text.format(n=n)) for n in range(1, count + 1))


HEAD = {'job_id': 'j-0142'}


def size(answer):
    """Return the size of an answer as it is sent."""
    return len(dumps(answer).encode())


def test_lines_are_numbered_with_their_stream():
    """Verify that each line starts with its number, then a space for stdout or `!` for stderr, keeping its spacing."""
    assert format_line(18405, 'o', 'Setting up libssl3') == '18405  Setting up libssl3', 'stdout gets a space'
    assert format_line(18406, 'e', 'W: deprecated') == '18406! W: deprecated', 'stderr gets !'
    assert format_line(3, 'o', '    indented\ttab ') == '3      indented\ttab ', 'spaces and tabs are kept exactly'


def test_a_line_over_4_kb_is_cut_and_says_its_length():
    """Verify that in a block of several lines, a line over 4 KB is cut, ending with its full length."""
    text = 'x' * 18234
    line = format_line(7, 'o', text)
    assert line.startswith('7  ' + 'x' * 4096) and line.endswith(' [cut: 18,234 bytes]'), line[-30:]
    assert 'x' * 4097 not in line, 'only 4 KB of the line is kept'


def test_a_cut_falls_on_a_whole_character():
    """Verify that a line of multi-byte letters is cut on a whole character."""
    line = format_line(1, 'o', 'م' * 3000)
    kept = line[len('1  '):line.index(' [cut:')]
    assert len(kept.encode()) <= 4096 and kept == 'م' * len(kept), 'the cut never splits a character'
    assert line.endswith('[cut: 6,000 bytes]'), line[-25:]


def test_a_page_holds_100_lines_by_default():
    """Verify that a page holds 100 lines, ends with its end line, and gives the cursor after its last line."""
    answer = read_page(numbered(250), head=HEAD, cursor=1, max_lines=100, done=True)
    block = answer['text'].split('\n')
    assert block[0] == '1  line 1' and block[99] == '100  line 100', block[:2]
    assert block[-1] == '[end: line 100]', block[-1]
    assert (answer['cursor'], answer['done'], answer['truncated']) == (101, False, False), answer


def test_every_answer_puts_what_it_is_first_and_where_to_carry_on_last():
    """Verify that the head fields come before the block, and `cursor`, `done` and `truncated` after it."""
    answer = read_page(numbered(5), head=HEAD, cursor=1, max_lines=100, done=True)
    assert list(answer) == ['job_id', 'text', 'cursor', 'done', 'truncated'], list(answer)
    text = dumps(answer)
    assert text.index('"text"') < text.index('"cursor"') < text.index('"done"') < text.index('"truncated"'), text
    assert answer['done'] is True and answer['cursor'] == 6, 'the last page of an ended job is done'


def test_answers_are_compact_json_with_text_unescaped():
    """Verify that an answer is compact JSON and keeps text beyond ASCII as it is."""
    answer = read_page(Lines([('o', 'مرحبا بالعالم')]), head=HEAD, cursor=1, max_lines=10, done=False)
    text = dumps(answer)
    assert '": ' not in text and ', "' not in text, 'no spaces between fields'
    assert 'مرحبا بالعالم' in text and '\\u0645' not in text, 'Arabic must not be escaped'
    assert json.loads(text) == answer, 'it is valid JSON'


def test_an_empty_page():
    """Verify that a page with no lines says `[end: no lines]` and keeps its cursor."""
    answer = read_page(numbered(3), head=HEAD, cursor=4, max_lines=100, done=False)
    assert answer['text'] == '[end: no lines]' and answer['cursor'] == 4, answer


def test_a_page_stops_at_32_kb_and_says_so():
    """Verify that a page of long lines stops at 32 KB, counted on the whole answer, with `truncated` and the cursor."""
    answer = read_page(numbered(1000, text='{n} ' + 'z' * 3000), head=HEAD, cursor=1, max_lines=1000, done=True)
    assert size(answer) <= ANSWER_LIMIT, size(answer)
    assert answer['truncated'] is True and answer['done'] is False, answer['truncated']
    last = answer['text'].split('\n')[-1]
    assert last == f'[end: line {answer["cursor"] - 1}]', last


def test_short_lines_fill_up_to_1000():
    """Verify that up to 1,000 short lines fit in one page."""
    answer = read_page(numbered(1500, text='ok'), head=HEAD, cursor=1, max_lines=1000, done=False)
    assert answer['cursor'] == 1001 and answer['truncated'] is False, answer['cursor']


def test_quotes_count_as_json_writes_them():
    """Verify that the cap counts the answer as sent, so lines full of quotes reach it sooner."""
    answer = read_page(numbered(100, text='"' * 1000), head=HEAD, cursor=1, max_lines=100, done=True)
    assert size(answer) <= ANSWER_LIMIT and answer['truncated'] is True, size(answer)
    assert answer['cursor'] < 18, 'each line costs twice its length once escaped'


def test_a_long_line_is_read_whole_on_its_own():
    """Verify that a line of 32,000 plain characters comes back whole from a one-line page, within 32 KB."""
    text = 'p' * 32000
    answer = read_page(Lines([('o', 'a'), ('o', text)]), head=HEAD, cursor=2, max_lines=1, done=True)
    assert answer['text'] == f'2  {text}\n[end: line 2]', 'the line must come back whole'
    assert size(answer) <= ANSWER_LIMIT and answer['cursor'] == 3, size(answer)


@pytest.mark.parametrize(('text', 'length'), [('"' * 20000, '20,000'), ('q' * 40000, '40,000')])
def test_a_line_too_long_to_read_whole_says_so(text, length):
    """Verify that a line whose answer cannot fit in 32 KB, such as 20,000 quotes or 40,000 characters, says so."""
    answer = read_page(Lines([('o', text)]), head=HEAD, cursor=1, max_lines=1, done=True)
    assert size(answer) <= ANSWER_LIMIT, size(answer)
    assert 'cannot be read whole' in answer['text'] and length in answer['text'], answer['text'][:200]
    assert answer['text'].endswith('[end: line 1]') and answer['cursor'] == 2, answer['text'][-40:]


def test_read_output_tail():
    """Verify that `tail=N` returns the last N lines, with the cursor at the end, so a running job is followed on."""
    answer = read_tail(numbered(20000), head=HEAD, tail=20, done=True)
    block = answer['text'].split('\n')
    assert block[0] == '19981  line 19981' and block[-1] == '[end: line 20000]', (block[0], block[-1])
    assert (answer['cursor'], answer['done']) == (20001, True), answer


def test_a_tail_longer_than_the_output_returns_it_whole():
    """Verify that an output shorter than the tail comes back whole, from its first line."""
    answer = read_tail(numbered(13), head=HEAD, tail=200, done=True)
    assert answer['text'].startswith('1  line 1\n') and answer['text'].endswith('[end: line 13]'), answer['text']


def test_tail_zero_returns_only_a_cursor():
    """Verify that `tail=0` returns no lines and a cursor at the end."""
    answer = read_tail(numbered(40), head=HEAD, tail=0, done=False)
    assert (answer['text'], answer['cursor']) == ('[end: no lines]', 41), answer


def test_a_tail_that_does_not_fit_keeps_its_last_lines():
    """Verify that a tail over 32 KB keeps its last lines, leaves out the earliest, and says so."""
    answer = read_tail(numbered(500, text='{n} ' + 'w' * 3000), head=HEAD, tail=500, done=True)
    assert size(answer) <= ANSWER_LIMIT and answer['truncated'] is True, size(answer)
    assert answer['text'].split('\n')[-2].startswith('500  500 '), 'the last line is kept'
    assert not answer['text'].startswith('1  '), 'the earliest lines are left out'


def test_the_tail_of_a_final_state():
    """Verify the `tail` block of `wait_job` and `run_command`: last 20 lines, then `truncated`."""
    head = {'status': 'failed', 'exit_code': 100, 'duration_s': 610, 'lines': 30}
    answer = tail_block(numbered(30, stream='e'), head=head, tail=20)
    assert list(answer) == ['status', 'exit_code', 'duration_s', 'lines', 'tail', 'truncated'], list(answer)
    assert answer['tail'].startswith('11! line 11\n') and answer['tail'].endswith('[end: line 30]'), answer['tail']


def test_a_final_state_with_tail_zero_has_no_block():
    """Verify that `tail=0` gives no lines at all."""
    assert tail_block(numbered(30), head={'status': 'succeeded'}, tail=0) == {'status': 'succeeded'}, 'no block'


def test_a_job_with_no_lines_has_an_empty_block():
    """Verify that a job that printed nothing shows `[end: no lines]`."""
    assert tail_block(Lines([]), head={}, tail=20)['tail'] == '[end: no lines]', 'an empty block still ends'


def test_search_returns_matching_lines_with_their_numbers():
    """Verify that a search returns only the matching lines, numbered, and the cursor after the output's last line."""
    src = Lines([('o', 'ok'), ('e', 'E: Unable to locate foo'), ('o', 'ok'), ('o', 'e: lower')])
    answer = search(src, head=HEAD, pattern='E:', ignore_case=False, max_matches=100, cursor=1, done=True,
                    clock=FakeClock().time)
    assert answer['matches'] == '2! E: Unable to locate foo\n[end: line 2]', answer['matches']
    assert (answer['cursor'], answer['truncated']) == (5, False), answer
    assert list(answer) == ['job_id', 'matches', 'cursor', 'truncated'], list(answer)


def test_search_ignore_case():
    """Verify that `ignore_case` matches regardless of case."""
    src = Lines([('o', 'Error one'), ('o', 'fine'), ('o', 'ERROR two')])
    answer = search(src, head=HEAD, pattern='error', ignore_case=True, max_matches=100, cursor=1, done=True,
                    clock=FakeClock().time)
    assert answer['matches'] == '1  Error one\n3  ERROR two\n[end: line 3]', answer['matches']


def test_the_pattern_is_plain_text():
    """Verify that a pattern is never read as a regular expression."""
    src = Lines([('o', 'a.c'), ('o', 'abc'), ('o', '(a+)+$')])
    found = search(src, head=HEAD, pattern='(a+)+$', ignore_case=False, max_matches=10, cursor=1, done=True,
                   clock=FakeClock().time)
    assert found['matches'] == '3  (a+)+$\n[end: line 3]', found['matches']
    dot = search(src, head=HEAD, pattern='a.c', ignore_case=False, max_matches=10, cursor=1, done=True,
                 clock=FakeClock().time)
    assert dot['matches'] == '1  a.c\n[end: line 1]', dot['matches']


def test_search_pages_through_every_match_once_and_in_order():
    """Verify that following the cursor through more matches than `max_matches` returns every match once, in order."""
    src = Lines(('o', f'{"hit" if n % 3 == 0 else "miss"} {n}') for n in range(1, 1001))
    seen, cursor, last = [], 1, None
    while True:
        answer = search(src, head=HEAD, pattern='hit', ignore_case=False, max_matches=40, cursor=cursor, done=True,
                        clock=FakeClock().time)
        seen += [int(line.split(' ')[0]) for line in answer['matches'].split('\n')[:-1]]
        cursor, last = answer['cursor'], answer
        if not answer['truncated']:
            break
    assert seen == list(range(3, 1001, 3)), 'every match once and in order'
    assert last['cursor'] == 1001, "the last page's cursor is the line after the output's last line"


def test_a_slow_search_stops_and_says_where_to_read_on():
    """Verify that a search past 25 seconds answers with its matches, `truncated` and the first line it did not read."""
    clock = FakeClock()
    src = Lines((('o', f'x {n}') for n in range(1, 20001)), clock=clock, step=4.0)
    first = search(src, head=HEAD, pattern='x', ignore_case=False, max_matches=1000, cursor=1, done=True,
                   clock=clock.time, limit_s=25.0)
    assert first['truncated'] is True and first['cursor'] < 20001, first['cursor']
    found = [int(line.split(' ')[0]) for line in first['matches'].split('\n')[:-1]]
    assert found == list(range(1, len(found) + 1)), 'what was read was searched in order'
    assert first['cursor'] > found[-1], 'the cursor is past everything read'
    second = search(src, head=HEAD, pattern='x', ignore_case=False, max_matches=1000, cursor=first['cursor'],
                    done=True, clock=FakeClock().time)
    rest = [int(line.split(' ')[0]) for line in second['matches'].split('\n')[:-1]]
    assert rest[0] == first['cursor'], 'a second search reads on from the cursor'


def test_search_results_stop_at_32_kb():
    """Verify that matches are bounded by the 32 KB cap too, with the cursor after the last one returned."""
    src = Lines(('o', 'hit ' + 'k' * 3000) for _ in range(200))
    answer = search(src, head=HEAD, pattern='hit', ignore_case=False, max_matches=1000, cursor=1, done=True,
                    clock=FakeClock().time)
    assert size(answer) <= ANSWER_LIMIT and answer['truncated'] is True, size(answer)
    last = int(answer['matches'].split('\n')[-2].split(' ')[0])
    assert answer['cursor'] == last + 1, (answer['cursor'], last)


def test_no_match():
    """Verify that a search with no match ends its block with `[end: no lines]`."""
    answer = search(numbered(10), head=HEAD, pattern='nothing', ignore_case=False, max_matches=10, cursor=1, done=True,
                    clock=FakeClock().time)
    assert (answer['matches'], answer['cursor'], answer['truncated']) == ('[end: no lines]', 11, False), answer


def test_a_slow_search_with_few_matches_stops_at_its_time_limit():
    """Verify that a search finding few matches stops after 25 seconds, giving the first line it did not read."""
    clock = FakeClock()
    src = Lines((('o', 'hit' if n % 1000 == 1 else 'miss') for n in range(1, 10001)), clock=clock, step=10.0)
    answer = search(src, head=HEAD, pattern='hit', ignore_case=False, max_matches=1000, cursor=1, done=True,
                    clock=clock.time, limit_s=25.0)
    assert answer['matches'] == '1  hit\n1001  hit\n2001  hit\n[end: line 2001]', answer['matches']
    assert (answer['cursor'], answer['truncated']) == (3001, True), answer


def test_a_search_ends_where_the_output_ends():
    """Verify that a search stops at the last line it can read, even when the count says there are more."""
    class Shorter(Lines):
        """An output whose count is ahead of what can be read, as while lines are still being written."""

        @property
        def lines(self):
            """Return a count larger than what can be read."""
            return len(self.items) + 5

    answer = search(Shorter([('o', 'hit')]), head=HEAD, pattern='hit', ignore_case=False, max_matches=10, cursor=1,
                    done=False, clock=FakeClock().time)
    assert (answer['matches'], answer['cursor'], answer['truncated']) == ('1  hit\n[end: line 1]', 7, False), answer
