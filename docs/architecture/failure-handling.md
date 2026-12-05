# Failure handling

## The rule: fail hard, nothing silent

Every failure is loud and explicit. Nothing is skipped, defaulted, truncated or passed without saying so. When something is ambiguous, the layer refuses and explains why. A bookkeeping mistake that denies a command in real use is acceptable; a mistake that lets something through quietly is not.

## At startup: refuse to start

The server checks every definition before it accepts a single request. If anything is invalid, it refuses to start.

What it checks:

1. The system is Linux or macOS, and the server is not running as root. Otherwise startup stops at once, before any other check: `shell-gate supports Linux and macOS only`, or `shell-gate must not run as root`.
2. The configuration file loads, has no unknown fields, sets every number setting to a whole number of at least 1, and `listen.port` to at most 65535, as described in [configuration.md](configuration.md#how-yaml-is-read), keeps `defaults.validator_timeout_s` at 30 seconds or less and `limits.validator_stderr_kb` at 10240 or less and `limits.max_args_kb` at or below `limits.max_request_kb`, sets `storage.dir` when it is not the default configuration file, and sits outside `commands/` and the job folders. It, and `known_hosts`, `tokens.yaml` and `keys/` next to it, can be read only by their owner, as described in [configuration.md](configuration.md).
3. Every folder in `commands/`, except a namespace's `_helpers/` and what it holds, follows the name and folder rules in [commands.md](commands.md): each part of its path is a valid name, every command sits inside a namespace, and no folder is both a command and a group. Everything in `commands/` is a folder or a regular file with a single hard link, never a symbolic link or any other kind of file, and nothing in it, `_helpers/` included, is a `__pycache__/` folder or a `.pyc` file.
4. Every `command.yaml` loads, its `description` is one line of at most 120 characters, its `args` schema is valid JSON Schema with `additionalProperties: false` at every level, no `patternProperties`, and every `pattern` one RE2 compiles, its `execution` is `manual` or `auto`, its `timeout_s` and `max_args_kb`, when set, are whole numbers of at least 1, and it has exactly one of `exec` and `script`.
5. Every argument's name matches `^[a-z][a-z0-9_]*$`, and every `exec` placeholder fills a whole element and names a required string, integer or boolean argument that the schema defines.
6. Every script and validator named in a `command.yaml` exists as a plain file in that command's own folder, and the folder holds no file other than `command.yaml` and the files it names.
7. Every `_helpers/` sits at the root of a namespace. Its `__init__.py` is empty. Every other helper in it contains the line `USED_BY = UsedBy(__file__)`, found by searching its text without loading it, and has its matching YAML file, and every name listed in each YAML file is a real command in the helper's own namespace.
8. Every namespace has a `pack.yaml` with every required field and no unknown one, a `name` equal to the folder's name, a semantic `version`, an SPDX `license`, a `description` of one line of at most 120 characters, a `max_args_kb`, when set, that is a whole number of at least 1, and a `validator_env`, when set, of valid names, each listed once, none of them `HOME`, `PATH`, `LAYER_COMMAND` or starting with `PYTHON`. A namespace folder holds no files other than its `pack.yaml`.
9. Every entry in `command_overrides` names a pack or command that exists, under a known sub-section, `execution`, `targets` or `max_args_kb`; a `max_args_kb` in a `pack.yaml` or `command.yaml` is at most the instance's `limits.max_args_kb`; an `execution` value is `manual`, `auto` or `disabled`; a `max_args_kb` value is a whole number of at least 1 and at most `limits.max_request_kb`.
10. `commands/packs.lock` loads, every pack in `commands/` has an entry and every entry has a pack, and every pack installed from git matches its recorded hash.
11. Every target is valid: a known `protocol`, every required field and no unknown one. Each SSH target has a key at `keys/target-<target>_ed25519` readable only by its owner, a pinned host key in the instance's `known_hosts`, a `jump`, when set, that names a known jump host, and a `job_dir`, when set, that is an absolute path or starts with `~/`. Each `self` target has a `bash` 5 or newer in the layer's fixed list, a `job_dir`, when set, that is an absolute path or starts with `~/`, and a `run_as` user that exists, with `sudo -n -u <user> true` working when it is not the layer's own user.
12. Every jump host is valid: every required field and no unknown one, a key at `keys/jump-<jump host>_ed25519` readable only by its owner, and a pinned host key in the instance's `known_hosts`.
13. Every group names only known targets, and `default_target`, `default_group` and every entry in `command_overrides.targets` name a known target or group and an existing pack or command.
14. The `listen` section is valid, as described in [topology.md](topology.md): an `address` that does not listen everywhere and is on one of the gate machine's own network interfaces, or appears on one within `address_wait_min`, from 1 to 60, while every other check has passed, a free port when starting a server, a non-empty `allow_from` of exact addresses, and an explicit `tls` choice. When TLS is on: a readable certificate that has not expired and names the listen address, a key readable only by its owner, and a `warn_after_days`, when set, from 1 to 365. A certificate older than `warn_after_days` gives a warning, on the console and in the audit log, and does not stop startup. So do a certificate that is an authority or whose key usage allows signing certificates, and `tls: disabled` on any address but a loopback one.
15. The `approvals` section is valid, as described in [approvals.md](approvals.md#in-the-configuration): every listed channel is known and its extra is installed, has every required field and no unknown one, and has a non-empty `allowed_users`.
16. The storage folder, described in [configuration.md](configuration.md#storage), can be read only by its owner, is writable, and, when starting a server, is not locked by another running server.

**Two parts are for starting a server only:** the free port in check 14 and the lock in check 16. A running server holds both, so `shell-gate pack install` and `shell-gate pack update` run every check except those two parts. `shell-gate reload` runs the same checks on `config.yaml`, and those that compare it with the installed packs, but not on the packs' own contents, as described in [configuration.md](configuration.md#applying-a-change).

When checks fail, the server **reports every problem it found**, not just the first, and exits with a non-zero code, so everything can be fixed in one pass.

Edits made to `commands/` while the server is running are checked again on every call, and a broken command fails loudly on its own.

### Reaching the targets

After the checks above pass, startup connects to every jump host the way `shell-gate jump test` does, and to every SSH target the way `shell-gate target test` does, described in [targets.md](targets.md#testing-a-target), and reports each result on the console and in the audit log, in the same plain words.

- **A target that cannot be reached does not stop startup.** One machine switched off must not stop the gate for every other target.
- **A broken definition still does,** as in the checks above: a missing key, a key others can read, an unknown field. Those are mistakes in the setup; a machine that is off is not.
- **A job for a target that cannot be reached ends as `failed` before anything runs,** with the same message and no exit code, so the agent learns why.

## At runtime

| Where | What must never happen | What happens instead |
|---|---|---|
| Audit log | The log write fails and the job runs anyway | No log, no run: the request is refused |
| Connection from an address not in `allow_from` | The TLS handshake starts, the request is read, or it is served | Closed as soon as it is accepted, before TLS and HTTP, and logged with the address it came from |
| A flood of refused connections | The audit log fills the disk, and every job stops on "no log, no run" | Each kind of refusal, an address outside `allow_from`, an `Origin` header and a missing, unknown or revoked token, has its own cap: up to 60 a minute are logged one by one, and past that, one line per minute says how many more of that kind there were and from where |
| Request with an `Origin` header | A web page in a browser reaches the server through DNS rebinding | Refused before the token is looked at, and logged under its own cap |
| Request larger than `max_request_kb` | The body is read whole, or reaches the MCP SDK | Checked only after the token is accepted: without a valid token, refused as a bad token with its body unread; with one, refused as soon as the body passes the limit, and logged with the token's name and the size, never the body |
| Missing, unknown or revoked token | The request is served | Refused before the request is served, and logged with the address it came from, under its own cap; a revoked token by its name, never a token's value |
| Disabled command | It is reported as missing, or runs anyway | Refused with `disabled by local configuration` |
| Installed pack edited by hand | The edited code runs | Every command of that pack is refused, naming the pack whose files no longer match `packs.lock` |
| `commands/` and `packs.lock` disagree while the server runs, such as a pack folder copied in or deleted by hand | The pack's commands run, or vanish without a word | The pack is listed as refused, naming the mismatch, its commands are refused, and the next start refuses |
| `config.yaml` saved again while `reload` runs | Content no check has seen is applied, or the copy differs from what was applied | `reload` writes the copy from the bytes it checked and names it to the server, which loads that copy, never `config.yaml`, as described in [configuration.md](configuration.md#applying-a-change) |
| `shell-gate reload` with a broken `config.yaml` | The broken configuration is applied, or the server stops | Nothing changes: every problem is listed, and the running server keeps its configuration |
| `pack install` or `pack update` with a pack that breaks a startup check | The pack installs, and the server refuses to start next time | Refused before the review, listing every problem; nothing is installed |
| `pack install` with a shortened commit id | Git guesses, or the install fails with git's own error | Refused, asking for all 40 characters |
| Git server refuses to fetch a commit by its id | The install fails, or fetches something else | The layer fetches the repository's branches and tags, checks the commit is among them, and says so in its output and the audit log |
| `pack install` from a branch | The branch is installed | Refused: only a tag or a commit is accepted |
| `pack install` with a taken name | The old pack is overwritten | Refused, naming the installed pack that holds the name |
| `pack remove` while a local override names the pack | The pack is removed, and the next start fails on the leftover override | Refused, naming every override to delete first |
| Approval button pressed on a job already decided, withdrawn or expired | The job runs, or the press is ignored silently | Nothing runs, and the person is told the job's state and who decided it |
| Pack or override changed while a job waits for approval | The approved job runs a definition the person never saw | The job does not run: it ends as `cancelled` with `the command changed while it waited for approval`, and its messages are edited |
| `shell-gate approve`, `reject`, `jobs` or `cancel` from another user of the gate machine | The decision counts | Refused by the server's own check on the socket, and logged |
| Approval answer from someone not allowed | It counts as an approval | Ignored for the job, and the person is told they may not answer; logged one by one up to 60 a minute for each channel, then counted once a minute, and only the logged ones get a reply |
| A message to a channel's bot or app from outside its configured chat or channel, such as a stranger's direct message | The audit log fills with strangers' messages, or the bot answers them | Dropped, with no reply; one line an hour says how many, from how many senders. The one exception is a `/start` message carrying the code of a waiting `shell-gate channel whoami telegram` run, sent from a private chat with the bot or from a group |
| Approval channel cannot be reached | The request waits where nobody sees it, with no sign of the failure | The failure is logged loudly, and the request still waits on the other channels and on the gate machine |
| No `target` given, and no `default_target` | The command runs somewhere | Refused: `no target given and no default_target set` |
| Target not allowed for the command | The command runs there, or on another target | Refused, naming the targets the command may use |
| Command that no group allows | It runs anyway, or looks missing | Listed as having no allowed target, and refused with that reason |
| A target with no `bash` 5 or newer | Scripts run with it and fail on newer features | A `self` target stops startup; an SSH target is reported by `target test` and at startup like a target that cannot be reached, and a job for it ends as `failed` before anything runs, with no exit code. Each names every `bash` found, with its path and version, and how to install a newer one, such as `brew install bash` |
| SSH target cannot be reached | The job waits, or looks like it ran | The job ends as `failed` before anything runs, with no exit code, saying in plain words what failed, as `shell-gate target test` would |
| A jump host's key can run commands there | Nothing says so, and a copy of the key opens a shell on the jump host | `jump test` and startup warn on the console and in the audit log, and carry on, as described in [targets.md](targets.md#jump-hosts) |
| Host key of an SSH target changed | The connection goes ahead | The job ends as `failed` before anything runs, with no exit code, telling the person to confirm the new key with `shell-gate target add` |
| Validator file deleted or renamed while the server runs | The command runs with no validation | Refused: `validate_args.py named in command.yaml does not exist` |
| Broken `command.yaml` | `list_commands()` quietly drops the command | It is listed as broken, with the first line of the loader's error, `describe_command` gives the whole error, and `run_command` refuses it with that error |
| Output limits | Output is cut off and the agent does not know | Every page says `truncated: true` and how much is missing |
| A client gives up before `run_command` answers | The job is lost to the agent, which runs the command again | The job runs on and is logged; `list_jobs(statuses=["succeeded", "running", "pending_approval"])` shows it, whether it is still going or has already succeeded, and `run_command`'s description tells the agent to check there before retrying |
| A client cuts an answer on its way to the model | The agent takes a cut page as whole and skips lines it never saw | The block has lost its `[end: line N]` and the `cursor` after it, so the cut shows, and the agent reads again from the last line it saw |
| Timeout | The job is reported as a plain failure | Its own state, `timed_out`, with the limit that was reached |
| A running command must be stopped now, without the agent | Only a kill on its target by hand stops it, and stopping the server does not | `shell-gate cancel <job id>`, or `--all`, stops it as `cancel_job` does, with `kill_confirmed`, logged as the server's user, as described in [mcp-interface.md](mcp-interface.md#stopping-a-job-from-the-gate-machine) |
| A cancelled or timed-out command cannot be stopped on the target | The job reads as stopped while the command still runs | `kill_confirmed: false`, with the reason, such as the second channel failing |
| SSH drops mid-job | The command dies halfway, or the job looks finished, or stays `running` forever | The command runs on, detached on the target, and the layer tries to reconnect every 30 seconds and keeps following it once it can. If the target still cannot be reached when `timeout_s` passes, the job ends as `timed_out` with `kill_confirmed: false` and the SSH error, saying the wrapper on the target stops the command |
| A laptop sleeps, or the server is stopped, for longer than a running job's `timeout_s` | The job is reported as `timed_out`, may-still-be-running, though it ended long before | The layer still opens a channel once and reads the job's folder: its `exit` file, the wrapper's timeout record or its running command gives the real ending; only when that look fails does it end as `timed_out` with `kill_confirmed: false`, as described in [wrappers.md](wrappers.md#surviving-the-layer) |
| Server stops while jobs run or wait for approval | Jobs stay `running` or `pending_approval` forever, a command is abandoned while it runs, or an old approval runs after the restart | At the next start, a running job on any target is followed again from where it stopped, its command having run on detached, and a waiting one ends as `cancelled` with `the server restarted`, its channel messages edited; each is logged |
| The gate machine reboots, or a laptop's user logs out, while a `self` job runs | The job stays `running` forever, or looks finished | The command may end with the reboot or the session, on Linux and macOS alike; the next start finds no `exit` file and no process of the job, and it ends as `lost`, as described in [wrappers.md](wrappers.md#the-self-wrapper) |
| A command exits and leaves processes running in its group | They run on unseen, with no `timeout_s`, and the job's folder is removed under them | The wrapper stops them, `TERM` then `KILL` after 10 seconds, before it writes the `exit` file, so nothing of a job outlives its command |
| No exit code | Treated as success | Where no `exit` file and no process of the job is left and neither the layer nor the timer stopped it, the job ends as `lost`, saying how it ended is unknown, on every target |
| A reload or restart removes or changes a running job's target | The layer follows the job on a different machine or user, or fails with no clear state | A job still followed over its open channel ends as usual; one that needs a new channel ends as `lost`, saying its target was removed or its files were not found where the target now points, and a stop ends with `kill_confirmed: false`. The command runs on where it started; the docs warn the engineer, as described in [wrappers.md](wrappers.md#surviving-the-layer) |
| Unknown job id, or a job of another token | An empty result, or another client's job | An explicit error: `no such job 'j-999'`, the same for both |
| Validator crashes or times out | The request goes through | The request is denied, with the crash or timeout as the reason |
| Validator exits non-zero with no stderr | A denial with no reason | Denied with `validator exited <code> without giving a reason` |
| Helper used by an unlisted command | The helper runs anyway | The guard raises, naming the command, the helper and the YAML file to fix |
| `LAYER_COMMAND` missing | The guard assumes something | The guard raises |
| Unknown or misspelled argument | It is ignored | The request is rejected, naming the argument |
| Nested object sent as a JSON string | The string is parsed | The request is rejected with an explicit error |
