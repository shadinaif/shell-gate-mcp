# Decisions

Each entry records what was decided and why. It also records what was rejected, where something was weighed, and, where something is set aside for later, where it sits on the roadmap. Entries are grouped by topic, and each states the current decision: when a decision changes, its entry is rewritten, and git history keeps the earlier wording and when each change was made.

## Scope and records

### 1. Every decision lives in this repository

- **Decision:** all decisions and rules are written in `docs/architecture/`. Nothing lives only in a chat or an assistant's memory. This file holds the current decisions only: when one changes, its entry is rewritten in place.
- **Why:** memory can be lost. The repository keeps the full record, with its history. A file that keeps reversed decisions beside the current ones leaves the reader to work out which one holds.
- **Rejected:** keeping a reversed decision in place, marked as superseded; a date on each entry, which reads as the day it was decided for text rewritten since.

### 2. Work for after the first release lives in `docs/roadmap/`

- **Decision:** features and tasks set aside for later each get a file in `docs/roadmap/`, with what they are, why they wait, and any design discussed so far. A roadmap entry is not a decision: when one is picked up, its decisions go into the architecture docs and this file, and its roadmap file is removed.
- **Why:** an idea set aside must not be lost, and must not be mistaken for something decided.

### 3. This repository is the engine; packs live in their own repositories

- **Decision:** nothing in the engine is tied to one kind of server: a command runs whatever its definition says, on any server the layer can reach over SSH, or on the gate machine itself. This repository holds the engine and its docs only. Command packs, such as one for LXD or one for `git`, live in their own repositories and are installed with `shell-gate pack`. These docs use `lxc` and `git` only as examples, and hold no setup details, tasks or open questions about them.
- **Why:** the commands are data, so the same engine manages any server once its commands are written. Anything specific to one kind of server would tie the engine to that server and age with it. A pack's author knows their tools; the engine does not need to.
- **Rejected:** shipping packs in this repository; treating LXD as the setup the engine is built around.

### 4. Skills that use the gate are out of scope

- **Decision:** this repository holds no skills and no rules for them. A skill that uses the gate for a task, such as a backup, can combine any packs and lives wherever its author keeps it. Every step it takes is an ordinary `run_command` call, checked by the layer.
- **Why:** a skill is the agent's side of the work, and the layer only ever sees the calls it makes. A task often spans several packs, so tying a skill to one pack, or to the engine, would give it the wrong home.
- **Rejected:** skills shipped with the engine; skills tied to a single pack.

## Topology and platform

### 5. The layer runs on the laptop or on a server, and nothing of it is installed on a target it reaches over SSH

- **Decision:** the MCP server runs on a Linux or macOS machine the engineer controls, where the SSH keys are: the engineer's laptop, with the agent's client in a VM on it, or a Linux server that the clients reach over the network, public or private. It runs commands on the targets over SSH, and nothing of it is installed on them. The gate machine is a target only when the engineer defines `self`, as decision 71 says, and the agent reaches it only through the MCP endpoint, never through a shell. The docs describe both setups. Who may reach a server over the network, such as a list of trusted IPs in front of it, is operations work outside the project.
- **Why:** the agent gets no network path at all to the targets reached over SSH, and nothing of shell-gate's has to be installed on them. Little in the design depends on which machine runs the layer: a laptop with a VM needs no server, and a server keeps jobs and approvals going while the laptop is closed.
- **Trade-off accepted:** on a server, every target's key, the TLS key, the channel tokens and the client token hashes sit on a machine reachable from the internet, guarded by the trusted IPs, `allow_from`, the token and TLS, and by the server's own upkeep, which is operations work. Whoever takes over the server holds every target, as with a stolen laptop. A server's fixed address makes each target key's `from=` exact, so a copied key works from nowhere else.
- **Trade-off accepted:** with the layer on a server, the agent's client may run directly on the engineer's laptop, as the engineer, with no VM. It can then reach the server through the engineer's SSH login, and with it everything the layer can. The layer cannot see where the agent runs, so this is named after the ground rules as a setup the engineer chooses knowingly, and a guide planned for the user documentation gives the setups that avoid it: a VM, or a separate user on the laptop that does not hold the login.
- **Rejected:** running the layer on each target server, reached through an SSH tunnel from the laptop: the tunnel rides the engineer's SSH login, so the agent would reach the machine it works on through a shell login, and every target would carry a copy of the layer, where targets carry nothing of it; a server only, which drops a setup that works without one; the laptop only; requiring the agent to run in a VM or as another user, a rule the layer cannot check; leaving that advice to the user documentation alone, where a reader of the architecture would not see the risk; target keys kept off the server, in a hardware module or an agent elsewhere, which redesigns every SSH connection and makes every job depend on that module.

### 6. The first release runs on Linux and macOS

- **Decision:** the first release supports Linux and macOS. On any other system, startup refuses before any other check. The docs cover the laptop setup on both, and the server setup on Linux only: wherever they say "server" for the gate machine, they mean a Linux server. A Mac run as a server works, but the docs give it no service file or steps.
- **Why:** several guarantees rest on Unix behaviour that both systems share: owner-only file permissions, `sudo -u` and `bash` for the `self` target, and the network reasoning behind `allow_from`. Supporting macOS costs docs, setup scripts and testing, not a new design. A server reached over the network is a Linux server in practice, so a macOS server would add a second service file and set of steps that few would use and the project has no Mac to try by hand. Running half-checked on a system the layer was not built for would break "nothing silent".
- **Rejected:** documenting macOS as a server too, with a LaunchDaemon and its own steps; running the layer in Docker, whether to cover other systems or to deploy on a server, with Docker Engine or Docker Desktop alike: Docker writes its own firewall rules, so a published port is reachable even where the host's own firewall, such as `ufw` or the rules that keep the trusted IPs, should block it; anyone who can run `docker` on the machine can read the keys inside the container; a `self` target becomes the container, not the machine, and restarting the container stops every command in it; and the layer, which never listens everywhere, would need the host's network, since the container's own address can change with every run. Docker Desktop, on a laptop, adds three more: it usually shows the server Docker's own gateway address instead of the agent's, so `allow_from` stops meaning anything; mounted keys and configuration carry permissions it only imitates, so the owner-only checks say nothing true about the real files; and it needs a paid licence for larger companies.
- **Roadmap:** Windows, which would reopen the design of the `self` target, the quoting for SSH and the permission checks, in [windows.md](../roadmap/windows.md).

### 7. In the laptop setup, the docs use UTM on macOS, and the VM gets a fixed address on both systems

- **Decision:** for the laptop setup, the macOS docs use UTM as their main example, with Parallels and VirtualBox covered briefly. The `allow_from` reasoning applies on macOS as on Linux. On both systems the docs tell the engineer to give the VM a fixed address.
- **Why:** UTM is free and uses Apple's own VM network. macOS, like Linux, accepts traffic for its own addresses on any network card, so `allow_from` is just as necessary there. An exact address in `allow_from` locks out a VM whose address changes, so the address must not change.
- **Rejected:** a macOS example built on a paid VM tool; leaving the VM's address to chance.

### 8. The server runs as the engineer's user on a laptop and a dedicated user on a server, with a service file, never as root

- **Decision:** `shell-gate serve` runs in the foreground. The docs give a systemd user unit for Linux and a LaunchAgent for macOS, each starting the server at login and restarting it if it crashes; the layer never installs them. Startup refuses to run as root. On a server, the docs recommend a dedicated user, such as `shellgate`, that people reach through SSH or `sudo -u`; the layer checks nothing about it beyond refusing root. On a Linux server, the same user unit starts at boot once an admin turns on lingering for that user, `loginctl enable-linger shellgate`.
- **Why:** the keys, the configuration and the storage belong to the user the server runs as, so the server has no reason to hold more rights than that user, and a root server would put every target's key behind one mistake. On a server shared by several people, a dedicated user keeps the keys apart from each person's own account, and reaching it through `sudo` lets the audit log name who acted; the layer cannot tell a dedicated user from a personal one, so it is guidance, not a check. Lingering starts a user unit with no login and keeps the user's systemd manager running, which the `self` wrapper's `systemd-run --user --scope` needs, so one unit file serves both setups. A file to copy keeps the server running without the layer touching the system's service setup.
- **Trade-off accepted:** other local users are trusted. The layer checks that files holding secrets can be read only by their owner, but not who can write to its files, so another local user, or a service running as one, could change `config.yaml` or a pack. On a server, that trust covers everyone with root or `sudo` there, whom no check on file modes could stop, while users without root are kept out by ordinary permissions; the engineer runs the layer only on a server whose admins they would trust with the keys.
- **Rejected:** a system-wide service running as root; the layer installing its own service; a system unit with `User=` on a server, which starts no user manager, so `systemd-run --user` fails and a restart of the server would stop every `self` command; on a server, refusing files and folders that a group or other users can write to, which leaves the admins, the users that matter there, unchecked.

## The MCP server

### 9. MCP, not a command-line client run through Bash

- **Decision:** the agent reaches the layer as an MCP server. Every command runs as a job with an id, and the agent follows a job that has not ended with that id.
- **Why:** job ids give the agent the output of long commands in steps, while they run, without a single long tool call. MCP also gives typed tool schemas, and works from any MCP client, including those that have no shell.
- **Rejected:** a small CLI that the agent runs through its shell tool in the background. It would have given live output and pipes, but job ids cover the same need inside MCP.

### 10. One MCP server

- **Decision:** one server exposes every tool.
- **Why:** one process, one whitelist, one log and one set of client tokens, and one place for every job. Several servers on the same gate machine with the same SSH keys would add no security.
- **Rejected:** one server per group of tools. A second server is justified only by a second environment with its own keys.

### 11. The MCP server listens on one address of its own machine

- **Decision:** the `listen` section requires an `address` on one of the gate machine's own network interfaces, never one that listens everywhere, and takes a port that defaults to 8750. On a laptop it is the address on the VM network, a private one meant for the VM, never the laptop's address on the Wi-Fi or another outside network; on a server it is an address the clients reach over the network, possibly from the internet, guarded by the trusted IPs, `allow_from`, the token and TLS, with the same checks. A taken port stops startup.
- **Why:** on a server whose provider maps a public address to a private one, `address` is the private one, the only one on its interface, and clients use the public address or a DNS name, so the startup checks hold there unchanged.
- **Rejected:** a default listen address; picking another port when one is taken.
- **Roadmap:** a setting for the address clients use, in [client-address.md](../roadmap/client-address.md).

### 12. An address not yet on an interface is waited for, up to `address_wait_min`

- **Decision:** an address not yet on any interface, such as a VM network that comes up after the server starts, is waited for: once every other check has passed, startup says so once and looks again every few seconds for up to `listen.address_wait_min` minutes, 5 by default and from 1 to 60, then starts, or refuses naming the address and the addresses it found.
- **Why:** on a laptop, a server started at login often finds no VM network yet, and waiting in one process starts it once the network appears, the same way from a terminal or a service, while a limit still makes a mistyped address fail loudly.
- **Rejected:** refusing at once and leaving the service manager to retry, which runs every startup check and connects to every target again each time, and gives up under systemd's start limit; waiting with no limit, which hides a mistyped address.

### 13. A loopback address is allowed for development and testing, with a warning

- **Decision:** a loopback address on one of the gate machine's interfaces, such as `127.0.0.1` or `::1`, for a client on the gate machine itself, is allowed for development and testing, and startup warns about it on the console and in the audit log.
- **Why:** loopback traffic never leaves the machine, so the one risk such an address adds is a client on the gate machine itself, which the warning names every time the server starts.
- **Trade-off accepted:** a client on the gate machine that runs as the layer's own user can reach everything the layer can, and over TCP the layer cannot tell which user connects. An engineer may still want to try the server before setting up a VM, so it is allowed, never quietly.
- **Rejected:** refusing loopback addresses, which makes a VM necessary just to try the server; allowing `127.0.0.1` alone among them, which refuses addresses just as safe, since loopback traffic never leaves the machine; a rule that a client on the gate machine must run as another user, which the layer cannot check.

### 14. The `listen` check finds the gate machine's addresses with `psutil`

- **Decision:** startup lists the gate machine's network interfaces and their addresses with `psutil`, on Linux and macOS alike.
- **Why:** one widely used library gives one code path for both systems, tested once.
- **Rejected:** reading the output of `ip` on Linux and `ifconfig` on macOS, which means two parsers that break when either output changes.

### 15. Only the clients listed in `allow_from` may connect, checked at accept

- **Decision:** `allow_from` is required and lists the exact client addresses; a connection from any other address is closed as soon as it is accepted, before the TLS handshake and before any byte is read, by wrapping the listening socket's accept on Python's standard `asyncio` event loop. The firewall is outside the project: the docs do not cover it, and the layer never changes it.
- **Why:** Linux and macOS accept traffic for their own addresses on any network card, so a private address alone does not keep other machines out, and a check the layer enforces itself holds whatever the firewall does. On a server, the trusted IPs in front of it are operations work the layer cannot see or test, so `allow_from` stays the layer's own check behind them, and exact addresses keep it as strict there as on a laptop. Closing an unlisted connection at accept keeps the TLS library and the HTTP parser, the most exposed code in the layer, away from everyone but listed clients, for a few lines of code. Setting up a firewall is operations work the server does not depend on, and every system and VM tool needs its own rules and warnings.
- **Trade-off accepted:** a client whose address changes, or that comes from a pool, such as an office's or a VPN's, is refused until its address is listed, and every address of a pool it may use is listed one by one.
- **Rejected:** checking the address after the TLS handshake or in the HTTP app, which leaves both open to every address the trusted IPs let through; `uvloop` or another event loop that accepts connections in its own code, past the wrapped accept; the layer changing the firewall; a required firewall, whose silent failures, such as rules lost on reboot, make it a poor only layer; guiding a firewall step in the docs; networks in `allow_from`, such as `203.0.113.0/28`, which would match a range in the trusted IPs but admit every address in it; turning `allow_from` off on a server, which leaves who connects to checks the layer does not enforce.

### 16. A request with an `Origin` header is refused

- **Decision:** a request with an `Origin` header is refused before its token is checked.
- **Why:** an `Origin` header comes only from a browser, so refusing it stops a web page from reaching the server through DNS rebinding.

### 17. Refusals before a token is accepted are logged up to 60 a minute for each kind

- **Decision:** requests refused before a token is accepted are logged one by one up to 60 a minute for each kind of refusal, an address outside `allow_from`, an `Origin` header, and a missing, unknown or revoked token, and past a kind's cap by one line a minute saying how many more of that kind there were and from where.
- **Why:** a machine outside `allow_from`, a web page, or a machine behind a listed address with a wrong token could otherwise send refusals faster than the disk can hold them, and stop every job through "no log, no run"; a cap for each kind keeps a flood of one from hiding the details of another.
- **Trade-off accepted:** on a server, traffic from the internet that gets past the trusted IPs, such as scanners, is refused and logged one by one up to 60 a minute, about 13 MB of audit log a day, and the three caps on connections and requests together allow about 39 MB. Each listed channel's cap on answers from people not in `allowed_users` adds up to about 13 MB more, which the trusted IPs do not stop, though Telegram's and Slack's own limits on how fast a user can send usually keep it lower. The trusted IPs are what keep the network traffic away, and the growth is part of the audit log risk decision 95 accepts.
- **Rejected:** a line for every refused connection, without a limit; one cap shared by every kind of refusal, where a flood from outside `allow_from` would hide a wrong token sent from a listed address; a setting for the 60-a-minute cap, for traffic the trusted IPs should already stop; counting refusals from outside `allow_from` without logging any one by one, which hides the details of a real probe.

### 18. TLS is a required choice

- **Decision:** TLS is a required choice, `disabled` or a certificate. Startup warns on the console and in the audit log, and carries on, whenever TLS is disabled on any address but a loopback one.
- **Why:** another VM on the same network can take a token sent in plain HTTP, so the choice must be made knowingly. On a server reached over the internet, plain HTTP gives every token and job output to the networks in between, and the layer cannot tell that server from its listen address, a private one on a cloud server as on a VM network, so a warning on every address but loopback reminds without forcing a certificate on a laptop's own VM network.
- **Rejected:** plain HTTP or TLS by default; refusing `tls: disabled` on a public address, which a cloud server's private listen address hides; requiring TLS on every address but loopback, which adds a certificate step to a laptop's own VM network.

### 19. `shell-gate tls init` makes a leaf certificate valid for 825 days, renewed through `reload`

- **Decision:** `shell-gate tls init`, in the first release, writes a self-signed certificate valid for 825 days, naming the listen address and every name given with `--name`, and its key to `keys/tls_cert.pem` and `keys/tls_key.pem` next to the configuration file and prints the `tls:` lines to add; running it again renews both after a yes, keeping the current certificate's names unless `--name` gives new ones, and every client then has to trust the new certificate; `shell-gate reload` reads the renewed files again, checks them as startup does, and serves them to every new connection, with no restart; startup refuses a certificate that has expired or does not name the listen address; the private key must be readable only by its owner, as `tls init` writes it. The certificate is a leaf, never an authority: `CA:false`, with digital signatures as its only key usage and server authentication as its only extended key usage, so it can sign no other certificate.
- **Why:** a client checks the certificate against the address it connects to, which on a server may be a public address or a DNS name rather than the listen address, so `tls init` takes those names on its command line, needing no setting, and renewing keeps them. A client trusts the certificate through `NODE_EXTRA_CA_CERTS` or a trust store, for every connection it makes, so the certificate must vouch for the gate alone: a copied key can then pretend to be the gate, never another site. macOS refuses a TLS server certificate valid for more than 825 days, even one a person has chosen to trust, so a longer life would fail any client that checks certificates through macOS's trust store; the user documentation will say why the life is 825 days.
- **Trade-off accepted:** a server left running for more than 825 days with no `reload` or restart serves a certificate that has expired, and every client refuses it. The age warning asks for a renewal long before, and startup refuses an expired certificate, naming `tls init`.
- **Rejected:** a certificate valid for 10 years, which macOS refuses; a certificate that is its own authority, with which a copied key could sign a certificate for any site the client visits; startup not checking the certificate's names, which leaves a wrong name to show up only as errors in every client; a setting in `config.yaml` for the certificate's names.

### 20. A certificate placed by hand works if it passes the checks; a public authority's is not supported

- **Decision:** `tls init` is the documented way to make the certificate, on a laptop or a server, and any certificate that passes the startup checks works too, such as one from a company's own authority or one moved from another gate machine; every client has to trust whichever is used. A certificate placed by hand that is an authority, or whose key usage allows signing certificates, gives a warning at startup and at `reload`, on the console and in the audit log, and the server carries on. A certificate from a public authority, such as Let's Encrypt, is not supported in the first release.
- **Why:** a certificate placed by hand is the engineer's own, such as one from a company's authority or moved from another gate machine, so the layer warns about one that can sign others rather than refusing it, as it does for a jump host key given more; the usual way to make one by hand, `openssl req -x509` with OpenSSL's defaults, makes an authority without saying so.
- **Rejected:** refusing a certificate placed by hand that can sign others, which restricts the engineer's own choice; accepting one with no warning, which leaves the usual mistake silent; certificates from a public authority, such as Let's Encrypt, in the first release, whose name check, renewal while the server runs, age warning and root-owned key each need a design; the layer getting its own certificates through ACME, which puts a certificate client beside the keys.
- **Roadmap:** certificates from a public authority, in [authority-certificates.md](../roadmap/authority-certificates.md).

### 21. The layer accepts TLS 1.3 only

- **Decision:** the layer accepts TLS 1.3 only.
- **Why:** TLS 1.3 leaves no cipher suite to choose or weaken and gives every connection forward secrecy, and the TLS libraries clients are built on all speak it.
- **Rejected:** TLS 1.2 and up, which reaches older clients but leaves a list of cipher suites to keep in check.

### 22. Startup warns when the TLS certificate is older than `warn_after_days`

- **Decision:** with TLS on, startup reads the date the certificate was made and, when it is older than `listen.tls.warn_after_days`, warns on the console and in the audit log, naming its age, the limit and `shell-gate tls init`, and carries on. `warn_after_days` is 30 when left out, and startup refuses a value below 1 or above 365.
- **Why:** a certificate valid for 825 days, over two years, would otherwise be renewed only when it expires, and its key, if ever copied, would stay useful for all that time. A reminder at startup makes renewing a habit without stopping the gate, and the engineer chooses how often, within a year.
- **Rejected:** refusing to start with an old certificate, which would stop every job over a reminder; a fixed age with no setting; no limit on the setting.

### 23. Each client has its own named token

- **Decision:** each client has its own named token of 256 random bits, kept on the gate machine only as a hash, revoked by name, with no grace period on rotation. A token's value, or that of any `Authorization` header, is never written anywhere, the audit log, the console and error messages alike. A refused request is logged with its address and its reason, a missing, unknown or revoked token, and a revoked token by its name; an unknown token is logged with nothing of it.
- **Why:** named tokens tell the log which client acted and let one client be cut off alone. An unknown token is almost always a wrong one or an attack, and rarely a real token of another instance, such as a staging token sent to production; written down, that one would sit in a log it does not belong to, so nothing of an unknown token is kept.
- **Trade-off accepted:** a token never expires, so on a server a leaked one works from any address in `allow_from`, such as any machine behind a listed router, until it is revoked. `allow_from` holds exact addresses and revoking cuts the token off at once; expiry stays on the roadmap, and tying each token to its own addresses would not stop a token leaked from its own client's machine.
- **Trade-off accepted:** revoking a token refuses its new requests only. Its running jobs carry on, and its waiting jobs can still be approved and run; a person approves each one, and every request names the token that asked.
- **Rejected:** one shared token; storing tokens in plain text; logging a short hash of an unknown token to tell repeated attempts apart.
- **Roadmap:** token expiry, in [token-expiry.md](../roadmap/token-expiry.md).

### 24. Clients connect to the layer directly, with no proxy that ends the connection

- **Decision:** clients connect to the layer directly: no reverse proxy or load balancer that ends the connection sits in front of it, and one that passes the TCP connection through, keeping the client's address, works like a direct connection. TLS, when on, ends in the layer.
- **Why:** `allow_from` and the log are only as good as the address the layer sees, and a proxy that ends the connection puts its own address in place of every client's.
- **Rejected:** a reverse proxy in front, with `allow_from` listing only the proxy, which leaves the layer unable to tell one client from another; reading the client's address from `X-Forwarded-For` or the PROXY protocol sent by listed proxies, where a header taken from the wrong hop gives a spoofed address, and every chain of proxies needs its own tests.

### 25. The server is built on the official `mcp` SDK's low-level server, over Streamable HTTP

- **Decision:** the server uses the official `mcp` Python SDK's low-level server and the Streamable HTTP transport. `allow_from`, the `Origin` check, the token check and TLS run in front of the SDK. The server offers no OAuth discovery, so a client that would try OAuth first always sends its configured token. The transport runs stateless: no `Mcp-Session-Id`, no event store for resuming streams, and no `GET` stream, so each request stands alone and is checked by its own token.
- **Why:** the official SDK follows the spec first, and its low-level server takes the layer's own schemas exactly, with `additionalProperties: false` everywhere. Keeping access checks in front of it means no SDK code decides who gets in. A session would have to be tied to the token that opened it, and a resumable stream replays earlier messages to whoever presents the session id; the layer sends nothing on its own and asks the client nothing during a call, and `list_jobs` finds an answer lost with a dropped connection, so a session buys nothing.
- **Trade-off accepted:** a client that cancels a call in progress cannot reach it, so a cancelled `wait_job` waits out the `wait_s` it was given, at most 30 seconds. It only reads, and a job stops only through `cancel_job`.
- **Rejected:** FastMCP 2, a larger framework whose auth and middleware the layer would mostly turn off; sessions tied to the token that opened them, with resumable streams off, which leave more to build and test for nothing the design uses; writing the protocol ourselves, which means following every spec revision alone.

### 26. The project promises the MCP specification and client-neutral guidance, and no particular client

- **Decision:** the server follows the MCP specification, apart from authenticating with a fixed bearer token per client, and nothing the agent reads is written for one client. No particular client is promised, including the one the project is developed with. Clients that connect from their vendor's servers, such as an assistant's web or mobile app, are not supported.
- **Why:** how a client sends headers, passes instructions, shortens answers or times out is its own and changes between its versions, so a promise that a client works would be one the project cannot keep. A client on its vendor's servers signs in with OAuth, or with a header its vendor must allow, not with the layer's fixed token. It also connects from a network every customer of that vendor shares, which `allow_from` cannot tell apart, and every command and its output would pass through the vendor's servers. Every client the docs cover sends a fixed header, and OAuth's gain, a token that stops working on its own, is the same as token expiry, which needs no sign-in flow and no authorization server.
- **Trade-off accepted:** the specification's authorization is written for servers reached over the network, and on a server reached from the internet the fixed token is the only proof of who connects, working until it is revoked. TLS, when on, the trusted IPs in front of the server, `allow_from` and revoking a token limit that risk. The client keeps the token where the agent runs, so the agent can read it, as it could read an OAuth token.
- **Rejected:** promising named clients, even after testing them; supporting hosted clients that can send a fixed header, with address ranges in `allow_from`, which rests on a vendor's own setting and admits the vendor's whole network; supporting hosted clients through OAuth in the first release; OAuth for every client with an authorization server the engineer runs, which makes every job depend on that server being up; OAuth with an authorization server built into the layer, which puts sign-in code beside the keys.
- **Roadmap:** clients hosted by their vendors, in [hosted-clients.md](../roadmap/hosted-clients.md).

## Commands and packs

### 27. One `run_command` tool, with commands defined as folders

- **Decision:** a single `run_command(cmd=..., args={...})` tool. Each command is a folder under `commands/` with a `command.yaml`.
- **Why:** adding or changing a command must never require changing the server's code.
- **Trade-off accepted:** MCP clients' per-tool permissions cover `run_command` as a whole. Discovery goes through `list_packs()`, `list_commands()` and `describe_command()`, and the layer's execution checks are the gate.
- **Rejected:** one MCP tool per operation. It would have given each operation its own schema and its own permission rule in the client, but every new command would have meant a code change.

### 28. Arguments are always named, typed and closed

- **Decision:** every argument is named, every schema sets `additionalProperties: false` at every level, and object arguments are always typed models, never free-form: every allowed key is listed in `properties`, and startup, `pack install` and `pack update` refuse a schema that uses `patternProperties`, naming the command and the argument. An argument's name matches `^[a-z][a-z0-9_]*$`.
- **Why:** a misspelled argument must fail rather than be ignored, and a free-form object would let the agent set keys the whitelist never allowed. `patternProperties` would do just that past `additionalProperties: false`, accepting any key whose name matches, and its patterns would run on names the agent chooses. The name rule makes every argument a valid `ARG_` variable.
- **Rejected:** arguments limited to strings, integers and booleans, which would drop typed objects; `patternProperties` matched with RE2, which keeps a way to accept keys the schema never lists.

### 29. Every `pattern` in a schema is matched with RE2

- **Decision:** every `pattern` in a command's `args` schema is matched with RE2, through Google's `google-re2` package, never Python's `re`. Startup, `pack install` and `pack update` refuse a pattern RE2 cannot compile, such as one with a lookaround or a back-reference, naming the command and the argument.
- **Why:** a pattern is written by a pack's author but runs inside the server, on text the agent chooses, up to the size limit on `args`, so a pattern that backtracks, such as `^([a-z]+)+$`, could keep the layer busy for minutes and stall every client and every job it follows, the risk decision 111 refuses for search. RE2 never backtracks, so a match takes time in proportion to its input whatever the pattern, and the schema stays where it is: the agent still reads it through `describe_command`, and a value that does not match is still an error it can fix. RE2 also reads `\d` and `\w` as ASCII, as the JavaScript patterns JSON Schema is written for do, where Python's `re` lets `^\d+$` accept digits from other scripts.
- **Rejected:** Python's `re`, which has no time limit; the `regex` package with a time limit per match, which still blocks the server up to that limit on every call; checking the schema in a separate process, which starts a process on every call; moving patterns into validators, which hides the allowed form from the agent, turns a mistyped value into a denial, and needs a validator on every command; accepting it because the pack is trusted, which leaves an honest mistake in a pattern open to an agent looking for one.

### 30. `args` and every request have a size limit, checked after the token

- **Decision:** a `run_command`'s `args` may be at most 64 KB as compact JSON, or `limits.max_args_kb`; a pack or a command may set a lower limit, never a higher one, and the engineer may set any limit for a pack or a command through `command_overrides.max_args_kb`. The server refuses any request larger than 1 MB, or `limits.max_request_kb`, before it reaches the MCP SDK, counting the body as it arrives, and only after the token is accepted, so a request without a valid token is refused with its body unread; an oversized request is logged with the token's name and its size, never its body. Since `args` can never pass that limit, startup and `reload` refuse a `limits.max_args_kb` or an override above `limits.max_request_kb`, naming both.
- **Why:** a size limit keeps any argument within reasonable bounds for the audit log, a validator's input and a target's command line, and the request limit keeps anything oversized from reaching the server's handlers at all. Checking the token first means only a client holding one can make the layer read a body.
- **Rejected:** size limits left to each pack's schema, which a pack may not set; a pack or a command raising the instance's limit on its own, which only the engineer may do; allowing a `max_args_kb` above `max_request_kb`, which `args` could never reach.

### 31. A command receives every value as text

- **Decision:** a command receives every value as text: a string as it is, an integer in decimal, a boolean as `true` or `false`, in `exec` placeholders and `ARG_` variables alike, and an array or an object as compact JSON in its `ARG_` variable only. An `exec` placeholder names a required string, integer or boolean argument. A string anywhere in `args` that holds a NUL character or a lone surrogate, such as `\ud800`, is refused at the schema check as an error, naming the argument and the character, before the validator, the log entry and any approval.
- **Why:** one fixed way to write each type means a pack behaves the same on every gate machine, and JSON is the one form a script can read back exactly. An array spread over several `exec` elements could slip in an item that reads as an option, so lists go to scripts, which can check each item. No command line can carry a NUL, and a lone surrogate cannot be written as UTF-8, to a command line or to the audit log, so refusing both before anything else sees them means the value the validator and the person checked is always one that can run.
- **Trade-off accepted:** on every target the values travel in the command line, the SSH command on an SSH target and `/bin/sh -c` on the gate machine, which Linux caps at 128 KB for the whole line, and `shlex.quote` can make a value up to five times longer. A very large `args`, or a limit raised by an override, can then fail at the target, loudly and before anything runs. While the shell that parses it starts, other users of the target, or of the gate machine for a `self` target, can briefly see the values in `ps`. Values are small in practice, and moving them off the command line would change how the wrapper starts every command.
- **Trade-off accepted:** a value that starts with `-` reaches a command as an option if the pack's schema and validator allow it, in an `exec` slot or a script alike. Keeping it out is the pack's job; the engine adds no rule of its own, since a pack is trusted as a whole, or not installed.
- **Rejected:** the engine refusing any value that starts with `-`; requiring a pattern or a list of values on every string slot; putting `--` before the slots, which some programs do not understand; an array placeholder in `exec` that expands to one element per item; leaving a NUL or a lone surrogate to each pack's schema patterns, which a pack may forget and RE2 cannot reliably match, and which leaves the audit log write to fail; carrying such values encoded, such as in base64, which every script would have to decode.

### 32. Command names are dotted paths that start with a namespace

- **Decision:** a command name is a dotted path. The first part is the namespace, every part in between is a group folder, and the last part is the command: `lxd.snapshots.create` lives in `commands/lxd/snapshots/create/`. Every command has a namespace. A dot is never the first or the last character, two dots never follow each other, and `_.` is refused. Every part starts with a lowercase letter, so a command name never starts with `_`. A folder is either a command or a group, never both.
- **Why:** namespaces let command packs sit side by side without name clashes, and groups keep a large pack organised. Mapping names one-to-one to folders means the name alone says where a command lives.
- **Rejected:** names without a namespace; folders that are both a command and a group.

### 33. Every namespace is a pack, with a `pack.yaml`, holding only folders and regular files

- **Decision:** each namespace folder is a command pack and holds a `pack.yaml` with its name, version, description, authors, license and, optionally, a homepage. The name must equal the folder's name. The only `_` folder a pack may hold is `_helpers/`. A pack holds only folders and regular files with a single hard link, never a symbolic link.
- **Why:** a pack is meant to be shared and installed as a whole, so it needs a name and a version people can pin and report. A link would let a pack's script or validator be a key or any other file outside the pack.
- **Rejected:** packs without a metadata file.

### 34. A person installs a pack from a pinned source

- **Decision:** a person on the gate machine installs, updates and removes packs with `shell-gate pack`; the agent never gets a tool for it. A pack comes from a git repository at a tag or a commit, or from a local path to a repository, recorded as its full path, always named with `#<pack name>`. Branches are refused, a tag is recorded as its commit, and a commit is given by its full 40-character id, a shortened one refused. A local path is copied as it is on disk, with no git.
- **Why:** an installation must be repeatable and checkable.
- **Rejected:** installing from branches; a shortened commit id, which git cannot fetch on its own; a local path recorded as typed, which `pack update` reads from wherever it runs; refusing a relative path; a relative path read from the configuration file's folder.

### 35. A pack repository holds each pack in a folder of its name, listed in `pack-catalog.yaml`

- **Decision:** a pack repository holds each of its packs in a folder of that name at its root, and a required `pack-catalog.yaml` there whose only key, `packs`, lists them; `#<pack name>` must be listed, and only that folder is installed. Tests, CI, a README, a license and anything else that does not run stay in the repository.
- **Why:** a pack's tests and documents are its repository's concern, so only what runs reaches the gate machine, and one named folder per pack makes an install the same for a repository of one pack or many; the catalog says plainly which packs a repository offers.
- **Rejected:** a pack at the repository's root, or a subfolder named only when there are several, which leaves nowhere for the repository's own files; a README, a license or a `_tests/` folder inside the pack folder; an installer that copies only what runs from a mixed folder.

### 36. Git fetches a pack with its risky features forced off

- **Decision:** installs and updates from a git repository are fetched into a staging folder by git with its risky features forced off with `-c`, whatever the person's git configuration says: only HTTPS and SSH URLs, no submodules, no LFS or other filters, no hooks, and only the one commit, fetched shallow; when the server refuses to fetch a commit by its id, the layer fetches the repository's branches and tags instead, checks that the commit is among them, and says so in its output and in the audit log.
- **Why:** a repository is untrusted until its review, and git can do more than copy files, so what it may do while fetching is fixed by the layer, as the SSH options are, while the person's credentials still reach a private repository. A shallow fetch of one commit is only about speed, so falling back to a full fetch changes nothing the review relies on.
- **Rejected:** git run with the person's configuration as it is, which may follow submodules or run filters before any review; git run with no configuration at all, which loses the person's credentials for a private repository; a size limit on what is fetched, which the person watching the install already sees; always fetching the whole repository, which slows every install for the servers that refuse a fetch by id; failing an install when the server refuses one, which leaves a pinned commit unusable on such a server.

### 37. A pack name already taken is refused, never renamed

- **Decision:** installing a pack whose name is already taken is refused, naming the installed pack that holds it; an installed pack is never overwritten by a different one.
- **Why:** pack files write full command names, such as `lxd.apt-upgrade` in a usage list, so renaming a pack makes every name it writes go stale unless the installer rewrites them, and an installer that rewrites code changes what was reviewed. A clash is rare, and a fork with its own name covers it.
- **Rejected:** installing a taken name under another name, such as with `--as`, whether by rewriting the names, which changes code after it was reviewed, or with names relative to the pack, which changes usage lists and `LAYER_COMMAND`.

### 38. `packs.lock` records every pack, and a pack from git must match its hash

- **Decision:** `commands/packs.lock` records every pack's source, commit, version and hash, and a pack installed from git must match its hash or the server refuses to start; local packs are marked as local and skip that check. While the server runs, a pack whose folder and lock entry disagree, such as a folder copied in or deleted by hand, is refused, and so are its commands. Every audit entry records the pack's name and version and a hash of the whole pack folder.
- **Why:** edits to an installed pack must not run unnoticed.
- **Rejected:** a lock file that is strict for local packs too.

### 39. An install or update is checked and reviewed before a yes

- **Decision:** a pack fetched for an install or an update passes every startup check, except the free port and the storage lock that only starting a server needs, together with the rest of `commands/` and the configuration, or is refused with every problem listed. It is then summarised with the safety-relevant changes and with what the pack can reach, its `validator_env` included, shown as a full diff, and applied in one step only after a yes.
- **Why:** installing a pack is where trust in its author is given, so that moment needs a real review.
- **Rejected:** updates without a built-in review.

### 40. A pack that a local override names cannot be removed

- **Decision:** `shell-gate pack remove` refuses while any local override names the pack or one of its commands, and lists every such override to delete first.
- **Why:** startup refuses an override that names something that does not exist, so that a misspelled override can never quietly do nothing. Removing the pack anyway would leave the server unable to start, far from the step that caused it.
- **Rejected:** removing the pack and warning about the leftover overrides; deleting the overrides along with the pack, which would change the person's own configuration without asking.

### 41. `command.yaml` names the script and the validator

- **Decision:** a command names its script in `script` and its validator in the optional `validate` field, each a plain file name inside the command's own folder. A named file that does not exist stops startup, and so does any file in a command folder other than `command.yaml` and the files it names.
- **Why:** with fixed file names, a deleted or misspelled validator makes a command quietly run with no validation, and a validator copied into the wrong folder starts checking a command nobody chose. Named files make every such mistake fail loudly, and `command.yaml` alone tells what a command runs and what checks it.
- **Rejected:** fixed file names such as `run.sh` and `validate_args.py`; naming one file and finding the other by a fixed name.

### 42. A command's execution is `manual` or `auto`, and the engineer can override it either way

- **Decision:** `command.yaml`'s `execution` is `manual`, which waits for a person to approve it, or `auto`, which runs as soon as the agent asks. The instance configuration's `command_overrides` holds one sub-section per kind of override, `execution`, `targets` and `max_args_kb`. `execution` sets `manual`, `auto` or `disabled` for a whole pack or a single command; a command's entry beats its pack's, which beats the pack's own `command.yaml`. An override can switch a `manual` command to `auto` as well as the other way round. `disabled` exists only as an override. `list_commands()` and `describe_command()` show the agent only the effective execution. The audit log records whether an override set it, and `pack update` lists every override that changes what the new version's author chose.
- **Why:** `manual`, `auto` and `disabled` say plainly how a command runs. The gate machine is the engineer's, and the configuration file lives where the agent can never write, so the engineer decides how each command runs; making every change visible to the person keeps that decision from going unnoticed. The agent behaves the same whoever set the execution, so telling it would cost tokens on every listing for nothing.
- **Rejected:** overrides that can only make a pack stricter; no overrides at all; a section named `restrictions`; the values `approve` and `off`, which each read the wrong way; showing the agent which commands an override changed.

### 43. `timeout_s` is optional, with an instance default of 600 seconds

- **Decision:** `timeout_s` is optional in `command.yaml`. When it is left out, `defaults.timeout_s` in the instance configuration applies, or 600 seconds when that is not set. A command's own value always wins.
- **Why:** most commands do not need a limit of their own, and repeating one in every `command.yaml` hides the few that do. Ten minutes covers listing, restarting, snapshots and pulls with room to spare, while a hung command is killed instead of lingering for an hour. A longer limit then appears only where a `command.yaml` asks for it.
- **Rejected:** a required `timeout_s` in every `command.yaml`; no default limit; an hour, which lets a hung command hold on for too long.

## Validation

### 44. Validators run as separate processes and only accept or reject

- **Decision:** a command's validator, the file its `validate` field names, runs as a subprocess on the gate machine, as the layer's own user, with the arguments as JSON on standard input. Exit 0 accepts; anything else denies, with stderr as the reason. A validator never modifies arguments. It runs after every check that needs no pack code, such as the pack's lock entry, `disabled`, the schema and the target, so it never runs for a request that would be refused anyway.
- **Why:** edits to a local pack apply without a restart, a buggy validator cannot crash the server, and the log always shows exactly the arguments that ran. A validator, and every helper it imports, can then read every key and token and change the audit log, so the install review says that installing a pack trusts its author with the whole gate.
- **Rejected:** importing validators into the server process; letting validators rewrite arguments; running validators as a separate low-privilege user: a validator is part of its pack, and a pack is trusted as a whole or not installed at all.

### 45. Validators run with `python -B`, and a pack holds no compiled Python

- **Decision:** a validator runs with `python -B`, so that no `.pyc` is ever written into a pack. Startup, `pack install` and `pack update` refuse a `__pycache__/` folder or a `.pyc` file anywhere in `commands/`.
- **Why:** Python writes compiled files beside the helpers it imports, which would change the pack after its review and break its hash, and it loads a compiled file in place of its source, which no review shows; compiling small helpers on every call costs milliseconds.
- **Rejected:** compiled files kept in a folder of the layer's own through `PYTHONPYCACHEPREFIX`, a second place code runs from that no hash covers; leaving `__pycache__/` out of the hash and the folder rules, which loads compiled files that were never reviewed.

### 46. A validator's denial reason is the last 4 KB of its stderr

- **Decision:** a validator's denial reason is its stderr's last 4 KB, or `limits.validator_stderr_kb`, at most 10240, with a marker saying how many bytes came before, kept as the layer reads it.
- **Why:** everything else the layer sends is bounded, and a denial reason is kept to the end of stderr, where a traceback's cause usually is, with a setting for an engineer who wants more.
- **Trade-off accepted:** within its limit, a validator's stderr reaches the agent as the denial reason as it is, so a crash shows the agent a traceback with gate machine paths. The agent cannot reach the gate machine, so paths give it nothing it can use, and the full text helps it explain the problem to the person.
- **Rejected:** a validator's stderr with no length limit, which a validator printing in a loop until its timeout turns into megabytes in the answer and the log; keeping the first part of a long stderr, where a traceback's cause is at its end.

### 47. Validators run with the layer's own Python, and import only the standard library, their helpers and the guard

- **Decision:** a validator runs with the layer's own Python, and may import the standard library, its namespace's helpers and the `UsedBy` guard; nothing else is promised, and a pack installs no packages of its own.
- **Why:** the layer's own Python is 3.12 or newer on every gate machine and can import the guard, so a pack's validators behave the same everywhere, and a pack installs no code from outside its own folder.
- **Rejected:** the system's `python3`, whose version differs on every gate machine and may be missing on macOS; promising the libraries the layer itself installs, which would tie every pack to the layer's own dependency choices; a pack shipping copies of other libraries in its `_helpers/`.
- **Roadmap:** pack dependencies, in [pack-dependencies.md](../roadmap/pack-dependencies.md).

### 48. One validator per command; each namespace has its own helpers

- **Decision:** each command has its own validator. Reusable code lives in `_helpers/` at the root of each namespace, such as `commands/lxd/_helpers/`, as an importable package, and nowhere else. A validator's `PYTHONPATH` points at its own namespace, and no namespace may use another's helpers, which a pack's own tests can check. Usage lists name commands by their full dotted names, all from the helper's own namespace.
- **Why:** each command's rules stay in that command's folder, while common logic is written once. A command pack must be self-contained, so that copying its folder brings everything its commands need; the pack is recognized once `packs.lock` has its entry. Full names match `LAYER_COMMAND` and the audit log, so a search finds every use.
- **Rejected:** one shared `_helpers/` for every namespace, which would make installing a pack mean merging its helpers into a shared folder where names can clash; per-namespace helpers plus a shared folder, which would break self-containment again for any pack that used it; usage lists with names relative to the namespace.

### 49. A validator gets a clean environment: `LAYER_COMMAND`, and only the variables its pack names

- **Decision:** the layer starts each validator with `env -i`, passing only `HOME`, the fixed `PATH` that commands get, `PYTHONPATH` pointing at its namespace, and `LAYER_COMMAND`, the full name of the command being validated. A pack may list, in `validator_env` in its `pack.yaml`, the names of variables from the server's own environment that its validators also get; each is passed with its value at the time of the call, and one the environment lacks is not set. The names follow `^[A-Z][A-Z0-9_]*$`; `HOME`, `PATH`, `LAYER_COMMAND` and any name starting with `PYTHON` are refused. Every install and update review lists them, and an update marks one it adds.
- **Why:** the layer already knows which command it is validating, so it says so directly, and the helper guard needs the full name to check its usage list. A server started from a terminal and one run as a service have different environments, so an inherited one would let the same validator behave differently on one gate machine, and let Python settings and the engineer's exported secrets reach pack code unseen. A pack that needs a value from the environment names it, so the person sees and accepts what is shared before anything runs.
- **Trade-off accepted:** a pack configured through a variable needs that variable in the server's own environment, which for a service means its service file.
- **Rejected:** working the command out from `sys.argv`, `__main__` or the call stack, which works but is indirect; the server's whole environment, inherited; that environment without Python's own variables, which still passes the engineer's secrets; variables named in `config.yaml` rather than in the pack, where the review would not show what a pack asks for.

### 50. Every helper keeps a checked list of the commands that use it, through a `UsedBy` guard

- **Decision:** each helper declares, at module level, the guard `USED_BY = UsedBy(__file__)`, whose class comes from shell-gate-mcp itself. The guard checks `LAYER_COMMAND` against the helper's same-named YAML list and raises if the command is missing. Startup, `pack install` and `pack update` check that every helper file contains that line, by searching its text, never by loading it, except `__init__.py`, which they refuse unless it is empty. Tests that every list is exact belong to each pack, at its author's choice.
- **Why:** when a helper is edited, the engineer must see exactly which commands the change affects. A comment would go out of date by mistake; a list the code checks cannot. The list is bookkeeping, so the name `UsedBy` says what it records, and matches the YAML file and the guard's error message. A class that ships with the engine means every pack uses the same guard, and no copy can drift. Searching the text catches a forgotten guard before the first call, without running pack code in the server. `__init__.py` runs for every command that imports any helper, so an empty one leaves no code outside a usage list.
- **Trade-off accepted:** a declaration inside a comment or in code that never runs passes the search; that is the pack author's mistake.
- **Rejected:** loading each helper to check its guard, which runs pack code in the server or needs a process of its own, and trips the guard itself, which raises when no command is running; the engine running a pack's unit tests; an `__init__.py` that may hold code, which would reach every helper's users with no usage list; a guard and usage list on `__init__.py`, which would have to list every command that imports any helper; the name `AllowedCommands`, which reads like a permission and invites trusting the list as a security boundary, while Python cannot stop a validator from loading a file on purpose and the real boundaries are the whitelist, the schema and the execution checks.

### 51. A validator may run for 5 seconds, changed for the whole instance

- **Decision:** a validator that runs longer than 5 seconds is killed and the request is denied. The engineer changes the limit for the whole instance with `defaults.validator_timeout_s`, up to 30 seconds; startup refuses a higher value. A validator gets whatever is left of `run_command`'s 30-second budget, or its limit, whichever is shorter; when the budget runs out first, the validator is stopped and the request is denied: `validator did not finish within run_command's 30-second budget`.
- **Why:** a validator decides from the arguments and local data only, so it should finish in a fraction of a second, and every `run_command` waits for it. Five seconds absorbs a slow moment; a validator that reaches it is broken. Its time counts towards `run_command`'s 30-second budget, which keeps the call clear of the MCP client's own tool-call timeout.
- **Trade-off accepted:** a limit raised close to 30 seconds can use up `run_command`'s whole budget before the job starts, and the request is then denied, though the validator was still within its limit. Choosing that limit is the engineer's concern, and the layer does not guard against it.
- **Rejected:** a limit set by each pack, whose author cannot know the gate machine it runs on; letting the validator finish past the budget and answering with a job id and a decision such as `validating`, which gives the agent an id for a request that may still be denied; a highest limit lowered so the checks and the validator always fit, which narrows the engineer's choice and still cannot leave room for a slow connection after it.

## Targets

### 52. An instance manages several targets, allowed through groups and picked by name

- **Decision:** the instance configuration defines named targets, each with a `protocol` (`ssh` or `self`), and groups of targets. A `default_group` says where commands may run, and `command_overrides.targets` sets another group for a whole pack or a single command; a command's entry beats its pack's, which beats `default_group`, and an entry replaces the group. Rules name groups only, never single targets. `run_command` takes an optional `target` by name, defaulting to `default_target`; without either, the call is refused. `describe_command` lists the targets a command may run on. Nothing is allowed until the engineer allows it, and there is no switch that allows everything. Packs and validators never see targets.
- **Why:** real work spans machines, such as `lxc` on a server and `git` on the gate machine, and the engineer must decide where each command may run. Naming a target keeps every connection detail away from the agent. Groups keep the rules organised, and a pack's author cannot know anyone's machines. Target and execution overrides both say how a pack or a command behaves on this gate machine, with the same structure and the same order, so they sit together in `command_overrides`.
- **Rejected:** one target per instance; the agent sending connection details, such as user, port and key file, which would let it choose the key the layer logs in with; a global switch that allows every target, which would sooner or later be left on; rules that mix groups and single targets; target rules inside packs; a separate `target_overrides` section.

### 53. Each SSH target has its own key, a pinned host key and forced safety options

- **Decision:** the layer uses a dedicated key for each SSH target, with no passphrase and permissions checked at startup. It runs the system's OpenSSH client with `-F none`, so no SSH configuration file applies, and sets on the command line its key, `IdentitiesOnly`, its own pinned `known_hosts` with no other source of host keys, `BatchMode`, no forwarding and no local commands. The host key is confirmed once by a person and a change is refused.
- **Why:** the layer must never log in with the owner's personal keys, hand the target the owner's SSH agent, or connect to a machine that took over a target's address. Anything else in an SSH configuration file, such as an `IdentityFile`, a `ProxyCommand` or a key in `/etc/ssh/ssh_known_hosts`, could bring back the owner's keys, run a command on the gate machine or accept a host key nobody confirmed.
- **Trade-off accepted:** the keys have no passphrase, so a copy made by a backup or a sync stays usable, as with any SSH key in `~/.ssh`. File permissions protect them on the gate machine, `restrict` and `from=` limit what a copy can do on the target, and the user documentation tells the engineer to keep `keys/` out of backups, syncing, and a server's snapshots and images, and to encrypt a laptop's disk.
- **Rejected:** a Python SSH library, since OpenSSH is the most widely reviewed client and scripts already rely on it.

### 54. An SSH target's key is always `keys/target-<target>_ed25519`, and a jump host's `keys/jump-<jump host>_ed25519`

- **Decision:** a target's definition has no `key` field. The layer uses `keys/target-<target>_ed25519` next to the configuration file in use, which `shell-gate target init` creates. An SSH target without that file stops startup, naming the command that creates it. A jump host's key is `keys/jump-<jump host>_ed25519` in the same way, created by `shell-gate jump init`. Every SSH key name starts with `target-` or `jump-`, so a target and a jump host may share a name without their keys colliding. `keys/` also holds the TLS certificate and key, `tls_cert.pem` and `tls_key.pem`, which `shell-gate tls init` writes.
- **Why:** the command that creates the key already decides where it lives, so a path typed into `config.yaml` would be a second copy of that fact, and a typo in it could pick the wrong key. Without the field, a target can never be pointed at the owner's personal key.
- **Rejected:** a `key` field, with or without a default; a `tls/` folder of its own for the TLS files, which leaves a second folder of private keys to keep out of backups; a TLS folder the engineer names, unlike every other key's fixed place.

### 55. Jump hosts are defined in the configuration, apart from the targets

- **Decision:** every host the layer reaches has its details in `config.yaml`, and no SSH configuration file is read, neither to connect nor to look anything up. A target reached through another machine names it in `jump`, one of the instance's `jump_hosts`, each with its own `host`, `port` and `user`. The layer reaches a jump host through a connection it builds itself, with the jump host's own key, its own pinned host key, `-F none` and every forced option. A jump host is never a target: it cannot be put in a group, never runs a command, and never appears in any answer to the agent. It is set up with commands of its own, `shell-gate jump init`, `jump add`, `jump test` and `jump rotate-key`.
- **Why:** the hosts hold their own details, so nothing depends on the owner's `~/.ssh/config`, which changes for unrelated reasons. The agent sees only the targets it may use, never how they are reached.
- **Rejected:** reading a target's `HostName`, `Port`, `User` and `ProxyJump` from the owner's `~/.ssh/config` through `ssh -G`, which ties every target to a file that changes for unrelated reasons; a jump host defined as an ordinary target, which a refused call would name among the known targets; a jump host written inside each target, which repeats it for every target behind it and leaves no place for its own key and host key.

### 56. A jump host's key may only forward, and a broader line gives a warning

- **Decision:** `jump init` prints the line `restrict,port-forwarding,command="false",from=` for the jump host's `authorized_keys`, so the key may forward to anything the jump host reaches, from the gate machine's address only, and runs no command there. A broader line is allowed: `jump test` and startup try to run `true` with the key, and when it runs, they warn on the console and in the audit log and carry on.
- **Why:** a jump needs forwarding and nothing else, and the options in `authorized_keys` are enforced by the jump host itself, whatever the caller asks. The jump host is the engineer's, so a key given more is their choice, made loud rather than refused.
- **Trade-off accepted:** a copy of a jump host's key, used from the gate machine's address, could forward to anything the jump host reaches, and with a line broader than the printed one, run commands there too. Only a copy could, since the layer only ever opens a jump and the agent never reaches the keys, and a copied key is a risk accepted for every key, as decision 53 says. Its `from=` holds the address the jump host sees, with the limits decision 70 accepts.
- **Rejected:** a `permitopen` for each target behind the jump host, which must change on the jump host whenever a target is added or moves; refusing a jump host whose key can run commands, when the jump host is the engineer's own to set up; a check that `from=` is there, which a test from the gate machine's own address cannot see.

### 57. A command runs detached, in a process group of its own, on every target

- **Decision:** every command runs detached where it runs, on an SSH target or on the gate machine, in a process group of its own, and writes its output and finally its exit code to files in `<job_dir>/<job id>/`, readable only by the user it runs as. `bash` alone detaches the command, with job control and `disown`, the same on Linux and macOS. stdout and stderr go into one file, each line marked with its stream.
- **Why:** without a terminal, a command whose connection drops usually dies at its next write, and a laptop drops connections whenever it sleeps or changes network, as any network can, so a long command that prints, such as an upgrade, would be cut halfway. A `self` command must outlive the server the same way, so that a restart cuts nothing off.
- **Rejected:** a command tied to its connection, which a sleep or a change of network ends halfway; ignoring `SIGPIPE`, after which most programs that fail to write stop anyway; killing the remote command when its connection drops; a terminal on the connection, which `restrict` forbids; `setsid`, which macOS lacks, whether required or used only where it exists; stdout and stderr in two files, which loses where the stderr lines appeared; stderr joined to stdout, which loses which lines came from stderr.

### 58. `job_dir` is in the user's home by default, created when missing; one the target sets must exist

- **Decision:** `job_dir` is `~/.shell-gate/jobs/` in that user's home unless the target sets its own, an absolute path or one starting with `~/`. The wrapper and `target test` create the default folder, readable only by its user, when it is missing; a `job_dir` the target sets must exist beforehand, and the layer never creates it. Both refuse a `job_dir` the target sets that does not exist, and any `job_dir` that is a link, belongs to another user, can be read by others or cannot be written.
- **Why:** the default sits in the user's own home, which that user can write, so creating it is always possible and spares a setup step on every target; a folder the engineer chooses may sit where the user cannot create it, such as under `/var/lib`, so creating it is the engineer's own step.
- **Rejected:** a default `job_dir` in `/tmp`, which many systems empty at a reboot, taking a job's output and exit code with it, and which every user shares; `~/.local/state/` as the default, which behaves the same as the home folder; a fixed folder with no `job_dir`, which leaves a user without a writable home unable to run any job; the default left to `target test` alone to create, which fails the first job on a `self` target nobody has tested, or on an SSH target out of reach at startup; creating a missing `job_dir` the target sets, which may sit where its user cannot create it.

### 59. A job's folder on its target is removed once the layer has read it

- **Decision:** the layer removes a job's folder once it has read the job to its end, or, for a folder left behind, the next time it reaches that target once no process of the job's group is left there.
- **Why:** every line is already in the job's `output.jsonl` on the gate machine, so the folder on the target holds nothing the layer still needs, and a folder left behind by a job that ended as `lost` must not stay for ever.

### 60. The wrapper travels in the command line, and a script on standard input

- **Decision:** the wrapper is fixed code that ships with the engine and travels in the command line, `<bash 5> -c '<wrapper>'`, so nothing is installed on the target. Every command runs through its protocol's wrapper, with no setting to turn it off. A script arrives on standard input in the same channel, after its length, and the wrapper saves it in the job's folder and runs it only once all of it has arrived.
- **Why:** code that ships with the engine always matches the engine's version, with nothing to install or keep in step on a target. One channel carries both the wrapper and the script, and a channel that breaks while the script is sent never runs half of it.
- **Rejected:** the wrapper installed on each target, which then needs a version check before every job; a short starter in the command line that reads the wrapper from stdin before the script, which must split one stream exactly in two; a setting that lets a target run commands without the wrapper, which would need a second way to run, follow and stop every command, and give the same job states different meanings on different targets; copying the script with `scp` first, which needs a second connection and a tool the target may turn off; the script encoded on the command line, which length limits cut and `ps` shows to other users.

### 61. The layer follows a job over the same channel, and again after a broken channel or a restart

- **Decision:** the wrapper streams the job's output to the layer over the same channel, framed apart from its own messages. A broken channel does not touch the command: the layer tries to open a new one every 30 seconds until the job's `timeout_s` passes, with the job still `running` and `wait_job` saying `reconnecting: true`, and carries on following it once it can, from the byte offset it keeps on the gate machine, through the wrapper run in a mode that streams from that offset. Each new reader stops the previous one, named in `reader.pid`, so a job never has more than one. A restarted server follows a running job on in the same way, as decision 101 says. When the window is already over, such as after a sleep or a stop longer than `timeout_s`, the layer still opens a channel once and reads the job's folder, so a job that ended while the laptop slept gets its real ending; only when that look fails does it end as `timed_out` with `kill_confirmed: false`.
- **Why:** the agent carries on with the same job after a sleep or a change of network, and a quick job's first lines arrive at once, with no new login to look for them. The job's own time limit is its reconnect window, so a long job outlasts a long sleep, and a job on a target gone for good still ends.
- **Trade-off accepted:** the layer follows a job with its target's current definition, so a reload or restart that removes the target, or changes its `protocol`, `host`, `port`, `user`, `run_as` or `job_dir`, loses its running jobs: one that needs a new channel ends as `lost`, a stop ends with `kill_confirmed: false`, and the command runs on where it started, its folder left there. Removing or changing a target is the engineer's own act, and the docs warn them to do it only when the target has no running job.
- **Rejected:** polling the output file over a new connection every few seconds, which costs a full SSH login and a line in the target's log each time and delays the first lines that a quick job prints; leaving an old reader to end at its next write, which can keep idle readers waiting for hours during a quiet job; a fixed reconnect window, the same for every job, which ends a long job as `lost` after a short sleep; reconnecting with no end, which keeps a job on a target gone for good `running` forever; detaching without following the job again, which leaves the agent with `lost` while the command runs on; giving up without a look once the window is over, which reports a job that succeeded during a long sleep as `timed_out`; a fixed grace period after `timeout_s`, which a longer sleep still outlasts.

### 62. A job's exit code is read from its file where it ran

- **Decision:** the exit code is read from its file, never from the channel's own, such as `ssh`'s; the wrapper writes it when the command exits by itself. A job with no `exit` file and no process left, ended by something else, ends as `lost`, saying how it ended is unknown.
- **Why:** `ssh` exits with 255 both when the connection fails and when the command does, so only the command's own record of its exit code can tell them apart.
- **Trade-off accepted:** a stopped command's own exit code is not recorded, and a command ended by something else, such as the out-of-memory killer or a reboot, ends as `lost` with its outcome unknown. These cases are rare, and covering them would need another controlling process beside the wrapper.
- **Rejected:** a recorder outside the command's process group that always writes the exit code, which adds a controlling process for rare cases and can itself be killed the same way.

### 63. A command's exit ends its process group

- **Decision:** when the command exits by itself, the wrapper stops whatever is left in its process group, `TERM` then `KILL` after 10 seconds, as for a stop, and only then writes the `exit` file. A job is its command and what it started, and nothing of it outlives the command. A pack that needs something to outlive its job starts it through the system's own service manager, such as `systemctl start`, which puts it outside the group.
- **Why:** the layer checks a group's id against its leader's start time, so a group that outlived its leader would read as gone: whatever was left in it would never be stopped, would run with no `timeout_s`, and would have the job's folder removed under it. POSIX never reuses a group's id while one of its processes lives, so with a group that ends with its leader, the leader's start time always speaks for the group. A systemd service is treated the same way when its main process exits.
- **Rejected:** processes left in the group running on untracked, which leaves them with no `timeout_s` and their folder removed under them; following the whole group once its leader is gone, which needs more code on every target and keeps a job `running` after its command has exited, for as long as some background tool runs.

### 64. A stop goes over a second channel, and the wrapper keeps `timeout_s` too

- **Decision:** `cancel_job` or `timeout_s` stops the command over a second channel, `TERM` then `KILL` after 10 seconds, with `kill_confirmed` in the job's state. The wrapper on the target keeps `timeout_s` too, stopping the command itself when the time passes, so a job whose target can't be reached at that point, nor at the one last look decision 61 gives it, ends as `timed_out` with `kill_confirmed: false`. A command stopped by the layer or the timer gets its final state from whoever stopped it, each of which records that it is stopping the job before it sends the first signal.
- **Why:** a job that says it was stopped must have been stopped, or say that it may not have been. The timer on the target holds the limit whether or not the gate machine can reach it, and recording a stop before signalling means a crash right after cannot turn a stopped job into a `lost` one.
- **Rejected:** keeping `timeout_s` on the gate machine only, which leaves a command running on a target the gate machine can't reach.

### 65. Every stored id is checked against a start time that never changes

- **Decision:** every stored process or group id, the command's group and each reader, is saved with its process's start time, read right after the process starts in the same way that later checks it: on Linux, field 22 of `/proc/<id>/stat`, the start in clock ticks since boot, with `/proc/sys/kernel/random/boot_id`; on macOS, `ps -o lstart= -p <id>` run with `TZ=UTC0`. Every `kill -0`, `TERM`, `KILL` and stop of an old reader reads it again first, and acts only when it is unchanged.
- **Why:** after a reboot or a wraparound, a stored id can name another process of the same user, such as another job's command, so a bare number is never enough to signal; reading the start time the very way it is checked later means nothing depends on clocks agreeing. Each system's value never changes while its process runs, ticks since boot on Linux and the start macOS stored, printed in UTC, so neither a clock step, such as a time sync after a laptop wakes, nor a new time zone can make a job's own process look like another.
- **Rejected:** bare ids, which can stop another job's command after a reboot; checking only whether the target rebooted, which misses ids that wrap around; working out the start time instead of reading it back, which can differ from what the check later reads; `ps -o lstart=` on Linux, which `ps` works out from a boot time the kernel derives from the wall clock, so a clock step moves it; `lstart` in local time, which a new time zone moves; comparing start times with a tolerance, which a large clock step outruns and a process started close to the old one passes.

### 66. Every protocol runs commands through its own wrapper, which meets one interface

- **Decision:** the wrapper is an interface that every protocol implements, `ssh` and `self` now and any protocol added later, as [wrappers.md](wrappers.md) sets out. Each protocol's wrapper gives the same results: one command line built the same way and parsed once by a POSIX shell, `bash` 5 found the same way, the same clean environment for the command, a script that arrives whole, a command detached in its own process group, a `job_dir` with the same checks, one tagged output file streamed from a byte offset, one reader at a time, surviving a broken channel and a restart, its own timer for `timeout_s`, the exit code from its file, stopping over a second channel with `kill_confirmed`, and the start-time check on every stored id. A protocol defines only its channel, its second channel, and where its default `job_dir` lives.
- **Why:** a job, its states and its time limit must mean the same on every target, so the agent and the person never have to know which kind of target a job ran on. One interface gives one set of tests, which every protocol's wrapper must pass.
- **Rejected:** passing an `exec` command's elements to the `self` wrapper as separate arguments, a second way to start a command; a `self` script delivered by its path in `commands/`, as one long argument, as a copy the layer writes, or read by `bash -s` as it runs.

### 67. Every command gets the same clean environment and one fixed `PATH`

- **Decision:** every command starts with `env -i`, with only `HOME`, one fixed `PATH` the same on every system, `/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/local/sbin:/usr/bin:/usr/sbin:/bin:/sbin:/snap/bin`, and the `ARG_` variables.
- **Why:** a pack's author cannot know the logins of the engineer's machines, so a command's environment must be the same everywhere, as its `bash` is: the same tools found, and output in the same form for the agent to read.
- **Trade-off accepted:** a tool outside the fixed `PATH`, such as one in `~/bin`, is called by its full path, and the login's locale and other variables never reach a command.
- **Rejected:** an SSH command in its login's environment, which differs from target to target; the login's environment with the fixed `PATH` put first, which keeps the rest of the login's differences; a `PATH` list for each system, chosen with `uname`, where one list whose missing folders are skipped does the same; extra `PATH` folders set per target, which makes the same pack behave differently between targets.

### 68. A `self` target's channel is a local process, as its `run_as` user, in a new session

- **Decision:** on a `self` target the channel is a local process, `sudo -n -u <run_as> env -i … /bin/sh -c '<command line>'`, or the same without `sudo` for the layer's own user, and `job_dir` is in the `run_as` user's home unless the target sets its own, as decision 58 says. Every `self` channel starts in a new session, with no terminal, so `sudo`'s `use_pty` never gives the command one. For another user, the setup script's `sudo` rule lets the layer's user run any command as the `run_as` user with no password, `<layer user> ALL=(<run_as>) NOPASSWD: ALL`, and startup checks it with `sudo -n -u <run_as> true`.
- **Why:** a `self` command then outlives a restart and keeps its `timeout_s`, as one on an SSH target does. A new session keeps the wrapper's premise that a command has no terminal, even when the server runs in one. Every channel runs `env` and `/bin/sh` with a command line that changes with every job, so a narrower rule could not cover it, and the boundary is the whitelist, as on an SSH target, while the rule gives the layer's user nothing beyond what the `run_as` user can do.
- **Trade-off accepted:** a `self` command's line is parsed once by `/bin/sh`, so the command-line trap applies on the gate machine as over SSH, guarded the same way, by schema patterns, validators and `shlex.quote`.
- **Trade-off accepted:** for another `run_as` user, `sudo` writes every command it runs to the system's log by default, so each channel's whole command line, its `ARG_` values and the wrapper included, stays in `auth.log` or the journal on Linux, or the unified log on macOS, until the system's own rotation removes it. Those who can read that log, the gate machine's admins and the users they give it to, such as Ubuntu's `adm` group, are trusted as decision 8 records, and can see the same values in `ps`; rotating the system's logs is the system's job, as for the audit log, and a job adds a few KB.
- **Rejected:** turning `use_pty` off in the setup's `sudo` rule, which changes the system's `sudo` configuration and covers only setups made with the docs' script; turning off `sudo`'s logging for the layer's user in that rule, for the same reasons, and which takes the admins' own record away; a fixed `/bin/sh` started by `sudo` that reads the command line from standard input, which builds the `self` command line apart from every other protocol's and splits standard input between the command line and the script; dropping `self` for SSH to the gate machine, which would need an SSH server on every laptop that runs `self` commands; the `self` jobs' folders in the layer's storage folder, which another `run_as` user could write only if that folder were opened to it; a shared system folder such as `/var/tmp`.

### 69. Under systemd, every `self` channel starts in a scope of its own

- **Decision:** when the server runs as a systemd service, every `self` channel starts through `systemd-run --user --scope`, so a stop or restart of the service never reaches a running `self` command.
- **Why:** systemd stops every process a service started when it stops the service, whatever their user or group, so a `self` command must start outside the server's own group to outlive it; a scope does that at the start, whatever unit file the engineer writes.
- **Trade-off accepted:** a reboot of the gate machine, or a logout on a laptop, may end a running `self` command, on Linux and macOS alike, and the job then ends as `lost` at the next start. A service that outlives the login session needs a different setup on each system, lingering on Linux and a LaunchDaemon on macOS, and the two systems stay the same without it.
- **Rejected:** `KillMode=process` in the documented unit, which systemd marks as not recommended and which a unit written without it would quietly undo; a transient service for each `self` job, with its pipes through `--pipe`; a helper service that starts `self` commands, which is a service too, so its own restart would stop them; a `self` job that ends as `lost` at a restart, which leaves its command running with no time limit and nothing following it; stopping a `self` command at the next start, which cuts off a long `self` command at every restart; turning on lingering in the Linux laptop setup, or a LaunchDaemon on macOS, so that a laptop's server and its `self` commands outlive a logout, which needs root and makes each system's setup different.

### 70. A dedicated, restricted user on each SSH target

- **Decision:** on each SSH target, a dedicated user with a locked password logs in with a key limited by `restrict,from=`. Its login shell is POSIX-compatible, such as `sh`, `dash`, `bash` or `zsh`, which `target test` checks with a quoted test string.
- **Why:** SSH hands the command string to the login shell, and `shlex.quote` is right for POSIX-compatible shells only. With its password locked, the layer's key is its only way in, and `from=` accepts the key only from the address the target sees the gate machine come from, so a stolen key is useless anywhere else.
- **Trade-off accepted:** `from=` holds the address the target sees the gate machine's connection come from. A gate machine on a server has a fixed address, which makes it exact. For a laptop behind NAT it is a router's public address, shared by every machine behind it, so a copy of the key would work from any of them; a laptop that moves between networks lists each address, and is refused from any other until its line is changed.
- **Rejected:** a login shell left to the setup steps alone, which nothing checks; keeping every value out of the command line so the login shell never parses it, which would reopen how the wrapper receives its arguments; `sudo` rules and forced commands on the target, which cannot limit scripts or would mean installing code there.

### 71. The gate machine can be a target, with a required `run_as`

- **Decision:** a `self` target runs commands on the gate machine. It is defined by the engineer, never used as a fallback, and needs `run_as`, the real name of the user its commands run as. If it is the layer's own user, commands run without `sudo`, and the docs and startup, on the console and in the audit log, say plainly that they can reach everything the layer can; otherwise they run through `sudo -u`, checked at startup. The user documentation will carry an optional guide to isolating `self` commands: a separate `run_as` user, directory permissions, shared directories outside the home folder, and access control lists. Its commands run through the `self` wrapper, as decision 68 says, with their `job_dir` in the `run_as` user's home unless the target sets its own. The layer sets the whole environment through `env -i`, the `run_as` user's `HOME` and a fixed `PATH`, with the `ARG_` variables in the command line, since `sudo` clears the environment and the layer's own must never leak into a command.
- **Why:** some work happens on the gate machine itself: on a laptop, such as `git` in repositories the agent's VM cannot reach; on a server, on the server's own files and services. A `self` target works the same way in both setups. The gate machine also holds the layer's keys, log and tokens, so the engineer must choose knowingly whether `self` commands can reach them. A real user name says exactly what will happen. Running as the layer's own user is the quickest setup, so it stays possible, but never without saying what it gives away.
- **Rejected:** refusing the layer's own user as `run_as`; the gate machine as the default target; a default for `run_as`; a placeholder such as `owner`, which reads differently on every gate machine.

### 72. On macOS the `run_as` user is a hidden account made with `dscl`

- **Decision:** the macOS setup script for a `self` target's `run_as` user creates a hidden account with `dscl`, with a disabled password, `Password '*'`, which no typed password can match, never an empty one, and a home folder, adds the shared group with `dseditgroup`, and writes the `sudo` rule to `/etc/sudoers.d`, as on Linux. The startup checks are the same on both systems.
- **Why:** a hidden account with a disabled password exists only for the layer's commands, and an empty password, which some login paths accept, would let anyone become it: it cannot be used to log in and does not clutter the login screen.
- **Rejected:** `sysadminctl -addUser`, which makes a normal login user.

### 73. Every target needs `bash` 5 or newer, on Linux and macOS

- **Decision:** scripts run with `bash` 5 or newer, called by its full path, on a `self` target and on every SSH target alike. The layer finds it by trying one fixed list in order, the same on every target, `/opt/homebrew/bin/bash`, `/usr/local/bin/bash`, `/usr/bin/bash` and `/bin/bash`, and uses the first that is version 5 or newer, through a short POSIX snippet in the command line of every job, on every target; startup also searches it on each `self` target. On macOS that is Homebrew's `bash`, never the system's `/bin/bash` 3.2, which the search skips. Startup refuses a `self` target with no `bash` 5 or newer in the list, naming each `bash` it found and how to install a newer one. `shell-gate target test` and the startup check of every SSH target report such an SSH target in the same words, and a job for it ends as `failed` before anything runs, with no exit code.
- **Why:** Ubuntu and other distributions ship `bash` 5, while macOS ships 3.2, which lacks features such as associative arrays and stops a `set -u` script on an empty array. A pack tested on one machine must behave the same on another, laptop or server, so a Mac is made to match Linux, at the cost of one checked install step. The engine's own wrapper would run on 3.2; the minimum is for the packs' scripts. Homebrew's `bash` lives beside the system's, which macOS protects, so nothing else on the Mac changes. One fixed list needs no setting and no saved state, and always finds the `bash` that is there now.
- **Trade-off accepted:** a `bash` installed outside the list, such as `/opt/bash5/bin/bash`, is not found; the engineer links it into a listed folder, such as `/usr/local/bin/bash`.
- **Rejected:** the system's `bash` 3.2 on macOS, with notes for pack authors; a setting pointing at any `bash`, which would make a pack behave differently on each gate machine; an optional `bash` field on a target, a setting on every target for the rare install outside the list; a path found once by `target test` and saved beside `known_hosts`, which goes stale when `bash` moves or is removed; the first `bash` in the list whatever its version, which lets an older one earlier in the list stop every job; leaving the `bash` of an SSH target to the packs, which lets a pack tested on Linux fail on a Mac.
- **Roadmap:** scripts in other interpreters, in [other-interpreters.md](../roadmap/other-interpreters.md).

### 74. `shell-gate target test` checks a target the way a job uses it

- **Decision:** the test connects with exactly the options a job uses and runs `true`, a one-line script the way a script runs, and a `sleep` it then stops over a second connection, after checking the target's `job_dir`, and creating it if it is the default and missing, and that the shell that parses the command line, the login shell over SSH or `/bin/sh` on the gate machine, reads a quoted test string exactly, as the `run_as` user on a `self` target. Each failure is named in plain words. It checks nothing from a pack, makes no job, and is written to the audit log.
- **Why:** a target that fails only on the first real job leaves the agent with a confusing error and the person with a debugging session. Testing both ways the layer runs commands, and the way it stops them, catches a missing or older `bash` or a broken kill as well as a refused key.
- **Rejected:** a bare connection test, which would pass while scripts still fail; checking a pack's tools, which the engine knows nothing about.

### 75. Startup checks every SSH target, reports the result, and starts anyway

- **Decision:** after its other checks pass, startup runs the same check as `shell-gate target test` against every SSH target and reports each result on the console and in the audit log. A target that cannot be reached does not stop startup; a broken definition still does. A job for a target that cannot be reached ends as `failed` before anything runs, with the same message and no exit code; `failed` means a non-zero exit code or a job that could not start, while `lost` is kept for a job that started and left no exit code.
- **Why:** with several targets, one machine switched off must not stop work on all the others. Reporting every result at startup still makes a broken target loud the moment the server starts, not on the first real job.
- **Rejected:** refusing to start when any target cannot be reached; not checking the targets at startup at all.

## Configuration and storage

### 76. An instance's configuration is one YAML file at `~/.config/shell-gate/config.yaml`

- **Decision:** each instance has one YAML configuration file, at `~/.config/shell-gate/config.yaml` by default, or another path given with `--config`, which every `shell-gate` command takes, `serve` and the commands that work on a running server or its files alike; without it, each uses the default file. Startup refuses the file if anyone but its owner can read it. It lives outside `commands/`.
- **Why:** everything the engineer writes by hand is already YAML, so a second format would mean a second set of rules. `~/.config/` is where a user's settings belong on Linux and where the SSH keys already live. The file holds channel tokens, so it is protected like a key.
- **Rejected:** TOML or JSON beside YAML; settings spread over several files; a file inside `commands/`; an environment variable naming the file, which, left set, acts on another instance without saying so; a name for each instance, which moves where every other instance lives.

### 77. A running server changes its configuration only through a checked `reload`

- **Decision:** the server reads `config.yaml` once, at startup. `shell-gate reload` runs the startup checks on the current file, except the free port and the storage lock that only starting a server needs. They include those that compare it with the installed packs: every override names something that exists, and `limits.max_args_kb` is not below any pack's or command's own `max_args_kb`. The packs' own contents are not checked. Only when every check passes does the running server apply it, and then exactly what was checked: `reload` reads the file once, checks those bytes, writes them as the copy decision 80 keeps, and names that copy to the server, which loads it and never `config.yaml`. Otherwise `reload` lists every problem and changes nothing.
- **Why:** a hand edit is where mistakes happen, so a running server keeps a working configuration until a reload has checked the new one in full. A file saved again between the checks and the server's load must never apply unchecked, and the copy is then, by construction, the file that was applied.
- **Trade-off accepted:** a target's definition changed by a reload while a job waits for approval applies to that job; a reload is the engineer's own act, and its copy records what was applied.
- **Rejected:** checking a waiting job's target definition again after approval; re-reading the file on every call, which applies a broken edit the moment it is saved; the server reading `config.yaml` again to apply it, which applies whatever was saved after the checks; the server loading the latest copy rather than the one named, which two reloads close together could swap; `reload` sending only a hash for the server to compare; the server running the checks itself.

### 78. A reload applies `allow_from` and a renewed certificate; the rest of `listen` and `storage` take a restart

- **Decision:** a change to `listen` or `storage` takes a restart, except `listen.allow_from`, which a reload applies, and the certificate and key files `listen.tls` names, which a reload reads again and serves to new connections; a change to those paths still takes a restart.
- **Why:** the server cannot move its address or its storage folder while it runs. `allow_from` is read on every request, so a new list applies cleanly to the next one, and a client's new address, the edit made most often on a server, then costs no restart, which would cancel every job waiting for approval. A renewed certificate is served the same way, so renewing it as often as `warn_after_days` asks never cancels a waiting job.
- **Trade-off accepted:** a change to `listen.tls.warn_after_days`, which only sets when the age warning appears, takes a restart like the rest of `listen`, and a restart cancels every job waiting for approval. It is changed rarely, and the two exceptions are the edits made often.
- **Rejected:** a restart for a change to `allow_from`; a restart to serve a renewed certificate, which cancels every job waiting for approval.

### 79. `tokens.yaml` and `known_hosts` are read on every use

- **Decision:** `tokens.yaml` and `known_hosts` are read on every use, so `token revoke`, `target add` and `jump add` apply at once, with no reload.
- **Why:** a revoked token must stop working at once, and a host key just confirmed must be the one the next connection checks.

### 80. Every configuration a start or a reload applies is kept as a copy

- **Decision:** a start or a reload that passes writes the bytes it read and checked, never a second read of `config.yaml`, to `config.yaml.<YYYYMMDD-HHMMSS>.bak` next to it, readable only by its owner, unless they are identical to the latest copy, which is then the one used; the layer never removes those copies. A reload's copy is the file the server loads.
- **Why:** a broken edit can always be compared with a configuration that ran, and put back by hand.
- **Trade-off accepted:** every copy keeps the channel tokens it was applied with, including one replaced after a leak. The copies sit beside `config.yaml`, owner-only like it, so anything that can read them can read the live tokens too, and a replaced token is revoked at its service, so an old copy holds one that no longer works.
- **Rejected:** a copy of the configuration being replaced, which the server holds only as it parsed it, without the engineer's comments; removing old copies automatically; a command that restores the latest copy into `config.yaml`, which would be the one command writing that file.

### 81. `config.yaml` is written by hand only; commands write their own files

- **Decision:** no `shell-gate` command writes to `config.yaml`. `target add` and `jump add` save host keys in the instance's own `known_hosts`, `token create` and `token revoke` keep names and hashes in `tokens.yaml`, `target init`, `target rotate-key`, `jump init` and `jump rotate-key` write the SSH keys in `keys/`, and `tls init` writes the TLS certificate and key there and prints the `tls:` line for `config.yaml`, all next to the configuration file in use and each readable only by its owner. A target's definition has no `host_key` field.
- **Why:** a command that rewrites YAML loses the engineer's comments and layout, and can clash with an edit open in an editor. The SSH options already use the instance's own `known_hosts`, so a host key in the target's definition would be a second copy of the same fact.
- **Rejected:** commands that edit `config.yaml`; a `host_key` field beside `known_hosts`.

### 82. Every YAML file is read as YAML 1.2, settings take words, not on and off, and numbers are at least 1

- **Decision:** every YAML file the layer reads is loaded with `ruamel.yaml`'s pure-Python safe loader, which follows YAML 1.2. A setting's "not used" value is the word `disabled`, as in `tls: disabled`. A boolean where a word is expected is refused. Every number setting, in `config.yaml`, `pack.yaml`, `command.yaml` and the overrides, is a whole number of at least 1. Startup refuses anything else, naming the setting, and so do `pack install` and `pack update`, which run every startup check, and `reload` for the settings in `config.yaml`, since it does not check the packs' own contents. A test pins the loader's behaviour.
- **Why:** under YAML 1.1, which PyYAML and the libyaml-based loaders follow, `off`, `on`, `yes` and `no` become booleans, so a value written as a word could arrive as `false`. YAML 1.2 keeps words as words, and `disabled` reads the same to a person and to the loader whichever rules apply. A 0 taken as written would kill every command at once, or deny, expire or refuse every request, so it is always a mistake, and it is caught before the server runs.
- **Rejected:** PyYAML, which supports only YAML 1.1; PyYAML with its boolean rule patched out, which is easy to get subtly wrong; StrictYAML, which refuses normal YAML such as the flow lists these docs use; `off` as a value; `keep_jobs_days: 0` meaning keep for ever, a special value where a large number does the same; using number settings as written, unchecked.

### 83. Configuration and storage use the same paths on Linux and macOS; storage lives apart

- **Decision:** on both systems the configuration, with `commands/` next to it, lives in `~/.config/shell-gate/` and the job folders and audit log in `~/.local/state/shell-gate/`, fixed paths that never follow `XDG_CONFIG_HOME` or `XDG_STATE_HOME`. The layer works the paths out itself, from the home folder that the system's user records give for the user it runs as, never from `HOME`, so under `sudo -u` it always finds that user's own files. A configuration file other than the default must set `storage.dir`. A running server locks its storage folder, and the folder can be read only by its owner.
- **Why:** one set of paths keeps every doc, setup step and message the same on both systems, as many command-line tools on macOS already do, and avoids the space in `Application Support`. Job output grows without limit, so it stays apart from the small, hand-kept configuration. The required `storage.dir` and the lock keep two instances from sharing an audit log. A shell's startup file can set the `XDG_*` variables for every terminal while a service never reads it, so following them would let a terminal command and the server run as a service use two instances without a word.
- **Rejected:** `commands/` in the storage folder, which holds data that grows and that a person rarely backs up like settings; a setting naming its folder; macOS's `~/Library/Application Support/`; a library choosing each system's places, such as `platformdirs`; storage next to `config.yaml`; a default storage folder for any configuration file; following `XDG_CONFIG_HOME` and `XDG_STATE_HOME`, or following them and setting them again in each service file, or printing which instance each command used.

### 84. Finished job folders are kept for 30 days, and the server cleans up by itself

- **Decision:** the server removes finished job folders older than 30 days, or `storage.keep_jobs_days`, at startup and once a day. A running or waiting job is never removed. Each clean-up is written to the audit log, which keeps every job's record after its folder is gone.
- **Why:** job output grows without limit, and a clean-up nobody has to schedule is one nobody forgets. The audit log already holds what happened, so removing a folder loses only the full output.
- **Trade-off accepted:** a job's output has no size limit and is bounded only by `timeout_s`. A runaway command can fill a disk, on the gate machine or in a target's `job_dir`. That risk is accepted.
- **Rejected:** a size limit per job, whether it stops the command or drops its later lines; a floor on free disk space; keeping job folders forever; leaving clean-up to a scheduled task the engineer sets up.
- **Roadmap:** rotating or capping job output, and notifying a person as it grows, in [job-output-growth.md](../roadmap/job-output-growth.md).

## Approvals

### 85. Approvals come from commands on the gate machine and built-in channels: Telegram and Slack first

- **Decision:** a `manual` job is approved or rejected through `shell-gate approve` and `shell-gate reject` on the gate machine, which always exist, or through a channel that brings the request to the person and their answer back. Channels are built into shell-gate-mcp as optional extras, turned on in the instance configuration, connect out from the gate machine only, and sit behind one interface. The layer, not the channel, checks every answer. Telegram and Slack ship in the first release.
- **Why:** an engineer must be able to rely on the tool without watching for approvals, so requests must reach them wherever they are. A channel holds a token and sits on the approval path, so it is reviewed with the engine rather than installed from anywhere like a pack. An approval must never pass through anything an agent controls.
- **Trade-off accepted:** whoever controls an allowed account can approve, and every request passes through the app's servers, which can read it; an engineer who will not accept that lists no channel.
- **Rejected:** commands on the gate machine alone, which let a request wait unnoticed; approving through the MCP client, which runs on the agent's machine; approving through another AI agent, such as OpenClaw; channels installed like packs; apps that connect in to deliver each answer, such as WhatsApp and Microsoft Teams, which need a second endpoint that the internet reaches, beside the MCP port and on the approval path, on a server as on a laptop, where there is no public address for one; Signal, which has no bot interface; email, whose sender can be forged.
- **Roadmap:** more channels, and channels written by others, in [more-approval-channels.md](../roadmap/more-approval-channels.md).

### 86. The commands on the gate machine reach the server through a socket that only its own user may use

- **Decision:** the commands on the gate machine reach the running server through `control.sock`, a local socket in the owner-only storage folder, and the server accepts only processes of its own user, as the operating system reports them. A decision run through `sudo` also logs the `SUDO_USER` that `sudo` sets, beside the server's user. These commands, like every `shell-gate` command, run on the layer's own machine as the server's user: on a server, through SSH, logged in as that user or through `sudo -u`.
- **Why:** the running server holds the waiting jobs and their channel messages, so a command on the gate machine sends it the decision rather than changing a file, and a process of the server's own user is already trusted with the layer's keys. On a server, SSH already gives the person a way in, and the channels reach them anywhere, so approvals need no way in of their own. Every person on a server reaches the socket as the same user, so only `sudo`'s record of who ran it tells them apart in the audit log.
- **Trade-off accepted:** the `SUDO_USER` is a claim, as sure as `sudo` itself: someone logged in as the server's user could send any name, but they can already approve anything and write to the audit log.
- **Rejected:** a PIN for every approval on the gate machine, or refusing one without an interactive terminal, which add a step for the person while a process of the same user is already trusted with the layer's keys; a network endpoint through which `shell-gate` on the laptop reaches a server, which adds a second way into the gate, on the approval path, with its own sign-in and TLS; logging the server's user only, and leaving the person to the system's own log of `sudo`; a socket that accepts a listed set of people, each checked by the operating system, which moves the socket out of the owner-only storage folder and lets users who do not hold the keys reach the gate.

### 87. `shell-gate jobs` and `shell-gate cancel` see and stop any job from the gate machine

- **Decision:** beside `pending`, `approve` and `reject`, `shell-gate jobs` lists every running and waiting job of every token, and `shell-gate cancel <job id>` or `cancel --all` stops jobs the way `cancel_job` does, ending each as `cancelled` with `kill_confirmed` and the reason `cancelled on the gate machine`, logged as the server's user, and with the `SUDO_USER` when run through `sudo`. Stopping the server never stops a job.
- **Why:** a restart is meant to pick every running job up again, so stopping the server is no way to stop a command, and the person must be able to stop one without asking the agent or logging in to its target.
- **Rejected:** leaving the person to stop a command on its target by hand; a stop of the server that cancels every job first, when a restart is meant to carry every job on.

### 88. A person who should only approve gets a `sudo` rule with every argument pinned

- **Decision:** for a person who should only approve, the user documentation's server guide will give a `sudo` rule limited to `pending`, `approve`, `reject`, `jobs` and `cancel`, naming `shell-gate` by its full path, with every argument pinned by `sudo`'s regular expressions: a job id, `--reason` for `reject`, `--all` for `cancel`, and `--config` only with a second instance's own path written out in the rule; the layer checks nothing about it.
- **Why:** the server's user also holds every key and can install packs and create tokens, so a person trusted to approve and no more needs a way in that stops there; a `sudo` rule does that without moving the socket out of the owner-only folder.
- **Rejected:** a `sudo` rule with plain wildcards, whose `*` also matches extra arguments such as a `--config` the person chooses, which would make `shell-gate` open any file the server's user can read.

### 89. Text the layer did not write is shown escaped, and a request cut to fit a channel is approved on the gate machine

- **Decision:** every request names the token that asked, by the name the engineer gave it, and shows the command, arguments and target as plain text the app never reads as formatting, with invisible characters shown as escapes and each value cut at 300 characters, counted on the value as the agent sent it, before escaping, and cut on a whole character, where an array or an object is one value, shown as its compact JSON, the text its `ARG_` variable gets; a request with a cut value can be approved only on the gate machine. A request whose message would pass its app's limit, such as Telegram's 4,096 characters, is cut to fit, saying so and how much is missing, and is likewise approved only on the gate machine; each channel's adapter knows its app's limit. Every `shell-gate` command that prints text it did not write itself, such as `shell-gate pending`, `shell-gate jobs` and `shell-gate log` with the agent's arguments, and `pack install` and `pack update` with a pack's summary and diff, shows control characters, escape sequences and invisible or direction-changing characters as escapes such as `\x1b` and `\u202e`. Ordinary text, letters that are not ASCII included, is shown as it is.
- **Why:** with several clients, the person must know which one asks, and only the token's name is tied to a secret that client holds. The arguments are the agent's own words, so nothing in them may disguise what a person approves, and a value, or a whole request, too long to show in full is approved where it can be read whole. A terminal acts on escape sequences and direction marks, so raw text could also make a request look like another one, or hide a line of code in the very review where a pack's author is trusted.
- **Rejected:** showing the `clientInfo` a client reports about itself, which anything holding the token could set; showing the arguments with the app's own formatting; escaping only what the agent wrote, which leaves a pack's review diff able to hide its own code; splitting a long request over several messages, where the person may approve under the last part without reading the rest, and every part must be edited in step; showing no arguments in a channel, which leaves nothing a person away from the gate machine can approve.
- **Roadmap:** a friendlier display of escaped text, in [friendlier-escaped-output.md](../roadmap/friendlier-escaped-output.md).

### 90. While a job waits for approval, the agent can keep working and can withdraw it

- **Decision:** `run_command` answers `pending` at once, and `wait_job` returns `pending_approval` while nobody has decided. Other jobs run as usual meanwhile. The agent can withdraw a waiting job with `cancel_job`, which ends it as `cancelled`, edits every channel's message about it, and stops its buttons working. A command's `timeout_s` counts only the time it runs. The job records the hash of its pack folder, its effective execution and its target group when it is requested; if any of them changed by the time it is approved, it does not run and ends as `cancelled`, and the agent asks again.
- **Why:** jobs are independent, so one waiting request must not block the rest, and an agent whose plan changed must be able to take a request back before a person approves something no longer wanted. A person approves what the request showed, so a pack update or an edited override in between must never make the approval cover something else.
- **Trade-off accepted:** the target group is compared by its name, not its members, so a reload that removes the job's target from that group does not stop an approved job from running there; a reload is the engineer's own act.
- **Rejected:** blocking the agent's other commands while a request waits; counting the wait towards `timeout_s`, which would let a slow approval kill a command before it starts.

### 91. Unapproved requests end as `rejected` or `expired`

- **Decision:** two job states of their own. `rejected` means a person said no, and carries who, through which channel, and their reason if they gave one. `expired` means nobody decided in time: 30 minutes after the request by default, changed in the instance configuration. An expired request's messages are edited and its buttons stop working. Asking again always makes a new job.
- **Why:** the agent must know whether a person said no or simply was not there, and why, so it does not retry blindly. An approval given long after the request would approve something made when the target server was in a different state.
- **Rejected:** requests that never expire; reporting a rejection or an expiry as a plain `failed` or `cancelled`; reopening an old request instead of making a new job.

### 92. Approval channels are configured under `approvals`, with people listed by permanent user ID

- **Decision:** the `approvals` section sets `expire_after_min`, 30 by default, and lists the channels that are on, each with its tokens, where it posts and a required, non-empty `allowed_users`. People are listed by the app's permanent user ID, never by username or display name. An answer is checked against `allowed_users` as it is when the answer arrives, so a reload that removes or adds someone applies to jobs already waiting. A listed channel whose extra is not installed stops startup.
- **Why:** a username can be changed or given up and claimed by someone else, and a display name is not unique, so either could let a stranger's answer count as an approval. An ID never changes and is never reused. An empty list would turn a channel on with nobody, or everybody, able to answer.
- **Trade-off accepted:** a reload that removes a channel, or changes its tokens or where it posts, leaves the messages of waiting jobs there as they are: never edited again, with buttons that do nothing. The jobs keep waiting and can be decided on the gate machine or another channel, and a reload is the engineer's own act.
- **Trade-off accepted:** everyone in the configured chat or channel reads every request, with its command, arguments and target, though only `allowed_users` may answer. Who is in it is the engineer's choice, and the user documentation will advise a private chat or a channel that holds only the people allowed to answer; the layer checks nothing about it.
- **Rejected:** usernames or display names; allowing anyone in the configured chat; a channel that turns on without an `allowed_users` list; editing a removed or moved channel's waiting messages before the reload applies; keeping the old channel connected until its waiting jobs end; cancelling the waiting jobs sent to it; checking an answer against `allowed_users` as it was when the job was requested, or against both that list and the current one, which means saving the list with every job.

### 93. A channel reads only its configured chat, and caps answers from people not allowed

- **Decision:** a channel reads only its configured chat or channel: a message from anywhere else is dropped with no reply, and one line an hour counts them. The one exception is a waiting `shell-gate channel whoami telegram` run: the Telegram channel then also accepts, from a private chat with the bot or from a group, a `/start` message carrying exactly that run's code, as decision 94 says. An answer there from someone not in `allowed_users` is logged one by one up to 60 a minute for each channel, then counted once a minute, and only the logged ones get a reply.
- **Why:** anyone who knows a Telegram bot's name can message it, so a line, or a reply, for every stranger would let one fill the disk and stop every job through "no log, no run"; a bot that serves a fixed set of people normally drops everyone else silently, while a press inside the configured chat, from someone who can see the requests, stays worth a line. The pairing links send their code in the person's private chat with the bot, or in a group the person picks, so a running server would otherwise drop it, while a code that works once, for 5 minutes, lets that one message through and nothing else.
- **Rejected:** logging every message from a stranger, with no cap; replying to messages from outside the configured chat; dropping the pairing message like any other, which leaves `whoami` unable to work while the server runs; having the person type the code in the configured chat instead, which loses the one-tap link and cannot work in a Telegram channel where only admins post.

### 94. A person finds their ID in Slack, or their ID and the group's with a pairing code for Telegram

- **Decision:** a person finds their ID in Slack's profile, and the channel's in its details, or for Telegram with `shell-gate channel whoami telegram`, through the running server when it has a Telegram channel: it prints a short random code and two links that send it to the bot, one in the person's private chat with the bot and one, `?startgroup=`, in a group the person picks, which adds the bot to it; it waits for a message holding that exact code, ignoring every other, and prints that sender's ID with their name and username for the person to check, and, when the code came in a group, that group's ID and title for `chat_id`; the code works once and expires after 5 minutes, and the run is logged with the IDs it printed. With no server running, or one without a Telegram channel, it reads only `bot_token` from the `telegram` entry in the configuration file, whatever else that entry lacks, such as an `allowed_users` still empty, while startup and `reload` still refuse such an entry.
- **Why:** finding an ID must not trust whoever messages the bot first: a stranger who did could have their own ID added to `allowed_users` by a person who believes it is theirs, while a code only the person's screen shows, with the name to check, ties the ID to that person. The first ID is needed before any server can turn the channel on, so `whoami` cannot wait for an entry that passes every check, and reading the token from the one place it is kept means it is never typed twice. Telegram's apps never show a group's ID, and the usual ways round that send the group's details to someone else's bot or put the token on a command line, while the code that finds the person can find their group in the same run.
- **Rejected:** finding an ID through the running server's log of strangers; a hidden prompt for the bot's token when no server runs, which has the person paste a secret twice and lets a typo give two different tokens; a command of its own for the group's ID, which repeats the pairing and has the person run two to fill one entry; leaving the group's ID to a way by hand, each of which goes through someone else's bot or puts the token on a command line; printing the sender of the next message to the bot, whoever it is; printing only the ID, with no name to check.

## Audit log

### 95. The audit log has one line per event, approval steps included

- **Decision:** the audit log records every step of a job as its own line, each carrying the job id: the request, its delivery to the channels, every decision with who, when, where and any reason, withdrawals, cancels from the gate machine with the server's user and, through `sudo`, the person who ran it, expiries, ignored answers, failed deliveries, the start and the final state. A denied request is a job too, which ends at once as `denied`, so its line carries its job id; a refused call makes no job, and its one line carries none. The job's `result.json` repeats the approval decision. Every `shell-gate` command that changes the instance also writes a line saying what changed: `pack install`, `update` and `remove`, with the pack's name, version, source, commit and hash; `token create` and `revoke`, with the token's name, never the token; `target add` and `jump add`, with the host key's fingerprint; `target init` and `rotate-key`, and `jump init` and `rotate-key`, with the new key's fingerprint; `tls init`, with the new certificate's fingerprint; and `reload`. A refused attempt, such as a pack that fails its checks, is logged too. Each of these lines, like a decision's, also names the person who ran the command through `sudo`, if any.
- **Why:** the log is append-only, and an approval happens after the request, so a request's story is a series of events. Ignored answers and failed deliveries are exactly what a person reviewing the log needs to see. After something goes wrong, the log must also tell when a pack arrived, which tokens existed and which host keys were accepted, and on a server, where every person runs these commands as the same user, who made each change.
- **Trade-off accepted:** every denied request and refused call is logged one by one, with its `args` in full, so a person sees exactly what went wrong, and each denial also leaves a small job folder, removed with the others after `keep_jobs_days`. An agent that keeps sending them grows the log with no limit, and a full disk then stops every job through "no log, no run". That risk is accepted.
- **Rejected:** logging only the commands that change trust, packs, tokens and host keys, without key creation and rotation; leaving changes made on the gate machine out of the log; one line per request, which an append-only log cannot fill in after the fact; leaving ignored answers out of the log; a limit on how many denials and errors a token's calls log in a minute; cutting the `args` of a denied or refused call.
- **Roadmap:** research into keeping the audit log's growth in check, in [audit-log-growth.md](../roadmap/audit-log-growth.md).

### 96. The layer only ever appends to the audit log; rotation is the system's job

- **Decision:** the layer never touches the audit log except to add a new entry: it never deletes, shortens, rewrites or rotates it. It opens `audit.log`, appends and closes it for every event, so any rotation tool that renames the file, such as `logrotate` or `newsyslog`, works with no setup. The docs warn against rotation that copies and then empties the file, and do not cover setting a tool up.
- **Why:** the audit log is the record of everything the agent did, and a layer that could trim it could be made to forget. Rotation is operations work that system tools already do well. Reopening the file for every entry means a renamed file never receives an entry after it is moved.
- **Trade-off accepted:** entries reach the disk when the system writes them, usually within seconds, with no `fsync`. Only an unclean crash of the whole gate machine, such as a kernel crash or a sudden power loss, in those seconds could lose the record of a request whose job had started, which is rare enough not to slow every job for.
- **Rejected:** an `fsync` before each job starts, or after every entry; the layer deleting old entries; the layer rotating the log itself, such as one file per month; keeping the file open between entries, which would need a signal after every rotation.

### 97. The audit log is JSON Lines, and `shell-gate log` shows it to a person

- **Decision:** each audit log entry is one JSON object on one line, where a character UTF-8 cannot write, such as a lone surrogate in a refused call's `args`, is written as its JSON escape. `shell-gate log` prints the entries as readable lines, filtered by job, by denials, by time, or following new events, and reads rotated files next to `audit.log` as well. It never changes any file.
- **Why:** named fields make the file reliable to search with `grep` and `jq`, where an argument containing a space or a quote would shift a column. A person still gets a readable view, without the file having to be written for reading.
- **Rejected:** readable columns as the file's own format; a separate viewer or report.

### 98. `shell-gate log --summary` counts the events worth a look

- **Decision:** `shell-gate log --summary` counts, over a period, denied requests by command and reason, refused calls by tool and error, rejections, expiries, ignored approval answers, refused connections by address, messages dropped from outside a channel's chat by channel, oversized requests by token with the largest size, timed-out or lost jobs, and each warning from startup or `reload`, once, with how many times it was given. It only reads, and sends no alerts.
- **Why:** these are the signs of an agent pushing against the whitelist, of someone else trying the gate, of a client gone wrong, of a setup choice that weakens the gate, or of a target in trouble, and a count with its reasons shows them without reading the whole log.
- **Roadmap:** alerts, in [alerts.md](../roadmap/alerts.md).

## Failure handling

### 99. Fail hard, nothing silent

- **Decision:** every failure is loud and explicit, as [failure-handling.md](failure-handling.md) sets out. A bookkeeping mistake that denies a command in real use is accepted as the price of never passing anything quietly.
- **Why:** the layer is a gate. A mistake that lets something through quietly is the one it cannot afford, while a loud one only costs a fix.

### 100. Refuse to start if any definition is invalid

- **Decision:** at startup the server checks every command, validator and helper list, and refuses to start if any is invalid, reporting every problem at once.
- **Why:** a broken definition found at startup is fixed before any request depends on it, and every problem reported in one pass is fixed in one pass.
- **Rejected:** starting anyway and reporting broken commands, which would let one problem go unnoticed while everything else worked.

### 101. A restart follows running jobs on, on every target, and never keeps an approval

- **Decision:** a job stops only when it ends, when `cancel_job` stops it, or when it reaches its `timeout_s`, and it keeps running when the agent's connection drops. At the next start, before accepting a request, the server follows every job still running on from where it stopped, on any target, opening a new channel to it under the same rules as after a broken channel, as decision 61 says. Every job still waiting for approval ends as `cancelled` with the reason `the server restarted`, with its channel messages edited and its buttons stopped. Each is written to the audit log.
- **Why:** a command runs detached on every target and keeps its output and exit code in its job folder, so a restart loses nothing the layer can't read again, and the agent carries on with the same job. A request approved after a restart would be approved under a configuration or packs that may have changed since it was made, so the agent asks again, which makes a new job with a new review.
- **Rejected:** ending every running job as `lost` at a restart, which leaves the agent to check a target whose command is still running; a clean stop waiting for running jobs to end, which a crash cannot do and a service manager may cut short; waiting jobs that survive a restart, with their buttons still working.

## MCP interface

### 102. `list_packs` comes first, and `list_commands` lists one pack's commands, one line each

- **Decision:** `list_packs()` lists every installed pack in one line each: its name, how many commands it has and its description, or `refused` when its files no longer match `packs.lock`. Its description tells the agent to call it first. `list_commands(pack=...)` lists one pack's commands, or every command when `pack` is left out, one line each: the name, the state (`manual`, `auto`, `refused` for a command of a refused pack, `broken` with the first line of the loader's error, `disabled` or `no-target`) and the description. When several states apply, the line shows the one `run_command` would answer with first, in the order of its checks: `refused`, `broken`, `disabled`, `no-target`, and otherwise the effective execution. A pack's and a command's `description` are each one line of at most 120 characters, and startup refuses a longer one.
- **Why:** an instance may have nine packs while the agent needs one, and every listed command stays in its context for the rest of the session. A tool of its own is plain to the agent and always shows what is installed now, while a list of packs inside `list_commands`'s definition is easy to miss, goes stale in a client that does not refresh its tools, and grows with every pack on every turn. One line per entry costs about 18 tokens a command, against about 33 as a JSON object.
- **Rejected:** listing the packs as an `enum` in `list_commands`'s `pack` argument, which saves one call a session; one JSON object per pack and per command; descriptions of any length; leaving a refused pack's commands out of `list_commands`, which hides which commands wait on the fix, unlike `describe_command`; showing every state that applies, which lengthens lines and leaves the agent to work out which one stops the call.

### 103. `describe_command` describes up to 10 commands in one call, with their exact schemas

- **Decision:** `describe_command(cmds=[...])` takes 1 to 10 command names and returns, for each, its description, effective execution, `timeout_s`, the targets it may run on as one line each with the default marked, and its argument schema as compact JSON, exactly as the layer checks it. A broken command gives the loader's whole error; a command in a refused pack says so. An unknown name refuses the whole call, naming it.
- **Why:** a task usually needs two or three commands, and each call is a full turn that sends the agent's whole context again, so describing them together saves a turn for each extra command, far more than the answers cost. The schema stays exact because a call refused for a wrong argument also costs a turn, and a shorter rewrite could drift from what the layer checks. `timeout_s` tells the agent how long to expect a job to take.
- **Trade-off accepted:** a broken command's whole error can hold full gate machine paths, and so the user name. The agent cannot reach the gate machine, so they give it nothing it can use, and the full error helps it explain the problem to the person.
- **Rejected:** one command per call; a `cmd` that takes either a name or a list, which needs a union in the input schema; a shorter rewrite of the schema; describing the known names and skipping an unknown one.

### 104. `run_command` waits up to `wait_s`, and every command answers the same way

- **Decision:** `run_command` takes an optional `wait_s`, from 0 to 30 and 5 when left out, and an optional `tail`, as on `wait_job`. After starting the job, it waits up to that long and answers with the job id, the decision and `wait_job`'s answer: the final state and the last lines, 20 unless `tail` says otherwise, when the job ended in time, or the short running status when it did not. A manual command answers `pending` at once, whatever `wait_s` says. Nothing in `command.yaml` changes how `run_command` answers.
- **Why:** the call that follows `run_command` for a job that has not ended is `wait_job`, a full turn that sends the agent's whole context again, and many jobs end within seconds while their author cannot promise it. Waiting by default catches those without the agent having to ask, and a job that did not end in time answers in `wait_job`'s shape, which the agent already handles. With one shape for every command, the agent learns one answer and a pack has one field fewer to get wrong. A command run to see its output, such as a listing, is covered by a larger `tail`, since an output shorter than the tail comes back whole.
- **Rejected:** no wait by default, which leaves the saving to agents that remember to ask; a default near 30 seconds, which would make every slow job's first answer arrive late for nothing; a `response: immediate` setting in `command.yaml` that waits until the command ends and answers with its output from the first line, which gives `run_command` two shapes.

### 105. A `run_command` call has one budget of 30 seconds

- **Decision:** the whole call has one budget of 30 seconds, counted from the moment it arrives: the checks, the validator, the SSH connection and the wait all count, and when it runs out, `run_command` answers with where the job stands, and the job carries on; when it runs out before the validator has finished, there is no job yet, and the request is denied, as decision 51 says.
- **Why:** one budget for the whole call keeps it clear of the MCP client's own tool-call timeout, where separate caps for the validator, the connection and the wait could add up past 60 seconds.
- **Rejected:** a cap for each part of the call with no budget for the whole.

### 106. After a timeout, the agent checks `list_jobs` before retrying

- **Decision:** after a timeout or a dropped connection, the tool description tells the agent to call `list_jobs(statuses=["succeeded", "running", "pending_approval"])` before retrying, and to follow the job it finds.
- **Why:** a client may still give up, or a connection drop, after the job started, and a plain retry would then run a restart or an upgrade twice. The layer cannot tell a retry from a deliberate repeat, and asking the agent to make up and track ids for every call is more than it reliably does, so the agent checks its jobs before retrying; a duplicated manual command still shows as a second approval request.
- **Rejected:** a `request_id` the agent makes up, optional or required, which it can get wrong, such as by reusing one by mistake; matching identical calls within a time window, which cannot tell a retry from a deliberate repeat.

### 107. `wait_job` returns a short status while the job runs, and the last lines once it ends

- **Decision:** `wait_job(job_id, wait_s, tail)` returns only when the job ends or `wait_s` passes, never on new output, and takes no `cursor`. While the job runs, it returns its state, `elapsed_s`, the number of lines so far and `last_output_s_ago`, with no output, and `connecting: true` while its first channel is still being opened, as `reconnecting: true` marks a broken one; `running` covers that moment too, with no state of its own; while nobody has approved it, `pending_approval`. Once the job has ended, it returns the final state, exit code, duration, the number of lines and the last 20 lines; `tail=N` asks for more or fewer, up to 1,000 within the 32 KB an answer holds, and `tail=0` for none. `wait_job(wait_s=0)` returns the same answer at once, and is how the agent checks a job without waiting. Reading forward through the output is left to `read_output`.
- **Why:** following a job is the call an agent makes most, and every line it returns stays in the agent's context and is paid for on every later turn. Returning on new output would make a chatty job cost both many calls and every one of its lines: a 20,000-line upgrade would put all of it into the context. While a job runs, the agent needs to know only that it is alive and still printing; when it ends, how it ended and the last lines, where a failure usually explains itself. Followed this way, the same upgrade costs under 2,000 tokens. A separate status tool would answer the same question in a second shape, and every tool's definition costs context in every session.
- **Rejected:** a `starting` state of its own for a job whose channel is still being opened, which every `statuses` filter, the retry check and the instructions would have to name; `run_command` waiting for the channel past its budget; returning every new line, as `read_output` does; returning on new output with only a count of the new lines, which still costs a call for every burst of output; keeping an optional `cursor` on `wait_job`, which would make one tool do `read_output`'s job; a separate `job_status` tool beside `wait_job`.

### 108. `wait_job` blocks for 30 seconds by default, and never longer

- **Decision:** `wait_job` waits 30 seconds when the agent gives no `wait_s`, and refuses a longer one. The cap is fixed, not an instance setting. The argument is `wait_s`, as on `run_command`, whose default is 5: both say how long the call waits, and `timeout_s` always means how long a command may run.
- **Why:** many MCP clients give up on a tool call after 60 seconds, the TypeScript MCP SDK's default, and a client that gives up first leaves the agent with a timeout error instead of an answer. Thirty seconds leaves a margin, and matches `run_command`'s budget for the whole call. A long, quiet job then costs one short call every 30 seconds.
- **Rejected:** a longer or unlimited wait; the cap as an instance setting, which would break with some clients and not others; naming `wait_job`'s wait `timeout_s`, the name of a command's run limit in `command.yaml` and `describe_command`, which gives the agent two meanings to keep apart; naming `run_command`'s wait `timeout_s`, which puts the clash on one tool.

### 109. The first release follows a job with `wait_job` alone; the waiter goes on the roadmap

- **Decision:** the first release has no program that follows a job outside the model. The agent follows a job with `wait_job`, and `run_command`'s `wait_s` saves the turn for a job that ends within seconds.
- **Why:** `wait_job` works in every MCP client. The waiter saves the most only where the client wakes the agent when a background command exits, which as of 2026-11-16 only Claude Code clearly does, and it needs a second install on the agent's machine and a token of its own. MCP tasks are not implemented in the official Python SDK, and only Claude Code supports them as a whole.
- **Rejected:** a `wait_job` that waits until the job ends, which a client that gives up after 60 seconds turns into an error instead of an answer, and which would notice a hung job only at `timeout_s`; Claude Code channels, a research preview for one client only that needs a relay on the agent's machine.
- **Roadmap:** a `shell-gate wait` program on the agent's machine that follows a job, and MCP tasks, in [waiting-without-polling.md](../roadmap/waiting-without-polling.md).

### 110. The tail is an argument on `read_output`; search is its own tool

- **Decision:** `read_output` takes `tail=N` in place of `cursor`, to return the last N lines; `tail` with `cursor` or with `max_lines` is refused. `tail` means the same as on `run_command` and `wait_job`: 0 to 1,000 lines within 32 KB, keeping the last lines when they do not fit, and `tail=0` returns only a cursor at the end. `search_output(job_id, pattern, ignore_case, max_matches, cursor)` returns the matching lines from line `cursor` on with their line numbers, 100 unless `max_matches` asks for another number, up to 1,000, says whether there were more, and gives the cursor to search on from: the line after the last match it returned, or after the output's last line when it reached the end. A search stops reading after 25 seconds and answers with the matches found so far, `truncated: true` and the first line it did not read as its cursor.
- **Why:** an argument fits when the answer keeps its shape, and the tail is still lines and a cursor. A search answers with matches and line numbers, so as an argument it would make one tool return two shapes depending on what was passed.
- **Rejected:** separate `tail_output` and `search_output` tools; both as arguments on `read_output`; `tail` as only a starting point, with `max_lines` setting the page, which gives it a different meaning from the `tail` on `run_command` and `wait_job`; a search with no cursor, which leaves matches past `max_matches` out of reach unless the pattern is narrowed; 20 matches by default, as for a tail; a search that reads a fixed number of lines per call, which may still pass 30 seconds on a slow gate machine; a search with no limit on how long it reads.

### 111. `search_output` takes plain text, not a regular expression

- **Decision:** the `pattern` of `search_output` is plain text, with an optional `ignore_case`.
- **Why:** a regular expression from the agent would run inside the layer, and Python's `re` has no time limit, so one bad pattern could stall the gate for every job. Plain text covers what an agent searches job output for.
- **Rejected:** regular expressions with no time limit.
- **Roadmap:** regular expressions under a time limit, in [regex-search.md](../roadmap/regex-search.md).

### 112. An answer that carries output holds at most 32 KB

- **Decision:** every answer that carries output lines, a `read_output` page, the last lines in `run_command`'s and `wait_job`'s answers, and `search_output`'s matches, holds at most 32 KB, counted on the whole answer as it is sent. It ends at whichever comes first, its line limit or 32 KB, and says `truncated: true` with the cursor to carry on from.
- **Why:** every line stays in the agent's context and is paid for on every later turn. Counting the whole answer, not the line text, keeps the format of the answer from pushing it over. Claude Code saves an answer over 50,000 characters to a file and gives the model only its path, and warns the person over 10,000 tokens; 32 KB, about 9,000 to 10,000 tokens, stays under both, and under the other limits known, though no client is promised to keep a full page whole.
- **Rejected:** 64 KB, which with its JSON goes over 50,000 characters, so every full page would reach Claude Code as a file path; 48 KB, just under that limit, which leaves no margin and costs half as much again on every later turn; a line limit alone, which lets a few very long lines fill the context.

### 113. A `read_output` page holds 100 lines by default

- **Decision:** `read_output` returns 100 lines unless `max_lines` asks for another number, up to 1,000; a larger `max_lines` is refused. A page also ends at 32 KB, as decision 112 says.
- **Why:** the default is what the agent gets when it does not choose, and it often does not. `read_output` is used on purpose, mostly around a match or step by step through an output, where 100 lines is plenty at about 2,500 tokens. Up to 1,000 lets short lines use the whole 32 KB, which bounds longer ones first.
- **Rejected:** 200 lines by default, which doubles what every unscoped read leaves in the context; no line limit beyond 32 KB, which leaves the agent no way to ask for a small page.

### 114. A line over 4 KB is cut in an answer, and read whole on its own when its answer fits in 32 KB

- **Decision:** in an answer with several lines, a line longer than 4 KB is cut and says it was cut and its full length; the whole line stays in `output.jsonl`. `read_output(cursor=N, max_lines=1)` returns line N whole when the answer holding it, JSON and escapes included, fits in 32 KB; a line too long for that cannot be read whole through the gate, and the answer says so with its length. The docs for command authors ask for one record per line.
- **Why:** the 32 KB cap already bounds the cost, but without a cut one huge line, such as a JSON blob, would push every other line out of a page or a tail. 4 KB is about 1,000 tokens, far longer than a log line. A lower cut saves little, because a cut line that matters costs a whole extra turn to fetch. Lines that long are rare and avoidable by the command's author, so reading inside a line is not worth another argument. The 32 KB cap counts the whole answer, so it alone decides whether a line fits, with no second limit to state for a single line; a line of plain text close to 32 KB still fits within a few dozen bytes.
- **Rejected:** no cut, which lets one line fill an answer; cutting at 2 KB; an argument to read a line from a given byte onwards; a larger cap for a single-line read, which JSON's escapes can still pass and which gives the 32 KB cap an exception; a fixed amount of line text, such as 30 KB, a second number beside the cap.

### 115. Output lines are sent as one numbered block of text

- **Decision:** every answer that carries output lines sends them as one block of text, one output line per line, each starting with its line number, followed by a space for stdout or `!` for stderr; a cut line ends with `[cut: N bytes]`, and the block ends with `[end: line N]`, or `[end: no lines]`. The job id, the decision, the state, the exit code and `lines` come before the block; `cursor`, `done` and `truncated` come after it. The block is `text` in `read_output`, `tail` in `run_command` and `wait_job`, and `matches` in `search_output`; the small fields around it stay JSON. Lines are numbered from 1, and `cursor` is the number of the next line to return. Text that is not ASCII is sent as it is, never escaped, and a test pins that.
- **Why:** every character stays in the agent's context. On 100 lines of typical `apt` output, the numbered text is 9% larger than the bare lines and an object per line 60%, and the gap in tokens is wider still, because keys, quotes and braces cost tokens of their own. The line numbers are worth their cost, because an agent that has to count lines gets them wrong; the stream costs one character a line instead of a repeated key. Escaped text that is not ASCII grows about five times. A client may cut a long answer on its way to the model without saying so, which the server cannot prevent but can make visible: a missing end line shows the cut, and placing `cursor` after the block means a cut takes it too, instead of leaving a cursor that claims a full page. What identifies the job comes first, so no cut loses it.
- **Rejected:** the small fields first, where a cut leaves a `cursor` that claims a full page; a cut made visible only by the missing fields, which an agent may not notice; an object per line, with or without short keys; an array of strings, which is a little smaller but drops the line numbers and the stream; bare lines with only the first line's number.

### 116. Every answer is one text block of compact JSON, with no `structuredContent`

- **Decision:** every tool answer is one MCP text block holding compact JSON, with no indentation and text that is not ASCII written as it is. No tool returns `structuredContent` or declares an `outputSchema`. The output lines inside keep their own spaces and tabs exactly as printed; nothing in a line is trimmed or changed except the cut at 4 KB.
- **Why:** the spec asks a tool that returns `structuredContent` to send the same JSON as text too, so every answer would travel twice. Some clients pass both copies to the model, doubling the cost; several bug reports against Claude Code say it passes only `structuredContent`, so the text would be lost there; some clients read only text. Indentation adds about half again and tells the agent nothing, while a line's own indentation, such as a Python traceback's, is part of what it says.
- **Rejected:** `structuredContent` with a text copy, as the spec suggests; `structuredContent` alone, which clients that read only text never see; the small fields and the output lines as two text blocks, which saves the 1% that escaping costs but splits every answer in two; indented JSON.

### 117. A refused call lists every problem at once, one short line each

- **Decision:** a call the layer refuses answers with `isError: true` and one text block of compact JSON holding `errors`: every problem found, up to 10, each one line of at most 300 characters written by the layer, saying which field is wrong and what is allowed. A list of allowed values that does not fit ends with `and N more`. Errors in the MCP protocol itself stay the SDK's JSON-RPC errors.
- **Why:** each retry is a full turn that sends the agent's whole context again, so naming every problem at once saves a turn for each problem after the first. Writing the messages in the layer keeps them short: a JSON Schema library's own message can repeat a whole large object. A stated cut follows the rule that nothing is silent.
- **Rejected:** only the first error; the JSON Schema library's messages as they are.

### 118. An error is a mistake in the call; a denial is the gate saying no

- **Decision:** an error is a mistake in the call itself: tool arguments outside the tool's schema, a `cmd` that breaks the name rules, `args` larger than the command's size limit, failing its schema or holding a NUL or a lone surrogate, a `target` that names no known target, or no target with no `default_target`. A denial is the gate saying no to a well-formed call, and is not an error: `run_command` answers normally with `decision: denied` and its reason when the command does not exist, its pack is refused, it is broken or disabled, the target is not allowed for it, the token already has as many active jobs as its limit allows, or its validator says no. A denial makes a job that ends at once in a final state of its own, `denied`, with its reason: its answer carries the `job_id`, its folder holds `request.json` and `result.json` and no output, it never counts towards the token's active jobs, and every job tool and `list_jobs` find it like any other ended job. An error makes no job. Both are written to the audit log.
- **Why:** a mistake in the call is the agent's to fix, while a denial tells it that no rewording will help; logging both shows an agent that keeps getting a call wrong as clearly as one that keeps asking for something forbidden. A denial is the moment a person most often asks why, so a job id the agent can report ties that question to one entry, which `shell-gate log --job` shows; denials then count among the job states, such as for `list_jobs(statuses=["denied"])` and the statistics of `shell-gate log --summary`, and after a timeout `list_jobs` shows the agent that its last call was refused rather than lost. An error is a call the gate could not read, not a request it judged, so it makes no job.
- **Trade-off accepted:** each denial leaves a small job folder as well as its log line, so an agent that keeps asking for something forbidden grows both; the clean-up after `keep_jobs_days` removes the folders, and the log's growth is the risk decision 95 accepts.
- **Rejected:** denials as errors; every refusal as a denial; leaving errors out of the audit log; a denial with no job id, one log line found only by time and command, which leaves the agent nothing to quote; an id for a denial that the job tools do not know, which answer `no such job` for an id the gate itself gave; a separate request id on every call, beside the job id, a new field on every line and answer for events that are single lines; an id for an error too.

### 119. An answer that shows the agent does not know the gate carries a `hint`

- **Decision:** an answer that shows the agent does not know the gate, a `cmd` that breaks the name rules, a command that does not exist or an unknown `pack`, carries a `hint` of at most 300 characters: what the gate is for, that anything else is outside it, the flow, and `load_instructions` for the full guide.
- **Why:** an agent that tries `run_command(cmd="ls -la")` most likely never received the instructions and wants its own shell, so the answer it is already reading is the place to tell it, at no cost to an agent that knows the gate.
- **Rejected:** a hint that tells the agent to use its own shell or tools, which some clients do not have; a hint that only says to load the instructions, which an agent cannot do itself.

### 120. The server teaches the agent through its `instructions` and tool descriptions, with no plugin

- **Decision:** the guidance on how to use the gate (jobs, approvals, denials, targets, and when to stop and ask) is sent as the server's MCP `instructions` and written into each tool's description. No skill or plugin for a client ships with the server. A `load_instructions` tool returns the instructions word for word, for an agent whose client did not pass them on. Nothing the agent reads names a client or relies on one client's features.
- **Why:** every MCP client receives the instructions with nothing to install, and they ship with the server, so they never describe an older version of the tools. A plugin would serve one client only, and could not carry the connection settings, which differ on every gate machine and include a token. Claude Code and Cursor are known to pass the instructions to the model, but not every client is, so the flow, which an agent most needs, also sits in the first tool it calls, and the whole guide is one call away, sent from the same text so it can never drift.
- **Rejected:** a skill or plugin bundled with the server, now or on the roadmap.

### 121. The instructions and every tool description have a size limit, pinned by a test

- **Decision:** the instructions hold at most 2,000 characters, the most important first: when to use the gate, the flow from `list_packs` to `wait_job`, the rules that matter most, and one line, worded for any client, asking a client that loads tools on demand to load all of the server's tools in one search. Each tool description holds at most 600 characters: what the tool is for, then what is needed to call it and read its answer, never repeating the instructions, except that `list_packs`'s description also gives the flow in one line; each argument's description is one line. A unit test fails when any of these limits is passed.
- **Why:** the guidance is paid for on every turn of every session. Claude Code defers MCP tools by default, so the instructions are the one text the model always has, even when the gate is not used, and it cuts instructions and upfront descriptions at 4,096 characters. A test turns quiet growth into a failed build.
- **Rejected:** repeating the rules in both the instructions and the tool descriptions; no size limit.

### 122. One line asks a client that loads tools on demand to load them all, and no `alwaysLoad` is set

- **Decision:** the instructions keep their load-on-demand line, worded for any client, and the server sets no `anthropic/alwaysLoad`.
- **Why:** without `alwaysLoad`, a session that never uses the gate pays nothing for the tool definitions, and one that does pays a single lookup, which the load-on-demand line asks for: loading the tools one at a time costs a full turn each, against about 25 tokens a turn for the line.
- **Rejected:** dropping the load-on-demand line, or naming one client in it; `alwaysLoad` on every tool, which charges every session for the definitions.

### 123. `list_jobs` lists the caller's jobs one line each, and `cancel_job` answers with the final state

- **Decision:** `list_jobs(statuses, limit, since_m)` lists the caller's own jobs, newest first, one line each: id, state, command, target, how long ago it was requested, and its arguments as compact JSON, each argument's value, an array or an object as a whole, cut at 300 characters with its full length. `statuses` filters by one or more job states, and every state is listed when it is left out; `limit` is 5 when left out, up to 100, and `more` says whether there were older ones; `since_m` lists only the jobs requested in the last `since_m` minutes, from 1 to 86,400, which is 60 days, and sets no time limit when it is left out. `cancel_job(job_id)` answers in `wait_job`'s shape with no lines once the job has ended or the layer has given up stopping it, with `kill_confirmed` for a job that ran; a job that had already ended is left as it was and answers with `already_ended: true`.
- **Why:** `list_jobs` is how an agent finds its work again, and a line per job keeps that cheap, as for the other listings. A `cancel_job` that answered before the command stopped would leave the agent unsure whether it had, so it waits for the outcome within the 30 seconds a call may take, and says plainly when there was nothing to stop.
- **Rejected:** one JSON object per job; listing every job ever kept; a `cancel_job` that answers at once and leaves the agent to check.

### 124. A job belongs to the name of the token that started it, and a token may have at most 20 active jobs

- **Decision:** a job belongs to the name of the token that started it. `list_jobs` shows only the caller's jobs, and any other token's job answers `no such job`, like an unknown id. A token created after a revoked one, under the same name, takes over its jobs; `token create` refuses a name that a token still in use holds. Job ids carry a random part. A token may have at most 20 active jobs, running or waiting for approval, or `limits.active_jobs_per_token`; past that, `run_command` is denied, saying how many are active. A waiting job counts as if it were approved, so it always has its place when a person approves it.
- **Why:** each client has its own token, so one client must not see, read or cancel another's work, nor guess its ids. A client whose token is replaced under the same name keeps following its own jobs. An agent in a loop, or one that starts many jobs by mistake, must not fill the gate machine and the targets with connections and processes.
- **Trade-off accepted:** whoever is given a reused name also gets the old token's jobs and their output; reusing a name is the engineer's choice.
- **Trade-off accepted:** the limit bounds how many approval requests wait at once, not how many arrive over time. An agent can withdraw its waiting requests with `cancel_job` and send them again in a loop, each one a new message to the person, which can tire them into approving without reading. Every request and withdrawal is logged, and a person who sees the same request come back revokes the token.
- **Rejected:** jobs every token can see and stop; jobs tied to each token's own secret, which a replaced token would cut off from its client's jobs; never reusing a name; sequential job ids; one limit for the whole instance, which lets one busy client use up every other client's place; no limit at all; a cap on approval requests per token per hour, such as 30.
- **Roadmap:** sharing jobs between tokens, in [sharing-jobs.md](../roadmap/sharing-jobs.md).

## Engineering

### 125. The layer needs Python 3.12 or newer

- **Decision:** the minimum is Python 3.12, and the tests run on it and on the newest Python.
- **Why:** it is the system Python on Ubuntu 24.04 LTS and is supported until October 2028. Testing the lowest version keeps newer features from slipping in.
- **Rejected:** 3.11, which loses support a year earlier; requiring the newest Python, which most systems do not ship.

### 126. shell-gate-mcp is published on PyPI and installed with `uv tool install` or `pipx`

- **Decision:** the package is published on PyPI. The docs install it with `uv tool install`, with `pipx install` as the alternative, and the approval channels as extras. The command lands at `~/.local/bin/shell-gate`, which the service files use. A plain `pip install` into the system Python is discouraged.
- **Why:** `uv` brings its own Python where the system has none recent, which covers macOS, and both tools give the layer an isolated environment. Installing into the system Python is refused on current Ubuntu, Debian and Homebrew, and forcing it can break the system's own packages.
- **Rejected:** `pip install` into the system Python; system packages such as `.deb` or Homebrew formulae, since MCP servers ship through their language's own registry, and the layer runs as an ordinary user, the engineer's own on a laptop or a dedicated one on a server, under a user service rather than a system-wide one.

### 127. Development uses `uv`, with a committed `uv.lock`

- **Decision:** dependencies are listed in `pyproject.toml` and pinned in a committed `uv.lock`, which changes only in a change of its own. The published package states version ranges.
- **Why:** one tool covers the Python versions, the environment, the lock and the build, and a lock that changes only on purpose means no library update reaches the layer unchosen. Ranges in the package let installs pick up security fixes.
- **Rejected:** unpinned development dependencies; pinning exact versions in the published package.

### 128. `tox` runs `pytest` with 100% branch coverage and the quality tools, locally and in CI

- **Decision:** `tox`, with `tox-uv`, is the one entry point that a developer and CI both run. It runs `pytest` on Python 3.12 and the newest, named by its version in `tox.ini`, such as `py315`, and moved up in a change of its own when a new Python is released, failing below 100% coverage with branches included, and a `quality` environment with `flake8`, `mypy`, `pycodestyle`, `pylint` and `isort --check-only`. Tool versions come from `uv.lock`. The line width is 120 everywhere, with `W503` enforced. The exact `tox.ini` is in [tool-settings.md](tool-settings.md#toxini).
- **Why:** one command that runs exactly what CI runs gives a developer CI's answer before pushing, and keeps the list of checks in one file. The layer is a gate, so every branch must be seen to work, and several quality tools catch different kinds of mistake. `pydocstyle` is not among them: its project was archived in 2023 and gets no more fixes, so a newer Python could break it with nobody to repair it.
- **Rejected:** a list of checks kept in the CI configuration; a `py3` run with the newest Python left to CI, which on a laptop runs whatever `python3` it has; coverage below 100%; `pydocstyle`, even while it still works; replacing it with `ruff`'s `D` rules.

### 129. Tool settings live in `setup.cfg`, with `mypy` in strict mode

- **Decision:** every tool that can read `setup.cfg`, `isort`, `flake8`, `pycodestyle`, `pylint` and `mypy`, is configured there, with a line width of 120 in each and in `.editorconfig`. `isort` writes one import per line with a trailing comma; `flake8` ignores `F401`, `Q003` and `W504`, which leaves `W503` on, with `flake8-quotes` installed; `mypy` runs with `strict = True` on `shell_gate`, and a library without type information gets its own named section instead of a global `ignore_missing_imports`. The exact settings, an implementation guideline, are in [tool-settings.md](tool-settings.md).
- **Why:** `flake8` cannot read `pyproject.toml`, so `setup.cfg` is the one file every tool shares. A trailing comma on every import means adding or removing one never touches the line above it, so a diff shows only what changed, and `W503` gives a boolean chain one place to break, after the operator. Strict typing from the first line costs little and catches the unchecked `None` that would skip a check in a gate. A global `ignore_missing_imports` would let a misspelled import become `Any` without a word. `pylint` already reports unused imports, so ignoring `F401` loses nothing.
- **Rejected:** a global `ignore_missing_imports`; implicit `Optional` (`no_implicit_optional = False`); the settings in `pyproject.toml`, which `flake8` cannot read.

### 130. Unit tests use a fake runner; integration tests use a throwaway OpenSSH server

- **Decision:** the layer sends commands through one runner per protocol. Unit tests replace it with a fake runner that records the exact `ssh` command line, arguments and standard input, and assert on them. Integration tests on Linux CI run against an OpenSSH server in a throwaway container, set up like a real target, and the tests that prove the wrapper interface run against every protocol's wrapper, the `self` one as a separate `run_as` user.
- **Why:** the fake runner makes the safety-critical details, such as quoting and the forced options, fast to test on both systems. The real server proves those assumptions about SSH hold: host key refusal, `from=`, dropped connections, and a script that arrives whole and runs detached.
- **Rejected:** unit tests only, which would trust assumptions about SSH that nothing checks; tests that need a real server for every run.

### 131. The tests bring a sample pack and one broken pack per startup check

- **Decision:** `tests/fixtures/` holds one harmless sample pack that uses every feature once, a set of packs each broken in exactly one way, one for every startup check, and one pack with several problems at once. Each broken pack's test asserts the check's exact message; the last asserts that every problem is reported.
- **Why:** real packs live elsewhere, so the engine needs its own. A pack broken in one way proves each fail-hard rule on its own, and the pack with several problems proves that startup reports them all in one pass.
- **Rejected:** testing against a real pack from another repository; one broken pack for all the checks.

### 132. Releases are gated by a scripted end-to-end check on both systems; no agent behaviour is tested

- **Decision:** every change runs the unit tests on Linux and macOS, the integration tests on Linux, and the wrapper-interface tests on a GitHub macOS runner too, for the `self` wrapper and for the SSH wrapper against the runner's own `sshd`. Before each release, a scripted MCP client with no AI runs an end-to-end check on Linux, from a VM, and on a GitHub macOS runner, from the runner itself, each with an SSH target and a `self` target. No test checks how an AI agent uses the gate.
- **Why:** a scripted client gives the same result every time, so it can gate a release. The project promises that the server follows the MCP specification and that its guidance is written for no one client; how a model acts on that guidance varies between models, clients and runs, and is not promised, so it is not tested either. The layer's safety never depends on the agent, and the guidance is improved from what is seen in use. The project assumes no Mac of its own, so every macOS test runs on GitHub's runners, and a Mac over SSH is tested on every change rather than found broken in use. A server runs the same code as a laptop, reached over TCP whatever the address, so its tests cover what the server setup adds: the certificate's names from `tls init --name`, and a client checking them by a DNS name.
- **Trade-off accepted:** a hosted macOS runner cannot host a VM, so on macOS the end-to-end client reaches the server at `127.0.0.1`, never over a network; the Linux run covers that path.
- **Rejected:** agent scenarios, by hand or scripted, before every release or when the guidance changes, in one client or several; testing with a particular agent, such as OpenClaw, which would amount to promising that client; a release check on Linux only; a real Mac, owned or rented, which the project does not have; leaving a Mac over SSH untested; moving macOS to a later release; a server case in the release check, with an address mapped to the listen address as a cloud provider does, which builds that mapping in CI to test a path with no code of its own.
