# Approvals

A command with `execution: manual` never runs on the agent's word alone. `run_command` answers `pending`, the job waits in `pending_approval`, and it runs only after a person approves it.

## Where an approval comes from

**An approval never passes through anything an agent controls.** It comes from the gate machine, or from a channel the agent's machine cannot reach. The exceptions are the three setups named after the [ground rules](README.md#ground-rules).

- **Not through the MCP client.** MCP lets a client ask its user a question, but the client runs on the agent's machine, where the agent works, so a "yes" from there cannot be trusted.
- **Not through another AI agent,** such as an assistant that reads chat messages and acts on replies. A command's arguments could carry text written to fool it, and a misread reply would become an approval nobody gave. An approval is a button pressed by a person, with nothing in between that decides for itself.

## Commands on the gate machine

These always exist, whichever channels are turned on, and so do `shell-gate jobs` and `shell-gate cancel`, which follow the same rules, as described in [mcp-interface.md](mcp-interface.md#stopping-a-job-from-the-gate-machine):

```
shell-gate pending              # the jobs waiting for a decision
shell-gate approve j-123
shell-gate reject j-123
```

- **They run on the gate machine, as the server's user.** On a server, a person reaches them through SSH: logged in as the server's user, or as themselves and then through `sudo -u <server user>`, such as `sudo -u shellgate shell-gate approve j-123`. The server's SSH login is then the way to them, and is guarded like any admin login. A person away from a shell approves through a channel. The same holds for every other `shell-gate` command, such as `pack`, `token` and `reload`.
- **A person who should only approve gets a narrow `sudo` rule,** planned for the user documentation's server guide. It lets them run `shell-gate pending`, `approve`, `reject`, `jobs` and `cancel` as the server's user, and nothing else, naming `shell-gate` by its full path in that user's home, which the person cannot write to. The rule pins every argument with `sudo`'s regular expressions, available since `sudo` 1.9.10: `pending` and `jobs` with none, `approve <job id>`, `reject <job id>` with an optional `--reason`, and `cancel <job id>` or `cancel --all`. For an instance other than the default, each may also take `--config` with that instance's own path, written out in the rule, never a path the person chooses, which could make `shell-gate` open any file the server's user can read. A plain `sudo` wildcard is not enough, since a `*` also matches extra arguments. The socket stays owner-only, and the `SUDO_USER` that `sudo` sets names them in the log. The layer checks nothing about the rule: it is guidance, like the dedicated user.
- **They talk to the running server through a local socket,** `control.sock` in the instance's storage folder, which only its owner can open. `shell-gate serve` holds the waiting jobs and their channel messages, so these short commands send it the decision rather than changing any file themselves.
- **Only the server's own user is accepted.** The operating system tells the server which user the connecting process runs as, `SO_PEERCRED` on Linux and `getpeereid` on macOS, and any other user is refused and logged.
- **Any process of that user can approve.** That includes a `self` command whose `run_as` is the layer's own user, as [targets.md](targets.md#the-gate-machine-as-a-target-self) states among that setup's risks.
- **A decision from the gate machine is logged as the server's user,** like one from a channel is logged with its app's user. When the command runs through `sudo`, it also sends the `SUDO_USER` that `sudo` sets, and the server logs that person beside the server's user, such as `approved by shellgate, through sudo by alice`, so on a server the log still names the person. The name is only as sure as `sudo`: someone logged in as the server's user could send any name, but they can already approve anything and write to the audit log itself.
- **When the server is not running,** they say so and change nothing.
- **What the agent wrote is shown escaped.** `shell-gate pending` shows the token that asked, as the channels do, and shows control characters, escape sequences and invisible or direction-changing characters in the arguments as escapes such as `\x1b` and `\u202e`, as the channels do, so a request can never make the terminal show something it is not.

## Channels

A channel brings each approval request to wherever the person is, and their answer back, so nothing waits unnoticed while nobody looks at the gate machine.

- **Built in.** Channels are part of shell-gate-mcp's own code and are reviewed with it. They are never installed like packs: a channel runs inside the layer, on the approval path, and holds a token, so it is the most sensitive code in the system.
- **Optional extras.** Each channel's libraries are installed only when wanted, such as `uv tool install 'shell-gate-mcp[telegram]'`, as described in [project-setup.md](project-setup.md#installing).
- **Turned on in the instance configuration,** with its token and the people allowed to answer.
- **Outgoing connections only.** A channel connects out from the layer to its service, and nothing on the internet connects in to a channel. A channel that connects in, delivering each answer to a web address of the layer's, would need a second endpoint that the internet reaches, beside the MCP port and on the approval path: on a server, one more way in from the internet; on a laptop, an address it does not have.
- **The layer decides, not the channel.** A channel only carries messages. The layer checks every answer: that it is for a job that is waiting, that its button has not been used before, and that it comes from a person in the channel's `allowed_users` as it is when the answer arrives, so a reload that removes someone stops their answers at once, even on jobs that were already waiting, and one that adds someone lets them answer those jobs too. Anything else is ignored, and the person who pressed the button is told why. Such answers from people not in `allowed_users` are logged one by one up to 60 a minute for each channel, and past that by one line a minute saying how many more there were, as refused connections are, and only the logged ones get a reply.
- **Only the configured chat or channel is read.** Anyone who knows a Telegram bot's name can message it, and anyone in a Slack workspace can message an app, but a message from anywhere else, such as a direct message, is dropped: no reply, and no line for each one. The one exception is the pairing message of a waiting `shell-gate channel whoami telegram` run, described below. Once an hour, when any were dropped, one line in the audit log says how many, from how many senders. This is how a bot that serves a fixed set of people normally treats everyone else, since a reply confirms the bot is live and spends its own sending limits.
- **Every channel and the commands on the gate machine stay in step.** A job can be decided once, wherever the first answer comes from. Every message about it is then edited to show who decided, where, and when.
- **Every request names the token that asked,** such as `from agent-vm`: the name the engineer gave it with `shell-gate token create`, which only the client holding that token can use. With several clients, the person can tell which one wants the command, and a request from a token they don't expect stands out. The `clientInfo` a client reports about itself when it connects is not shown, since anything holding the token could report anything.
- **Every request shows the exact command, arguments and target** that will run, as plain text that the app never reads as formatting. The arguments are written by the agent, so nothing in them may make a request look like something else.
  - **Characters that cannot be seen,** such as control characters, zero-width spaces or right-to-left marks, are shown as escapes such as `\u202e`.
  - **Each value is shown up to 300 characters,** with its full length when it is longer. Both count the characters of the value as the agent sent it, before any escape is shown, so the cut always falls on a whole character and never inside an escape, and the full length is in the value's own unit. An argument that is an array or an object is one value, shown as its compact JSON, the same text its `ARG_` variable gets, and cut as a whole. A request cut that way has no Approve button in the channel: it is approved on the gate machine with `shell-gate approve`, after `shell-gate pending` shows it whole. Reject still works.
  - **A request too long for its app's message,** such as Telegram's 4,096 characters, is cut to fit, with a line saying it was cut and how much is missing, and has no Approve button either, even when no single value was cut. It is approved on the gate machine the same way, and Reject still works. Each channel's adapter knows its app's limit.
- **Pluggable.** Each channel is an adapter behind one interface, so adding another app never changes the core.

### In the first release

| Channel | How it connects | Who may answer |
|---|---|---|
| **Telegram** | A bot, through long polling | Only the configured users, in the configured chat |
| **Slack** | A Slack app, through Socket Mode | Only the configured users, in the configured channel |

Both show **Approve** and **Reject** buttons on each request, and each button works once, for one job.

**The risks accepted:**

- **Whoever controls an allowed Telegram or Slack account can approve commands.** Two-step verification on those accounts covers most of it.
- **Every request passes through Telegram's or Slack's servers,** with its command, arguments and target, and the service can read it. An engineer for whom that is too much lists no channel and approves on the gate machine only.
- **Everyone in the configured chat or channel reads every request,** with its command, arguments and target, though only `allowed_users` may answer. The layer does not check who else is in it. The user documentation will advise a private chat, or a channel that holds only the people allowed to answer.

Other apps, and channels written by others, are on the [roadmap](../roadmap/more-approval-channels.md).

### In the configuration

Channels are set in the instance's configuration file, described in [configuration.md](configuration.md):

```yaml
approvals:
  expire_after_min: 30          # optional; 30 when left out
  channels:
    telegram:
      bot_token: 123456:ABC...
      chat_id: 987654321
      allowed_users: [123456789]
    slack:
      bot_token: xoxb-...
      app_token: xapp-...       # Socket Mode needs this second token
      channel: C0123ABCD
      allowed_users: [U0123ABCD]
```

- **A channel is used when it is listed,** and not used when it is not; there is no switch to turn a listed channel off. The commands on the gate machine need no configuration and are always there.
- **People are listed by their permanent user ID, never by username.** A Telegram username can be changed or given up and then claimed by someone else, and a Slack display name is not unique, so an answer from a stranger could count as an approval. An ID never changes and is never reused.
- **`allowed_users` is required and cannot be empty,** so a channel never turns on with nobody to answer, or with everybody.
- **Finding an ID:** in Slack, a person copies their own member ID from their profile, and the channel's ID from the channel's details. For Telegram, `shell-gate channel whoami telegram` pairs with a code: it prints a short random code, such as `4F7Q-92KD`, and two links that send it to the bot in one tap: `https://t.me/<bot>?start=4F7Q92KD`, in the person's private chat with the bot, and `https://t.me/<bot>?startgroup=4F7Q92KD`, for which Telegram has the person pick a group, adds the bot to it and sends the code there. It then waits for a message holding that exact code, ignoring every other message whoever sends it. For the one that matches, it prints the sender's ID with their name and username, such as `123456789  Alice Smith (@alice)`, so the person checks it is them before adding the ID to `allowed_users`, and, when the code came in a group, that group's ID and title, such as `-1001234567890  Ops approvals`, for `chat_id`, which Telegram's apps never show. The code works once and expires after 5 minutes, and the run is written to the audit log with the IDs it printed. Anyone who knows the bot's name can message it, so a command that printed the next sender could hand a stranger's ID to a person who believes it is their own. While a server with a Telegram channel runs, the command asks it through `control.sock`, since a bot has one reader, and while it waits, the server's Telegram channel also accepts, from a private chat with the bot or from a group, a `/start` message carrying exactly that code, whatever chat is configured; every other message from outside the configured chat is still dropped and counted. The running server never logs strangers for this. With no server running, or one without a Telegram channel, such as one that approves through Slack or the gate machine only, it reads only `bot_token` from the `telegram` entry in the configuration file, whatever else the entry lacks, such as an `allowed_users` still empty while the first ID is being found; startup and `reload` still refuse such an entry. So the steps are: list the channel with its token, run `whoami`, add the ID, then start the server or run `shell-gate reload`. The docs show the steps for each app.
- **A listed channel whose extra is not installed stops startup,** naming the install command that adds it.

## While a job waits

- **`run_command` answers at once,** with `decision: pending` and a reason that says where the request went, such as `waiting for approval on Telegram, Slack or the gate machine`.
- **`wait_job` returns `pending_approval` while nobody has decided,** so the agent knows the job is still waiting rather than lost. Like any `wait_job`, it blocks until the job ends or its `wait_s` passes; a rejected or expired request has ended.
- **The agent can keep working.** Every job is independent: other commands run as usual, and other manual commands wait side by side.
- **The agent can withdraw its request** with `cancel_job`. The job ends as `cancelled`, every channel's message about it is edited to say it was withdrawn by the agent, and its buttons stop working. Nothing limits how often an agent withdraws a request and sends it again: each one reaches the person as a new message, and a person who sees the same request come back revokes the token.
- **A command's `timeout_s` starts when it begins running,** never while it waits for approval.
- **What was requested is what runs.** When the job is requested, it records the hash of its whole pack folder, its effective execution and its target group. After the approval, and before anything runs, the layer checks them again. The target group is compared by its name, so a reload that changes its members does not count as a change. If anything changed, such as a pack update or an edited override, the job does not run: it ends as `cancelled` with the reason `the command changed while it waited for approval`, every message about it is edited, and the agent asks again, with a new request key, since resending the old key returns the old job.
- **A server restart ends the request.** A job still waiting when the server stops ends as `cancelled` at the next start, with the reason `the server restarted`, and every message about it is edited, as described in [mcp-interface.md](mcp-interface.md#why-jobs-and-not-one-call). The agent asks again, with a new request key, since resending the old key returns the old job.
- **A reload that removes a channel, or moves it, leaves its messages as they are.** Moving a channel means changing its `bot_token`, `app_token`, `chat_id` or `channel`. A job that was waiting keeps waiting, and can still be decided on the gate machine or on another channel. Its messages on the old channel are never edited again, so they may still read as waiting after the job has ended, and their buttons do nothing: the layer no longer reads answers from there and ignores any that still reach it, such as a button pressed in the old chat of a bot that stays listed. The docs tell the engineer to remove or move a channel when no job waits, or to decide those jobs on the gate machine.

## Rejection and expiry

A request that is not approved ends in one of two states of its own:

| State | When | What the agent gets |
|---|---|---|
| `rejected` | A person rejected it | Who rejected it, through which channel, and their reason if they gave one |
| `expired` | Nobody decided in time | The limit that was reached |

- **A rejection can carry a reason,** such as `shell-gate reject j-123 --reason "not during business hours"`, a reply in Telegram, or a text box in Slack. The agent sees it, so it knows why and does not simply ask again.
- **Every request expires,** 30 minutes after it was made by default, changed with `expire_after_min`. An approval given hours later would approve a request made when the target server was in a different state.
- **An expired request is dead everywhere.** Every channel's message about it is edited to say it expired, and its buttons stop working.
- **Asking again means a new job.** After a rejection or an expiry the agent can call `run_command` again with a new request key, which makes a new job and a new request; resending the old key returns the old job, with `repeat: true`. An old button never comes back to life.

## In the audit log

Every step of a job is its own line in the audit log, and every line carries the job id. This is how `shell-gate log --job j-0142` shows them; the file itself holds the same events as JSON Lines, as described in [mcp-interface.md](mcp-interface.md#reading-the-audit-log):

```
10:02:11  j-0142  requested   lxd.apt-upgrade {instance: web}  target: lxd-host  execution: manual
10:02:12  j-0142  sent        telegram, slack
10:07:40  j-0142  ignored     telegram  user 99812 (not allowed)
10:08:03  j-0142  approved    slack  U04ABC (Shadi Naif)
10:08:03  j-0142  running
10:09:15  j-0142  succeeded   exit 0
```

- **Every decision records who, when and where:** the Telegram or Slack user's id and name, or the server's user for `shell-gate approve` and `shell-gate reject`, with the person who used `sudo`, if any, with the reason given for a rejection.
- **Withdrawals and expiries are logged** like decisions.
- **Ignored answers are logged too:** a button pressed on a job already decided, or an answer from someone not allowed, the latter up to 60 a minute for each channel and then counted. Someone pressing buttons they should not have is exactly what the log is for. Messages from outside the configured chat or channel are only counted, once an hour.
- **A failed delivery is logged loudly.** If a channel cannot be reached, the log says so, and the request still waits on the other channels and on the gate machine.
- **The job's `result.json` repeats the decision,** so one job folder tells the whole story.
