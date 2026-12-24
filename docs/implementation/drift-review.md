# Drift report review

Each point of the drift report, checked against the code and the architecture docs. **Confirmed** means the drift is real. **Defended** means the code is right, or the spec cannot be met as written, and why. **Partly** means part of the point holds. Every row is open: nothing here has been fixed.

## 1. In the architecture but missing in the implementation

| # | Verdict | Finding |
|---|---|---|
| 1.1 | Confirmed | `Hub.posts` lives in memory only, so after a restart `recover()` calls `settle()` on an empty list and no message is edited. A button pressed afterwards does nothing harmful: the hub answers that the job is `cancelled`. But the message still reads as waiting, which the spec rules out. |
| 1.2 | Confirmed | `recover()` writes `cancelled` for a waiting job and nothing for a running one: `runner.resume()` writes no line. |
| 1.3 | Confirmed | `left_on_target` is set only at `runner.py:201` (`lost`) and by `_clean`. Four endings leave the folder for good: `timed_out` from the last look (`runner.py:247-249`); `timed_out` after a stopper (`runner.py:215-220`); `cancelled` with no `exit` record (`runner.py:412-413`); and `failed` when the keeper was killed before `go` (`runner.py:197-198`). The `NOKEEPER` case is fine, because the reader removes the folder itself (`wrapper.sh:237`). |
| 1.4 | Partly | Confirmed for these: `reload` refused by its checks or by `restart_needed` (`cli.py:158-164`), `token create/revoke` errors, `target/jump init` refused because a key exists, `pack remove` refused for overrides, and `pack update` of a pack not installed. Defended for a declined `tls init`: the person said no at the prompt, so the layer refused nothing and nothing changed. That is not the "refused attempt" the spec has in mind, the one its example names: a pack that fails its checks. One caveat: when `config.yaml` does not parse, the CLI has no `storage.dir`, so it does not know where the audit log is. |
| 1.5 | Confirmed | `allowed_users: []` fails `parse_config` (`config.py:480`), so `config` is `None` and `cli.py:293` skips the log. The spec's own steps hit this every time: the first `whoami` runs before any ID is listed. |
| 1.6 | Confirmed | For an update, `review_lines` names an execution override only when the pack's own `execution` changed between versions. It never looks at `targets` or `max_args_kb` overrides, and a new install lists no override at all. |
| 1.7 | Confirmed | `list_packs` walks the folders only (`packs.installed`), so a lock entry whose folder was deleted drops out of the list instead of showing as refused. Its commands answer `does not exist` rather than naming the mismatch. |
| 1.8 | Confirmed | `Slack.start()` has no handling: a `connect()` failure propagates out of `apply_channels`, which stops the server at start, or aborts a reload half-applied, since `self.adapters` is not updated. No `channel_failed` line is written. Telegram logs and retries. A failed post is logged for both channels, through `delivery_failed`. |
| 1.9 | Confirmed | `packadmin.py:489` writes only `pack` and `sudo_user`, though the lock entry it just removed holds the version, source, commit and hash. |
| 1.10 | Confirmed | `release_check.py` falls back to the layer's own user, and neither job in `release-check.yml` sets `SHELL_GATE_TEST_RUN_AS`, though both run `scripts/test-user.sh`, which creates `shellgate-test`. |

## 2. Added with no reference in the architecture

| # | Verdict | Finding |
|---|---|---|
| 2.1 | Confirmed | `shell-gate check` is not in the spec and not recorded in the implementation decisions. |
| 2.2 | Partly | Defended as needed: the spec requires `from=` to hold "the address the target sees", which the layer cannot know behind NAT or across networks. So something has to ask for it (`--from`) or guess it, and the UDP-socket guess picks the local address the kernel would route through. Confirmed as unrecorded. |
| 2.3 | Partly | Defended as needed: `pack update` "uses the source recorded in `packs.lock`", and that source is pinned to one tag or commit. Without a new ref, an update can only fetch the version already installed. Confirmed as unrecorded. |
| 2.4 | Partly | Defended as needed: a restart must follow a running job again from its byte offset, keeper id, boot id and stop request (`wrappers.md`, "The layer keeps its place as a byte offset ... saved in the job's folder on the gate machine"). The spec requires that state to be saved but names no file for it. `result.json` exists only at the end, so it cannot hold it. Confirmed as missing from the file list in `mcp-interface.md`. |
| 2.5 | Defended | The spec requires a framed stream ("The stream is framed") and leaves the format open. `start`, `read`, `stop` and `clean` are the four roles in `wrappers.md`; `status` serves `target test`'s `KillUserProcesses` check, and `probe` serves the `job_dir` and quoting checks. All of this is recorded in C1. |
| 2.6 | Partly | Defended: the jump-host name rule is in the spec (`targets.md:119`); `authors: []` fails "Required. A list of names"; and an empty folder is neither a command nor a group (`commands.md:47`). Confirmed as additions: a required target `description`; the name rule applied to token and group names; no sub-folders in `_helpers/` (the spec only says to import "as a package"); and no `/` in a git ref. The last one is a real limit: a tag such as `release/1.0` cannot be installed, because `parse_source` reads `@` only after the URL's last `/`. |
| 2.7 | Defended | This is needed for the spec's own guarantee that "no line of a pack can hide itself". If `\` were left as it is, a pack could write the six characters `\x1b`, which would look exactly like an escaped ESC. Recorded in C4. |
| 2.8 | Partly | The 405 is defended: the spec says the transport "offers no `GET` stream", and the 405 is how that is refused. The 404 is defended as the answer for any other path, but where it sits is wrong; see 3.8. |
| 2.9 | Defended | The spec names one event, `requested`, and no list of events. Each added name records something the spec asks to be logged: a pack's refused attempt (`pack_refused`), an unreachable channel "logged loudly" (`channel_failed`), and `reload` applied, "logs the change" (`reload_applied`). The others record the server's own start, stop and address wait. |
| 2.10 | Partly | Defended as needed: without it, an unexpected exception would leave the job `running` forever, which `failure-handling.md` names as the wrong outcome. Confirmed on one count: the job ends `failed` with no `kill_confirmed`, and without saying that the command may still be running under its keeper. That is the "looks finished" outcome the spec also rules out. |
| 2.11 | Defended | Needed so that no line is lost: a stopper that brings back the `exit` record can arrive before the first channel's reader has sent its last bytes. Recorded in C3. |
| 2.12 | Defended | Needed for the spec's own behaviour at a stop: channels closed and the stop logged. uvicorn re-raises the signal and kills the process before that code runs (C9), and a test proves it. |
| 2.13 | Defended | This is in the spirit of "risky features forced off". Since the layer writes the files itself (C5), `fsckObjects` is what refuses malformed trees, such as entries named `.git` or `..`, before any file is written. Confirmed as unrecorded. |

## 3. Done in a wrong way, not like the architecture

| # | Verdict | Finding |
|---|---|---|
| 3.1 | Confirmed | Reproduced: a schema whose nested object sits inside `anyOf`, with no `additionalProperties` and a lookahead `pattern`, returns no problems from `schema_problems`. `_walk` follows only `properties`, `items` and `prefixItems`. |
| 3.2 | Confirmed | `gate.py:198-205` resolves the reservation only on `CallError`. Any other exception leaves `self.keys[slot]` holding a future nobody resolves, so every resend of that key awaits it forever. 3.1 provides one trigger, `re2.error` at call time. |
| 3.3 | Confirmed | `notify_approval` is awaited inside `run_command` (`gate.py:293-294`). The Telegram client allows 40 s (`POLL_S + 15`), and Slack's web client has its own timeout, so one slow channel pushes the answer past 30 s. |
| 3.4 | Confirmed | `restart_needed` compares only `storage.dir`. The spec says `reload` "refuses a change to ... `storage`". Its stated reason, "cannot move ... its folder", fits `dir` only, but the rule as written covers `keep_jobs_days` too. |
| 3.5 | Confirmed | `wrapper.sh:133` runs `"$BASH" "$folder/script.sh"`, so `$0` holds the path. Changing `$0` would not be enough: the wrapper's settings, the job folder included, are positional arguments on the parent process's command line (C1), which `ps` shows to the command. Under the rule that packs are trusted, this can close as a trade-off, but the sentence in `wrappers.md` is not true of the code. |
| 3.6 | Confirmed | `try_write` swallows `OSError` with no console line, at 36 call sites. Only `requested` (and the CLI's `write` calls) report anything. "No log, no run" cannot apply once a job has started, but "nothing silent" does. |
| 3.7 | Confirmed | `gate.py:453` and `:468` pass `None` as the token. |
| 3.8 | Confirmed | `server.py:119-121` answers 404 before the `Origin` and token checks, with no line in the log. Spec: requests refused before a token is accepted are logged, under the caps. |
| 3.9 | Confirmed | `request_key` and `job_id` are bare strings in the tool schemas, though the layer enforces a length and a pattern on each. The same holds for `cmd` and `target`, which follow the name rules. |
| 3.10 | Confirmed | Counted: 23 test docstrings start `Verify` without `that`, and 131 asserts outside `tests/fixtures` carry no message. |

## 4. Workaround, not exactly like the architecture

| # | Verdict | Finding |
|---|---|---|
| 4.1 | Defended | The keeper's child is the command itself (the subshell `exec`s it), and bash's `wait` gives `128+n` both for a signal and for `exit 128+n`. Bash on the target has no way to tell the two apart. Recorded in C1 as a trade-off. Confirmed only as an architecture text to update. |
| 4.2 | Defended | `targets.md:193` says the layer "tries `/opt/homebrew/bin/bash`, `/usr/local/bin/bash`, `/usr/bin/bash` and `/bin/bash` ... and uses the first that is version 5". The layer cannot know the answer before the channel opens, so the search has to run in the same command line, under a shell every target has: `/bin/sh`. Passing settings as arguments keeps `testing.md:13` true, since the command line's only assignments are the `ARG_` variables. Confirmed only as text to update; see 3.5 for what passing them as arguments exposes. |
| 4.3 | Defended | A process that leaves the command's group, such as through `setsid`, can hold a pipe open forever. An unbounded wait would then never write `exit`, and the job would hang until the layer's last look. The 10 s bound only matters when the group could not be emptied, and only that process's lines can be lost. Confirmed as unrecorded. |
| 4.4 | Partly | Defended for a lone surrogate: RE2 encodes to UTF-8 and fails on one, so `pattern` cannot run on that string. Confirmed for the size limit and for NUL: both could be reported together with the schema's problems, which is what the spec asks for. `args` is already bounded by `max_request_kb`, and RE2 reads a NUL without trouble. |
| 4.5 | Confirmed | `mcp-interface.md:74`: "Every argument has a type". `type: object` is missing, and C4's reason holds no weight: the layer refuses a non-object with its own message either way, and the SDK's input validation is off. |
| 4.6 | Confirmed | `_inside` looks for any parent holding `packs.lock`. A fresh instance's `commands/`, with no pack installed yet, has no `packs.lock`, so a `config.yaml` inside it is not caught. `paths.commands` itself is never compared. |
| 4.7 | Confirmed | `startup.py:336` keeps pack problems by the text `'above limits.max_args_kb'`, so a reworded message silently drops the check from `reload`. |
| 4.8 | Defended | A checkout is where filters, `core.symlinks`, attributes and checkout-time config take effect. Writing the blobs from `ls-tree` and `cat-file` means none of them can run, and a symbolic link arrives as one, for the checks to refuse. This meets the spec's "risky features forced off" more strongly than `-c` flags. Recorded in C5. Confirmed only as text to update. |
| 4.9 | Confirmed | 58 identifiers are built in. A valid SPDX identifier outside them, such as `MIT-CMU` or `Apache-2.0 WITH LLVM-exception`, is refused, though the spec accepts "An SPDX license identifier". `LicenseRef-` is the only way around it. |
| 4.10 | Defended | No filesystem can change a folder and a file in one atomic step. The order chosen makes the gap harmless. The folder leaves `commands/` first, so the commands vanish before the lock changes, and a call in that gap gets `does not exist`. A crash between the two steps leaves a lock entry with no folder, which the next start reports, and `pack remove` finishes the job: it accepts a name that is only in the lock (`packadmin.py:466`). Confirmed only as text to update. |
| 4.11 | Defended | The keeper starts in a subshell that exits at once, so it never enters the starter's job table, and `disown` would have nothing to remove. It gets its own group from `set -m` and is reparented, which is what the spec's `set -m` plus `disown` is for. Recorded in C2. |
| 4.12 | Defended | It runs the same OpenSSH server, needs no Docker on a laptop, and is what `testing.md:114` already does on macOS. Recorded in T2 and A1. |
| 4.13 | Confirmed | The spec wants the client on another machine, reaching the server over a network (`testing.md:113`). GitHub's Linux runners offer KVM, so a VM is possible there; T8 is a shortcut, not a limit of the platform. |
| 4.14 | Partly | Defended for local runs: stepping the clock or restarting the machine needs root and disturbs it. Confirmed for CI: hosted runners have passwordless `sudo`, and `testing.md:56` expects the clock really set on the macOS runner. |

## 5. Other

| # | Verdict | Finding |
|---|---|---|
| 5.1 | Confirmed | `config.py:423`, `(sub.get(scope) or {}).items()`, raises `AttributeError` on a list, and on a string too. |
| 5.2 | Confirmed | `check_instance` runs `_storage`, which runs `mkdir`, before `cli._reload` asks the server and refuses the `storage.dir` change. |
| 5.3 | Partly | Defended: the decisions are kept apart from the architecture because the instruction for this work said to leave the architecture files untouched and record changes in a separate document. Confirmed on a count of its own: "Proposed architecture updates" lists only A1-A3. Several other decisions also contradict the architecture text and have no proposed update: the command line's shape and the exit codes above 128 (C1), no checkout (C5), the license list and the untyped `args` (C4), and `state.json`. |
