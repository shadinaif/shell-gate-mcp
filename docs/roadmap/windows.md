# Running on Windows

**The idea:** run the layer on a Windows laptop, beside Linux and macOS.

**Why it waits:** several of the layer's guarantees rest on Unix behaviour that Windows does not share, so they would have to be designed and tested again. File locations are the small part: a Windows port would choose its own, as [configuration.md](../architecture/configuration.md#same-paths-on-linux-and-macos) says.

**Windows: a port that reopens security decisions.**

- **`exec` with no shell:** Windows has no real list of arguments; every program parses its own command line, so "each placeholder is one whole argument" needs a new design.
- **The `self` target:** there is no `sudo -u`, running as another user normally needs that user's password, and there is no `bash`. The likely outcome is no `self` target on Windows.
- **Owner-only checks:** Windows uses ACLs, so the rule and the code are new.
- **SSH quoting** passes through a Windows command line before the remote shell, adding a layer to the command-line trap.
- **Line endings:** git can check pack files out with CRLF, which breaks scripts sent to `bash` and the match with `packs.lock`.
- **Timeouts and cancelling** need Windows job objects; **replacing a pack folder in one step** fails while the folder is in use.
- The VM and service docs are written again for Hyper-V or WSL2 and a Windows service.
