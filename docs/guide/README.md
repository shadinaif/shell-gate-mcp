# User guide

How to install shell-gate-mcp, set it up on a laptop or a server, connect an agent's client, add targets, approve commands and write packs. The design behind every step is in [docs/architecture/](../architecture/README.md); this guide only says what to do.

| Guide | For |
|---|---|
| [install.md](install.md) | Installing the layer and starting it for the first time |
| [laptop.md](laptop.md) | The laptop setup: the agent's client in a VM, on Linux or macOS |
| [server.md](server.md) | The server setup: a dedicated user on a Linux server, started at boot |
| [clients.md](clients.md) | Connecting Claude Code, Cursor, VS Code or Codex CLI, and trusting the TLS certificate |
| [targets.md](targets.md) | SSH targets, jump hosts, the gate machine as a `self` target, and keeping `self` commands apart |
| [approvals.md](approvals.md) | Approving on the gate machine, a narrow `sudo` rule for approvers, and the Telegram and Slack channels |
| [packs.md](packs.md) | Installing packs, and writing one |
| [operations.md](operations.md) | Running it as a service, reloading, the audit log, rotation, and keeping the keys safe |
