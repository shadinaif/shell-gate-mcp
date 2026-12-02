# Token expiry

**The idea:** a client token that stops working on its own after a set time, rather than only when it is revoked.

**Why it waits:** in the first release a token works until `shell-gate token revoke` removes it, as [mcp-interface.md](../architecture/mcp-interface.md#authentication-one-token-per-client) describes. How long a token should live, and how a client is given a new one, needs a design of its own.
