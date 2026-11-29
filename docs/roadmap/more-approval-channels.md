# More approval channels

**The idea:** more apps to receive approval requests and answer them, beside Telegram and Slack, which ship in the first release. See [approvals.md](../architecture/approvals.md) for how channels work.

**Why it waits:** Telegram and Slack cover most people. Each new channel is one more adapter behind the same interface, with no change to the core, so it can be added when someone needs it.

| App | Why | Watch out for |
|---|---|---|
| **Matrix** (the Element app) | Hard to block: it can run on any server, including your own. The answer where Telegram is blocked | Weak buttons; approving would be a reaction or a short reply |
| **Discord** | A bot connects out through its gateway, with buttons | Blocked in several countries |
| **ntfy**, self-hosted | A notification app with buttons, answered through your own ntfy server | The server needs access control, or anyone who knows the topic can answer |

Ruled out unless something changes, because they need a public address that connects in to the laptop, or have no bot interface: WhatsApp, Microsoft Teams, Signal, and email, whose sender can be forged.

**Channels written by others:** a Python plugin interface, so a channel can ship as its own package. It needs care, because a channel sits on the approval path: how such a package is trusted, reviewed and turned on is the question to settle first.
