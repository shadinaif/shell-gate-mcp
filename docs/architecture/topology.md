# Topology

## The three machines

| Machine | Role | Holds |
|---|---|---|
| **Agent's machine** | Runs the AI agent's MCP client, such as Claude Code, Cursor or Codex CLI. In the laptop setup, a virtual machine on the laptop, such as KVM on Linux or UTM on macOS. | Only the bearer token for the MCP server. No SSH keys. |
| **Gate machine** | Runs the layer: the MCP server. The engineer's laptop, Linux or macOS, or a Linux server. | The SSH keys, `commands/`, the job folders and the audit log. |
| **Target servers** | The servers being managed, for example an LXD host and its instances. | Nothing of shell-gate's is installed on them; the wrapper travels with each job. A target needs only a dedicated user, a POSIX login shell, and `bash` 5 or newer, which a Mac gets from Homebrew, and must let a process outlive the SSH session that started it, which `shell-gate target test` checks. A running job keeps its own files in the target's `job_dir`, by default `~/.shell-gate/jobs/` in the target user's home folder, as described in [wrappers.md](wrappers.md#the-jobs-folder-job_dir). |

**The layer runs on the laptop or on a server, and nothing of it is installed on a target it reaches over SSH.** Whichever machine runs the layer, these docs call it the **gate machine**. It is a target only when the engineer defines `self`, as [targets.md](targets.md#the-gate-machine-as-a-target-self) describes, and the agent reaches it only through the MCP endpoint, never through a shell. The MCP specification's own "host" is the application that holds the MCP client, such as an IDE, on the agent's side, so these docs never call the gate machine a host. They describe two setups:

- **The laptop,** Linux or macOS, with the agent's client in a VM on it, as in the table above.
- **A server,** always a Linux server in these docs, public or private, that the clients reach over the network. The agent's client runs wherever the engineer keeps it, and the server holds what the table gives the gate machine. Who may reach the server over the network, such as a list of trusted IPs in front of it, is operations work outside the project.

**Wherever these docs say "server" for the gate machine, they mean a Linux server.** macOS is covered as a laptop only. A Mac run as a server works, since the layer cannot tell the two apart, but the docs give no service file or steps for it. A machine the layer runs commands on over SSH is always a target, or a target server, never "the server".

### Linux and macOS

The first release runs on Linux and macOS, and says so: on any other system, startup refuses with `shell-gate supports Linux and macOS only`, rather than running with checks that were never built for that system. Several of the layer's guarantees rest on Unix behaviour that both share: owner-only file permissions, and `sudo -u` and `bash` for the `self` target. Files live in the same places on both, as described in [configuration.md](configuration.md#same-paths-on-linux-and-macos). The server setup is covered for Linux only, as said above. The laptop setup's VM network and the service files for each system are covered below, and the `self` target's setup in [targets.md](targets.md#the-gate-machine-as-a-target-self). Windows is on the [roadmap](../roadmap/windows.md).

### Several targets

One instance can manage several targets: servers reached over SSH, and the gate machine itself when the engineer defines it as one. The engineer decides which commands may run on which targets, and the agent picks a target by name. See [targets.md](targets.md).

The agent's machine cannot reach the target server: the SSH keys live on the gate machine and never leave it. In the laptop setup, the VM reaches the laptop over the private virtual network every VM shares with the machine it runs on. For example, the VM at `10.50.130.123` reaches the laptop at its gateway address `10.50.130.1`. In the server setup, the agent's machine reaches the server over the network, past the trusted IPs.

## How a request travels

```
Agent's machine                     Gate machine                                 Target server
MCP client  ──MCP over HTTP──▶  layer: check name, args, validator, execution
                                       log the request
                                       run over SSH (its own keys)   ──ssh──▶   the command
            ◀──────────────────── output, followed by job id ◀──────────────────────
```

1. The agent calls `run_command(cmd=..., args={...}, request_key=..., target=...)` on the MCP server.
2. The layer runs every check in [validation.md](validation.md), writes the request to the audit log, and starts a job.
3. The job runs the command on the chosen target: over SSH with the layer's own key for that target, or on the gate machine itself for a `self` target.
4. The output is stored in the job's folder on the gate machine. The agent follows it with the job tools in [mcp-interface.md](mcp-interface.md).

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

The MCP server listens on one address on one of its machine's own network interfaces:

- **On a laptop,** its address on the VM network, a private one meant for the VM, never its address on the Wi-Fi or another outside network.
- **On a server,** an address the clients reach over the network, which may be reachable from the internet by design. What guards it there is the trusted IPs in front of the server, `allow_from`, the token and TLS.

The checks below are the same in both setups.

- **`address` is required.** The address the clients reach differs on every gate machine, and a guessed default is how a server ends up on the wrong network.
- **Startup refuses an address that listens everywhere,** such as `0.0.0.0` or `::`, and an address that is not on one of the gate machine's own network interfaces. The interfaces and their addresses come from the `psutil` library, the same way on Linux and macOS. A loopback address on one of the gate machine's interfaces is allowed, such as `127.0.0.1` or `::1`, for an MCP client on the gate machine itself, such as to try the server before setting up a VM or a client elsewhere. Startup then warns, on the console and in the audit log: `This is allowed for development and testing purposes only. Having the client and the MCP server on the same machine will most likely defeat the purpose of the MCP server itself, and make it a burden: an extra, unneeded layer.` A client that runs as the layer's own user can reach everything the layer can, and the layer cannot tell which user connects over TCP.
- **On a server, the listen address may not be the one clients use.** Many cloud providers map a server's public address to a private one, and only the private one is on the machine's network interface. `address` is then the private address, which passes the check above, and clients connect to the public address or a DNS name, which reaches it. The provider's mapping keeps each client's own address, so `allow_from` still sees it. The layer has no setting for the address clients use; one is on the [roadmap](../roadmap/client-address.md).
- **Startup waits a while for an address that is not there yet.** On a laptop, a VM network may not exist when the server starts: on macOS, UTM's `bridge100` exists only while a VM runs, and on Linux, libvirt's `virbr0` belongs to a system service that may come up after the user's services. So when every other check passes but `address` is on none of the gate machine's interfaces, the server says so once, on the console and in the audit log, and looks again every few seconds, for up to `address_wait_min` minutes, 5 unless set otherwise, from 1 to 60. When the address appears, it starts, and says so. When the time runs out, it refuses to start, naming the address and the addresses it found, so a mistyped address still fails loudly. Every other problem stops startup at once, without waiting, and nothing is served or followed while it waits. On a server, the address is normally up before the service starts, so the wait does not come into play.
- **The port defaults to 8750,** away from the usual development ports. Any free port works.
- **A port already in use stops startup,** naming the port. The server never picks another one on its own, which would leave the client pointing at the wrong place.

### The laptop's VM network on each system

This section is for the laptop setup only.

| | Linux | macOS |
|---|---|---|
| VM tool in the main example | KVM with libvirt | UTM, which uses Apple's own VM network |
| The laptop's address on the VM network | Such as `10.50.130.1` on `virbr0` | Such as `192.168.64.1` on `bridge100` |
| Also covered briefly | | Parallels and VirtualBox, with where each shows its addresses |

**Give the VM a fixed address,** through a DHCP reservation or a static address, on both systems. `allow_from` lists an exact address, so a VM that gets a new one after a restart is locked out. The refusal is loud, and logged with the new address, but confusing until the reason is known.

### Who may connect: `allow_from`

Linux and macOS both accept traffic for any of their own addresses on any network card, so on a laptop, a machine on its Wi-Fi could add a route to `10.50.130.1` and reach the server through the Wi-Fi card. A private listen address is therefore not enough on its own. On a server, the trusted IPs in front of it are outside anything the layer can check.

- **`allow_from` is required,** and lists the exact addresses the MCP clients connect from, such as the VM's address in the laptop setup. An empty list, or one that allows a whole network, is refused at startup.
- **A connection from any other address is closed as soon as it is accepted,** before the TLS handshake and before any byte of the request is read, and logged with the address it came from. The TLS library and the HTTP parser, the most exposed code in the layer, then see only listed clients. The layer does this by wrapping the listening socket's accept, a few lines that rely on Python's standard `asyncio` event loop, so the server never runs on another loop, such as `uvloop`, which accepts connections in its own code and would skip the check. On a server, the trusted IPs in front of it keep the internet's scanners and bots away. Whatever gets past them is logged one by one up to 60 refusals a minute, a cap of its own beside those for an `Origin` header and a bad token, as described in [failure-handling.md](failure-handling.md#at-runtime), which bounds it to about 13 MB of audit log a day. That growth is part of the risk the [audit log roadmap entry](../roadmap/audit-log-growth.md) covers.
- **A request with an `Origin` header is refused,** before its token is looked at, and logged under a cap of its own of 60 a minute. A browser sends one and an MCP client outside a browser does not, so this stops a web page from reaching the server through DNS rebinding, which the Streamable HTTP spec asks every server to guard against.
- **On a server, `allow_from` is the layer's own check behind the trusted IPs.** A client must be in both: the trusted IPs that operations keeps in front of the server, and `allow_from`. It lists exact addresses there too, never a network, so a client whose address changes, or that comes from a pool, such as an office's or a VPN's, is refused, loudly and with its new address logged, until that address is listed. `shell-gate reload` applies a changed `allow_from` with no restart, as described in [configuration.md](configuration.md#applying-a-change).
- **The layer enforces it itself,** so it holds whatever the gate machine's firewall does, and the layer's own tests can check it. A firewall is the engineer's own choice: these docs do not cover it, and the layer never changes it.
- **Clients connect to the layer directly.** `allow_from` and the log are only as good as the address the layer sees, so no reverse proxy or load balancer that ends the connection sits in front of it. Behind one, every request would come from the proxy's own address, which `allow_from` refuses unless the engineer lists it, and once listed, every client behind it would look the same. A load balancer that passes the TCP connection through unchanged, keeping the client's address, works like a direct connection. TLS, when on, ends in the layer itself.

### TLS

TLS is a required choice, with no default: `tls: disabled`, or a certificate and its key. Leaving it out stops startup, so nobody runs plain HTTP without having chosen it.

```yaml
listen:
  tls:
    cert: keys/tls_cert.pem
    key: keys/tls_key.pem
    warn_after_days: 30         # optional; 30 when left out, from 1 to 365
```

- **Why it matters even inside a laptop:** another VM on the same virtual network can pretend to be the laptop's address, read the requests and take the bearer token. Libvirt's default network does not stop that. Root on the laptop can read everything anyway, so TLS does not protect against them.
- **`tls: disabled` is safe** on a loopback address, such as `127.0.0.1` or `::1`, or on a VM network where every VM is yours. The docs say so plainly.
- **`tls: disabled` is never safe on a server reached over a network the engineer does not own,** such as the internet: every bearer token, argument and job output crosses it in plain text. The layer cannot tell such a server from its listen address, which on a cloud server is a private one like a VM network's. So whenever TLS is disabled on any address but a loopback one, startup warns, on the console and in the audit log, and carries on: `TLS is disabled on 10.0.1.5: every token and job output crosses the network in plain text. This is safe only on a network where every machine is yours.`
- **TLS works from the first release.** `shell-gate tls init` creates a certificate for the listen address, and for every name given with `--name`, and writes it to `keys/tls_cert.pem`, with its private key in `keys/tls_key.pem`, in the same `keys/` folder as the SSH keys, next to the configuration file in use. It never writes `config.yaml`: it prints the lines to add there, `cert` and `key` as above, whose paths are relative to the configuration file. The certificate is self-signed and valid for 825 days, the longest a TLS server certificate may be valid for macOS to accept it, whoever issued it, so a client that checks certificates through macOS's trust store accepts it too. Why it is 825 days is planned for the user documentation, beside the steps for trusting the certificate.
- **The certificate can sign nothing else.** It is a leaf certificate, never an authority: `CA:false`, digital signatures as its only key usage, server authentication as its only extended key usage, the listen address and each `--name` as its names, and a subject and authority key identifier, which strict TLS libraries ask for. A client trusts it through `NODE_EXTRA_CA_CERTS` or a trust store, for every connection that client makes, so it vouches for the gate alone: a copy of `tls_key.pem` can pretend to be the gate, but cannot sign a certificate for any other site.
- **TLS 1.3 only.** The layer refuses an older version during the handshake. TLS 1.3 has no cipher suite to choose or weaken, and every connection gets forward secrecy, and the TLS libraries clients are built on, such as Node.js's, Rust's and Electron's, all speak it.
- **A certificate names every address clients use.** A client checks the certificate against the address it connects to, so on a server whose clients use a public address or a DNS name, those are given with `--name`, once each, such as `shell-gate tls init --name gate.example.com --name 203.0.113.7`. The listen address is always named too. `tls init` prints every name the certificate holds.
- **The private key is readable only by its owner,** like the SSH keys, and startup refuses it otherwise. `tls init` writes it that way, and the advice to keep `keys/` out of backups and syncing covers it too. The certificate holds no secret, so anyone may read it.
- **Renewing means running `tls init` again,** such as after the `listen` address changes or when the certificate gets old. It shows the files it is about to replace, and the names the new certificate will hold, and waits for a yes, and it is logged like the first run. It keeps the current certificate's names unless `--name` gives new ones, so renewing never drops a name quietly. It ends by saying to run `shell-gate reload`, which serves the new certificate with no restart, as described in [configuration.md](configuration.md#applying-a-change). Every client then has to trust the new certificate.
- **Startup checks the certificate:** an expired one, or one that does not name the listen address, stops startup, naming the problem and `tls init`.
- **A certificate that can sign others gives a warning, and the server carries on.** One placed by hand may be an authority, `CA:true`, or have a key usage that allows signing certificates, such as one made with `openssl req -x509` and OpenSSL's default settings. Startup and `reload` say so on the console and in the audit log, such as `the TLS certificate is an authority: a copy of its key could sign a certificate for any site its clients visit; tls init makes one that cannot`, and carry on. A certificate placed by hand is the engineer's choice; the warning makes sure it is never one made by mistake.
- **Startup warns when the certificate is older than `warn_after_days`,** counted from the date it was made, 30 days unless set otherwise, from 1 to 365. The warning goes to the console and the audit log, such as `the TLS certificate is 45 days old, past warn_after_days 30; run shell-gate tls init to make a new one`, and startup carries on. A certificate renewed often limits how long a copied key stays useful.
- **`tls init` is the documented way to make the certificate,** on a server as on a laptop. Any certificate that passes the startup checks works too, such as one from a company's own authority that names the listen address, or one moved from another gate machine, and every client has to trust whichever is used. A certificate from a public authority, such as Let's Encrypt, is not supported: it names a DNS name and not the listen address, which startup refuses, and it is renewed every few months by a tool outside the layer, which the layer does not pick up until someone runs `shell-gate reload`. Supporting one is on the [roadmap](../roadmap/authority-certificates.md).
- **How each client trusts the certificate is planned for the user documentation,** one entry per client it covers, since each reads trusted certificates its own way: `NODE_EXTRA_CA_CERTS` for clients built on Node.js, such as Claude Code, and the system's or the editor's own trust store for others.

### Tokens and targets

- **Every MCP request carries a bearer token,** one per client, as described in [mcp-interface.md](mcp-interface.md). A request without a valid token is refused and logged.
- **Only the gate machine talks to the targets.** The agent has no network path to the targets reached over SSH.

## Running the server

`shell-gate serve` runs the server in the foreground, in a terminal. To keep it running, the docs give one short service file for each system. The layer never installs one itself.

- **Always as its own user, never as root:** the engineer's own on a laptop, and a dedicated user on a server, as below. The keys, the configuration and the storage belong to that user, and startup refuses to run as root: `shell-gate must not run as root`.
- **On a server, a dedicated user,** such as `shellgate`, that nobody logs in as for their own work. People reach it through SSH or `sudo -u`, as described in [approvals.md](approvals.md#commands-on-the-gate-machine), so the audit log names who acted, and the keys stay apart from every person's own account. A guide planned for the user documentation gives the steps. This is guidance: the layer cannot tell a dedicated user from a personal one, and refuses only root.
- **A server's admins are trusted,** as other users of a laptop are: everyone with root or `sudo` there can reach the keys, and no check on file modes could stop them, while users without root are kept out by ordinary permissions. The layer belongs only on a server whose admins the engineer would trust with the keys.
- **Restarting it never stops a `self` command.** Under systemd, the layer starts each `self` command in a scope of its own, as described in [wrappers.md](wrappers.md#the-self-wrapper), so the unit below needs no setting for it. On macOS, a command in its own process group outlives the LaunchAgent anyway.
- **Started at login on a laptop, or at boot on a Linux server as below, and restarted if it crashes,** nothing more. Limits, sandboxing and the like are the engineer's own choice.
- **On a Linux server, started at boot through lingering.** Nobody logs in as the server's dedicated user, so a user unit would never start. An admin runs `loginctl enable-linger shellgate` once, and the same unit below, in that user's `~/.config/systemd/user/`, then starts at boot. Lingering also keeps the user's own systemd manager running, which the `self` wrapper needs to give each command its own scope.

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

Stopping the MCP server on the gate machine cuts the agent off completely. There are no SSH credentials on the agent's machine to revoke.

It never stops a command that is already running: every command runs detached, and the next start follows it on. The person stops one, or all of them, with `shell-gate cancel` on the gate machine, as described in [mcp-interface.md](mcp-interface.md#stopping-a-job-from-the-gate-machine).

## What a target trusts

The target server trusts whatever arrives with the gate machine's SSH key. That is safe only while the layer is the one using that key on the agent's behalf, which is why every check happens in the layer before anything is sent over SSH.

On a server, the keys and every other secret of the layer sit on a machine reachable from the internet, guarded by the trusted IPs, `allow_from`, the token and TLS, and by the server's own upkeep. Whoever takes over the server holds every target, as with a stolen laptop. Each target's `from=` names the server's fixed address, so a copied key works from nowhere else, as described in [targets.md](targets.md#the-user-on-an-ssh-target).

## Where the code lives and where it runs

The engine is installed on the gate machine from PyPI, as described in [project-setup.md](project-setup.md#installing). Packs come from their own repositories and reach the gate machine's `commands/` only through `shell-gate pack`, which a person runs after reviewing what arrives, as described in [commands.md](commands.md#installing-a-pack). The agent may work on the code of this repository or of a pack on its own machine, but nothing it changes there reaches the gate machine until a person installs it. That review step is what keeps rule 4 in [README.md](README.md) true: the agent can never write to the gate machine's copy of `commands/`, with the exceptions named after the [ground rules](README.md#ground-rules).
