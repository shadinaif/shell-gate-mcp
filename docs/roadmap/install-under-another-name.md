# Installing a pack under another name

**The idea:** install a pack whose name is already taken under a name of your choice, so two packs called `lxd` can sit side by side:

```
shell-gate pack install https://github.com/acme/lxd-pack@v2.0.0 --as acme-lxd
```

**Why it waits:** a clash needs two authors to pick the same name and someone who wants both packs, which is rare. For now a taken name is simply refused, and anyone who needs both can fork one pack and change its name. Adding renaming later is easy; removing it once packs depend on it is not.

## The problem any design must solve

Pack files write command names in full, such as `lxd.apt-upgrade` in a helper's usage list or `lxd.list-instances` in a description. A pack installed under another name runs as `acme-lxd.*`, so every full name it writes goes stale, and may even point at a command in a different pack.

An installer that rewrites those names was considered and set aside: it changes code after it was reviewed, its hash would be of a rewritten copy, and it can only rewrite the places it knows about.

## Design sketched so far: names relative to the pack

Inside a pack, everything refers to its own commands without the namespace:

- **Usage lists** say `apt-upgrade` and `snapshots.create`.
- **`LAYER_COMMAND`** holds the relative name, `apt-upgrade`, which is the same whatever the pack is installed as.
- **`LAYER_NAMESPACE`**, a new variable, holds the name the pack is installed under, such as `acme-lxd`, for information only.
- **The lock file maps the folder to the pack:** folder `acme-lxd` is the pack originally named `lxd`.

What it gives:

- **The installer never changes a file.** What was reviewed is exactly what runs, and the hash is of the author's own files.
- **No pack file names its own pack,** so nothing can go stale when it is renamed.
- **Mistakes fail for the author at once.** A validator that compares `LAYER_COMMAND` with `lxd.apt-upgrade` never matches, under any name, and a usage list entry `lxd.apt-upgrade` points to a folder that does not exist, so startup refuses it.
- **A stable ID for the audit log:** the pack's original name plus the command's relative name.

What it would change in the current design:

- **Usage lists switch from full to relative names,** reversing part of [decision 24](../architecture/decisions.md#24-one-validator-per-command-each-namespace-has-its-own-helpers). A search for `apt-upgrade` still finds the lists and the audit log.
- **`LAYER_COMMAND` switches from the full name to the relative one.**
- **Updates of a renamed pack** compare against the pack's original name, through the lock file.

Left to pack authors, with no rule from the layer:

- **Descriptions are free text.** An author can write `lxd.list-instances`, which the agent can call as written but which goes stale under another name, or `list-instances`, which stays correct but leaves the agent to add the namespace. A short name without a namespace is refused by `run_command`, so a wrong guess fails loudly.
