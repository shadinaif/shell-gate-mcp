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
    ssh_config_host: backup
  laptop:
    protocol: self
    description: This laptop, where the repositories are.
    run_as: shellgate-local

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
- **The key is always `keys/<target>_ed25519`,** next to the configuration file in use, as described in [configuration.md](configuration.md). A target's definition has no `key` field, so a target can never be pointed at the owner's personal key, and a mistyped path cannot pick the wrong one. An SSH target without its key stops startup: `no key for lxd-host; run shell-gate target init lxd-host`.
- **No passphrase,** because the layer runs unattended and an approval must never wait for someone to type one. File permissions protect the key instead: the server refuses to start if the key file can be read by anyone but its owner.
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
| `ServerAlive*` | A dropped connection is noticed within about 45 seconds and the job becomes `lost` |

**`host`, `port` and `user` come from the target's definition.**

**With `ssh_config_host`,** the engineer reuses a host from the owner's `~/.ssh/config` for that one target. The layer reads only its `HostName`, `Port`, `User` and `ProxyJump`, as printed by `ssh -G`, and passes those on the command line, still with `-F none`. Nothing else in that file applies: an `IdentityFile` would bring back the owner's personal keys, and a `ProxyCommand`, `LocalCommand` or `KnownHostsCommand` would run a command on the laptop or accept a host key nobody confirmed.

- **A jump host is reached the same way as the target:** through a connection the layer builds itself, with the target's key, the instance's pinned `known_hosts` and every option above. Its host key is confirmed with `shell-gate target add` like the target's, and its `authorized_keys` must accept the target's key.
- **The values taken are recorded with every job.** The file can change at any time for unrelated reasons, so a change shows up in the log.

### The server's host key is pinned

- **`shell-gate target add <name>` makes the first connection,** shows the server's host key fingerprint, and saves it in the instance's own `known_hosts` only after the person compares it with the one on the server and confirms. The host key is never written in `config.yaml`.
- **A changed host key is refused on every call,** before anything runs: `host key for lxd-host changed; run shell-gate target add lxd-host to confirm the new key`. This stops anyone who takes over the server's address from receiving commands.
- **The audit log records the host key fingerprint** with every job.

### Stopping a remote command

Closing an SSH connection does not stop the command at the other end: without a terminal, which `restrict` forbids anyway, the server's process gets no signal and keeps running. So the layer stops a remote command itself:

- **Every remote command starts in a process group of its own,** through `bash`, and the first thing it sends back is that group's id. The layer keeps it in the job folder; it is never shown as output.
- **On `cancel_job` or `timeout_s`,** the layer opens a second connection, with the same key and options, and sends `TERM` to the whole group, then `KILL` 10 seconds later if anything is still running.
- **The job's state says whether the kill was confirmed.** `cancelled` and `timed_out` carry `kill_confirmed`, false with the reason when the second connection fails or the group does not end, so the agent knows the command may still be running.
- **A dropped connection leaves the command running,** and the job ends as `lost`, saying so. A network blip must not kill a long upgrade halfway.
- **On a `self` target,** the layer stops the group directly, as the `run_as` user.

### The user on the server

- **A dedicated user,** such as `shellgate`: never `root`, and never the owner's own account. Its password is locked, so the layer's key is its only way in. The docs give the setup steps to run on the server.
- **Its key is limited in `authorized_keys`, with nothing installed on the server:**

  ```
  restrict,from="192.168.1.10" ssh-ed25519 AAAA... shell-gate-mcp lxd-host
  ```

  `restrict` turns off forwarding, a terminal and `~/.ssh/rc`. `from=` accepts the key only from the laptop's address, so a stolen key is useless anywhere else.

### When the user needs broad rights

The commands a pack runs may need rights on the server that are close to root. When they do, the real boundary is the whitelist in `commands/`, not the server's permissions, and the docs say so plainly. How to narrow those rights for a particular kind of server belongs with the packs for it, not with the engine.

Two ways of narrowing them in the engine were rejected: `sudo` rules for specific commands, because a script runs as `bash -s` and `sudo` cannot limit what a script does, and a forced command in `authorized_keys`, because it means installing a program on the server and repeating the layer's checks there.

## The laptop as a target: `self`

Some work belongs on the laptop itself, on files and tools that live there and that the agent's VM cannot reach.

- **`self` is a target the engineer defines,** like any other. It is never a fallback.
- **`run_as` is required, and names a real user.** There is no default, so nobody gets the weaker setup without choosing it.
  - **The user the layer runs as:** commands run directly. Nothing extra to set up, but a command with a pattern that is too loose can reach everything the layer can: its keys, `config.yaml` and the channel tokens, `commands/` and the audit log, and `shell-gate approve` for its own job. It is allowed, for a quick setup, and never quietly: the docs say plainly what such a target can reach, and startup says it again on the console and in the audit log for every such target.
  - **Another user,** such as `shellgate-local`: commands run through `sudo -u <user>`. That user can reach the files its commands work on, through a shared group, but not the layer's files, so a mistake in a command cannot touch the gate itself. The docs give a setup script for the user, the group and the `sudo` rule, one for each system:

    | Step | Linux | macOS |
    |---|---|---|
    | The user | `useradd` | `dscl`, as a hidden account: not on the login screen, and with no password, so nobody can log in as it |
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

- **For an SSH target,** it connects exactly as the layer does for a job, with the target's key, its pinned `known_hosts` and every forced option. It then runs the two kinds of command the layer uses: `true` the way an `exec` command runs, and a one-line script, `exit 0`, through `bash -s` the way a script runs. The second proves `bash` is there. Last, it starts a `sleep` in a process group of its own and stops it over a second connection, the way `cancel_job` does.
- **For a `self` target,** it runs the same two as the `run_as` user, which, for another user, proves the `sudo -n -u <user>` rule works.
- **Every failure is named in plain words,** with SSH's own message next to it:

  | What failed | What it says |
  |---|---|
  | No connection | The target cannot be reached at that address and port |
  | Host key does not match | The server's key changed; confirm it with `shell-gate target add` |
  | Key refused | The `authorized_keys` line is missing for that user, or `from=` does not match the laptop's address |
  | `bash` not found | Scripts cannot run on this target |
  | `sudo` refused | The `sudo` rule for the `run_as` user is missing or asks for a password |

- **It does not check a pack's tools,** such as whether `lxc` is installed on the target. That belongs to the pack.
- **It is run by a person, so it makes no job,** but every test is written to the audit log with its result.
- **Startup runs the same check** for every SSH target, reports each result, and starts even when a target cannot be reached, as described in [failure-handling.md](failure-handling.md#reaching-the-targets).
