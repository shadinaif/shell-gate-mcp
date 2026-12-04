# Architecture

shell-gate-mcp sits between an AI agent and the servers it manages over SSH. The agent never gets SSH access to them: it asks this layer to run a whitelisted command, and the layer validates, logs, runs and reports.

Nothing in the engine is tied to one kind of server: a command runs whatever its definition says, on any host the layer can reach over SSH, or on the gate machine itself: the laptop or Linux server that runs the layer, as [topology.md](topology.md#the-three-machines) describes. Command packs live in their own repositories, not in this one; these docs use `lxc` and `git` only as examples.

These docs are the single record of every decision and rule. Nothing about the design lives only in someone's head, a chat, or an assistant's memory: if it is not written here, it has not been decided.

## Documents

| Document | What it covers |
|---|---|
| [topology.md](topology.md) | The three machines, how a request travels, where code lives and where it runs |
| [mcp-interface.md](mcp-interface.md) | The MCP tools the agent sees, their arguments, jobs and output |
| [targets.md](targets.md) | Where commands run: SSH servers and the gate machine, target groups, keys and host keys |
| [wrappers.md](wrappers.md) | How a command runs on its target: the wrapper interface every protocol meets, and the SSH and `self` wrappers |
| [commands.md](commands.md) | How a command is defined on disk: `command.yaml`, `exec`, scripts |
| [validation.md](validation.md) | The checks every request passes, argument validators, shared helpers and their usage lists |
| [configuration.md](configuration.md) | The instance's own configuration file: where it lives and what it holds |
| [approvals.md](approvals.md) | How a person approves a manual command: commands on the gate machine and channels such as Telegram and Slack |
| [project-setup.md](project-setup.md) | The Python version, tools and libraries the code is built with |
| [code-style.md](code-style.md) | The rules the code, the tests and the comments are written to: an implementation guideline |
| [tool-settings.md](tool-settings.md) | The exact settings of `tox.ini`, `setup.cfg` and `.editorconfig` the code starts with: an implementation guideline |
| [testing.md](testing.md) | How the layer is tested: the fake runner, a throwaway SSH server, the test packs and the release checks |
| [failure-handling.md](failure-handling.md) | Fail hard, nothing silent: startup checks and runtime failure states |
| [decisions.md](decisions.md) | Every decision, with its reason and the alternatives that were rejected |

## Ground rules

1. **The layer enforces; nothing else does.** Instructions to the agent (a skill, a prompt, a tool description) guide it but are never a security boundary. Every rule that matters is checked by the layer, so it holds even if the agent ignores every instruction.
2. **Fail hard, nothing silent.** Any invalid definition, broken validator, bookkeeping mistake or lost connection produces a loud, explicit error. Nothing is skipped, defaulted or passed quietly. See [failure-handling.md](failure-handling.md).
3. **Commands are data.** Adding or changing a command means installing or updating a pack with `shell-gate pack`, or editing a local pack under `commands/`. It never means changing the server's code.
4. **The agent never holds the keys.** The SSH keys stay on the gate machine, and the agent can never write to the gate machine's copy of `commands/`.
5. **Arguments are named, typed and closed.** Every argument has a name and a type, and anything unknown is rejected.
6. **No log, no run.** A request that cannot be written to the audit log first is refused.

These rules hold for every setup but three, each of which the engineer chooses knowingly:

- **A `self` target whose `run_as` is the layer's own user** can reach everything the layer can, including the keys, `commands/` and `shell-gate approve`, as [targets.md](targets.md#the-gate-machine-as-a-target-self) warns.
- **An MCP client on the gate machine itself,** through a loopback `listen` address, which is meant for development and testing only. A client that runs as the layer's own user can reach everything the layer can, as [topology.md](topology.md#where-the-server-listens) warns.
- **An agent that runs where it can reach the server's own login,** such as an agent's client run directly on the engineer's laptop, as the engineer, when the layer runs on a server the engineer reaches over SSH. Through that login the agent can reach the server's user, and with it everything the layer can: the keys, `commands/`, `shell-gate approve` and `shell-gate pack`. The layer cannot see where the agent runs. A guide planned for the user documentation gives the setups that keep the agent away from that login: a VM, or a separate user on the laptop that does not hold it.

## How to read these docs

What is written in the documents above is decided. Anything proposed but not yet decided is marked **(open)** where it comes up. Work set aside for after the first release is in [docs/roadmap/](../roadmap/README.md), and nothing there is decided.

The records of past reviews of these docs are in the [archive](../archive/README.md). They are history, not decisions: never a source for the design, and where one disagrees with the documents above, the documents hold.
