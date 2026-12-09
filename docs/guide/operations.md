# Operations

## Running it as a service

Never as root: startup refuses.

### Linux: a systemd user unit

`~/.config/systemd/user/shell-gate.service`:

```ini
[Unit]
Description=shell-gate-mcp

[Service]
ExecStart=%h/.local/bin/shell-gate serve
Restart=on-failure

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now shell-gate
journalctl --user -u shell-gate -f
```

A variable a pack's validators read is set here, with `Environment=LXD_PROTECTED=db-primary`. Restarting the service never stops a `self` command: each runs in a scope of its own.

### macOS: a LaunchAgent

`~/Library/LaunchAgents/local.shell-gate.plist`, with your own user name in place of `you`:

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

```bash
launchctl load ~/Library/LaunchAgents/local.shell-gate.plist
```

Variables for validators go in an `EnvironmentVariables` dictionary in the same file.

## Changing the configuration

```bash
shell-gate reload
```

It checks `config.yaml`, keeps a copy of exactly what it checked, and has the running server apply that copy. A broken file changes nothing. `allow_from`, a renewed certificate, targets, groups, overrides and channels apply this way; the rest of `listen`, and `storage`, take a restart. Every applied configuration is kept as `config.yaml.<date>.bak`.

A restart ends every job waiting for approval, as `cancelled`; running jobs are followed on.

## Stopping jobs

```bash
shell-gate jobs
shell-gate cancel j-1a2b3c4d5e6f
shell-gate cancel --all
```

Stopping the server never stops a command. To stop one, start the server and cancel it.

## The audit log

`~/.local/state/shell-gate/audit.log`, one JSON object per line:

```bash
shell-gate log                         # readable, newest last
shell-gate log --job j-1a2b3c4d5e6f    # one job's whole story
shell-gate log --denied --since 1d
shell-gate log --follow
shell-gate log --summary --since 7d    # what deserves a look
```

### Rotation

The layer only ever appends to the log. Rotate it with the system's own tool, with a rotation that renames the file. Never use `copytruncate`: an entry written while the file is copied is lost.

Linux, `/etc/logrotate.d/shell-gate`, with the server user's home:

```
/home/shellgate/.local/state/shell-gate/audit.log {
    weekly
    rotate 52
    compress
    missingok
    notifempty
    su shellgate shellgate
    create 0600 shellgate shellgate
}
```

macOS, `/etc/newsyslog.d/shell-gate.conf`, with your user name:

```
/Users/you/.local/state/shell-gate/audit.log  you:staff  600  52  *  $W0  JN
```

`shell-gate log` reads rotated files next to `audit.log` too, such as `audit.log.1` and `audit.log.2.gz`.

## Job folders

Finished jobs' folders are removed after `keep_jobs_days`, 30 unless set otherwise; the audit log keeps every job's record. A job's output has no size limit, bounded only by its `timeout_s`.

## Keeping the keys safe

- `keys/`, `tokens.yaml`, `known_hosts` and `config.yaml` are readable only by their owner, and startup refuses them otherwise.
- Keep `keys/` out of backups, sync and machine images; use full-disk encryption on a laptop.
- Rotate a target's key with `shell-gate target rotate-key`, a jump host's with `shell-gate jump rotate-key`, and renew the certificate with `shell-gate tls init`.
- To cut an agent off at once, revoke its token, or stop the server.
