# Roadmap

Features and tasks set aside for after the first release. Each one has its own file, with what it is, why it waits, and any design ideas already discussed.

Nothing here is decided. An entry records an idea so it is not lost; the decided design lives only in [docs/architecture/](../architecture/README.md). When an item is picked up, its decisions are written into the architecture docs and recorded in [decisions.md](../architecture/decisions.md), and its file here is removed.

| Item | What it is |
|---|---|
| [More approval channels](more-approval-channels.md) | Matrix, Discord, ntfy and channels written by others, beside Telegram and Slack |
| [Regular expressions in `search_output`](regex-search.md) | Searching job output with a regular expression, under a time limit |
| [Running on Windows](windows.md) | Porting the layer to Windows, and what it costs |
| [Following a long job without polling](waiting-without-polling.md) | A `shell-gate wait` program on the agent's machine that follows a job, so the model makes no turns while it runs |
| [Friendlier escaped output](friendlier-escaped-output.md) | Showing text the layer did not write, such as a pack's diff, with fewer raw escapes, without letting it control the terminal |
| [Keeping job output in check](job-output-growth.md) | Rotating or capping job output without breaking the job tools, and notifying a person when output or a disk grows |
| [Keeping the audit log's growth in check](audit-log-growth.md) | Research into keeping the audit log from filling the disk, where a full disk stops every job |
| [Alerts](alerts.md) | Telling a person when the events `shell-gate log --summary` counts happen, instead of waiting for them to look |
| [Clients hosted by their vendors](hosted-clients.md) | Research into letting a client that runs on its vendor's servers, such as an assistant's web app, connect to the layer |
| [A setting for the address clients use](client-address.md) | A setting naming the public address or DNS name clients use, when it differs from the listen address, for `tls init` and the client examples |
| [Certificates from a public certificate authority](authority-certificates.md) | Using a certificate from a public authority, such as Let's Encrypt, renewed by its own tool |
| [Token expiry](token-expiry.md) | Client tokens that stop working on their own after a set time |
| [Sharing jobs between tokens](sharing-jobs.md) | Letting a job started with one client token be followed or managed with another |
| [Pack dependencies](pack-dependencies.md) | Python packages beyond the standard library for a pack's validators and helpers, installed with the pack |
| [Scripts in other interpreters](other-interpreters.md) | Running a command's script with an interpreter other than `bash`, such as Python |
