"""Client tokens: one per client, shown once, kept only as a hash in `tokens.yaml`."""
import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from shell_gate.audit import utc_stamp
from shell_gate.names import name_problem
from shell_gate.paths import write_private
from shell_gate.yamlio import dumps, load_file


class TokenError(Exception):
    """A token command that cannot be done."""


@dataclass
class TokenRecord:
    """A token as kept: its name, the hash of its value, when it was made and when it was revoked."""

    name: str
    hash: str
    created: str
    revoked: str | None


def digest(value: str) -> str:
    """Return the hash a token is kept as.

    Args:
        value: The token as the client sends it.

    Returns:
        The SHA-256 of the token, in hex.
    """
    return hashlib.sha256(value.encode('utf-8', errors='surrogateescape')).hexdigest()


class TokenStore:
    """`tokens.yaml`, read on every use, so a revoked token stops working at once."""

    def __init__(self, path: Path) -> None:
        """Use a token file; it is read on every call, never cached.

        Args:
            path: The `tokens.yaml` file; it need not exist yet.
        """
        self.path = path

    def records(self) -> list[TokenRecord]:
        """Return every token ever made, revoked ones included.

        Returns:
            The records, oldest first; none when the file does not exist yet.
        """
        if not self.path.exists():
            return []
        data = load_file(self.path) or []
        return [TokenRecord(name=str(item['name']), hash=str(item['hash']), created=str(item['created']),
                            revoked=None if item.get('revoked') is None else str(item['revoked'])) for item in data]

    def _save(self, records: list[TokenRecord]) -> None:
        """Write every record back to the file, readable by its owner only.

        Args:
            records: Every token ever made, revoked ones included.
        """
        data = [{'name': record.name, 'hash': record.hash, 'created': record.created, 'revoked': record.revoked}
                for record in records]
        write_private(self.path, dumps(data).encode())

    def create(self, name: str) -> str:
        """Make a token of 256 random bits under a name no token in use holds, and return it, once.

        Args:
            name: The name the token is known by in the audit log and in the job list.

        Returns:
            The token; only its hash is kept, so it is never shown again.

        Raises:
            TokenError: When the name breaks the naming rule, or a token in use already holds it.
        """
        problem = name_problem(name)
        if problem:
            raise TokenError(f'token name {name!r} {problem}')
        records = self.records()
        if any(record.name == name and record.revoked is None for record in records):
            raise TokenError(f"a token named '{name}' is in use; revoke it first")
        value = secrets.token_urlsafe(32)
        records.append(TokenRecord(name=name, hash=digest(value), created=utc_stamp(time.time()), revoked=None))
        self._save(records)
        return value

    def revoke(self, name: str) -> None:
        """Revoke the token in use under a name.

        Args:
            name: The name of the token to revoke.

        Raises:
            TokenError: When no token in use holds the name.
        """
        records = self.records()
        live = [record for record in records if record.name == name and record.revoked is None]
        if not live:
            raise TokenError(f"no token named '{name}' is in use")
        for record in live:
            record.revoked = utc_stamp(time.time())
        self._save(records)

    def identify(self, value: str) -> tuple[str, str | None]:
        """Return ('valid', name), ('revoked', name) or ('unknown', None), comparing in constant time.

        Args:
            value: The token as the client sent it.

        Returns:
            Whether the token is valid, revoked or unknown, and the name it was made under.
        """
        wanted = digest(value)
        found: tuple[str, str | None] = ('unknown', None)
        for record in self.records():
            if hmac.compare_digest(record.hash, wanted):
                found = ('valid', record.name) if record.revoked is None else ('revoked', record.name)
        return found
