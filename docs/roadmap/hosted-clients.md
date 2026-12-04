# Clients hosted by their vendors

**The idea:** research letting an MCP client that runs on its vendor's servers, such as an assistant's web or mobile app, connect to the layer when the layer runs where those servers can reach it.

**Why it waits:** the first release does not support such clients, as [mcp-interface.md](../architecture/mcp-interface.md#one-server) describes. Supporting them raises questions that need research first:

- **Signing in:** such clients sign in with OAuth, or with a fixed header that the vendor must allow, while the layer gives each client a fixed token, as decision 15 in [decisions.md](../architecture/decisions.md) records.
- **Where they connect from:** the vendor's network, which every customer of that vendor shares, so `allow_from` would admit them all.
- **What the vendor sees:** every command, argument and output would pass through the vendor's servers.
