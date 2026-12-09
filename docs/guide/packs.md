# Packs

A pack is a folder of commands, from its own repository. Installing one trusts its author with the whole gate: its scripts run with the target user's rights, and its validators run on the gate machine with the layer's own rights.

## Installing

From a git repository, at a tag or a full commit, over HTTPS or SSH:

```bash
shell-gate pack install https://github.com/example/packs@v0.1.0#lxd
shell-gate pack install git@github.com:acme/docker-pack.git@3f2a9c1e5b7d8a0c4e6f1a2b3c4d5e6f7a8b9c0d#docker
```

From a local repository, kept editable in place:

```bash
shell-gate pack install ./my-packs#backup
```

Every startup check runs on the pack before you see anything. Then it shows what the pack can reach, every command with its execution, `auto` ones marked `(!)`, and every variable it reads from the server's environment, and offers every file. Nothing changes until you say yes.

## Updating, listing, removing

```bash
shell-gate pack update lxd v0.2.0     # a pack from git: the new tag or commit
shell-gate pack update backup         # a local pack: copied again from its repository
shell-gate pack list
shell-gate pack remove lxd
```

An update shows what changed for safety first, such as a command that becomes `auto`, a local override that now changes what the author chose, or a changed script, validator or helper, then offers the full diff.

`pack list` shows whether an installed pack's files still match `packs.lock`: an installed pack edited by hand is refused until it is installed again.

## Overriding a pack on this machine

In `config.yaml`, never in the pack:

```yaml
command_overrides:
  execution:
    packs:
      backup: manual                 # every backup command waits for a person
    commands:
      backup.list-snapshots: auto    # except this one
      lxd.apt-upgrade: disabled
  targets:
    commands:
      lxd.list-instances: lxd-hosts
  max_args_kb:
    commands:
      infra.upgrade: 256
```

## Writing a pack

```
packs/                       the repository
├── pack-catalog.yaml        packs: [lxd]
├── lxd/                     the pack, the only thing installed
│   ├── pack.yaml
│   ├── _helpers/            shared Python for the validators
│   │   ├── __init__.py      empty
│   │   ├── instances.py
│   │   └── instances.yaml   the commands that use instances.py
│   ├── restart-instance/
│   │   ├── command.yaml
│   │   └── validate_args.py
│   └── apt-upgrade/
│       ├── command.yaml
│       └── run.sh
└── tests/                   the repository's own tests: never installed
```

### `pack.yaml`

```yaml
name: lxd
version: 0.1.0
description: Manage LXD instances and snapshots.
authors: [Your Name]
license: Apache-2.0
validator_env: [LXD_PROTECTED]     # optional: variables your validators read
```

### `command.yaml`

```yaml
description: Restart an LXD instance.
execution: auto
timeout_s: 120
args:
  type: object
  additionalProperties: false
  required: [instance]
  properties:
    instance:
      type: string
      pattern: '^[a-z][a-z0-9-]{0,62}$'
      description: Instance name, as shown by lxd.list-instances.
exec: [lxc, restart, '{instance}']
validate: validate_args.py
```

- **Every object sets `additionalProperties: false`,** and no schema uses `patternProperties`.
- **Patterns are RE2:** no lookarounds or back-references, repetitions up to 1,000, and `\d` matches ASCII digits only.
- **A placeholder fills a whole element** and names a required string, integer or boolean argument.
- **Keep values from starting with `-`** where a program would read them as options: quoting stops a second shell command, not an option.

### Scripts

```bash
set -euo pipefail

lxc snapshot "$ARG_INSTANCE" "pre-upgrade-$(date +%Y%m%d-%H%M)"
lxc exec "$ARG_INSTANCE" -- apt-get -q update
lxc exec "$ARG_INSTANCE" -- apt-get -q -y upgrade
```

- Arguments arrive as `ARG_` and the name in uppercase; arrays and objects as compact JSON. An argument left out has no variable.
- The script runs with `bash` 5, in the user's home folder, with only `HOME`, the fixed `PATH` and its `ARG_` variables, in the `C` locale. Call a tool outside the fixed `PATH` by its full path.
- Anything it leaves running is stopped when it exits; start services through the system's service manager.
- Print one record per line and only what the agent needs: a line over 4 KB is cut in pages, and one close to 32 KB cannot be read whole.

### Validators and helpers

```python
"""Refuse upgrades of protected instances."""
import json
import sys

from _helpers.instances import is_protected


def main():
    args = json.load(sys.stdin)
    if is_protected(args['instance']):
        print(f"instance '{args['instance']}' is protected", file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
```

```python
"""Instances no command may touch."""
import os

from shell_gate.usedby import UsedBy

USED_BY = UsedBy(__file__)


def is_protected(name):
    """Whether an instance is protected."""
    return name in os.environ.get('LXD_PROTECTED', '').split(',')
```

`instances.yaml` lists every command that uses the helper, directly or through another helper:

```yaml
[lxd.apt-upgrade, lxd.restart-instance]
```

- A validator runs with the layer's own Python, `python -B`, for at most 5 seconds unless the instance allows up to 30. Exit 0 accepts; anything else denies with the last 4 KB of stderr as the reason.
- It may import the standard library, its namespace's `_helpers` and `shell_gate.usedby`; nothing else is promised.
- In the pack's own tests, set `LAYER_COMMAND` before importing a helper.

### Testing a pack locally

```bash
shell-gate pack install ./packs#lxd
shell-gate check
```

A local pack is edited in place, and each call checks the command again, so the next call picks up an edit.
