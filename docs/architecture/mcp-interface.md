# MCP interface

## One server

The layer is a single MCP server. It has one process to start, stop and watch, one whitelist, one audit log and one set of client tokens, and all jobs live in one place, where each client's job tools find its own jobs. Splitting it into several servers would add no security, since they would all run on the same laptop with the same SSH keys.

A second server makes sense only for a second environment with different stakes, such as production next to staging. Each would then have its own SSH keys, tokens, `commands/` and log.

A client connects if it runs in the VM, speaks the Streamable HTTP transport, and can send a fixed `Authorization` header. In Claude Code, for example:

```bash
claude mcp add --transport http shell-gate http://<laptop address>:<port>/mcp --header "Authorization: Bearer <token>"
```

| Client | Fixed `Authorization` header, as its own documentation describes on 2026-11-16, not tested by this project |
|---|---|
| Claude Code | `--header` on `claude mcp add` |
| Cursor | `headers` in `mcp.json` |
| VS Code | `headers` in `mcp.json`, for a server of type `http`; versions before 1.124 dropped fixed headers |
| Codex CLI | `bearer_token_env_var` in `config.toml` |

- **The server offers no OAuth discovery.** Some clients, such as Cursor and VS Code, try OAuth instead of the configured header when a server advertises it.
- **Claude's custom connectors do not fit.** They connect from Anthropic's servers, which cannot reach the laptop's private address, and `allow_from` would refuse them anyway.
- **Other clients,** such as Gemini CLI, are not listed: their documentation did not say.

### What is promised about clients

- **The server follows the MCP specification,** in the revision the official Python SDK implements, over Streamable HTTP. The one departure is how a client proves who it is: a fixed bearer token per client, where the specification's optional authorization describes OAuth. The reasons are in [Authentication: one token per client](#authentication-one-token-per-client).
- **Nothing the agent reads is written for one client:** the instructions, the tool descriptions, the answers and the `hint` never name a client or rely on one client's features. The line for clients that load tools on demand is worded for any client that does.
- **Nothing more.** How a client sends headers, passes the instructions to its model, shortens long answers or times out a call is the client's own, and changes between its versions. No client is promised to work, including the one the project is developed with. The table above holds facts from each client's documentation, never a tested promise.
- **The design does not lean on the client where it can avoid it:** every call answers within 30 seconds, a cut answer says so, and a refusal names every problem, whatever the client does with them.

## Authentication: one token per client

Every request carries a bearer token, and each MCP client has its own:

```
shell-gate token create claude-code-vm      # prints the new token once
shell-gate token list
shell-gate token revoke claude-code-vm
```

- **One named token per client,** such as Claude Code in the VM. The audit log records which client made each request, and revoking one token leaves the others working.
- **256 random bits, shown once.** The laptop keeps only a hash of each token, in the instance's `tokens.yaml` described in [configuration.md](configuration.md), so a copy of that file holds no usable token. Tokens are compared in constant time.
- **Rotating** means creating a new token, updating the client and revoking the old one. There is no grace period in which both work.
- **No expiry:** a token works until it is revoked. Expiry is on the [roadmap](../roadmap/token-expiry.md).
- **Every refused request is logged,** with the address it came from, up to 60 a minute. Past that, the refusals are still made but not written one by one: when the minute ends, one line says how many more there were, from which addresses and why. A flood of refused connections then cannot fill the disk and stop every job through "no log, no run".
- **In the VM, the token goes into the client's user-level settings,** never into a file inside a project, which may be committed with it.
- **The agent can read its own token,** because it runs where the client runs. That is accepted: the token allows only what the gate allows, and it is not an SSH key. Revoking it, or stopping the server, cuts the agent off.

## Arguments

- **Always named.** MCP has no positional arguments: every tool call sends its arguments as a JSON object, so every value carries its name. Examples in these docs are always written with named arguments, `read_output(job_id="j-123", cursor=40)`, to match what is actually sent.
- **Closed.** Every input schema sets `additionalProperties: false` at every level. A misspelled or unknown argument is rejected, never ignored.
- **Typed.** Every argument has a type, and constrained values have a pattern or bounds. Anything that does not match is rejected before any code runs.
- **Keyword-only in the Python code too.** Tool functions are declared as `def read_output(*, job_id: str, cursor: int = 1)`, so internal calls are as strict as calls from the agent.
- **Objects are allowed, free-form objects are not.** An argument can be a JSON object, but always a typed model that lists every allowed key. A bare `dict` would accept any key and open a hole in the whitelist. Nesting stays shallow, one or two levels, and every field has a `description`, because that is what the agent reads to know what to send.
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
| `list_commands(pack=...)` | The commands of one pack, or of every pack when `pack` is left out, one line each: the name, the state and the description. The state is the effective execution, `manual` or `auto`, or `broken` with the first line of the loader's error, `disabled` by local configuration, or `no-target` when no target group allows the command |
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

`run_command(cmd=..., args={...}, target=..., wait_s=..., tail=...)` runs every check in [validation.md](validation.md), starts the job, waits up to `wait_s` seconds for it to end, and replies with the job id, the decision and where the job stands. `target` is optional and names a target; leaving it out means the instance's default target, as described in [targets.md](targets.md).

```
run_command(cmd="lxd.create-snapshot", args={"instance": "web"})
  → {job_id: "j-0143", decision: "allowed", status: "succeeded", exit_code: 0, duration_s: 4, lines: 3, tail: "1  ...\n3  ...\n[end: line 3]"}
run_command(cmd="lxd.restart-instance", args={"instance": "web"})
  → {job_id: "j-0144", decision: "allowed", status: "running", elapsed_s: 5, lines: 2, last_output_s_ago: 1}
run_command(cmd="lxd.list-instances", args={}, tail=200)
  → {job_id: "j-0150", decision: "allowed", status: "succeeded", exit_code: 0, duration_s: 1, lines: 13, tail: "1  NAME   STATE    IPV4 ...\n...\n[end: line 13]"}
```

- **`wait_s` is 5 seconds when left out,** from 0 to 30; more than 30 is refused. Many jobs end within seconds, such as a snapshot, a service restart, a listing or a `git pull`, and each one that does saves the agent the turn it would have spent on `wait_job`.
- **The answer has `wait_job`'s shape,** with the job id and the decision added: the final state and the last lines when the job ended in time, or the short running status when it did not. The agent then carries on with `wait_job`, as described in [What `wait_job` returns](#what-wait_job-returns).
- **`tail` works as on `wait_job`:** the last 20 lines by default, up to 1,000 within the 32 KB an answer holds, and `tail=0` for none. An output shorter than the tail comes back whole, so `tail=200` returns a 13-line listing from its first line. The agent asks for a larger tail when it runs a command to see its output, such as a listing.
- **`wait_s` counts from the moment the call arrives,** so the checks, the validator and the SSH connection use part of it. The whole call answers within 30 seconds, as described in [Why no call blocks for more than 30 seconds](#why-no-call-blocks-for-more-than-30-seconds).
- **`wait_s=0` answers as soon as the job has started.**
- **A manual command answers `pending` at once,** whatever `wait_s` says: nobody approves in seconds.
- **Every command answers the same way.** Nothing in `command.yaml` changes how `run_command` answers: a quick command ends within `wait_s`, and a slow one returns its running status, in the same shape. Every job, however quick, has a job id, a folder and audit log lines, so `read_output` and `wait_job` can read it again.

#### After a timeout: check before retrying

A client may give up, or the connection drop, after the job has started but before the answer arrives. The agent then has no job id, and a plain retry would run the command a second time, such as restarting an instance twice.

- **`run_command`'s description tells the agent what to do:** after a timeout or a dropped connection, call `list_jobs(statuses=["succeeded", "running", "pending_approval"])` before trying again, and follow the job it finds rather than starting another.
- **The layer does not guess.** It cannot tell a retry from a deliberate repeat, such as a second restart on purpose, so it runs every call it is given.
- **A duplicate of a manual command shows itself:** the person sees two approval requests for the same command, and can reject the second.

`decision` is `allowed`, `pending` (waiting for approval) or `denied`. A denial always carries the reason, so the agent knows why and does not retry blindly:

```json
{"decision": "denied", "reason": "command 'lxd.delete-instance' does not exist"}
```

### Following a job

| Tool | Returns |
|---|---|
| `read_output(job_id=..., cursor=..., max_lines=...)` | The output lines from line `cursor` on, the next cursor, and whether the job is done. `tail=N` in place of `cursor` starts at the last N lines. 100 lines unless `max_lines` says otherwise, up to 1,000, as described in [How much one answer holds](#how-much-one-answer-holds) |
| `search_output(job_id=..., pattern=..., ignore_case=..., max_matches=...)` | The lines that match `pattern`, each with its line number, and whether there were more matches than `max_matches` |
| `wait_job(job_id=..., timeout_s=..., tail=...)` | Blocks until the job ends or `timeout_s` passes. While the job runs or waits, it returns a short status and no output; once the job has ended, its final state and its last 20 lines, or `tail` lines. `timeout_s` defaults to 30 seconds, more than 30 is refused, and `timeout_s=0` checks the job without waiting. Described in [What `wait_job` returns](#what-wait_job-returns) |
| `cancel_job(job_id=...)` | Stops a running job, or withdraws one still waiting for approval, and answers with its final state |
| `list_jobs(statuses=..., limit=..., since_m=...)` | The caller's recent jobs, one line each with their arguments, so the agent can pick a job back up after losing track of it |

### Whose jobs

- **A job belongs to the token that started it.** `list_jobs` shows only the caller's own jobs, and every other job tool answers a job of another token with `no such job`, exactly as for an id that does not exist, so one client never learns another's jobs, reads their output or cancels them.
- **Job ids are `j-` and a random part,** never a counter, so an id cannot be guessed. The examples in these docs use short ids for reading.
- **Sharing jobs between tokens,** such as for a helper with a token of its own, is on the [roadmap](../roadmap/sharing-jobs.md).

### What `list_jobs` and `cancel_job` return

```
list_jobs(statuses=["running", "pending_approval"]) →
{"jobs":"j-7f3a9c  running  lxd.apt-upgrade  lxd-host  4m ago  {\"instance\":\"web\"}
j-21c0de  pending_approval  lxd.restart-instance  lxd-host  1m ago  {\"instance\":\"db\"}","more":false}

cancel_job(job_id="j-7f3a9c") →
{"status":"cancelled","duration_s":251,"lines":8412,"kill_confirmed":true}
```

- **`list_jobs` gives one line per job,** newest first: its id, state, command, target, how long ago it was requested, and its arguments as compact JSON, as text for the same reason the listings are. The arguments let the agent tell a restart of `web` from a restart of `db` when it looks for a call whose answer it lost. Each value is cut at 300 characters, with its full length.
- **`statuses` filters by one or more job states,** from the states listed in [Job states](#job-states). Left out, every state is listed.
- **`since_m` lists only the jobs requested in the last `since_m` minutes,** from 1 to 86,400, which is 60 days. Left out, it sets no time limit.
- **5 jobs unless `limit` asks for another number,** up to 100, and `more` says whether there were older ones. Only jobs whose folders are still kept are listed, as described in [configuration.md](configuration.md#cleaning-up-job-folders).
- **`cancel_job` answers in `wait_job`'s shape, with no lines,** once the job has ended or the layer has given up stopping it, within the 30 seconds a call may take. `kill_confirmed` says whether the command was seen to end, as described in [targets.md](targets.md#stopping-a-remote-command); a job withdrawn before approval never ran, so it has none.
- **A job that had already ended is left as it was,** and `cancel_job` answers with its final state and `already_ended: true`, so the agent knows nothing was stopped.

### Reading part of a long output

A long output, such as a 20,000-line upgrade, should not cost the agent its context just to see how it ended or to find one error. The shape of the answer decides whether something is an argument or a tool of its own:

- **The tail is an argument on `read_output`.** `read_output(job_id=..., tail=50)` returns what `read_output` always returns, starting at the last 50 lines. Its cursor lets the agent follow a running job from there. `cursor` and `tail` together are refused, never guessed between.
- **Search is its own tool,** because it returns something different: only the matching lines, each with its line number. The agent then reads around a match with `read_output(cursor=...)`.

```
read_output(job_id="j-0142", tail=20)          → {text: "19981  ...the last 20...\n[end: line 20000]", cursor: 20001, done: true}
search_output(job_id="j-0142", pattern="E:")   → {matches: "18412! E: Unable to locate ...\n[end: line 18412]", truncated: false}
read_output(job_id="j-0142", cursor=18405, max_lines=15)
```

- **The pattern is plain text,** never a regular expression, and `ignore_case=true` matches regardless of case. A regular expression from the agent would run inside the layer, and Python's `re` has no time limit: a pattern such as `(a+)+$` over a long line can keep the layer busy for minutes. Plain text covers what an agent looks for, such as `E:`, `error` or `Traceback`. Regular expressions with a time limit are on the [roadmap](../roadmap/regex-search.md).

### How much one answer holds

Every line an answer carries lands in the agent's context and stays there, paid for on every later turn, so the size of an answer is a cost the agent pays long after reading it.

- **At most 32 KB, counted on the whole answer as it is sent,** JSON and all, never on the line text alone, so the shape of the answer can never push it over. That is about 9,000 to 10,000 tokens of log text.
- **It applies to every answer that carries output:** a `read_output` page, the last lines in `run_command`'s and `wait_job`'s answers, and `search_output`'s matches.
- **A `read_output` page holds 100 lines unless `max_lines` asks for another number, up to 1,000.** The agent reads on purpose, mostly around a match from `search_output` or step by step through an output, and 100 lines is about 8 KB, or 2,500 tokens. A larger `max_lines` is refused, never cut down silently. Short lines can fill 32 KB with up to 1,000 of them; longer ones reach 32 KB first.
- **In an answer with several lines, a line longer than 4 KB is cut,** and says it was cut and how long it is in full. 4 KB is about 1,000 tokens, far more than a log line, so one huge line, such as a JSON blob, cannot push the other lines out of a page. The whole line stays in `output.jsonl`.
- **`read_output(cursor=N, max_lines=1)` returns line N whole, up to 32 KB,** for when the agent needs a long line.
- **A line longer than 32 KB cannot be read whole through the gate.** The answer says so, with the line's length, so the agent knows what it is missing. A command's author avoids such lines, as described in [commands.md](commands.md#what-a-command-prints).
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
- **Text that is not ASCII is sent as it is,** never escaped. Python's JSON writer escapes it by default, which makes a short Arabic phrase 63 characters instead of 13, so a test pins the setting.
- **Why text and not an object per line:** on 100 lines of typical `apt` output, the numbered text is 9% larger than the bare lines, an array of strings 4%, and an object per line, such as `{"n": 18405, "stream": "stdout", "text": "..."}`, 60%. In tokens the gap is wider, because keys, quotes and braces each cost tokens of their own. The line numbers are worth their 9%: without them the agent counts, and gets it wrong. Claude Code's own file reader uses the same layout.

### How an answer is sent

Every answer is one MCP text block holding compact JSON, and nothing else:

```json
{"text":"18405! Traceback (most recent call last):\n18406!   File \"/opt/app/main.py\", line 12, in <module>\n...\n[end: line 18407]","cursor":18408,"done":true,"truncated":false}
```

- **Sent once.** No tool returns `structuredContent` or declares an `outputSchema`. The spec asks a tool that returns `structuredContent` to send the same JSON as text too, so the answer would travel twice: some clients pass both copies to the model, doubling the cost; several bug reports against Claude Code say it passes only `structuredContent` and drops the text; and Cursor has been reported to drop a result that carries `structuredContent` alone. One text block reads the same in every client.
- **Compact:** no indentation and no spaces between fields, which would add about half again without telling the agent anything. Only the JSON around the output is compact; the output lines keep their own spacing, as described in [How output lines are laid out](#how-output-lines-are-laid-out).
- **Text that is not ASCII is written as it is,** never escaped.
- **The 32 KB limit counts this text,** exactly as it is sent.
- **The agent learns each answer's fields from the tool descriptions,** as described in [Guidance for the agent](#guidance-for-the-agent), not from a schema.

### How a refused call answers

A refused call costs the agent the error it reads and, above all, the turn of every retry. So a refusal says everything that is wrong at once, briefly:

```
run_command(cmd="lxd.restart-instance", args={"instanse": "Web_1"}, target="lab")  → isError: true
{"errors":["args: unknown argument 'instanse'; allowed: instance","args: missing required argument 'instance'","target: unknown target 'lab'; known: lxd-host, lxd-lab"]}
```

- **Every problem found, in one answer,** up to 10, as startup reports every problem rather than the first. An agent that fixed one argument per retry would pay a turn for each.
- **One line each, at most 300 characters,** written by the layer: which field is wrong and what is allowed. It never repeats the whole arguments or the schema, as a JSON Schema library's own message can for a large object. A list of allowed values that does not fit ends with `and 42 more`, so the cut is said, never silent.
- **A tool result with `isError: true`,** holding one text block of compact JSON like every other answer, so clients treat it as a failed call.
- **An error is a mistake in the call; a denial is the gate saying no.** An error means the call does not fit the tool's contract, such as an unknown argument, `args` larger than the command's size limit or failing its schema, or a target that does not exist: the agent fixes the call. A denial means the call was well formed and the gate refused it: the command does not exist, its pack is refused, it is broken or disabled, the target is not allowed for it, the token already has as many active jobs as its limit allows, or its validator said no. `run_command` then answers normally with `decision: denied` and its reason. Which check gives which is listed in [validation.md](validation.md#the-checks-in-order).
- **Both are written to the audit log,** each with what was wrong, so an agent that keeps getting a call wrong shows up as clearly as one that keeps asking for something forbidden.
- **Errors in the MCP protocol itself,** such as an unknown tool or malformed JSON, stay the SDK's JSON-RPC errors.
- **An answer that shows the agent does not know the gate carries a `hint`:** a `cmd` that breaks the name rules, such as `ls -la`, a command that does not exist, and an unknown `pack`. The agent may never have received the instructions, so the hint says what it most likely got wrong, gives the flow, and points to the full guide:

  ```
  run_command(cmd="ls -la", args={})  → isError: true
  {"errors":["cmd: 'ls -la' is not a command name"],"hint":"shell-gate runs only named commands from installed packs, on the targets set up for them; anything else is outside this gate. Flow: list_packs → list_commands → describe_command → run_command → wait_job. For the full guide, call load_instructions."}
  ```

  The hint is one fixed text, at most 300 characters, and only these answers carry it, so an agent that knows the gate never pays for it.

### What `wait_job` returns

Following a job is the call an agent makes most, so what it returns decides most of what a job costs in context. What the agent needs while a job runs is whether it is still running and still making progress, almost never the lines themselves; once it ends, whether it succeeded and, on a failure, the last lines, where the reason usually is. Anything else it asks for on purpose, with `read_output` or `search_output`.

- **It returns when the job ends or `timeout_s` passes, never on new output.** A job that prints a lot then costs no more calls than a quiet one.
- **While the job runs, it returns a short status and no output.** While the layer is reconnecting to the target after a dropped connection, the status says `reconnecting: true`, as described in [targets.md](targets.md#a-remote-command-runs-detached). `last_output_s_ago` shows a job that has gone quiet, such as one stuck at a prompt, without reading a line. Before the job prints anything, it counts from the start.
- **While nobody has approved the job,** it returns `pending_approval` with how long the job has waited, as described in [approvals.md](approvals.md#while-a-job-waits).
- **Once the job has ended, it returns the final state and the last 20 lines.** `tail=N` asks for more or fewer, up to 1,000 within the 32 KB an answer holds, and `tail=0` for none. `lines` says how many lines the whole output has, so the agent always knows how much it has not seen. A job that ended before it ran anything, such as a rejected one, has no lines.
- **`timeout_s=0` checks without waiting,** and returns the same answer at once. There is no separate status tool: `wait_job(timeout_s=0, tail=0)` is how the agent asks where a job stands.
- **It has no `cursor`.** Reading forward through the output is `read_output`'s job: `read_output(cursor=...)` still follows a running job line by line when the agent really needs to watch it.

```
wait_job(job_id="j-0142")    → {status: "running", elapsed_s: 240, lines: 8412, last_output_s_ago: 2}
wait_job(job_id="j-0142")    → {status: "failed", exit_code: 100, duration_s: 610, lines: 20112, tail: "20093  ...\n20112! E: Unable to locate package foo\n[end: line 20112]"}
```

A 15-minute upgrade that prints 20,000 lines costs about 30 status answers of some 30 tokens each, and one final answer of a few hundred: under 2,000 tokens in all. Returning every new line, as `read_output` does, would put all 20,000 lines into the agent's context.

A typical run:

```
run_command(cmd="lxd.restart-instance", args={"instance": "web"})  → {job_id: "j-0142", decision: "allowed", status: "running", elapsed_s: 5, lines: 2, last_output_s_ago: 1}
wait_job(job_id="j-0142")    → {status: "running", elapsed_s: 35, lines: 12, last_output_s_ago: 4}
wait_job(job_id="j-0142")    → {status: "succeeded", exit_code: 0, duration_s: 41, lines: 47, tail: "28  ...the last 20...\n[end: line 47]"}
```

### Why no call blocks for more than 30 seconds

Many MCP clients give up on a tool call after 60 seconds, the default request timeout of the official TypeScript MCP SDK that many of them are built on. When the client gives up first, the agent gets a timeout error instead of an answer, and cannot tell whether the job is in trouble. Every call therefore answers within 30 seconds of arriving, a margin under that limit, whatever the client:

- **`run_command` has one budget of 30 seconds for the whole call.** The checks, the validator, the SSH connection and the wait all count towards it. When it runs out, `run_command` answers with where the job stands, and the job carries on; `wait_s` ends there too. Separate caps for each part could add up past 60 seconds: a slow validator, a slow connection and a full wait.
- **`wait_job`** blocks for 30 seconds by default, and refuses a longer `timeout_s`: `wait_job timeout_s must be at most 30`. A long job costs the agent one short call every 30 seconds, however much it prints.
- **A validator** runs for at most 30 seconds, even when the engineer raises its limit, and its time counts towards `run_command`'s budget.

The cap is fixed, not an instance setting: a setting that works with one client and breaks with another is one more thing to get wrong.

### Why jobs and not one call

The model sees a tool's result only when the call returns. A long command in a single call would leave the agent blind until it ended and would run into tool-call timeouts. With a job id, the agent starts the command, then reads its output in steps, while the command is still running.

Jobs belong to the layer, not to the MCP connection. A job keeps running if the agent's connection drops, and the agent finds it again with `list_jobs`. It stops only when it ends, when `cancel_job` stops it, or when it reaches its `timeout_s`.

When the server stops, by a restart, a crash or a logout, its SSH connections and local processes go with it, but a command on an SSH target runs on, detached, as described in [targets.md](targets.md#a-remote-command-runs-detached). At the next start, before it accepts a request:

- **Every job still running on an SSH target is followed again.** The layer reconnects to its target and reads on from where it stopped, under the same rules as after a dropped connection, so the agent's `wait_job` simply carries on.
- **Every job still running on a `self` target ends as `lost`,** saying that the server stopped while it ran and that the command may still be running on the laptop. A command on the laptop is not detached, so nothing is left to follow.
- **Every job still waiting for approval ends as `cancelled`,** with the reason `the server restarted`. Every channel's message about it is edited and its buttons stop working, so an approval never carries over a restart, when the configuration or the packs may have changed. The agent asks again, which makes a new job.
- **Each is written to the audit log.**

## Job states

| State | Meaning |
|---|---|
| `pending_approval` | Waiting for a human to approve a manual command; see [approvals.md](approvals.md) |
| `rejected` | A human rejected it before it ran, with their reason if they gave one |
| `expired` | Nobody approved or rejected it in time, so it never ran |
| `running` | Running on the target server |
| `succeeded` | Finished with exit code 0 |
| `failed` | Finished with a non-zero exit code, or without one |
| `cancelled` | Stopped by `cancel_job`, withdrawn by it before approval, changed while it waited for approval, or still waiting when the server stopped |
| `timed_out` | Killed after reaching the command's `timeout_s` |
| `lost` | The layer could not learn how the job ended: it could not reconnect to the target, the server stopped while a job on a `self` target ran, or the command ended on its target without leaving an exit code, ended by something else such as the out-of-memory killer or a reboot. The command may still be running, or may have ended in an unknown way, and the state says which. |

A job that was stopped while it ran, `cancelled` or `timed_out`, also says in `kill_confirmed` whether the layer saw the command end, as described in [targets.md](targets.md#stopping-a-remote-command).

A denied request never becomes a running job, and neither does a refused call, but both are still written to the audit log.

## What is kept on the laptop

Everything below lives in the instance's storage folder, described in [configuration.md](configuration.md#storage).

- **One folder per job,** with `request.json` (the call as the agent sent it), `output.jsonl` (every output line, with its stream and sequence number) and `result.json` (the final state, exit code and duration, and the approval decision if there was one).
- **One append-only audit log,** which the layer never touches except to add an entry, as described in [configuration.md](configuration.md#the-audit-log-is-only-ever-appended-to), with one line per event, each carrying the job id: the request, every approval step as described in [approvals.md](approvals.md), the start, and the final state. The request's line records the time, the client's token name, command, arguments, target, decision, the hash of the `command.yaml` that was used, the pack's name and version, a hash of the whole pack folder, and the effective execution, saying whether a local override set it. For an SSH target it also records the host key fingerprint and the SSH settings that applied. If a command is edited later, the log still shows exactly which definition ran.

The agent can read job output through the tools, but it can never edit or delete the job folders or the audit log.

### Reading the audit log

The audit log is **JSON Lines**: one JSON object per event, with every field named.

```
{"time": "2026-11-29T10:02:11Z", "job": "j-0142", "event": "requested", "cmd": "lxd.apt-upgrade", "args": {"instance": "web"}, "target": "lxd-host", "execution": "manual", ...}
```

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
                               wait_job 1 (timeout_s must be at most 30)
Rejected by a person       2
Expired, nobody decided    1
Ignored approval answers   3   telegram user 99812 (not allowed)
Refused connections        5   from 10.50.130.77 (not in allow_from)
Timed out or lost jobs     1
```

- **Repeated denials of one command** show the agent trying, again and again, something the whitelist or a validator forbids.
- **Requests for commands that do not exist** show the agent guessing at what it might be allowed to do.
- **Refused calls** show the agent getting a call wrong, often a sign that the guidance or an argument's description needs work.
- **Ignored approval answers and refused connections** show someone other than the agent trying the gate.
- **Timed-out and lost jobs** show targets or commands in trouble.
- **It only reads,** like the rest of `shell-gate log`, and sends no alerts. Alerts are on the [roadmap](../roadmap/alerts.md).

## Guidance for the agent

The server teaches the agent how to use it through the MCP `instructions` it sends when a client connects, and through each tool's description. Clients are expected to pass both to the model, but not every client is known to pass the instructions, so the flow also sits in `list_packs`'s description, and `load_instructions` returns the whole guide.

- **Any MCP client gets it,** with nothing to install: connecting is enough.
- **It ships with the server,** so it always describes the tools the server actually has.
- **What it teaches:** finding a command with `list_packs` first and then `list_commands(pack=...)`; following a job with `wait_job` until it ends; that `pending` means a person is deciding, so the agent waits rather than asking again; that a denial is final, and the agent does not rephrase its way around it; how to pick a target with `describe_command`; and when to stop and ask the person.
- **It is paid for on every turn,** so it stays short. Claude Code, for example, defers MCP tools by default: at the start of a session the model gets only the tool names and the server's `instructions`, and a tool's full definition loads when the model looks it up. The instructions are the one text the model always has, even in a session that never uses the gate. Claude Code cuts instructions and upfront tool descriptions at 4,096 characters.
- **The instructions hold at most 2,000 characters,** the most important first: when to use the gate, the flow in one line, `list_packs`, `list_commands(pack=...)`, `describe_command(cmds=[...])`, `run_command`, `wait_job`, the rules that matter most, and one line for a client that loads tools on demand, worded for any client: `If your client loads tools on demand, load all of this server's tools in one search.`
- **The load-on-demand line is kept on purpose.** In Claude Code, which loads MCP tools on demand, it saves the several turns of loading the tools one at a time, each re-sending the whole context, for about 25 tokens a turn. A client that loads every tool upfront pays those tokens for nothing, which is far less than one turn saved. If Claude Code turns out to load them all in one search anyway, the line goes.
- **Each tool description holds at most 600 characters:** what the tool is for in its first sentence, then what is needed to call it and to read its answer, such as `cursor`, `!` for stderr, `[cut: N bytes]`, a missing `[end: line N]`, `truncated` and `timeout_s=0`. Nothing in it repeats the instructions, so no rule is paid for twice, with one exception: `list_packs`'s description also gives the flow in one line, `list_packs → list_commands(pack) → describe_command → run_command → wait_job`. Not every client is known to pass the instructions to the model, and the flow is what an agent most needs from them. Each argument's description is one line.
- **No tool asks to be loaded upfront.** The server sets no `anthropic/alwaysLoad`, so a session that never uses the gate pays nothing for its tool definitions, and one that does pays a single lookup.
- **`load_instructions` returns the instructions word for word,** the same text the server sends when a client connects, so there is one guide and never two to keep in step. An agent calls it when a `hint` sends it there, or whenever it lacks the details.
- **A test pins the sizes,** as described in [testing.md](testing.md#sizes-of-the-guidance), so guidance that grows fails CI instead of costing quietly on every turn.
- **It guides; it never enforces.** Every rule it describes is also checked by the layer, as ground rule 1 in [README.md](README.md) says.
- **No plugin.** Nothing for a client's plugin system ships with the server. Connection settings could not go in one anyway: the address and the token differ on every laptop, and a token never sits in a file that ships.

**Skills are out of scope.** A skill that uses the gate for a task, such as backing up a whole LXD server, is the agent's side of the work, not the engine's. It can combine commands from any number of packs, and it lives wherever its author keeps it: its own repository, a pack's repository, or the engineer's own files. This repository holds no skills and no rules for them. Every step a skill takes is an ordinary `run_command` call, checked by the layer like any other: a command that is not installed, is disabled or needs approval is handled exactly as it would be without the skill.

## Permissions in the client

An MCP client's per-tool permissions, such as Claude Code's, see `run_command` as one tool, whatever command it is asked to run. The layer's execution checks are the real gate, and they are the stronger one: they run on the laptop, outside the VM.
