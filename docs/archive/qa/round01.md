# QA plan for the architecture

*Started 2026-11-29*

A review of `docs/architecture/` and `docs/roadmap/` before implementation. Each row is one task. It is kept as the record of that review: the decisions themselves live in the documents of `docs/architecture/`, which hold wherever this file disagrees with them.

Statuses: `todo` (the fix is clear), `decide` (needs a choice first), `done`.

## Decisions: one clear set of current decisions

The numbers in this table are the old ones, before the renumbering. Every other table uses the new numbers.

| # | Task | Where | Status |
|---|---|---|---|
| D1 | Change the rule at the top of `decisions.md`: each entry states only the current decision, and a reversed decision is rewritten or removed, never kept as superseded. Git history keeps the old wording | `decisions.md` intro | done |
| D2 | Group the entries by topic and renumber them 1..74, every entry dated 2026-11-16, and fix every link to a decision number: the roadmap link to decision 16, "decisions 76 to 87" in `planning-tasks.md`, and the numbers cited inside `decisions.md` | `decisions.md`, `planning-tasks.md`, `roadmap/install-under-another-name.md` | done |
| D3 | Merge 8 into 16: helpers live in each namespace's own `_helpers/` | 8, 16 | done |
| D4 | Merge 14 into 31: the engine is generic, packs live elsewhere, and LXD and git are examples only | 14, 31 | done |
| D5 | Merge 17, 20 and 21 into one entry on packs: metadata, pinned sources, lock, review, and a taken name refused. Drop 17's "Not yet decided", 20's `--as`, and 20's rejected "refusing a taken name with no way around it", which is now the decision | 17, 20, 21 | done |
| D6 | Remove 18; 40 is the decision on overrides | 18, 40 | done |
| D7 | Remove 19; 28 is the decision on targets. Fix 3's "one token" and the reference to 3 in 19 | 3, 19, 28 | done |
| D8 | Merge 41 into 28: target overrides sit in `command_overrides.targets` | 28, 41 | done |
| D9 | Rewrite 33 with 57 and 42 folded in: one token per client, `tls: disabled` not `off`, no firewall guidance | 33, 42, 57 | done |
| D10 | Merge 45 and 85 into one entry on how `run_command` answers. Drop 45's rejected "`run_command` always waiting a few seconds", which 85 adopted | 45, 85 | done |
| D11 | Merge 53, 54 and 55 into one entry: Linux and macOS, same paths on both. Drop `platformdirs` and the rejected "macOS in the first release" | 53, 54, 55 | done |
| D12 | Merge 74 into 73: the quality tools without `pydocstyle` | 73, 74 | done |
| D13 | Fold 82 into 76: `wait_job(timeout_s=0)` is how a job is checked, with no mention of a `job_status` tool that no longer exists | 76, 82 | done |
| D14 | Rewrite stale wording in entries that were never marked superseded: 2 ("returns a job id at once", now waits up to `wait_s`), 4 ("tiers", and discovery without `list_packs`), 6 (fixed name `validate_args.py`, now named in `validate`), 24 ("`approve`-tier", now `manual`) | 2, 4, 6, 24 | done |

## Contradictions

| # | Task | Where | Status |
|---|---|---|---|
| C1 | "One token" contradicts one token per client | `mcp-interface.md` "One server" | done |
| C2 | "No call blocks for more than 30 seconds" is not true for `run_command`: a validator (up to 30 s) plus `wait_s` (up to 30 s), or plus an immediate command (up to 30 s), plus SSH's 10 s connect, can reach 60 s or more, the client limit the cap exists for. Decided: one 30-second budget for the whole call, counted from its start; when it runs out, `run_command` answers with where the job stands | `mcp-interface.md` "Why no call blocks…", decisions 28, 55, 57 | done |
| C3 | An immediate answer has `output` from line 1 and a `cursor`, while decision 55 says `run_command` "answers in `wait_job`'s shape" with `tail`. Decided: `response: immediate` is dropped, `run_command` takes `tail` as `wait_job` does, and every command answers in one shape | `mcp-interface.md` "Starting a command", decisions 54, 55, 61, 62, 64 | done |
| C4 | Refused or denied is unclear: `validation.md` says every failed check "denies the request" and is logged, decision 66 makes a refused call `isError`, and the examples show an unknown argument as `isError` but an unknown command as `decision: denied`. Decided: a mistake in the call is an error, a well-formed call the gate refuses is a denial, and both are logged | `validation.md`, `mcp-interface.md` "How a refused call answers", decisions 49, 66 | done |
| C5 | "Adding a command means adding a folder, with no code change and no restart" contradicts `packs.lock`: a folder added by hand to a git pack breaks its hash, and a new namespace without a lock entry is refused. Also say what a running server does when a pack folder appears or disappears | `commands.md` intro, `README.md` ground rule 3, `failure-handling.md` | done |
| C6 | "Where the code lives" says the agent writes this repository and the owner pulls it to the laptop, from before packs moved to their own repositories and `shell-gate pack` | `topology.md` last section | done |
| C7 | Decision 20 and `commands.md` say `list_commands()` shows whether an override set the execution; the one-line format in decision 53 shows only the state Decided: the agent sees only the effective execution; the audit log and `pack update` show the override to the person | decisions 20, 53, `commands.md` "Local overrides" | done |
| C8 | The check order in `validation.md` has no pack-lock check, and runs the validator before the target and `disabled` checks, so pack code runs for a request that is refused anyway | `validation.md` "The checks, in order" | done |
| C9 | "Still being settled in the default limits task", which is done | `configuration.md` "Defaults" | done |
| C10 | "File locations already come from a library", reversed by decision 40 | `roadmap/windows.md` | done |
| C11 | "Only `cancel_job` stops it" ignores `timeout_s`, and nothing says what happens to running and waiting jobs when the server restarts or crashes, which the service files make routine. Decided: at the next start a running job ends as `lost` and a waiting one as `cancelled` | `mcp-interface.md` "Why jobs and not one call", "Job states", decision 52 | done |
| C12 | The end-to-end check "lists commands": add `list_packs` and `describe_command` | `testing.md` "The end-to-end check" | done |

## Claude-Code-only features

| # | Task | Where | Status |
|---|---|---|---|
| CC1 | The instructions tell the agent to load all tools in one search, which is for Claude Code's deferred tools. Every other client pays for that line on every turn. Keep it short and conditional, or drop it. Decided: kept, worded for any client that loads tools on demand | `mcp-interface.md` "Guidance for the agent", decision 67 | done |
| CC2 | The 32 KB limit rests on Claude Code's 50,000-character file cut and 10,000-token warning. Check the limits of the other clients named in the README (Cursor, VS Code) and of Codex and Gemini CLI. Done: the known limits are stated, and the agent scenarios check each client | `mcp-interface.md` "How much one answer holds", `testing.md`, decision 61 | done |
| CC3 | "Claude Code reportedly passes only `structuredContent`" is unverified. Verify it, or drop the claim: the decision stands on its other reasons. Done: several Claude Code bug reports describe it, and the docs say so | `mcp-interface.md` "How an answer is sent", decision 65 | done |
| CC4 | Decision 66 says every client receives the `instructions`, but passing them to the model is up to the client. Check which clients do; if some drop them, decide what minimum the tool descriptions carry, against "never repeating the instructions". Decided: `list_packs`'s description carries the flow, and the scenarios check each client | decision 67, `mcp-interface.md`, `testing.md` | done |
| CC5 | Auth is a static `Authorization` header, while some clients' remote-server setup supports only OAuth. Check which clients accept a custom header over Streamable HTTP, and soften "works with any MCP client" if needed. Done: a table of confirmed clients, no OAuth discovery, and the scenarios check the rest | `README.md`, `mcp-interface.md` "One server", `testing.md` | done |
| CC6 | The agent scenarios run with one client, and the OpenClaw note says the release is "built and tested with one client first", so the guidance is tuned to Claude Code. Name at least a second client for the scenarios. Decided: no client is promised; the project promises the MCP specification and guidance that names no client, and the scenarios record observations only | `README.md`, `mcp-interface.md` "What is promised about clients", `testing.md`, decisions 13, 67 | done |
| CC7 | Trusting the TLS certificate is shown only as `NODE_EXTRA_CA_CERTS`, which covers Node clients only. Plan per-client steps. Done: planned per client in the user documentation | `topology.md` "TLS" | done |
| CC8 | An agent whose client dropped the instructions may call the gate the wrong way, such as `run_command(cmd="ls -la")` to work on its own machine. Decided: those answers carry a one-line `hint`, and a `load_instructions` tool returns the full guide | `mcp-interface.md` "How a refused call answers", decisions 66, 67 | done |
| CC9 | The agent scenarios, run by hand before every release, would test how models and clients behave, which the project does not promise. Decided: dropped; the release gate is the scripted end-to-end check, and no agent behaviour is tested | `testing.md` "No agent behaviour is tested", decision 76 | done |

## Security

| # | Task | Where | Status |
|---|---|---|---|
| S1 | A `self` target whose `run_as` is the layer's own user lets a command with a loose pattern reach the keys, tokens, `config.yaml`, `commands/` and the audit log, and run `shell-gate approve` on its own job. That breaks "the agent never writes to `commands/`", "an approval never passes through anything an agent controls" and the append-only log. Decided: allowed, with the risks stated in the docs and at startup, and an optional isolation guide planned for the user docs | `targets.md` "The laptop as a target", decision 32 | done |
| S2 | How `shell-gate pending`, `approve` and `reject` reach the running server, and how the server knows who is asking, is not written. Decided: a local socket in the storage folder, accepting only the server's own user | `approvals.md` "Commands on the laptop", decision 42 | done |
| S3 | Over SSH without a terminal, which `restrict` forbids, closing the connection does not kill the remote command, so a `cancelled` or `timed_out` job may still be running. Decided: its own process group, stopped over a second connection, with `kill_confirmed` in the state | `targets.md` "Stopping a remote command", decisions 30, 35 | done |
| S4 | With `ssh_config_host`, `~/.ssh/config` can add `IdentityFile` (the owner's personal keys are offered despite `IdentitiesOnly`), run local commands through `ProxyCommand`, `LocalCommand` or `Match exec`, and accept host keys through `KnownHostsCommand` or `VerifyHostKeyDNS`. Force or refuse these, and test them | `targets.md` "How the layer runs SSH", decision 30 | done |
| S5 | `GlobalKnownHostsFile` is not forced, so a key in `/etc/ssh/ssh_known_hosts` is accepted outside the instance's pinned `known_hosts`, even with `-F none`. Force `GlobalKnownHostsFile=/dev/null` and `UpdateHostKeys=no` | `targets.md` "How the layer runs SSH", `testing.md` | done |
| S6 | A pack update, an override change or an edit while a manual job waits can make the approved job run a definition the person never saw. Pin the command's hash at request time, and refuse or expire the job when it changes | `approvals.md`, `commands.md` "Installing a pack" | done |
| S7 | Approval messages show arguments the agent wrote. Escape Telegram and Slack markup, show control, invisible and right-to-left characters, and bound the length, so the person sees exactly what will run | `approvals.md` "Channels" | done |
| S8 | Jobs are not tied to the client that made them: any token can list, read and cancel any job, and job ids are sequential. Decided: a job belongs to its token, ids are random, and sharing is on the roadmap | `mcp-interface.md` "Whose jobs", decision 9, `roadmap/sharing-jobs.md` | done |
| S9 | Validators and helpers run on the laptop as the layer's user, so a pack's validator can read every target's key and the channel tokens and change the audit log. The trust note in `commands.md` speaks of scripts only. Decided: stated plainly in the trust note and in every install review | `commands.md` "Installing a pack", `validation.md`, decisions 17, 22 | done |
| S10 | A pack file can be a symbolic link to a file outside the pack, such as a key, which is then sent to a target or hashed as something else. Refuse links and other files that are not regular files, at install and at startup | `commands.md`, `failure-handling.md` startup checks | done |
| S11 | Every refused connection is a new audit line, with no limit, so a machine outside `allow_from` can fill the disk and stop every job through "no log, no run". Decided: up to 60 refusals a minute are logged one by one, then one line a minute counts the rest | `mcp-interface.md` "Authentication", `failure-handling.md`, decision 11 | done |
| S12 | The Streamable HTTP spec requires servers to check the `Origin` header against DNS rebinding. Add the check in front of the SDK | `topology.md` "Network rules", decision 13 | done |
| S13 | Approval requests send the command, its arguments and the target to Telegram's and Slack's servers. Say so in the accepted risks | `approvals.md` "In the first release" | done |

## Gaps found on the way

| # | Task | Where | Status |
|---|---|---|---|
| G1 | `sudo` clears the environment by default, so `ARG_` variables do not reach a script on a `self` target with another `run_as` user. Say how they are passed | `targets.md`, `commands.md` "Scripts" | done |
| G2 | Nothing says how an integer, boolean, array or object argument becomes an `exec` element or an `ARG_` variable, or that an argument's name must be a valid variable name (no hyphens). Decided: names match `^[a-z][a-z0-9_]*$`, scalars as text everywhere, arrays and objects as JSON to scripts only | `commands.md`, decision 15 | done |
| G3 | The answers of `list_jobs` and `cancel_job` are not described: fields, how many jobs, filters, size | `mcp-interface.md` "What `list_jobs` and `cancel_job` return", decision 68 | done |
| G4 | Nothing says whether a change to `config.yaml` applies to a running server or needs a restart. Decided: `shell-gate reload` checks the file in full and applies it only when every check passes | `configuration.md` "Applying a change", decision 37 | done |
| G5 | A client that cuts a long answer without saying so leaves `cursor` and `truncated: false` intact, so the agent skips lines it never saw. Make a cut on the way visible, such as an end marker after the last line, tested by the scripted client cutting answers on purpose. Decided: every block ends with `[end: line N]`, the job's identity comes before the block and `cursor` after it | `mcp-interface.md` "How output lines are laid out", `testing.md`, decision 64 | done |
| G6 | A client that gives up before `run_command` answers leaves the agent without a job id, and a retry runs the command twice. An optional `request_id` would make a retry return the first job, tested by the scripted client dropping the connection and retrying. Decided: guidance only: `run_command`'s description tells the agent to check `list_jobs(status="active")` before retrying; a `request_id` is too easy for an agent to get wrong | `mcp-interface.md` "After a timeout", `testing.md`, decision 55 | done |
