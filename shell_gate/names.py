"""The naming rules shared by commands, packs, targets, request keys and job ids."""
from __future__ import annotations

import re
import secrets

NAME_PART = re.compile(r'[a-z][a-z0-9-]*\Z')
COMMAND_NAME = re.compile(r'[a-z][a-z0-9-]*(\.[a-z][a-z0-9-]*)+\Z')
ARG_NAME = re.compile(r'[a-z][a-z0-9_]*\Z')
REQUEST_KEY = re.compile(r'[a-z0-9][a-z0-9-]*\Z')
ENV_NAME = re.compile(r'[A-Z][A-Z0-9_]*\Z')
JOB_ID = re.compile(r'j-[0-9a-f]{12}\Z')
TOKEN_NAME = NAME_PART


def is_name(value: str) -> bool:
    """Whether the value is a valid namespace, target, jump host, group or token name."""
    return bool(NAME_PART.match(value))


def command_name_problems(cmd: str) -> list[str]:
    """
    Every rule a command name breaks, each named on its own, so a refusal says exactly what is wrong.

    The full pattern implies the dot rules, but each is checked by itself anyway.
    """
    problems = []
    if '.' not in cmd:
        problems.append('a command name has a namespace: at least one dot, such as lxd.list-instances')
    if cmd.startswith('.') or cmd.endswith('.'):
        problems.append('a dot is never the first or the last character')
    if '..' in cmd:
        problems.append('no two dots in a row')
    if cmd.startswith('_.'):
        problems.append('no dot as the second character when the first is _')
    for part in cmd.split('.'):
        if part and not NAME_PART.match(part):
            problems.append(
                f"part '{part}' must start with a lowercase letter and hold only lowercase letters, digits and hyphens",
            )
            break
    return problems


def is_command_name(cmd: str) -> bool:
    """Whether the value is a valid command name."""
    return bool(COMMAND_NAME.match(cmd))


def request_key_problem(key: str) -> str | None:
    """Why a request key is refused, or None."""
    if not 4 <= len(key) <= 64:
        return 'request_key must be 4 to 64 characters'
    if not REQUEST_KEY.match(key):
        return 'request_key may hold only lowercase letters, digits and hyphens, and starts with a letter or a digit'
    return None


def new_job_id() -> str:
    """A job id that cannot be guessed: `j-` and 48 random bits."""
    return f'j-{secrets.token_hex(6)}'
