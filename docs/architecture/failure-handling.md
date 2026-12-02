# Failure handling

## The rule: fail hard, nothing silent

Every failure is loud and explicit. Nothing is skipped, defaulted, truncated or passed without saying so. When something is ambiguous, the layer refuses and explains why. A bookkeeping mistake that denies a command in real use is acceptable; a mistake that lets something through quietly is not.

## At startup: refuse to start

The server checks every definition before it accepts a single request. If anything is invalid, it refuses to start.

What it checks:

1. The system is Linux or macOS, and the server is not running as root. Otherwise startup stops at once, before any other check: `shell-gate supports Linux and macOS only`, or `shell-gate must not run as root`.
2. The configuration file loads, has no unknown fields, keeps `defaults.validator_timeout_s` at 30 seconds or less, sets `storage.dir` when it is not the default configuration file, and sits outside `commands/` and the job folders. It, and `known_hosts`, `tokens.yaml` and `keys/` next to it, can be read only by their owner, as described in [configuration.md](configuration.md).
3. Every folder in `commands/`, except those starting with `_`, follows the name and folder rules in [commands.md](commands.md): each part of its path is a valid name, every command sits inside a namespace, and no folder is both a command and a group. Everything in `commands/` is a folder or a regular file with a single hard link, never a symbolic link or any other kind of file.
4. Every `command.yaml` loads, its `description` is one line of at most 120 characters, its `args` schema is valid JSON Schema with `additionalProperties: false` at every level, its `execution` is `manual` or `auto`, and it has exactly one of `exec` and `script`.
5. Every argument's name matches `^[a-z][a-z0-9_]*$`, and every `exec` placeholder fills a whole element and names a required string, integer or boolean argument that the schema defines.
6. Every script and validator named in a `command.yaml` exists as a plain file in that command's own folder, and the folder holds no file other than `command.yaml` and the files it names.
7. Every `_helpers/` sits at the root of a namespace. Every helper in it contains the line `USED_BY = UsedBy(__file__)`, found by searching its text without loading it, and has its matching YAML file, and every name listed in each YAML file is a real command in the helper's own namespace.
8. Every namespace has a `pack.yaml` with every required field and no unknown one, a `name` equal to the folder's name, a semantic `version`, an SPDX `license` and a `description` of one line of at most 120 characters. A namespace folder holds no files other than its `pack.yaml`.
9. Every entry in `command_overrides` names a pack or command that exists, under a known sub-section, `execution`, `targets` or `max_args_kb`; a `max_args_kb` in a `pack.yaml` or `command.yaml` is at most the instance's `limits.max_args_kb`; an `execution` value is `manual`, `auto` or `disabled`.
10. `commands/packs.lock` loads, every pack in `commands/` has an entry and every entry has a pack, and every pack installed from git matches its recorded hash.
11. Every target is valid: a known `protocol`, every required field and no unknown one, a key at `keys/target-<target>_ed25519` for each SSH target, a `job_dir`, when set, that is an absolute path or starts with `~/`, readable only by its owner, a pinned host key in the instance's `known_hosts`, and for each `self` target `bash` 5 or newer at the path the layer uses, and a `run_as` user that exists, with `sudo -n -u <user> true` working when it is not the layer's own user. Every `jump` names a known jump host, and every jump host has every required field and no unknown one, a key at `keys/jump-<jump host>_ed25519` readable only by its owner, and a pinned host key. Every group names only known targets, and `default_target`, `default_group` and every entry in `command_overrides.targets` name a known target or group and an existing pack or command.
12. The `listen` section is valid, as described in [topology.md](topology.md): an `address` on one of the laptop's own network interfaces that does not listen everywhere, a free port, a non-empty `allow_from` of exact addresses, and an explicit `tls` choice, with a readable certificate and a key readable only by its owner when TLS is on.
13. The `approvals` section is valid, as described in [approvals.md](approvals.md#in-the-configuration): every listed channel is known and its extra is installed, has every required field and no unknown one, and has a non-empty `allowed_users` of numeric IDs.
14. The storage folder, described in [configuration.md](configuration.md#storage), can be read only by its owner, is writable, and is not locked by another running server.

When checks fail, the server **reports every problem it found**, not just the first, and exits with a non-zero code, so everything can be fixed in one pass.

Edits made to `commands/` while the server is running are checked again on every call, and a broken command fails loudly on its own.

### Reaching the targets

After the checks above pass, startup connects to every SSH target the way `shell-gate target test` does, described in [targets.md](targets.md#testing-a-target), and reports each result on the console and in the audit log, in the same plain words.

- **A target that cannot be reached does not stop startup.** One machine switched off must not stop the gate for every other target.
- **A broken definition still does,** as in the checks above: a missing key, a key others can read, an unknown field. Those are mistakes in the setup; a machine that is off is not.
- **A job for a target that cannot be reached fails before anything runs,** with the same message, so the agent learns why.

## At runtime

| Where | What must never happen | What happens instead |
|---|---|---|
| Audit log | The log write fails and the job runs anyway | No log, no run: the request is refused |
| Request from an address not in `allow_from` | The token is checked, or the request is served | Refused before the token is looked at, and logged with the address it came from |
| A flood of refused connections | The audit log fills the disk, and every job stops on "no log, no run" | Up to 60 refusals a minute are logged one by one; past that, one line per minute says how many more there were, from where and why |
| Request with an `Origin` header | A web page in a browser reaches the server through DNS rebinding | Refused before the token is looked at, and logged |
| Missing, unknown or revoked token | The request is served | Refused before anything else, and logged with the address it came from |
| Disabled command | It is reported as missing, or runs anyway | Refused with `disabled by local configuration` |
| Installed pack edited by hand | The edited code runs | Every command of that pack is refused, naming the pack whose files no longer match `packs.lock` |
| `commands/` and `packs.lock` disagree while the server runs, such as a pack folder copied in or deleted by hand | The pack's commands run, or vanish without a word | The pack is listed as refused, naming the mismatch, its commands are refused, and the next start refuses |
| `shell-gate reload` with a broken `config.yaml` | The broken configuration is applied, or the server stops | Nothing changes: every problem is listed, and the running server keeps its configuration |
| `pack install` or `pack update` with a pack that breaks a startup check | The pack installs, and the server refuses to start next time | Refused before the review, listing every problem; nothing is installed |
| `pack install` from a branch | The branch is installed | Refused: only a tag or a commit is accepted |
| `pack install` with a taken name | The old pack is overwritten | Refused, naming the installed pack that holds the name |
| `pack remove` while a local override names the pack | The pack is removed, and the next start fails on the leftover override | Refused, naming every override to delete first |
| Approval button pressed on a job already decided, withdrawn or expired | The job runs, or the press is ignored silently | Nothing runs, and the person is told the job's state and who decided it |
| Pack or override changed while a job waits for approval | The approved job runs a definition the person never saw | The job does not run: it ends as `cancelled` with `the command changed while it waited for approval`, and its messages are edited |
| `shell-gate approve` or `reject` from another user of the laptop | The decision counts | Refused by the server's own check on the socket, and logged |
| Approval answer from someone not allowed | It counts as an approval | Ignored for the job, and the person is told they may not answer |
| Approval channel cannot be reached | The request waits where nobody sees it, with no sign of the failure | The failure is logged loudly, and the request still waits on the other channels and on the laptop |
| No `target` given, and no `default_target` | The command runs somewhere | Refused: `no target given and no default_target set` |
| Target not allowed for the command | The command runs there, or on another target | Refused, naming the targets the command may use |
| Command that no group allows | It runs anyway, or looks missing | Listed as having no allowed target, and refused with that reason |
| A target with an older `bash` | Scripts run with it and fail on newer features | A `self` target stops startup; an SSH target is reported by `target test` and at startup like a target that cannot be reached, and a job for it fails before anything runs. Each names the version and path found and how to install a newer one, such as `brew install bash` |
| SSH target cannot be reached | The job waits, or looks like it ran | The job ends as `failed` before anything runs, saying in plain words what failed, as `shell-gate target test` would |
| Host key of an SSH target changed | The connection goes ahead | The job fails before anything runs, telling the person to confirm the new key with `shell-gate target add` |
| Validator file deleted or renamed while the server runs | The command runs with no validation | Refused: `validate_args.py named in command.yaml does not exist` |
| Broken `command.yaml` | `list_commands()` quietly drops the command | It is listed as broken, with the first line of the loader's error, `describe_command` gives the whole error, and `run_command` refuses it with that error |
| Output limits | Output is cut off and the agent does not know | Every page says `truncated: true` and how much is missing |
| A client gives up before `run_command` answers | The job is lost to the agent, which runs the command again | The job runs on and is logged; `list_jobs(statuses=["succeeded", "running", "pending_approval"])` shows it, whether it is still going or has already succeeded, and `run_command`'s description tells the agent to check there before retrying |
| A client cuts an answer on its way to the model | The agent takes a cut page as whole and skips lines it never saw | The block has lost its `[end: line N]` and the `cursor` after it, so the cut shows, and the agent reads again from the last line it saw |
| Timeout | The job is reported as a plain failure | Its own state, `timed_out`, with the limit that was reached |
| A cancelled or timed-out command cannot be stopped on the target | The job reads as stopped while the command still runs | `kill_confirmed: false`, with the reason, such as the second connection failing |
| SSH drops mid-job | The command dies halfway, or the job looks finished, or stays `running` forever | The command runs on, detached on the target, and the layer reconnects and keeps following it. If it cannot reconnect, the job ends as `lost`, with the SSH error, saying the command may still be running |
| Server stops while jobs run or wait for approval | Jobs stay `running` or `pending_approval` forever, a remote command is abandoned while it runs, or an old approval runs after the restart | At the next start, a running job on an SSH target is followed again from where it stopped, a running job on a `self` target ends as `lost`, and a waiting one ends as `cancelled` with `the server restarted`, its channel messages edited; each is logged |
| No exit code | Treated as success | On a `self` target, treated as failure. On an SSH target, where no `exit` file and no process of the job is left and neither the layer nor the timer stopped it, the job ends as `lost`, saying how it ended is unknown |
| Unknown job id, or a job of another token | An empty result, or another client's job | An explicit error: `no such job 'j-999'`, the same for both |
| Validator crashes or times out | The request goes through | The request is denied, with the crash or timeout as the reason |
| Validator exits non-zero with no stderr | A denial with no reason | Denied with `validator exited <code> without giving a reason` |
| Helper used by an unlisted command | The helper runs anyway | The guard raises, naming the command, the helper and the YAML file to fix |
| `LAYER_COMMAND` missing | The guard assumes something | The guard raises |
| Unknown or misspelled argument | It is ignored | The request is rejected, naming the argument |
| Nested object sent as a JSON string | The string is parsed | The request is rejected with an explicit error |
