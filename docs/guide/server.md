# The server setup

The layer runs on a Linux server, as a dedicated user that nobody logs in as for their own work, and the agents' clients reach it over the network.

## The dedicated user

```bash
sudo useradd --create-home --shell /bin/bash shellgate
sudo passwd --lock shellgate
sudo loginctl enable-linger shellgate
```

- **Lingering** starts the user's own systemd manager at boot, so the service below starts with the server, and `self` commands get scopes of their own.
- **People reach it through SSH or `sudo -u`,** so the audit log can name who acted: `sudo -u shellgate shell-gate approve j-123`.
- **Install the layer as that user:**

  ```bash
  sudo -iu shellgate
  uv tool install shell-gate-mcp
  ```

Everyone with root or `sudo` on the server can reach the keys. Put the layer only on a server whose admins you would trust with them.

## Keep the agent away from the server's login

An agent's client that runs where it can reach the server's own login, such as a client run directly on your laptop, as you, when you can SSH to the server, can reach the `shellgate` user and everything it holds. Run the agent's client in a VM, or as a separate user on your laptop that has no SSH access to the server.

## The network

```yaml
listen:
  address: 10.0.1.5               # the private address on the server's interface
  allow_from: [198.51.100.20]     # each client's exact address
  tls:
    cert: keys/tls_cert.pem
    key: keys/tls_key.pem
```

- **On a cloud server,** the public address usually maps to a private one. `listen.address` is the private one; clients connect to the public address or a DNS name for it.
- **Keep a list of trusted IPs in front of the server,** such as a cloud firewall. `allow_from` is the layer's own check behind it, and lists exact addresses only.
- **TLS is a must here.** Make the certificate with every name clients use:

  ```bash
  shell-gate tls init --name gate.example.com --name 203.0.113.7
  ```

- **No reverse proxy that ends the connection** may sit in front: `allow_from` and the log need each client's own address. A TCP pass-through keeps it, and works.

## Start at boot

Use the systemd user unit in [operations.md](operations.md#linux-a-systemd-user-unit), in `~shellgate/.config/systemd/user/`:

```bash
sudo -iu shellgate
systemctl --user daemon-reload
systemctl --user enable --now shell-gate
```

## Disk images and backups

Keep `~shellgate/.config/shell-gate/keys/` out of disk snapshots, machine images and the provider's backups. On a server, each target's `from=` names the server's fixed address, so a copied key works from nowhere else.

## A person who should only approve

Give them the narrow `sudo` rule in [approvals.md](approvals.md#a-narrow-sudo-rule-for-approvers), never a login as `shellgate`.
