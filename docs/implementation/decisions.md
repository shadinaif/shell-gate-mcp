# Implementation decisions

Decisions made while building the first release from [the architecture docs](../architecture/README.md), which this work does not change. Each entry says what was decided and why. Where a decision means the architecture docs should say something else, it is listed under [Proposed architecture updates](#proposed-architecture-updates), for a person to settle there.

The work follows test-driven development: every test was written first, against the behaviour the architecture docs describe, and the code is written to make them pass.

## Tests

### T1. Unit tests and integration tests live apart

- **Decision:** `tests/unit/` holds the unit tests and `tests/integration/` the integration tests. A unit test runs in the test's own process with fakes in place of everything outside it: the fake runner records every channel the layer would open and answers with wrapper frames, a fake clock stands in for time, a fake system probe for the machine's users, `sudo`, `bash` and interfaces, and fake Telegram and Slack services for the channels. No unit test needs a privilege on the system. An integration test runs the real thing: the real wrapper on real targets, a real OpenSSH server, `sudo` to a separate user, real git, and the server as `shell-gate serve`. Every integration test is marked `integration`.
- **Why:** the unit tests must run anywhere, with no privilege, fast, on Linux and macOS alike; what needs a real target is proved once, against each protocol's wrapper.
- **How they run:** `tox` runs both, as the `tox.ini` of [tool-settings.md](../architecture/tool-settings.md) has it, and holds them to 100% coverage together. Two environments outside `envlist` run one half alone, on Python 3.12, with no coverage check: `tox -e unit` and `tox -e integration`. Extra `pytest` arguments go after `--`, as in `tox -e unit -- -k gate`.
- **Why the extra environments:** a developer sometimes needs to see one half on its own, such as the unit tests in about a minute rather than the whole run in seven. Neither half covers every line alone, so a coverage check on either would always fail; the check stays on the full run.

### T2. The integration tests start their own `sshd` rather than a container

- **Decision:** the SSH target of the integration tests is the system's own `sshd`, started by the tests as the user running them, on a spare port on `127.0.0.1`, with its own host key, an `authorized_keys` file holding only the keys the tests add, and `SetEnv` standing in for a login's startup files. It needs no privilege and no container runtime.
- **Why:** it is what [testing.md](../architecture/testing.md) already prescribes for the macOS runner, it runs on a laptop with no Docker, and it exercises the same OpenSSH server a container would.

### T3. A separate `run_as` user is made once, by a script

- **Decision:** the `self` wrapper is tested as the layer's own user and as a separate user, `shellgate-test` or `SHELL_GATE_TEST_RUN_AS`, which `scripts/test-user.sh` creates once per machine with `sudo`, with a home folder and the documented `sudo` rule. CI runs the script before the tests. Where the user is missing, the tests that need it are skipped, saying how to make it.

### T4. The broken packs are made from the sample pack, one change each

- **Decision:** each startup check has its broken pack, made by copying the sample pack and breaking it in exactly one way, and the test asserts that startup reports exactly that check's message and nothing else. One pack broken in several ways asserts that every problem is reported.
- **Why:** a folder per broken pack would repeat the whole sample pack dozens of times, and drift from it.

### T5. What needs root is shown as the wrapper sees it

Some cases cannot happen inside a test without root. Each is shown as the code under test sees it:

- **A clock step on the target:** the deadline in the job's `job` record moves by the size of the step, which is what a step does to the keeper's view of it; the start-time checks never read the clock.
- **A reboot:** the boot id in the `job` record changes, which is what the reader compares.
- **A time zone change:** the test `sshd` is restarted with another `TZ` for its sessions.
- **`KillUserProcesses=yes`:** the test job's keeper and command are killed once its first channel closes, as systemd-logind would kill them.
- **An address that appears on an interface:** a fake system probe, in the unit tests.

### T6. A second fixture pack misbehaves on purpose

- **Decision:** `tests/fixtures/toughrepo/` holds the `tough` pack, whose commands leave processes in the background, ignore `TERM`, print on both streams at a set pace, sleep, or print one very long line. The sample pack stays the harmless one that uses every feature once.

### T7. Tests that need what a machine may not have

- **The systemd user unit:** a `self` job surviving a restart of the server's systemd user unit needs a user systemd manager. CI turns one on with `loginctl enable-linger`; elsewhere the test is skipped, and it is left out of the coverage count.
- **Node.js and a network address:** the Node.js client check and the warning for TLS disabled on a network address are skipped where `node`, or an address other than loopback, is missing; every CI runner has both.
- **macOS:** the macOS job runs every test with macOS's own `sshd` as the SSH target, and does not hold the run to 100% coverage, since lines for Linux only do not run there.

### T8. The release check sets up its own instance

- **Decision:** `scripts/release_check.py` creates an instance with an SSH target, the runner's own `sshd`, and a `self` target, makes its certificate with `tls init`, starts the server, and drives it as a scripted MCP client with no AI in it. On Linux it reaches the server at the runner's own network address; on macOS at `127.0.0.1`.

### T9. Tests corrected while the code was built

The rules for this phase allowed changing a test only when the test itself was wrong. Each change, and why:

- **`base_config` in the test helpers** named its first parameter `storage`, which clashed with the `storage=` section tests pass. It is now `state_dir`.
- **The finder test** looked up `/bin/bash`, which first matches inside `/opt/homebrew/bin/bash`; it now looks for each path as a whole word.
- **The validator usage-list test** edited a helper's list without locking the pack again, so the pack was refused for its hash before the guard could run.
- **The runner's offset test** compared the offset with the whole frame; the offset counts the bytes of `output` only.
- **The cancel-while-the-keeper-is-gone runner test** waited 50 ms of real time, while the fake clock ends the wait for the deadline at once; the cancel is now sent as the job starts.
- **The size-limit override test** sent more text than the sample `echo` command's schema allows; it now sends 40,000 two-byte characters, over 64 KB and within the schema.
- **The MCP client fixture** entered the SDK's task group in one task and left it in another, which anyio refuses; one background task now holds it.
- **The message-too-long approval test** used one long array, which is one value and is cut at 300 characters first; it now uses one short value with a smaller limit.
- **Five startup tests** compared the whole warning list, while the sample instance's `self` target runs as the layer's own user, which always adds its own warning, as another startup test requires; they now compare the warnings about the address and the certificate only.
- **The `Call` test helper** failed on a command line that is not a wrapper call, such as `jump test` running `true`.
- **A helper named `tested`** was collected by pytest as a test; it is now `prepared`.
- **A parametrised argument named `request`** is reserved by pytest; it is now `expected`.
- **Wrapper integration tests:** one assumed an exact order between stdout and stderr lines, which only keep about their order; one reloaded before the job's channel had opened; one read the `exit` record a moment before the keeper writes it; the keeper-before-`go` test polled too slowly to land before `go`, and waited for a job that runs to its deadline when a try came too late.
- **SSH, git and server integration tests:** the jump-host test made a target with no key of its own; the git fixture turned its hostile filter on before building its own repository; `Served.start` took the first run's `serving` line for a restart's; the size-limit test set `max_request_kb` below the default `max_args_kb`, which startup refuses.
- **Characters in the tests:** control, invisible and direction-changing characters written literally into test strings are now `\u` escapes, and the tests have file-level pylint disables for fixtures, unused fixture arguments and explicit comparisons with empty values.

## Code

### C1. The wrapper's protocol

- **Decision:** the wrapper takes its mode and settings as arguments after its own text, so the command line's only assignments are the `ARG_` variables. It runs in one of six modes: `start`, `read`, `stop`, `clean`, `status`, used by `target test`, and `probe`, which checks the `job_dir` and how the shell read a quoted string. It answers in frames, lines starting `SG1`, with output as `SG1 D <bytes>` followed by the raw bytes of `output`, so nothing a command prints is read as a frame. `output` holds records of at most 2,000 bytes, `o.`/`e.` for the last part of a line and `o+`/`e+` for the parts before it, so each record is one write and the two taggers never mix inside a line. The `exit` record is one line: how the job ended, the code or `-`, the signal or `-`, whether the group was confirmed empty, and the time.
- **Trade-off accepted:** a command that exits with a code above 128 by itself reads as ended by the matching signal, since `bash` reports both the same way.

### C2. A local channel ends cleanly under `sudo`

- **Decision:** the keeper gets its process group through job control in a throwaway subshell, so the starter, which carries on as the reader, stays in the channel's own group. Ending a `self` channel sends `TERM` to its group, which `sudo` passes to the user it runs as, and closes the layer's end of the channel, so the layer sees it end at once; a reader under another user that is left behind ends at its next write, or is replaced by the next reader through `reader.pid`.
- **Why:** the layer cannot signal another user's processes, and `sudo` passes a signal only to its own child, the shell that parses the command line.

### C3. Reconnecting, the last look and stops

- **Decision:** after a broken channel the layer tries again at once, then every 30 seconds; a try that starts at or after the deadline is the last look. A stop that has been recorded decides how the job ends, even when a reader reports the keeper gone first. When a stopper reports the job's end while its first channel is still open, the layer gives that channel's reader up to 3 seconds to deliver the job's last output before ending the job from the stopper's record. Folders left behind are cleaned up every time a later channel reaches their target.

### C4. Checks the docs leave to the code

- **Decision:** a request whose `args` are over their size limit is not run through its schema, and one holding a NUL or a lone surrogate is not run through RE2, which cannot read a surrogate; each is refused with its own error. A `license` is an SPDX identifier from a built-in list of the common ones, or a `LicenseRef-`. `\` is shown as `\\` wherever the layer escapes text, so an escape it shows can never be mistaken for one the agent wrote. A tool's `args` argument has no type in its schema, since each command's own schema says what it holds; the layer refuses anything but an object itself.

### C5. Git never checks a pack out

- **Decision:** a pack is fetched into a bare repository, and the layer writes the commit's files itself from `git ls-tree` and `git cat-file`, so no checkout, filter, hook or submodule ever runs; a symbolic link arrives as one, for the checks to refuse. `-c` options turn off every protocol but HTTPS and SSH, hooks, submodules and LFS for each git command, while the person's own configuration, such as their credentials and `protocol.version`, still applies. A pack replaces its old folder with `renameat2(RENAME_EXCHANGE)` on Linux and `renamex_np` on macOS.

### C6. Approvals

- **Decision:** in Telegram, Reject rejects at once; a reply to a request's message rejects it with the reply as the reason. In Slack, Reject opens a text box for the reason. A channel whose bot token and chat stay the same through a reload is the same channel, and its allowed users are read from the new configuration.

### C7. The commands on the gate machine

- **Decision:** `control.sock` carries one JSON line each way. `shell-gate reload` asks the running server for its `listen` and `storage` first, and refuses a change it cannot apply before it writes a copy, so a refused reload makes no copy; the server checks again when it loads the copy.

### C8. Tool settings beyond `tool-settings.md`

- **Decision:** `setup.cfg` adds `known_first_party` and a skip of `tests/fixtures` for isort, an ignore of `tests/fixtures` for pylint, a `[mypy-re2.*]` section, pylint design limits that fit the configuration and the runner, and `duplicate-code` turned off, since the tests build certificates on their own rather than with the code they test. `types-jsonschema` is a quality dependency, so `jsonschema` is type-checked rather than ignored.

### C9. A stop closes down cleanly

- **Decision:** the server takes `TERM` and `INT` itself: it asks uvicorn to stop serving, then closes every channel, stops the approval channels, removes `control.sock`, writes `stopped` to the audit log and exits with 0.
- **Why:** uvicorn raises a signal it caught again once it has stopped serving, with the default handler back in place, which ended the process before any of that ran. The coverage tests found it: the code after serving had never run.

### C10. Code removed or marked when the coverage tests showed it could never run

- **Decision:** a branch no input can reach is removed rather than tested through a fake: the second trim of an answer after its exact size estimate; a follow loop's check for an `ended` outcome on a job still open; a frame branch after every other kind is handled; a JSON value of a type JSON does not have; a path fallback for a certificate always inside the instance; two configuration readers nothing called; an optional `minimum` every tool field sets; and a check that a follow's channel is still its own, with one follow per job. One loop that always stops early is marked `pragma: no branch`, with its reason.
- **Trade-off accepted:** in the tests, lines that run only when a test fails, a race is lost, or the machine lacks the test user, `systemctl` or a test helper's set-up, are marked `pragma: no cover` with their reason, as is a function that runs in a new process before it starts, where coverage cannot see.

### C11. The package is grouped by the part of the system each module serves

- **Decision:** `shell_gate/` keeps at its top the modules that several parts share, and four subpackages hold the rest: `cli/` the `shell-gate` command line and the commands it runs on the gate machine, `server/` the MCP server with its tools, client tokens and control socket, `approvals/` the hub and the Slack and Telegram channels, and `packs/` the command tree, the argument schemas and the validators. The module that opens a channel to a target is `transport.py`, and the checks in front of the MCP SDK are `server/front.py`. `usedby.py` stays at the top, since every pack imports its guard as `shell_gate.usedby`. Files that are not Python, such as the wrapper's `wrapper.sh`, live in `resources/`. `tests/unit/` mirrors the subpackages.
- **Why:** in one flat folder of 32 modules, nothing showed which belonged together; `channels.py` and the approval channels used one word for two different things, and `serve.py` and `server.py` differed by one letter.

### T11. Tests corrected while adding the coverage tests

- **The session-killing launcher in the SSH tests** looked for the word `status` in the command line, which holds the wrapper's whole text, so it fired before every channel; it now reads the call's mode.
- **The validator time-limit test** checked at once that the validator's child was gone, while a killed child stays a zombie until its new parent reaps it; it now waits for each process to be gone or a zombie.
- **The integration tests' teardown** now waits for every channel a test opened before its event loop closes, and closes the server's console file, a TLS connection and the test `sshd`'s stderr; on Python 3.12, channels still ending as the loop closed showed as warnings in later tests.
- **Test helpers** lost what no test used: `FakeLauncher.default`, a hook after a start in the integration launcher, `Served.start(wait=False)` and replacing a pack already copied.

### T10. Coverage counts the server processes the tests start

- **Decision:** `[tool.coverage.run]` sets `sigterm = true` and `branch = true` beside `patch = ["subprocess"]`, so a server process a test stops with `TERM` saves its data, with branches, like the test process itself.
- **Why:** without them, `server/serve.py` and most of `cli/main.py` showed as never run, though the integration tests run them in processes of their own.

## Proposed architecture updates

- **A1. testing.md, "A real OpenSSH server in a container":** describe the integration tests' SSH target as a throwaway `sshd` the tests start as their own user on a spare port, on Linux as on macOS, as decision T2 records; and update decision 138 to match.
- **A2. testing.md, the release check on Linux:** the scripted client reaches the server over the runner's own network address rather than from a VM, as decision T8 records.
- **A3. testing.md, cases that need root:** say that a clock step, a reboot, a time zone change and `KillUserProcesses=yes` are shown as the wrapper sees them, as decision T5 records.
- **A4. tool-settings.md, `tox.ini`:** add the `unit` and `integration` environments outside `envlist`, which run one half of the tests alone with no coverage check, as decision T1 records.
