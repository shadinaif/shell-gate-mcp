"""Showing text the layer did not write, with control and invisible characters as escapes."""
import unicodedata

SHOWN_SPACES = {' '}


def _hidden(char: str) -> bool:
    """Return whether a character is shown as an escape rather than as itself.

    Args:
        char: The character to check.

    Returns:
        True for control, format, surrogate, private-use and unassigned characters, line and paragraph separators, and
        every space but the plain one.
    """
    category = unicodedata.category(char)
    if category in ('Cc', 'Cf', 'Cs', 'Co', 'Cn', 'Zl', 'Zp'):
        return True
    return category == 'Zs' and char not in SHOWN_SPACES


def _escaped(char: str) -> str:
    """Return the shortest Python escape for a character.

    Args:
        char: The character to escape.

    Returns:
        The escape: `\\x` and 2 hex digits, `\\u` and 4, or `\\U` and 8.
    """
    code = ord(char)
    if code < 0x100:
        return f'\\x{code:02x}'
    if code < 0x10000:
        return f'\\u{code:04x}'
    return f'\\U{code:08x}'


def escape(text: str) -> str:
    """Return text with control characters, escape sequences and invisible or direction-changing ones escaped.

    Args:
        text: The text to show.

    Returns:
        The text as it is safe to show, with each backslash doubled so no escape is ambiguous.
    """
    return ''.join('\\\\' if char == '\\' else _escaped(char) if _hidden(char) else char for char in text)
