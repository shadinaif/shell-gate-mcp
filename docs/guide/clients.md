# Connecting a client

Every client gets two things: the URL, `http://<address>:<port>/mcp` or `https://` with TLS, and the header `Authorization: Bearer <token>`. `<address>` is the one the client reaches the layer at; the port is 8750 unless `listen.port` says otherwise.

Create one token per client:

```bash
shell-gate token create agent-vm
```

It is shown once. Keep it in the client's user-level settings, never in a file inside a project, which may be committed with it. The examples below follow each client's own documentation as of 2026-12-02; no client is promised to work, and nothing here is tested by the project.

## Claude Code

```bash
claude mcp add --scope user --transport http shell-gate https://<address>:<port>/mcp --header "Authorization: Bearer <token>"
```

## Cursor

In `~/.cursor/mcp.json`, never the project's `.cursor/mcp.json`, with the token in an environment variable:

```json
{"mcpServers": {"shell-gate": {"url": "https://<address>:<port>/mcp", "headers": {"Authorization": "Bearer ${env:SHELL_GATE_TOKEN}"}}}}
```

## VS Code

In the user-level `mcp.json`, opened with **MCP: Open User Configuration**. Versions before 1.124 dropped fixed headers.

```json
{"inputs": [{"type": "promptString", "id": "shell-gate-token", "description": "shell-gate token", "password": true}],
 "servers": {"shell-gate": {"type": "http", "url": "https://<address>:<port>/mcp", "headers": {"Authorization": "Bearer ${input:shell-gate-token}"}}}}
```

## Codex CLI

In `~/.codex/config.toml`:

```toml
[mcp_servers.shell-gate]
url = "https://<address>:<port>/mcp"
bearer_token_env_var = "SHELL_GATE_TOKEN"
```

## TLS

Make the certificate on the gate machine:

```bash
shell-gate tls init
```

Add the `tls` lines it prints to `listen`, then run `shell-gate reload`, or restart.

- **Why 825 days:** it is the longest a TLS server certificate may be valid for macOS to accept it, whoever issued it, so a client that checks through macOS's trust store accepts it too. Renew earlier with `shell-gate tls init` again: startup warns once the certificate is older than `warn_after_days`, 30 unless set otherwise, and a short-lived certificate limits how long a copied key stays useful.
- **The certificate holds no secret.** Copy `keys/tls_cert.pem` to each client's machine; never copy `keys/tls_key.pem`.

Each client trusts it its own way:

| Client | How it trusts the certificate |
|---|---|
| Claude Code, and other clients built on Node.js | `NODE_EXTRA_CA_CERTS=/path/to/tls_cert.pem` in the client's environment, such as in your shell's startup file |
| VS Code and Cursor | The system's trust store: on Linux, copy it to `/usr/local/share/ca-certificates/shell-gate.crt` and run `sudo update-ca-certificates`; on macOS, add it to the login keychain and mark it **Always Trust** |
| Codex CLI | The system's trust store, as above |

The certificate is a leaf that can sign nothing else, so trusting it lets it vouch for the gate alone. After a renewal, every client has to trust the new certificate.

## After a timeout

An agent that resends the same call with the same `request_key` gets the same job back. That is in `run_command`'s own description; nothing needs setting up.

## Revoking

```bash
shell-gate token revoke agent-vm
```

New requests with that token are refused at once; its running jobs carry on. To rotate, create a new token under a new name, update the client, then revoke the old one; or revoke first to keep the name.
