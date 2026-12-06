# Commands

A command is a folder in `commands/`, which sits next to the configuration file in use, `~/.config/shell-gate/commands/` by default, as described in [configuration.md](configuration.md#written-by-hand-only). The server's code never lists commands: it reads them from disk, so a new or changed command needs no code change and no restart. Commands arrive in packs, installed and updated with `shell-gate pack`, as described in [Installing a pack](#installing-a-pack); only a local pack is edited in place, and an edit to it is checked when its command is next called, and in full at the next start.

A command can run anything the user it runs as can run on its target: a server reached over SSH, or the gate machine itself, as described in [targets.md](targets.md). The examples here use `lxc` only as examples: real command packs live in their own repositories, not in this one.

## Names and layout

A command's name is a dotted path, such as `lxd.restart-instance` or `lxd.snapshots.create`:

- **The first part is the namespace:** the command pack the command belongs to, such as `lxd`.
- **Every part in between is a group:** a folder that organises commands inside the namespace.
- **The last part is the command itself.**
- **The name maps one-to-one to folders:** `lxd.snapshots.create` lives in `commands/lxd/snapshots/create/`.

```
commands/
└── lxd/                          ← namespace
    ├── pack.yaml                 ← the command pack's metadata
    ├── _helpers/                 ← shared Python code for this namespace's validators, never a command
    ├── list-instances/
    │   └── command.yaml          ← lxd.list-instances
    ├── restart-instance/
    │   ├── command.yaml          ← lxd.restart-instance
    │   └── validate_args.py
    ├── apt-upgrade/
    │   ├── command.yaml          ← lxd.apt-upgrade
    │   ├── run.sh
    │   └── validate_args.py
    └── snapshots/                ← group
        └── create/
            └── command.yaml      ← lxd.snapshots.create
```

### Name rules

- **Every command has a namespace,** so a name has at least one dot. `restart-instance` on its own is refused.
- **A dot is never the first or the last character.**
- **No two dots in a row:** `..` is refused.
- **No dot as the second character when the first is `_`:** `_.` is refused.
- **Every part starts with a lowercase letter** and contains only lowercase letters, digits and hyphens. A command name therefore never starts with `_`.

Together these make the pattern `^[a-z][a-z0-9-]*(\.[a-z][a-z0-9-]*)+$`. A name that matches it also meets the three dot rules, but the loader checks each rule on its own anyway, so a bad name fails with the exact rule it broke.

### Folder rules

- **A folder is either a command or a group, never both.** A command folder holds a `command.yaml`; a group folder holds only other folders. A folder with both is refused at startup.
- **A namespace folder holds its `pack.yaml`,** its `_helpers/` if it has one, and folders. No other files.
- **The only folder starting with `_` is `_helpers/`.** It is never a command, group or namespace, it is skipped when listing commands, and the name rules make it impossible to run. Any other folder starting with `_`, such as `_tests/`, is refused at startup and by `shell-gate pack install` and `pack update`: tests and anything else that does not run stay in the pack's repository, as described in [A pack's repository](#a-packs-repository).
- **Only folders and regular files.** A symbolic link, a device, a socket or a pipe anywhere in `commands/`, or a file with more than one hard link, is refused at startup and by `shell-gate pack install` and `pack update`. A pack's script or validator can then never be a key or any other file outside the pack, sent to a target or hashed as something it is not.
- **No compiled Python.** A `__pycache__/` folder or a `.pyc` file anywhere in `commands/`, `_helpers/` included, is refused at startup and by `shell-gate pack install` and `pack update`. Python would load one in place of its source, so a pack could run code that no review shows. Validators run with `python -B`, so the layer never writes one, as described in [validation.md](validation.md#the-contract).
- **`_helpers/` lives only at the root of a namespace,** such as `commands/lxd/_helpers/`. A `_helpers/` anywhere else is refused at startup. See [validation.md](validation.md).

## Command packs

Every namespace is a command pack: a self-contained folder that can be shared and installed as a whole. Copying `commands/lxd/` to another gate machine brings every `lxd.*` command, its scripts, validators and helpers. The pack is recognized there only once `packs.lock` has its entry, as described in [Installing a pack](#installing-a-pack); until then its commands are refused.

### `pack.yaml`

```yaml
name: lxd
version: 0.1.0
description: Manage LXD instances and snapshots.
authors: [Shadi Naif]
license: Apache-2.0
homepage: https://github.com/example/lxd-pack
```

| Field | Rule |
|---|---|
| `name` | Required. Must equal the namespace folder's name. |
| `version` | Required. A semantic version, such as `0.1.0`. |
| `description` | Required. What the pack is for, in one line of at most 120 characters, as `list_packs()` shows it. |
| `authors` | Required. A list of names. |
| `license` | Required. An SPDX license identifier, such as `Apache-2.0`. |
| `homepage` | Optional. Where the pack comes from. |
| `max_args_kb` | Optional. A lower limit on the size of its commands' `args`, a whole number of at least 1, at most the instance's `limits.max_args_kb`, as described in [configuration.md](configuration.md#limits). |
| `validator_env` | Optional. The names of the variables from the server's own environment that this pack's validators get, such as `[LXD_PROTECTED]`, as described in [validation.md](validation.md#what-a-validator-gets). Each name matches `^[A-Z][A-Z0-9_]*$` and is listed once; `HOME`, `PATH`, `LAYER_COMMAND` and any name starting with `PYTHON` are refused, since the layer sets those itself. Only names are listed, never values. |

Any other field is refused, and so is a namespace without a `pack.yaml`.

### A pack's repository

A pack's tests, CI, README, license and anything else that does not run are its repository's concern. Only the pack folder is ever installed.

```
packs/                      the repository
├── pack-catalog.yaml       required: lists the packs in this repository
├── lxd/                    a pack: the only thing installed from here as lxd
│   ├── pack.yaml
│   ├── _helpers/
│   └── restart-instance/
├── backup/                 another pack
│   └── ...
├── tests/                  the repository's own: never installed
├── .github/
├── README.md
└── LICENSE
```

```yaml
# pack-catalog.yaml
packs: [lxd, backup]
```

- **Every pack sits in a folder named after it, at the repository's root,** holding its `pack.yaml`, its `_helpers/` and its command folders, under the folder rules above. A repository may hold one pack or several.
- **`pack-catalog.yaml` is required at the root,** with one key, `packs`: a non-empty list of pack names, each a valid namespace name, listed once, with its folder at the root. Any other key, or a repository without the file, is refused.
- **Only `pack install` and `pack update` read it.** It is never copied into `commands/`, and the pack's hash does not cover it.

### Installing a pack

Packs are installed, updated and removed with `shell-gate pack ...`, run by a person on the gate machine. **The agent never gets a tool for this:** no MCP tool can install, update or remove a pack.

**Sources.** A pack comes from a git repository at a fixed version, or from a local path to a repository, always named with `#<pack name>`:

```
shell-gate pack install https://github.com/example/packs@v0.1.0#lxd
shell-gate pack install git@github.com:acme/docker-pack.git@3f2a9c1e5b7d8a0c4e6f1a2b3c4d5e6f7a8b9c0d#docker
shell-gate pack install ./my-packs#backup
```

- **Only a tag or a commit.** A branch name is refused, because a branch moves and the same install would give different code on different days: `'main' is a branch; use a tag or a commit`.
- **A tag is resolved to its commit,** and the commit is what gets recorded.
- **A commit is given by its full 40-character id.** A shortened one is refused, `3f2a9c1e is a shortened commit id; give all 40 characters`, since git can fetch a single commit only by its full id.
- **`#<pack name>` is required,** even for a repository of one pack, and must be listed in its `pack-catalog.yaml`: `#lxd is not in pack-catalog.yaml, which lists docker`, or `name a pack with #<name>: this repository holds lxd and backup`. Only the folder of that name is installed.
- **A local path is the repository's root,** and its pack folder is copied into `commands/` as it is on disk, with no git, and marked as local. A relative path, such as `./my-packs`, is turned into the full path before it is recorded, such as `/home/you/my-packs`, so `pack update` finds the same repository from any folder.
- **`pack update` uses the source recorded in `packs.lock`,** `#<pack name>` included, and refuses a new version whose `pack-catalog.yaml` no longer lists the pack.
- **Git runs with its risky features forced off,** whatever the person's own git configuration says, as the layer sets every SSH option that matters itself: only HTTPS and SSH URLs; no submodules; no Git LFS or other filters; no hooks; and only the one commit, fetched shallow, never the whole history. Some git servers refuse to fetch a commit by its id unless it is the tip of a branch or tag; when one does, the layer falls back to fetching the repository's branches and tags, checks that the commit is among them, and checks it out, saying so in its output and in the audit log, with every other setting above still in force. Each is set with `-c` on git's command line, so the rest of the person's configuration, such as their credentials for a private repository, still applies. A pack that needs a submodule or an LFS file arrives without it, and the checks before the review fail on what is missing.

**The lock file.** `commands/packs.lock` records every installed pack:

```yaml
lxd:
  source: https://github.com/example/packs#lxd
  ref: v0.1.0
  commit: 9b1c4e7f...
  version: 0.1.0
  hash: sha256:51d0...
backup:
  source: local:/home/you/my-packs#backup
  version: 0.2.0
  local: true
```

- Every pack in `commands/` has an entry, and every entry has a pack.
- A pack installed from git must match its `hash`, or the server refuses to start. That catches any edit made to an installed pack by hand.
- A local pack is marked `local: true` and has no hash to match, so its author can work on it in place without locking it again after every edit.
- The root of `commands/` holds only namespace folders and `packs.lock`.

**Reviewing.** Installing and updating both show what is about to arrive before anything changes, and wait for a yes:

```
lxd 0.1.0 -> 0.2.0
  + new command    lxd.snapshots.restore   execution: manual
  ~ now automatic  lxd.restart-instance    manual -> auto    (!)
  ~ overridden     lxd.snapshots.create    pack: auto -> manual, your override keeps auto
  ~ script changed lxd.apt-upgrade/run.sh
  ~ validator      lxd.restart-instance/validate_args.py
  + validator_env  LXD_PROTECTED                     (!)
Show full diff? [Y/n]
Install lxd 0.2.0? [y/N]
```

- The new version is fetched into a staging folder first. Nothing in `commands/` changes until the person says yes.
- **Every startup check runs before the review,** except the two parts only starting a server needs, on `commands/` as it would be with the staged pack in place, together with the configuration, as listed in [failure-handling.md](failure-handling.md#at-startup-refuse-to-start). Any problem is listed, and nothing is installed, so a pack that installs is always one the server can start with.
- **The summary and the diff show a pack's files escaped:** control characters, escape sequences and invisible or direction-changing characters appear as escapes such as `\x1b` and `\u202e`, so no line of a pack can hide itself, or another line, in the very review where its author is trusted. Ordinary text, letters that are not ASCII included, is shown as it is.
- The summary lists what matters for safety: new and removed commands, execution changes (a command that becomes `auto` is marked), every local override that now changes what the pack's author chose, and changed scripts, validators and helpers. The full diff follows.
- **Every review says what the pack can reach:** its scripts run on its commands' targets, and its validators and helpers run on the gate machine with the layer's own rights, with every variable its `validator_env` asks for from the server's environment. An update marks a variable it adds to `validator_env`, as it marks a command that becomes `auto`.
- **A first install is reviewed too.** It has no earlier version to compare with, so it lists every command with its execution, marking the `auto` ones because they run without a human, and every file can be shown in full before the yes.
- On a yes, the staged folder replaces the old one in a single step, and the lock file is updated. A running server never sees half a pack.

**Same name.** Installing a pack whose name is already taken is refused, and the refusal names the installed pack that holds the name. An installed pack is never overwritten by a different one. A pack is never installed under another name: having both means forking one pack and changing its name.

**Removing and listing.**

- **`shell-gate pack remove <name>`** lists every command that will no longer exist and waits for a yes. It then removes the pack's folder and its lock entry in one step, so the two never disagree. Deleting a pack folder by hand leaves its lock entry behind, and the server refuses to start.
- **A pack that a local override still names cannot be removed.** The override would name something that no longer exists, and the server would refuse to start. `pack remove` refuses first and names every override to delete:

  ```
  Cannot remove lxd: local overrides still name it.
    lxd.apt-upgrade         disabled
    lxd.restart-instance    manual
  Delete these overrides from the local configuration, then run pack remove again.
  ```
- **`shell-gate pack list`** changes nothing. It shows each installed pack's name, version and source, with its tag or `local`, and whether its files still match the hash in `packs.lock`, so a hand edit shows up before the server refuses to start.

Installing a pack means trusting its author with the whole gate. Its scripts run with the full rights of the user they run as, on every target its commands may use. Its validators and helpers run on the gate machine as the layer's own user, so they can read every target's key, `config.yaml` with the channel tokens, and the job folders, and could change the audit log. The review step is where that trust is given, one version at a time, and it says so before every yes.

## Local overrides

The engineer can change how a pack's commands run on this gate machine without editing the pack's files, through `command_overrides` in the instance's configuration file. `command_overrides` holds one sub-section per kind of override: `execution`, below, `targets`, described in [targets.md](targets.md#who-may-run-where-groups), and `max_args_kb`, which sets the size limit on `args` for a pack or a command, higher or lower than the pack's own, never above `limits.max_request_kb`, as described in [configuration.md](configuration.md#limits).

```yaml
command_overrides:
  execution:
    packs:
      backup: manual                    # every command in backup waits for a person
    commands:
      backup.list-snapshots: auto       # except this one
      lxd.restart-instance: manual
      lxd.apt-upgrade: disabled
```

- **Three values:** `manual` waits for a person to approve it, `auto` runs as soon as the agent asks, and `disabled` never runs.
- **An override replaces, in both directions.** A command's entry beats its pack's, and the pack's beats the `execution` in each `command.yaml`, the same order as in `targets`. The engineer can switch a `manual` command to `auto` as well as the other way round: it is their gate machine, and the configuration file lives where the agent can never write.
- **`disabled` exists only as an override.** A pack never ships a disabled command: a command that must never run simply does not exist.
- **Every override is visible to the person, not to the agent.** `list_commands()` and `describe_command()` show only the effective execution: the agent waits on `pending` whoever chose `manual`, so knowing about an override would change nothing it does. The audit log records on every request whether an override set the execution, and `pack update` lists every override that changes what the new version's author chose.
- **A disabled command stays in `list_commands()`,** marked as disabled by local configuration, and `run_command` refuses it with that reason rather than saying it does not exist.

Every sub-section follows the same order: a command's entry beats its pack's, and the pack's beats the default.

The local configuration is the instance's configuration file, described in [configuration.md](configuration.md).

## `command.yaml`

```yaml
description: Restart an LXD instance.
execution: auto
timeout_s: 120
args:
  type: object
  additionalProperties: false
  required: [instance]
  properties:
    instance:
      type: string
      pattern: '^[a-z][a-z0-9-]{0,62}$'
      description: Instance name, as shown by lxd.list-instances.
exec: [lxc, restart, '{instance}']
validate: validate_args.py
```

| Field | Rule |
|---|---|
| `description` | Required. What the agent sees in `list_commands()`, in one line of at most 120 characters. Longer guidance goes in the arguments' descriptions. |
| `execution` | Required. `auto` runs as soon as the agent asks; `manual` waits for a person to approve it. The engineer can change it locally, as described in [Local overrides](#local-overrides). |
| `timeout_s` | Optional, a whole number of at least 1. After this many seconds of running the job is killed and ends as `timed_out`. Time spent waiting for approval does not count. When it is left out, the instance's default applies, as described in [configuration.md](configuration.md#defaults). |
| `args` | Required. A JSON Schema for the arguments, with `additionalProperties: false` at every level. The loader refuses a schema that lacks it anywhere, and one that uses `patternProperties`, which would accept keys the schema never lists. Every `pattern` is matched with RE2, never Python's `re`: it runs inside the server on text the agent chooses, and RE2 never backtracks, so no pattern can stall the server. A pattern RE2 cannot compile, such as one with a lookaround or a back-reference, is refused. RE2 reads `\d` and `\w` as ASCII, as JSON Schema's JavaScript patterns do. Every argument's name matches `^[a-z][a-z0-9_]*$`, so it always makes a valid `ARG_` variable. |
| `exec` | A single command, as a list. Exactly one of `exec` and `script` is required. |
| `script` | The file name of a script, for multi-step commands. Exactly one of `exec` and `script` is required. |
| `validate` | Optional. The file name of the command's argument validator, described in [validation.md](validation.md). |
| `max_args_kb` | Optional. A lower limit on the size of the command's `args`, beating its pack's, a whole number of at least 1, at most the instance's `limits.max_args_kb`, as described in [configuration.md](configuration.md#limits). |

The example sets `timeout_s` because restarting an instance should never take the default's time; a command that is fine with the default leaves it out.

A pack has no way to ship a command that never runs: a command that must never run simply does not exist.

### The files a command uses

- **`command.yaml` names every file the command uses:** its script in `script`, its validator in `validate`. Nothing is found by a fixed file name, so `command.yaml` alone tells what a command runs and what checks it.
- **The names are free,** such as `script: upgrade.sh` or `validate: check_instance.py`. Each must be a plain file name inside the command's own folder; a path such as `../other/run.sh` is refused.
- **A named file that does not exist stops startup:** `validate_args.py named in command.yaml does not exist`. A missing validator can never leave a command running unchecked.
- **A command folder holds only `command.yaml` and the files it names.** Any other file stops startup, so a stray or misspelled file, such as a validator copied into the wrong folder, cannot sit there unnoticed.

## `exec`: one command

`exec` lists the command and its arguments as separate elements. A placeholder such as `'{instance}'` is replaced by the validated argument of that name.

- **A placeholder fills a whole element, never part of one.** `'{instance}'` is allowed, `'{instance}.backup'` is not. Anything more complex goes in a script.
- **Every placeholder must name a required argument that the schema defines,** and one whose type is a string, an integer or a boolean. The loader checks this. An array or an object can reach a script only.
- **A value fills its element as text:** a string as it is, an integer in decimal, a boolean as `true` or `false`.

### The command-line trap

This applies to every target. A command reaches its wrapper as one command line, which a shell parses once: over SSH, because SSH joins its arguments into one string for the target user's login shell, and on a `self` target, because its wrapper is started the same way, as described in [wrappers.md](wrappers.md#starting-a-command). An argument such as `web; rm -rf /` would become two commands. Two guards stop this:

1. **Strict patterns in the schemas,** so dangerous characters never pass validation.
2. **Every element is quoted with `shlex.quote`** before it goes into the command line, in case a pattern is ever too loose.

Quoting stops a value from becoming a second *shell* command, but not from becoming an *option* of the program it is given to. A value starting with `-`, such as `--force`, `-delete` or `--rsh=…`, reaches the program as an option, in an `exec` slot or a script's `ARG_` variable alike. The engine does not refuse it: keeping it out is the pack's job, through its schema patterns or its validator. A pack is trusted as a whole, or not installed.

## Scripts: several steps

A script is for commands that need more than one `lxc` call, or a bit of logic:

```bash
set -euo pipefail

lxc snapshot "$ARG_INSTANCE" "pre-upgrade-$(date +%Y%m%d-%H%M)"
lxc exec "$ARG_INSTANCE" -- apt-get update
lxc exec "$ARG_INSTANCE" -- apt-get -y upgrade
```

**How it runs.** Nothing of shell-gate's is installed on the target. The layer reads the script on the gate machine and sends it to the target's wrapper on standard input, with its arguments in the command line. The wrapper saves it in the job's folder and, once all of it has arrived, runs it detached with `bash`, as described in [wrappers.md](wrappers.md#starting-a-command). Over SSH:

```
ssh <target> "ARG_INSTANCE='web' <bash 5> -c '<wrapper>'" < commands/lxd/apt-upgrade/run.sh
```

`<bash 5>` is the first `bash` 5 or newer that the layer's fixed list finds on the target, as described in [wrappers.md](wrappers.md#starting-a-command).

On a `self` target, the same command line and script go to the `self` wrapper, run as the target's `run_as` user, as described in [wrappers.md](wrappers.md#the-self-wrapper). On every target, the command gets the same clean environment: `HOME`, the fixed `PATH` and its `ARG_` variables, as described in [wrappers.md](wrappers.md#starting-a-command), so a script calls a tool outside the fixed `PATH` by its full path.

**Rules:**

- **Arguments arrive as named environment variables:** `ARG_` plus the argument's name in uppercase, so `{"instance": "web"}` becomes `ARG_INSTANCE`. The prefix stops an argument from overwriting variables like `PATH`. Values are quoted with `shlex.quote` before they go into the command line.
- **Every value arrives as text:** a string as it is, an integer in decimal, a boolean as `true` or `false`, and an array or an object as compact JSON, for the script to read with `jq`. An argument the agent left out has no variable at all, so `set -u` stops a script that uses it without checking.
- **Inside the script, every variable is double-quoted:** `"$ARG_INSTANCE"`, never `$ARG_INSTANCE`.
- **Every script starts with `set -euo pipefail`,** so the first failed step stops it. Without it, a failed snapshot would still go on to the upgrade.
- **The script's output streams into the job's output, and its exit code becomes the job's exit code.**
- **Nothing a script starts outlives it.** When the script exits, whatever it left running in the background is stopped, `TERM` then `KILL` after 10 seconds, before the job ends. Something meant to keep running, such as a service, is started through the system's own service manager, such as `systemctl start`.
- **Scripts always run with `bash`.** Other interpreters are on the [roadmap](../roadmap/other-interpreters.md).
- **The script is named in `command.yaml`,** as a plain file name inside the command's own folder, as described in [The files a command uses](#the-files-a-command-uses).

**Trust.** A script runs with the SSH user's full rights on its target, so scripts are trusted code: written and reviewed by a human, living on the gate machine where the agent cannot edit them. The agent only chooses which command to run and supplies its arguments, and those are validated first.

## What a command prints

Everything a command prints reaches the agent through answers of at most 32 KB, with lines over 4 KB cut, as described in [mcp-interface.md](mcp-interface.md#how-much-one-answer-holds). A command's author shapes its output for that:

- **One record per line,** such as `lxc list --format csv`, or a `jq` step in a script, rather than one JSON document on a single line. A line close to 32 KB or longer may never be read whole through the gate, since an answer holds at most 32 KB, JSON and escapes included.
- **Only what the agent needs.** Every line the agent reads stays in its context, so a quieter command, such as `apt-get -q`, costs it less on every later turn.
