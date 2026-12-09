"""Words a validator refuses."""
from shell_gate.usedby import UsedBy

USED_BY = UsedBy(__file__)

PROTECTED = ('forbidden',)


def is_protected(word, extra=''):
    """Whether a word is protected, by the list or by the environment."""
    return word in PROTECTED or (extra and word in extra.split(','))
