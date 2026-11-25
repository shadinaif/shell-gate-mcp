# MCP interface

## One server

The layer is a single MCP server. It has one process to start, stop and watch, one whitelist, one audit log and one token, and the job tools can see every job because all jobs live in the same place. Splitting it into several servers would add no security, since they would all run on the same laptop with the same SSH key.

A second server makes sense only for a second environment with different stakes, such as production next to staging. Each would then have its own SSH key, token, `commands/` and log.

Any MCP client that supports the streamable HTTP transport connects to it. In Claude Code, for example:

```bash
claude mcp add --transport http shell-gate http://<laptop address>:<port>/mcp --header "Authorization: Bearer <token>"
```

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
- **No expiry** in the first release: a token works until it is revoked.
- **Every refused request is logged,** with the address it came from.
- **In the VM, the token goes into the client's user-level settings,** such as the `--header` of `claude mcp add` above, and never into a project file such as `.mcp.json` that may be committed.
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
| `describe_command(cmds=[...])` | For each of up to 10 commands: its description, effective execution, `response`, `timeout_s`, the targets it may run on with their descriptions and the default marked, and its argument schema exactly as the layer checks it |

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

- **`list_packs` says to call it first.** Its description begins `Call this first`, and `list_commands`'s description says to pass the `pack` that `list_packs` named, so the agent never pulls in nine packs' commands to use one.
- **One line per pack and per command,** as text, for the same reason output lines are: an object per entry repeats its keys on every line. A pack's commands cost about 18 tokens each.
- **`pack` is checked against the packs installed now.** An unknown pack is refused, naming the installed ones.
- **Every description is one line of at most 120 characters,** for a pack and for a command, and startup refuses a longer one, as described in [commands.md](commands.md). These lines are what fill the listings. Longer guidance goes in the arguments' descriptions, which only `describe_command` shows.
- **`describe_command` gives the rest,** for up to 10 commands in one call:

```
describe_command(cmds=["lxd.restart-instance"]) →
{"commands":[{"cmd":"lxd.restart-instance","description":"Restart an LXD instance.","execution":"auto",
  "response":"async","timeout_s":120,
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

`run_command(cmd=..., args={...}, target=..., wait_s=...)` runs every check in [validation.md](validation.md), starts the job, waits up to `wait_s` seconds for it to end, and replies with the job id, the decision and where the job stands. `target` is optional and names a target; leaving it out means the instance's default target, as described in [targets.md](targets.md).

```
run_command(cmd="lxd.create-snapshot", args={"instance": "web"})
  → {job_id: "j-0143", decision: "allowed", status: "succeeded", exit_code: 0, duration_s: 4, lines: 3, tail: "1  ..."}
run_command(cmd="lxd.restart-instance", args={"instance": "web"})
  → {job_id: "j-0144", decision: "allowed", status: "running", elapsed_s: 5, lines: 2, last_output_s_ago: 1}
```

- **`wait_s` is 5 seconds when left out,** from 0 to 30; more than 30 is refused. Many jobs end within seconds, such as a snapshot, a service restart or a `git pull`, and each one that does saves the agent the turn it would have spent on `wait_job`.
- **The answer has `wait_job`'s shape,** with the job id and the decision added: the final state and the last 20 lines when the job ended in time, or the short running status when it did not. The agent then carries on with `wait_job`, as described in [What `wait_job` returns](#what-wait_job-returns).
- **`wait_s=0` answers as soon as the job has started.**
- **A manual command answers `pending` at once,** whatever `wait_s` says: nobody approves in seconds.
- **An immediate command waits until it ends,** within its own `timeout_s`, whatever `wait_s` says, as described below.

`decision` is `allowed`, `pending` (waiting for approval) or `denied`. A denial always carries the reason, so the agent knows why and does not retry blindly:

```json
{"decision": "denied", "reason": "command 'lxd.delete-instance' does not exist"}
```

### Quick commands: `response: immediate`

A command that takes a second, such as listing instances, should not cost the agent a second call. Its `command.yaml` can say so:

```yaml
description: List the LXD instances.
execution: auto
response: immediate      # optional; async when left out
timeout_s: 20
```

```
run_command(cmd="lxd.list-instances", args={})  → {job_id: "j-0150", decision: "allowed", status: "succeeded", exit_code: 0, output: "1  NAME   STATE    IPV4 ...", cursor: 13}
```

- **`immediate`:** `run_command` waits for the job to end and answers with its final state, exit code and output. It is still a full job, with a job id, a folder and audit log lines, so `read_output` returns the same output again, and `wait_job` its final state.
- **`async`, the default:** `run_command` waits up to `wait_s`, 5 seconds unless the agent says otherwise, and the agent follows a job that has not ended with `wait_job`.
- **The agent knows in advance.** `describe_command` shows each command's `response`, so the same command always answers the same way.
- **An immediate command sets its own `timeout_s`, at most 30 seconds,** and startup refuses one that does not. A call that blocks for minutes would run into the MCP client's own tool-call timeout and leave the agent blind, which is why jobs exist. It must be the command's own value, because a pack's author cannot know the instance's default, and a change to that default must never break a pack's commands.
- **A manual command still answers `pending` at once.** Nobody approves in seconds, so the agent follows it with `wait_job`. Only waiting for the run itself is immediate, which also holds when an override switches a command between `manual` and `auto`.
- **A long output is not sent in full.** The answer holds the first page and a cursor, as `read_output` does, with `truncated: true` when there is more, within the limits in [How much one answer holds](#how-much-one-answer-holds).

### Following a job

| Tool | Returns |
|---|---|
| `read_output(job_id=..., cursor=..., max_lines=...)` | The output lines from line `cursor` on, the next cursor, and whether the job is done. `tail=N` in place of `cursor` starts at the last N lines. 100 lines unless `max_lines` says otherwise, up to 1,000, as described in [How much one answer holds](#how-much-one-answer-holds) |
| `search_output(job_id=..., pattern=..., ignore_case=..., max_matches=...)` | The lines that match `pattern`, each with its line number, and whether there were more matches than `max_matches` |
| `wait_job(job_id=..., timeout_s=..., tail=...)` | Blocks until the job ends or `timeout_s` passes. While the job runs or waits, it returns a short status and no output; once the job has ended, its final state and its last 20 lines, or `tail` lines. `timeout_s` defaults to 30 seconds, more than 30 is refused, and `timeout_s=0` checks the job without waiting. Described in [What `wait_job` returns](#what-wait_job-returns) |
| `cancel_job(job_id=...)` | Stops a running job, or withdraws one still waiting for approval |
| `list_jobs(status=...)` | Recent jobs, so the agent can pick a job back up after losing track of it |

### Reading part of a long output

A long output, such as a 20,000-line upgrade, should not cost the agent its context just to see how it ended or to find one error. The shape of the answer decides whether something is an argument or a tool of its own:

- **The tail is an argument on `read_output`.** `read_output(job_id=..., tail=50)` returns what `read_output` always returns, starting at the last 50 lines. Its cursor lets the agent follow a running job from there. `cursor` and `tail` together are refused, never guessed between.
- **Search is its own tool,** because it returns something different: only the matching lines, each with its line number. The agent then reads around a match with `read_output(cursor=...)`.

```
read_output(job_id="j-0142", tail=20)          → {text: "19981  ...the last 20...", cursor: 20001, done: true}
search_output(job_id="j-0142", pattern="E:")   → {matches: "18412! E: Unable to locate ...", truncated: false}
read_output(job_id="j-0142", cursor=18405, max_lines=15)
```

- **The pattern is plain text,** never a regular expression, and `ignore_case=true` matches regardless of case. A regular expression from the agent would run inside the layer, and Python's `re` has no time limit: a pattern such as `(a+)+$` over a long line can keep the layer busy for minutes. Plain text covers what an agent looks for, such as `E:`, `error` or `Traceback`. Regular expressions with a time limit are on the [roadmap](../roadmap/regex-search.md).

### How much one answer holds

Every line an answer carries lands in the agent's context and stays there, paid for on every later turn, so the size of an answer is a cost the agent pays long after reading it.

- **At most 32 KB, counted on the whole answer as it is sent,** JSON and all, never on the line text alone, so the shape of the answer can never push it over. That is about 9,000 to 10,000 tokens of log text.
- **It applies to every answer that carries output:** a `read_output` page, an immediate command's `run_command` answer, `wait_job`'s last lines and `search_output`'s matches.
- **A `read_output` page holds 100 lines unless `max_lines` asks for another number, up to 1,000.** The agent reads on purpose, mostly around a match from `search_output` or step by step through an output, and 100 lines is about 8 KB, or 2,500 tokens. A larger `max_lines` is refused, never cut down silently. Short lines can fill 32 KB with up to 1,000 of them; longer ones reach 32 KB first.
- **An immediate command's answer holds as many lines as fit in 32 KB.** The agent ran the command to see its output, such as a list of instances, so stopping at 100 lines would only cost it another full turn to fetch the rest.
- **In an answer with several lines, a line longer than 4 KB is cut,** and says it was cut and how long it is in full. 4 KB is about 1,000 tokens, far more than a log line, so one huge line, such as a JSON blob, cannot push the other lines out of a page. The whole line stays in `output.jsonl`.
- **`read_output(cursor=N, max_lines=1)` returns line N whole, up to 32 KB,** for when the agent needs a long line.
- **A line longer than 32 KB cannot be read whole through the gate.** The answer says so, with the line's length, so the agent knows what it is missing. A command's author avoids such lines, as described in [commands.md](commands.md#what-a-command-prints).
- **An answer ends at whichever comes first,** its line limit or 32 KB. When 32 KB comes first, it says `truncated: true` and gives the cursor to carry on from, as when the line limit is reached. A tail that does not fit keeps its last lines and leaves out the earliest.
- **Why 32 KB:** an MCP client may treat a large answer its own way. Claude Code saves any answer over 50,000 characters to a file and gives the model only its path, and warns the person over 10,000 tokens. 32 KB stays under both, so a page always reaches the agent as a page.

### How output lines are laid out

Every answer that carries output lines sends them as one block of text, one output line per line, each starting with its line number. Only the few small fields around them, such as `cursor`, `done` and `truncated`, are JSON:

```
read_output(job_id="j-0142", cursor=18405, max_lines=3) →
{cursor: 18408, done: true, truncated: false, text:
"18405  Setting up libssl3 (3.0.13-0ubuntu3.4) ...
18406! W: --force-yes is deprecated, use one of the options starting with --allow instead.
18407  Unpacking openssl:amd64 ... [cut: 18,234 bytes]"}
```

- **The block is `text` in `read_output`,** `output` in an immediate `run_command` answer, `tail` in `wait_job` and `matches` in `search_output`.
- **Every line starts with its number,** so the agent can point at a line without counting. Lines are numbered from 1, and `cursor` is the number of the next line to return: `read_output(cursor=18405)` starts at line 18405, and the `cursor` an answer gives back is the line after its last one.
- **A `!` after the number marks a line from stderr,** and a space one from stdout. Where an error appeared among the other lines is kept, at one character a line.
- **A line keeps its own spaces and tabs exactly as printed,** such as the indentation of a Python traceback. Nothing in a line is trimmed or changed, except the cut at 4 KB.
- **A line cut at 4 KB ends with `[cut: N bytes]`,** giving its full length.
- **Text that is not ASCII is sent as it is,** never escaped. Python's JSON writer escapes it by default, which makes a short Arabic phrase 63 characters instead of 13, so a test pins the setting.
- **Why text and not an object per line:** on 100 lines of typical `apt` output, the numbered text is 9% larger than the bare lines, an array of strings 4%, and an object per line, such as `{"n": 18405, "stream": "stdout", "text": "..."}`, 60%. In tokens the gap is wider, because keys, quotes and braces each cost tokens of their own. The line numbers are worth their 9%: without them the agent counts, and gets it wrong. Claude Code's own file reader uses the same layout.

### How an answer is sent

Every answer is one MCP text block holding compact JSON, and nothing else:

```json
{"cursor":18408,"done":true,"truncated":false,"text":"18405! Traceback (most recent call last):\n18406!   File \"/opt/app/main.py\", line 12, in <module>\n..."}
```

- **Sent once.** No tool returns `structuredContent` or declares an `outputSchema`. The spec asks a tool that returns `structuredContent` to send the same JSON as text too, so the answer would travel twice: some clients pass both copies to the model, doubling the cost, Claude Code reportedly passes only `structuredContent`, and some clients read only text. One text block reads the same in every client.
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
- **A denial is not an error.** The call worked and the gate said no, so `run_command` answers normally with `decision: denied` and its reason.
- **Errors in the MCP protocol itself,** such as an unknown tool or malformed JSON, stay the SDK's JSON-RPC errors.

### What `wait_job` returns

Following a job is the call an agent makes most, so what it returns decides most of what a job costs in context. What the agent needs while a job runs is whether it is still running and still making progress, almost never the lines themselves; once it ends, whether it succeeded and, on a failure, the last lines, where the reason usually is. Anything else it asks for on purpose, with `read_output` or `search_output`.

- **It returns when the job ends or `timeout_s` passes, never on new output.** A job that prints a lot then costs no more calls than a quiet one.
- **While the job runs, it returns a short status and no output.** `last_output_s_ago` shows a job that has gone quiet, such as one stuck at a prompt, without reading a line. Before the job prints anything, it counts from the start.
- **While nobody has approved the job,** it returns `pending_approval` with how long the job has waited, as described in [approvals.md](approvals.md#while-a-job-waits).
- **Once the job has ended, it returns the final state and the last 20 lines.** `tail=N` asks for more or fewer, up to 1,000 within the 32 KB an answer holds, and `tail=0` for none. `lines` says how many lines the whole output has, so the agent always knows how much it has not seen. A job that ended before it ran anything, such as a rejected one, has no lines.
- **`timeout_s=0` checks without waiting,** and returns the same answer at once. There is no separate status tool: `wait_job(timeout_s=0, tail=0)` is how the agent asks where a job stands.
- **It has no `cursor`.** Reading forward through the output is `read_output`'s job: `read_output(cursor=...)` still follows a running job line by line when the agent really needs to watch it.

```
wait_job(job_id="j-0142")    → {status: "running", elapsed_s: 240, lines: 8412, last_output_s_ago: 2}
wait_job(job_id="j-0142")    → {status: "failed", exit_code: 100, duration_s: 610, lines: 20112, tail: "20093  ...\n20112! E: Unable to locate package foo"}
```

A 15-minute upgrade that prints 20,000 lines costs about 30 status answers of some 30 tokens each, and one final answer of a few hundred: under 2,000 tokens in all. Returning every new line, as `read_output` does, would put all 20,000 lines into the agent's context.

A typical run:

```
run_command(cmd="lxd.restart-instance", args={"instance": "web"})  → {job_id: "j-0142", decision: "allowed", status: "running", elapsed_s: 5, lines: 2, last_output_s_ago: 1}
wait_job(job_id="j-0142")    → {status: "running", elapsed_s: 35, lines: 12, last_output_s_ago: 4}
wait_job(job_id="j-0142")    → {status: "succeeded", exit_code: 0, duration_s: 41, lines: 47, tail: "28  ...the last 20..."}
```

### Why no call blocks for more than 30 seconds

Many MCP clients give up on a tool call after 60 seconds, the default request timeout of the official TypeScript MCP SDK that many of them are built on. When the client gives up first, the agent gets a timeout error instead of an answer, and cannot tell whether the job is in trouble. Every call that waits therefore stops at 30 seconds, a margin under that limit, whatever the client:

- **`wait_job`** blocks for 30 seconds by default, and refuses a longer `timeout_s`: `wait_job timeout_s must be at most 30`. A long job costs the agent one short call every 30 seconds, however much it prints.
- **An immediate command** sets a `timeout_s` of at most 30 seconds.
- **A validator** runs for at most 30 seconds, even when the engineer raises its limit.

The cap is fixed, not an instance setting: a setting that works with one client and breaks with another is one more thing to get wrong.

### Why jobs and not one call

The model sees a tool's result only when the call returns. A long command in a single call would leave the agent blind until it ended and would run into tool-call timeouts. With a job id, the agent starts the command, then reads its output in steps, while the command is still running.

Jobs belong to the layer, not to the MCP connection. A job keeps running if the agent's connection drops, and the agent finds it again with `list_jobs`. Only `cancel_job` stops it.

## Job states

| State | Meaning |
|---|---|
| `pending_approval` | Waiting for a human to approve a manual command; see [approvals.md](approvals.md) |
| `rejected` | A human rejected it before it ran, with their reason if they gave one |
| `expired` | Nobody approved or rejected it in time, so it never ran |
| `running` | Running on the target server |
| `succeeded` | Finished with exit code 0 |
| `failed` | Finished with a non-zero exit code, or without one |
| `cancelled` | Stopped by `cancel_job`, or withdrawn by it before approval |
| `timed_out` | Killed after reaching the command's `timeout_s` |
| `lost` | The SSH connection dropped mid-job. The remote command may still be running, and the state says so. |

A denied request never becomes a running job, but it is still written to the audit log.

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
- **It reads rotated files too,** when they sit next to `audit.log` under the usual renamed names, such as `audit.log.1` or `audit.log.1.gz`, so `--since` reaches back past a rotation.

### What deserves attention: `--summary`

`shell-gate log --summary` counts the events worth a look over a period, and names the commands, reasons and addresses behind each count:

```
shell-gate log --summary --since 7d

Denied requests           23   lxd.apt-upgrade 14 (validator: instance 'db-primary' is protected)
                               lxd.delete-instance 9 (command does not exist)
Rejected by a person       2
Expired, nobody decided    1
Ignored approval answers   3   telegram user 99812 (not allowed)
Refused connections        5   from 10.50.130.77 (not in allow_from)
Timed out or lost jobs     1
```

- **Repeated denials of one command** show the agent trying, again and again, something the whitelist or a validator forbids.
- **Requests for commands that do not exist** show the agent guessing at what it might be allowed to do.
- **Ignored approval answers and refused connections** show someone other than the agent trying the gate.
- **Timed-out and lost jobs** show targets or commands in trouble.
- **It only reads,** like the rest of `shell-gate log`, and sends no alerts.

## Guidance for the agent

The server teaches the agent how to use it through the MCP `instructions` it sends when a client connects, and through each tool's description. Clients pass both to the model; Claude Code, for example, shows the instructions as "MCP Server Instructions".

- **Any MCP client gets it,** with nothing to install: connecting is enough.
- **It ships with the server,** so it always describes the tools the server actually has.
- **What it teaches:** finding a command with `list_packs` first and then `list_commands(pack=...)`; following a job with `wait_job` until it ends; that `pending` means a person is deciding, so the agent waits rather than asking again; that a denial is final, and the agent does not rephrase its way around it; how to pick a target with `describe_command`; and when to stop and ask the person.
- **It is paid for on every turn,** so it stays short. Claude Code, for example, defers MCP tools by default: at the start of a session the model gets only the tool names and the server's `instructions`, and a tool's full definition loads when the model looks it up. The instructions are the one text the model always has, even in a session that never uses the gate. Claude Code cuts instructions and upfront tool descriptions at 4,096 characters.
- **The instructions hold at most 2,000 characters,** the most important first: when to use the gate, the flow in one line, `list_packs`, `list_commands(pack=...)`, `describe_command(cmds=[...])`, `run_command`, `wait_job`, the rules that matter most, and, for a client that defers tools, to load all of this server's tools in one search rather than one at a time.
- **Each tool description holds at most 600 characters:** what the tool is for in its first sentence, then what is needed to call it and to read its answer, such as `cursor`, `!` for stderr, `[cut: N bytes]`, `truncated` and `timeout_s=0`. Nothing in it repeats the instructions, so no rule is paid for twice. Each argument's description is one line.
- **No tool asks to be loaded upfront.** The server sets no `anthropic/alwaysLoad`, so a session that never uses the gate pays nothing for its tool definitions, and one that does pays a single lookup. A user who wants them upfront sets `alwaysLoad` in their own client configuration.
- **A test pins the sizes,** as described in [testing.md](testing.md#sizes-of-the-guidance), so guidance that grows fails CI instead of costing quietly on every turn.
- **It guides; it never enforces.** Every rule it describes is also checked by the layer, as ground rule 1 in [README.md](README.md) says.
- **No plugin.** Nothing for a client's plugin system ships with the server. Connection settings could not go in one anyway: the address and the token differ on every laptop, and a token never sits in a file that ships.

**Skills are out of scope.** A skill that uses the gate for a task, such as backing up a whole LXD server, is the agent's side of the work, not the engine's. It can combine commands from any number of packs, and it lives wherever its author keeps it: its own repository, a pack's repository, or the engineer's own files. This repository holds no skills and no rules for them. Every step a skill takes is an ordinary `run_command` call, checked by the layer like any other: a command that is not installed, is disabled or needs approval is handled exactly as it would be without the skill.

## Permissions in the client

An MCP client's per-tool permissions, such as Claude Code's, see `run_command` as one tool, whatever command it is asked to run. The layer's execution checks are the real gate, and they are the stronger one: they run on the laptop, outside the VM.
