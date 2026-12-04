# Topology

## The three machines

| Machine | Role | Holds |
|---|---|---|
| **VM** | Runs the AI agent's MCP client, such as Claude Code, Cursor or Codex CLI. A virtual machine on the laptop, such as KVM on Linux or UTM on macOS. | Only the bearer token for the MCP server. No SSH keys. |
| **Laptop** | Runs the layer: the MCP server. A Linux or macOS machine. | The SSH keys, `commands/`, the job folders and the audit log. |
| **Target servers** | The servers being managed, for example an LXD host and its instances. | Nothing of shell-gate's is installed on them; the wrapper travels with each job. A target needs only a dedicated user, a POSIX login shell, and `bash` 5 or newer, which a Mac gets from Homebrew. A running job keeps its own files in the target's `job_dir`, by default `~/.shell-gate/jobs/` in the target user's home folder, as described in [wrappers.md](wrappers.md#the-jobs-folder-job_dir). |

### Linux and macOS

The first release runs on Linux and macOS, and says so: on any other system, startup refuses with `shell-gate supports Linux and macOS only`, rather than running with checks that were never built for that system. Several of the layer's guarantees rest on Unix behaviour that both share: owner-only file permissions, and `sudo -u` and `bash` for the `self` target. Files live in the same places on both, as described in [configuration.md](configuration.md#same-paths-on-linux-and-macos). The VM network and the service files for each system are covered below, and the `self` target's setup in [targets.md](targets.md#the-laptop-as-a-target-self). Windows is on the [roadmap](../roadmap/windows.md).

### Several targets

One instance can manage several targets: servers reached over SSH, and the laptop itself when the engineer defines it as one. The engineer decides which commands may run on which targets, and the agent picks a target by name. See [targets.md](targets.md).

The VM cannot reach the target server: the SSH keys live on the laptop and never enter the VM. The VM can reach the laptop over the private virtual network every VM shares with the machine it runs on. For example, the VM at `10.50.130.123` reaches the laptop at its gateway address `10.50.130.1`.

## How a request travels

```
VM                                  Laptop                                       Target server
MCP client  ──MCP over HTTP──▶  layer: check name, args, validator, execution
                                       log the request
                                       run over SSH (laptop's keys)  ──ssh──▶   the command
            ◀──────────────────── output, followed by job id ◀──────────────────────
```

1. The agent calls `run_command(cmd=..., args={...}, target=...)` on the MCP server.
2. The layer runs every check in [validation.md](validation.md), writes the request to the audit log, and starts a job.
3. The job runs the command on the chosen target: over SSH with the layer's own key for that target, or on the laptop itself for a `self` target.
4. The output is stored in the job's folder on the laptop. The agent follows it with the job tools in [mcp-interface.md](mcp-interface.md).

## Network rules

```yaml
listen:
  address: 10.50.130.1          # required, no default
  port: 8750                    # optional; 8750 when left out
  allow_from: [10.50.130.123]   # required: the addresses of the MCP clients
  address_wait_min: 5           # optional; 5 when left out, from 1 to 60
  tls: disabled                 # required: disabled, or {cert: ..., key: ...}
```

### Where the server listens

The MCP server listens on the laptop's address on the VM network, never on an address reachable from outside the laptop.

- **`address` is required.** The address that reaches the VM differs on every laptop, and a guessed default is how a server ends up on the wrong network.
- **Startup refuses an address that listens everywhere,** such as `0.0.0.0` or `::`, and an address that is not on one of the laptop's own network interfaces. The interfaces and their addresses come from the `psutil` library, the same way on Linux and macOS. `127.0.0.1` is allowed, for an MCP client on the laptop itself, such as to try the server before setting up a VM. Startup then warns, on the console and in the audit log: `This is allowed for development and testing purposes only. Having the client and the MCP server on the same machine will most likely defeat the purpose of the MCP server itself, and make it a burden: an extra, unneeded layer.` A client that runs as the layer's own user can reach everything the layer can, and the layer cannot tell which user connects over TCP.
- **Startup waits a while for an address that is not there yet.** A VM network may not exist when the server starts: on macOS, UTM's `bridge100` exists only while a VM runs, and on Linux, libvirt's `virbr0` belongs to a system service that may come up after the user's services. So when every other check passes but `address` is on none of the laptop's interfaces, the server says so once, on the console and in the audit log, and looks again every few seconds, for up to `address_wait_min` minutes, 5 unless set otherwise, from 1 to 60. When the address appears, it starts, and says so. When the time runs out, it refuses to start, naming the address and the addresses it found, so a mistyped address still fails loudly. Every other problem stops startup at once, without waiting, and nothing is served or followed while it waits.
- **The port defaults to 8750,** away from the usual development ports. Any free port works.
- **A port already in use stops startup,** naming the port. The server never picks another one on its own, which would leave the client pointing at the wrong place.

### The VM network on each system

| | Linux | macOS |
|---|---|---|
| VM tool in the main example | KVM with libvirt | UTM, which uses Apple's own VM network |
| The laptop's address on the VM network | Such as `10.50.130.1` on `virbr0` | Such as `192.168.64.1` on `bridge100` |
| Also covered briefly | | Parallels and VirtualBox, with where each shows its addresses |

**Give the VM a fixed address,** through a DHCP reservation or a static address, on both systems. `allow_from` lists an exact address, so a VM that gets a new one after a restart is locked out. The refusal is loud, and logged with the new address, but confusing until the reason is known.

### Who may connect: `allow_from`

Linux and macOS both accept traffic for any of their own addresses on any network card, so a machine on the laptop's Wi-Fi could add a route to `10.50.130.1` and reach the server through the Wi-Fi card. A private listen address is therefore not enough on its own.

- **`allow_from` is required,** and lists the exact addresses the MCP clients connect from, such as the VM's address. An empty list, or one that allows a whole network, is refused at startup.
- **A request from any other address is refused before its token is even looked at,** and logged with the address it came from.
- **A request with an `Origin` header is refused,** before its token is looked at. A browser sends one and an MCP client outside a browser does not, so this stops a web page from reaching the server through DNS rebinding, which the Streamable HTTP spec asks every server to guard against.
- **The layer enforces it itself,** so it holds whatever the laptop's firewall does, and the layer's own tests can check it. A firewall is the engineer's own choice: these docs do not cover it, and the layer never changes it.

### TLS

TLS is a required choice, with no default: `tls: disabled`, or a certificate and its key. Leaving it out stops startup, so nobody runs plain HTTP without having chosen it.

```yaml
listen:
  tls:
    cert: keys/tls_cert.pem
    key: keys/tls_key.pem
    warn_after_days: 30         # optional; 30 when left out, from 1 to 365
```

- **Why it matters even inside the laptop:** another VM on the same virtual network can pretend to be the laptop's address, read the requests and take the bearer token. Libvirt's default network does not stop that. Root on the laptop can read everything anyway, so TLS does not protect against them.
- **`tls: disabled` is safe** on `127.0.0.1`, or on a VM network where every VM is yours. The docs say so plainly.
- **TLS works from the first release.** `shell-gate tls init` creates a certificate for the listen address and writes it to `keys/tls_cert.pem`, with its private key in `keys/tls_key.pem`, in the same `keys/` folder as the SSH keys, next to the configuration file in use. It never writes `config.yaml`: it prints the lines to add there, `cert` and `key` as above, whose paths are relative to the configuration file. The certificate is self-signed and valid for 10 years.
- **The private key is readable only by its owner,** like the SSH keys, and startup refuses it otherwise. `tls init` writes it that way, and the advice to keep `keys/` out of backups and syncing covers it too. The certificate holds no secret, so anyone may read it.
- **Renewing means running `tls init` again,** such as after the `listen` address changes or when the certificate gets old. It shows the files it is about to replace and waits for a yes, and it is logged like the first run. Every client then has to trust the new certificate.
- **Startup checks the certificate:** an expired one, or one that does not name the listen address, stops startup, naming the problem and `tls init`.
- **Startup warns when the certificate is older than `warn_after_days`,** counted from the date it was made, 30 days unless set otherwise, from 1 to 365. The warning goes to the console and the audit log, such as `the TLS certificate is 45 days old, past warn_after_days 30; run shell-gate tls init to make a new one`, and startup carries on. A certificate renewed often limits how long a copied key stays useful.
- **How each client trusts the certificate is planned for the user documentation,** one entry per client it covers, since each reads trusted certificates its own way: `NODE_EXTRA_CA_CERTS` for clients built on Node.js, such as Claude Code, and the system's or the editor's own trust store for others.

### Tokens and targets

- **Every MCP request carries a bearer token,** one per client, as described in [mcp-interface.md](mcp-interface.md). A request without a valid token is refused and logged.
- **Only the laptop talks to the targets.** The agent has no network path to them.

## Running the server

`shell-gate serve` runs the server in the foreground, in a terminal. To keep it running, the docs give one short service file for each system. The layer never installs one itself.

- **Always as the engineer's own user, never as root.** The keys, the configuration and the storage belong to that user, and startup refuses to run as root: `shell-gate must not run as root`.
- **Restarting it never stops a laptop command.** The layer starts each `self` command in a systemd scope of its own, as described in [wrappers.md](wrappers.md#the-self-wrapper), so the unit below needs no setting for it.
- **Started at login and restarted if it crashes,** nothing more. Limits, sandboxing and the like are the engineer's own choice.

On Linux, a systemd user unit, `~/.config/systemd/user/shell-gate.service`, managed with `systemctl --user`:

```ini
[Unit]
Description=shell-gate-mcp

[Service]
ExecStart=%h/.local/bin/shell-gate serve
Restart=on-failure

[Install]
WantedBy=default.target
```

On macOS, a LaunchAgent, `~/Library/LaunchAgents/local.shell-gate.plist`, loaded with `launchctl`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>local.shell-gate</string>
  <key>ProgramArguments</key><array><string>/Users/you/.local/bin/shell-gate</string><string>serve</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
</dict>
</plist>
```

Both point at `~/.local/bin/shell-gate`, where the installer puts it, as described in [project-setup.md](project-setup.md#installing). systemd fills in the home folder with `%h`; launchd does not expand `~`, so the LaunchAgent holds the full path, with the engineer's own user name in place of `you`.

## The off switch

Stopping the MCP server on the laptop cuts the agent off completely. There are no credentials in the VM to revoke.

It never stops a command that is already running: every command runs detached, and the next start follows it on. The person stops one, or all of them, with `shell-gate cancel` on the laptop, as described in [mcp-interface.md](mcp-interface.md#stopping-a-job-from-the-laptop).

## What the server trusts

The target server trusts whatever arrives with the laptop's SSH key. That is safe only while the layer is the one using that key on the agent's behalf, which is why every check happens in the layer before anything is sent over SSH.

## Where the code lives and where it runs

The engine is installed on the laptop from PyPI, as described in [project-setup.md](project-setup.md#installing). Packs come from their own repositories and reach the laptop's `commands/` only through `shell-gate pack`, which a person runs after reviewing what arrives, as described in [commands.md](commands.md#installing-a-pack). The agent may work on the code of this repository or of a pack inside its VM, but nothing it changes there reaches the laptop until a person installs it. That review step is what keeps rule 4 in [README.md](README.md) true: the agent can never write to the laptop's copy of `commands/`, with the exceptions named after the [ground rules](README.md#ground-rules).
