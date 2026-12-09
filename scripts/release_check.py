"""The release gate: a scripted MCP client, with no AI in it, run against a real server; it passes or fails the same way."""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.sshd import Sshd  # noqa: E402  pylint: disable=wrong-import-position

SHELL_GATE = [sys.executable, '-m', 'shell_gate.cli']


class Check:
    """Counts each step, and says which failed."""

    def __init__(self) -> None:
        self.failed: list[str] = []

    def that(self, ok: bool, label: str, detail: Any = '') -> None:
        """Record one step."""
        print(f"{'PASS' if ok else 'FAIL'}  {label}" + ('' if ok else f'  {detail}'), flush=True)
        if not ok:
            self.failed.append(label)


def gate(config: Path, *argv: str, answer: str = 'y\n') -> subprocess.CompletedProcess[str]:
    """Run one shell-gate command for the instance."""
    return subprocess.run([*SHELL_GATE, '--config', str(config), *argv], input=answer, capture_output=True,
                          text=True, check=False)


def setup(base: Path, address: str, port: int, sshd: Sshd) -> tuple[Path, str]:
    """An instance with a self target and an SSH target, TLS on, the sample pack installed, and a token."""
    base.mkdir(mode=0o700)
    config = base / 'config.yaml'
    jobs = base / 'ssh jobs'
    jobs.mkdir(mode=0o700)
    data = {
        'listen': {'address': address, 'port': port, 'allow_from': [address], 'tls': 'disabled'},
        'targets': {
            'here': {'protocol': 'self', 'description': 'This machine.', 'run_as': getpass.getuser(),
                     'job_dir': str(base / 'self jobs')},
            'box': {'protocol': 'ssh', 'description': 'Over SSH.', 'host': '127.0.0.1', 'port': sshd.port,
                    'user': getpass.getuser(), 'job_dir': str(jobs)},
        },
        'target_groups': {'all': ['here', 'box']},
        'default_target': 'here', 'default_group': 'all',
        'storage': {'dir': str(base / 'state')},
    }
    (base / 'self jobs').mkdir(mode=0o700)
    config.write_text(json.dumps(data))
    config.chmod(0o600)
    sshd.allow(gate(config, 'target', 'init', 'box').stdout.strip().splitlines()[-1])
    gate(config, 'target', 'add', 'box')
    gate(config, 'tls', 'init')
    data['listen']['tls'] = {'cert': 'keys/tls_cert.pem', 'key': 'keys/tls_key.pem'}
    config.write_text(json.dumps(data))
    gate(config, 'pack', 'install', f"{ROOT / 'tests' / 'fixtures' / 'packs'}#sample", answer='y\ny\n')
    token = gate(config, 'token', 'create', 'release-check').stdout.strip()
    return config, token


async def scripted(url: str, token: str, cafile: Path, config: Path, check: Check) -> None:
    """Every step an agent takes, in a fixed order."""
    def tls_client(**kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(verify=ssl.create_default_context(cafile=str(cafile)), **kwargs)

    async with streamablehttp_client(url, headers={'Authorization': f'Bearer {token}'},
                                     httpx_client_factory=tls_client) as (read, write, _):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            check.that(bool(init.instructions), 'the instructions arrive when the client connects')

            async def call(name: str, **arguments: Any) -> tuple[dict[str, Any], bool]:
                result = await session.call_tool(name, arguments)
                return json.loads(result.content[0].text), bool(result.isError)

            packs, _ = await call('list_packs')
            check.that(packs['packs'].startswith('sample  6 commands'), 'list_packs lists the pack', packs)
            listed, _ = await call('list_commands', pack='sample')
            check.that('sample.manual  manual' in listed['commands'], 'list_commands lists its commands', listed)
            described, _ = await call('describe_command', cmds=['sample.echo', 'sample.slow'])
            check.that('box  Over SSH.' in described['commands'][0]['targets'], 'describe_command gives targets')
            for target in ('here', 'box'):
                quick, _ = await call('run_command', cmd='sample.echo', args={'text': f'on {target}'},
                                      request_key=f'echo-{target}-{time.time_ns()}', target=target)
                check.that(quick.get('status') == 'succeeded' and f'on {target}' in quick.get('tail', ''),
                           f'a command ends within wait_s on {target}', quick)
                slow, _ = await call('run_command', cmd='sample.slow', args={'seconds': 8},
                                     request_key=f'slow-{target}-{time.time_ns()}', target=target, wait_s=1)
                check.that(slow.get('status') == 'running', f'a command that does not end answers running on {target}')
                final: dict[str, Any] = {}
                for _ in range(3):
                    final, _ = await call('wait_job', job_id=slow['job_id'], wait_s=30)
                    if final.get('status') != 'running':
                        break
                check.that(final.get('status') == 'succeeded' and final.get('lines') == 3,
                           f'wait_job follows it to its end on {target}', final)
            for decision in ('approve', 'reject'):
                pending, _ = await call('run_command', cmd='sample.manual', args={},
                                        request_key=f'manual-{decision}-{time.time_ns()}')
                check.that(pending.get('decision') == 'pending', f'a manual command waits, to {decision}')
                done = gate(config, decision, pending['job_id'])
                check.that(done.returncode == 0, f'shell-gate {decision} reaches the server', done.stderr)
                after, _ = await call('wait_job', job_id=pending['job_id'], wait_s=15)
                wanted = 'succeeded' if decision == 'approve' else 'rejected'
                check.that(after.get('status') == wanted, f'the job ends as {wanted}', after)
            denied, _ = await call('run_command', cmd='sample.nope', args={}, request_key=f'nope-{time.time_ns()}')
            check.that(denied.get('decision') == 'denied' and 'hint' in denied, 'a denial is a job with a hint', denied)
            refused, is_error = await call('wait_job', job_id='j-0', wait_s=31)
            check.that(is_error and 'wait_job wait_s must be at most 30' in refused['errors'], 'a refused call')


def main() -> int:
    """Run the release check and return 0 only when every step passed."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--address', default='127.0.0.1', help='the listen address, the one clients reach')
    parser.add_argument('--keep', action='store_true', help='keep the instance folder for a look afterwards')
    args = parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix='shell-gate-release-'))
    sshd = Sshd(folder / 'sshd')
    check = Check()
    server = None
    try:
        port = 18000 + os.getpid() % 1000
        config, token = setup(folder / 'instance', args.address, port, sshd)
        server = subprocess.Popen([*SHELL_GATE, '--config', str(config), 'serve'], stderr=subprocess.PIPE,
                                  text=True)
        assert server.stderr is not None
        for line in server.stderr:
            print(f'  server: {line.rstrip()}', flush=True)
            if 'shell-gate serving' in line or 'cannot start' in line:
                break
        check.that(server.poll() is None, 'the server starts')
        url = f'https://{args.address}:{port}/mcp'
        asyncio.run(scripted(url, token, config.parent / 'keys' / 'tls_cert.pem', config, check))
        jobs = gate(config, 'jobs')
        check.that(jobs.returncode == 0 and not jobs.stdout.strip(), 'no job is left running', jobs.stdout)
        log = gate(config, 'log', '--summary')
        check.that(re.search(r'Denied requests\s+1', log.stdout) is not None, 'the summary counts the denial',
                   log.stdout)
    finally:
        if server is not None:
            server.terminate()
            server.wait(timeout=30)
        sshd.stop()
        if not args.keep:
            shutil.rmtree(folder, ignore_errors=True)
    print('release check passed' if not check.failed else f'release check FAILED: {len(check.failed)} steps')
    return 0 if not check.failed else 1


if __name__ == '__main__':
    sys.exit(main())
