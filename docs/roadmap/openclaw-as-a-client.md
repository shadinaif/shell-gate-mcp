# OpenClaw as a client

**The idea:** test shell-gate-mcp with OpenClaw as the agent in front of it. OpenClaw is an AI assistant that runs on your own machine and takes instructions from chat apps such as WhatsApp and Telegram, which makes it exactly the kind of agent that should never hold SSH keys.

**Why it is worth doing:** if the gate holds with an agent that strangers can message, it holds with any client. It is a hard test of the rule that the layer enforces and nothing else does.

**What it is not:** an approval channel. An approval never passes through anything an agent controls, as [approvals.md](../architecture/approvals.md) explains.

**Why it waits:** the first release is developed with one client, and promises none, as [mcp-interface.md](../architecture/mcp-interface.md#what-is-promised-about-clients) describes.
