"""Where an instance's files live, worked out from the user's records, never from `HOME` or `XDG_*`."""
import os
import pwd
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

FIXED_PATH = ('/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/local/sbin:/usr/bin:/usr/sbin:/bin:/sbin:'
              '/snap/bin')


def home_of_current_user() -> Path:
    """Return the home folder the system's user records give for the user this process runs as.

    Returns:
        The home folder.
    """
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def home_of(user: str) -> Path | None:
    """Return a user's home folder, or None when there is no such user.

    Args:
        user: The user name.

    Returns:
        The home folder, or None when there is no such user.
    """
    try:
        return Path(pwd.getpwnam(user).pw_dir)
    except KeyError:
        return None


def expand_home(text: str, home: Path | None = None) -> Path:
    """Return an absolute path, or one starting with `~/` read from the user's records; refuse anything else.

    Args:
        text: The path as written in the configuration: absolute, `~` or starting with `~/`.
        home: The home folder `~` stands for; None uses the current user's.

    Returns:
        The absolute path.

    Raises:
        ValueError: When the text is neither absolute nor starts with `~/`.
    """
    if text == '~':
        return home or home_of_current_user()
    if text.startswith('~/'):
        return (home or home_of_current_user()) / text[2:]
    if text.startswith('/'):
        return Path(text)
    raise ValueError(f'{text!r} is not an absolute path and does not start with ~/')


def default_config() -> Path:
    """Return the default configuration file.

    Returns:
        `~/.config/shell-gate/config.yaml`.
    """
    return home_of_current_user() / '.config' / 'shell-gate' / 'config.yaml'


def default_storage() -> Path:
    """Return the default storage folder.

    Returns:
        `~/.local/state/shell-gate`.
    """
    return home_of_current_user() / '.local' / 'state' / 'shell-gate'


@dataclass(frozen=True)
class InstancePaths:
    """The files of one instance, all next to its configuration file."""

    config: Path

    @classmethod
    def resolve(cls, config: str | Path | None) -> 'InstancePaths':
        """Return the paths for a `--config` value, or for the default file when there is none.

        Args:
            config: The `--config` value; None uses the default configuration file.

        Returns:
            The paths of the instance whose configuration file that is.
        """
        if config is None:
            return cls(default_config())
        return cls(Path(os.path.abspath(Path(config))))

    @property
    def base(self) -> Path:
        """Return the folder holding the configuration file."""
        return self.config.parent

    @property
    def commands(self) -> Path:
        """Return the `commands/` folder."""
        return self.base / 'commands'

    @property
    def keys(self) -> Path:
        """Return the `keys/` folder."""
        return self.base / 'keys'

    @property
    def known_hosts(self) -> Path:
        """Return the instance's own `known_hosts`."""
        return self.base / 'known_hosts'

    @property
    def tokens(self) -> Path:
        """Return `tokens.yaml`."""
        return self.base / 'tokens.yaml'

    @property
    def packs_lock(self) -> Path:
        """Return `commands/packs.lock`."""
        return self.commands / 'packs.lock'

    @property
    def tls_cert(self) -> Path:
        """Return the TLS certificate `tls init` writes."""
        return self.keys / 'tls_cert.pem'

    @property
    def tls_key(self) -> Path:
        """Return the TLS key `tls init` writes."""
        return self.keys / 'tls_key.pem'

    def target_key(self, name: str) -> Path:
        """Return an SSH target's key.

        Args:
            name: The SSH target.

        Returns:
            The private key, `keys/target-<name>_ed25519`.
        """
        return self.keys / f'target-{name}_ed25519'

    def jump_key(self, name: str) -> Path:
        """Return a jump host's key.

        Args:
            name: The jump host.

        Returns:
            The private key, `keys/jump-<name>_ed25519`.
        """
        return self.keys / f'jump-{name}_ed25519'

    @property
    def is_default(self) -> bool:
        """Return whether this is the default instance."""
        return self.config == default_config()


def owner_only(path: Path) -> bool:
    """Return whether a file or folder can be read only by its owner.

    Args:
        path: The file or folder to check.

    Returns:
        True when neither its group nor others have any permission on it.
    """
    return stat.S_IMODE(path.stat().st_mode) & 0o077 == 0


def write_private(path: Path, data: bytes) -> None:
    """Write a file readable only by its owner, replacing it in one step.

    Args:
        path: The file to write.
        data: Its new contents.
    """
    temporary = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, 'wb') as handle:
        handle.write(data)
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def backup_copy(config: Path, raw: bytes, clock: Callable[[], float] = time.time) -> Path:
    """Keep the bytes a start or a reload applied, unless the latest copy holds them already, and return the copy.

    Args:
        config: The configuration file; the copies sit next to it.
        raw: The bytes that were applied.
        clock: Returns the time the copy's name is stamped with; tests replace it.

    Returns:
        The copy holding the bytes: the latest one, or the new one.
    """
    copies = sorted(config.parent.glob(f'{config.name}.*.bak'))
    if copies and copies[-1].read_bytes() == raw:
        return copies[-1]
    stamp = time.strftime('%Y%m%d-%H%M%S', time.gmtime(clock()))
    path = config.with_name(f'{config.name}.{stamp}.bak')
    write_private(path, raw)
    return path
