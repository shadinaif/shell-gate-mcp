# A setting for the address clients use

**The idea:** a setting, such as `listen.client_address`, naming the public address or DNS name that clients use when it differs from `listen.address`, such as on a cloud server whose provider maps a public address to a private one. `shell-gate tls init` and the client examples would use it.

**Why it waits:** in the first release `listen.address` is the address on the machine's own interface, and the docs explain that clients may use another one, as [topology.md](../architecture/topology.md#where-the-server-listens) describes. Decision 11 in [decisions.md](../architecture/decisions.md) records it. Where else such a setting would be used, and how it is checked, needs a design of its own.
