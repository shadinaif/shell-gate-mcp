# Testing

## Without a real target

The layer sends every command through one runner per protocol. Tests check it at two levels.

### A fake runner, for the unit tests

In unit tests, a fake runner takes the real one's place and records exactly what would have been sent: the full `ssh` command line with every forced option, the quoted arguments, and the script on standard input. The tests assert on that record, for example:

- Every element is quoted, so `web; rm -rf /` arrives as one harmless argument.
- `-F none`, `IdentitiesOnly=yes`, `GlobalKnownHostsFile=/dev/null` and `PermitLocalCommand=no` are always there, and a target with a `jump` reaches its jump host with the jump host's own key and the same options.
- A script arrives with its `ARG_` variables and nothing else, and on a `self` target with only those, `HOME` and the fixed `PATH`, through `env -i`.

They are fast, need no network, and run on Linux and macOS alike.

### A real OpenSSH server in a container, for the integration tests

A throwaway OpenSSH server in a container, with a `shellgate` user, a `restrict,from=` key and a known host key, shows that real SSH behaves as the fake runner assumes:

- A changed host key is refused before anything runs, and so is a host key found only in the system's `/etc/ssh/ssh_known_hosts`.
- A key used from the wrong address is refused.
- A dropped connection does not stop the command, and the layer follows the job again once it reconnects.
- A server stopped and started again while a job runs follows the same job on from where it stopped.
- A job runs, is followed and is cleaned up in a `job_dir` whose name contains a space.
- A command still running when its `timeout_s` passes, with the target out of the layer's reach, is stopped by the wrapper on the target.
- `cancel_job` and `timeout_s` really stop the command on the server, and `kill_confirmed` says so.
- A script really arrives whole, and runs detached, and a connection that drops while it is sent never runs half of it.

These run on Linux CI. The container is only test equipment, never a way of running the layer.

## The test packs

Real packs live in their own repositories, so the engine's tests bring their own, under `tests/fixtures/`.

- **One sample pack uses every feature once:** an `exec` command, a script, a validator with a helper and its usage list, a command that ends within `wait_s`, one that does not, and a `manual` one. Every startup and runtime check has a real command to run against.
- **Its commands are harmless,** such as `echo` and `true`. It is never installed anywhere and never published, so nobody mistakes it for a real pack.
- **A set of packs is broken in exactly one way each,** one for every startup check, such as a `command.yaml` naming a missing validator, a schema without `additionalProperties: false`, or a helper without its `USED_BY` line. Each test asserts that startup refuses it with that check's exact message.
- **One pack has several problems at once,** and its test asserts that startup reports every one of them, not only the first.

### A client that cuts answers or gives up

- **A unit test checks that every block of output lines ends with its `[end: line N]`,** and that `cursor`, `done` and `truncated` come after the block in every answer.
- **The scripted end-to-end client also cuts answers on purpose,** at fewer characters than the server sends, as a client with a lower limit would. It checks that each cut answer has lost its end line and its `cursor`, so nothing in it claims a full page.
- **It also drops the connection on purpose** right after sending a `run_command`, once for a job that ends within seconds and once for one that does not, and checks that `list_jobs(statuses=["succeeded", "running", "pending_approval"])` shows the job both times, which is what an agent is told to check before retrying.

### Sizes of the guidance

- **A unit test measures the server's MCP `instructions` and every tool description** and fails when the instructions pass 2,000 characters or a tool description passes 600. The guidance is paid for on every turn of every session, as described in [mcp-interface.md](mcp-interface.md#guidance-for-the-agent), so it may grow only by changing the limit on purpose.
- **The same test checks the `hint`** that a lost agent's answer carries: one fixed text of at most 300 characters, and `load_instructions` returning exactly the `instructions` the server sends.
- **The same test checks the descriptions in the test packs:** a pack's and a command's `description` is one line of at most 120 characters.

## When each test runs

| When | What | Where |
|---|---|---|
| Every change | Unit tests | CI, on Linux and macOS |
| Every change | Integration tests against the OpenSSH container | CI, on Linux |
| Before each release | An end-to-end check driven by a scripted MCP client | On Linux and on a real Mac, each with a VM |

### The end-to-end check

A scripted MCP client, with no AI in it, runs from the VM against a real server: it connects with a token, lists the packs and a pack's commands, describes commands, runs a command that ends within `wait_s` and one that does not, has one approved with `shell-gate approve` and one rejected, meets a denial, and uses both an SSH target and a `self` target. It passes or fails the same way every time, so it is the release gate.

### No agent behaviour is tested

No test checks how an AI agent uses the gate, in any client or with any model. The project promises that the server follows the MCP specification and that nothing the agent reads is written for one client, as described in [mcp-interface.md](mcp-interface.md#what-is-promised-about-clients); how a model acts on the guidance is not promised. The layer enforces every rule whatever the agent does, and the guidance is improved from what is seen in use.
