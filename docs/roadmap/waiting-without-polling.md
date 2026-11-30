# Following a long job without polling

**The idea:** a small program, `shell-gate wait <job_id>`, that the agent runs in its VM while a job runs. It calls `wait_job` over MCP until the job ends, prints `wait_job`'s final answer as one line and exits, so the model makes no turns while it waits. Every `wait_job` that answers `running` is a full turn that sends the agent's whole context again: a 15-minute job followed every 30 seconds costs about 30 turns, and with the waiter one.

**Why it waits:** the first release follows a job with `wait_job` alone, which works in every MCP client. The waiter saves the most only in a client that wakes the agent when a background command exits, and as of 2026-11-16 only Claude Code clearly does. It also needs a second install in the VM and a token of its own. `run_command`'s `wait_s` already saves the turn for jobs that end within seconds.

**A design already discussed:**

- **Part of the `shell-gate-mcp` package,** installed in the VM with `uv tool install`, so it is tested and released with the server. The package holds no keys and no packs.
- **In the background,** where the client wakes the agent when it exits: one turn per job. **In the foreground,** with `--max-s N` to stop before the shell tool's own time limit and print the running status, so a 15-minute job costs about 4 turns in any client with a shell.
- **The agent reads the printed answer, never the exit code,** and checks the job itself with `wait_job(timeout_s=0, tail=0)` when it wakes, so a waiter that was killed never looks like a finished job. Claude Code has reported a background command's exit code wrongly.
- **It always ends:** when the job ends, which `timeout_s` and approval expiry bound; at once, loudly, when the token is refused, the job id is unknown or the server's major version differs; and after 60 seconds of retrying a dropped connection, with a line on stderr for each try.
- **It reads `SHELL_GATE_URL` and `SHELL_GATE_TOKEN`,** with a token of its own, such as `claude-code-vm-waiter`, so the audit log shows its calls apart from the agent's. A token limited to `wait_job` would suit it. A job belongs to the token that started it, so the waiter needs [sharing jobs between tokens](sharing-jobs.md) first.
- **Clients without a shell,** such as a chat app, keep using `wait_job`. A client could also hand the polling to a small subagent with little context, whose report the main agent checks with `wait_job(timeout_s=0, tail=0)`.

**Client support found, as of 2026-11-16:**

| Client | Wakes an idle agent when a background command exits |
|---|---|
| Claude Code | Yes, through background commands and the Monitor tool |
| VS Code Copilot | Tells the agent, on by default since 1.116; not stated whether it wakes an idle agent |
| Gemini CLI | Only with `backgroundCompletionBehavior: inject`, which is not the default |
| Cursor, OpenAI Codex CLI | No; asked for in their trackers |

**Set aside along the way:**

- **MCP tasks** (`io.modelcontextprotocol/tasks`), where the client itself polls and wakes the model: the official Python SDK has not implemented the extension, and only Claude Code supports it as a whole.
- **A `wait_job` that waits until the job ends:** clients that give up after 60 seconds return an error instead of an answer, and a hung job would be noticed only at `timeout_s`.
- **Claude Code channels:** a research preview for Claude Code only, needing a relay in the VM.
