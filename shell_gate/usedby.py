"""The `UsedBy` guard every helper declares: the list of commands that use it, checked on import."""
import os
from pathlib import Path

from shell_gate.yamlio import YamlError, load_file


class UsedByError(Exception):
    """A helper imported by a command its usage list does not name."""


class UsedBy:
    """Checks, when a helper is imported, that the running command is in the helper's usage list."""

    def __init__(self, file: str) -> None:
        """Check the running command against the usage list kept beside the helper.

        Args:
            file: The helper's own `__file__`; its usage list is the `.yaml` file of the same name.

        Raises:
            UsedByError: When `LAYER_COMMAND` is not set, the usage list cannot be read, or it does not list the
                command.
        """
        helper = Path(file)
        listing = helper.with_suffix('.yaml')
        shown = '/'.join(helper.parts[-3:])
        shown_list = '/'.join(listing.parts[-3:])
        command = os.environ.get('LAYER_COMMAND')
        if not command:
            raise UsedByError(f'LAYER_COMMAND is not set: {shown} can be imported only by a validator the layer runs')
        try:
            names = load_file(listing)
        except (OSError, YamlError) as error:
            raise UsedByError(f'{shown} has no usage list {shown_list}: {error}') from error
        self.commands = tuple(str(name) for name in names) if isinstance(names, list) else ()
        if command not in self.commands:
            raise UsedByError(f"command '{command}' uses {shown} but is not listed in {shown_list}")
