# Testing

## Without a real target

The layer sends every command through one runner per protocol. Tests check it at two levels.

### A fake runner, for the unit tests

In unit tests, a fake runner takes the real one's place and records exactly what would have been sent: the full `ssh` command line with every forced option, the quoted arguments, and the script on standard input. The tests assert on that record, for example:

- Every element is quoted, so `web; rm -rf /` arrives as one harmless argument.
- `-F none`, `IdentitiesOnly=yes`, `GlobalKnownHostsFile=/dev/null` and `PermitLocalCommand=no` are always there, and a target with a `jump` reaches its jump host with the jump host's own key and the same options.
- A command line holds its `ARG_` variables and nothing else, and on a `self` target the same command line goes through `sudo -n -u <run_as> env -i` with only `HOME` and the fixed `PATH`.

They are fast, need no network, and run on Linux and macOS alike.

### A real OpenSSH server in a container, for the integration tests

A throwaway OpenSSH server in a container, with a `shellgate` user, a `restrict,from=` key and a known host key, shows that real SSH behaves as the fake runner assumes:

- A changed host key is refused before anything runs, and so is a host key found only in the system's `/etc/ssh/ssh_known_hosts`.
- A key used from the wrong address is refused.
- `shell-gate reload` with a changed `allow_from` applies it with no restart: a removed address is refused from its next request, an added one is let in, and a job waiting for approval keeps waiting. A change to any other part of `listen` is still refused.
- With two instances on one gate machine, every `shell-gate` command given `--config` works on that instance's files and server, and without it on the default one.
- Startup waits for a `listen` address that is not on any interface yet, starts once it appears, and refuses, naming the address, when `address_wait_min` passes first; another broken check stops startup at once, without waiting.
- With TLS on, startup refuses an expired certificate or one that does not name the listen address, and warns, then starts, when the certificate is older than `warn_after_days`; a `warn_after_days` of 0 or 366 is refused. With TLS disabled, startup warns and starts on any address but a loopback one, and gives no such warning on `127.0.0.1` or `::1`, each of which starts with the loopback warning; `127.0.0.2`, which no interface lists, is refused like any address that is not on an interface.
- `tls init` makes a certificate valid for 825 days, and `tls init --name` puts the listen address and each name given in the certificate, and running it again keeps those names unless new ones are given. A client that connects by a DNS name set for the run, such as in its hosts file, accepts a certificate that names it, and refuses one that does not, as a client of a server reached by its public name does.
- After `tls init` renews the certificate, `shell-gate reload` serves the new one to the next connection with no restart, a job waiting for approval keeps waiting, and a connection opened before the reload carries on. A renewed certificate that fails a startup check, such as one that no longer names the listen address, is refused by `reload`, which changes nothing.
- The certificate `tls init` makes signs nothing else: a certificate for another name, signed with `tls_key.pem`, is refused by a client that trusts `tls_cert.pem`. A client built on Node.js, trusting the certificate through `NODE_EXTRA_CA_CERTS`, and one built on Python's default `ssl` context, which checks strictly, both accept it for the gate. A client that offers only TLS 1.2 is refused during the handshake. A certificate made by hand as an authority, as `openssl req -x509` does with OpenSSL's defaults, gives the warning at startup and at `reload`, and the server still serves it; a leaf made by hand gives no warning.
- A connection from an address outside `allow_from` is closed before any TLS reply, and logged, while a listed address completes its handshake, on the event loop the server really runs.
- A request with an unknown token and one with a revoked token are refused, and neither token's value appears in the audit log or the console output; the revoked one is logged by its name.
- A request over `max_request_kb` with a valid token is refused once its body passes the limit, with and without a `Content-Length`, and logged with the token's name and its size; the same request without a valid token is refused as a bad token, its body never read.
- The server answers with no `Mcp-Session-Id` and offers no `GET` stream, and a request that carries a session id, such as one copied from another client, is served on its own token alone.
- A channel drops a message from outside its configured chat with no reply and counts it in the hourly line, logs an answer from someone not in `allowed_users` one by one up to 60 a minute and then counts it, and `shell-gate channel whoami telegram` ignores a message without its code, even one sent first, prints the ID, name and username of the sender whose message holds the code, refuses the same code a second time and after 5 minutes, and works with the server running and without it, reading the token, with no server running or with one that has no Telegram channel, from a `telegram` entry whose `allowed_users` is empty, which startup still refuses; with the server running and a group as the configured chat, it accepts `/start` with its code from a private chat with the bot or from another group, while every other message from outside that chat is still dropped and counted; a code sent through the group link prints the group's ID and title beside the sender's. The channels' services are replaced by fakes for these tests.
- A request with a value over 300 characters, and one whose values are each shorter but whose message would pass the app's limit, such as Telegram's 4,096 characters, arrive cut, saying how much is missing, with Reject and no Approve button, and are approved with `shell-gate approve` once `shell-gate pending` has shown them whole. A value of 300 invisible characters is not cut, and shows as 300 escapes.
- A jump host key with the line `jump init` prints forwards to a target but runs no command on the jump host, and one without `command="false"` makes `jump test` warn and carry on.
- A job whose target is slow to accept the connection, past `run_command`'s 30-second budget, is answered as `running` with `connecting: true`, then followed as usual once the channel opens, or ends as `failed` with no exit code when it never does.
- A dropped connection does not stop the command, and the layer follows the job again once it reconnects.
- A server stopped and started again while a job runs follows the same job on from where it stopped.
- A job runs, is followed and is cleaned up in a `job_dir` whose name contains a space.
- The first job on a new `self` target, and on a new SSH target never tested, creates the default `job_dir`, readable only by its user, while a missing `job_dir` the target sets is never created: the job ends as `failed`, naming the folder.
- A job whose target a reload removes, or whose `host` a restart changes, ends as `lost` with the matching reason once the layer needs a new channel, and a job followed over its open channel through such a reload ends as usual.
- A command still running when its `timeout_s` passes, with the target out of the layer's reach, is stopped by its keeper on the target.
- A job that ended while the target was out of reach for longer than its `timeout_s` gets its real ending from one last look once the target is back, and one whose target never comes back ends as `timed_out` with `kill_confirmed: false`.
- `cancel_job` and `timeout_s` really stop the command on the target, through its keeper, and `kill_confirmed` says so, for a command that ends on `TERM` and for one that ignores it and needs the `KILL`.
- A job's command is still stopped, and an old reader still replaced, after the clock is stepped and after the time zone changes while it runs, and a stored id whose process has gone is never signalled.
- A `shell-gate` command run with `HOME` pointing at another user's folder, as `sudo -u` may leave it, still uses the files of the user it runs as.
- `shell-gate cancel` stops one job, and `cancel --all` every running and waiting job, the same way, each logged as the server's user, while `shell-gate jobs` lists them with every token's jobs. Run through `sudo`, `approve`, `reject`, `cancel` and every command that changes the instance log the `SUDO_USER` beside the server's user.
- A script that leaves a process in the background has it stopped when it exits, before its `exit` record is written, and the job ends with the script's own exit code, with every line it printed on both streams kept.
- A job's keeper, taggers and command run on after its first channel is closed, while a reader on a new channel picks the output up from its offset, and the `exit` record is written whole, never seen half-written by a reader.
- A command killed with `KILL` from outside, as the out-of-memory killer does, ends as `failed`, naming the signal, not as `lost`.
- A connection that drops while the script is still arriving leaves no keeper recorded, and the job ends as `failed` with no exit code, `the connection broke before the command started`, with nothing run on the target.
- A job whose first connection drops before its `started` record arrives, on a target then kept out of reach past the deadline, ends as `timed_out` with `kill_confirmed: false` and a reason saying whether the command started is unknown, never one that names a keeper.
- A keeper killed after it starts the command's group and before it writes `go` leaves no process behind and no `ran` mark, and the job ends as `failed`, `the job's keeper was killed before the command started`; a command that did start is always in `started`, and leads its group with the start time recorded there.
- A keeper killed while its command runs is reported by the next reader; when the deadline passes the layer stops the command's group through a stopper and the job ends as `timed_out`, and a `cancel_job` sent meanwhile stops the group the same way. A job whose keeper and command are both gone ends as `lost`, saying `the job's keeper was killed`, and one whose `job` record holds another boot id, saying `the target rebooted`.
- On the macOS runner, the boot id the starter records, `kern.bootsessionuuid`, reads the same before and after the clock is set, so a clock change never makes a `lost` job say `the target rebooted`.
- A keeper paused past its deadline, as a sleeping machine pauses it, stops the job as `timed_out` as soon as it runs again, since it counts the deadline by the wall clock; and with the gate machine's clock set ahead of the target's, a job whose keeper runs still runs to its deadline by the target's clock, while a job whose target is out of reach at the deadline gets one last look, then ends as `timed_out` with `kill_confirmed: false`.
- `target test` fails with its own line on a target that ends a session's processes when the session closes, as `KillUserProcesses=yes` does, and passes on one that does not.
- A script really arrives whole, and runs detached, and a connection that drops while it is sent never runs half of it.

These run on Linux CI. The container is only test equipment, never a way of running the layer.

### The wrapper interface, on every protocol

Every protocol's wrapper must give the same results, as described in [wrappers.md](wrappers.md), so the integration tests above that prove the interface, from a script arriving whole to a restart, a timer and `kill_confirmed`, run against each wrapper: the SSH wrapper through the container, and the `self` wrapper as a separate `run_as` user on the CI machine. They also run on a GitHub macOS runner, so macOS's `ps`, `kill` and Homebrew's `bash` are tested on every change: the `self` wrapper as a separate `run_as` user, and the SSH wrapper against the runner itself, through macOS's own `sshd` started on a spare port for the run, so its `zsh` login shell parses the command line as a Mac's does. On both systems, a `self` job must also survive a restart of the server's service, its systemd user unit on Linux and its LaunchAgent on macOS, with `run_as` as the layer's own user and as another one, and a `self` command started while the server runs in a terminal must have no terminal of its own. On every protocol, a command must see only `HOME`, the fixed `PATH` and its `ARG_` variables, even when the target user's startup files set others. A protocol added later joins the same tests, and fails them if it misses any part of the interface.

## The test packs

Real packs live in their own repositories, so the engine's tests bring their own, under `tests/fixtures/`.

- **One sample pack uses every feature once:** an `exec` command, a script, a validator with a helper and its usage list, a command that ends within `wait_s`, one that does not, and a `manual` one. Every startup and runtime check has a real command to run against.
- **Its commands are harmless,** such as `echo` and `true`. It is never installed anywhere and never published, so nobody mistakes it for a real pack.
- **A set of packs is broken in exactly one way each,** one for every startup check, such as a `command.yaml` naming a missing validator, a schema without `additionalProperties: false`, one with `patternProperties`, or a helper without its `USED_BY` line. Each test asserts that startup refuses it with that check's exact message.
- **A schema `pattern` is matched with RE2:** `^([a-z]+)+$` checks a long crafted value in well under a second, a pattern with a lookahead is refused at startup, naming the command and the argument, and `^\d+$` refuses digits from other scripts.
- **A value no command line can carry is refused first:** a `run_command` whose `args` hold `\u0000` or `\ud800` anywhere, nested values included, is refused as an error naming the argument, its validator never runs, and its audit log line holds the escape and is valid UTF-8, while a value with a newline, a tab or letters that are not ASCII passes.
- **One pack has several problems at once,** and its test asserts that startup reports every one of them, not only the first.
- **`list_commands` shows the state `run_command` would answer with:** every command of a pack edited by hand shows `refused`, a disabled command that no group allows shows `disabled`, and a broken command in a refused pack shows `refused`, each matching the denial `run_command` then gives, while a command with none of these shows its effective execution.
- **A validator sees only its clean environment:** `HOME`, the fixed `PATH`, `PYTHONPATH`, `LAYER_COMMAND` and the variables its pack's `validator_env` names, even when the server's own environment holds others, and a named variable the server lacks is not set.
- **A validator that prints more than 4 KB to stderr** is denied with only its last 4 KB and a marker giving how many bytes came before, in the answer and the log alike, and `validator_stderr_kb` changes that limit; 0 and 10241 are refused.
- **A validator that outlasts `run_command`'s budget is stopped:** with `validator_timeout_s` at 30 and a validator that sleeps 40 seconds, `run_command` answers within 30 seconds with a denial saying the budget ran out, no job is made, and the validator's process is gone; a validator that sleeps 2 seconds under the same setting is accepted and its job runs.
- **A denial is a job that ends at once:** a call for a command that does not exist, and one its validator refuses, each answer `decision: denied` with a `job_id`; `wait_job` on it answers `denied` with the reason and no lines, `cancel_job` answers `already_ended: true`, `list_jobs(statuses=["denied"])` lists it, `shell-gate log --job` shows its line, and it never counts towards the token's active jobs. A call with an unknown argument is refused as an error with no `job_id`, and no job is made.
- **A request key makes a retry safe:** a call resent with its key returns the same job with `repeat: true` and runs nothing, also while the first call's validator is still running, when the repeat waits for it and answers with the job it allowed; two calls with one key sent at the same moment start one job; a key resent with other `args`, another `cmd` or another `target` is refused as an error naming the job, while one resent with its `args` keys reordered, other spacing or `2.0` for `2` is the same call; `true` for `1` is another call, and so is a `target` named where the first call left it out; a key whose call ended in an error is free again, while a denied call's key returns the same denial; the same key under two token names starts two jobs; a missing key, or one with an uppercase letter or 65 characters, is refused, while `restart-web-k3f9` passes.
- **A validated call leaves its pack unchanged:** after a validator imports a helper, no `__pycache__/` exists in the pack and its hash still matches `packs.lock`.
- **A fixture repository holds two packs, tests and a README,** and installing from it checks `pack-catalog.yaml`: a missing file, an unknown key, a missing `#<pack name>`, a name not listed and a listed pack with no folder are each refused, and an install of a listed pack puts only its folder in `commands/`. A pack holding a `_tests/` folder is refused. A local install from `./` is recorded with its full path, and `pack update` run from another folder finds the same repository. A fixture repository with a submodule, an LFS pointer and a hook installs with none of them followed or run, even when the test's own git configuration turns them on, and a URL other than HTTPS or SSH is refused. A shortened commit id is refused, and a fixture server that refuses to fetch a commit by its id still installs a pinned commit through the full fetch, which says so.

### A client that cuts answers or gives up

- **A unit test checks that every block of output lines ends with its `[end: line N]`,** and that `cursor`, `done` and `truncated` come after the block in every answer.
- **A unit test reads long lines whole:** a line of 32,000 plain characters comes back whole from `read_output(cursor=N, max_lines=1)`, in an answer of at most 32 KB, while a line of 20,000 quotes, which JSON doubles, and a line of 40,000 characters each answer that the line cannot be read whole, with its length.
- **A unit test pages `search_output` through an output with more matches than `max_matches`,** and checks that following its `cursor` returns every match once and in order, and that the last page's `cursor` is the line after the output's last line. A search slowed on purpose past its 25 seconds answers with `truncated: true` and a `cursor` from which a second search finds the rest.
- **The scripted end-to-end client also cuts answers on purpose,** at fewer characters than the server sends, as a client with a lower limit would. It checks that each cut answer has lost its end line and its `cursor`, so nothing in it claims a full page.
- **It also drops the connection on purpose** right after sending a `run_command`, once for a job that ends within seconds and once for one that does not, then resends the same call with the same `request_key`, and checks that it gets the same job with `repeat: true` both times, that the command ran once, and that `list_jobs(statuses=["succeeded", "running", "pending_approval"])` shows the job, which is what an agent is told to check after a timeout.

### Sizes of the guidance

- **A unit test measures the server's MCP `instructions` and every tool description** and fails when the instructions pass 2,000 characters or a tool description passes 600. The guidance is paid for on every turn of every session, as described in [mcp-interface.md](mcp-interface.md#guidance-for-the-agent), so it may grow only by changing the limit on purpose.
- **The same test checks the `hint`** that a lost agent's answer carries: one fixed text of at most 300 characters, and `load_instructions` returning exactly the `instructions` the server sends.
- **The same test checks the descriptions in the test packs:** a pack's and a command's `description` is one line of at most 120 characters.

## When each test runs

| When | What | Where |
|---|---|---|
| Every change | Unit tests | CI, on Linux and macOS |
| Every change | Integration tests against the OpenSSH container | CI, on Linux |
| Every change | The wrapper-interface tests, for `self` and for the Mac over SSH | CI, on a GitHub macOS runner |
| Before each release | An end-to-end check driven by a scripted MCP client | On Linux with a VM, and on a GitHub macOS runner |

### The end-to-end check

A scripted MCP client, with no AI in it, runs from the VM against a real server: it connects with a token, lists the packs and a pack's commands, describes commands, runs a command that ends within `wait_s` and one that does not, has one approved with `shell-gate approve` and one rejected, meets a denial, and uses both an SSH target and a `self` target. It passes or fails the same way every time, so it is the release gate.

- **On Linux,** the client runs in a VM and reaches the server over the network, as an agent's VM does.
- **On macOS,** it runs on a GitHub macOS runner, started by hand or by a release tag, since no Mac of the project's own is assumed. A hosted runner cannot host a VM, so the client runs on the runner itself and reaches the server at `127.0.0.1`. Its SSH target is the runner itself, through macOS's own `sshd` started for the run, and its `self` target is a separate `run_as` user.

### No agent behaviour is tested

No test checks how an AI agent uses the gate, in any client or with any model. The project promises that the server follows the MCP specification and that nothing the agent reads is written for one client, as described in [mcp-interface.md](mcp-interface.md#what-is-promised-about-clients); how a model acts on the guidance is not promised. The layer enforces every rule whatever the agent does, and the guidance is improved from what is seen in use.
