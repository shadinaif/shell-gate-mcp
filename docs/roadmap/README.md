# Roadmap

Features and tasks set aside for after the first release. Each one has its own file, with what it is, why it waits, and any design ideas already discussed.

Nothing here is decided. An entry records an idea so it is not lost; the decided design lives only in [docs/architecture/](../architecture/README.md). When an item is picked up, it becomes a planning task in [planning-tasks.md](../architecture/planning-tasks.md), its decisions are written into the architecture docs and recorded in [decisions.md](../architecture/decisions.md), and its file here is removed.

| Item | What it is |
|---|---|
| [Installing a pack under another name](install-under-another-name.md) | Installing two packs with the same name side by side, such as `--as acme-lxd` |
| [More approval channels](more-approval-channels.md) | Matrix, Discord, ntfy and channels written by others, beside Telegram and Slack |
| [Regular expressions in `search_output`](regex-search.md) | Searching job output with a regular expression, under a time limit |
| [Running on Windows](windows.md) | Porting the layer to Windows, what it costs, and why Docker does not solve it |
| [OpenClaw as a client](openclaw-as-a-client.md) | Testing the gate with an agent that takes instructions from chat apps |
| [Following a long job without polling](waiting-without-polling.md) | A `shell-gate wait` program in the VM that follows a job, so the model makes no turns while it runs |
| [Sharing jobs between tokens](sharing-jobs.md) | Letting a job started with one client token be followed or managed with another |
