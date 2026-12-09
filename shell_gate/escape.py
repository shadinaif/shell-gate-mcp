"""Text the layer did not write, shown so it can never make a terminal or a review show something it is not."""
from __future__ import annotations

import unicodedata


def escape(text: str) -> str:
    """Show control characters, escape sequences and invisible or direction-changing characters as escapes."""
    shown = []
    for char in text:
        code = ord(char)
        category = unicodedata.category(char)
        if char == ' ' or (category[0] not in 'CZ' and char != '\\'):
            shown.append(char)
        elif char == '\\':
            shown.append('\\\\')
        elif code < 0x100:
            shown.append(f'\\x{code:02x}')
        elif code < 0x10000:
            shown.append(f'\\u{code:04x}')
        else:
            shown.append(f'\\U{code:08x}')
    return ''.join(shown)
