# Installing

## Install the command

```bash
uv tool install shell-gate-mcp
```

With approval channels:

```bash
uv tool install 'shell-gate-mcp[telegram,slack]'
```

- `uv` brings its own Python when the system has none recent enough, as on macOS, so nothing else needs installing first. Get `uv` from its own installer or your package manager.
- The command lands at `~/.local/bin/shell-gate` on Linux and macOS alike.
- `pipx install shell-gate-mcp` works the same way.
- Do not use `sudo pip` or a plain `pip install` into the system's Python: Ubuntu, Debian and Homebrew refuse it, and forcing it can break packages the system needs.

Targets reached over SSH need `bash` 5 or newer. Every current Linux has it; on a Mac, run `brew install bash` once.

## The configuration

Everything an instance needs lives next to `~/.config/shell-gate/config.yaml`, which only you may read:

```bash
mkdir -p ~/.config/shell-gate
chmod 700 ~/.config/shell-gate
touch ~/.config/shell-gate/config.yaml
chmod 600 ~/.config/shell-gate/config.yaml
```

A first configuration, for a laptop whose VM network gives the laptop `10.50.130.1` and the VM `10.50.130.123`:

```yaml
listen:
  address: 10.50.130.1
  allow_from: [10.50.130.123]
  tls: disabled              # see clients.md before choosing; the laptop guide says when this is safe

targets:
  lxd-host:
    protocol: ssh
    description: The LXD host in the home lab.
    host: 192.168.1.20
    user: shellgate

target_groups:
  lxd-hosts: [lxd-host]

default_target: lxd-host
default_group: lxd-hosts
```

Every field and every default is described in [configuration.md](../architecture/configuration.md). Unknown fields are refused, and so are numbers below 1.

## First run

1. Set up each target, as [targets.md](targets.md) shows: `shell-gate target init`, the line on the target, `shell-gate target add`, then `shell-gate target test`.
2. Install a pack, as [packs.md](packs.md) shows.
3. Create a token for the agent's client, and copy it once:

   ```bash
   shell-gate token create agent-vm
   ```

4. Check everything without starting:

   ```bash
   shell-gate check
   ```

   It lists every problem at once, and the warnings startup would give.
5. Start the server in a terminal:

   ```bash
   shell-gate serve
   ```

6. Connect the agent's client, as [clients.md](clients.md) shows.

To keep it running, use the service files in [operations.md](operations.md#running-it-as-a-service).

## A second instance

One configuration file is one instance. A second one, such as for staging, is its own file, with its own `storage.dir`:

```yaml
storage:
  dir: ~/.local/state/shell-gate-staging
```

Every command then takes `--config`:

```bash
shell-gate --config ~/staging.yaml serve
```
