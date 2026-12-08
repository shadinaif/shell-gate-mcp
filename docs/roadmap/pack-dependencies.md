# Pack dependencies

**The idea:** let a pack's validators and helpers use Python packages beyond the standard library, such as a parser or a client library, installed when the pack is installed.

**Why it waits:** in the first release a validator runs with the layer's own Python and may import only the standard library, its namespace's helpers and the `UsedBy` guard, as decision 48 in [decisions.md](../architecture/decisions.md) records. Installing packages for a pack means code from a package index runs on the gate machine with the layer's own rights, so it needs its own design: how a pack declares them, pinned to exact versions and hashes; where they are installed, such as a virtual environment for each pack; how the install review shows that code; and how `packs.lock` and the pack's hash cover it. A pack that needs more today puts that logic in its command, which runs on the target.
