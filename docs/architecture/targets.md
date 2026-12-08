# Targets

A target is a machine a command runs on: a server reached over SSH, or the gate machine itself. One instance can manage several targets. The engineer defines them, groups them and decides which commands may run where; the agent only picks a target by name.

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
- **`protocol` is `ssh` or `self`.**
- **The agent sees only a target's name and description,** never its host, user, key or anything else about how it is reached.
- **Unknown fields are refused,** like everywhere else.
- **A target must be reachable from the gate machine.** The private addresses in the example suit a laptop in a home lab. A server reaches targets on a private network through a jump host, described below, or a VPN, which is operations work.

## Who may run where: groups

- **Targets are allowed through groups only.** A group lists one or more targets, and every rule names a group, never a single target. A single machine is a group of one. Rules never mix groups and targets.
- **Nothing is allowed until the engineer allows it.** Without a `default_group` and without an override, a command may run nowhere, and `run_command` refuses it with that reason.
- **`default_group`** is where every command may run unless an override says otherwise.
- **`command_overrides.targets`** sets a different group for a whole pack, or for a single command. It sits beside `execution` in `command_overrides`, described in [commands.md](commands.md#local-overrides). A command's override beats its pack's, and the pack's beats `default_group`. An override replaces the group, it does not add to it.
- **There is no switch that allows everything.** Testing uses a test target in a test group, like any other machine, so a setting meant for testing can never be left on unnoticed.

## Choosing a target

- **`run_command` takes an optional `target`,** a target's name: `run_command(cmd="lxd.restart-instance", args={"instance": "web"}, request_key="restart-web-k3f9", target="lxd-host")`.
- **Leaving `target` out means `default_target`.** With no `default_target` set, a call without `target` is refused: `no target given and no default_target set`.
- **The target must be in the command's allowed group.** A known target outside it is refused, naming the targets that are allowed: `target 'backup-box' is not allowed for lxd.restart-instance; allowed: lxd-host`. That holds for `default_target` too: if it is not allowed for the command, the call is refused rather than sent somewhere else.
- **The agent asks per command.** `describe_command(cmds=[...])` returns the targets that command may run on, with their descriptions, worked out from its group. `list_commands()` marks a command that may run nowhere as `no-target`.
- **Packs never see targets.** A validator gets no target, and pack code never names one: a pack comes from an author who knows nothing about your machines.
- **Every approval request, job and audit log entry shows the target.**

## SSH targets

### A dedicated key for each target

- **The layer has its own key pair for each target,** separate from the engineer's own keys and never shared with anything else.
- **The key is always `keys/target-<target>_ed25519`,** next to the configuration file in use, as described in [configuration.md](configuration.md). A target's definition has no `key` field, so a target can never be pointed at the owner's personal key, and a mistyped path cannot pick the wrong one. An SSH target without its key stops startup: `no key for lxd-host; run shell-gate target init lxd-host`.
- **No passphrase,** because the layer runs unattended and an approval must never wait for someone to type one. File permissions protect the key instead: the server refuses to start if the key file can be read by anyone but its owner.
- **A copied key stays usable,** as with any SSH key in `~/.ssh`, so planned for the user documentation: on a laptop, keep `keys/` out of backups and out of anything that syncs `~/.config`, and turn on full-disk encryption; on a server, keep it out of disk snapshots, machine images and the provider's backups.
- **Created and rotated by commands:** `shell-gate target init <name>` creates the key and prints the line to add on the target, and `shell-gate target rotate-key <name>` replaces it, switching over only once the new key works.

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
| `PermitLocalCommand=no` | Nothing runs on the gate machine as part of the connection |
| No forwarding | The connection carries the command and nothing else; in particular, the target never gets the owner's SSH agent |
| `ServerAlive*` | A dropped connection is noticed within about 45 seconds, and the layer reconnects to follow the job, as described in [wrappers.md](wrappers.md#surviving-the-layer) |

**`host`, `port` and `user` come from the target's definition.**

**No SSH configuration file is read,** neither to connect nor to look anything up. Every host the layer reaches has its details in `config.yaml`.

### Jump hosts

A target that is reached through another machine names it in `jump`, one of the instance's `jump_hosts`:

- **A jump host is defined in `jump_hosts`,** apart from the targets, with its own `host`, `port` and `user`. Its name follows the same rules as a target's.
- **A jump host is never a target.** It cannot be put in a group, never runs a command, and never appears in any answer to the agent, so the agent never learns how a target is reached.
- **The layer builds the jump connection itself,** with the jump host's own key, `keys/jump-<jump host>_ed25519`, its own pinned host key in the instance's `known_hosts`, `-F none` and every option above.
- **A jump host has commands of its own,** so nothing about it reads as a target: `shell-gate jump init <name>` creates its key and prints the line to add on it, `shell-gate jump add <name>` confirms its host key, and `shell-gate jump test <name>` checks the connection and what the key allows, as described below. `shell-gate target test` for a target behind a jump host goes through it, and so tests both. `shell-gate jump rotate-key <name>` replaces a jump host's key, switching over only once the new key works, as `target rotate-key` does.
- **The line `jump init` prints lets the key forward, and nothing more.** `restrict` also turns off the forwarding a jump needs, so the line turns it back on, and `command="false"` makes every session on the key run `false` and exit, so the key opens no shell and runs no command. A jump is a forwarded connection, not a session, so it still works. The key is still accepted only from the gate machine's address:

  ```
  restrict,port-forwarding,command="false",from="192.168.1.10" ssh-ed25519 AAAA... shell-gate-mcp bastion
  ```

  These options sit in the jump user's `authorized_keys` on the jump host, which enforces them; the gate machine's `ssh` command is the same either way. Forwarding is not limited to the targets behind the jump host, so adding a target, or moving one, needs no change on the jump host. Only a copy of the key could use it for anything else, a risk accepted for every key, as described in [A dedicated key for each target](#a-dedicated-key-for-each-target).
- **A broader line is allowed, with a warning.** The engineer may give the jump key more, such as a line without `command="false"`. `jump test` and startup try to run `true` on the jump host with the key, and when it runs, they warn on the console and in the audit log and carry on: `the key for jump host bastion can run commands there; a copy of it could too. The line jump init prints allows forwarding only.` The check sees whether commands run, not whether `from=` is there, since it always connects from the gate machine's address.

### The target's host key is pinned

- **`shell-gate target add <name>` makes the first connection,** shows the target's host key fingerprint, and saves it in the instance's own `known_hosts` only after the person compares it with the one on the target and confirms. The host key is never written in `config.yaml`.
- **A changed host key is refused on every call,** before anything runs: `host key for lxd-host changed; run shell-gate target add lxd-host to confirm the new key`. This stops anyone who takes over the target's address from receiving commands.
- **The audit log records the host key fingerprint** with every job.

### How a command runs on an SSH target

Every command runs through the SSH wrapper, which meets the interface every protocol's wrapper meets, as described in [wrappers.md](wrappers.md): it runs the command detached in a `job_dir` on the target, with the same clean environment as on every target, never the login's, streams its output back over the same connection, survives a dropped connection and a restart of the layer, keeps `timeout_s` itself, and is stopped over a second connection. Nothing of shell-gate's is installed on the target.

### The user on an SSH target

- **A dedicated user,** such as `shellgate`: never `root`, and never the owner's own account. Its password is locked, so the layer's key is its only way in. The docs give the setup steps to run on the target.
- **Its login shell is POSIX-compatible,** such as `sh`, `dash`, `bash` or `zsh`. SSH hands the whole command string to the user's login shell, which parses it before anything runs, and the layer quotes every value with `shlex.quote`, which is right for such shells only. A login shell such as `fish` or `csh` would read the quoting differently, and one such as `nologin` or `false` runs nothing at all. The setup steps create the user with `bash`, and `target test` checks how the shell actually reads a quoted string. Its version does not matter: it only parses the command line once, so macOS's `/bin/bash` 3.2 is fine as a login shell, while the wrapper and scripts still run with `bash` 5.
- **Its key is limited in `authorized_keys`, with nothing installed on the target:**

  ```
  restrict,from="192.168.1.10" ssh-ed25519 AAAA... shell-gate-mcp lxd-host
  ```

  `restrict` turns off forwarding, a terminal and `~/.ssh/rc`. `from=` accepts the key only from the address the target sees the gate machine's connection come from, so a copy of the key is useless from anywhere else.

- **`from=` holds the address the target sees,** which is not always the gate machine's own:
  - **A server as the gate machine** has a fixed address of its own, which `from=` names exactly, so a copy of the key works from nowhere else.
  - **A laptop on the target's own network** is seen at its address there, such as `192.168.1.10`, which a router's DHCP may change unless the laptop gets a fixed one.
  - **A laptop behind NAT,** such as a home or office router reaching a target on the internet, is seen at the router's public address, which every machine behind that router shares, so `from=` cannot tell the laptop from them.
  - **A laptop that reaches the target from more than one network,** such as home and office, lists each address, comma-separated, since `from=` takes a list, and is refused from any other: every job for that target fails, with the key refused, until the line is changed.

### When the user needs broad rights

The commands a pack runs may need rights on the target that are close to root. When they do, the real boundary is the whitelist in `commands/`, not the target's permissions, and the docs say so plainly. How to narrow those rights for a particular kind of target belongs with the packs for it, not with the engine.

Two ways of narrowing them in the engine were rejected: `sudo` rules for specific commands, because a script runs through `bash` and `sudo` cannot limit what a script does, and a forced command in `authorized_keys`, because it means installing a program on the target and repeating the layer's checks there.

## The gate machine as a target: `self`

Some work belongs on the gate machine itself, on files and tools that live there. On a laptop, that is work such as `git` in the engineer's repositories, which the agent's VM cannot reach. On a server, it is the server's own files and services, such as a deployment folder on it. A `self` target works the same way in both setups.

- **`self` is a target the engineer defines,** like any other. It is never a fallback.
- **`run_as` is required, and names a real user.** There is no default, so nobody gets the weaker setup without choosing it.
  - **The user the layer runs as:** commands run without `sudo`. Nothing extra to set up, but a command with a pattern that is too loose can reach everything the layer can: its keys, `config.yaml` and the channel tokens, `commands/` and the audit log, and `shell-gate approve` for its own job. It is allowed, for a quick setup, and never quietly: the docs say plainly what such a target can reach, and startup says it again on the console and in the audit log for every such target.
  - **Another user,** such as `shellgate-local`: commands run through `sudo -u <user>`. That user can reach the files its commands work on, through a shared group, but not the layer's files, so a mistake in a command cannot touch the gate itself. The docs give a setup script for the user, the group and the `sudo` rule, one for each system:

    | Step | Linux | macOS |
    |---|---|---|
    | The user | `useradd`, which leaves the new account's password locked, as the script keeps it | `dscl`, as a hidden account: not on the login screen, and with a disabled password, `Password '*'`, which no typed password can match, never an empty one, so nobody can log in as it |
    | The shared group | `groupadd` and `usermod` | `dseditgroup` |
    | The `sudo` rule | `/etc/sudoers.d/shell-gate` | The same file; macOS reads `/etc/sudoers.d` too |

    The rule lets the layer's user run any command as the `run_as` user, with no password: `<layer user> ALL=(shellgate-local) NOPASSWD: ALL`. Every channel runs `env` and `/bin/sh` with a command line that changes with every job, so no narrower rule covers it; the boundary is the whitelist, as on an SSH target, and the rule gives the layer's user nothing beyond what `shellgate-local` can do. Startup checks it with `true`, which the same rule allows.

    On macOS, `sysadminctl -addUser` is not used: it makes a normal login user, shown on the login screen and in System Settings. On both systems the user gets a home folder, because commands start there. The tools the commands use may need their own setup for that user, which belongs with the packs.
- **At startup,** the server checks that the `run_as` user exists and, for another user, that `sudo -n -u <user> true` works.
- **A guide to isolating `self` commands,** planned for the user documentation, apart from these architecture docs. It is optional, and the layer checks nothing it describes. It covers:
  - why a separate `run_as` user keeps a command's mistake away from the gate itself;
  - directory permissions that keep the layer's files out of that user's reach;
  - shared directories outside any home folder, such as `/srv/shell-gate/`, owned by the shared group, for the files commands work on;
  - access control lists as an option, with `setfacl` on Linux and `chmod +a` on macOS, where group permissions are not fine enough.
- **Commands run in the `run_as` user's home folder.** A command that needs another folder takes it as an argument.
- **Through the `self` wrapper.** Every command, `exec` or script, runs through the `self` wrapper, as the `run_as` user, with the same command line and the same results as over SSH, as described in [wrappers.md](wrappers.md#the-self-wrapper). It runs detached, with its files in a `job_dir` in the `run_as` user's home, `~/.shell-gate/jobs/` unless the target sets its own, so it outlives a restart of the server and keeps its `timeout_s`.
- **The layer sets the whole environment.** `sudo` clears the environment by default, so the layer passes it through `env -i` itself: the `run_as` user's `HOME` and the fixed `PATH` that every target gets, Homebrew's folders first, as described in [wrappers.md](wrappers.md#starting-a-command), with the `ARG_` variables in the command line. The same applies when `run_as` is the layer's own user, so a command never inherits the layer's own environment, and behaves the same whichever user it runs as.
- **`bash` 5 or newer, on both systems.** Pack authors then write for one `bash`, whatever the gate machine. Every current Linux distribution ships it. macOS ships `bash` 3.2, so on a Mac the engineer installs a newer one once with `brew install bash`, and the layer uses `/opt/homebrew/bin/bash`, or `/usr/local/bin/bash` on an Intel Mac, never the system's `/bin/bash`. The layer always calls `bash` by its full path, never through `PATH`: on every target, `self` or SSH, it tries `/opt/homebrew/bin/bash`, `/usr/local/bin/bash`, `/usr/bin/bash` and `/bin/bash` in that order and uses the first that is version 5 or newer. A `bash` installed anywhere else is linked into one of those folders, such as `/usr/local/bin/bash`.
  - **Both versions live side by side.** Homebrew's `bash` installs in its own folder. macOS protects `/bin/bash`, so it stays 3.2, and the system's own scripts, which call `/bin/bash`, keep using it. The login shell does not change either. The one visible difference is for the person's own scripts that start with `#!/usr/bin/env bash`: when Homebrew's folder comes first in `PATH`, they run with the newer `bash`.

### The gate machine over SSH, instead of `self`

An engineer who prefers SSH can reach the gate machine as an ordinary `ssh` target, `host: 127.0.0.1`, with a dedicated user there, instead of defining a `self` target. It is a supported setup, not a protocol of its own.

- **It runs like any SSH target:** through the SSH wrapper, with its own key, a pinned host key and `restrict,from="127.0.0.1"` in that user's `authorized_keys`. No `sudo` rule is needed; the user is created as for a `run_as` user.
- **It needs an SSH server on the gate machine,** which the layer neither installs nor configures. A server has one already. On a laptop it is `openssh-server` on Linux, or Remote Login on macOS, which by default listens on every network interface and accepts passwords. Keeping it on the loopback address with keys only is the engineer's job, and some managed laptops forbid it.
- **Commands get the same clean environment as on a `self` target,** the fixed `PATH` with Homebrew's folders first, since the SSH wrapper sets it, whatever the SSH login's own environment holds.
- **A guide is planned for the user documentation,** with the steps on each system.

## Setting up a target

```
shell-gate target init lxd-host     # SSH: creates the key and prints the authorized_keys line
                                    # on the target: create the user and add that line
shell-gate target add lxd-host      # SSH: first connection, confirm the host key fingerprint
shell-gate target test lxd-host     # checks the target end to end
```

### Testing a target

`shell-gate target test <name>` checks a target the way a job would use it, without running anything from a pack.

- **For an SSH target,** it connects exactly as the layer does for a job, with the target's key, its pinned `known_hosts` and every forced option. It then runs the two kinds of command the layer uses: `true` the way an `exec` command runs, and a one-line script, `exit 0`, the way a script runs, saved on the target and run detached. The second proves a `bash` 5 or newer is found through the layer's fixed list, as on a `self` target: Homebrew's on a Mac, never `/bin/bash`. It also sends a quoted test string and checks that the login shell passes it on exactly, which a shell other than a POSIX one, such as `fish` or `csh`, would not. Last, it runs a test job through the real wrapper: it starts a `sleep` under a keeper, closes that first connection, checks over a new one that the keeper and the `sleep` still run, then stops the job through a stopper, the way `cancel_job` does, and checks that `exit` says `stopped` with `kill_confirmed`. That proves the keeper works there, and that the target does not end a session's processes when the session closes.
- **For a `self` target,** it runs the same steps through the `self` wrapper, as the `run_as` user: it checks the `job_dir`, runs the two kinds of command, checks that `/bin/sh` reads the quoted test string exactly, and runs the same test job, closing its first channel before stopping it. For another user, that also proves the `sudo -n -u <user>` rule works.
- **Every failure is named in plain words,** with SSH's own message next to it:

  | What failed | What it says |
  |---|---|
  | No connection | The target cannot be reached at that address and port |
  | Host key does not match | The target's key changed; confirm it with `shell-gate target add` |
  | Key refused | The `authorized_keys` line is missing for that user, or `from=` does not match the address the target sees, such as after a laptop moved to another network |
  | No `bash` 5 or newer in the list | Scripts cannot run on this target; it names each `bash` found, with its path and version, and how to install a newer one |
  | `sudo` refused | The `sudo` rule for the `run_as` user is missing or asks for a password |
  | Shell not POSIX | The shell that parses the command line, the login shell over SSH, did not read a quoted test string exactly as the layer expects; it names the shell it found |
  | `job_dir` unusable | The default folder could not be created, a folder the target sets does not exist, or the folder is a link, belongs to another user, can be read by others, or no file can be created in it |
  | A job did not survive its connection | The test job's keeper or command was gone once its first connection closed. On systemd, `KillUserProcesses=yes` in `logind.conf` does this; it names the fix, excluding the user with `KillExcludeUsers` |
  | The test job did not stop | The stopper got no `exit` record within 15 seconds, or the command's group did not end; it names which |

- **It does not check a pack's tools,** such as whether `lxc` is installed on the target. That belongs to the pack.
- **It is run by a person, so it makes no job,** but every test is written to the audit log with its result.
- **Startup runs the same check** for every SSH target, reports each result, and starts even when a target cannot be reached, as described in [failure-handling.md](failure-handling.md#reaching-the-targets).
