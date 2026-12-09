# Implementation decisions

Decisions made while building the first release from [the architecture docs](../architecture/README.md), which this work does not change. Each entry says what was decided and why. Where a decision means the architecture docs should say something else, it is listed under [Proposed architecture updates](#proposed-architecture-updates), for a person to settle there.

The work follows test-driven development: every test was written first, against the behaviour the architecture docs describe, and the code is written to make them pass.

## Tests

### T1. Unit tests and integration tests live apart

- **Decision:** `tests/unit/` holds the unit tests and `tests/integration/` the integration tests. A unit test runs in the test's own process with fakes in place of everything outside it: the fake runner records every channel the layer would open and answers with wrapper frames, a fake clock stands in for time, a fake system probe for the machine's users, `sudo`, `bash` and interfaces, and fake Telegram and Slack services for the channels. No unit test needs a privilege on the system. An integration test runs the real thing: the real wrapper on real targets, a real OpenSSH server, `sudo` to a separate user, real git, and the server as `shell-gate serve`. Every integration test is marked `integration`.
- **Why:** the unit tests must run anywhere, with no privilege, fast, on Linux and macOS alike; what needs a real target is proved once, against each protocol's wrapper.
- **How they run:** `tox` runs both, with the `tox.ini` of [tool-settings.md](../architecture/tool-settings.md) unchanged, and holds them to 100% coverage together. `tox -e py312 -- tests/unit --cov-fail-under=0` runs the unit tests alone.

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

## Proposed architecture updates

- **A1. testing.md, "A real OpenSSH server in a container":** describe the integration tests' SSH target as a throwaway `sshd` the tests start as their own user on a spare port, on Linux as on macOS, as decision T2 records; and update decision 138 to match.
- **A2. testing.md, the release check on Linux:** the scripted client reaches the server over the runner's own network address rather than from a VM, as decision T8 records.
- **A3. testing.md, cases that need root:** say that a clock step, a reboot, a time zone change and `KillUserProcesses=yes` are shown as the wrapper sees them, as decision T5 records.
