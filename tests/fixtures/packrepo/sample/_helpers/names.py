"""Names the sample pack's validators treat as protected."""
import os

from shell_gate.usedby import UsedBy

USED_BY = UsedBy(__file__)


def is_protected(name):
    """Return whether a name is listed in SAMPLE_PROTECTED, a comma-separated list."""
    protected = os.environ.get('SAMPLE_PROTECTED', 'db-primary')
    return name in protected.split(',')
