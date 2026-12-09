# shell-gate-mcp

**A gate, not a shell: your AI agent runs only the commands you defined, with keys it never sees.**

An MCP server that lets an AI agent run commands on your servers without ever holding SSH access to them. It follows the MCP specification over Streamable HTTP, and nothing in what it tells the agent is written for one client. No particular client is promised to work: clients differ in ways no server controls.

The agent asks shell-gate-mcp to run a named command with named arguments. shell-gate-mcp checks the request against a whitelist of commands, validates the arguments, logs the request, runs the command on the target it names (a server over SSH, or the machine shell-gate-mcp itself runs on: your laptop or a Linux server), and hands the output back through a job id that the agent follows until the job ends.

The commands are yours to define, for any server you can reach over SSH, in command packs that live in their own repositories. The docs use `lxc` and `git` in their examples.

## Status

The first release is built, for Linux and macOS, and not yet published. What the code decided on its own, the changes the architecture needs to match it, and what has not run yet, such as the CI on macOS, are in [docs/implementation/decisions.md](docs/implementation/decisions.md).

## Documentation

How to install, set up and use it is in the [user guide](docs/guide/README.md).

All decisions and rules live in [docs/architecture/](docs/architecture/README.md). If a decision is not written there, it has not been made.

Features set aside for after the first release are in the [roadmap](docs/roadmap/README.md).

## License

Licensed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for the copyright notice.
