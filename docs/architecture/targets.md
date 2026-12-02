# Targets

A target is a machine a command runs on: a server reached over SSH, or the laptop itself. One instance can manage several targets. The engineer defines them, groups them and decides which commands may run where; the agent only picks a target by name.

## Defining targets

Targets live in the instance's local configuration, never in `commands/` and never in a pack. A pack comes from an author who cannot know your machines.

```yaml
targets:
  lxd-host:
    protocol: ssh
    description: The LXD host in the home lab.
    host: 192.168.1.20
    port: 22
    user: shellgate
  backup-box:
    protocol: ssh
    description: The backup server.
    host: 10.0.4.17
    port: 2222
    user: shellgate
    jump: bastion
  laptop:
    protocol: self
    description: This laptop, where the repositories are.
    run_as: shellgate-local

jump_hosts:
  bastion:
    host: 203.0.113.5
    user: shellgate

target_groups:
  lxd-hosts: [lxd-host]
  backups: [backup-box]
  repos: [laptop]

default_target: lxd-host
default_group: lxd-hosts

command_overrides:
  targets:
    packs:
      backup: backups
      git: repos
    commands:
      lxd.list-instances: lxd-hosts
```

They sit in the instance's configuration file, described in [configuration.md](configuration.md).

- **A target's name follows the same rules as a namespace:** a lowercase letter first, then lowercase letters, digits and hyphens.
- **`protocol` is `ssh` or `self`.** Other protocols can be added later without changing the interface.
- **The agent sees only a target's name and description,** never its host, user, key or anything else about how it is reached.
- **Unknown fields are refused,** like everywhere else.

## Who may run where: groups

- **Targets are allowed through groups only.** A group lists one or more targets, and every rule names a group, never a single target. A single machine is a group of one. Rules never mix groups and targets.
- **Nothing is allowed until the engineer allows it.** Without a `default_group` and without an override, a command may run nowhere, and `run_command` refuses it with that reason.
- **`default_group`** is where every command may run unless an override says otherwise.
- **`command_overrides.targets`** sets a different group for a whole pack, or for a single command. It sits beside `execution` in `command_overrides`, described in [commands.md](commands.md#local-overrides). A command's override beats its pack's, and the pack's beats `default_group`. An override replaces the group, it does not add to it.
- **There is no switch that allows everything.** Testing uses a test target in a test group, like any other machine, so a setting meant for testing can never be left on unnoticed.

## Choosing a target

- **`run_command` takes an optional `target`,** a target's name: `run_command(cmd="lxd.restart-instance", args={"instance": "web"}, target="lxd-host")`.
- **Leaving `target` out means `default_target`.** With no `default_target` set, a call without `target` is refused: `no target given and no default_target set`.
- **The target must be in the command's allowed group.** A known target outside it is refused, naming the targets that are allowed: `target 'backup-box' is not allowed for lxd.restart-instance; allowed: lxd-host`. That holds for `default_target` too: if it is not allowed for the command, the call is refused rather than sent somewhere else.
- **The agent asks per command.** `describe_command(cmds=[...])` returns the targets that command may run on, with their descriptions, worked out from its group. `list_commands()` marks a command that may run nowhere as `no-target`.
- **Packs never see targets.** A validator gets no target, and pack code never names one: a pack comes from an author who knows nothing about your machines.
- **Every approval request, job and audit log entry shows the target.**

## SSH targets

### A dedicated key for each target

- **The layer has its own key pair for each target,** separate from the laptop owner's own keys and never shared with anything else.
- **The key is always `keys/target-<target>_ed25519`,** next to the configuration file in use, as described in [configuration.md](configuration.md). A target's definition has no `key` field, so a target can never be pointed at the owner's personal key, and a mistyped path cannot pick the wrong one. An SSH target without its key stops startup: `no key for lxd-host; run shell-gate target init lxd-host`.
- **No passphrase,** because the layer runs unattended and an approval must never wait for someone to type one. File permissions protect the key instead: the server refuses to start if the key file can be read by anyone but its owner.
- **A copied key stays usable,** as with any SSH key in `~/.ssh`, so planned for the user documentation: keep `keys/` out of backups and out of anything that syncs `~/.config`, and turn on full-disk encryption.
- **Created and rotated by commands:** `shell-gate target init <name>` creates the key and prints the line to add on the server, and `shell-gate target rotate-key <name>` replaces it, switching over only once the new key works.

### How the layer runs SSH

The layer uses the system's OpenSSH client, reads no SSH configuration file, and sets every option that matters on the command line:

```
ssh -F none -i <key> -o IdentitiesOnly=yes
    -o UserKnownHostsFile=<instance known_hosts> -o GlobalKnownHostsFile=/dev/null
    -o StrictHostKeyChecking=yes -o UpdateHostKeys=no -o VerifyHostKeyDNS=no
    -o BatchMode=yes -o PermitLocalCommand=no
    -o ForwardAgent=no -o ForwardX11=no -o ClearAllForwardings=yes
    -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=3
    ...
```

| Option | Why |
|---|---|
| `-F none` | No configuration file plays a part, neither the owner's `~/.ssh/config` nor the system's `/etc/ssh/ssh_config`, so nothing outside the target's definition can add a key, a source of host keys or a command to run |
| `-i <key>` and `IdentitiesOnly=yes` | Only the layer's key is used, never the owner's personal keys or their agent |
| Its own `known_hosts`, `GlobalKnownHostsFile=/dev/null` and `StrictHostKeyChecking=yes` | Only the key pinned in the instance's own file is accepted: a changed key is refused, and a key in the system's `/etc/ssh/ssh_known_hosts` does not count |
| `UpdateHostKeys=no` and `VerifyHostKeyDNS=no` | The server can never add or swap a host key, and DNS never vouches for one |
| `BatchMode=yes` | SSH never stops to ask for a password or a yes |
| `PermitLocalCommand=no` | Nothing runs on the laptop as part of the connection |
| No forwarding | The connection carries the command and nothing else; in particular, the target never gets the owner's SSH agent |
| `ServerAlive*` | A dropped connection is noticed within about 45 seconds, and the layer reconnects to follow the job, as described in [A remote command runs detached](#a-remote-command-runs-detached) |

**`host`, `port` and `user` come from the target's definition.**

**No SSH configuration file is read,** neither to connect nor to look anything up. Every host the layer reaches has its details in `config.yaml`.

### Jump hosts

A target that is reached through another machine names it in `jump`, one of the instance's `jump_hosts`:

- **A jump host is defined in `jump_hosts`,** apart from the targets, with its own `host`, `port` and `user`. Its name follows the same rules as a target's.
- **A jump host is never a target.** It cannot be put in a group, never runs a command, and never appears in any answer to the agent, so the agent never learns how a target is reached.
- **The layer builds the jump connection itself,** with the jump host's own key, `keys/jump-<jump host>_ed25519`, its own pinned host key in the instance's `known_hosts`, `-F none` and every option above.
- **A jump host has commands of its own,** so nothing about it reads as a target: `shell-gate jump init <name>` creates its key and prints the line to add on it, `shell-gate jump add <name>` confirms its host key, and `shell-gate jump test <name>` checks the connection. `shell-gate target test` for a target behind a jump host goes through it, and so tests both. `shell-gate jump rotate-key <name>` replaces a jump host's key, switching over only once the new key works, as `target rotate-key` does.
- **The jump host's key may forward, and nothing more.** `restrict` also turns off the forwarding a jump needs, so `jump init` prints a line that turns it back on, still accepted only from the laptop's address:

  ```
  restrict,port-forwarding,from="192.168.1.10" ssh-ed25519 AAAA... shell-gate-mcp bastion
  ```

  Forwarding is not limited to the targets behind the jump host, so adding a target, or moving one, needs no change on the jump host. Only a copy of the key could use it for anything else, a risk accepted for every key, as described in [A dedicated key for each target](#a-dedicated-key-for-each-target).

### The server's host key is pinned

- **`shell-gate target add <name>` makes the first connection,** shows the server's host key fingerprint, and saves it in the instance's own `known_hosts` only after the person compares it with the one on the server and confirms. The host key is never written in `config.yaml`.
- **A changed host key is refused on every call,** before anything runs: `host key for lxd-host changed; run shell-gate target add lxd-host to confirm the new key`. This stops anyone who takes over the server's address from receiving commands.
- **The audit log records the host key fingerprint** with every job.

### A remote command runs detached

Without a terminal, which `restrict` forbids anyway, a command whose SSH connection drops gets no signal, but its output has nowhere to go, and its next write usually ends it. A laptop drops connections whenever it sleeps or changes network, so a remote command never depends on its connection:

- **Every remote command runs detached on the target,** on every SSH target, with no setting to turn it off, in a process group of its own, and writes its output, and finally its exit code, to files in a folder for its job on the target, `<job_dir>/<job id>/`, readable only by the target user. The layer follows those files over SSH, as described below.
- **`job_dir` is `~/.shell-gate/jobs/` by default,** in the target user's home. A target may set its own `job_dir`, such as for a user with no home folder it can write to: an absolute path, or one starting with `~/`, which is expanded on the target. Anything else stops startup. A folder whose parent the user cannot write to, such as under `/var/lib`, is created by the engineer beforehand. A `job_dir` may contain spaces, on Linux and macOS alike, so the wrapper quotes it, and every path under it, wherever it uses one, and the tests run a job in a `job_dir` with a space in its name.
- **Before using `job_dir`, the wrapper and `target test` check it:** it is a real folder, not a link, owned by the target user, readable only by that user, and the user can create files in it. Otherwise they refuse, so job output never lands in a folder another user prepared. `target test` creates the folder when it does not exist, and fails when it cannot.
- **Changing a target's `job_dir` while its jobs run loses them.** The layer looks for a job's files in the target's current `job_dir`, so a job started in the old one can no longer be followed or cleaned up there. The docs warn the engineer to change it only when the target has no running job.
- **A dropped connection does not touch the command.** The layer reconnects and carries on following the job from where it was.
- **The wrapper streams the output over the same connection.** After detaching the command, it stays connected and sends the `output` file's new lines as they are written, until the `exit` file appears and the file has been read to its end. The stream is framed, so the layer tells the output apart from the wrapper's own messages, such as the process group's id.
- **The layer keeps its place as a byte offset,** the number of bytes of `output` it has read, saved in the job's folder on the laptop, so a restarted server knows it too. After a drop or a restart, it opens a new connection and runs the wrapper in a mode that streams `output` from that offset onward.
- **Only one reader per job.** The streaming part of the wrapper writes its process id to `reader.pid` in the job's folder. A reader started after a drop stops the one named there before it starts, since an old reader on a dead connection would otherwise wait until its next write.
- **The exit code is read from its file,** never from `ssh`'s own exit code, so a command that exits with 255 is never mistaken for a dropped connection. The wrapper writes the file when the command exits by itself. A command stopped by the layer or by the timer gets its final state, `cancelled` or `timed_out`, from whoever stopped it, not from a file. If something else ends the command, such as the target's out-of-memory killer, a person or a reboot, and no `exit` file and no process of the job is left, the job ends as `lost`, saying how it ended is unknown.
- **The layer removes the job's folder on the target** as soon as it has read the job to its end, since every line is already in the job's `output.jsonl` on the laptop. A folder left behind, by a job that ended as `lost` or a removal that failed, is removed the next time the layer connects to that target, once no process of the job's group is left there, as `kill -0` on the group shows.
- **The wrapper travels in the command line.** It is fixed code that ships with the engine, so it always matches the engine's version. The layer sends it as the command itself, `<bash 5> -c '<wrapper>'`, with the `ARG_` variables before it, each quoted. Nothing is installed on the target. It shows in `ps` while it starts, which is harmless, since it holds no secret.
- **A script arrives on standard input, in the same connection.** A short wrapper saves it as `script.sh` in the job's folder and, only once the whole script has arrived, runs it detached with `bash` and its `ARG_` variables. The layer sends the script's length first, so a connection that drops while sending never runs half a script.
- **stdout and stderr go into one `output` file,** each line marked by a small tagger in the wrapper as from stdout or stderr, so `!` for stderr keeps working. Lines from the two streams keep about the order in which they were written, as they always have over SSH, where the two travel apart and stdout is buffered; the order within each stream is exact.
- **`bash` alone detaches the command,** the same on Linux and macOS: the wrapper turns on job control, `set -m`, which gives a background command its own process group, starts the command in the background with stdin from `/dev/null` and its output into the job's file, and lets it go with `disown`. Without a terminal there is no hang-up signal to guard against, so no new session is needed.
- **After a drop, the layer tries to reconnect every 30 seconds** until the job's `timeout_s` passes. The job stays `running` meanwhile, and `wait_job` says `reconnecting: true`. If the target still can't be reached when `timeout_s` passes, the job ends as `timed_out` with `kill_confirmed: false`, saying the wrapper on the target stops it.
- **The wrapper on the target keeps `timeout_s` too.** It starts a timer beside the command and, when `timeout_s` passes, records in the job's folder that it timed out, and then stops the command's process group itself, `TERM` then `KILL` after 10 seconds. The time limit then holds whether or not the laptop can reach the target. The layer still stops the command over a second connection when it can.
- **A restarted server picks running jobs up again.** At its next start, it reconnects to each running job's target and reads on from where it stopped, under the same rules as after a dropped connection, as described in [mcp-interface.md](mcp-interface.md#why-jobs-and-not-one-call).

### Stopping a remote command

Closing an SSH connection does not stop the command at the other end, and a detached command never depends on its connection anyway. So the layer stops a remote command itself:

- **Every remote command starts in a process group of its own,** through `bash`, and the first thing it sends back is that group's id. The layer keeps it in the job folder; it is never shown as output.
- **On `cancel_job` or `timeout_s`,** the layer first records in the job's folder on the laptop that it is stopping the job, and why, so that a crash or restart right after cannot turn a stopped job into a `lost` one. It then opens a second connection, with the same key and options, and sends `TERM` to the whole group, then `KILL` 10 seconds later if anything is still running.
- **The job's state says whether the kill was confirmed.** `cancelled` and `timed_out` carry `kill_confirmed`, false with the reason when the second connection fails or the group does not end, so the agent knows the command may still be running.
- **On a `self` target,** the layer stops the group directly, as the `run_as` user.

### The user on the server

- **A dedicated user,** such as `shellgate`: never `root`, and never the owner's own account. Its password is locked, so the layer's key is its only way in. The docs give the setup steps to run on the server.
- **Its login shell is POSIX-compatible,** such as `sh`, `dash`, `bash` or `zsh`. SSH hands the whole command string to the user's login shell, which parses it before anything runs, and the layer quotes every value with `shlex.quote`, which is right for such shells only. A login shell such as `fish` or `csh` would read the quoting differently, and one such as `nologin` or `false` runs nothing at all. The setup steps create the user with `bash`, and `target test` checks how the shell actually reads a quoted string. Its version does not matter: it only parses the command line once, so macOS's `/bin/bash` 3.2 is fine as a login shell, while the wrapper and scripts still run with `bash` 5.
- **Its key is limited in `authorized_keys`, with nothing installed on the server:**

  ```
  restrict,from="192.168.1.10" ssh-ed25519 AAAA... shell-gate-mcp lxd-host
  ```

  `restrict` turns off forwarding, a terminal and `~/.ssh/rc`. `from=` accepts the key only from the laptop's address, so a stolen key is useless anywhere else.

### When the user needs broad rights

The commands a pack runs may need rights on the server that are close to root. When they do, the real boundary is the whitelist in `commands/`, not the server's permissions, and the docs say so plainly. How to narrow those rights for a particular kind of server belongs with the packs for it, not with the engine.

Two ways of narrowing them in the engine were rejected: `sudo` rules for specific commands, because a script runs through `bash` and `sudo` cannot limit what a script does, and a forced command in `authorized_keys`, because it means installing a program on the server and repeating the layer's checks there.

## The laptop as a target: `self`

Some work belongs on the laptop itself, on files and tools that live there and that the agent's VM cannot reach.

- **`self` is a target the engineer defines,** like any other. It is never a fallback.
- **`run_as` is required, and names a real user.** There is no default, so nobody gets the weaker setup without choosing it.
  - **The user the layer runs as:** commands run directly. Nothing extra to set up, but a command with a pattern that is too loose can reach everything the layer can: its keys, `config.yaml` and the channel tokens, `commands/` and the audit log, and `shell-gate approve` for its own job. It is allowed, for a quick setup, and never quietly: the docs say plainly what such a target can reach, and startup says it again on the console and in the audit log for every such target.
  - **Another user,** such as `shellgate-local`: commands run through `sudo -u <user>`. That user can reach the files its commands work on, through a shared group, but not the layer's files, so a mistake in a command cannot touch the gate itself. The docs give a setup script for the user, the group and the `sudo` rule, one for each system:

    | Step | Linux | macOS |
    |---|---|---|
    | The user | `useradd`, which leaves the new account's password locked, as the script keeps it | `dscl`, as a hidden account: not on the login screen, and with a disabled password, `Password '*'`, which no typed password can match, never an empty one, so nobody can log in as it |
    | The shared group | `groupadd` and `usermod` | `dseditgroup` |
    | The `sudo` rule | `/etc/sudoers.d/shell-gate` | The same file; macOS reads `/etc/sudoers.d` too |

    On macOS, `sysadminctl -addUser` is not used: it makes a normal login user, shown on the login screen and in System Settings. On both systems the user gets a home folder, because commands start there. The tools the commands use may need their own setup for that user, which belongs with the packs.
- **At startup,** the server checks that the `run_as` user exists and, for another user, that `sudo -n -u <user> true` works.
- **A guide to isolating laptop commands,** planned for the user documentation, apart from these architecture docs. It is optional, and the layer checks nothing it describes. It covers:
  - why a separate `run_as` user keeps a command's mistake away from the gate itself;
  - directory permissions that keep the layer's files out of that user's reach;
  - shared directories outside any home folder, such as `/srv/shell-gate/`, owned by the shared group, for the files commands work on;
  - access control lists as an option, with `setfacl` on Linux and `chmod +a` on macOS, where group permissions are not fine enough.
- **Commands run in the `run_as` user's home folder.** A command that needs another folder takes it as an argument.
- **No shell in between.** An `exec` command runs directly from its list of arguments, so the SSH single-string trap does not apply. A script runs with `bash`, with its arguments as `ARG_` environment variables, as over SSH.
- **The layer sets the whole environment.** `sudo` clears the environment by default, so the layer passes it through `env -i` itself: the `ARG_` variables, the `run_as` user's `HOME`, and a fixed `PATH` of the system's standard folders, with Homebrew's first on macOS. The same applies when `run_as` is the layer's own user, so a command never inherits the layer's own environment, and behaves the same whichever user it runs as.
- **`bash` 5 or newer, on both systems.** Pack authors then write for one `bash`, whatever the laptop. Every current Linux distribution ships it. macOS ships `bash` 3.2, so on a Mac the engineer installs a newer one once with `brew install bash`, and the layer uses `/opt/homebrew/bin/bash`, or `/usr/local/bin/bash` on an Intel Mac, never the system's `/bin/bash`. The layer always calls `bash` by its full path, never through `PATH`.
  - **Both versions live side by side.** Homebrew's `bash` installs in its own folder. macOS protects `/bin/bash`, so it stays 3.2, and the system's own scripts, which call `/bin/bash`, keep using it. The login shell does not change either. The one visible difference is for the person's own scripts that start with `#!/usr/bin/env bash`: when Homebrew's folder comes first in `PATH`, they run with the newer `bash`.

## Setting up a target

```
shell-gate target init lxd-host     # SSH: creates the key and prints the authorized_keys line
                                    # on the server: create the user and add that line
shell-gate target add lxd-host      # SSH: first connection, confirm the host key fingerprint
shell-gate target test lxd-host     # checks the target end to end
```

### Testing a target

`shell-gate target test <name>` checks a target the way a job would use it, without running anything from a pack.

- **For an SSH target,** it connects exactly as the layer does for a job, with the target's key, its pinned `known_hosts` and every forced option. It then runs the two kinds of command the layer uses: `true` the way an `exec` command runs, and a one-line script, `exit 0`, the way a script runs, saved on the target and run detached. The second proves `bash` 5 or newer is there, called by its full path, as on a `self` target: Homebrew's on a Mac, never `/bin/bash`. It also sends a quoted test string and checks that the login shell passes it on exactly, which a shell other than a POSIX one, such as `fish` or `csh`, would not. Last, it starts a `sleep` in a process group of its own and stops it over a second connection, the way `cancel_job` does.
- **For a `self` target,** it runs the same two as the `run_as` user, which, for another user, proves the `sudo -n -u <user>` rule works.
- **Every failure is named in plain words,** with SSH's own message next to it:

  | What failed | What it says |
  |---|---|
  | No connection | The target cannot be reached at that address and port |
  | Host key does not match | The server's key changed; confirm it with `shell-gate target add` |
  | Key refused | The `authorized_keys` line is missing for that user, or `from=` does not match the laptop's address |
  | `bash` not found, or older than 5 | Scripts cannot run on this target; it names the version and path found, and how to install a newer one |
  | `sudo` refused | The `sudo` rule for the `run_as` user is missing or asks for a password |
  | Login shell not POSIX | The login shell did not read a quoted test string exactly as the layer expects; it names the shell it found |
  | `job_dir` unusable | The folder could not be created, is a link, belongs to another user, can be read by others, or no file can be created in it |

- **It does not check a pack's tools,** such as whether `lxc` is installed on the target. That belongs to the pack.
- **It is run by a person, so it makes no job,** but every test is written to the audit log with its result.
- **Startup runs the same check** for every SSH target, reports each result, and starts even when a target cannot be reached, as described in [failure-handling.md](failure-handling.md#reaching-the-targets).
