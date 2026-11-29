# Decisions

Each entry records what was decided, why, and what was rejected. New decisions are added at the end; a decision that is reversed stays here, marked as superseded, with a link to the entry that replaces it.

## 1. The layer runs on the laptop, not on the target server

*2026-11-24*

- **Decision:** the MCP server runs on the laptop, where the SSH keys already are, and runs commands on the target server over SSH.
- **Why:** the agent gets no network path to the server at all, and nothing has to be installed on the server.
- **Rejected:** running the layer on the target server, reached through an SSH tunnel from the laptop. The agent's requests would have landed on the server itself, which is not what was wanted.

## 2. MCP, not a command-line client run through Bash

*2026-11-24*

- **Decision:** the agent reaches the layer as an MCP server. A command returns a job id at once, and the agent follows the output with that id.
- **Why:** job ids give the agent the output of long commands in steps, while they run, without a single long tool call. MCP also gives typed tool schemas, and works from any MCP client, including those that have no shell.
- **Rejected:** a small CLI that the agent runs through its shell tool in the background. It would have given live output and pipes, but job ids cover the same need inside MCP.

## 3. One MCP server

*2026-11-24*

- **Decision:** one server exposes every tool.
- **Why:** one process, one whitelist, one log and one token, and shared job state for the job tools. Several servers on the same laptop with the same SSH key would add no security.
- **Rejected:** one server per group of tools. A second server is justified only by a second environment with its own key.

## 4. One `run_command` tool, with commands defined as folders

*2026-11-24*

- **Decision:** a single `run_command(cmd=..., args={...})` tool. Each command is a folder under `commands/` with a `command.yaml`.
- **Why:** adding or changing a command must never require changing the server's code.
- **Rejected:** one MCP tool per operation. It would have given each operation its own schema and its own permission rule in the client, but every new command would have meant a code change.
- **Trade-off accepted:** MCP clients' per-tool permissions now cover `run_command` as a whole. Discovery moves to `list_commands()` and `describe_command()`, and the layer's tiers are the gate.

## 5. Arguments are always named, typed and closed

*2026-11-24*

- **Decision:** every argument is named, every schema sets `additionalProperties: false` at every level, and object arguments are always typed models, never free-form.
- **Why:** a misspelled argument must fail rather than be ignored, and a free-form object would let the agent set keys the whitelist never allowed.

## 6. Validators run as separate processes and only accept or reject

*2026-11-24*

- **Decision:** `validate_args.py` runs as a subprocess on the laptop, with the arguments as JSON on standard input. Exit 0 accepts; anything else denies, with stderr as the reason. A validator never modifies arguments.
- **Why:** edits apply without a restart, a buggy validator cannot crash the server, and the log always shows exactly the arguments that ran.
- **Rejected:** importing validators into the server process; letting validators rewrite arguments.

## 7. No live server checks in validators, for now

*2026-11-24*

- **Decision:** validators decide from the arguments and local data only.
- **Why:** it keeps validators fast and simple. `lxc` already reports a missing instance when the command runs.

## 8. One validator per command, shared code in `_helpers/`

*2026-11-24*

- **Decision:** each command has its own validator. Reusable code lives in `commands/_helpers/` as an importable package.
- **Superseded in part by decision 16:** reusable code now lives in each namespace's own `_helpers/`, not in one shared folder.
- **Why:** each command's rules stay in that command's folder, while common logic is written once.

## 9. The command name reaches validators through `LAYER_COMMAND`

*2026-11-24*

- **Decision:** the layer sets `LAYER_COMMAND` in each validator's environment.
- **Rejected:** working the command out from `sys.argv`, `__main__` or the call stack. These work but are indirect; the layer already knows the command and can just say so.

## 10. Every helper keeps a checked list of the commands that use it

*2026-11-24*

- **Decision:** each helper declares a guard instance that checks `LAYER_COMMAND` against the helper's same-named YAML list and raises if the command is missing. Unit tests check that every helper declares one and that every list is exact.
- **Why:** when a helper is edited, the engineer must see exactly which commands the change affects. A comment would go out of date by mistake; a list the code checks cannot.

## 11. Fail hard, nothing silent

*2026-11-24*

- **Decision:** every failure is loud and explicit. A bookkeeping mistake that denies a command in real use is accepted as the price of never passing anything quietly.
- **Details:** [failure-handling.md](failure-handling.md).

## 12. Refuse to start if any definition is invalid

*2026-11-24*

- **Decision:** at startup the server checks every command, validator and helper list, and refuses to start if any is invalid, reporting every problem at once.
- **Rejected:** starting anyway and reporting broken commands, which would let one problem go unnoticed while everything else worked.

## 13. Every decision lives in this repository

*2026-11-24*

- **Decision:** all decisions and rules are written in `docs/architecture/`. Nothing lives only in a chat or an assistant's memory.
- **Why:** memory can be lost. The repository keeps the full record, with its history.

## 14. The engine works with any server reachable over SSH; LXD is the first setup

*2026-11-24*

- **Decision:** nothing in the engine is tied to LXD. A command runs whatever its definition says on the target server, and LXD is the first setup it is built and tested for. The docs use `lxc` in their examples for that reason.
- **Superseded in part by decision 31:** LXD is an example, not a setup this repository is built around.
- **Why:** the commands are data, so the same engine manages any server once its commands are written. Limiting it to LXD would add nothing and would narrow who can use it.

## 15. Command names are dotted paths that start with a namespace

*2026-11-24*

- **Decision:** a command name is a dotted path. The first part is the namespace, every part in between is a group folder, and the last part is the command: `lxd.snapshots.create` lives in `commands/lxd/snapshots/create/`. Every command has a namespace. A dot is never the first or the last character, two dots never follow each other, and `_.` is refused. Every part starts with a lowercase letter, so a command name never starts with `_`. A folder is either a command or a group, never both.
- **Why:** namespaces let command packs sit side by side without name clashes, and groups keep a large pack organised. Mapping names one-to-one to folders means the name alone says where a command lives.
- **Rejected:** names without a namespace; folders that are both a command and a group.

## 16. Each namespace has its own helpers

*2026-11-24*

- **Decision:** helpers live in `_helpers/` at the root of each namespace, such as `commands/lxd/_helpers/`, and nowhere else. A validator's `PYTHONPATH` points at its own namespace, and no namespace may use another's helpers; a unit test enforces it. Usage lists name commands by their full dotted names, all from the helper's own namespace. The guard class comes from shell-gate-mcp itself.
- **Why:** a command pack must be self-contained, so that copying its folder installs it. Full names match `LAYER_COMMAND` and the audit log, so a search finds every use.
- **Rejected:** one shared `_helpers/` for every namespace, which would make installing a pack mean merging its helpers into a shared folder where names can clash; per-namespace helpers plus a shared folder, which would break self-containment again for any pack that used it; usage lists with names relative to the namespace.

## 17. Every namespace is a command pack with a `pack.yaml`

*2026-11-25*

- **Decision:** each namespace folder is a command pack and holds a `pack.yaml` with its name, version, description, authors, license and, optionally, a homepage. The name must equal the folder's name. Every audit entry records the pack's name and version and a hash of the whole pack folder.
- **Why:** a pack is meant to be shared and installed as a whole, so it needs a name and a version people can pin and report. The folder hash shows when an installed pack was edited locally.
- **Rejected:** packs without a metadata file.
- **Not yet decided:** how packs are installed by the first release. For now, a pack is installed by putting its folder in `commands/`.

## 18. Local overrides can only make a pack stricter

*2026-11-25*

- **Decision:** the instance's local configuration can turn off a command or a whole namespace and raise a tier from `auto` to `approve`. It can never lower a tier. A turned-off command is listed as turned off and refused with that reason.
- **Why:** the person running the server must be able to tighten a pack they did not write without forking it, while anything that loosens a pack changes its files and goes through review.
- **Rejected:** overrides in both directions; no overrides at all.
- **Superseded by decision 40:** overrides now work in both directions, and the tiers are now called execution: `manual` and `auto`.

## 19. One instance manages one target server, for now

*2026-11-25*

- **Decision:** each running instance talks to exactly one target server. Another server means another instance, with its own SSH key, token, `commands/` and audit log, as for a separate environment in decision 3.
- **Why:** it keeps the first version simple and gives each server its own keys and log.
- **Rejected for now:** several named targets per instance, chosen by a `target` argument on `run_command`.
- **Superseded by decision 28:** an instance now manages several targets.

## 20. Packs are installed from pinned sources, locked, and reviewed before they apply

*2026-11-27*

- **Decision:** a person on the laptop installs, updates and removes packs with `shell-gate pack`; the agent never gets a tool for it. A pack comes from a git repository at a tag or a commit, optionally from a subfolder, or from a local path. Branches are refused, and a tag is recorded as its commit. `commands/packs.lock` records every pack's source, commit, version and hash, and a pack installed from git must match its hash or the server refuses to start; local packs are marked as local and skip that check. Installs and updates are fetched into a staging folder, summarised with the safety-relevant changes, shown as a full diff, and applied in one step only after a yes. A pack whose name is taken can be installed under another name with `--as`, which rewrites only the name in `pack.yaml` and the namespace in its usage lists.
- **Superseded in part by decision 21:** a taken name is now refused, with no `--as`.
- **Why:** an installation must be repeatable and checkable, edits to an installed pack must not run unnoticed, and installing a pack is where trust in its author is given, so that moment needs a real review.
- **Rejected:** installing from branches; a lock file that is strict for local packs too; updates without a built-in review; refusing a taken name with no way around it.

## 21. A taken pack name is refused, with no way to install under another name, for now

*2026-11-28*

- **Decision:** installing a pack whose name is already taken is refused, naming the installed pack that holds it. An installed pack is never overwritten by a different one. `--as` is dropped.
- **Why:** pack files write full command names, such as `lxd.apt-upgrade` in a usage list. Renaming a pack makes every name it writes go stale unless the installer rewrites them, and an installer that rewrites code changes what was reviewed. A clash is rare, and a fork with its own name covers it. Adding renaming later is easy; removing it once packs depend on it is not.
- **Rejected for now:** `--as` with rewriting; `--as` with names relative to the pack, which would need no rewriting but changes usage lists and `LAYER_COMMAND`. Both are on the [roadmap](../roadmap/install-under-another-name.md).

## 22. Work for after the first release lives in `docs/roadmap/`

*2026-11-28*

- **Decision:** features and tasks set aside for later each get a file in `docs/roadmap/`, with what they are, why they wait, and any design discussed so far. A roadmap entry is not a decision: when one is picked up, it becomes a planning task, its decisions go into the architecture docs, and its roadmap file is removed.
- **Why:** an idea set aside must not be lost, and must not be mistaken for something decided.
- **Rejected:** a "Later" section in `planning-tasks.md`, which mixed work for the first release with work after it.

## 23. A pack that a local override names cannot be removed

*2026-11-28*

- **Decision:** `shell-gate pack remove` refuses while any local override names the pack or one of its commands, and lists every such override to delete first.
- **Why:** startup refuses an override that names something that does not exist, so that a misspelled override can never quietly do nothing. Removing the pack anyway would leave the server unable to start, far from the step that caused it.
- **Rejected:** removing the pack and warning about the leftover overrides; deleting the overrides along with the pack, which would change the person's own configuration without asking.

## 24. Approvals come from laptop commands and built-in channels: Telegram and Slack first

*2026-11-28*

- **Decision:** an `approve`-tier job is approved or rejected through `shell-gate approve` and `shell-gate reject` on the laptop, which always exist, or through a channel that brings the request to the person and their answer back. Channels are built into shell-gate-mcp as optional extras, turned on in the instance configuration, connect out from the laptop only, and sit behind one interface. The layer, not the channel, checks every answer. Telegram and Slack ship in the first release.
- **Why:** an engineer must be able to rely on the tool without watching for approvals, so requests must reach them wherever they are. A channel holds a token and sits on the approval path, so it is reviewed with the engine rather than installed from anywhere like a pack. An approval must never pass through anything an agent controls.
- **Rejected:** laptop commands alone, which let a request wait unnoticed; approving through the MCP client, which runs in the agent's VM; approving through another AI agent, such as OpenClaw; channels installed like packs; apps that need a public address connecting in to the laptop, such as WhatsApp and Microsoft Teams.
- **Later:** more channels, and channels written by others, are on the [roadmap](../roadmap/more-approval-channels.md).

## 25. While a job waits for approval, the agent can keep working and can withdraw it

*2026-11-28*

- **Decision:** `run_command` answers `pending` at once, and `wait_job` returns `pending_approval` while nobody has decided. Other jobs run as usual meanwhile. The agent can withdraw a waiting job with `cancel_job`, which ends it as `cancelled`, edits every channel's message about it, and stops its buttons working. A command's `timeout_s` counts only the time it runs.
- **Why:** jobs are independent, so one waiting request must not block the rest, and an agent whose plan changed must be able to take a request back before a person approves something no longer wanted.
- **Rejected:** blocking the agent's other commands while a request waits; counting the wait towards `timeout_s`, which would let a slow approval kill a command before it starts.

## 26. Unapproved requests end as `rejected` or `expired`

*2026-11-28*

- **Decision:** two new job states. `rejected` means a person said no, and carries who, through which channel, and their reason if they gave one. `expired` means nobody decided in time: 30 minutes after the request by default, changed in the instance configuration. An expired request's messages are edited and its buttons stop working. Asking again always makes a new job.
- **Why:** the agent must know whether a person said no or simply was not there, and why, so it does not retry blindly. An approval given long after the request would approve something made when the target server was in a different state.
- **Rejected:** requests that never expire; reporting a rejection or an expiry as a plain `failed` or `cancelled`; reopening an old request instead of making a new job.

## 27. The audit log has one line per event, approval steps included

*2026-11-28*

- **Decision:** the audit log records every step of a job as its own line, each carrying the job id: the request, its delivery to the channels, every decision with who, when, where and any reason, withdrawals, expiries, ignored answers, failed deliveries, the start and the final state. The job's `result.json` repeats the approval decision.
- **Why:** the log is append-only, and an approval happens after the request, so a request's story is a series of events. Ignored answers and failed deliveries are exactly what a person reviewing the log needs to see.
- **Rejected:** one line per request, which an append-only log cannot fill in after the fact; leaving ignored answers out of the log.

## 28. An instance manages several targets, allowed through groups and picked by name

*2026-11-28*

- **Decision:** the instance configuration defines named targets, each with a `protocol` (`ssh` or `self`), and groups of targets. A `default_group` says where commands may run, and target overrides set another group for a whole pack or a single command; a command's override beats its pack's, which beats the default. Rules name groups only, never single targets. `run_command` takes an optional `target` by name, defaulting to `default_target`; without either, the call is refused. `describe_command` lists the targets a command may run on. Nothing is allowed until the engineer allows it, and there is no switch that allows everything. Packs and validators never see targets.
- **Why:** real work spans machines, such as `lxc` on a server and `git` on the laptop, and the engineer must decide where each command may run. Naming a target keeps every connection detail away from the agent. Groups keep the rules organised, and a pack's author cannot know anyone's machines.
- **Rejected:** the agent sending connection details, such as user, port and key file, which would let it choose the key the layer logs in with; a global switch that allows every target, which would sooner or later be left on; rules that mix groups and single targets; target rules inside packs.
- **Superseded in part by decision 41:** target overrides now sit in `command_overrides.targets`, not in a `target_overrides` section.

## 29. Each SSH target has its own key, a pinned host key and forced safety options

*2026-11-28*

- **Decision:** the layer uses a dedicated key for each SSH target, with no passphrase and permissions checked at startup. It runs the system's OpenSSH client with its key, `IdentitiesOnly`, its own pinned `known_hosts`, `BatchMode` and no forwarding forced on the command line. The owner's `~/.ssh/config` is ignored unless the engineer sets `ssh_config_host` for a target, and then the settings that applied are recorded with every job. The host key is confirmed once by a person and a change is refused. On the server, a dedicated user with a locked password logs in with a key limited by `restrict,from=`.
- **Why:** the layer must never log in with the owner's personal keys, hand the server the owner's SSH agent, or connect to a machine that took over a server's address. The owner's SSH configuration is convenient but changes for unrelated reasons, so its effect must show in the log.
- **Rejected:** a Python SSH library, since OpenSSH is the most widely reviewed client and scripts already rely on it; `sudo` rules and forced commands on the server, which cannot limit scripts or would mean installing code there.

## 30. The laptop can be a target, with a required `run_as`

*2026-11-28*

- **Decision:** a `self` target runs commands on the laptop. It is defined by the engineer, never used as a fallback, and needs `run_as`, the real name of the user its commands run as. If it is the layer's own user, commands run directly; otherwise they run through `sudo -u`, checked at startup. `exec` commands run without a shell.
- **Why:** some work, such as `git` in repositories on the laptop, cannot happen in the agent's VM. The laptop also holds the layer's keys, log and tokens, so the engineer must choose knowingly whether laptop commands can reach them. A real user name says exactly what will happen.
- **Rejected:** the laptop as the default target; a default for `run_as`; a placeholder such as `owner`, which reads differently on every laptop.

## 31. This repository is the engine; packs live in their own repositories

*2026-11-28*

- **Decision:** this repository holds the engine and its docs only. Command packs, such as one for LXD or one for `git`, live in their own repositories and are installed with `shell-gate pack`. These docs use `lxc` and `git` only as examples, and hold no setup details, tasks or open questions about them.
- **Why:** the engine is generic, and anything specific to one kind of server would tie it to that server and age with it. A pack's author knows their tools; the engine does not need to.
- **Rejected:** shipping packs in this repository; treating LXD as the setup the engine is built around.

## 32. `shell-gate target test` checks a target the way a job uses it

*2026-11-28*

- **Decision:** the test connects with exactly the options a job uses and runs `true` and a one-line script through `bash -s`, as the `run_as` user on a `self` target. Each failure is named in plain words. It checks nothing from a pack, makes no job, and is written to the audit log.
- **Why:** a target that fails only on the first real job leaves the agent with a confusing error and the person with a debugging session. Testing both ways the layer runs commands catches a missing `bash` as well as a refused key.
- **Rejected:** a bare connection test, which would pass while scripts still fail; checking a pack's tools, which the engine knows nothing about.

## 33. The MCP server listens on one address, admits listed clients only, and gives each client its own token

*2026-11-28*

- **Decision:** the `listen` section requires an `address` on one of the laptop's own network interfaces, never one that listens everywhere, and takes a port that defaults to 8750; a taken port stops startup. `allow_from` is required and lists the exact client addresses; any other address is refused before its token is checked. TLS is a required choice, `off` or a certificate, with `shell-gate tls init` in the first release. Each client has its own named token of 256 random bits, kept on the laptop only as a hash, revoked by name, with no expiry and no grace period on rotation. The firewall rule is an optional extra step, guided in the docs with warnings about what a mistake does; the layer never changes the firewall itself.
- **Why:** Linux accepts traffic for its own addresses on any network card, so a private address alone does not keep other machines out, and a check the layer enforces itself holds whatever the firewall does. Another VM on the same network can take a token sent in plain HTTP, so the choice must be made knowingly. Named tokens tell the log which client acted and let one client be cut off alone.
- **Rejected:** a default listen address; picking another port when one is taken; plain HTTP or TLS by default; one shared token; storing tokens in plain text; the layer changing the firewall; a required firewall, whose silent failures, such as rules lost on reboot, make it a poor only layer.
- **Superseded in part by decision 57:** the docs no longer guide a firewall step.

## 34. `command.yaml` names the script and the validator

*2026-11-29*

- **Decision:** a command names its script in `script` and its validator in the optional `validate` field, each a plain file name inside the command's own folder. A named file that does not exist stops startup, and so does any file in a command folder other than `command.yaml` and the files it names.
- **Why:** with fixed file names, a deleted or misspelled validator makes a command quietly run with no validation, and a validator copied into the wrong folder starts checking a command nobody chose. Named files make every such mistake fail loudly, and `command.yaml` alone tells what a command runs and what checks it.
- **Rejected:** fixed file names such as `run.sh` and `validate_args.py`; naming one file and finding the other by a fixed name.

## 35. The helper guard class is called `UsedBy`

*2026-11-29*

- **Decision:** each helper declares its guard as `USED_BY = UsedBy(__file__)`.
- **Why:** the list is bookkeeping: it records which commands depend on a helper, so whoever edits it knows what the change affects. `UsedBy` says that, and matches the YAML file and the guard's error message.
- **Rejected:** `AllowedCommands`, which reads like a permission and invites trusting the list as a security boundary. Python cannot stop a validator from loading a file on purpose; the real boundaries are the whitelist, the schema and the tier.

## 36. An instance's configuration is one YAML file at `~/.config/shell-gate/config.yaml`

*2026-11-29*

- **Decision:** each instance has one YAML configuration file, at `~/.config/shell-gate/config.yaml` by default (following `XDG_CONFIG_HOME`), or another path given with `shell-gate serve --config`. Startup refuses the file if anyone but its owner can read it. It lives outside `commands/`.
- **Why:** everything the engineer writes by hand is already YAML, so a second format would mean a second set of rules. `~/.config/` is where a user's settings belong on Linux and where the SSH keys already live. The file holds channel tokens, so it is protected like a key.
- **Rejected:** TOML or JSON beside YAML; settings spread over several files; a file inside `commands/`.

## 37. `config.yaml` is written by hand only; commands write their own files

*2026-11-29*

- **Decision:** no `shell-gate` command writes to `config.yaml`. `target add` saves host keys in the instance's own `known_hosts`, `token create` and `token revoke` keep names and hashes in `tokens.yaml`, and `target init` and `rotate-key` write the SSH keys in `keys/`, all next to the configuration file in use and each readable only by its owner. A target's definition has no `host_key` field.
- **Why:** a command that rewrites YAML loses the engineer's comments and layout, and can clash with an edit open in an editor. The SSH options already use the instance's own `known_hosts`, so a host key in the target's definition was a second copy of the same fact.
- **Rejected:** commands that edit `config.yaml`; a `host_key` field beside `known_hosts`.

## 38. An SSH target's key is always `keys/<target>_ed25519`

*2026-11-29*

- **Decision:** a target's definition has no `key` field. The layer uses `keys/<target>_ed25519` next to the configuration file in use, which `shell-gate target init` creates. An SSH target without that file stops startup, naming the command that creates it.
- **Why:** the command that creates the key already decides where it lives, so a path typed into `config.yaml` was a second copy of that fact, and a typo in it could pick the wrong key. Without the field, a target can never be pointed at the owner's personal key.
- **Rejected:** a `key` field, with or without a default.

## 39. Approval channels are configured under `approvals`, with people listed by numeric ID

*2026-11-29*

- **Decision:** the `approvals` section sets `expire_after_min`, 30 by default, and lists the channels that are on, each with its tokens, where it posts and a required, non-empty `allowed_users`. People are listed by the app's numeric user ID, never by username or display name. A listed channel whose extra is not installed stops startup.
- **Why:** a username can be changed or given up and claimed by someone else, and a display name is not unique, so either could let a stranger's answer count as an approval. An ID never changes and is never reused. An empty list would turn a channel on with nobody, or everybody, able to answer.
- **Rejected:** usernames or display names; allowing anyone in the configured chat; a channel that turns on without an `allowed_users` list.

## 40. A command's execution is `manual` or `auto`, and the engineer can override it either way

*2026-11-29*

- **Decision:** the `tier` field in `command.yaml` is now `execution`, with the values `manual`, which waits for a person to approve it, and `auto`, which runs as soon as the agent asks. The instance configuration's `command_overrides` holds one sub-section per kind of override, with `execution` the first. It sets `manual`, `auto` or `disabled` for a whole pack or a single command; a command's entry beats its pack's, which beats the pack's own `command.yaml`. An override can switch a `manual` command to `auto` as well as the other way round. `disabled` exists only as an override. `list_commands()` and the audit log show the effective execution and whether an override set it, and `pack update` lists every override that changes what the new version's author chose.
- **Why:** `manual`, `auto` and `disabled` say plainly how a command runs, where `approve` and `off` were each read the wrong way. The laptop is the engineer's, and the configuration file lives where the agent can never write, so the engineer decides how each command runs; making every change visible keeps that decision from going unnoticed. A general `command_overrides` leaves room for other kinds of override.
- **Rejected:** overrides that can only make a pack stricter; a section named `restrictions`; the values `approve` and `off`.

## 41. Target overrides move into `command_overrides.targets`

*2026-11-29*

- **Decision:** the per-pack and per-command target groups sit in `command_overrides.targets`, beside `execution`. The `target_overrides` section is gone. The rules are unchanged: a command's entry beats its pack's, which beats `default_group`, and an entry replaces the group.
- **Why:** both say how a pack or a single command behaves on this laptop, with the same structure and the same order, so one section with a sub-section for each kind keeps them together and leaves room for more.
- **Rejected:** a separate `target_overrides` section.

## 42. Every YAML file is read as YAML 1.2, and settings take words, not on and off

*2026-11-29*

- **Decision:** every YAML file the layer reads is loaded with `ruamel.yaml`'s pure-Python safe loader, which follows YAML 1.2. A setting's "not used" value is the word `disabled`, so `tls: off` becomes `tls: disabled`. A boolean where a word is expected is refused. A test pins the loader's behaviour.
- **Why:** under YAML 1.1, which PyYAML and the libyaml-based loaders follow, `off`, `on`, `yes` and `no` become booleans, so a value written as a word could arrive as `false`. YAML 1.2 keeps words as words, and `disabled` reads the same to a person and to the loader whichever rules apply.
- **Rejected:** PyYAML, which supports only YAML 1.1; PyYAML with its boolean rule patched out, which is easy to get subtly wrong; StrictYAML, which refuses normal YAML such as the flow lists these docs use; keeping `off` as a value.

## 43. The tail is an argument on `read_output`; search is its own tool

*2026-11-29*

- **Decision:** `read_output` takes `tail=N` in place of `cursor`, to start at the last N lines; both together are refused. `search_output(job_id, pattern, max_matches)` returns the matching lines with their line numbers, and says whether there were more.
- **Why:** an argument fits when the answer keeps its shape, and the tail is still lines and a cursor. A search answers with matches and line numbers, so as an argument it would make one tool return two shapes depending on what was passed.
- **Rejected:** separate `tail_output` and `search_output` tools; both as arguments on `read_output`.

## 44. `search_output` takes plain text, not a regular expression

*2026-11-29*

- **Decision:** the `pattern` of `search_output` is plain text, with an optional `ignore_case`. Regular expressions are on the roadmap.
- **Why:** a regular expression from the agent would run inside the layer, and Python's `re` has no time limit, so one bad pattern could stall the gate for every job. Plain text covers what an agent searches job output for.
- **Rejected for now:** regular expressions, with or without a time limit.

## 45. A quick command says `response: immediate`, and `run_command` answers with its output

*2026-11-29*

- **Decision:** `command.yaml` takes an optional `response`: `async`, the default, or `immediate`. For an immediate command, `run_command` waits for the job to end and answers with its state, exit code and the first page of output. It is still a full job, which `wait_job` and `read_output` can read again. An immediate command must set its own `timeout_s`, of at most 30 seconds. A manual command answers `pending` at once whatever its `response`.
- **Superseded in part by decision 85:** `run_command` now waits up to `wait_s`, 5 seconds by default, for every command that is not manual.
- **Why:** the pack's author knows which commands are quick, and a flag makes the answer predictable: the agent sees in `describe_command` what it will get, where a fixed wait would make one command come back finished one day and running the next. The 30-second cap keeps a blocking call clear of the MCP client's own tool-call timeout.
- **Rejected:** `run_command` always waiting a few seconds before it answers; an immediate command relying on the instance's default `timeout_s`, which a pack's author cannot know.

## 46. `timeout_s` has an instance-wide default, and a command sets its own only when it needs to

*2026-11-29*

- **Decision:** `timeout_s` is optional in `command.yaml`. When it is left out, `defaults.timeout_s` in the instance configuration applies, or the built-in default when that is not set. A command's own value always wins.
- **Why:** most commands do not need a limit of their own, and repeating one in every `command.yaml` hides the few that do.
- **Rejected:** a required `timeout_s` in every `command.yaml`.

## 47. The default `timeout_s` is 600 seconds

*2026-11-29*

- **Decision:** a command whose `command.yaml` sets no `timeout_s` may run for 600 seconds, unless `defaults.timeout_s` says otherwise.
- **Why:** ten minutes covers listing, restarting, snapshots and pulls with room to spare, while a hung command is killed instead of lingering for an hour. A longer limit then appears only where a `command.yaml` asks for it.
- **Rejected:** no default limit; an hour, which lets a hung command hold on for too long.

## 48. A validator may run for 5 seconds, changed for the whole instance

*2026-11-29*

- **Decision:** a validator that runs longer than 5 seconds is killed and the request is denied. The engineer changes the limit for the whole instance with `defaults.validator_timeout_s`, up to 30 seconds; startup refuses a higher value.
- **Why:** a validator decides from the arguments and local data only, so it should finish in a fraction of a second, and every `run_command` waits for it. Five seconds absorbs a slow moment; a validator that reaches it is broken. The cap keeps the wait inside `run_command` clear of the MCP client's own tool-call timeout.
- **Rejected:** a limit set by each pack, whose author cannot know the laptop it runs on.

## 49. `wait_job` blocks for 30 seconds by default, and never longer

*2026-11-29*

- **Decision:** `wait_job` waits 30 seconds when the agent gives no `timeout_s`, and refuses a longer one. The cap is fixed, not an instance setting.
- **Why:** many MCP clients give up on a tool call after 60 seconds, the TypeScript MCP SDK's default, and a client that gives up first leaves the agent with a timeout error instead of an answer. Thirty seconds leaves a margin, and matches the cap on immediate commands and validators. A long, quiet job then costs one short call every 30 seconds.
- **Rejected:** a longer or unlimited wait; the cap as an instance setting, which would break with some clients and not others.

## 50. Startup checks every SSH target, reports the result, and starts anyway

*2026-11-29*

- **Decision:** after its other checks pass, startup runs the same check as `shell-gate target test` against every SSH target and reports each result on the console and in the audit log. A target that cannot be reached does not stop startup; a broken definition still does. A job for a target that cannot be reached fails before anything runs, with the same message.
- **Why:** with several targets, one machine switched off must not stop work on all the others. Reporting every result at startup still makes a broken target loud the moment the server starts, not on the first real job.
- **Rejected:** refusing to start when any target cannot be reached; not checking the targets at startup at all.

## 51. The server teaches the agent through its MCP `instructions` and tool descriptions

*2026-11-29*

- **Decision:** the guidance on how to use the gate (jobs, approvals, denials, targets, and when to stop and ask) is sent as the server's MCP `instructions` and written into each tool's description. No skill or plugin for a client ships with the server.
- **Why:** every MCP client receives the instructions with nothing to install, and they ship with the server, so they never describe an older version of the tools. A plugin would serve one client only, and could not carry the connection settings, which differ on every laptop and include a token.
- **Rejected:** a skill or plugin bundled with the server, now or on the roadmap.

## 52. Skills that use the gate are out of scope

*2026-11-29*

- **Decision:** this repository holds no skills and no rules for them. A skill that uses the gate for a task, such as a backup, can combine any packs and lives wherever its author keeps it. Every step it takes is an ordinary `run_command` call, checked by the layer.
- **Why:** a skill is the agent's side of the work, and the layer only ever sees the calls it makes. A task often spans several packs, so tying a skill to one pack, or to the engine, would give it the wrong home.
- **Rejected:** skills shipped with the engine; skills tied to a single pack.

## 53. The first release runs on Linux only

*2026-11-29*

- **Decision:** the layer runs on Linux only in the first release. On any other system, startup refuses before any other check. File locations come from a library that knows each system's standard places, such as `platformdirs`. macOS and Windows are on the roadmap.
- **Why:** several guarantees rest on Linux behaviour: owner-only file permissions, `exec` passing a real list of arguments, `sudo -u` and `bash` for the `self` target, and the network reasoning behind `allow_from`. macOS would cost mostly docs, setup scripts and testing; Windows would reopen the design of `exec`, the `self` target and the permission checks. Running half-checked on a system the layer was not built for would break "nothing silent".
- **Rejected:** macOS or Windows in the first release; running the layer in Docker to cover them, which hides the agent's address from `allow_from` and turns the `self` target into the container.
- **Superseded in part by decision 54:** the first release runs on macOS too.
- **Superseded in part by decision 55:** file locations no longer come from a library; both systems use the same paths.

## 54. The first release runs on macOS too

*2026-11-29*

- **Decision:** the first release supports Linux and macOS. On any other system, startup refuses before any other check. What differs on macOS (where files live, the VM tools and firewall, the `run_as` setup, `bash` 3.2, service files and testing) is settled in its own planning task. Windows stays on the roadmap.
- **Why:** macOS shares the Unix behaviour the layer's guarantees rest on: owner-only permissions, a real list of arguments for `exec`, `sudo -u` and `bash`. Supporting it costs docs, setup scripts and testing, not a new design.
- **Rejected:** Windows in the first release, which would reopen the design of `exec`, the `self` target and the permission checks.

## 55. Configuration and storage use the same paths on Linux and macOS; storage lives apart

*2026-11-29*

- **Decision:** on both systems the configuration lives in `~/.config/shell-gate/` and the job folders and audit log in `~/.local/state/shell-gate/`, following `XDG_CONFIG_HOME` and `XDG_STATE_HOME`. The layer works the paths out itself. A configuration file other than the default must set `storage.dir`. A running server locks its storage folder, and the folder can be read only by its owner.
- **Why:** one set of paths keeps every doc, setup step and message the same on both systems, as many command-line tools on macOS already do, and avoids the space in `Application Support`. Job output grows without limit, so it stays apart from the small, hand-kept configuration. The required `storage.dir` and the lock keep two instances from sharing an audit log.
- **Rejected:** macOS's `~/Library/Application Support/`; a library choosing each system's places; storage next to `config.yaml`; a default storage folder for any configuration file.

## 56. On macOS the docs use UTM, and the VM gets a fixed address on both systems

*2026-11-29*

- **Decision:** the macOS docs use UTM as their main example, with Parallels and VirtualBox covered briefly. The `allow_from` reasoning applies on macOS as on Linux. On both systems the docs tell the engineer to give the VM a fixed address.
- **Why:** UTM is free and uses Apple's own VM network. macOS, like Linux, accepts traffic for its own addresses on any network card, so `allow_from` is just as necessary there. An exact address in `allow_from` locks out a VM whose address changes, so the address must not change.
- **Rejected:** a macOS example built on a paid VM tool; leaving the VM's address to chance.

## 57. The docs do not cover the firewall

*2026-11-29*

- **Decision:** the guided firewall step is removed, for Linux and macOS alike. A firewall is the engineer's own choice, outside this project: the docs do not cover it, and the layer never changes it. `allow_from` remains the required check.
- **Why:** setting up a firewall is operations work that the MCP server does not depend on, and every system and VM tool needs its own rules and warnings. The layer's own `allow_from` already keeps other machines out, whatever the firewall does.
- **Rejected:** guiding the firewall step for each system.

## 58. On macOS the `run_as` user is a hidden account made with `dscl`

*2026-11-29*

- **Decision:** the macOS setup script for a `self` target's `run_as` user creates a hidden account with `dscl`, with no password and a home folder, adds the shared group with `dseditgroup`, and writes the `sudo` rule to `/etc/sudoers.d`, as on Linux. The startup checks are the same on both systems.
- **Why:** a hidden account with no password exists only for the layer's commands: it cannot be used to log in and does not clutter the login screen.
- **Rejected:** `sysadminctl -addUser`, which makes a normal login user.

## 59. A `self` target needs `bash` 5 or newer, on Linux and macOS

*2026-11-29*

- **Decision:** scripts on a `self` target run with `bash` 5 or newer, called by its full path. On macOS that is Homebrew's `bash`, at `/opt/homebrew/bin/bash` or `/usr/local/bin/bash`, never the system's `/bin/bash`. Startup refuses a `self` target with an older `bash`, naming what it found and how to install a newer one.
- **Why:** Ubuntu and other distributions ship `bash` 5, while macOS ships 3.2, which lacks features such as associative arrays and stops a `set -u` script on an empty array. A pack tested on one laptop must behave the same on another, so the Mac is made to match Linux, at the cost of one checked install step. Homebrew's `bash` lives beside the system's, which macOS protects, so nothing else on the Mac changes.
- **Rejected:** the system's `bash` 3.2 on macOS, with notes for pack authors; a setting pointing at any `bash`, which would make a pack behave differently on each laptop.

## 60. The `listen` check finds the laptop's addresses with `psutil`

*2026-11-29*

- **Decision:** startup lists the laptop's network interfaces and their addresses with `psutil`, on Linux and macOS alike.
- **Why:** one widely used library gives one code path for both systems, tested once.
- **Rejected:** reading the output of `ip` on Linux and `ifconfig` on macOS, which means two parsers that break when either output changes.

## 61. The server runs as the engineer's user, with a service file for each system, never as root

*2026-11-29*

- **Decision:** `shell-gate serve` runs in the foreground. The docs give a systemd user unit for Linux and a LaunchAgent for macOS, each starting the server at login and restarting it if it crashes; the layer never installs them. Startup refuses to run as root.
- **Why:** the keys, the configuration and the storage belong to the engineer's user, so the server has no reason to hold more rights than that user, and a root server would put every target's key behind one mistake. A file to copy keeps the server running without the layer touching the system's service setup.
- **Rejected:** a system-wide service running as root; the layer installing its own service.

## 62. Finished job folders are kept for 30 days, and the server cleans up by itself

*2026-11-29*

- **Decision:** the server removes finished job folders older than 30 days, or `storage.keep_jobs_days`, at startup and once a day. A running or waiting job is never removed. Each clean-up is written to the audit log, which keeps every job's record after its folder is gone.
- **Why:** job output grows without limit, and a clean-up nobody has to schedule is one nobody forgets. The audit log already holds what happened, so removing a folder loses only the full output.
- **Rejected:** keeping job folders forever; leaving clean-up to a scheduled task the engineer sets up.

## 63. The layer only ever appends to the audit log; rotation is the system's job

*2026-11-29*

- **Decision:** the layer never touches the audit log except to add a new entry: it never deletes, shortens, rewrites or rotates it. It opens `audit.log`, appends and closes it for every event, so any rotation tool that renames the file, such as `logrotate` or `newsyslog`, works with no setup. The docs warn against rotation that copies and then empties the file, and do not cover setting a tool up.
- **Why:** the audit log is the record of everything the agent did, and a layer that could trim it could be made to forget. Rotation is operations work that system tools already do well. Reopening the file for every entry means a renamed file never receives an entry after it is moved.
- **Rejected:** the layer deleting old entries; the layer rotating the log itself, such as one file per month; keeping the file open between entries, which would need a signal after every rotation.

## 64. The audit log is JSON Lines, and `shell-gate log` shows it to a person

*2026-11-29*

- **Decision:** each audit log entry is one JSON object on one line. `shell-gate log` prints the entries as readable lines, filtered by job, by denials, by time, or following new events, and reads rotated files next to `audit.log` as well. It never changes any file.
- **Why:** named fields make the file reliable to search with `grep` and `jq`, where an argument containing a space or a quote would shift a column. A person still gets a readable view, without the file having to be written for reading.
- **Rejected:** readable columns as the file's own format; a separate viewer or report.

## 65. `shell-gate log --summary` counts the events worth a look

*2026-11-29*

- **Decision:** `shell-gate log --summary` counts, over a period, denied requests by command and reason, rejections, expiries, ignored approval answers, refused connections by address, and timed-out or lost jobs. It only reads, and sends no alerts.
- **Why:** these are the signs of an agent pushing against the whitelist, of someone else trying the gate, or of a target in trouble, and a count with its reasons shows them without reading the whole log.
- **Rejected:** alerts in the first release.

## 66. Unit tests use a fake runner; integration tests use a throwaway OpenSSH server

*2026-11-29*

- **Decision:** the layer sends commands through one runner per protocol. Unit tests replace it with a fake runner that records the exact `ssh` command line, arguments and standard input, and assert on them. Integration tests on Linux CI run against an OpenSSH server in a throwaway container, set up like a real target.
- **Why:** the fake runner makes the safety-critical details, such as quoting and the forced options, fast to test on both systems. The real server proves those assumptions about SSH hold: host key refusal, `from=`, dropped connections and `bash -s`.
- **Rejected:** unit tests only, which would trust assumptions about SSH that nothing checks; tests that need a real server for every run.

## 67. The tests bring a sample pack and one broken pack per startup check

*2026-11-29*

- **Decision:** `tests/fixtures/` holds one harmless sample pack that uses every feature once, a set of packs each broken in exactly one way, one for every startup check, and one pack with several problems at once. Each broken pack's test asserts the check's exact message; the last asserts that every problem is reported.
- **Why:** real packs live elsewhere, so the engine needs its own. A pack broken in one way proves each fail-hard rule on its own, and the pack with several problems proves that startup reports them all in one pass.
- **Rejected:** testing against a real pack from another repository; one broken pack for all the checks.

## 68. Releases are gated by a scripted end-to-end check on both systems; agent scenarios are run by hand

*2026-11-29*

- **Decision:** every change runs the unit tests on Linux and macOS and the integration tests on Linux. Before each release, a scripted MCP client with no AI runs an end-to-end check on Linux and on a real Mac, each with a VM, and a person runs a few agent scenarios on one system.
- **Why:** a scripted client gives the same result every time, so it can gate a release. An agent's behaviour varies between runs, so its scenarios test the guidance, not the gate, and improve the MCP `instructions`; the layer's safety never depends on them.
- **Rejected:** agent scenarios as pass-or-fail tests; a release check on Linux only.

## 69. The layer needs Python 3.12 or newer

*2026-11-29*

- **Decision:** the minimum is Python 3.12, and the tests run on it and on the newest Python.
- **Why:** it is the system Python on Ubuntu 24.04 LTS and is supported until October 2028. Testing the lowest version keeps newer features from slipping in.
- **Rejected:** 3.11, which loses support a year earlier; requiring the newest Python, which most systems do not ship.

## 70. shell-gate-mcp is published on PyPI and installed with `uv tool install` or `pipx`

*2026-11-29*

- **Decision:** the package is published on PyPI. The docs install it with `uv tool install`, with `pipx install` as the alternative, and the approval channels as extras. The command lands at `~/.local/bin/shell-gate`, which the service files use. A plain `pip install` into the system Python is discouraged.
- **Why:** `uv` brings its own Python where the system has none recent, which covers macOS, and both tools give the layer an isolated environment. Installing into the system Python is refused on current Ubuntu, Debian and Homebrew, and forcing it can break the system's own packages.
- **Rejected:** `pip install` into the system Python; system packages such as `.deb` or Homebrew formulae for the first release.

## 71. The server is built on the official `mcp` SDK's low-level server, over Streamable HTTP

*2026-11-29*

- **Decision:** the server uses the official `mcp` Python SDK's low-level server and the Streamable HTTP transport. `allow_from`, the token check and TLS run in front of the SDK.
- **Why:** the official SDK follows the spec first, and its low-level server takes the layer's own schemas exactly, with `additionalProperties: false` everywhere. Keeping access checks in front of it means no SDK code decides who gets in.
- **Rejected:** FastMCP 2, a larger framework whose auth and middleware the layer would mostly turn off; writing the protocol ourselves, which means following every spec revision alone.

## 72. Development uses `uv`, with a committed `uv.lock`

*2026-11-29*

- **Decision:** dependencies are listed in `pyproject.toml` and pinned in a committed `uv.lock`, which changes only in a change of its own. The published package states version ranges.
- **Why:** one tool covers the Python versions, the environment, the lock and the build, and a lock that changes only on purpose means no library update reaches the layer unchosen. Ranges in the package let installs pick up security fixes.
- **Rejected:** unpinned development dependencies; pinning exact versions in the published package.

## 73. `tox` runs `pytest` with 100% branch coverage and the quality tools, locally and in CI

*2026-11-29*

- **Decision:** `tox`, with `tox-uv`, is the one entry point that a developer and CI both run. It runs `pytest` on Python 3.12 and the newest, failing below 100% coverage with branches included, and a `quality` environment with `flake8`, `mypy`, `pycodestyle`, `pydocstyle`, `pylint` and `isort --check-only`. Tool versions come from `uv.lock`. The line width is 120 everywhere, with `W503` enforced.
- **Why:** one command that runs exactly what CI runs gives a developer CI's answer before pushing, and keeps the list of checks in one file. The layer is a gate, so every branch must be seen to work, and several quality tools catch different kinds of mistake.
- **Rejected:** a list of checks kept in the CI configuration; coverage below 100%.
- **Superseded in part by decision 74:** `pydocstyle` is no longer used.

## 74. `pydocstyle` is not used

*2026-11-29*

- **Decision:** the `quality` environment runs without `pydocstyle`.
- **Why:** its project was archived in 2023 and gets no more fixes, so a newer Python could break it with nobody to repair it.
- **Rejected:** keeping it while it still works; replacing it with `ruff`'s `D` rules.

## 75. Tool settings live in `setup.cfg`, with `mypy` in strict mode

*2026-11-29*

- **Decision:** `isort`, `flake8` and `mypy` are configured in `setup.cfg`, from the engineer's usual setup. `isort` uses vertical hanging indents with trailing commas; `flake8` ignores `F401`, `Q003` and `W504`, which leaves `W503` on, with `flake8-quotes` installed; `mypy` runs with `strict = True` on `shell_gate`, and a library without type information gets its own named section instead of a global `ignore_missing_imports`.
- **Why:** strict typing from the first line costs little and catches the unchecked `None` that would skip a check in a gate. A global `ignore_missing_imports` would let a misspelled import become `Any` without a word. `pylint` already reports unused imports, so ignoring `F401` loses nothing.
- **Rejected:** a global `ignore_missing_imports`; implicit `Optional` (`no_implicit_optional = False`); the Django- and Python 2-only settings, `skip = migrations` and `[wheel] universal`.

## 76. `wait_job` returns a short status while the job runs, and the last lines once it ends

*2026-11-29*

- **Decision:** `wait_job(job_id, timeout_s, tail)` returns only when the job ends or `timeout_s` passes, never on new output, and takes no `cursor`. While the job runs, it returns its state, `elapsed_s`, the number of lines so far and `last_output_s_ago`, with no output; while nobody has approved it, `pending_approval`. Once the job has ended, it returns the final state, exit code, duration, the number of lines and the last 20 lines; `tail=N` asks for more or fewer, up to the most one page holds, and `tail=0` for none. Reading forward through the output is left to `read_output`.
- **Why:** following a job is the call an agent makes most, and every line it returns stays in the agent's context and is paid for on every later turn. Returning on new output made a chatty job cost both many calls and every one of its lines: a 20,000-line upgrade put all of it into the context. While a job runs, the agent needs to know only that it is alive and still printing; when it ends, how it ended and the last lines, where a failure usually explains itself. The same upgrade now costs under 2,000 tokens.
- **Rejected:** returning every new line, as `read_output` does; returning on new output with only a count of the new lines, which still costs a call for every burst of output; keeping an optional `cursor` on `wait_job`, which would make one tool do `read_output`'s job.

## 77. An answer that carries output holds at most 32 KB

*2026-11-29*

- **Decision:** every answer that carries output lines, a `read_output` page, an immediate command's `run_command` answer, `wait_job`'s last lines and `search_output`'s matches, holds at most 32 KB, counted on the whole answer as it is sent. It ends at whichever comes first, its line limit or 32 KB, and says `truncated: true` with the cursor to carry on from.
- **Why:** every line stays in the agent's context and is paid for on every later turn. Counting the whole answer, not the line text, keeps the format of the answer from pushing it over. Claude Code saves an answer over 50,000 characters to a file and gives the model only its path, and warns the person over 10,000 tokens; 32 KB, about 9,000 to 10,000 tokens, stays under both.
- **Rejected:** 64 KB, which with its JSON goes over 50,000 characters, so every full page would reach Claude Code as a file path; 48 KB, just under that limit, which leaves no margin and costs half as much again on every later turn; a line limit alone, which lets a few very long lines fill the context.

## 78. A `read_output` page holds 100 lines by default, and an immediate answer as many as fit

*2026-11-29*

- **Decision:** `read_output` returns 100 lines unless `max_lines` asks for another number, up to 1,000; a larger `max_lines` is refused. An immediate command's `run_command` answer holds as many lines as fit in 32 KB. Both still end at 32 KB, as decision 77 says.
- **Why:** the default is what the agent gets when it does not choose, and it often does not. `read_output` is used on purpose, mostly around a match or step by step through an output, where 100 lines is plenty at about 2,500 tokens. An immediate command is run to see its output, so cutting it short only costs another full turn, which is dearer than the lines it saves. Up to 1,000 lets short lines use the whole 32 KB, which bounds longer ones first.
- **Rejected:** 200 lines by default, which doubles what every unscoped read leaves in the context; the same 100-line default for an immediate answer, which turns a long listing into two calls; no line limit beyond 32 KB, which leaves the agent no way to ask for a small page.

## 79. A line over 4 KB is cut in an answer, and read whole on its own up to 32 KB

*2026-11-29*

- **Decision:** in an answer with several lines, a line longer than 4 KB is cut and says it was cut and its full length; the whole line stays in `output.jsonl`. `read_output(cursor=N, max_lines=1)` returns line N whole, up to 32 KB. A line longer than 32 KB cannot be read whole through the gate, and the answer says so with its length. The docs for command authors ask for one record per line.
- **Why:** the 32 KB cap already bounds the cost, but without a cut one huge line, such as a JSON blob, would push every other line out of a page or a tail. 4 KB is about 1,000 tokens, far longer than a log line. A lower cut saves little, because a cut line that matters costs a whole extra turn to fetch. Lines over 32 KB are rare and avoidable by the command's author, so reading inside a line is not worth another argument.
- **Rejected:** no cut, which lets one line fill an answer; cutting at 2 KB; an argument to read a line from a given byte onwards.

## 80. Output lines are sent as one numbered block of text

*2026-11-29*

- **Decision:** every answer that carries output lines sends them as one block of text, one output line per line, each starting with its line number, followed by a space for stdout or `!` for stderr; a cut line ends with `[cut: N bytes]`. The block is `text` in `read_output`, `output` in an immediate `run_command` answer, `tail` in `wait_job` and `matches` in `search_output`; the small fields around it stay JSON. Lines are numbered from 1, and `cursor` is the number of the next line to return. Text that is not ASCII is sent as it is, never escaped, and a test pins that.
- **Why:** every character stays in the agent's context. On 100 lines of typical `apt` output, the numbered text is 9% larger than the bare lines and an object per line 60%, and the gap in tokens is wider still, because keys, quotes and braces cost tokens of their own. The line numbers are worth their cost, because an agent that has to count lines gets them wrong; the stream costs one character a line instead of a repeated key. Escaped text that is not ASCII grows about five times.
- **Rejected:** an object per line, with or without short keys; an array of strings, which is a little smaller but drops the line numbers and the stream; bare lines with only the first line's number.

## 81. Every answer is one text block of compact JSON, with no `structuredContent`

*2026-11-29*

- **Decision:** every tool answer is one MCP text block holding compact JSON, with no indentation and text that is not ASCII written as it is. No tool returns `structuredContent` or declares an `outputSchema`. The output lines inside keep their own spaces and tabs exactly as printed; nothing in a line is trimmed or changed except the cut at 4 KB.
- **Why:** the spec asks a tool that returns `structuredContent` to send the same JSON as text too, so every answer would travel twice. Some clients pass both copies to the model, doubling the cost; Claude Code reportedly passes only `structuredContent`, so the text would be lost there; some clients read only text. Indentation adds about half again and tells the agent nothing, while a line's own indentation, such as a Python traceback's, is part of what it says.
- **Rejected:** `structuredContent` with a text copy, as the spec suggests; `structuredContent` alone, which clients that read only text never see; the small fields and the output lines as two text blocks, which saves the 1% that escaping costs but splits every answer in two; indented JSON.

## 82. There is no `job_status`; `wait_job(timeout_s=0)` checks a job without waiting

*2026-11-29*

- **Decision:** the `job_status` tool is dropped. `wait_job(timeout_s=0)` returns at once with the answer `wait_job` always gives: the short status while the job runs, `pending_approval` while it waits, and the final state once it has ended, with `tail=0` for no lines.
- **Why:** since `wait_job` returns a short status while a job runs, the two tools answered the same question in two shapes. Every tool's definition sits in the agent's context on every turn of every session, even when the gate is not used, so a tool that adds nothing costs on every turn and is one more choice to get wrong.
- **Rejected:** keeping `job_status` beside `wait_job`; keeping `job_status` and dropping `wait_job`'s status while the job runs, which would bring back a call per check.

## 83. `list_packs` comes first, and `list_commands` lists one pack's commands, one line each

*2026-11-29*

- **Decision:** a new tool, `list_packs()`, lists every installed pack in one line each: its name, how many commands it has and its description, or `refused` when its files no longer match `packs.lock`. Its description tells the agent to call it first. `list_commands(pack=...)` lists one pack's commands, or every command when `pack` is left out, one line each: the name, the state (`manual`, `auto`, `broken` with the first line of the loader's error, `disabled` or `no-target`) and the description. A pack's and a command's `description` are each one line of at most 120 characters, and startup refuses a longer one.
- **Why:** an instance may have nine packs while the agent needs one, and every listed command stays in its context for the rest of the session. A tool of its own is plain to the agent and always shows what is installed now, while a list of packs inside `list_commands`'s definition is easy to miss, goes stale in a client that does not refresh its tools, and grows with every pack on every turn. One line per entry costs about 18 tokens a command, against about 33 as a JSON object.
- **Rejected:** listing the packs as an `enum` in `list_commands`'s `pack` argument, which saves one call a session; one JSON object per pack and per command; descriptions of any length.

## 84. `describe_command` describes up to 10 commands in one call, with their exact schemas

*2026-11-29*

- **Decision:** `describe_command(cmds=[...])` takes 1 to 10 command names and returns, for each, its description, effective execution, `response`, `timeout_s`, the targets it may run on as one line each with the default marked, and its argument schema as compact JSON, exactly as the layer checks it. A broken command gives the loader's whole error; a command in a refused pack says so. An unknown name refuses the whole call, naming it.
- **Why:** a task usually needs two or three commands, and each call is a full turn that sends the agent's whole context again, so describing them together saves a turn for each extra command, far more than the answers cost. The schema stays exact because a call refused for a wrong argument also costs a turn, and a shorter rewrite could drift from what the layer checks. `timeout_s` tells the agent how long to expect a job to take.
- **Rejected:** one command per call; a `cmd` that takes either a name or a list, which needs a union in the input schema; a shorter rewrite of the schema; describing the known names and skipping an unknown one.

## 85. `run_command` waits up to `wait_s`, 5 seconds by default, and answers in `wait_job`'s shape

*2026-11-29*

- **Decision:** `run_command` takes an optional `wait_s`, from 0 to 30 and 5 when left out. After starting the job, it waits up to that long and answers with the job id, the decision and `wait_job`'s answer: the final state and the last 20 lines when the job ended in time, or the short running status when it did not. A manual command answers `pending` at once, and an immediate command waits until it ends within its own `timeout_s`, whatever `wait_s` says.
- **Why:** the call that follows an async `run_command` is always `wait_job`, a full turn that sends the agent's whole context again, and many jobs end within seconds while their author cannot promise it. Waiting by default catches those without the agent having to ask. Decision 45 rejected `run_command` always waiting because the answer would come back finished one day and running the next; it now has `wait_job`'s shape either way, which the agent already handles.
- **Rejected:** no wait by default, which leaves the saving to agents that remember to ask; a default near 30 seconds, which would make every slow job's first answer arrive late for nothing.

## 86. A refused call lists every problem at once, one short line each

*2026-11-29*

- **Decision:** a call the layer refuses answers with `isError: true` and one text block of compact JSON holding `errors`: every problem found, up to 10, each one line of at most 300 characters written by the layer, saying which field is wrong and what is allowed. A list of allowed values that does not fit ends with `and N more`. A denial is not an error: `run_command` answers normally with `decision: denied`. Errors in the MCP protocol itself stay the SDK's JSON-RPC errors.
- **Why:** each retry is a full turn that sends the agent's whole context again, so naming every problem at once saves a turn for each problem after the first. Writing the messages in the layer keeps them short: a JSON Schema library's own message can repeat a whole large object. A stated cut follows the rule that nothing is silent.
- **Rejected:** only the first error; the JSON Schema library's messages as they are; denials as errors.

## 87. The guidance is short and size-limited, and no tool asks to load upfront

*2026-11-29*

- **Decision:** the server's MCP `instructions` hold at most 2,000 characters, the most important first: when to use the gate, the flow from `list_packs` to `wait_job`, the rules that matter most, and, for a client that defers tools, to load all of the server's tools in one search. Each tool description holds at most 600 characters: what the tool is for, then what is needed to call it and read its answer, never repeating the instructions; each argument's description is one line. The server sets no `anthropic/alwaysLoad`. A unit test fails when any of these limits is passed.
- **Why:** the guidance is paid for on every turn of every session. Claude Code defers MCP tools by default, so the instructions are the one text the model always has, even when the gate is not used, and it cuts instructions and upfront descriptions at 4,096 characters. Without `alwaysLoad`, a session that never uses the gate pays nothing for the tool definitions, and one that does pays a single lookup. A test turns quiet growth into a failed build.
- **Rejected:** `alwaysLoad` on every tool, which charges every session for the definitions; repeating the rules in both the instructions and the tool descriptions; no size limit.

## 88. The first release follows a job with `wait_job` alone; the waiter goes on the roadmap

*2026-11-29*

- **Decision:** the first release has no program that follows a job outside the model. The agent follows a job with `wait_job`, and `run_command`'s `wait_s` saves the turn for a job that ends within seconds. A `shell-gate wait` program in the VM, MCP tasks and other ways to wait without polling are recorded on the roadmap.
- **Why:** `wait_job` works in every MCP client. The waiter saves the most only where the client wakes the agent when a background command exits, which as of 2026-11-29 only Claude Code clearly does, and it needs a second install in the VM and a token of its own. MCP tasks are not implemented in the official Python SDK, and only Claude Code supports them as a whole.
- **Rejected for now:** `shell-gate wait` in the first release; MCP tasks; a `wait_job` that waits until the job ends; Claude Code channels.
