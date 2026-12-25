"""Shared helpers for the tests: an instance on disk, configuration builders, a fake runner and a fake clock."""
# pylint: disable=redefined-outer-name
import asyncio
import itertools
import json
import os
import pwd
import shlex
import shutil
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from shell_gate.packs.catalog import pack_hash
from shell_gate.paths import InstancePaths

FIXTURES = Path(__file__).parent / 'fixtures'
PACK_REPO = FIXTURES / 'packrepo'
TOUGH_REPO = FIXTURES / 'toughrepo'
USER = pwd.getpwuid(os.getuid()).pw_name
HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)


def free_port() -> int:
    """Return a TCP port on 127.0.0.1 that nothing listens on right now."""
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return int(probe.getsockname()[1])


def write_private(path: Path, text: str | bytes) -> Path:
    """Write a file readable only by its owner, creating its folder, and return its path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode() if isinstance(text, str) else text
    path.write_bytes(data)
    path.chmod(0o600)
    return path


def base_config(state_dir: Path, **changes: Any) -> dict[str, Any]:
    """Return a configuration that passes every check, with a `self` target as this user, changed by `changes`.

    A change whose value is None removes that top-level section.
    """
    config: dict[str, Any] = {
        'listen': {
            'address': '127.0.0.1',
            'port': 8750,
            'allow_from': ['127.0.0.1'],
            'tls': 'disabled',
        },
        'targets': {
            'here': {'protocol': 'self', 'description': 'This machine.', 'run_as': USER},
        },
        'target_groups': {'all': ['here']},
        'default_target': 'here',
        'default_group': 'all',
        'storage': {'dir': str(state_dir)},
    }
    for key, value in changes.items():
        if value is None:
            config.pop(key, None)
        else:
            config[key] = value
    return config


class Setup:
    """An instance on disk: a configuration file, its `commands/` and `keys/`, and a storage folder."""

    def __init__(self, root: Path, config: dict[str, Any] | None = None) -> None:
        self.root = root
        self.paths = InstancePaths(root / 'config' / 'config.yaml')
        self.storage = root / 'state'
        self.storage.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.paths.commands.mkdir(parents=True, exist_ok=True)
        self.paths.keys.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(self.paths.known_hosts, '')
        write_private(self.paths.tokens, '[]\n')
        write_private(self.paths.packs_lock, '{}\n')
        self.config: dict[str, Any] = {}
        self.write_config(config if config is not None else base_config(self.storage))

    def write_config(self, config: dict[str, Any]) -> None:
        """Write `config` as the instance's configuration file, as JSON, which YAML 1.2 reads as it is."""
        self.config = config
        write_private(self.paths.config, json.dumps(config, indent=2))

    def change(self, **changes: Any) -> None:
        """Change top-level sections of the configuration and write it again."""
        config = dict(self.config)
        for key, value in changes.items():
            if value is None:
                config.pop(key, None)
            else:
                config[key] = value
        self.write_config(config)

    @property
    def raw(self) -> bytes:
        """Return the configuration file's bytes."""
        return self.paths.config.read_bytes()

    def install(self, *packs: str, local: bool = False) -> None:
        """Copy packs from the fixture repository into `commands/` and record them in `packs.lock`."""
        for name in packs:
            source = PACK_REPO / name if (PACK_REPO / name).exists() else TOUGH_REPO / name
            shutil.copytree(source, self.paths.commands / name)
        self.lock(local=local)

    def lock(self, local: bool = False) -> None:
        """Write `packs.lock` for every pack now in `commands/`, from git or local."""
        entries: dict[str, Any] = {}
        for folder in sorted(self.paths.commands.iterdir()):
            if not folder.is_dir():
                continue
            if local:
                entries[folder.name] = {
                    'source': f'local:{PACK_REPO}#{folder.name}',
                    'version': '0.1.0',
                    'local': True,
                }
            else:
                entries[folder.name] = {
                    'source': f'https://example.test/packs#{folder.name}',
                    'ref': 'v0.1.0',
                    'commit': '0' * 40,
                    'version': '0.1.0',
                    'hash': pack_hash(folder),
                }
        write_private(self.paths.packs_lock, json.dumps(entries, indent=2))


class FakeClock:
    """A wall clock and a monotonic clock that move only when a test, or a fake sleep, moves them."""

    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def time(self) -> float:
        """Return the fake time."""
        return self.now

    def advance(self, seconds: float) -> None:
        """Move the fake time forward."""
        self.now += seconds

    async def sleep(self, seconds: float) -> None:
        """Move the fake time forward by `seconds` at once, and let other tasks run."""
        self.now += seconds
        await asyncio.sleep(0)


async def eventually(check: Callable[[], Any], seconds: float = 10.0) -> None:
    """Wait until `check` returns something true, failing the test after `seconds`."""
    deadline = asyncio.get_running_loop().time() + seconds
    while not check():
        if asyncio.get_running_loop().time() > deadline:  # pragma: no cover - only when a test fails
            raise AssertionError(f'never true within {seconds} s')
        await asyncio.sleep(0.01)


# The fake runner: it records what the layer would send, and answers with wrapper frames.

def started(keeper: int = 4100, group: int = 4101, boot: str = 'boot-1') -> bytes:
    """Return the `HELLO` and `STARTED` frames a starter sends once its keeper has recorded itself."""
    return f'SG1 HELLO\nSG1 STARTED {keeper} 900{keeper} {group} 900{group} {boot}\n'.encode()


def out(text: str) -> bytes:
    """Return an output record of one stdout line, as a tagger writes it."""
    return f'o. {text}\n'.encode()


def err(text: str) -> bytes:
    """Return an output record of one stderr line, as a tagger writes it."""
    return f'e. {text}\n'.encode()


def data(*records: bytes) -> bytes:
    """Return a `D` frame carrying the given output records."""
    payload = b''.join(records)
    return f'SG1 D {len(payload)}\n'.encode() + payload


def exit_frame(how: str = 'exited', code: int | None = 0, signal: str | None = None, kill_confirmed: bool = True,
               when: int = 1_800_000_100) -> bytes:
    """Return an `EXIT` frame as a reader sends the keeper's `exit` record."""
    code_text = '-' if code is None else str(code)
    signal_text = signal or '-'
    return f'SG1 EXIT {how} {code_text} {signal_text} {int(kill_confirmed)} {when}\n'.encode()


def frame(*words: str) -> bytes:
    """Return any other frame, such as `frame('GONE', '1', '0', 'same')`."""
    return ('SG1 ' + ' '.join(words) + '\n').encode()


@dataclass
class Call:
    """One channel the layer opened: the full argument list, the bytes on standard input and the session flag."""

    argv: list[str]
    stdin: bytes
    new_session: bool

    @property
    def line(self) -> str:
        """Return the command line the target's shell parses: the last argument of `ssh` or of `/bin/sh -c`."""
        return self.argv[-1]

    @property
    def words(self) -> list[str]:
        """Return the command line split as a POSIX shell splits it."""
        return shlex.split(self.line)

    @property
    def wrapper_args(self) -> list[str]:
        """Return what follows the wrapper's text: mode, job id, job_dir, timeout, offset, reason and the rest."""
        words = self.words
        if 'shell-gate' not in words:
            return ['']
        return words[words.index('shell-gate') + 2:]

    @property
    def mode(self) -> str:
        """Return the wrapper mode this channel runs: start, read, stop, clean or probe."""
        return self.wrapper_args[0]

    @property
    def env(self) -> dict[str, str]:
        """Return the variable assignments at the head of the command line."""
        heads = itertools.takewhile(lambda word: '=' in word and not word.startswith('/'), self.words)
        return dict(word.split('=', 1) for word in heads)


class FakeProc:
    """A channel process that prints scripted bytes, optionally pausing, then ends with a code."""

    def __init__(self, chunks: list[bytes | float] | None = None, *, code: int = 0, stderr: str = '',
                 hang: bool = False) -> None:
        self.chunks = list(chunks or [])
        self.code = code
        self.stderr = stderr
        self.hang = hang
        self.killed = False
        self.stdout = asyncio.StreamReader()
        self.done = asyncio.Event()
        self.feeder = asyncio.get_running_loop().create_task(self.feed())

    async def feed(self) -> None:
        """Feed the scripted chunks, then end the stream unless the process hangs."""
        for chunk in self.chunks:
            if isinstance(chunk, float):
                await asyncio.sleep(chunk)
            else:
                self.stdout.feed_data(chunk)
        if not self.hang:
            self.end()

    def end(self) -> None:
        """End the output stream and the process."""
        if not self.done.is_set():
            self.stdout.feed_eof()
            self.done.set()

    async def wait(self) -> int:
        """Wait for the process to end and return its code."""
        await self.done.wait()
        return self.code if not self.killed else -9

    def kill(self) -> None:
        """Kill the process: its stream ends at once."""
        self.killed = True
        self.feeder.cancel()
        self.end()

    async def stderr_text(self) -> str:
        """Return what the process printed to stderr."""
        await self.done.wait()
        return self.stderr


UNREACHABLE = 'ssh: connect to host 192.0.2.7 port 22: Connection refused'


@dataclass
class FakeLauncher:
    """The fake runner: records every channel the layer opens, and answers each from a script per mode."""

    calls: list[Call] = field(default_factory=list)
    scripts: dict[str, list[Callable[[], FakeProc]]] = field(default_factory=dict)

    def on(self, mode: str, *makers: Callable[[], FakeProc]) -> None:
        """Answer the next channels of `mode`, one maker each, in order."""
        self.scripts.setdefault(mode, []).extend(makers)

    def of(self, mode: str) -> list[Call]:
        """Return the channels opened in `mode`."""
        return [call for call in self.calls if call.mode == mode]

    async def __call__(self, argv: list[str], stdin: bytes, *, new_session: bool) -> FakeProc:
        call = Call(list(argv), stdin, new_session)
        self.calls.append(call)
        makers = self.scripts.get(call.mode, [])
        if makers:
            return makers.pop(0)()
        return FakeProc(code=255, stderr=UNREACHABLE)


def proc(*chunks: bytes | float, code: int = 0, stderr: str = '', hang: bool = False) -> Callable[[], FakeProc]:
    """Return a maker for a fake process, to give to `FakeLauncher.on`."""
    return lambda: FakeProc(list(chunks), code=code, stderr=stderr, hang=hang)


def audit_lines(storage: Path) -> list[dict[str, Any]]:
    """Return every entry of an instance's audit log."""
    path = storage / 'audit.log'
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]


def events(storage: Path, event: str) -> list[dict[str, Any]]:
    """Return the audit log entries of one event."""
    return [entry for entry in audit_lines(storage) if entry['event'] == event]


def make_cert(cert: Path, key: Path, names: list[str], *, days_old: int = 0, valid_days: int = 825,
              authority: bool = False) -> None:
    """Write a self-signed certificate and its key, as a person might place by hand, for tests of the TLS checks."""
    # pylint: disable=import-outside-toplevel
    import datetime
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    private = ec.generate_private_key(ec.SECP256R1())
    start = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_old)
    alt: list[x509.GeneralName] = []
    for name in names:
        try:
            alt.append(x509.IPAddress(ipaddress.ip_address(name)))
        except ValueError:
            alt.append(x509.DNSName(name))
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])])
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(start + datetime.timedelta(days=valid_days))
        .add_extension(x509.SubjectAlternativeName(alt), critical=False)
        .add_extension(x509.BasicConstraints(ca=authority, path_length=None), critical=True)
    )
    certificate = builder.sign(private, hashes.SHA256())
    cert.parent.mkdir(parents=True, exist_ok=True)
    cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    write_private(key, private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
