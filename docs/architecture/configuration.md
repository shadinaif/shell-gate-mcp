# Instance configuration

An instance is one running MCP server with its own configuration. The configuration holds everything that belongs to this gate machine and not to a pack: the targets, the `listen` section, the approval channels and the local overrides.

## Where it lives

- **One YAML file, `~/.config/shell-gate/config.yaml`.** The path is fixed and the same on Linux and macOS: it never follows `XDG_CONFIG_HOME`, as described in [Same paths on Linux and macOS](#same-paths-on-linux-and-macos). YAML, because everything else the engineer writes by hand is YAML too: `command.yaml`, `pack.yaml` and the examples throughout these docs.
- **`shell-gate serve --config <path>` uses another file.** One file is one instance, so two instances on one gate machine are two files.
- **Every `shell-gate` command takes `--config <path>` too,** such as `shell-gate approve --config ~/staging.yaml j-123`, and works on the instance that file belongs to: its files next to it, and its `control.sock` in the storage folder it names. Without `--config`, every command uses the default file, so a command meant for a second instance names it each time.
- **Only its owner can read it.** It holds the approval channels' tokens, so startup refuses a file that anyone else can read, as it does for the SSH key files.
- **It lives outside `commands/` and the job folders,** so nothing installed from a pack can touch it. Startup refuses a configuration file inside either.
- **Unknown fields are refused,** as everywhere else.

## Applying a change

The server reads `config.yaml` once, when it starts, and never again while it runs, so an edit applies only through one of two steps:

- **`shell-gate reload`** runs the startup checks on `config.yaml` as it is now, except the two parts only starting a server needs, including those that compare it with the installed packs: every override names a pack or command that exists, and `limits.max_args_kb` is not below any pack's or command's own `max_args_kb`, as listed in [failure-handling.md](failure-handling.md#at-startup-refuse-to-start). When any check fails, it lists every problem and changes nothing: the running server keeps the configuration it has. When all pass, it writes the copy described below from the same bytes it checked, and tells the running server, through `control.sock`, the same socket as the approval commands, which copy to load, by name. The server loads that copy, never `config.yaml`, applies it and logs the change, so what was checked is what is applied, even when `config.yaml` is saved again in between. A copy that is gone or cannot be read by then changes nothing, and `reload` says so. The packs' own contents are not checked.
- **A start or a reload that passes keeps a copy of what it applied.** The server at startup, or `reload`, reads `config.yaml` once and checks what it read. Once every check has passed, and before the server applies it, it writes those same bytes, never a second read of the file, to `config.yaml.<YYYYMMDD-HHMMSS>.bak` next to it, such as `config.yaml.20261202-133916.bak`, readable only by its owner, since it holds the channel tokens. A start then runs on what it read; a reload has the server load that copy, as above. Content identical to the latest copy is not copied again, and `reload` names that latest copy instead. A start or a reload that fails makes no copy. Copies are never removed by the layer.
- **A restart** reads the file again, and refuses to start if it is broken.
- **`reload` refuses a change to `listen` or `storage`,** naming it, because the server cannot move its address or its folder while it runs; those take a restart. Two parts of `listen` are exceptions. The first is `listen.allow_from`, which `reload` checks and applies like the rest: every request is checked against the list when it arrives, so a removed address is refused from its next request and an added one is let in, with no restart to cancel the jobs waiting for approval. The second is the certificate and key files that `listen.tls` names: `reload` reads them again, as `tls init` writes them when it renews, and checks them as startup does; when they pass, every new connection gets the new certificate, while a connection already open carries on with the old one. Every other change to `listen` still takes a restart, the paths in `listen.tls` and `listen.tls.warn_after_days` included.
- **Jobs are not disturbed.** A running job carries on, though a reload or restart that removes its target, or changes where the target points, loses it, as described in [wrappers.md](wrappers.md#surviving-the-layer). A job waiting for approval runs only if its execution and target group are still what they were when it was requested, as described in [approvals.md](approvals.md#while-a-job-waits), and its messages on a channel the reload removes or moves are left as they are.
- **`tokens.yaml` and `known_hosts` are read on every use,** so `shell-gate token revoke`, `shell-gate target add` and `shell-gate jump add` apply at once, with no reload.

## How YAML is read

Every YAML file the layer reads follows YAML 1.2: `config.yaml`, `tokens.yaml`, `command.yaml`, `pack.yaml`, `packs.lock`, a pack repository's `pack-catalog.yaml` and the helpers' usage lists. They are loaded with `ruamel.yaml`'s pure-Python safe loader.

- **Why:** under YAML 1.1, which PyYAML and every loader built on libyaml follow, a bare `off`, `on`, `yes` or `no` becomes a boolean, so a value written as a word arrives as `true` or `false`. Under YAML 1.2 only `true` and `false` are booleans.
- **Settings take words, not on and off.** Where a setting has a "not used" value, it is the word `disabled`, as in `tls: disabled` and `execution: disabled`, so it reads the same to a person and to the loader.
- **A boolean where a word is expected is refused,** never guessed at: `tls: false` stops startup with `tls must be disabled or {cert, key}`.
- **Every number setting is a whole number of at least 1:** `defaults.timeout_s` and `validator_timeout_s`, the four `limits`, `listen.port`, `listen.address_wait_min`, `listen.tls.warn_after_days`, `approvals.expire_after_min` and `keep_jobs_days` in `config.yaml`, `max_args_kb` in `pack.yaml`, `command.yaml` and `command_overrides`, and `timeout_s` in `command.yaml`. Startup refuses 0, a negative number, a fraction, a word or a boolean, naming the setting, such as `limits.active_jobs_per_token must be a whole number of at least 1`, and so do `pack install` and `pack update`, which run every startup check, and `reload` for the settings in `config.yaml`, since it does not check the packs' own contents. `listen.port` is also at most 65535, and `limits.validator_stderr_kb` at most 10240. Taken as written, a 0 would kill every command at once, deny or expire every request, or refuse every call with arguments, so a mistaken one is caught before the server runs. A very large value, such as `keep_jobs_days: 3650`, keeps something almost for ever.
- **A test pins it:** `tls: disabled` loads as the word, a bare `off` loads as the word `off` and is refused as an unknown value, and `tls: false` is refused. A library update cannot quietly bring the YAML 1.1 rules back.

## Defaults

```yaml
defaults:
  timeout_s: 600                # optional; 600 when left out
  validator_timeout_s: 5        # optional; 5 when left out
```

| Setting | Built-in value | What it limits |
|---|---|---|
| `timeout_s` | 600 seconds | How long a command may run, when its `command.yaml` sets no `timeout_s` of its own |
| `validator_timeout_s` | 5 seconds | How long an argument validator may run before the request is denied |

- **`timeout_s`** applies to every command whose `command.yaml` does not set its own. A command that needs a different limit sets `timeout_s` itself, and its value wins. Ten minutes covers most commands, and a hung one is killed instead of lingering; a long command, such as an upgrade, says so in its own `command.yaml`.
- **`validator_timeout_s`** applies to every validator. A validator decides from the arguments and local data only, so it should finish in a fraction of a second; 5 seconds leaves room for a slow moment, and one that reaches it is broken. The engineer can raise it for the whole instance, up to 30 seconds; startup refuses a higher value with `validator_timeout_s must be at most 30`. The agent waits for the validator inside its `run_command` call, whose whole budget is 30 seconds, so a longer wait would run into the MCP client's own tool-call timeout. A validator that needs longer is doing work that belongs in the command itself. A validator also gets no more than what is left of that budget, so a limit near 30 seconds can see a request denied with `validator did not finish within run_command's 30-second budget` while the validator was still within its limit.

## Limits

```yaml
limits:
  active_jobs_per_token: 20     # optional; 20 when left out
  max_request_kb: 1024          # optional; 1024 when left out
  max_args_kb: 64               # optional; 64 when left out
  validator_stderr_kb: 4        # optional; 4 when left out, at most 10240
```

- **A token may have at most 20 active jobs at once,** or `active_jobs_per_token`. A job is active while it runs or waits for approval: a waiting job counts as if it were already approved, so it always has its place when a person approves it. Past that, `run_command` answers `decision: denied`, saying how many of the token's jobs are active, and the agent waits for one to end, then asks again with a new request key. An agent in a loop, or one that starts many jobs by mistake, then cannot fill the gate machine and the targets with connections and processes, and one client's jobs never take another's place.
- **A request larger than 1 MB is refused,** or `max_request_kb`, before it reaches the MCP SDK. Nothing oversized ever reaches the server's handlers. The size is checked after the token: a request without a valid token is refused as a bad token, its body never read, so only a client holding a valid token can make the layer read a body at all. With a valid token, the body is counted as it arrives, whether it declares its `Content-Length` or comes in chunks, and refused as soon as the count passes the limit. The refusal is logged as one line with the token's name and the size, never the body, and like every refusal of a call with a valid token, it has no cap.
- **A `run_command`'s `args` may be at most 64 KB,** or `max_args_kb`, counted as compact JSON. Larger `args` are refused with an error, such as `args: 210 KB, at most 64 KB`. That keeps every argument within reasonable bounds for the audit log, a validator's input and a target's command line. On every target the values travel in the command line, as described in [wrappers.md](wrappers.md#starting-a-command), which Linux caps at 128 KB for the whole line, quoting included, so a very large `args`, or a limit raised by an override, can still fail there: loudly, at the target, before anything runs. While the shell that parses the line starts, other users of the target can briefly see the values in `ps`.
- **A pack or a command may set a lower limit,** with `max_args_kb` in its `pack.yaml` or `command.yaml`, never a higher one: startup, `pack install` and `pack update` refuse a value above the instance's. The engineer may set any limit, higher too, up to `max_request_kb`, for a pack or a command with `command_overrides.max_args_kb`, as described in [commands.md](commands.md#local-overrides). A command's own value beats its pack's, which beats the instance's, and an override beats them all.
- **A validator's stderr is kept to its last 4 KB,** or `validator_stderr_kb`, at most 10240, which is 10 MB, as the denial reason the agent sees and the log records. Longer stderr starts with a marker saying how many bytes came before it, such as `[cut: 182,344 bytes before]`. The layer keeps only that much as it reads, so a validator that prints in a loop until its timeout costs neither memory nor log. The end of a Python traceback is where its cause usually is, so the last part is kept rather than the first. A larger setting sends that much to the agent too, in a single answer.
- **No `max_args_kb` is above `max_request_kb`.** A request larger than `max_request_kb` is refused before its `args` are read, so `args` could never reach a higher limit. Startup and `reload` refuse a `limits.max_args_kb`, or a `command_overrides.max_args_kb`, above `limits.max_request_kb`, naming both, such as `command_overrides.max_args_kb for infra.upgrade is 2048, above limits.max_request_kb 1024`, so the engineer raising a limit for a large command knows to raise `max_request_kb` too.

## Written by hand only

`config.yaml` is the engineer's file. No `shell-gate` command ever writes to it. What a command needs to save goes in a file of its own, next to `config.yaml`:

```
~/.config/shell-gate/
├── config.yaml      ← written by hand only
├── config.yaml.<YYYYMMDD-HHMMSS>.bak   ← written at startup and by shell-gate reload: one copy per configuration applied
├── known_hosts      ← written by shell-gate target add and jump add
├── tokens.yaml      ← written by shell-gate token create and revoke: names and hashes only
├── commands/        ← written by shell-gate pack, and by hand for a local pack: the packs and packs.lock
└── keys/            ← written by shell-gate target init and rotate-key, and jump init and rotate-key: one target-<name>_ed25519 per SSH target and one jump-<name>_ed25519 per jump host; and by shell-gate tls init: tls_cert.pem and tls_key.pem
```

- **Why:** a command that rewrites YAML loses the engineer's comments and layout, and can clash with an edit open in their editor.
- **`known_hosts`, `tokens.yaml` and `keys/` can be read only by their owner,** and startup refuses them otherwise, as it does `config.yaml`.
- **They always sit next to the configuration file in use.** With `--config <path>`, they sit next to that file, so two instances never share keys, host keys, tokens or packs.

## What it holds

| Section | Described in |
|---|---|
| `listen` | [topology.md](topology.md#network-rules) |
| `targets`, `jump_hosts`, `target_groups`, `default_target`, `default_group` | [targets.md](targets.md) |
| `approvals` | [approvals.md](approvals.md#in-the-configuration) |
| `defaults` | [Defaults](#defaults), below |
| `limits` | [Limits](#limits), below |
| `storage` | [Storage](#storage), below |
| `command_overrides`: `execution`, `targets` and `max_args_kb` | [commands.md](commands.md#local-overrides), [targets.md](targets.md#who-may-run-where-groups) and [Limits](#limits), below |

Startup checks every section, as listed in [failure-handling.md](failure-handling.md#at-startup-refuse-to-start).

## Storage

The job folders and the audit log live apart from the configuration, in `~/.local/state/shell-gate/`, a fixed path that never follows `XDG_STATE_HOME`:

```
~/.local/state/shell-gate/
├── audit.log
├── control.sock     ← for the commands that reach the running server, such as approve, jobs and cancel
└── jobs/
    └── j-0142/      request.json, output.jsonl, result.json
```

```yaml
storage:
  dir: ~/.local/state/shell-gate-staging    # required with any configuration file but the default
  keep_jobs_days: 30                        # optional; 30 when left out
```

- **Apart from `config.yaml`,** because settings and keys stay small and are edited and backed up by hand, while job output grows without limit.
- **A second instance must say where its storage goes.** A configuration file other than the default must set `storage.dir`, and startup refuses it otherwise, so two instances never write into one audit log by accident.
- **One server per folder.** A running server holds a lock on its storage folder, and a second server started on the same folder stops at once: `another shell-gate server is using ~/.local/state/shell-gate`.
- **Only its owner can read it,** like the configuration, because job output can hold anything a command printed.
- **A job's output has no size limit,** bounded only by its `timeout_s`. A runaway command can fill a disk, here or in a target's `job_dir`. That risk is accepted; keeping job output in check is on the [roadmap](../roadmap/job-output-growth.md).

### Cleaning up job folders

- **Finished job folders are kept for 30 days,** or `keep_jobs_days`. That is long enough to look back at last month's work, and short enough that a chatty command does not fill the disk.
- **The server cleans up by itself,** at startup and once a day, so nothing has to be scheduled.
- **Only finished jobs are removed.** A job that is running or waiting for approval is never touched, however old.
- **Every clean-up is written to the audit log,** with how many folders were removed.
- **The audit log keeps every job's record** after its folder is gone: who asked, what ran, where, and how it ended. Only the full output goes.

### The audit log is only ever appended to

- **The layer never touches the audit log except to add a new entry.** It never deletes, shortens, rewrites or rotates it. A layer that could trim its own log could be made to forget.
- **Rotation is left to the system's own tool,** such as `logrotate` on Linux or `newsyslog` on macOS. These docs do not cover setting one up.
- **Any rotation that renames the file works, with no setup.** The layer opens `audit.log`, appends the entry and closes it again for every event, so after a rename the next event starts a fresh `audit.log`, and no entry goes into a file that was just moved away.
- **A rotation that copies the file and then empties it,** such as `logrotate`'s `copytruncate`, can lose an entry written in between, and the docs warn against it.
- **"No log, no run" still holds:** if an entry cannot be written, the request is refused.
- **Entries reach the disk when the system writes them,** usually within seconds, with no `fsync`. Only an unclean crash of the whole gate machine, such as a kernel crash or a sudden power loss, in those seconds could lose the record of a request whose job had started, which is rare enough not to slow every job for.
- **Every `shell-gate` command that changes the instance is logged too,** with what changed: `pack install`, `update` and `remove`, with the pack's name, version, source, commit and hash; `token create` and `revoke`, with the token's name, never the token; `target add` and `jump add`, with the host key's fingerprint; `target init` and `rotate-key`, and `jump init` and `rotate-key`, with the new key's fingerprint; `tls init`, with the new certificate's fingerprint; and `reload`. A refused attempt, such as a pack that fails its checks, is logged too. Each line also names the person who ran the command through `sudo`, if any, from the `SUDO_USER` that `sudo` sets, as for a decision in [approvals.md](approvals.md#commands-on-the-gate-machine). The log then tells when a pack arrived, which tokens existed and which host keys were accepted.
- **Denied requests and refused calls made with a valid token are logged in full, with no limit,** so a person sees exactly what went wrong. An agent that keeps sending them grows the log quickly, and a full disk stops every job through "no log, no run". That risk is accepted; research into keeping the log's growth in check is on the [roadmap](../roadmap/audit-log-growth.md). Requests refused before a token is accepted are capped instead, as described in [topology.md](topology.md#who-may-connect-allow_from).

## Same paths on Linux and macOS

Both systems use `~/.config/shell-gate/` and `~/.local/state/shell-gate/`, rather than macOS's own `~/Library/Application Support/`.

- **One set of docs and commands:** every example, setup step and message is the same on both systems.
- **Command-line tools on macOS commonly do the same,** such as `gh`.
- **No space in any path,** which `Application Support` would force every hand-typed path, `ssh -i` line and script to quote.
- **The paths never follow `XDG_CONFIG_HOME` or `XDG_STATE_HOME`.** A shell's startup file can set them for every terminal, but a service never reads it, so a command in a terminal and the server run as a service would use two different instances without a word. An engineer who keeps the files elsewhere uses `--config`, and `storage.dir` in that file.
- **The home folder comes from the system's user records,** for the user the layer runs as, never from `HOME`. `sudo -u` may leave the person's own `HOME` in place, and a command run that way must still find the server user's `config.yaml` and `control.sock`, never a file of the person's. A `~` in a setting, such as `storage.dir`, is read the same way.
- **The layer works these paths out itself,** with no library for each system's places. A Windows port would choose its own.
