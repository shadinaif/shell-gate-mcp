# Alerts

**The idea:** tell a person when something worth a look happens, such as repeated denials, refused connections or ignored approval answers, instead of waiting for them to run `shell-gate log --summary`.

**Why it waits:** in the first release `shell-gate log --summary` only reads and counts, and sends nothing, as [mcp-interface.md](../architecture/mcp-interface.md#what-deserves-attention---summary) describes. What triggers an alert, where it goes and how often, needs a design of its own.
