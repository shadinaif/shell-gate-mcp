"""Client tokens: one named token per client, kept only as a hash, compared in constant time."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shell_gate.audit import now_iso
from shell_gate.names import TOKEN_NAME
from shell_gate.yamlio import YamlFileError, dump, load_file

PREFIX = 'sg_'


class TokenError(Exception):
    """A token file or a token command that cannot go ahead."""


@dataclass(frozen=True)
class TokenEntry:
    """One token ever created: its name, the hash of its value, and when it was revoked, if it was."""

    name: str
    hash: str
    created: str
    revoked: str | None


def _hash(token: str) -> str:
    return 'sha256:' + hashlib.sha256(token.encode('utf-8', 'surrogatepass')).hexdigest()


def read_tokens(path: Path) -> list[TokenEntry]:
    """Read `tokens.yaml`, which is read on every use so a revoke applies at once."""
    if not path.exists():
        return []
    try:
        data = load_file(path)
    except YamlFileError as error:
        raise TokenError(str(error)) from error
    if data is None:
        return []
    if not isinstance(data, list):
        raise TokenError(f'{path}: must be a list of tokens')
    entries = []
    for item in data:
        if not isinstance(item, dict) or not {'name', 'hash', 'created'} <= set(item):
            raise TokenError(f'{path}: every token needs name, hash and created')
        entries.append(TokenEntry(str(item['name']), str(item['hash']), str(item['created']),
                                  str(item['revoked']) if item.get('revoked') else None))
    return entries


def _write(path: Path, entries: list[TokenEntry]) -> None:
    data: list[dict[str, Any]] = []
    for entry in entries:
        item: dict[str, Any] = {'name': entry.name, 'hash': entry.hash, 'created': entry.created}
        if entry.revoked:
            item['revoked'] = entry.revoked
        data.append(item)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + '.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        handle.write(dump(data))
    os.replace(tmp, path)


def create(path: Path, name: str) -> str:
    """Create a token under a name no token in use holds, and return its value, which is shown only once."""
    if not TOKEN_NAME.match(name):
        raise TokenError(f'token name {name!r} must start with a lowercase letter, then letters, digits, hyphens')
    entries = read_tokens(path)
    if any(entry.name == name and entry.revoked is None for entry in entries):
        raise TokenError(f'a token named {name} is still in use; revoke it first to keep the name')
    value = PREFIX + secrets.token_urlsafe(32)
    entries.append(TokenEntry(name, _hash(value), now_iso(), None))
    _write(path, entries)
    return value


def revoke(path: Path, name: str) -> None:
    """Revoke the token in use under a name; its jobs carry on and its waiting jobs can still be approved."""
    entries = read_tokens(path)
    found = False
    updated = []
    for entry in entries:
        if entry.name == name and entry.revoked is None:
            entry = TokenEntry(entry.name, entry.hash, entry.created, now_iso())
            found = True
        updated.append(entry)
    if not found:
        raise TokenError(f'no token in use is named {name}')
    _write(path, updated)


def identify(path: Path, presented: str) -> TokenEntry | None:
    """The entry whose hash matches the presented token, compared in constant time, or None for an unknown one."""
    digest = _hash(presented)
    match = None
    for entry in read_tokens(path):
        if hmac.compare_digest(entry.hash, digest):
            match = entry
    return match
