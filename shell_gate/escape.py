"""Showing text the layer did not write, with control and invisible characters as escapes."""
import unicodedata

SHOWN_SPACES = {' '}


def _hidden(char: str) -> bool:
    category = unicodedata.category(char)
    if category in ('Cc', 'Cf', 'Cs', 'Co', 'Cn', 'Zl', 'Zp'):
        return True
    return category == 'Zs' and char not in SHOWN_SPACES


def _escaped(char: str) -> str:
    code = ord(char)
    if code < 0x100:
        return f'\\x{code:02x}'
    if code < 0x10000:
        return f'\\u{code:04x}'
    return f'\\U{code:08x}'


def escape(text: str) -> str:
    """Return text with control characters, escape sequences and invisible or direction-changing ones escaped."""
    return ''.join('\\\\' if char == '\\' else _escaped(char) if _hidden(char) else char for char in text)
