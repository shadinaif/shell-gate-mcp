# Targets

A target is a machine commands run on: a server over SSH, or the gate machine itself. Each needs a dedicated user, a POSIX login shell, and `bash` 5 or newer.

## An SSH target

### 1. Define it

```yaml
targets:
  lxd-host:
    protocol: ssh
    description: The LXD host in the home lab.
    host: 192.168.1.20
    user: shellgate
```

### 2. Create its key

```bash
shell-gate target init lxd-host
```

It creates `keys/target-lxd-host_ed25519`, with no passphrase and readable only by you, and prints a line such as:

```
restrict,from="<the address lxd-host sees this machine connect from>" ssh-ed25519 AAAA... shell-gate-mcp lxd-host
```

### 3. Create the user on the target

On the target, as root:

```bash
useradd --create-home --shell /bin/bash shellgate
passwd --lock shellgate
install -d -m 700 -o shellgate -g shellgate ~shellgate/.ssh
```

Put the printed line in `~shellgate/.ssh/authorized_keys`, readable only by `shellgate`, with `from=` set to the address the target sees the gate machine connect from:

- **A server as the gate machine:** its own fixed address.
- **A laptop on the target's network:** its address there; give the laptop a fixed one.
- **A laptop behind a router:** the router's public address, which every machine behind it shares.
- **A laptop that moves between networks:** each address, comma-separated, such as `from="192.168.1.10,203.0.113.7"`.

To find the address, connect once from the gate machine and read it on the target: `echo $SSH_CLIENT` shows it first.

On a Mac target, create the user as for a `self` target below, then `brew install bash`.

### 4. Pin its host key

```bash
shell-gate target add lxd-host
```

Compare the fingerprint it shows with the one on the target, `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`, before you say yes.

### 5. Test it

```bash
shell-gate target test lxd-host
```

It checks the connection, a quoted string through the login shell, `bash` 5, both kinds of command, and that a job outlives its connection. When that last one fails on systemd, the target ends a session's processes when it closes: add `KillExcludeUsers=shellgate` under `[Login]` in `/etc/systemd/logind.conf` and restart `systemd-logind`.

### 6. Allow commands there

Add the target to a group, and give the group to commands:

```yaml
target_groups:
  lxd-hosts: [lxd-host]
default_group: lxd-hosts
```

### Rotating a key

```bash
shell-gate target rotate-key lxd-host
```

It prints a new line to add beside the old one, tries the new key, and switches only once it works. Then remove the old line.

### Removing or changing a target

Remove a target, or change its `host`, `port`, `user` or `job_dir`, only when it has no running job: a job that needs a new channel after the change ends as `lost`, and runs on where it started until its keeper stops it.

## Jump hosts

A target on a private network is reached through a jump host:

```yaml
jump_hosts:
  bastion:
    host: 203.0.113.5
    user: shellgate
targets:
  backup-box:
    protocol: ssh
    description: The backup server.
    host: 10.0.4.17
    user: shellgate
    jump: bastion
```

```bash
shell-gate jump init bastion     # prints a line that allows forwarding and nothing else
shell-gate jump add bastion      # pins its host key
shell-gate jump test bastion     # checks the connection and the forwarding
```

The line `jump init` prints holds `command="false"`, so the key opens no shell and runs no command. A broader line works, but `jump test` and startup then warn.

## The gate machine as a target: `self`

```yaml
targets:
  laptop:
    protocol: self
    description: This laptop, where the repositories are.
    run_as: shellgate-local
```

`run_as` may be your own user, which needs no setup but lets a command with too loose a pattern reach everything the layer can. Startup warns about that every time. A separate user keeps a command's mistake away from the gate.

### Linux: the user, the group and the `sudo` rule

```bash
sudo useradd --create-home --shell /bin/bash shellgate-local
sudo groupadd shellgate-work
sudo usermod -aG shellgate-work shellgate-local
sudo usermod -aG shellgate-work "$USER"
echo "$USER ALL=(shellgate-local) NOPASSWD: ALL" | sudo tee /etc/sudoers.d/shell-gate
sudo chmod 440 /etc/sudoers.d/shell-gate
sudo visudo -c
```

### macOS: a hidden account

```bash
sudo dscl . -create /Users/shellgate-local
sudo dscl . -create /Users/shellgate-local UserShell /opt/homebrew/bin/bash
sudo dscl . -create /Users/shellgate-local UniqueID 550
sudo dscl . -create /Users/shellgate-local PrimaryGroupID 20
sudo dscl . -create /Users/shellgate-local NFSHomeDirectory /Users/shellgate-local
sudo dscl . -create /Users/shellgate-local IsHidden 1
sudo dscl . -create /Users/shellgate-local Password '*'
sudo createhomedir -c -u shellgate-local
sudo dseditgroup -o create shellgate-work
sudo dseditgroup -o edit -a shellgate-local -t user shellgate-work
sudo dseditgroup -o edit -a "$USER" -t user shellgate-work
echo "$USER ALL=(shellgate-local) NOPASSWD: ALL" | sudo tee /etc/sudoers.d/shell-gate
sudo chmod 440 /etc/sudoers.d/shell-gate
```

Pick a `UniqueID` no other account uses, `dscl . -list /Users UniqueID` lists them. `Password '*'` matches no typed password, so nobody can log in as the account. Install `bash` 5 with `brew install bash`.

The rule lets your user run anything as `shellgate-local` and nothing more: the boundary is the whitelist of commands. Test it with `shell-gate target test laptop`.

### Keeping `self` commands apart

Nothing here is checked by the layer; it narrows what a command's mistake can touch.

- **Keep the layer's files out of reach:** `chmod 700 ~/.config/shell-gate ~/.local/state/shell-gate`, which is how the layer creates them.
- **Put shared work outside any home folder,** such as `/srv/shell-gate/`, owned by the shared group:

  ```bash
  sudo install -d -m 2770 -o shellgate-local -g shellgate-work /srv/shell-gate
  ```

- **Use access control lists where groups are too coarse:** `setfacl -m u:shellgate-local:rx /path` on Linux, `chmod +a "shellgate-local allow read,execute" /path` on macOS.

## The gate machine over SSH, instead of `self`

An ordinary SSH target with `host: 127.0.0.1` works too, with its own key and `from="127.0.0.1"`. It needs an SSH server on the gate machine; keep it on the loopback address, with keys only:

- **Linux:** install `openssh-server`, and in `/etc/ssh/sshd_config` set `ListenAddress 127.0.0.1` and `PasswordAuthentication no`.
- **macOS:** turn on **Remote Login** in **System Settings, General, Sharing**, allow only the target's user, and set the same two lines in `/etc/ssh/sshd_config`.

Some managed laptops forbid this; use `self` there.
