# Sharing jobs between tokens

**The idea:** let a job started with one client token be followed, or managed, with another, such as the waiter in [Following a long job without polling](waiting-without-polling.md), which has a token of its own.

**Why it waits:** in the first release a job belongs to the name of the token that started it, as [mcp-interface.md](../architecture/mcp-interface.md#whose-jobs) describes. How sharing should work, who grants it and what a shared token may do, needs a small research first.
