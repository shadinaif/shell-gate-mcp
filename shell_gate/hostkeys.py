"""Pinned host keys in the instance's own `known_hosts`, and their fingerprints."""
import base64
import binascii
import hashlib
from pathlib import Path


def fingerprint(key_line: str) -> str:
    """Return a key's SHA256 fingerprint, as SSH shows it, from `type base64` or a whole `known_hosts` line."""
    words = key_line.split()
    blob_text = next((word for word in words if word.startswith('AAAA')), words[-1] if words else '')
    try:
        blob = base64.b64decode(blob_text, validate=True)
    except (binascii.Error, ValueError):
        blob = blob_text.encode()
    return 'SHA256:' + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip('=')


def host_pattern(host: str, port: int) -> str:
    """Return how `known_hosts` names a host and port."""
    return host if port == 22 else f'[{host}]:{port}'


def pinned_keys(known_hosts: Path, host: str, port: int) -> list[str]:
    """Return the keys pinned for a host and port, as `type base64`."""
    if not known_hosts.exists():
        return []
    names = {host_pattern(host, port), f'[{host}]:{port}'}
    keys = []
    for line in known_hosts.read_text().splitlines():
        words = line.split()
        if len(words) < 3 or line.lstrip().startswith('#'):
            continue
        if names & set(words[0].split(',')):
            keys.append(f'{words[1]} {words[2]}')
    return keys


def replace_keys(known_hosts: Path, host: str, port: int, lines: list[str]) -> str:
    """Return `known_hosts` with every line for a host and port replaced by new ones."""
    names = {host_pattern(host, port), f'[{host}]:{port}'}
    kept = []
    if known_hosts.exists():
        for line in known_hosts.read_text().splitlines():
            words = line.split()
            if words and not line.lstrip().startswith('#') and names & set(words[0].split(',')):
                continue
            kept.append(line)
    return '\n'.join(kept + lines) + '\n'
