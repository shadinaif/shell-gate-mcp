# Scripts in other interpreters

**The idea:** let a command's script run with an interpreter other than `bash`, such as Python, when a pack needs one.

**Why it waits:** in the first release every script runs with `bash` 5 or newer, on every target, as decision 67 in [decisions.md](../architecture/decisions.md) records, so a pack behaves the same wherever it runs. Another interpreter would need the same promise: a minimum version, a way to find it on each target, and a check in `shell-gate target test` and at startup. It would also change how the wrapper runs a script. No pack needs one yet.
