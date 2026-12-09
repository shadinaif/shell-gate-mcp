"""The instance's own `known_hosts`: pinned host keys, looked up and fingerprinted without reading any SSH config."""
from __future__ import annotations

import base64
import hashlib
from pathlib import Path


def host_pattern(host: str, port: int) -> str:
    """How `known_hosts` names a host: bare on port 22, `[host]:port` otherwise."""
    return host if port == 22 else f'[{host}]:{port}'


def pinned_keys(path: Path, host: str, port: int) -> list[tuple[str, str]]:
    """The (key type, base64 key) pairs pinned for a host, read on every use so `target add` applies at once."""
    if not path.exists():
        return []
    wanted = host_pattern(host, port)
    found = []
    for row in path.read_text(encoding='utf-8').splitlines():
        parts = row.split()
        if len(parts) < 3 or row.startswith('#'):
            continue
        if wanted in parts[0].split(','):
            found.append((parts[1], parts[2]))
    return found


def fingerprint(key_b64: str) -> str:
    """The SHA256 fingerprint of a public key, as `ssh-keygen -l` shows it."""
    digest = hashlib.sha256(base64.b64decode(key_b64)).digest()
    return 'SHA256:' + base64.b64encode(digest).decode().rstrip('=')


def fingerprints(path: Path, host: str, port: int) -> list[str]:
    """Every pinned key's fingerprint for a host."""
    return [f'{kind} {fingerprint(key)}' for kind, key in pinned_keys(path, host, port)]
