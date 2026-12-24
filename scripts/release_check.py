"""The end-to-end release check: a scripted MCP client, with no AI in it, against a real server."""
import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# pylint: disable=wrong-import-position
from tests.helpers import USER  # noqa: E402
from tests.helpers import Setup  # noqa: E402
from tests.helpers import base_config  # noqa: E402
from tests.helpers import free_port  # noqa: E402
from tests.integration.sshd import Sshd  # noqa: E402

ACCEPT = 'application/json, text/event-stream'


class Check:
    """One run of the release check: an instance, its server, and the client's calls."""

    def __init__(self, root, address):
        """Start an SSH server and a shell-gate instance under a scratch folder.

        Args:
            root: The scratch folder everything is made in.
            address: The address the server listens on and the client calls.
        """
        self.root = root
        self.address = address
        self.sshd = Sshd(root / 'sshd').start()
        self.port = free_port()
        targets = {
            'ssh': {'protocol': 'ssh', 'description': 'This machine over SSH.', 'host': '127.0.0.1',
                    'port': self.sshd.port, 'user': USER},
            'here': {'protocol': 'self', 'description': 'This machine.', 'run_as': os.environ.get(
                'SHELL_GATE_TEST_RUN_AS', USER)},
        }
        listen = {'address': address, 'port': self.port, 'allow_from': [address],
                  'tls': {'cert': 'keys/tls_cert.pem', 'key': 'keys/tls_key.pem'}}
        self.setup = Setup(root / 'instance', base_config(root / 'instance' / 'state', listen=listen, targets=targets,
                                                          target_groups={'all': ['here', 'ssh']},
                                                          default_target='ssh'))
        self.setup.install('sample', 'tough')
        self.cli('tls', 'init')
        done = self.cli('target', 'init', 'ssh', '--from', '127.0.0.1')
        self.sshd.allow(next(line for line in done.splitlines() if line.startswith('restrict')))
        self.setup.paths.known_hosts.write_text(self.sshd.known_hosts_line() + '\n')
        self.token = next(word for word in self.cli('token', 'create', 'release-check').split() if len(word) >= 43)
        self.server = subprocess.Popen([sys.executable, '-m', 'shell_gate', '--config', str(self.setup.paths.config),
                                        'serve'], stdout=(root / 'server.txt').open('w'), stderr=subprocess.STDOUT)
        self.url = f'https://{address}:{self.port}/mcp'
        self.http = httpx.Client(verify=str(self.setup.paths.tls_cert), timeout=60)
        self.wait_for_server()

    def cli(self, *argv, stdin=''):
        """Run `shell-gate` on the gate machine and return what it printed, failing loudly when it fails.

        Args:
            *argv: The arguments after `shell-gate`.
            stdin: Text written to the command's stdin.

        Returns:
            What the command printed on stdout.

        Raises:
            AssertionError: When the command fails, with its stderr.
        """
        done = subprocess.run([sys.executable, '-m', 'shell_gate', '--config', str(self.setup.paths.config), *argv],
                              capture_output=True, text=True, input=stdin, check=False)
        if done.returncode != 0:
            raise AssertionError(f'shell-gate {" ".join(argv)} failed: {done.stderr}')
        return done.stdout

    def wait_for_server(self):
        """Wait until the server listens.

        Raises:
            AssertionError: When the server does not listen within 60 seconds.
        """
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                with socket.create_connection((self.address, self.port), timeout=1):
                    return
            except OSError:
                time.sleep(0.2)
        raise AssertionError('the server did not start')

    def rpc(self, method, params=None):
        """Send one JSON-RPC request and return the response.

        Args:
            method: The JSON-RPC method.
            params: The request's params; None sends none.

        Returns:
            The HTTP response.
        """
        body = {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or {}}
        return self.http.post(self.url, json=body, headers={'Authorization': f'Bearer {self.token}',
                                                            'Accept': ACCEPT})

    def raw_tool(self, name, arguments):
        """Call a tool and return the answer's text as sent.

        Args:
            name: The tool to call.
            arguments: The tool's arguments.

        Returns:
            The text of the answer's one content block.
        """
        response = self.rpc('tools/call', {'name': name, 'arguments': arguments})
        return response.json()['result']['content'][0]['text']

    def tool(self, name, arguments):
        """Call a tool and return its decoded answer.

        Args:
            name: The tool to call.
            arguments: The tool's arguments.

        Returns:
            The answer, decoded from JSON.
        """
        return json.loads(self.raw_tool(name, arguments))

    def follow(self, job_id):
        """Follow a job with `wait_job` until it ends.

        Args:
            job_id: The job to follow.

        Returns:
            The job's last `wait_job` answer.

        Raises:
            AssertionError: When the job has not ended after 20 `wait_job` calls.
        """
        for _ in range(20):
            answer = self.tool('wait_job', {'job_id': job_id})
            if answer['status'] not in ('running', 'pending_approval'):
                return answer
        raise AssertionError(f'{job_id} never ended')

    def drop_after_sending(self, arguments):
        """Send a `run_command` and drop the connection before reading the answer, as a client that gives up does.

        Args:
            arguments: The `run_command` arguments.
        """
        body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                           'params': {'name': 'run_command', 'arguments': arguments}}).encode()
        request = (f'POST /mcp HTTP/1.1\r\nHost: {self.address}\r\nAuthorization: Bearer {self.token}\r\n'
                   f'Accept: {ACCEPT}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n')
        import ssl  # pylint: disable=import-outside-toplevel
        context = ssl.create_default_context(cafile=str(self.setup.paths.tls_cert))
        raw = socket.create_connection((self.address, self.port))
        with context.wrap_socket(raw, server_hostname=self.address) as conn:
            conn.sendall(request.encode() + body)
        time.sleep(1)

    def close(self):
        """Stop the server and the SSH server."""
        self.server.terminate()
        self.server.wait(timeout=30)
        self.sshd.stop()


def check(condition, message):
    """Fail the release check with a message when a condition does not hold.

    Args:
        condition: What must hold.
        message: What was checked, shown when it does not hold.

    Raises:
        AssertionError: When the condition does not hold, with the message.
    """
    if not condition:
        raise AssertionError(message)
    print(f'ok  {message}')


def run(gate):
    """Make every call the release check is made of, in order.

    Args:
        gate: The release check run, with its server started.
    """
    init = gate.rpc('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                   'clientInfo': {'name': 'release-check', 'version': '1'}})
    check('mcp-session-id' not in init.headers and init.json()['result']['instructions'], 'connects with a token')
    check('sample' in gate.tool('list_packs', {})['packs'], 'lists the packs')
    check('sample.slow' in gate.tool('list_commands', {'pack': 'sample'})['commands'], "lists a pack's commands")
    described = gate.tool('describe_command', {'cmds': ['sample.echo', 'sample.slow']})['commands']
    check(len(described) == 2 and 'ssh (default)' in described[0]['targets'], 'describes commands')
    quick = gate.tool('run_command', {'cmd': 'sample.echo', 'args': {'text': 'hello'}, 'request_key': 'quick-0001'})
    check(quick['status'] == 'succeeded' and '1  hello' in quick['tail'], 'a command that ends within wait_s, over SSH')
    here = gate.tool('run_command', {'cmd': 'sample.echo', 'args': {'text': 'here'}, 'request_key': 'here-0001',
                                     'target': 'here'})
    check(here['status'] == 'succeeded', 'a command on a self target')
    slow = gate.tool('run_command', {'cmd': 'sample.slow', 'args': {'seconds': 8}, 'request_key': 'slow-0001'})
    check(slow['status'] == 'running', 'a command that does not end within wait_s')
    check(gate.follow(slow['job_id'])['status'] == 'succeeded', 'followed with wait_job until it ends')
    approved = gate.tool('run_command', {'cmd': 'sample.manual', 'args': {}, 'request_key': 'approve-0001'})
    check(approved['decision'] == 'pending', 'a manual command waits for approval')
    gate.cli('approve', approved['job_id'])
    check(gate.follow(approved['job_id'])['status'] == 'succeeded', 'approved with shell-gate approve')
    rejected = gate.tool('run_command', {'cmd': 'sample.manual', 'args': {}, 'request_key': 'reject-0001'})
    gate.cli('reject', rejected['job_id'], '--reason', 'release check')
    final = gate.follow(rejected['job_id'])
    check(final['status'] == 'rejected' and 'release check' in final['reason'], 'rejected with a reason')
    denied = gate.tool('run_command', {'cmd': 'sample.nope', 'args': {}, 'request_key': 'denied-0001'})
    check(denied['decision'] == 'denied' and denied['job_id'], 'meets a denial, with a job id')
    long_job = gate.tool('run_command', {'cmd': 'tough.ticker', 'args': {'count': 300, 'pause': '0'},
                                         'request_key': 'long-0001', 'wait_s': 30})
    text = gate.raw_tool('read_output', {'job_id': long_job['job_id'], 'max_lines': 300})
    cut = text[:len(text) // 2]
    check('[end: line' not in cut and '"cursor"' not in cut, 'a cut answer has lost its end line and its cursor')
    for key, arguments in (('drop-quick-1', {'cmd': 'sample.echo', 'args': {'text': 'once'}}),
                           ('drop-slow-01', {'cmd': 'sample.slow', 'args': {'seconds': 5}})):
        arguments = dict(arguments, request_key=key)
        gate.drop_after_sending(arguments)
        again = gate.tool('run_command', arguments)
        check(again.get('repeat') is True, f'the same key returns the same job after a drop ({key})')
        listed = gate.tool('list_jobs', {'statuses': ['succeeded', 'running', 'pending_approval'], 'limit': 100})
        check(listed['jobs'].count(again['job_id']) == 1, f'list_jobs shows the job once ({key})')
        final = gate.follow(again['job_id'])
        check(final['status'] == 'succeeded' and final['lines'] <= 2, f'the command ran once ({key})')


def main():
    """Run the release check and exit non-zero on the first failure.

    Returns:
        0 when the release check passed, 1 when a check failed.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--address', default='127.0.0.1', help='the address the server listens on and clients use')
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        gate = Check(Path(folder), options.address)
        try:
            run(gate)
        except AssertionError as failure:
            print(f'FAILED  {failure}', file=sys.stderr)
            print((Path(folder) / 'server.txt').read_text(), file=sys.stderr)
            return 1
        finally:
            gate.close()
    print('the release check passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
