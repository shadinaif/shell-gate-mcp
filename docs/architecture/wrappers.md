# Wrappers

Every command runs on its target through a wrapper: fixed code that ships with the engine and travels with each job, so nothing of shell-gate's is installed anywhere. Each protocol has its own wrapper, and every wrapper meets the one interface below, so a job behaves the same, and its states mean the same, on every target. A new protocol is added by writing a wrapper that meets it.

The **channel** is how the layer reaches a target's wrapper: an SSH connection for an SSH target, a local process for a `self` target. A **second channel** is another one opened beside it, such as to stop a command.

## The interface

Every wrapper gives these results, whatever its protocol.

### The processes of a job

A wrapper is one piece of `bash` with four roles. Every role but the keeper runs on a channel and may end with it; the keeper never touches a channel, so nothing that happens to a channel reaches the command.

| Role | Where it runs | What it does |
|---|---|---|
| **Starter** | The job's first channel | Checks `job_dir`, receives the script whole, writes the `job` record, starts the keeper, waits for its `started` record, and carries on as the first reader |
| **Keeper** | Detached, in a process group of its own, writing only files | Starts the taggers and the command, waits for the command as its own child, keeps the deadline, takes a stop request, and ends every job the same way, with the `exit` record |
| **Reader** | Any channel, one at a time | Streams `output` from the layer's byte offset, then the `exit` record |
| **Stopper** | A second channel | Asks the keeper to stop the job and waits for its `exit` record, or stops the command's group itself when the keeper is gone |

The keeper, step by step:

1. **It starts detached,** from the starter, in a process group of its own, through job control, `set -m`, and `disown`, so the starter and its channel may end at any time. It handles `TERM` itself, so no signal meant for the job ends it. Before anything else, it writes its own process id and start time to `started`, so a folder without them proves nothing of the job ever ran.
2. **It starts the two taggers in its own group,** one for each stream, each appending whole lines to `output`, marked as from stdout or stderr. They sit outside the command's group, so stopping that group never cuts the last lines, and they end once every process writing to them is gone.
3. **It starts the command's group before the command,** with job control: a background job, with stdin from `/dev/null` and its output into the taggers' pipes, `out.fifo` and `err.fifo`, whose first step is to wait for `go` on `go.fifo`. The job's process id is its group's id, known at once. Without a terminal there is no hang-up signal to guard against, so no new session is needed.
4. **It adds the group's id to `started`,** with its start time, as checked below, **and only then writes `go`.** On `go`, the job marks the folder with `ran` and replaces itself with the command through `exec`, so the command keeps the job's process, and with it the group's leadership and the start time recorded for it. A keeper that dies before writing `go` closes the pipe: the job reads nothing and exits without running anything. A group that is not in `started` therefore never ran anything, and neither did one with no `ran` mark.
5. **It waits for the command as its own child,** looking once a second at three things: whether the command has exited, whether the deadline has passed by the wall clock, and whether a stopper asked it to stop.
6. **It ends every job the same way,** whichever came first: it sends `TERM` to the command's group, then `KILL` after 10 seconds to whatever is left, and checks that the group is empty. Then it waits for the taggers to drain, and writes `exit`, whole, through `exit.tmp` and a rename: the command's exit code or the signal that ended it; how the job ended, `exited`, `timed_out` or `stopped`; whether the group was confirmed empty, `kill_confirmed`; and the time.

### Starting a command

- **One command line, built the same way for every protocol.** The `ARG_` variables come first, each quoted with `shlex.quote`, then `<bash 5> -c '<wrapper>'`. An `exec` command's elements are quoted into the same line. A POSIX shell parses that line once, so the trap described in [commands.md](commands.md#the-command-line-trap) applies on every target, and the same guards stop it.
- **`bash` 5 or newer, found the same way.** A short POSIX snippet before the wrapper tries `/opt/homebrew/bin/bash`, `/usr/local/bin/bash`, `/usr/bin/bash` and `/bin/bash` in that order and takes the first that is version 5 or newer. When none is, the job ends as `failed` before anything runs, with no exit code, naming each `bash` found and its version.
- **A script arrives whole.** It comes on standard input on the same channel, after its length. The starter saves it as `script.sh` in the job's folder, and the keeper runs it only once all of it has arrived, so a channel that breaks while sending never runs half a script.
- **The command runs under the keeper, in a process group of its own,** as described in [The processes of a job](#the-processes-of-a-job). `bash` alone does all of it, the same on Linux and macOS.
- **It runs in the home folder of the user it runs as.** A command that needs another folder takes it as an argument.
- **Every command gets the same clean environment.** The wrapper starts it with `env -i`: `HOME` of the user it runs as, the fixed `PATH`, and the command's `ARG_` variables, nothing else. Nothing from the login, the user's startup files or the layer reaches it, so `LANG` is unset and tools run in the `C` locale. A pack then finds the same tools and prints in the same form on every target, and a tool outside the fixed `PATH` is called by its full path.
- **The fixed `PATH` is one list, the same on every system:** `/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/local/sbin:/usr/bin:/usr/sbin:/bin:/sbin:/snap/bin`. Homebrew's folders come first, for an Apple-silicon Mac, `/usr/local` next, for an Intel Mac's Homebrew and tools installed by hand, then the system's own folders, `sbin` included for admin tools, and Ubuntu's `/snap/bin` last, where tools such as `lxc` live. A folder that does not exist on a system is skipped by the shell, so no step needs to tell the systems apart, as with the `bash` list.

### The job's folder: `job_dir`

- **Every job has a folder, `<job_dir>/<job id>/`, readable only by the user the command runs as.** It holds:

  | File | Written by | Holds |
  |---|---|---|
  | `script.sh` | Starter | The script, once all of it has arrived |
  | `job` | Starter | The start time by the wall clock, the deadline, the start plus `timeout_s`, and the boot id, a value that names the boot itself and that no clock change touches: on Linux `/proc/sys/kernel/random/boot_id`, on macOS `kern.bootsessionuuid`, never `kern.boottime`, which macOS adjusts when the clock is set |
  | `started` | Keeper | The keeper's process id, written before anything else, and then the command's group id, each with its start time |
  | `out.fifo`, `err.fifo` | Keeper | The pipes from the command to the taggers |
  | `go.fifo` | Keeper | The pipe on which the keeper says `go`, once it has recorded the command's group |
  | `ran` | The command's group | The mark that the command started, written just before `exec` |
  | `output` | Taggers | Every line, marked with its stream |
  | `stop` | Stopper | Why the stop was asked |
  | `exit` | Keeper, last | How the job ended, written whole |
  | `reader.pid` | Reader | The current reader and its start time |

- **`job_dir` is `~/.shell-gate/jobs/` by default,** in that user's home. A target may set its own: an absolute path, or one starting with `~/`, which is expanded where the command runs. Anything else stops startup. The default is created when it is missing, by the wrapper and by `target test` alike, readable only by its user. A folder the target sets must exist beforehand, and the layer never creates it: it may sit where the user cannot create it, such as under `/var/lib`, so the engineer creates it.
- **A `job_dir` may contain spaces,** on Linux and macOS alike, so the wrapper quotes it, and every path under it, wherever it uses one, and the tests run a job in a `job_dir` with a space in its name.
- **Before using `job_dir`, the wrapper and `target test` check it:** it is a real folder, not a link, owned by that user, readable only by that user, and the user can create files in it. Otherwise they refuse, so job output never lands in a folder another user prepared. A missing default is created first; a missing folder the target sets is refused, naming it and saying it must be created beforehand.
- **The layer removes the job's folder** as soon as it has read its `exit` record, since every line is already in the job's `output.jsonl` on the gate machine. A folder left behind, by a job that ended as `lost` or a removal that failed, is removed the next time the layer reaches that target, once neither the keeper nor any process of the command's group is left there, each checked against its start time as below. The keeper writes into the folder until it ends, so only then is nothing of the job left to write there.

### Output and following

- **stdout and stderr go into one `output` file,** each line marked by its tagger as from stdout or stderr, so `!` for stderr keeps working. Lines from the two streams keep about the order in which they were written; the order within each stream is exact. The taggers write whether or not a channel is open.
- **The reader streams the output over the channel.** The starter carries on as the first reader once the keeper has written `started`, and sends the `output` file's new lines as they are written, until `exit` appears and the file has been read to its end, then sends the `exit` record. The stream is framed, so the layer tells the output apart from the wrapper's own messages, such as the ids in `started`. A reader that finds the keeper gone with no `exit` says so, with whether any process of the command's group is left.
- **The layer keeps its place as a byte offset,** the number of bytes of `output` it has read, saved in the job's folder on the gate machine, so a restarted server knows it too. After a broken channel or a restart, it opens a new channel and runs the wrapper in a mode that streams `output` from that offset onward.
- **Only one reader per job.** The reader writes its process id, and that process's start time, to `reader.pid` in the job's folder. A reader started later stops the one named there before it starts, if it is still that same process, since an old reader on a dead channel would otherwise wait until its next write.

### Surviving the layer

- **A broken channel does not touch the command.** Only the reader ends with it; the keeper, the taggers and the command never touch a channel. The layer tries to open a new channel every 30 seconds until the job's deadline passes, its start plus `timeout_s` by the gate machine's clock. The job stays `running` meanwhile, and `wait_job` says `reconnecting: true`. When the deadline passes with the channel still broken, the layer makes one last look, as below.
- **One last look, at the deadline or after it.** When the deadline passes with the channel still broken, or a laptop that slept, or a server that was stopped, for longer than a job's `timeout_s` finds its reconnect window already over, the layer opens a channel once and reads the job's folder before it decides how the job ended: an `exit` record gives the job's real ending and the rest of its output, `timed_out` included; a keeper still running is followed on, since it keeps the deadline by its own clock; a command whose keeper is gone is stopped by a stopper and ends as `timed_out`; and no `exit`, no keeper and no process of the command's group give `lost`, with its reason. Only when that one look cannot reach the target does the job end as `timed_out` with `kill_confirmed: false`, saying the keeper on the target stops it. When no `started` record ever reached the layer, because the first channel broke before it, the layer does not know whether a keeper started, so the reason says only what is known: `the target could not be reached; whether the command started is unknown, and if it did, its keeper stops it at the deadline`. A job followed over an open channel needs no look: it ends when its `exit` record arrives.
- **A restarted server picks running jobs up again,** on every target. At its next start, before it accepts a request, it opens a new channel to each running job and reads on from where it stopped, under the same rules as after a broken channel, as described in [mcp-interface.md](mcp-interface.md#why-jobs-and-not-one-call).
- **Removing or changing a target while its jobs run loses them.** The layer follows a job by its target's name, with the target's definition as it is now, not as it was when the job started. A reload or restart that removes the target, or changes its `protocol`, `host`, `port`, `user`, `run_as` or `job_dir`, leaves the layer looking for the job where it no longer is. A job still followed over its open channel ends as usual. One that needs a new channel, after a broken channel or a restart, ends as `lost`: either its target was removed, or its files were not found where the target now points. A stop goes over a second channel to where the target now points, so it ends with `kill_confirmed: false`. The command runs on where it started until it ends or its keeper stops it at the deadline, and its folder there is never removed by the layer. A changed `jump` only changes the route, and the job is followed on if the new route reaches the same target. The docs warn the engineer to remove or change a target only when it has no running job.
- **The keeper keeps the deadline.** It reads the wall clock once a second against the deadline in the `job` record, so time a machine spends asleep counts, as the layer counts it, and when the deadline passes it stops the job as in step 6, with `timed_out` in `exit`. The limit then holds whether or not the layer can reach the command. A plain `sleep` for `timeout_s` would wait on a clock that stops while the machine sleeps. A clock step on the target moves the deadline by the size of the step.
- **A keeper still running is always followed on,** so the deadline stays with its own clock, and a gate machine whose clock runs ahead never cuts a job short. Only a command whose keeper a reader reports gone is stopped by the gate machine's clock: when the deadline passes, a stopper stops its group, and the job ends as `timed_out`.

### Ending and stopping

- **The ending comes from the `exit` record,** never from the channel's own exit code, so a command that exits with the same code a broken channel gives, such as `ssh`'s 255, is never mistaken for one:

  | `exit` says | Final state |
  |---|---|
  | Exited with 0 | `succeeded` |
  | Exited with another code | `failed`, with the code |
  | Ended by a signal no stop asked for, such as the out-of-memory killer's `KILL` | `failed`, naming the signal |
  | `timed_out` | `timed_out`, with `kill_confirmed` |
  | `stopped` | `cancelled`, with `kill_confirmed` |

  A stop the layer recorded before the command ended still gives `cancelled`, whatever `exit` says.
- **A group never outlives its command.** When the command exits by itself, the keeper stops whatever is left in its group, `TERM` then `KILL` after 10 seconds, before it writes `exit`, so the leader's start time, checked below, always speaks for the group. The keeper sits outside that group, so it signals the whole group and never itself.
- **The first thing the starter sends back is the `started` record:** the keeper's id and the command's group id, each with its start time. The layer keeps them in the job's folder on the gate machine; they are never shown as output.
- **A stored id is checked against its start time before it is used.** A process id or group id can belong to another process of the same user after a reboot, or once the numbers wrap around, such as another job's command. So right after the keeper starts, the command starts and each reader starts, the start time of that process is read the same way it is read later to check it, and saved beside the id: on Linux, field 22 of `/proc/<id>/stat`, the start in clock ticks since boot, with `/proc/sys/kernel/random/boot_id`, both read by `bash` itself; on macOS, `ps -o lstart= -p <id>` run with `TZ=UTC0`. It is never worked out instead. Before any `kill -0`, `TERM`, `KILL`, `USR1` to a keeper or stop of an old reader, it is read again, and the signal is sent only when it is unchanged; otherwise the process it recorded is gone. Neither value changes while its process runs, so a clock step, such as a time sync after a laptop wakes, or a new time zone never makes a job's own process look like another.
- **On `cancel_job` or `shell-gate cancel`,** the layer first records in the job's folder on the gate machine that it is stopping the job, and why, so that a crash or restart right after cannot turn a stopped job into a `lost` one. It then sends a stopper over a second channel, which writes the reason to `stop`, signals the keeper with `USR1` after the start-time check, and waits up to 15 seconds for `exit`. The keeper stops the job as in step 6, with `stopped` in `exit`.
- **When the keeper is gone and the command's group still lives,** such as after the keeper was killed, the stopper sends `TERM` and then `KILL` to the group itself, after the start-time check, and reports whether the group ended.
- **The job's state says whether the kill was confirmed.** `cancelled` and `timed_out` carry `kill_confirmed`, from the keeper's `exit` record or the stopper's report, false with the reason when the second channel fails or the group does not end, so the agent knows the command may still be running.
- **The records are trusted as a pack is.** The command runs as the user that owns its job's folder, so it could write `exit` or signal its keeper; a pack is trusted as a whole, as described in [commands.md](commands.md#installing-a-pack), and the command never learns where its job's folder is, since it runs in its home folder with only `HOME`, the fixed `PATH` and its `ARG_` variables.
- **A job whose first channel broke before its keeper started never ran.** The starter runs nothing until the script has arrived whole and the keeper has recorded itself, so when the layer reconnects and finds no keeper in `started`, the job ends as `failed`, with no exit code and the reason `the connection broke before the command started`, and its folder is removed. A new try is a new action, with a new request key.
- **`lost` means the outcome is unknown,** and says why. When the `ran` mark is there, no `exit` was written, and neither the keeper nor any process of the command's group is left, the job ends as `lost`: `the target rebooted` when the boot id in the `job` record has changed, and otherwise `the job's keeper was killed`. A keeper gone with no `ran` mark never let the command start, so that job ends as `failed`, with no exit code, `the job's keeper was killed before the command started`. A command killed from outside while its keeper lives, such as by the out-of-memory killer or a person, is not `lost`: the keeper records the signal, and the job ends as `failed`.

## The SSH wrapper

- **The channel is an SSH connection,** made with the system's OpenSSH client and every forced option, as described in [targets.md](targets.md#how-the-layer-runs-ssh). The command line goes as the SSH command, and the target user's login shell, which must be POSIX-compatible, parses it once, as described in [targets.md](targets.md#the-user-on-an-ssh-target).
- **`job_dir` is in the target user's home,** unless the target sets its own.
- **A broken channel is a dropped connection,** which happens whenever a laptop sleeps or changes network, or the network between the gate machine and a target fails. `ServerAliveInterval` notices it within about 45 seconds.
- **A second channel is a second SSH connection,** with the same key and options.
- **The command line shows in `ps` on the target while it starts,** `ARG_` values included, so other users of the target can briefly see them, as described in [configuration.md](configuration.md#limits). Values are small in practice, and the script itself never travels in the command line.

## The `self` wrapper

- **The channel is a local process.** For another `run_as` user, the layer runs `sudo -n -u <run_as> env -i HOME=<its home> PATH=<fixed PATH> /bin/sh -c '<command line>'`; when `run_as` is the layer's own user, the same without `sudo`. `/bin/sh` parses the command line once, as a login shell does over SSH. `env -i` keeps the layer's own environment out of every command, as described in [targets.md](targets.md#the-gate-machine-as-a-target-self).
- **`job_dir` is in the `run_as` user's home on the gate machine,** `~/.shell-gate/jobs/` unless the target sets its own, apart from the layer's own storage folder.
- **A broken channel is the local process ending,** such as when the server stops. A new channel is a new local process as the `run_as` user, running the wrapper as a reader. The keeper never belonged to the channel, so the command runs on.
- **A second channel is a second local process** as the `run_as` user.
- **The command line shows in `ps` on the gate machine while it starts,** `ARG_` values included, as it does on a target server. Other users of the gate machine are trusted, as decision 8 records: the layer keeps its secrets readable only by their owner, but does not hide its processes.
- **`sudo` logs the command line.** For another `run_as` user, `sudo` writes every command it runs to the system's log by default, so each channel's whole command line, `ARG_` values and the wrapper included, stays in `auth.log` or the journal on Linux, or the unified log on macOS, until the system's own rotation removes it. Whoever can read that log is trusted like the other users above, and the layer leaves `sudo`'s own settings as they are.
- **The channel starts in a new session, with no terminal.** The layer starts every `self` channel detached from any terminal it may have itself, such as when `shell-gate serve` runs in one. `sudo` then never gives the command a pseudo-terminal, which its `use_pty` setting, on by default since `sudo` 1.9.14, does whenever it runs from a terminal. A `self` command therefore runs without a terminal, as one over SSH does, and nothing hangs up on it when the channel ends.
- **Under systemd, each command gets its own scope.** When the server itself runs as a systemd service, as the Linux unit in [topology.md](topology.md#running-the-server) runs it, systemd stops every process the service started whenever it stops, restarts or recovers the service, whatever their user or process group. So the layer starts every `self` channel through `systemd-run --user --scope --quiet` before `sudo`, which runs it exactly as before, attached and with the same pipes, but in a group of its own that the service's stop never reaches. The layer tells it runs under systemd from its own control group. Elsewhere, on macOS or in a terminal, it starts the channel as it is, since stopping the server there does not stop a command in its own process group. The keeper that the job's first channel starts stays in that channel's scope once the channel ends, so the scope lasts as long as the job, and a stopper's channel gets a scope of its own like any other.
- **The command keeps running when the server stops,** detached like a command on an SSH target, and the next start follows it on.
- **A reboot of the gate machine ends it, and on a laptop a logout may too,** on Linux and macOS alike. On Linux, the user's systemd manager stops every scope under it when the user's last session ends, unless the user lingers, as the dedicated user on a server does, as described in [topology.md](topology.md#running-the-server); macOS ends the processes of the login session. The next start then finds no `exit` record, no keeper and no process of the command's group, and the job ends as `lost`: `the target rebooted` after a reboot, and `the job's keeper was killed` after a logout. Commands on SSH targets are not affected.

## Adding a protocol

- **A new protocol brings its own wrapper,** which meets every part of the interface above: one command line, `bash` 5 found the same way, the same clean environment, a script that arrives whole, the four roles, with a keeper detached in a group of its own that waits for the command in another, `job_dir` and its checks, one tagged output file, framed streaming from a byte offset, one reader, surviving a broken channel and a restart, the deadline by the wall clock, the ending from the `exit` record, a stop through the keeper over a second channel with `kill_confirmed`, and the start-time check.
- **It defines its channel and its second channel,** and where its default `job_dir` lives.
- **The tests that prove the interface run against every protocol's wrapper,** as described in [testing.md](testing.md), so a protocol that misses any part fails them.
