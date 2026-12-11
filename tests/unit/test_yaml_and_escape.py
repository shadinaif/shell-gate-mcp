"""Tests for reading YAML as YAML 1.2, and for showing text the layer did not write as escapes."""
import pytest

from shell_gate.escape import escape
from shell_gate.yamlio import YamlError, dumps, loads


def test_words_stay_words_under_yaml_1_2():
    """Verify that `disabled` and a bare `off` load as words, and only `true` and `false` are booleans."""
    data = loads('tls: disabled\nswitch: off\nyes_word: yes\nflag: false\n')
    assert data['tls'] == 'disabled', 'disabled must load as the word'
    assert data['switch'] == 'off', 'a bare off must load as the word, never as false'
    assert data['yes_word'] == 'yes', 'a bare yes must load as the word, never as true'
    assert data['flag'] is False, 'false is a boolean'


def test_numbers_and_flow_lists_load():
    """Verify that numbers and the flow lists the docs use load as expected."""
    data = loads('port: 8750\nallow_from: [10.50.130.123]\nratio: 1.5\n')
    assert data == {'port': 8750, 'allow_from': ['10.50.130.123'], 'ratio': 1.5}, f'unexpected: {data!r}'


def test_bytes_load_like_text():
    """Verify that the loader takes the bytes of a file as they were read."""
    assert loads(b'a: 1\n') == {'a': 1}, 'bytes must load like text'


@pytest.mark.parametrize('text', ['a: [1, 2\n', 'a: 1\na: 2\n', 'a: {b: 1\n', '\tbad: tab\n'])
def test_broken_yaml_is_refused(text):
    """Verify that broken YAML, a duplicate key included, raises the loader's own error."""
    with pytest.raises(YamlError):
        loads(text)


def test_dumps_round_trips():
    """Verify that dumped data loads back the same."""
    data = {'lxd': {'source': 'https://example.test/packs#lxd', 'version': '0.1.0', 'local': False}}
    assert loads(dumps(data)) == data, 'dumped YAML must load back the same'


@pytest.mark.parametrize(('text', 'shown'), [
    ('\x1b[31mred', '\\x1b[31mred'),
    ('a\u202eb', 'a\\u202eb'),
    ('zero\u200bwidth', 'zero\\u200bwidth'),
    ('line\nbreak', 'line\\x0abreak'),
    ('tab\there', 'tab\\x09here'),
    ('bell\x07', 'bell\\x07'),
    ('del\x7f', 'del\\x7f'),
    ('c1\x85', 'c1\\x85'),
    ('lone\ud800', 'lone\\ud800'),
    ('back\\slash', 'back\\\\slash'),
    ('nbsp here', 'nbsp\\xa0here'),
    ('bom\ufeff', 'bom\\ufeff'),
])
def test_invisible_and_control_characters_are_escaped(text, shown):
    """Verify that control characters, escape sequences and invisible or direction-changing characters show escaped."""
    assert escape(text) == shown, f'{text!r} must show as {shown!r}'


@pytest.mark.parametrize('text', ['plain text', 'مرحبا بالعالم', 'naïve café', '日本語', 'emoji 🙂', 'a  b'])
def test_ordinary_text_is_shown_as_it_is(text):
    """Verify that ordinary text, letters that are not ASCII included, is shown as it is."""
    assert escape(text) == text, f'{text!r} must not change'


def test_bytes_that_are_not_utf_8_are_refused():
    """Verify that a file whose bytes are not UTF-8 raises the loader's own error, naming the problem."""
    with pytest.raises(YamlError, match='not UTF-8'):
        loads(b'a: \xff\n')


def test_a_hidden_character_beyond_the_basic_plane_takes_the_long_escape():
    """Verify that an invisible character above U+FFFF, such as a tag character, shows as an eight-digit escape."""
    assert escape('tag\U000e0041') == 'tag\\U000e0041', 'a tag character must show as \\U and eight digits'
