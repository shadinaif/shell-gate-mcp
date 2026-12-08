# Validation

## The checks, in order

Every `run_command(cmd=..., args={...}, request_key=...)` first has its request key looked up, and then passes these checks in this order. A failure ends the checks in one of two ways:

- **An error,** when the call does not fit the tool's contract: the agent made a mistake in the call itself and can fix it. The call answers with `isError: true` and every problem found, as described in [mcp-interface.md](mcp-interface.md#how-a-refused-call-answers).
- **A denial,** when the call is well formed and the gate says no. The call answers normally with `decision: denied`, the reason and a job id: the request becomes a job that ends at once as `denied`, with no output, which never counts towards the token's active jobs. An error makes no job.

Both are written to the audit log, each with what was wrong, and `shell-gate log --summary` counts them apart.

**Before the checks: the request key.** Every call carries a `request_key`, chosen by the agent for one action, as described in [mcp-interface.md](mcp-interface.md#after-a-timeout-the-same-key-returns-the-same-job). Before any check, the layer looks it up among the keys of the token's name and reserves it, in one step, so two calls with one key can never both start a job:

- **A missing key, or one that does not match `^[a-z0-9][a-z0-9-]*$` with 4 to 64 characters,** is an error, and the checks below do not run.
- **A key the token has not used** is reserved for this call, and the checks below run as usual. If they end in an error, the key is freed, since an error makes no job; any other ending keeps it for the job it made.
- **A key the token used for the same `cmd`, `args` and `target`** runs no check again: the call answers with that request's job as it stands now, with `repeat: true` and when it was requested. While that request is still in its checks, the repeat waits for them, which end within the first call's own 30-second budget, and then answers with the job they made, or the error they found.
- **A key the token used for a different call** is an error naming that call's job, and the checks below do not run.
- **"The same" means:** `args` are compared as JSON values, so key order and spacing never matter, a number equals the same number however it is written, and a value of another type never equals it, so `true` never equals `1`; `target` is compared as sent, so one left out matches only one left out, whatever `default_target` says.

1. **Name** (error). `cmd` follows every name rule in [commands.md](commands.md), checked one by one so a refusal names the rule that was broken.
2. **Folder** (denial). The name maps to its folder, `lxd.snapshots.create` to `commands/lxd/snapshots/create/`, which must exist and hold a `command.yaml`; otherwise the command does not exist. A valid name contains no `/` and no part made of dots, so the path can never leave `commands/`: tricks like `cmd="../../etc"` fail the name check.
3. **Pack** (denial). The command's pack has its entry in `packs.lock` and, when it was installed from git, still matches its hash, as described in [commands.md](commands.md#installing-a-pack).
4. **Manifest** (denial). `command.yaml` loads and is valid, as described in [commands.md](commands.md); otherwise the command is broken.
5. **Disabled** (denial). A command that a local override sets to `disabled` is refused, as described in [commands.md](commands.md#local-overrides).
6. **Size, schema and target name** (error). `args`, as compact JSON, fits the command's size limit, as described in [configuration.md](configuration.md#limits), and is validated against the manifest's JSON Schema, every `pattern` in it matched with RE2, which never backtracks, as described in [commands.md](commands.md#commandyaml), and `target` names a known target, or is left out with a `default_target` set. No string anywhere in `args` holds a NUL character or a lone surrogate, such as `\ud800`: no command line can carry a NUL, and UTF-8 cannot write a lone surrogate, to a command line or to the audit log, so both are refused here, naming the argument and the character, before anything else sees them. Both are checked together, so one answer names every problem in either.
7. **Target allowed** (denial). The target is one the command may run on, as described in [targets.md](targets.md). The denial names the targets that are allowed.
8. **Active jobs** (denial). The token has fewer active jobs, running or waiting for approval, than its limit, 20 unless `limits.active_jobs_per_token` says otherwise, as described in [configuration.md](configuration.md#limits). The denial says how many are active.
9. **Validator** (denial). The validator named in the command's `validate` field, if it has one, accepts the arguments.
10. **Log.** The request is written to the audit log. When the entry cannot be written, the request is denied, and the failure is reported on the server's console.
11. **Approval.** A command whose execution is `manual` waits for a person, as described in [approvals.md](approvals.md). An `auto` command goes straight to step 13.
12. **Check again.** After an approval, the pack's hash, the effective execution and the target group are compared with what was recorded at step 10. If any of them changed, the job ends as `cancelled`, as described in [approvals.md](approvals.md#while-a-job-waits).
13. **Run.** The job starts.

Every check that needs no pack code comes before the validator, so a validator never runs for a request that would be refused anyway.

## Argument validators

A JSON Schema checks types and patterns. Rules that need real logic, such as "any instance except `db-primary`", go in a Python validator instead of a filtering language in YAML. The command names its validator in `command.yaml`, such as `validate: validate_args.py`, as described in [commands.md](commands.md#the-files-a-command-uses).

```python
"""Refuse upgrade targets that the argument schema cannot rule out."""
import json
import sys

from _helpers.instances import is_protected


def main():
    args = json.load(sys.stdin)
    if is_protected(args['instance']):
        print(f"instance '{args['instance']}' is protected and cannot be upgraded", file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
```

### The contract

- **Optional, and one per command.** Each command has its own validator; validators are not shared. Shared logic goes in the namespace's `_helpers/`.
- **Runs after the schema check,** so it always receives well-formed arguments and checks only what the schema cannot express.
- **Runs as a separate process on the gate machine,** never imported into the server. Each call runs the current file, so edits to a local pack apply on the next call without a restart, while an edit to a pack installed from git no longer matches its hash and refuses every command of that pack, as described in [commands.md](commands.md#installing-a-pack), and a buggy validator cannot crash the server or leave state behind.
- **Runs with the layer's own Python,** 3.12 or newer, the one `uv tool install` or `pipx` set up. A validator may import the standard library, its namespace's helpers and the `UsedBy` guard. Other libraries the layer installs for itself may be importable, but nothing promises them, and a pack installs no packages of its own; packages for a pack are on the [roadmap](../roadmap/pack-dependencies.md).
- **Runs with `python -B`,** so Python never writes compiled `.pyc` files, into `_helpers/__pycache__/` or anywhere else. A validated call then leaves the pack folder exactly as it was installed: a pack from git still matches its `packs.lock` hash, and a waiting job's pack hash does not change. `-B` only stops writing, so a `__pycache__/` folder or a `.pyc` file anywhere in `commands/` is refused, as described in [commands.md](commands.md#folder-rules): the only Python a validator loads from a pack is the source that was reviewed and hashed. Compiling a few small helpers on each call takes milliseconds.
- **Input:** the arguments as JSON on standard input.
- **Output:** exit code 0 accepts. Any other exit code denies, and what the validator printed to stderr becomes the denial reason that the agent sees and the log records. Only its last 4 KB is kept, or `limits.validator_stderr_kb`, at most 10 MB, with a marker saying how many bytes came before, as described in [configuration.md](configuration.md#limits). Within that, it is passed on as it is, so a crash shows the agent a traceback with the gate machine's paths, which give it nothing it can use, since it cannot reach the gate machine.
- **Timeout.** A validator that runs longer than 5 seconds is killed, and the request is denied: `validator timed out after 5 s`. It also gets no more than what is left of `run_command`'s 30-second budget, and when that runs out first, it is stopped and the request is denied: `validator did not finish within run_command's 30-second budget`. The engineer can change the limit, up to 30 seconds, with `defaults.validator_timeout_s`, described in [configuration.md](configuration.md#defaults).
- **Fail closed.** A crash, a timeout, or a non-zero exit all deny the request. A non-zero exit with nothing on stderr is denied with `validator exited <code> without giving a reason`, pointing at the validator.
- **Accept or reject, never modify.** A validator cannot change the arguments. The arguments the agent sent are the ones that are validated, logged and run.

### What a validator gets

A validator starts with a clean environment, `env -i`, and gets only what is listed here, however the server was started, from a terminal or as a service. The same validator then behaves the same either way, and nothing the engineer exported in their shell, such as a token or a Python setting like `PYTHONHOME` or `PYTHONWARNINGS`, reaches pack code unless the pack asks for it by name.

- **`HOME`** of the layer's own user, and **the fixed `PATH`** every command gets, as described in [wrappers.md](wrappers.md#starting-a-command). No locale is set, so Python reads and writes UTF-8 by itself.
- **`LAYER_COMMAND`** in its environment: the full name of the command being validated, for example `lxd.apt-upgrade`. Code that needs to know the command reads `os.environ['LAYER_COMMAND']`, never works it out from file paths.
- **`PYTHONPATH` pointing at its own namespace's folder,** such as `commands/lxd/`, so shared code is imported as a package: `from _helpers.instances import is_protected`. Importing through the `_helpers` package means a helper named after a standard module, such as `json.py`, can never shadow the real one.
- **The variables its pack asks for, by name.** A pack lists them in `validator_env` in its `pack.yaml`, such as `validator_env: [LXD_PROTECTED]`, as described in [commands.md](commands.md#packyaml). Each is passed from the server's own environment, with its value at the time of the call, to every validator of that pack; one the server's environment lacks is not set at all, and the validator sees it missing. A server run as a service gets its environment from the service file, so a variable a pack needs is set there, with `Environment=` in the systemd unit or `EnvironmentVariables` in the LaunchAgent.

## Shared helpers: `_helpers/`

Each namespace has its own helpers, at the root of the namespace. A command pack is therefore self-contained: copying its folder brings everything its validators need, and the pack is recognized once `packs.lock` has its entry, as described in [commands.md](commands.md#installing-a-pack).

```
commands/
├── lxd/
│   ├── _helpers/
│   │   ├── __init__.py
│   │   ├── instances.py
│   │   ├── instances.yaml       ← the commands that use instances.py
│   │   ├── snapshots.py
│   │   └── snapshots.yaml
│   └── apt-upgrade/
└── docker/
    ├── _helpers/
    └── restart-container/
```

- **Only at the root of a namespace.** A `_helpers/` inside a group or a command folder is refused at startup.
- **No sharing between namespaces.** A validator's `PYTHONPATH` reaches only its own namespace, so `_helpers` always means that namespace's helpers. Python cannot stop a validator from loading other files on purpose (see the last section), so a pack's own tests can check that no validator or helper reaches into another namespace.
- **The guard class comes from shell-gate-mcp itself,** not from a file in each pack, so every pack uses the same guard and no copy can drift.
- **Importable Python only.** Helpers hold data and pure functions, such as `PROTECTED` and `is_protected(name)`.
- **No side effects.** No SSH, no network, no writes. That keeps helpers fast, predictable and easy to test.
- **Never a command.** The `_` prefix keeps `_helpers` out of the command listing, and the name pattern makes it impossible to run.
- **Editing a helper changes every validator that imports it,** on the next call. Helpers therefore deserve unit tests of their own, in the pack.

### Usage lists: every helper knows who uses it

When someone edits a helper, they need to know exactly which commands the change affects. A comment listing them goes out of date without anyone noticing; a list the code checks cannot.

- **Every helper module declares a guard instance at module level,** for example `USED_BY = UsedBy(__file__)`.
- **Lists use full dotted names,** such as `lxd.apt-upgrade`: exactly what `LAYER_COMMAND` holds and what the audit log shows, so a search finds every use. Every name in a list belongs to the helper's own namespace.
- **The guard reads the YAML file with the same name next to the helper** (`instances.py` → `instances.yaml`), which lists the commands that use it.
- **When the helper is imported,** the guard compares `os.environ['LAYER_COMMAND']` with that list. If the command is not listed, it raises: `command 'lxd.apt-upgrade' uses lxd/_helpers/instances.py but is not listed in lxd/_helpers/instances.yaml`. The validator then fails, and the request is denied.
- **A missing `LAYER_COMMAND` also raises.** Unit tests of helpers set it explicitly.
- **Checking at import is enough.** A module's top-level code runs only on its first import in a process, and each process is one validator for one command.
- **Indirect use counts.** If `lxd.apt-upgrade` imports `middle`, which imports `instances`, then `lxd.apt-upgrade` must be listed in `instances.yaml` as well. The guard checks the running command, not the file that did the import, so each list shows the true reach of an edit.
- **The purpose is bookkeeping, not access control.** The list exists to keep the record of who depends on each helper accurate. A mistake in it denies a command loudly, which is intended: fail hard, nothing silent.

The guard class is called `UsedBy`, because it records which commands use a helper. A name such as `AllowedCommands` was rejected: it reads like a permission, and would invite trusting the list as a security boundary, which it is not.

### Checking the guards and the lists

- **The engine checks that every helper declares its guard.** At startup, and in `pack install` and `pack update`, it searches each module in every `_helpers/`, except `__init__.py`, for the line `USED_BY = UsedBy(__file__)`. It searches the text and never loads the helper. A helper without that line is reported like any other startup problem, so a missing guard is caught before the first call.
- **`__init__.py` must be empty.** It runs for every command that imports any helper, so code in it would reach them all with no usage list. The same checks refuse an `__init__.py` that holds anything, even a comment.
- **A declaration the search finds but Python never runs,** such as one inside a comment or in code that is never reached, passes the check. That is the pack author's mistake: the check is there to catch a forgotten guard early, not to read the code.
- **Every name in a list is a real command in the helper's own namespace,** which startup also checks.
- **Everything else is for the pack's own tests,** written at its author's choice, kept in the pack's repository beside the pack folder, as described in [commands.md](commands.md#a-packs-repository), and the engine runs none of them. For example: that every list is exact, by parsing every validator with `ast` and following its imports through `_helpers/`, so that a stale entry, for a command that no longer uses the helper, is caught as well as a missing one; and that no validator or helper imports, adds to `sys.path`, or loads by path anything from another namespace. The runtime guard catches only missing entries.

## Python imports are not a sandbox

These facts were checked by experiment and shape the rules above:

- **`..` does not work in an import from a validator.** Relative imports follow package structure, not folders on disk. A validator runs as a plain script, belongs to no package, and every relative import fails with `attempted relative import with no known parent package`.
- **Any code can still load code from anywhere.** A validator can add any folder to `sys.path`, load any file by path with `importlib`, or skip imports entirely and use `open()`, `exec()` or `subprocess`.
- **So import rules are discipline, not containment.** Checks on imports catch mistakes, but not code written on purpose to get around them. Real containment would need operating-system tools, such as a separate low-privilege user with no network. Python cannot provide it.
- **The real guarantee is who can write the files.** Validators and helpers are trusted code written by a human, and the agent can never write to the gate machine's copy of `commands/`.
- **They run with the layer's own rights,** able to read every key and token and to change the audit log, so installing a pack trusts its author with the whole gate, as the install review says, described in [commands.md](commands.md#installing-a-pack).
- **An imported module can tell which validator is running,** through `LAYER_COMMAND`. It cannot reliably tell which file imported it: its top-level code runs only on the first import, so later importers are invisible. None of this is tamper-proof, and none of it needs to be, for trusted code.
