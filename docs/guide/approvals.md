# Approvals

A command whose execution is `manual` waits for a person. It is approved on the gate machine, or through a channel, and expires after `expire_after_min`, 30 minutes unless set otherwise.

## On the gate machine

```bash
shell-gate pending                          # the jobs waiting, their arguments shown escaped
shell-gate approve j-1a2b3c4d5e6f
shell-gate reject j-1a2b3c4d5e6f --reason "not during business hours"
shell-gate jobs                             # every running and waiting job
shell-gate cancel j-1a2b3c4d5e6f            # or --all
```

They talk to the running server through `control.sock`, which only the server's own user may use. On a server, a person runs them through `sudo -u shellgate`, and the log names them through `SUDO_USER`.

A request whose value was cut at 300 characters in a channel, or whose message did not fit, has no Approve button there: run `shell-gate pending` to see it whole, then `shell-gate approve`.

## A narrow `sudo` rule for approvers

A person who should only approve gets a rule that pins every argument, with `sudo`'s regular expressions, available since `sudo` 1.9.10. In `/etc/sudoers.d/shell-gate-approvers`, with `alice` the person and `shellgate` the server's user:

```
alice ALL=(shellgate) NOPASSWD: /home/shellgate/.local/bin/shell-gate pending, \
    /home/shellgate/.local/bin/shell-gate jobs, \
    /home/shellgate/.local/bin/shell-gate ^approve j-[0-9a-f]{12}$, \
    /home/shellgate/.local/bin/shell-gate ^reject j-[0-9a-f]{12}( --reason [^-].*)?$, \
    /home/shellgate/.local/bin/shell-gate ^cancel (j-[0-9a-f]{12}|--all)$
```

- **The path is in `shellgate`'s home,** which `alice` cannot write to.
- **A plain `*` is not enough:** it would also match extra arguments, such as a `--config` pointing at any file.
- **For a second instance,** add `--config` with that instance's own path written out in the rule.

Check it with `sudo visudo -c`. Then:

```bash
sudo -u shellgate /home/shellgate/.local/bin/shell-gate approve j-1a2b3c4d5e6f
```

## Telegram

1. Create a bot with [@BotFather](https://t.me/BotFather), `/newbot`, and keep its token.
2. List the channel with its token and the chat, leaving `allowed_users` empty for now:

   ```yaml
   approvals:
     channels:
       telegram:
         bot_token: 123456:ABC...
         chat_id: 0
         allowed_users: []
   ```

3. Find your ID, and a group's:

   ```bash
   shell-gate channel whoami telegram
   ```

   It prints a code and two links: one sends it in your private chat with the bot, the other has you pick a group, adds the bot to it and sends the code there. It prints your ID, name and username, and the group's ID and title when the code came from a group. Check it is you. The code works once, for 5 minutes.
4. Put your ID in `allowed_users` and the chat's ID in `chat_id`: the group's, or your own ID for a private chat with the bot.
5. Start the server, or run `shell-gate reload`.

Requests arrive with **Approve** and **Reject** buttons. To reject with a reason, reply to the request with the reason. Use a private chat, or a group of only the people allowed to answer: everyone in the chat reads every request.

## Slack

1. Create an app at [api.slack.com/apps](https://api.slack.com/apps), **From scratch**.
2. **Socket Mode:** turn it on, and create an app-level token with `connections:write`, `xapp-...`.
3. **Interactivity:** turn it on; with Socket Mode no request URL is needed.
4. **OAuth and Permissions:** add the bot scope `chat:write`, install the app, and keep the bot token, `xoxb-...`.
5. Invite the app to a private channel that holds only the people allowed to answer, and copy the channel's ID from its details.
6. Each person copies their member ID from their profile.

```yaml
approvals:
  channels:
    slack:
      bot_token: xoxb-...
      app_token: xapp-...
      channel: C0123ABCD
      allowed_users: [U0123ABCD]
```

Requests arrive with **Approve** and **Reject**; Reject opens a box for the reason.

## What to know about channels

- **Whoever controls an allowed account can approve.** Turn on two-step verification for each.
- **Telegram's and Slack's servers see every request,** with its command, arguments and target. To avoid that, list no channel and approve on the gate machine only.
- **Remove or move a channel only when no job waits,** or decide those jobs on the gate machine: messages on a channel that was removed or moved are never edited again.
- **People are listed by ID, never by username,** since a username can be given up and taken by someone else.
