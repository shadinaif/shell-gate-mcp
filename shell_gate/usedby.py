"""The guard every pack helper declares, which keeps a checked list of the commands that use it."""
from __future__ import annotations

import os
from pathlib import Path

from shell_gate.yamlio import YamlFileError, load_file


class UsedByError(Exception):
    """A helper imported by a command its usage list does not name, or with no command named at all."""


class UsedBy:
    """
    Compare the running command, from `LAYER_COMMAND`, with the helper's usage list when the helper is imported.

    This is bookkeeping, not access control: it keeps the record of who depends on each helper accurate, and a
    mistake in it denies the command loudly.
    """

    def __init__(self, helper_file: str) -> None:
        helper = Path(helper_file)
        listing = helper.with_suffix('.yaml')
        namespace = helper.parent.parent.name
        where = f'{namespace}/_helpers/{helper.name}'
        command = os.environ.get('LAYER_COMMAND')
        if not command:
            raise UsedByError(f'{where} was imported with no LAYER_COMMAND set')
        try:
            names = load_file(listing)
        except YamlFileError as error:
            raise UsedByError(str(error)) from error
        if not isinstance(names, list) or command not in names:
            raise UsedByError(
                f"command '{command}' uses {where} but is not listed in {namespace}/_helpers/{listing.name}",
            )
        self.commands = tuple(str(name) for name in names)
