# Implementation

This file records what the code decided on its own, and what the architecture docs need to change to match it. The architecture docs were not edited; each change they need is listed in [Updates the architecture needs](#updates-the-architecture-needs), for the person who owns them to accept, change or reject.

Nothing here overrides [docs/architecture/](../architecture/README.md). Where this file and the architecture disagree, the architecture holds until it is updated.

## Where it stands

Everything the architecture decides for the first release is built; only the [roadmap](../roadmap/README.md) is left. The code is in `shell_gate/`, the tests in `tests/`, the release gate in `scripts/release_check.py`, the CI in `.github/workflows/`, and the user guide in [docs/guide/](../guide/README.md).

- **`tox` passes:** the tests on Python 3.12 and 3.15 with 100% coverage, branches included, and `flake8`, strict `mypy`, `pycodestyle`, `pylint` and `isort`.
- **The tests run real jobs:** through the real wrapper on a `self` target, on SSH targets and through a jump host against a real OpenSSH server the tests start, as the test user's own `run_as` and as another user through `sudo`, with a real MCP client over HTTP and TLS.
- **The release check passes:** `scripts/release_check.py`, a scripted MCP client with no AI in it, runs every step of the end-to-end check in [testing.md](../architecture/testing.md#the-end-to-end-check) against a real server.

### What has not run

- **macOS.** The code paths for macOS are written, and the CI runs the tests and the release check on a GitHub macOS runner, but no run has happened yet: the branch has not been pushed. The lines that only macOS runs are marked as such for coverage, which is enforced on Linux.
- **CI itself,** for the same reason: `.github/workflows/ci.yml` and `release-check.yml` are written and have not run on GitHub.
- **Tests that need root on the machine running them,** which the plan names: a clock stepped and a time zone changed while a job runs, and `KillUserProcesses=yes` making `target test` fail. The start-time checks they would exercise read values that no clock change touches, and the code that reports the failure is tested with a channel that reports it.
- **Real Telegram and Slack services.** The channels run against fakes of the two services, as testing.md plans.
- **A Node.js client trusting the certificate through `NODE_EXTRA_CA_CERTS`,** since this machine has no Node.js. Python's default `ssl` context, which checks strictly, accepts it, and refuses a certificate for another name signed with the gate's key.

## New decisions

These are choices the architecture leaves to the code. Each says what was chosen and why.

### I1. One module per concern

`config` reads the configuration, `packs` the packs, `schema` the argument schemas, `gate` the checks and answers, `runner` follows jobs, `wrapper.sh` is the code that runs on a target, `channels` opens SSH and local channels, `server` is the endpoint, `tools` the MCP tools, `control` the socket, `startup` the checks, `serve` the running server, `approvals`, `telegram` and `slack` the approval channels, `packadmin` the `pack` commands, `admin` the key, host-key, certificate and target commands, `logview` the `log` command, and `cli` the `shell-gate` command. The `UsedBy` guard lives in `shell_gate.usedby`, which is what a pack's helpers import.

### I2. Output records of at most 2,000 bytes

Each tagger writes a line as records of at most 2,000 bytes: `o.` or `e.` before the last part of a line, and `o+` or `e+` before every part that has more to follow. The layer joins them back into whole lines.

- **Why:** `bash` writes through a buffer of 4 KB, so a longer line leaves `printf` as several writes, and two taggers appending to one file could mix their parts. A record under the buffer is one write to a file opened for appending, which never mixes with the other tagger's.
- **What it costs:** the `output` file on the target is not plain text. Nothing reads it but the layer.

### I3. The wrapper talks in frames

Everything the wrapper sends on its channel's stdout is a line starting `SG1`: `STARTED`, `D <n>` followed by `n` raw bytes of `output`, `EXIT`, `GONE`, `NEVER`, `MISSING`, `FAIL`, `STOP`, `CLEANED`, `BUSY` and `PROBE`. Any other line is skipped, so a login banner on an SSH target cannot be mistaken for output.

### I4. One wrapper, six modes

The wrapper runs as `start`, `read`, `stop`, `clean` or `probe`, chosen by a variable on its command line. The starter starts the keeper by running the same wrapper text again, from `bash`'s own `BASH_EXECUTION_STRING`, with the mode `keeper`, so no second script travels and nothing is written to the target but the job's folder.

- **The wrapper's own variables, `SG_*`,** travel in the command line beside the `ARG_` variables and never reach the command, which starts with `env -i`.
- **An `exec` command's elements** travel as `bash`'s positional arguments after `-c '<wrapper>' shell-gate`, each quoted.

### I5. A process's id is read before a command substitution

`$BASHPID` inside `$(...)` is the subshell's id, not the caller's. The first version recorded the keeper's start time from inside a command substitution, which was one clock tick off about one time in five, and the job then read as `lost`. The wrapper now keeps its own id in a variable first. Any later change to the wrapper keeps that rule.

### I6. The keeper looks four times a second, without starting a process

Once the `ran` mark exists, the keeper waits with `read -t 0.25` on `go.fifo`, which nothing writes to any more, so each wait costs no new process. Before the mark exists it uses `sleep 0.25`, so it can never read the `go` meant for the command.

### I7. The gate machine's job folder holds `state.json`

Beside `request.json`, `output.jsonl` and `result.json`, a job's folder on the gate machine holds `state.json`: the byte offset, the `started` record, the stop the layer recorded, a line still being joined, the number of lines, and whether the job is connecting or reconnecting.

- **Every line of `output.jsonl` is `{"n": <number>, "s": "o" or "e", "t": <text>}`.**
- **A crash never repeats a line.** Lines are written to `output.jsonl` first and the state after them, so a crash in between leaves lines the state does not count; the next start cuts `output.jsonl` back to the state's count and reads those lines again from the offset.

### I8. Output that is not UTF-8

Bytes that are not valid UTF-8 are shown as U+FFFD, the replacement character. A NUL byte in a command's output is dropped by `bash`'s `read`, which the taggers use.

### I9. Exit codes above 128 are read as signals

`bash` reports a command ended by a signal as 128 plus the signal's number, exactly as a command that exits with that code itself. The keeper reads every exit code above 128 as a signal, such as 137 as `KILL`, as a shell does.

### I10. The pack hash

`sha256:` and the SHA-256 of, for each file in the pack in order of its path: the path relative to the pack folder, a NUL byte, and the SHA-256 of the file's content. Folders, modes and times do not count.

### I11. Request keys

The layer keeps every key in use in memory, by token name and key: the call it was used for, as the command, the arguments in a form where two JSON values are equal exactly when they are the same value, and the target as sent, and the job it made. The index is built again from the kept job folders at every start, and a key is dropped with its job's folder. While a call's checks run, its key holds an event that a repeat waits on.

### I12. Validators

A validator runs as `<the layer's own Python> -B <file>`, in its command's folder, in a new session, so a time-out kills its whole process group. It is the layer's own Python, so `from shell_gate.usedby import UsedBy` works from a helper.

### I13. The endpoint in front of the SDK

A plain ASGI function checks every request before the SDK sees it, in this order: `allow_from` again, so a reload applies from the next request; no `Origin`; a valid token; the path `/mcp`; `POST` only, so `GET` and `DELETE` answer 405; and the body, read and counted up to `max_request_kb`, then handed on. A request's `Mcp-Session-Id` header is dropped.

- **The SDK runs stateless, answering with plain JSON,** never an event stream.
- **The SDK's own DNS-rebinding check is turned off.** It compares the `Host` header with a fixed list, which would refuse a client that reaches the gate by a name or a public address. The layer's own refusal of any `Origin` header stops DNS rebinding instead.
- **The token's name reaches the tools** through the request the SDK passes to its handlers.

### I14. The server's socket and TLS

The layer binds its socket itself and hands it to `uvicorn` on the standard `asyncio` loop, with `h11`. The TLS context is the layer's own, set on `uvicorn` after its configuration loads, so `reload` loads a renewed certificate into the same context.

### I15. Tool arguments are checked by the layer

The SDK's own input check is turned off, so every refusal is the layer's: one line each, at most 10, such as `unknown argument 'jobid'; allowed: job_id, wait_s, tail` and `wait_job wait_s must be at most 30`. `run_command`'s own problems start with the field they are about, such as `args.text:`, `target:` or `request_key:`.

### I16. A line too long to read whole

`read_output(cursor=N, max_lines=1)` on a line whose answer would pass 32 KB answers `{"text": "[end: no lines]", "too_long": {"line": N, "bytes": <length>}, "cursor": N+1, "done": ..., "truncated": true}`.

### I17. A long argument in `list_jobs` and `shell-gate jobs`

A value cut at 300 characters is shown as text: its first 300 characters, then `... [cut: N characters]`.

### I18. `args` is required on `run_command`, and a target needs a `description`

A command with no arguments takes `args={}`. A target's `description` is required, since it is what the agent reads in `describe_command`.

### I19. Helpers

A usage list is a YAML list of full command names. `_helpers/` holds only modules and their lists: no folders.

### I20. Tokens

A token is `sg_` and 43 characters of 256 random bits. `tokens.yaml` is a list of entries, each with its name, hash and creation time, and the time it was revoked. A revoked entry is kept, so a request with a revoked token is logged by its name.

### I21. Commands a person runs

- **`shell-gate check`** is new: it runs every startup check and reports every problem and warning, without starting a server.
- **`target init` and `jump init` print a placeholder in `from=`,** `<the address box sees this machine connect from>`. The layer cannot know the address a target sees, as [targets.md](../architecture/targets.md#the-user-on-an-ssh-target) explains.
- **`target add` and `jump add` pin the host's ed25519 key,** found with `ssh-keyscan`, once the person confirms its fingerprint.
- **`tls init` makes an ECDSA P-256 key,** which every TLS 1.3 client accepts.

### I22. Channels to a target

- **A channel is ended by signalling its own process group,** since every channel starts in a new session. A job's keeper runs in a group of its own, so it is never touched. `asyncio`'s own `kill` was dropped: it first polls the child and can take its exit status from the event loop's watcher.
- **Every wait after a kill has a time limit.** A process that still holds a channel's pipes would otherwise keep the wait open for as long as it lives.
- **The layer runs under systemd** when its own control group sits under a `user@<uid>.service` and ends in a `.service` of its own. A system service, or a terminal, is not that.
- **A first channel that fails before any frame** ends the job as `failed` only when SSH or `sudo` said why in words the layer knows, such as `Connection refused` or `Host key verification failed`. Anything else is a broken channel, and the layer reconnects.

### I23. The storage folder

Startup creates the storage folder when it is missing, readable only by its owner. The server's lock is `server.lock` inside it, held with `flock`.

### I24. Packs from git

- **`pack install <url>@<tag or commit>#<pack>`;** a tag that holds `/` is not accepted, since the `@` and the `#` around it must split the source unambiguously.
- **`pack update <pack> <tag or commit>`** for a pack from git, and `pack update <pack>` for a local one, which copies it again from the path `packs.lock` records.
- **Git runs with `-c` settings** that allow only the HTTPS and SSH protocols, turn off submodules, hooks, the file-system monitor, templates and every LFS filter, and with `GIT_TERMINAL_PROMPT=0`. The person's own configuration, such as credentials, still applies.
- **The tag is resolved with `git ls-remote`** before anything is fetched; a name that is only a branch is refused there.
- **The new folder replaces the old one in one step** with `renameat2(RENAME_EXCHANGE)` on Linux and `renamex_np(RENAME_SWAP)` on macOS, so a running server never sees a moment with no pack.
- **A pack with a `_tests/` folder is refused** before the checks, naming the folder.

### I25. The review

The summary lists every new, removed and changed command, a command that becomes `auto` marked `(!)`, every local override that now differs from what the author chose, every variable added to `validator_env`, and every changed file by kind: script, validator, helper or file. The full diff, unified and escaped, is offered after it, `Show full diff? [Y/n]`, and on a first install `Show every file?`. Every review ends with what the pack can reach.

### I26. Key rotation

`rotate-key` makes the new key beside the old one as `<key>.new`, prints its line, asks the person to add it, and runs `true` over SSH with the new key. A jump host's key runs `false` by design, so for it any answer but SSH's own failure, exit code 255, proves the key works. Only then does the new key replace the old one; otherwise the new key is deleted and nothing changes.

### I27. `jump test`

It runs `true` on the jump host with its key: 255 is a failure, 0 means the key can run commands and gives the warning, any other code means the key only forwards. It then checks each target behind the jump host by forwarding to it with `-W` and reading SSH's banner.

### I28. Startup reaches every target

After the checks pass and the port is bound, startup runs `jump test` on every jump host and `target test` on every SSH target, the targets at the same time, prints each line, writes them to the audit log as one `reach` entry, and starts whatever they found.

### I29. Leftover job folders on a target

A job that ends marks its folder on the target as left behind, and the clean-up that removes it clears the mark. The first time the layer reaches a target again, at most once a minute for each target, it runs the clean-up for every job marked there whose target still points where it did. The wrapper's clean-up refuses while the keeper or the command's group still runs.

### I30. Approval channels

- **One adapter per app behind one interface,** with the layer's `Hub` doing every check: who may answer, whether the job waits, whether the request was cut.
- **Telegram uses the Bot API directly over HTTPS with `httpx`,** by long polling, so its extra installs `httpx` alone. **Slack uses `slack_sdk`'s Socket Mode client** over `aiohttp`.
- **A rejection's reason:** in Telegram, a reply to the request message from an allowed person rejects it with the reply as the reason; in Slack, Reject opens a modal with an optional text box.
- **Each message is plain text:** no `parse_mode` in Telegram, `plain_text` blocks in Slack. Slack's limit is a section's 3,000 characters; Telegram's is 4,096.
- **A channel's identity** is a hash of its settings other than `allowed_users`, kept with each message, so a moved channel is told from the same one and its old messages are left alone.
- **Messages are edited** when the request is approved, rejected, withdrawn, expired, cancelled at a restart or cancelled because the command changed. The channels start before the restart's clean-up, so the restart can edit them.
- **A failed poll** is logged and tried again after 5 seconds.

### I31. `shell-gate channel whoami telegram`

With a server running a Telegram channel, the command asks it for a code through `control.sock`, then waits on a second request for up to 5 minutes. Otherwise it reads `bot_token` alone from `config.yaml`, skips every update already waiting, and polls itself. A message matches when one of its words is the code, with or without its dash, which covers `/start <code>`, `/start@bot <code>` and the code typed by hand.

### I32. `shell-gate log`

Rotated files are found next to `audit.log` as `audit.log.N`, `audit.log.N.gz`, `audit.log-<date>` and `audit.log-<date>.gz`, read oldest first. `--follow` starts at the end of the file and carries on into a fresh `audit.log` after a rename. `--summary` groups the counts by what lies behind them, as mcp-interface.md shows.

### I33. The follower never leaves a job running on an error it did not expect

Any error the follower of a job did not expect ends the job as `failed`, with the error, on the console and in the audit log. Without it, such an error would end the follower's task and leave the job `running` for ever.

### I34. Tests

- **The integration tests start their own OpenSSH server,** as the test user on a spare port, rather than one in a container, so they run on a laptop and in CI alike with no container runtime.
- **The `sudo` test uses the system's `nobody` account,** and skips where the test user may not run commands as `nobody` without a password.
- **Coverage follows subprocesses,** `[tool.coverage.run] patch = ["subprocess"]` in `pyproject.toml`. A validator runs with a cleared environment, so the `UsedBy` guard is also tested in the test's own process.
- **Lines that cannot run on Linux are marked** `pragma: no cover` with the reason: the macOS branches of the peer check and the folder swap, the `__main__` line, and the test server's own start failure.

### I35. The release check

`scripts/release_check.py` builds a throwaway instance with TLS, a `self` target and an SSH target, installs the sample pack and a token, runs `shell-gate serve`, and drives it with the MCP SDK's own client. On Linux CI it listens on the runner's own network address, since a hosted runner cannot host a VM; on macOS on `127.0.0.1`, as testing.md says.

## Updates the architecture needs

Each entry names the document, what it says now, and what the code does. None has been applied.

### A1. wrappers.md: the taggers write records, not whole lines

The keeper's step 2 says each tagger appends whole lines to `output`. They append records of at most 2,000 bytes, as [I2](#i2-output-records-of-at-most-2000-bytes) says, so that two streams never mix. The table of the job's folder could say `output` holds every line, in records marked with its stream.

### A2. wrappers.md and testing.md: `bash` adds three variables of its own

Both say a command sees only `HOME`, the fixed `PATH` and its `ARG_` variables. A script also sees `PWD`, `SHLVL` and `_`, which `bash` sets itself in every shell. They hold nothing from the login, the user's files or the layer, but the sentence, and the test it plans, should allow them.

### A3. wrappers.md: an exit code above 128

The `exit` record says it holds the command's exit code or the signal that ended it. The two cannot be told apart above 128, as [I9](#i9-exit-codes-above-128-are-read-as-signals) says. The table in "Ending and stopping" could say a command that exits with such a code itself reads as ended by that signal.

### A4. mcp-interface.md: what a job's folder holds

"What is kept on the gate machine" lists `request.json`, `output.jsonl` and `result.json`. It also holds `state.json`, as [I7](#i7-the-gate-machines-job-folder-holds-statejson) says, which wrappers.md already relies on for the byte offset and the `started` record.

### A5. commands.md: output that is not text

"What a command prints" could say that bytes that are not UTF-8 reach the agent as U+FFFD and NUL bytes are dropped, as [I8](#i8-output-that-is-not-utf-8) says.

### A6. tool-settings.md: pylint and isort settings

`setup.cfg` has sections tool-settings.md does not show:

- **`[pylint.design]`** raises pylint's design-size limits, such as 10 arguments and 40 local variables a function, which `run_command`'s checks, the configuration loader and the follower pass.
- **`[pylint.messages_control]`** turns off `use-implicit-booleaness-not-comparison`, since a test that asserts `== []` says what it expects, and `duplicate-code`, which flags the test packs' fixtures. The tests that use `pytest` fixtures turn off `redefined-outer-name` in their own first line.
- **`[isort] known_first_party = shell_gate,tests`,** since `isort` otherwise places `shell_gate` differently when it is installed in `tox`'s environment and when it is installed for editing.
- **`[mypy-re2.*]` and `[mypy-ruamel.*]`,** the sections its own comment asks for: `google-re2` and `ruamel.yaml` ship no type information.

tool-settings.md's copy of `setup.cfg` could show them.

### A7. project-setup.md: the SDK's own DNS-rebinding check

"The SDK never decides who gets in" could add that the SDK's own `Host` and `Origin` check is turned off, and why, as [I13](#i13-the-endpoint-in-front-of-the-sdk) says, so a later SDK update that turns it back on is noticed.

### A8. mcp-interface.md: the answer for a line too long

"How much one answer holds" says such an answer says so, with the line's length, but gives no shape. [I16](#i16-a-line-too-long-to-read-whole) is the shape the code uses.

### A9. mcp-interface.md: `args` is required

The documents always pass `args` but never say whether it may be left out. The code requires it, as [I18](#i18-args-is-required-on-run_command-and-a-target-needs-a-description) says.

### A10. targets.md and configuration.md: a target's `description`

The documents show a `description` on every target and say the agent sees it, but do not say it is required. The code requires it.

### A11. validation.md: the usage list's shape and `_helpers/` folders

The documents do not say what a usage list holds or whether `_helpers/` may hold folders. The code takes a YAML list and refuses folders, as [I19](#i19-helpers) says.

### A12. testing.md: how the tests reach their servers

The plan's integration tests use "a throwaway OpenSSH server in a container"; the tests start `sshd` as the test user instead, as [I34](#i34-tests) says. The Linux release check uses the runner's network address rather than a VM, as [I35](#i35-the-release-check) says. testing.md could say either is enough, or keep the container and the VM as the plan.

### A13. targets.md: what `target init` can print

"A dedicated key for each target" says `target init` prints the line to add on the target. The layer cannot know the address for its `from=`, so the line it prints holds a placeholder, as [I21](#i21-commands-a-person-runs) says. The document could say so, and the setup guide could show how to find the address.

### A14. commands.md: `pack update`'s arguments, and tags with `/`

commands.md says `pack update` uses the recorded source but not how the new version is named. The code takes `pack update <pack> <tag or commit>`, and refuses a tag holding `/`, as [I24](#i24-packs-from-git) says.

### A15. The commands a person runs: `shell-gate check`

No document lists `shell-gate check`. It runs the startup checks without a server, as `pack install` and `reload` already do for their own parts. It could join the commands in topology.md or failure-handling.md, or be removed.

### A16. wrappers.md: how often the keeper looks

The keeper's step 5 says it looks once a second. It looks four times a second, at no extra cost, as [I6](#i6-the-keeper-looks-four-times-a-second-without-starting-a-process) says, so a quick command answers sooner. The step could say "at least once a second".

### A17. failure-handling.md: telling an unreachable target from a broken channel

"SSH target cannot be reached" ends the job as `failed` before anything runs. The layer tells that case from a channel that broke after it connected only by SSH's own message, as [I22](#i22-channels-to-a-target) says. Any message it does not know is treated as a broken channel, so the job is followed again rather than failed. The row could say so.

### A18. approvals.md: how a rejection's reason is given

approvals.md says a reason comes from "a reply in Telegram, or a text box in Slack". The code takes any reply to the request message, from an allowed person, as a rejection with that reason, as [I30](#i30-approval-channels) says. The sentence could say a reply rejects.

### A19. testing.md: the tests that need root

The plan's tests of a stepped clock, a new time zone and `KillUserProcesses=yes` need root on the machine that runs them, which neither a developer's laptop nor a hosted runner gives the tests. testing.md could move them to the release check on a VM, or drop them in favour of the unit tests of the start-time check.
