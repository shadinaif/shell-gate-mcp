# MCP interface

## One server

The layer is a single MCP server. It has one process to start, stop and watch, one whitelist, one audit log and one set of client tokens, and all jobs live in one place, where each client's job tools find its own jobs. Splitting it into several servers would add no security, since they would all run on the same gate machine with the same SSH keys.

A second server makes sense only for a second environment with different stakes, such as production next to staging. Each would then have its own SSH keys, tokens, `commands/` and log.

A client can connect when its address is in `allow_from`, normally the agent's machine's, it speaks the Streamable HTTP transport, and it can send a fixed `Authorization` header. Every client is given the same two things: the URL, `http://<address>:<port>/mcp`, or `https://` when TLS is on, and the header `Authorization: Bearer <token>`. `<address>` is the one clients reach the layer at: the listen address, or on a cloud server whose provider maps a public address to a private one, that public address or a DNS name for it, as described in [topology.md](topology.md#where-the-server-listens). Each client takes them its own way. The examples below follow each client's own documentation as of 2026-12-02 and are not tested by this project. Each keeps the token in the client's user-level settings, never in a file inside a project.

**Claude Code,** with a command:

```bash
claude mcp add --scope user --transport http shell-gate http://<address>:<port>/mcp --header "Authorization: Bearer <token>"
```

**Cursor,** in `~/.cursor/mcp.json`, never the project's `.cursor/mcp.json`, with the token read from an environment variable:

```json
{"mcpServers": {"shell-gate": {"url": "http://<address>:<port>/mcp", "headers": {"Authorization": "Bearer ${env:SHELL_GATE_TOKEN}"}}}}
```

**VS Code,** in the user-level `mcp.json`, opened with **MCP: Open User Configuration**, with the token asked for once and stored by VS Code. Versions before 1.124 dropped fixed headers:

```json
{"inputs": [{"type": "promptString", "id": "shell-gate-token", "description": "shell-gate token", "password": true}],
 "servers": {"shell-gate": {"type": "http", "url": "http://<address>:<port>/mcp", "headers": {"Authorization": "Bearer ${input:shell-gate-token}"}}}}
```

**Codex CLI,** in `~/.codex/config.toml`, with the token in the environment variable it names:

```toml
[mcp_servers.shell-gate]
url = "http://<address>:<port>/mcp"
bearer_token_env_var = "SHELL_GATE_TOKEN"
```

- **The server offers no OAuth discovery.** Some clients, such as Cursor and VS Code, try OAuth instead of the configured header when a server advertises it.
- **Clients that connect from their vendor's servers are not supported,** such as an assistant's web or mobile app. Such a client signs in with OAuth, or with a header its vendor must allow, not with the fixed token the layer gives each client. It connects from its vendor's network, which every customer of that vendor shares, so `allow_from` could not tell one customer from another. Every command, argument and output would also pass through the vendor's servers. Supporting them is on the [roadmap](../roadmap/hosted-clients.md).
- **Other clients,** such as Gemini CLI, are not listed: their documentation did not say.

### What is promised about clients

- **The server follows the MCP specification,** in the revision the official Python SDK implements, over Streamable HTTP. The one departure is how a client proves who it is: a fixed bearer token per client, where the specification's optional authorization describes OAuth. The reasons are in [Authentication: one token per client](#authentication-one-token-per-client).
- **Nothing the agent reads is written for one client:** the instructions, the tool descriptions, the answers and the `hint` never name a client or rely on one client's features. The line for clients that load tools on demand is worded for any client that does.
- **Nothing more.** How a client sends headers, passes the instructions to its model, shortens long answers or times out a call is the client's own, and changes between its versions. No client is promised to work, including the one the project is developed with. The examples above hold facts from each client's documentation, never a tested promise.
- **The design does not lean on the client where it can avoid it:** every call answers within 30 seconds, a cut answer says so, and a refusal names every problem, whatever the client does with them.

## Authentication: one token per client

Every request carries a bearer token, and each MCP client has its own:

```
shell-gate token create agent-vm      # prints the new token once
shell-gate token list
shell-gate token revoke agent-vm
```

- **One named token per client,** such as the agent's client on its machine. The audit log records which client made each request, and revoking one token leaves the others working.
- **256 random bits, shown once.** The gate machine keeps only a hash of each token, in the instance's `tokens.yaml` described in [configuration.md](configuration.md), so a copy of that file holds no usable token. Tokens are compared in constant time.
- **Revoking refuses new requests only.** The token's running jobs carry on, and its waiting jobs can still be approved; each request names the token that asked.
- **Rotating** means creating a new token, updating the client and revoking the old one. There is no grace period in which both work. `token create` refuses a name that a token still in use holds, so keeping the name means revoking the old token first; the new one then takes over its jobs.
- **No expiry:** a token works until it is revoked. Expiry is on the [roadmap](../roadmap/token-expiry.md). On a server, a leaked token therefore works from any address in `allow_from`, past the trusted IPs, such as any machine behind a listed home or office router, until it is revoked.
- **A token's value is never written anywhere,** nor that of any `Authorization` header: not in the audit log, on the console or in an error message. A refused request is logged with its reason, a missing, unknown or revoked token, and a revoked token by its name; an unknown token is logged with nothing of it, since it is almost always a wrong one or an attack, and rarely a real token of another instance that does not belong in this one's log.
- **Every connection or request refused before its token is accepted is logged,** with the address it came from, up to 60 a minute for each kind of refusal: a connection from an address outside `allow_from`, an `Origin` header, and a missing, unknown or revoked token. Past a kind's cap, the refusals are still made but not written one by one: when the minute ends, one line says how many more of that kind there were, and from which addresses. Calls made with a valid token and then denied or refused are logged in full, with no limit, as [configuration.md](configuration.md#the-audit-log-is-only-ever-appended-to) says. A flood of refused connections then cannot fill the disk and stop every job through "no log, no run".
- **No MCP session.** The Streamable HTTP transport runs stateless: the server issues no `Mcp-Session-Id`, keeps no stream to resume, and offers no `GET` stream, so each request stands alone and is checked by its own token. The layer sends nothing on its own and asks the client nothing during a call, so nothing needs a session, and an answer lost with a dropped connection is found again with `list_jobs`, as described in [After a timeout](#after-a-timeout-the-same-key-returns-the-same-job). A client that cancels a call in progress cannot reach it, so a cancelled `wait_job` waits out the `wait_s` it was given, at most 30 seconds, and answers a closed connection; it only reads, and a job stops only through `cancel_job`.
- **On the agent's machine, the token goes into the client's user-level settings,** never into a file inside a project, which may be committed with it.
- **The agent can read its own token,** because it runs where the client runs. That is accepted: the token allows only what the gate allows, and it is not an SSH key. Revoking it, or stopping the server, cuts the agent off.

## Arguments

- **Always named.** MCP has no positional arguments: every tool call sends its arguments as a JSON object, so every value carries its name. Examples in these docs are always written with named arguments, `read_output(job_id="j-123", cursor=40)`, to match what is actually sent.
- **Closed.** Every input schema sets `additionalProperties: false` at every level. A misspelled or unknown argument is rejected, never ignored.
- **Typed.** Every argument has a type, and constrained values have a pattern or bounds. Anything that does not match is rejected before any code runs.
- **Keyword-only in the Python code too.** Tool functions are declared as `def read_output(*, job_id: str, cursor: int = 1)`, so internal calls are as strict as calls from the agent.
- **Objects are allowed, free-form objects are not.** An argument can be a JSON object, but always a typed model that lists every allowed key, so a schema with `patternProperties` is refused. A bare `dict` would accept any key and open a hole in the whitelist. Nesting stays shallow, one or two levels, and every field has a `description`, because that is what the agent reads to know what to send.
- **A nested object sent as a JSON string is rejected** with an explicit error, not parsed. Some clients occasionally send `"limits": "{\"cpu\": 2}"` instead of an object; the server stays strict.

### One schema per tool

A tool has exactly one input schema, so there are no overloads. Instead:

- **Different behaviours are different tools**, each with a short schema.
- **Modifiers of one behaviour are optional arguments**, and the server rejects combinations that make no sense with an explicit error.
- **A tagged union is allowed only nested inside one argument**, never as the whole input schema, because client support for unions at the top level is uneven.

## Tools

### Discovery

| Tool | Returns |
|---|---|
| `list_packs()` | The first call. Every installed pack, one line each: its name, how many commands it has, and its description. A pack whose files no longer match `packs.lock` is listed as refused |
| `list_commands(pack=...)` | The commands of one pack, or of every pack when `pack` is left out, one line each: the name, the state and the description. The state is the effective execution, `manual` or `auto`, or `refused` when its pack's files no longer match `packs.lock`, `broken` with the first line of the loader's error, `disabled` by local configuration, or `no-target` when no target group allows the command. When several apply, it is the one `run_command` would answer with first, in that order |
| `describe_command(cmds=[...])` | For each of up to 10 commands: its description, effective execution, `timeout_s`, the targets it may run on with their descriptions and the default marked, and its argument schema exactly as the layer checks it |
| `load_instructions()` | The server's MCP `instructions`, word for word, for an agent whose client did not pass them to the model |

### What the discovery tools return

An agent usually needs one pack out of several, so it finds the pack first and then lists only that pack's commands:

```
list_packs() →
{"packs":"lxd  15 commands  Manage LXD instances and snapshots.
git  8 commands  Read and update git repositories.
docker  refused  files no longer match packs.lock"}

list_commands(pack="lxd") →
{"commands":"lxd.list-instances  auto  List the LXD instances.
lxd.apt-upgrade  manual  Upgrade the packages in an instance.
lxd.restart-instance  auto  Restart an LXD instance.
lxd.delete-snapshot  no-target  no target group allows it"}
```

- **`list_packs` says to call it first.** Its description begins `Call this first` and gives the whole flow in one line, and `list_commands`'s description says to pass the `pack` that `list_packs` named, so the agent never pulls in nine packs' commands to use one.
- **One line per pack and per command,** as text, for the same reason output lines are: an object per entry repeats its keys on every line. A pack's commands cost about 18 tokens each.
- **`pack` is checked against the packs installed now.** An unknown pack is refused, naming the installed ones.
- **Every description is one line of at most 120 characters,** for a pack and for a command, and startup refuses a longer one, as described in [commands.md](commands.md). These lines are what fill the listings. Longer guidance goes in the arguments' descriptions, which only `describe_command` shows.
- **`describe_command` gives the rest,** for up to 10 commands in one call:

```
describe_command(cmds=["lxd.restart-instance"]) →
{"commands":[{"cmd":"lxd.restart-instance","description":"Restart an LXD instance.","execution":"auto",
  "timeout_s":120,
  "targets":"lxd-host (default)  The LXD server in the rack.\nlxd-lab  The lab LXD server.",
  "args":{"type":"object","additionalProperties":false,"required":["instance"],"properties":{"instance":
    {"type":"string","pattern":"^[a-z][a-z0-9-]{0,62}$","description":"Instance name, as shown by lxd.list-instances."}}}}]}
```

- **Several commands in one call.** A task usually needs two or three commands, such as listing instances and then restarting one, and each call is a full turn for the agent, so they are described together. `cmds` takes 1 to 10 names.
- **An unknown name refuses the whole call,** naming it, so a partial answer never looks complete.
- **The argument schema is sent exactly as the layer checks it,** never rewritten in a shorter form that could drift from it: a call refused for a wrong argument costs the agent a turn.
- **The allowed targets come one line each,** with the default marked, so the agent can leave `target` out when the default is the one it wants.
- **`timeout_s` tells the agent how long the job may take,** which helps it choose how to wait.
- **A broken command gives the loader's whole error,** and a command in a refused pack says so.

### Starting a command

`run_command(cmd=..., args={...}, request_key=..., target=..., wait_s=..., tail=...)` looks up its request key, runs every check in [validation.md](validation.md), starts the job, waits up to `wait_s` seconds for it to end, and replies with the job id, the decision and where the job stands. `request_key` is required and names this one action, as described in [After a timeout](#after-a-timeout-the-same-key-returns-the-same-job). `target` is optional and names a target; leaving it out means the instance's default target, as described in [targets.md](targets.md).

```
run_command(cmd="lxd.create-snapshot", args={"instance": "web"}, request_key="snapshot-web-q7m2")
  → {job_id: "j-0143", decision: "allowed", status: "succeeded", exit_code: 0, duration_s: 4, lines: 3, tail: "1  ...\n3  ...\n[end: line 3]"}
run_command(cmd="lxd.restart-instance", args={"instance": "web"}, request_key="restart-web-k3f9")
  → {job_id: "j-0144", decision: "allowed", status: "running", elapsed_s: 5, lines: 2, last_output_s_ago: 1}
run_command(cmd="lxd.list-instances", args={}, request_key="list-instances-1", tail=200)
  → {job_id: "j-0150", decision: "allowed", status: "succeeded", exit_code: 0, duration_s: 1, lines: 13, tail: "1  NAME   STATE    IPV4 ...\n...\n[end: line 13]"}
```

- **`wait_s` is 5 seconds when left out,** from 0 to 30; more than 30 is refused. Many jobs end within seconds, such as a snapshot, a service restart, a listing or a `git pull`, and each one that does saves the agent the turn it would have spent on `wait_job`.
- **The answer has `wait_job`'s shape,** with the job id and the decision added: the final state and the last lines when the job ended in time, or the short running status when it did not. The agent then carries on with `wait_job`, as described in [What `wait_job` returns](#what-wait_job-returns).
- **`tail` works as on `wait_job`:** the last 20 lines by default, up to 1,000 within the 32 KB an answer holds, and `tail=0` for none. An output shorter than the tail comes back whole, so `tail=200` returns a 13-line listing from its first line. The agent asks for a larger tail when it runs a command to see its output, such as a listing.
- **`wait_s` counts from the moment the call arrives,** so the checks, the validator and the SSH connection use part of it. The whole call answers within 30 seconds, as described in [Why no call blocks for more than 30 seconds](#why-no-call-blocks-for-more-than-30-seconds).
- **`wait_s=0` answers as soon as the job has started.**
- **A manual command answers `pending` at once,** whatever `wait_s` says: nobody approves in seconds.
- **Every command answers the same way.** Nothing in `command.yaml` changes how `run_command` answers: a quick command ends within `wait_s`, and a slow one returns its running status, in the same shape. Every job, however quick, has a job id, a folder and audit log lines, so `read_output` and `wait_job` can read it again.

#### After a timeout: the same key returns the same job

A client may give up, or the connection drop, after the job has started but before the answer arrives. A timeout does not tell the agent whether its call ran, so a retry is a second, valid request, and without a key the layer would run the command a second time, such as restarting an instance twice.

- **Every `run_command` carries a `request_key`,** chosen by the agent for one action: 4 to 64 characters, lowercase letters, digits and hyphens, starting with a letter or a digit, such as `restart-web-k3f9`, what the action is followed by a short tail of its own. A key belongs to the token's name, as its jobs do.
- **Resending the same call with the same key never runs it twice.** Before any check, the layer looks the key up and reserves it in one step. A key used before for the same `cmd`, `args` and `target` answers with that request's job as it stands now, waiting up to `wait_s` as a new call would, with `repeat: true` and when it was requested; while that request is still in its checks, the repeat waits for them, which end within the first call's own 30-second budget, and then answers the same way, so every id it hands out is a job the job tools know.
- **A key used before for a different call is an error,** naming that call's job, so a reused key can never run something else. `args` are compared as JSON values, so key order and spacing never matter, a number equals the same number however it is written, and a value of another type never equals it, so `true` never equals `1`; `target` is compared as sent, so one left out matches only one left out, whatever `default_target` says.
- **The same call meant as a new run takes a new key.** A reused key returns the old job, saying when it was requested, so an agent that reused one by mistake sees it at once and sends a new key.
- **A key stays taken as long as its job's folder is kept,** as described in [configuration.md](configuration.md#cleaning-up-job-folders). A denied job keeps its key, so resending the same call returns the same denial; an error frees the key, since an error makes no job.
- **`run_command`'s description gives the one rule,** and the instructions do not repeat it: a new key for every new action, asking again after a `rejected`, `expired`, `cancelled` or `denied` answer included, and the same key only when resending the same call after a timeout or a dropped connection. After a timeout it also asks the agent to check `list_jobs(statuses=["succeeded", "running", "pending_approval"])` before sending anything new.
- **A key is written by the agent, not handed out by a tool.** A key written into the call travels with it, so resending the same call, what an agent most naturally does after a timeout, resends the key too. A tool that handed out keys would cost a turn before every command and invite a new key on every retry, and a UUID from the agent is often a well-known example repeated, and tells a person reading the log nothing.
- **The one slip the layer cannot catch** is the same call resent with a new key, which it cannot tell from a deliberate repeat. The rule in the description and the check of `list_jobs` keep it rare, a duplicate manual command shows itself as a second approval request the person can reject, and `shell-gate log --summary` counts repeats and conflicts by token, so an agent that keeps getting keys wrong shows up.

`decision` is `allowed`, `pending` (waiting for approval) or `denied`. A denial always carries the reason, so the agent knows why and does not retry blindly, and a job id: the request becomes a job that ends at once as `denied`, so the agent can report the id, and the person finds the denial with `shell-gate log --job`:

```json
{"job_id": "j-0151", "decision": "denied", "status": "denied", "reason": "command 'lxd.delete-instance' does not exist"}
```

### Following a job

| Tool | Returns |
|---|---|
| `read_output(job_id=..., cursor=..., max_lines=...)` | The output lines from line `cursor` on, the next cursor, and whether the job is done. `tail=N` in place of `cursor` returns the last N lines, up to 1,000. 100 lines unless `max_lines` says otherwise, up to 1,000, as described in [How much one answer holds](#how-much-one-answer-holds) |
| `search_output(job_id=..., pattern=..., ignore_case=..., max_matches=..., cursor=...)` | The lines from line `cursor` on that match `pattern`, each with its line number, whether there were more, and the cursor to search on from. 100 matches unless `max_matches` says otherwise, up to 1,000, as described in [Reading part of a long output](#reading-part-of-a-long-output) |
| `wait_job(job_id=..., wait_s=..., tail=...)` | Blocks until the job ends or `wait_s` passes. While the job runs or waits, it returns a short status and no output; once the job has ended, its final state and its last 20 lines, or `tail` lines. `wait_s` defaults to 30 seconds, more than 30 is refused, and `wait_s=0` checks the job without waiting. Described in [What `wait_job` returns](#what-wait_job-returns) |
| `cancel_job(job_id=...)` | Stops a running job, or withdraws one still waiting for approval, and answers with its final state |
| `list_jobs(statuses=..., limit=..., since_m=...)` | The caller's recent jobs, one line each with their arguments, so the agent can pick a job back up after losing track of it |

### Whose jobs

- **A job belongs to the name of the token that started it.** A token created after a revoked one, under the same name, takes over its jobs, so a client whose token is replaced keeps following its work. `list_jobs` shows only the caller's own jobs, and every other job tool answers a job of another token with `no such job`, exactly as for an id that does not exist, so one client never learns another's jobs, reads their output or cancels them.
- **Job ids are `j-` and a random part,** never a counter, so an id cannot be guessed. The examples in these docs use short ids for reading.
- **Sharing jobs between tokens,** such as for a helper with a token of its own, is on the [roadmap](../roadmap/sharing-jobs.md).

### What `list_jobs` and `cancel_job` return

```
list_jobs(statuses=["running", "pending_approval"]) →
{"jobs":"j-7f3a9c  running  lxd.apt-upgrade  lxd-host  4m ago  upgrade-web-2  {\"instance\":\"web\"}
j-21c0de  pending_approval  lxd.restart-instance  lxd-host  1m ago  restart-db-x8p1  {\"instance\":\"db\"}","more":false}

cancel_job(job_id="j-7f3a9c") →
{"status":"cancelled","duration_s":251,"lines":8412,"kill_confirmed":true}
```

- **`list_jobs` gives one line per job,** newest first: its id, state, command, target, how long ago it was requested, its request key, and its arguments as compact JSON, as text for the same reason the listings are. The arguments let the agent tell a restart of `web` from a restart of `db` when it looks for a call whose answer it lost. Each argument's value, an array or an object as a whole, is cut at 300 characters, counted before any escaping, with its full length.
- **`statuses` filters by one or more job states,** from the states listed in [Job states](#job-states). Left out, every state is listed.
- **`since_m` lists only the jobs requested in the last `since_m` minutes,** from 1 to 86,400, which is 60 days. Left out, it sets no time limit.
- **5 jobs unless `limit` asks for another number,** up to 100, and `more` says whether there were older ones. Only jobs whose folders are still kept are listed, as described in [configuration.md](configuration.md#cleaning-up-job-folders).
- **`cancel_job` answers in `wait_job`'s shape, with no lines,** once the job has ended or the layer has given up stopping it, within the 30 seconds a call may take. `kill_confirmed` says whether the command was seen to end, as described in [wrappers.md](wrappers.md#ending-and-stopping); a job withdrawn before approval never ran, so it has none.
- **A job that had already ended is left as it was,** and `cancel_job` answers with its final state and `already_ended: true`, so the agent knows nothing was stopped.

### Stopping a job from the gate machine

A person on the gate machine can see and stop jobs without the agent, with two commands that talk to the running server through `control.sock`, under the same rules as `shell-gate approve` and `reject`, as described in [approvals.md](approvals.md#commands-on-the-gate-machine):

```
shell-gate jobs
j-7f3a9c  running           lxd.apt-upgrade       lxd-host  4m ago  agent-vm  {"instance":"web"}
j-21c0de  pending_approval  lxd.restart-instance  lxd-host  1m ago  agent-vm  {"instance":"db"}

shell-gate cancel j-7f3a9c
shell-gate cancel --all
```

- **`shell-gate jobs` lists every running and waiting job,** of every token, one line each: its id, state, command, target, how long ago it was requested, the token that asked, and its arguments, shown escaped as in `shell-gate pending`. It changes nothing.
- **`shell-gate cancel <job id>` stops one job the way `cancel_job` does:** a running job is stopped through its keeper over a second channel, `TERM` then `KILL` 10 seconds later, and ends as `cancelled` with `kill_confirmed`; a waiting one is withdrawn, its channel messages edited. It prints the job's final state once it has one.
- **`shell-gate cancel --all` does that for every running and waiting job,** and prints each one's final state.
- **The agent learns who stopped it:** its job ends as `cancelled`, with the reason `cancelled on the gate machine`.
- **Each cancel is logged as the server's user,** with the person who used `sudo`, if any, like a decision from `shell-gate approve`.
- **When the server is not running,** they say so and change nothing. Stopping the server never stops a job, as described in [Why jobs and not one call](#why-jobs-and-not-one-call), so a job is stopped by starting the server and cancelling it.

### Reading part of a long output

A long output, such as a 20,000-line upgrade, should not cost the agent its context just to see how it ended or to find one error. The shape of the answer decides whether something is an argument or a tool of its own:

- **The tail is an argument on `read_output`.** `read_output(job_id=..., tail=50)` returns what `read_output` always returns, holding the last 50 lines. Its cursor lets the agent follow a running job from there. `tail` means what it means on `run_command` and `wait_job`: from 0 to 1,000 lines within the 32 KB an answer holds, a larger number refused, and a tail that does not fit keeping its last lines. `tail=0` returns no lines and a cursor at the end, so the agent can follow a running job from now on. `cursor` and `tail` together are refused, never guessed between, and so are `max_lines` and `tail`.
- **Search is its own tool,** because it returns something different: only the matching lines, each with its line number. The agent then reads around a match with `read_output(cursor=...)`.

```
read_output(job_id="j-0142", tail=20)          → {text: "19981  ...the last 20...\n[end: line 20000]", cursor: 20001, done: true}
search_output(job_id="j-0142", pattern="E:")   → {matches: "18412! E: Unable to locate ...\n[end: line 18412]", cursor: 20001, truncated: false}
read_output(job_id="j-0142", cursor=18405, max_lines=15)
```

- **A search returns 100 matches unless `max_matches` asks for another number, up to 1,000,** within the 32 KB an answer holds; a larger `max_matches` is refused, never cut down silently. It searches from line `cursor`, 1 by default. When there are more matches than it returns, it says `truncated: true`, and its `cursor` is the line after the last match it returned, so `search_output(cursor=...)` with the same pattern searches on from there, the way `read_output` pages through the lines. When it reaches the end, its `cursor` is the line after the output's last line, so the same call later finds only the matches a running job has printed since.
- **A search stops reading after 25 seconds,** so it answers within the 30 seconds every call promises however long the output is. It returns the matches found so far, says `truncated: true`, and gives as its `cursor` the first line it did not read, so a search with that cursor reads on from there.
- **The pattern is plain text,** never a regular expression, and `ignore_case=true` matches regardless of case. A regular expression from the agent would run inside the layer, and Python's `re` has no time limit: a pattern such as `(a+)+$` over a long line can keep the layer busy for minutes. Plain text covers what an agent looks for, such as `E:`, `error` or `Traceback`. Regular expressions with a time limit are on the [roadmap](../roadmap/regex-search.md).

### How much one answer holds

Every line an answer carries lands in the agent's context and stays there, paid for on every later turn, so the size of an answer is a cost the agent pays long after reading it.

- **At most 32 KB, counted on the whole answer as it is sent,** JSON and all, never on the line text alone, so the shape of the answer can never push it over. That is about 9,000 to 10,000 tokens of log text.
- **It applies to every answer that carries output:** a `read_output` page, the last lines in `run_command`'s and `wait_job`'s answers, and `search_output`'s matches.
- **A `read_output` page holds 100 lines unless `max_lines` asks for another number, up to 1,000.** The agent reads on purpose, mostly around a match from `search_output` or step by step through an output, and 100 lines is about 8 KB, or 2,500 tokens. A larger `max_lines` is refused, never cut down silently. Short lines can fill 32 KB with up to 1,000 of them; longer ones reach 32 KB first.
- **In an answer with several lines, a line longer than 4 KB is cut,** and says it was cut and how long it is in full. 4 KB is about 1,000 tokens, far more than a log line, so one huge line, such as a JSON blob, cannot push the other lines out of a page. The whole line stays in `output.jsonl`.
- **`read_output(cursor=N, max_lines=1)` returns line N whole when the answer holding it fits in 32 KB,** JSON and escapes included, for when the agent needs a long line. A line of plain text close to 32 KB still fits; one full of quotes, backslashes or control characters, which JSON escapes, reaches the cap sooner.
- **A line too long for that cannot be read whole through the gate.** The answer says so, with the line's length, so the agent knows what it is missing. A command's author avoids such lines, as described in [commands.md](commands.md#what-a-command-prints).
- **An answer ends at whichever comes first,** its line limit or 32 KB. When 32 KB comes first, it says `truncated: true` and gives the cursor to carry on from, as when the line limit is reached. A tail that does not fit keeps its last lines and leaves out the earliest.
- **Why 32 KB:** an MCP client may treat a large answer its own way. Claude Code saves any answer over 50,000 characters to a file and gives the model only its path, and warns the person over 10,000 tokens. 32 KB stays under both, so a page always reaches the agent as a page. Other clients set their own limits, and not all publish them: Cursor is reported to cut long tool results, and Codex CLI to drop the end of a long one with no mark. 32 KB stays under every limit known, but no client is promised to keep a full page whole, as described in [What is promised about clients](#what-is-promised-about-clients).

### How output lines are laid out

Every answer that carries output lines sends them as one block of text, one output line per line, each starting with its line number, and ending with an end line. Only the few small fields around them, such as `cursor`, `done` and `truncated`, are JSON:

```
read_output(job_id="j-0142", cursor=18405, max_lines=3) →
{text:
"18405  Setting up libssl3 (3.0.13-0ubuntu3.4) ...
18406! W: --force-yes is deprecated, use one of the options starting with --allow instead.
18407  Unpacking openssl:amd64 ... [cut: 18,234 bytes]
[end: line 18407]",
cursor: 18408, done: true, truncated: false}
```

- **The block is `text` in `read_output`,** `tail` in `run_command` and `wait_job`, and `matches` in `search_output`.
- **Every line starts with its number,** so the agent can point at a line without counting. Lines are numbered from 1, and `cursor` is the number of the next line to return: `read_output(cursor=18405)` starts at line 18405, and the `cursor` an answer gives back is the line after its last one.
- **A `!` after the number marks a line from stderr,** and a space one from stdout. Where an error appeared among the other lines is kept, at one character a line.
- **A line keeps its own spaces and tabs exactly as printed,** such as the indentation of a Python traceback. Nothing in a line is trimmed or changed, except the cut at 4 KB.
- **A line cut at 4 KB ends with `[cut: N bytes]`,** giving its full length.
- **Every block ends with `[end: line N]`,** naming its last line, or `[end: no lines]` when it holds none. A client may cut a long answer on its way to the model without saying so, so a block without its end line was cut after it left the server. The agent then reads again from the last line number it saw, with a smaller `max_lines`. No output line can be mistaken for it, since every output line starts with its number.
- **What the answer is comes before the block, and where to carry on comes after it.** The job id, the decision, the state, the exit code and `lines` come first, so a cut never loses them. `cursor`, `done` and `truncated` come last, so a cut takes them away too, rather than leaving a `cursor` that claims a full page the agent never received.
- **Why text and not an object per line:** on 100 lines of typical `apt` output, the numbered text is 9% larger than the bare lines, an array of strings 4%, and an object per line, such as `{"n": 18405, "stream": "stdout", "text": "..."}`, 60%. In tokens the gap is wider, because keys, quotes and braces each cost tokens of their own. The line numbers are worth their 9%: without them the agent counts, and gets it wrong.

### How an answer is sent

Every answer is one MCP text block holding compact JSON, and nothing else:

```json
{"text":"18405! Traceback (most recent call last):\n18406!   File \"/opt/app/main.py\", line 12, in <module>\n...\n[end: line 18407]","cursor":18408,"done":true,"truncated":false}
```

- **Sent once.** No tool returns `structuredContent` or declares an `outputSchema`. The spec asks a tool that returns `structuredContent` to send the same JSON as text too, so the answer would travel twice: some clients pass both copies to the model, doubling the cost; several bug reports against Claude Code say it passes only `structuredContent` and drops the text; and Cursor has been reported to drop a result that carries `structuredContent` alone. One text block reads the same in every client.
- **Compact:** no indentation and no spaces between fields, which would add about half again without telling the agent anything. Only the JSON around the output is compact; the output lines keep their own spacing, as described in [How output lines are laid out](#how-output-lines-are-laid-out).
- **Text that is not ASCII is sent as it is,** never escaped. Python's JSON writer escapes it by default, which makes a short Arabic phrase 63 characters instead of 13, so a test pins the setting.
- **The 32 KB limit counts this text,** exactly as it is sent.
- **The agent learns each answer's fields from the tool descriptions,** as described in [Guidance for the agent](#guidance-for-the-agent), not from a schema.

### How a refused call answers

A refused call costs the agent the error it reads and, above all, the turn of every retry. So a refusal says everything that is wrong at once, briefly:

```
run_command(cmd="lxd.restart-instance", args={"instanse": "Web_1"}, request_key="restart-web1-p9x1", target="lab")  → isError: true
{"errors":["args: unknown argument 'instanse'; allowed: instance","args: missing required argument 'instance'","target: unknown target 'lab'; known: lxd-host, lxd-lab"]}
```

- **Every problem found, in one answer,** up to 10, as startup reports every problem rather than the first. An agent that fixed one argument per retry would pay a turn for each.
- **One line each, at most 300 characters,** written by the layer: which field is wrong and what is allowed. It never repeats the whole arguments or the schema, as a JSON Schema library's own message can for a large object. A list of allowed values that does not fit ends with `and 42 more`, so the cut is said, never silent.
- **A tool result with `isError: true`,** holding one text block of compact JSON like every other answer, so clients treat it as a failed call.
- **An error is a mistake in the call; a denial is the gate saying no.** An error means the call does not fit the tool's contract, such as an unknown argument, a missing request key or one the token already used for a different call, `args` larger than the command's size limit, failing its schema or holding a NUL or a lone surrogate, or a target that does not exist: the agent fixes the call. A denial means the call was well formed and the gate refused it: the command does not exist, its pack is refused, it is broken or disabled, the target is not allowed for it, the token already has as many active jobs as its limit allows, or its validator said no. `run_command` then answers normally with `decision: denied`, its reason and the id of a job that ends at once as `denied`; an error makes no job. Which check gives which is listed in [validation.md](validation.md#the-checks-in-order).
- **Both are written to the audit log,** each with what was wrong, so an agent that keeps getting a call wrong shows up as clearly as one that keeps asking for something forbidden.
- **Errors in the MCP protocol itself,** such as an unknown tool or malformed JSON, stay the SDK's JSON-RPC errors.
- **An answer that shows the agent does not know the gate carries a `hint`:** a `cmd` that breaks the name rules, such as `ls -la`, a command that does not exist, and an unknown `pack`. The agent may never have received the instructions, so the hint says what it most likely got wrong, gives the flow, and points to the full guide:

  ```
  run_command(cmd="ls -la", args={}, request_key="list-files-1")  → isError: true
  {"errors":["cmd: 'ls -la' is not a command name"],"hint":"shell-gate runs only named commands from installed packs, on the targets set up for them; anything else is outside this gate. Flow: list_packs → list_commands → describe_command → run_command → wait_job. For the full guide, call load_instructions."}
  ```

  The hint is one fixed text, at most 300 characters, and only these answers carry it, so an agent that knows the gate never pays for it.

### What `wait_job` returns

Following a job is the call an agent makes most, so what it returns decides most of what a job costs in context. What the agent needs while a job runs is whether it is still running and still making progress, almost never the lines themselves; once it ends, whether it succeeded and, on a failure, the last lines, where the reason usually is. Anything else it asks for on purpose, with `read_output` or `search_output`.

- **It returns when the job ends or `wait_s` passes, never on new output.** A job that prints a lot then costs no more calls than a quiet one.
- **While the job runs, it returns a short status and no output.** While the layer is reaching the job again after a broken channel, such as a dropped SSH connection, the status says `reconnecting: true`, as described in [wrappers.md](wrappers.md#surviving-the-layer). While its first channel is still being opened, such as when `run_command`'s budget ends during a slow SSH connection, the job is already `running`, and the status says `connecting: true`. `last_output_s_ago` shows a job that has gone quiet, such as one stuck at a prompt, without reading a line. Before the job prints anything, it counts from the start.
- **While nobody has approved the job,** it returns `pending_approval` with how long the job has waited, as described in [approvals.md](approvals.md#while-a-job-waits).
- **Once the job has ended, it returns the final state and the last 20 lines.** `tail=N` asks for more or fewer, up to 1,000 within the 32 KB an answer holds, and `tail=0` for none. `lines` says how many lines the whole output has, so the agent always knows how much it has not seen. A job that ended before it ran anything, such as a rejected or denied one, has no lines.
- **`wait_s=0` checks without waiting,** and returns the same answer at once. There is no separate status tool: `wait_job(wait_s=0, tail=0)` is how the agent asks where a job stands.
- **`wait_s` is how long this call waits,** at most 30 seconds, as on `run_command`, whose default is 5. `timeout_s` always means how long a command may run, the run limit that `describe_command` shows, so the agent never meets one name with two meanings.
- **It has no `cursor`.** Reading forward through the output is `read_output`'s job: `read_output(cursor=...)` still follows a running job line by line when the agent really needs to watch it.

```
wait_job(job_id="j-0142")    → {status: "running", elapsed_s: 240, lines: 8412, last_output_s_ago: 2}
wait_job(job_id="j-0142")    → {status: "failed", exit_code: 100, duration_s: 610, lines: 20112, tail: "20093  ...\n20112! E: Unable to locate package foo\n[end: line 20112]"}
```

A 15-minute upgrade that prints 20,000 lines costs about 30 status answers of some 30 tokens each, and one final answer of a few hundred: under 2,000 tokens in all. Returning every new line, as `read_output` does, would put all 20,000 lines into the agent's context.

A typical run:

```
run_command(cmd="lxd.restart-instance", args={"instance": "web"}, request_key="restart-web-m4t2")  → {job_id: "j-0142", decision: "allowed", status: "running", elapsed_s: 5, lines: 2, last_output_s_ago: 1}
wait_job(job_id="j-0142")    → {status: "running", elapsed_s: 35, lines: 12, last_output_s_ago: 4}
wait_job(job_id="j-0142")    → {status: "succeeded", exit_code: 0, duration_s: 41, lines: 47, tail: "28  ...the last 20...\n[end: line 47]"}
```

### Why no call blocks for more than 30 seconds

Many MCP clients give up on a tool call after 60 seconds, the default request timeout of the official TypeScript MCP SDK that many of them are built on. When the client gives up first, the agent gets a timeout error instead of an answer, and cannot tell whether the job is in trouble. Every call therefore answers within 30 seconds of arriving, a margin under that limit, whatever the client:

- **`run_command` has one budget of 30 seconds for the whole call.** The checks, the validator, the SSH connection and the wait all count towards it. When it runs out, `run_command` answers with where the job stands, and the job carries on; `wait_s` ends there too. When it runs out before the validator has finished, there is no job yet: the validator is stopped and the request is denied with `validator did not finish within run_command's 30-second budget`. Separate caps for each part could add up past 60 seconds: a slow validator, a slow connection and a full wait.
- **`wait_job`** blocks for 30 seconds by default, and refuses a longer `wait_s`: `wait_job wait_s must be at most 30`. A long job costs the agent one short call every 30 seconds, however much it prints.
- **A validator** runs for at most 30 seconds, even when the engineer raises its limit, and its time counts towards `run_command`'s budget: it gets whatever is left of the budget, or its limit, whichever is shorter.
- **`search_output`** stops reading after 25 seconds and answers with the matches found so far and the cursor to read on from, as described in [Reading part of a long output](#reading-part-of-a-long-output).

The cap is fixed, not an instance setting: a setting that works with one client and breaks with another is one more thing to get wrong.

### Why jobs and not one call

The model sees a tool's result only when the call returns. A long command in a single call would leave the agent blind until it ended and would run into tool-call timeouts. With a job id, the agent starts the command, then reads its output in steps, while the command is still running.

Jobs belong to the layer, not to the MCP connection. A job keeps running if the agent's connection drops, and the agent finds it again with `list_jobs`. It stops only when it ends, when `cancel_job` stops it, or when it reaches its `timeout_s`.

When the server stops, by a restart, a crash or a logout, its channels to its jobs go with it, but every command runs on, detached, on an SSH target or on the gate machine alike, as described in [wrappers.md](wrappers.md#surviving-the-layer). The one exception is a `self` command at a reboot of the gate machine, or a logout on a laptop, which may end it, as described in [wrappers.md](wrappers.md#the-self-wrapper). At the next start, before it accepts a request:

- **Every job still running is followed again,** on any target. The layer opens a new channel to it and reads on from where it stopped, under the same rules as after a broken channel, so the agent's `wait_job` simply carries on.
- **Every job still waiting for approval ends as `cancelled`,** with the reason `the server restarted`. Every channel's message about it is edited and its buttons stop working, so an approval never carries over a restart, when the configuration or the packs may have changed. The agent asks again, with a new request key, which makes a new job.
- **Each is written to the audit log.**

## Job states

| State | Meaning |
|---|---|
| `pending_approval` | Waiting for a human to approve a manual command; see [approvals.md](approvals.md) |
| `rejected` | A human rejected it before it ran, with their reason if they gave one |
| `expired` | Nobody approved or rejected it in time, so it never ran |
| `denied` | The gate refused it before it could run, with the reason: the command does not exist, its pack is refused, it is broken or disabled, the target is not allowed for it, the token has as many active jobs as its limit allows, or its validator said no. It ends at once, has no output, and never counts towards the token's active jobs |
| `running` | Started: its channel to the target is still being opened, with `connecting: true` in its status, or its command is running there |
| `succeeded` | Finished with exit code 0 |
| `failed` | Ended with a non-zero exit code, or by a signal no stop asked for, such as the out-of-memory killer's, which it names, or could not start, such as when its target could not be reached or its connection broke before the command started, with the reason and no exit code |
| `cancelled` | Stopped by `cancel_job` or `shell-gate cancel`, withdrawn by either before approval, changed while it waited for approval, or still waiting when the server stopped |
| `timed_out` | Killed after reaching the command's `timeout_s` |
| `lost` | The job started, but the layer could not learn how it ended: no `exit` record was written and neither the command's keeper nor any of its processes is left, with `the target rebooted` or `the job's keeper was killed`, or its target was removed or changed while it ran, as described in [wrappers.md](wrappers.md#ending-and-stopping) |

A job that was stopped while it ran, `cancelled` or `timed_out`, also says in `kill_confirmed` whether the command's keeper, or a stopper, saw every process of its group end, as described in [wrappers.md](wrappers.md#ending-and-stopping).

A denied request becomes a job that ends at once as `denied`, with no output, so its id works in every job tool and in `list_jobs`. A refused call, an error, never becomes a job; it is written to the audit log as one line, with no job id.

## What is kept on the gate machine

Everything below lives in the instance's storage folder, described in [configuration.md](configuration.md#storage).

- **One folder per job,** with `request.json` (the call as the agent sent it), `output.jsonl` (every output line, with its stream and sequence number, and none for a denied job) and `result.json` (the final state, exit code and duration, and the approval decision if there was one).
- **One append-only audit log,** which the layer never touches except to add an entry, as described in [configuration.md](configuration.md#the-audit-log-is-only-ever-appended-to), with one line per event, each carrying the job id: the request, every approval step as described in [approvals.md](approvals.md), the start, and the final state. A denial is a job too, with its one line; a refused call makes no job, and its line carries no job id. Every `shell-gate` command that changes the instance, such as a pack install or a new token, writes a line of its own, as described in [configuration.md](configuration.md#the-audit-log-is-only-ever-appended-to). The request's line records the time, the client's token name, its request key, command, arguments, target, decision, the hash of the `command.yaml` that was used, the pack's name and version, a hash of the whole pack folder, and the effective execution, saying whether a local override set it. For an SSH target it also records the host key fingerprint and the SSH settings that applied. If a command is edited later, the log still shows exactly which definition ran.

The agent can read job output through the tools, but it can never edit or delete the job folders or the audit log.

### Reading the audit log

The audit log is **JSON Lines**: one JSON object per event, with every field named.

```
{"time": "2026-11-29T10:02:11Z", "job": "j-0142", "event": "requested", "cmd": "lxd.apt-upgrade", "args": {"instance": "web"}, "target": "lxd-host", "execution": "manual", ...}
```

- **Every line is valid UTF-8.** A character UTF-8 cannot write, such as a lone surrogate in a refused call's `args`, is written as its JSON escape, `\ud800`, so writing the log never fails on what an agent sent.
- **Named fields,** so `grep` and `jq` work on the file, and no argument value containing a space or a quote can shift a column.
- **`shell-gate log` prints it for a person,** one readable line per event, as in [approvals.md](approvals.md#in-the-audit-log):

  ```
  shell-gate log                       # the readable view, newest last
  shell-gate log --job j-0142          # one job's whole story
  shell-gate log --denied --since 1d   # what was refused in the last day
  shell-gate log --follow              # new events as they happen
  ```

- **It only reads.** It never changes the file, which the layer only ever appends to.
- **The arguments are shown escaped,** as in `shell-gate pending`: control characters, escape sequences and invisible or direction-changing characters appear as escapes such as `\x1b` and `\u202e`.
- **It reads rotated files too,** when they sit next to `audit.log` under the usual renamed names, such as `audit.log.1` or `audit.log.1.gz`, so `--since` reaches back past a rotation.

### What deserves attention: `--summary`

`shell-gate log --summary` counts the events worth a look over a period, and names the commands, reasons and addresses behind each count:

```
shell-gate log --summary --since 7d

Denied requests           23   lxd.apt-upgrade 14 (validator: instance 'db-primary' is protected)
                               lxd.delete-instance 9 (command does not exist)
Refused calls              4   run_command 3 (args: unknown argument 'instanse')
                               wait_job 1 (wait_s must be at most 30)
Rejected by a person       2
Expired, nobody decided    1
Ignored approval answers   3   telegram user 99812 (not allowed)
Refused connections        5   from 10.50.130.77 (not in allow_from)
Dropped channel messages  41   telegram 41 (from outside the configured chat)
Oversized requests         1   agent-vm 1 (largest 3.2 MB, limit 1 MB)
Request keys               3   agent-vm 2 repeated, 1 used for a different call
Timed out or lost jobs     1
Warnings                   2   the TLS certificate is an authority (2 times)
```

- **Repeated denials of one command** show the agent trying, again and again, something the whitelist or a validator forbids.
- **Requests for commands that do not exist** show the agent guessing at what it might be allowed to do.
- **Refused calls** show the agent getting a call wrong, often a sign that the guidance or an argument's description needs work.
- **Ignored approval answers and refused connections** show someone other than the agent trying the gate.
- **Dropped channel messages,** counted from the hourly lines by channel, show that someone outside the chat has found the bot; a sudden rise is worth a look.
- **Oversized requests,** by token with the largest size, show a client that holds a valid token and is broken or probing.
- **Repeated and conflicting request keys,** by token, show an agent resending calls after timeouts, which is expected now and then, or reusing keys by mistake, a sign that the guidance on keys needs work.
- **Timed-out and lost jobs** show targets or commands in trouble.
- **Warnings** from startup and `reload` are listed once each, with how many times they were given: TLS disabled, an old certificate, a certificate that can sign others, a loopback address, a jump host key that can run commands, and a `self` target that runs as the layer's own user.
- **It only reads,** like the rest of `shell-gate log`, and sends no alerts. Alerts are on the [roadmap](../roadmap/alerts.md).

## Guidance for the agent

The server teaches the agent how to use it through the MCP `instructions` it sends when a client connects, and through each tool's description. Clients are expected to pass both to the model, but not every client is known to pass the instructions, so the flow also sits in `list_packs`'s description, and `load_instructions` returns the whole guide.

- **Any MCP client gets it,** with nothing to install: connecting is enough.
- **It ships with the server,** so it always describes the tools the server actually has.
- **What it teaches:** finding a command with `list_packs` first and then `list_commands(pack=...)`; following a job with `wait_job` until it ends; that `pending` means a person is deciding, so the agent waits rather than asking again; that a denial is final, and the agent does not rephrase its way around it; how to pick a target with `describe_command`; and when to stop and ask the person. The rule for request keys sits in `run_command`'s description alone, where the agent reads it as it writes a call.
- **It is paid for on every turn,** so it stays short. Claude Code, for example, defers MCP tools by default: at the start of a session the model gets only the tool names and the server's `instructions`, and a tool's full definition loads when the model looks it up. The instructions are the one text the model always has, even in a session that never uses the gate. Claude Code cuts instructions and upfront tool descriptions at 4,096 characters.
- **The instructions hold at most 2,000 characters,** the most important first: when to use the gate, the flow in one line, `list_packs`, `list_commands(pack=...)`, `describe_command(cmds=[...])`, `run_command`, `wait_job`, the rules that matter most, and one line for a client that loads tools on demand, worded for any client: `If your client loads tools on demand, load all of this server's tools in one search.`
- **The load-on-demand line is kept on purpose.** In Claude Code, which loads MCP tools on demand, it saves the several turns of loading the tools one at a time, each re-sending the whole context, for about 25 tokens a turn. A client that loads every tool upfront pays those tokens for nothing, which is far less than one turn saved.
- **Each tool description holds at most 600 characters:** what the tool is for in its first sentence, then what is needed to call it and to read its answer, such as `cursor`, `!` for stderr, `[cut: N bytes]`, a missing `[end: line N]`, `truncated` and `wait_s=0`. Nothing in it repeats the instructions, so no rule is paid for twice, with one exception: `list_packs`'s description also gives the flow in one line, `list_packs → list_commands(pack) → describe_command → run_command → wait_job`. Not every client is known to pass the instructions to the model, and the flow is what an agent most needs from them. Each argument's description is one line.
- **No tool asks to be loaded upfront.** The server sets no `anthropic/alwaysLoad`, so a session that never uses the gate pays nothing for its tool definitions, and one that does pays a single lookup.
- **`load_instructions` returns the instructions word for word,** the same text the server sends when a client connects, so there is one guide and never two to keep in step. An agent calls it when a `hint` sends it there, or whenever it lacks the details.
- **A test pins the sizes,** as described in [testing.md](testing.md#sizes-of-the-guidance), so guidance that grows fails CI instead of costing quietly on every turn.
- **It guides; it never enforces.** Every rule it describes is also checked by the layer, as ground rule 1 in [README.md](README.md) says.
- **No plugin.** Nothing for a client's plugin system ships with the server. Connection settings could not go in one anyway: the address and the token differ on every gate machine, and a token never sits in a file that ships.

**Skills are out of scope.** A skill that uses the gate for a task, such as backing up a whole LXD server, is the agent's side of the work, not the engine's. It can combine commands from any number of packs, and it lives wherever its author keeps it: its own repository, a pack's repository, or the engineer's own files. This repository holds no skills and no rules for them. Every step a skill takes is an ordinary `run_command` call, checked by the layer like any other: a command that is not installed, is disabled or needs approval is handled exactly as it would be without the skill.

## Permissions in the client

An MCP client's per-tool permissions, such as Claude Code's, see `run_command` as one tool, whatever command it is asked to run. The layer's execution checks are the real gate, and they are the stronger one: they run on the gate machine, outside the agent's machine.
