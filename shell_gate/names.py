"""The rules for names: commands, namespaces, targets, request keys and job ids."""
import re
import secrets

NAME = re.compile(r'[a-z][a-z0-9-]*')
ARG_NAME = re.compile(r'^[a-z][a-z0-9_]*$')
ENV_NAME = re.compile(r'^[A-Z][A-Z0-9_]*$')
REQUEST_KEY = re.compile(r'[a-z0-9][a-z0-9-]*')
NAME_RULE = 'must start with a lowercase letter, then hold only lowercase letters, digits and hyphens'


def name_problem(name: object) -> str | None:
    """Return why a namespace, target, group or jump host name breaks the rule, or None.

    Args:
        name: The name to check; anything that is not text is refused.

    Returns:
        The rule the name breaks, or None when it keeps it.
    """
    if not isinstance(name, str) or not NAME.fullmatch(name):
        return NAME_RULE
    return None


def command_name_problem(cmd: str) -> str | None:
    """Return the first rule a command name breaks, checked one by one, or None.

    Args:
        cmd: The command name, `namespace.command`.

    Returns:
        The first rule the name breaks, or None when it keeps them all.
    """
    if '.' not in cmd:
        return 'a name has at least one dot, after its namespace'
    if cmd.startswith('.') or cmd.endswith('.'):
        return 'a dot is never the first or the last character'
    if '..' in cmd:
        return 'no two dots in a row'
    if cmd.startswith('_.'):
        return 'no dot right after a leading _'
    if not all(NAME.fullmatch(part) for part in cmd.split('.')):
        return 'every part starts with a lowercase letter and holds only lowercase letters, digits and hyphens'
    return None


def request_key_problem(key: object) -> str | None:
    """Return why a request key is refused, or None.

    Args:
        key: The `request_key` as the client sent it; anything that is not text is refused.

    Returns:
        Why the key is refused, or None when it is good.
    """
    if key is None:
        return 'request_key is required'
    if not isinstance(key, str) or not 4 <= len(key) <= 64 or not REQUEST_KEY.fullmatch(key):
        return ('request_key must be 4 to 64 characters: lowercase letters, digits and hyphens, '
                'starting with a letter or a digit')
    return None


def new_job_id() -> str:
    """Return a new job id: `j-` and a random part, never a counter.

    Returns:
        The ID: `j-` and 12 random hex digits.
    """
    return 'j-' + secrets.token_hex(6)
