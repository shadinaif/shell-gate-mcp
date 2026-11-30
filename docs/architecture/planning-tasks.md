# Planning tasks

The planning work left before implementation starts. A task is done when its decisions are written into the architecture docs and recorded in [decisions.md](decisions.md); then its box is ticked. Where another document marks something as **(open)**, the task for it is here. Work set aside for after the first release is in the [roadmap](../roadmap/README.md).

## Security and access

### [x] Approval flow

- Decided in [approvals.md](approvals.md): laptop commands plus built-in channels (Telegram and Slack first), the agent keeps working and can withdraw while a job waits, `rejected` and `expired` states with a 30-minute default, and every approval event logged on its own line.

### [x] SSH identity on the target server

- Decided in [targets.md](targets.md): several targets per instance, allowed through groups, picked by name; a dedicated key and a pinned host key per SSH target, with safety options forced on the command line; a dedicated, restricted user on each server; the laptop as a `self` target with a required `run_as`.

### [x] MCP transport and authentication

- Decided in [topology.md](topology.md) and [mcp-interface.md](mcp-interface.md): a required listen address and `allow_from`, port 8750 by default, an explicit TLS choice, one named token per client stored only as a hash. The firewall is outside the project.

## Commands

### [x] How script and validator files are found

- Decided in [commands.md](commands.md#the-files-a-command-uses): both are named in `command.yaml`, and a command folder holds only `command.yaml` and the files it names.

### [x] The helper guard's class name

- Decided in [validation.md](validation.md#usage-lists-every-helper-knows-who-uses-it): `UsedBy`.

### [x] Installing command packs

- Decided in [commands.md](commands.md): `shell-gate pack` installs from a git tag or commit or a local path, `commands/packs.lock` records every pack, installs and updates are reviewed before they apply, and a taken name is refused.

### [x] Instance configuration

- Decided in [configuration.md](configuration.md): one YAML file at `~/.config/shell-gate/config.yaml`, readable only by its owner, with `--config` for another path, read as YAML 1.2. It is written by hand only; commands save host keys, token hashes and SSH keys in their own files next to it. It holds `listen`, the targets and groups, `approvals` and `command_overrides`, and is checked at startup like everything else. Where the job folders and the audit log go is decided in the job and log storage task below.

## Interface

### [x] Reading part of a long output

- Decided in [mcp-interface.md](mcp-interface.md#reading-part-of-a-long-output): `tail` is an argument on `read_output`, and `search_output` is its own tool.
- The pattern is plain text, with `ignore_case`; regular expressions are on the roadmap.

### [x] Quick commands returning already finished

- Decided in [mcp-interface.md](mcp-interface.md#starting-a-command): `run_command` waits up to `wait_s`, 5 seconds by default, and a job that ended in time comes back finished, with its last lines or, with `tail`, its whole output when short. Every command answers the same way.

### [x] Default limits

- Decided in [configuration.md](configuration.md#defaults) and [mcp-interface.md](mcp-interface.md#why-no-call-blocks-for-more-than-30-seconds): the default `timeout_s` is 600 seconds; the validator timeout is 5 seconds, changed with `defaults.validator_timeout_s` up to 30 seconds; `wait_job` blocks for 30 seconds by default, and never longer.
- How much one page of output holds is its own task, kept for last.

### [x] Checking SSH at startup

- Decided in [failure-handling.md](failure-handling.md#reaching-the-targets): startup checks every SSH target and reports each result, but a target that cannot be reached does not stop it.

### [x] Guidance for the agent

- Decided in [mcp-interface.md](mcp-interface.md#guidance-for-the-agent): the server's MCP `instructions` and tool descriptions teach the agent how to use the gate, with no plugin. Skills that use the gate for a task are out of scope for this project.

## macOS

### [x] macOS support

The first release runs on macOS as well as Linux. Files live in the same places on both, as decided in [configuration.md](configuration.md#same-paths-on-linux-and-macos), the VM network is covered for both in [topology.md](topology.md#the-vm-network-on-each-system), the `run_as` setup and `bash` 5 in [targets.md](targets.md#the-laptop-as-a-target-self), and the service files in [topology.md](topology.md#running-the-server). Testing on both systems is part of the test strategy task.

## Operations and engineering

### [x] Job and log storage

- Decided in [configuration.md](configuration.md#storage): the job folders and the audit log live in `~/.local/state/shell-gate/`, or in `storage.dir`, which any other configuration file must set, with one server per folder.
- Finished job folders are kept for 30 days, or `storage.keep_jobs_days`, and the server removes older ones itself.
- The layer only ever appends to the audit log; rotation is left to the system's own tool.

### [x] Observing the agent

- Decided in [mcp-interface.md](mcp-interface.md#reading-the-audit-log): the audit log is JSON Lines, and `shell-gate log` shows it to a person, with filters.
- `shell-gate log --summary` counts denials, refused calls, rejections, expiries, ignored answers, refused connections and timed-out or lost jobs.

### [x] Test strategy

- Decided in [testing.md](testing.md): unit tests with a fake runner on Linux and macOS, integration tests against a throwaway OpenSSH server, a sample pack and one broken pack per startup check, and before each release a scripted end-to-end check on both systems and agent scenarios run by hand. The usage-list tests are in [validation.md](validation.md).

### [x] Project setup

- Decided in [project-setup.md](project-setup.md): Python 3.12 or newer, installed from PyPI with `uv tool install` or `pipx`, built on the official `mcp` SDK's low-level server with Streamable HTTP.
- Development uses `uv`, with a committed `uv.lock`. `tox` runs `pytest` with 100% branch coverage and the quality tools, locally and in CI, with a line width of 120, and `mypy` in strict mode, configured in `setup.cfg`.

## Kept for last

### [x] The cost of a job in the agent's context

Settled one question at a time, as recorded under [MCP interface](decisions.md#mcp-interface) in the decisions:

- What `wait_job` returns, in [mcp-interface.md](mcp-interface.md#what-wait_job-returns), with `wait_job(timeout_s=0)` in place of `job_status`.
- How much one answer holds: 32 KB, 100 lines for a `read_output` page and up to 1,000, and lines cut at 4 KB, in [How much one answer holds](mcp-interface.md#how-much-one-answer-holds).
- Output lines as one numbered block of text, in [How output lines are laid out](mcp-interface.md#how-output-lines-are-laid-out), and every answer as one text block of compact JSON, in [How an answer is sent](mcp-interface.md#how-an-answer-is-sent).
- `list_packs` first, then `list_commands(pack=...)` and `describe_command(cmds=[...])`, in [What the discovery tools return](mcp-interface.md#what-the-discovery-tools-return).
- `run_command` waiting up to `wait_s`, 5 seconds by default, in [Starting a command](mcp-interface.md#starting-a-command).
- A refused call listing every problem at once, in [How a refused call answers](mcp-interface.md#how-a-refused-call-answers).
- The size of the guidance, in [Guidance for the agent](mcp-interface.md#guidance-for-the-agent).

### [x] Following a long job without polling

- Decided: not in the first release. A job is followed with `wait_job`, and `run_command`'s `wait_s` saves the turn for jobs that end within seconds. The waiter, the client support found and the options set aside are on the [roadmap](../roadmap/waiting-without-polling.md).
