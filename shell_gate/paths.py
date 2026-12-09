"""Where an instance keeps its files, worked out the same way on Linux and macOS."""
from __future__ import annotations

import os
import pwd
from dataclasses import dataclass
from pathlib import Path


def home_of_current_user() -> Path:
    """
    Return the home folder of the user the process runs as, from the system's user records.

    `HOME` is never read: `sudo -u` may leave the person's own `HOME` in place, and a command run that way must still
    find the server user's files.
    """
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def expand_home(value: str, home: Path) -> Path:
    """Expand a leading `~/` against the given home folder; any other path is returned as it is."""
    if value == '~':
        return home
    if value.startswith('~/'):
        return home / value[2:]
    return Path(value)


def default_config_path() -> Path:
    """Return the fixed default configuration file, which never follows `XDG_CONFIG_HOME`."""
    return home_of_current_user() / '.config' / 'shell-gate' / 'config.yaml'


def default_storage_dir() -> Path:
    """Return the fixed default storage folder, which never follows `XDG_STATE_HOME`."""
    return home_of_current_user() / '.local' / 'state' / 'shell-gate'


@dataclass(frozen=True)
class InstancePaths:
    """The files that sit next to the configuration file in use."""

    config: Path

    @property
    def base(self) -> Path:
        """The folder holding the configuration file."""
        return self.config.parent

    @property
    def commands(self) -> Path:
        """The packs and `packs.lock`."""
        return self.base / 'commands'

    @property
    def keys(self) -> Path:
        """The SSH keys and the TLS certificate."""
        return self.base / 'keys'

    @property
    def known_hosts(self) -> Path:
        """The pinned host keys."""
        return self.base / 'known_hosts'

    @property
    def tokens(self) -> Path:
        """The token names and hashes."""
        return self.base / 'tokens.yaml'

    @property
    def packs_lock(self) -> Path:
        """The record of every installed pack."""
        return self.commands / 'packs.lock'

    def target_key(self, target: str) -> Path:
        """The private key of an SSH target."""
        return self.keys / f'target-{target}_ed25519'

    def jump_key(self, jump: str) -> Path:
        """The private key of a jump host."""
        return self.keys / f'jump-{jump}_ed25519'

    @property
    def is_default(self) -> bool:
        """Whether this is the default configuration file."""
        return self.config == default_config_path()


def owner_only(path: Path) -> bool:
    """Whether the path belongs to the current user and nobody else may read, write or enter it."""
    info = path.stat()
    return info.st_uid == os.getuid() and (info.st_mode & 0o077) == 0
