# Round 10, C7: the job process model

*Started 2026-12-06*

Round 10's C7 found that nothing can wait for a command once it is disowned. Tracing it through every earlier round showed a wider gap: the docs say what a job must do on its target, but never which processes do it. This file holds the design proposed to close that gap, and every change it makes to `docs/architecture/`, for a pull request of its own. Until that pull request is merged, the documents of `docs/architecture/` hold, as for every file in the archive.

Decision numbers and line numbers in this file are as they were when round 10 started, before its D2 renumbered the decisions; round 10's D2 status gives the mapping.

Status: each section below is `proposed` until it is discussed, then `agreed` or `changed`, with what changed.

**Settled:** the design and every decision change below were applied as proposed, in decisions 57, 59, 61-66 and 74 as numbered after round 10, which were 55, 57, 59-64 and 72 here, and in `wrappers.md`, `failure-handling.md`, `mcp-interface.md`, `targets.md`, `testing.md` and `topology.md`. One part changed: the look 30 seconds after the deadline stops a job only when its keeper is gone, and leaves a running keeper to keep the deadline by its own clock, so a gate machine whose clock runs ahead of the target's never cuts a job short. The open points were settled as proposed: `USR1` for a stop, the keeper's check once a second, the stopper's 15 seconds and the backup's 30 seconds; `exit` is described by its fields, its format left to the code; macOS and anything else that ends a session's processes is found by `target test` closing a test job's channel, as is a missing `mkfifo`.

## Why it keeps coming back

Each round fixed the one consequence it found, on top of round 2's settlement that "the wrapper writes `exit`":

| Round | Finding | Patch |
|---|---|---|
| 1, S3 | A stop does not stop the remote command | Its own process group, stopped over a second connection |
| 2, C6, G2, G3 | A command dies on a dropped connection; nothing says what writes `exit`; how output is read again | Detach with `set -m` and `disown`; "no recorder: the wrapper writes `exit`"; streaming from a byte offset |
| 3, S3, W1, W2 | Reused ids; systemd kills `self` jobs; `sudo`'s terminal | The start-time check; a scope; a new session |
| 4, G2 | A job that ended during a long sleep reads as timed out | One last look |
| 8, C5, C6 | `lstart` moves with clock steps | Field 22 of `/proc/<id>/stat` |
| 9, C3 | Leftovers outlive the group's leader | The wrapper stops the group before writing `exit` |
| 10, C7 | Nothing can wait for a disowned command | This file |

Round 2's settlement is the root. It assumed that the part of the wrapper on the channel could wait for a detached command and write its exit code. It cannot: tried with `bash` 5.2, `wait` on a disowned job's id returns 0 at once while the job still runs, and the part on the channel ends with the channel anyway.

## The gaps

| ID | Gap | Where |
|---|---|---|
| G1 | No waiter. After a broken channel, nothing collects the command's exit code, stops what it left behind, writes `exit` or keeps the timer. | decisions 55, 60, 61, 62, `wrappers.md:16`, `wrappers.md:42`, `wrappers.md:46` |
| G2 | The output taggers have no place. In the command's group, round 9's stop of the leftovers kills them before they drain, losing the last lines; tied to the channel, they stop writing output when it breaks. | decision 55, `wrappers.md:31` |
| G3 | The timer's clock is not stated. `sleep N` waits on `CLOCK_MONOTONIC`, which stops while the machine sleeps, so a `self` job on a laptop that sleeps runs past `timeout_s`, while decision 59 counts the sleep as time used. | decisions 59, 62, `wrappers.md:42` |
| G4 | Three things stop a job, each its own way: the layer over a second channel, the wrapper's timer, and round 9's stop of the leftovers. Each sends its own `TERM` and `KILL`, two of them write the final state, and `kill_confirmed` rests on a second channel that can fail halfway. | decisions 61, 62, `wrappers.md:42`, `wrappers.md:49` |
| G5 | The end of an SSH session can kill a detached job. On a target whose systemd-logind sets `KillUserProcesses=yes`, everything started in a session dies when the session closes, so a job dies with its channel, and `target test` does not notice. | decisions 55, 72, `targets.md:218` |
| G6 | `lost` is too broad. A command killed by the out-of-memory killer ends as `lost` though its parent could know its signal, and a reboot cannot be told from anything else, though the boot id is already read. | decision 60, `mcp-interface.md:379` |
| G7 | The rule for removing a folder left behind, "once no process of the job's group is left", does not say who else may still write to the folder. | decision 57, `wrappers.md:27` |
| G8 | `target test` imitates a job, running a `sleep` in a group of its own, instead of the real wrapper, so it cannot catch G1, G2 or G5. | decision 72, `targets.md:218` |

## The design

Status: agreed.

Every protocol's wrapper is one piece of `bash` with four roles, each with one job. Every role but the keeper runs on a channel and may end with it; the keeper never touches a channel.

| Role | Where it runs | What it does |
|---|---|---|
| **Starter** | The job's first channel | Checks `job_dir`, receives the script whole, writes the `job` record, starts the keeper detached, waits for its `started` record, and carries on as the first reader. |
| **Keeper** | Detached, in a process group of its own, writing only files | Starts the two taggers in its own group, then the command in a new group, and waits for the command as its own child. Keeps the deadline, takes a stop request, and ends every job the same way, writing `exit`. |
| **Reader** | Any channel, one at a time | Streams `output` from the layer's byte offset, then the `exit` record, as today. |
| **Stopper** | A second channel | Asks the keeper to stop the job and waits for its `exit` record, or stops the command's group itself when the keeper is gone. |

### The job's folder

`<job_dir>/<job id>/`, readable only by the user the command runs as, holds:

| File | Written by | Holds |
|---|---|---|
| `script.sh` | Starter | The script, once all of it has arrived |
| `job` | Starter | The start time by the wall clock, the deadline, `start + timeout_s`, and the boot id: on Linux `/proc/sys/kernel/random/boot_id`, on macOS `kern.boottime` |
| `started` | Keeper | The keeper's process id and the command's group id, each with its start time, read as decision 63 says |
| `out.fifo`, `err.fifo` | Keeper | The pipes from the command to the taggers |
| `output` | Taggers | Every line, marked with its stream, as today |
| `stop` | Stopper | Why the stop was asked, for the keeper's record |
| `exit` | Keeper, last | The ending, written whole through `exit.tmp` and a rename |
| `reader.pid` | Reader | The current reader and its start time, as today |

### The keeper

1. **Starts detached,** from the starter, in a process group of its own, through `bash` job control and `disown`, so the starter and its channel may end at any time. It sets a handler for `TERM`, so no signal meant for a job ends it.
2. **Starts the taggers in its own group,** one per stream, each appending whole lines to `output`. They sit outside the command's group, so stopping the command's group never reaches them, and they end once every writer of their pipe is gone.
3. **Starts the command in a new group,** with job control, stdin from `/dev/null` and its output into the two pipes. The command leads that group, so the start-time check on the group reads the command itself.
4. **Writes `started`,** with its own id and the group's, each with its start time.
5. **Waits for the command as its own child,** checking once a second whether it has exited, whether the deadline has passed by the wall clock, or whether a stop was asked.
6. **Ends every job the same way,** whichever came first: it sends `TERM` to the command's group, then `KILL` after 10 seconds to whatever is left, and checks that the group is empty. It then waits for the taggers to drain, and writes `exit`.

`exit` holds the command's exit code, or the signal that ended it; how the job ended, `exited`, `timed_out` or `stopped`; whether the group was confirmed empty, `kill_confirmed`; and the time it ended.

### Stopping a job

- **`cancel_job` and `shell-gate cancel`** record on the gate machine that the job is being stopped, as today, and then send a stopper over a second channel.
- **The stopper** checks the keeper's start time, writes `stop` with the reason, and signals the keeper, which stops the job as in step 6. It waits up to 15 seconds for `exit` and returns it.
- **When the keeper is gone and the command's group still lives,** such as after the keeper was killed, the stopper sends `TERM` and then `KILL` to the group itself, after the start-time check, and reports whether the group ended.
- **The deadline** is the keeper's: the start plus `timeout_s`, checked by the wall clock, so time a machine spends asleep counts, on the target and on the gate machine alike.
- **A backup on the gate machine:** when no `exit` has appeared 30 seconds after the deadline, the layer sends a stopper, which covers a keeper that was killed. A target the layer cannot reach then, nor at the one last look decision 59 gives, ends the job as `timed_out` with `kill_confirmed: false`, as today.

### How the layer reads the ending

| `exit` says | Final state |
|---|---|
| Exited with 0 | `succeeded` |
| Exited with another code | `failed`, with the code |
| Ended by a signal nobody asked for, such as the out-of-memory killer's `KILL` | `failed`, naming the signal and that no stop was asked |
| `timed_out` | `timed_out`, with `kill_confirmed` |
| `stopped` | `cancelled`, with `kill_confirmed` |
| No `exit`, no keeper and no process of the command's group | `lost`: `the target rebooted` when the boot id changed, otherwise `the job's keeper was killed` |

A stop the layer recorded before the command ended still gives `cancelled`, as today, whatever `exit` says.

### Removing the folder

The layer removes a job's folder once it has read its `exit` record, or, for a folder left behind, the next time it reaches that target, once neither the keeper nor any process of the command's group is left, each checked against its start time.

### Testing a target

`target test` runs a short job through the real wrapper: it starts a `sleep` as a job, closes the job's first channel, and checks over a new one that the keeper and the command still run. It then stops the job through a stopper and checks that `exit` says `stopped` with `kill_confirmed`. A job that did not survive its first channel fails with its own line: `a job did not survive the end of its connection; on systemd, a KillUserProcesses=yes setting does this: exclude the user with KillExcludeUsers in logind.conf`.

### What was tried

Tried on Linux with `bash` 5.2, with the starter exiting at once after starting the keeper, as a broken channel would:

| Case | Result |
|---|---|
| A command prints to both streams, leaves a background child and exits 3 | `exit` holds 3; the child was stopped; every line was kept; the group is gone |
| `timeout_s` of 2 passes | `TERM`, code 143, `timed_out`, confirmed |
| A command that ignores `TERM` is stopped through the keeper | `KILL` after 10 seconds, code 137, `stopped`, confirmed |

macOS, BusyBox and a real SSH target, the `self` scope under systemd, and a laptop that sleeps are for the integration tests.

## Changes to the decisions

Status: agreed. Each entry gives the parts that change; the rest of the entry stays.

### 55. A command runs detached under a keeper, in a process group of its own, on every target

- **Decision:** every command runs detached where it runs, on an SSH target or on the gate machine. The wrapper starts a keeper, detached in a process group of its own, which starts the command in a second, new process group, led by the command, and waits for it as its own child. The command's output, and finally the keeper's `exit` record, are written to files in `<job_dir>/<job id>/`, readable only by the user it runs as. `bash` alone does all of it, with job control and `disown`, the same on Linux and macOS. stdout and stderr go into one file through two taggers in the keeper's group, each line marked with its stream.
- **Why, added:** a disowned process cannot be waited for, and the part of the wrapper on the channel ends with it, so the process that collects the command's exit code must be its parent and be detached itself. The taggers sit outside the command's group, so stopping what the command leaves behind never cuts its last lines.
- **Rejected, added:** the command itself detached with nothing left to wait for it, which leaves no process to collect its exit code once the channel breaks; the taggers in the command's group, which stopping its leftovers kills before they drain; the taggers on the channel, which stop writing output when it breaks.

### 57. A job's folder on its target is removed once the layer has read it

- **Decision:** the layer removes a job's folder once it has read its `exit` record, or, for a folder left behind, the next time it reaches that target, once neither the keeper nor any process of the command's group is left there.

### 59. The layer follows a job over the same channel, and again after a broken channel or a restart

- **Decision, changed:** "until the job's `timeout_s` passes" becomes "until the job's deadline passes, its start plus `timeout_s` by the wall clock".

### 60. A job's ending is read from the keeper's `exit` record

- **Decision:** the keeper writes `exit` once every process of the command's group is gone and the taggers have drained, whole, through a temporary file and a rename: the command's exit code or the signal that ended it, how the job ended, `exited`, `timed_out` or `stopped`, whether the group was confirmed empty, and the time. The layer reads the ending from it, never from the channel's own exit code, as the table in this file gives. A job with no `exit`, no keeper and no process of its group ends as `lost`, with `the target rebooted` when its boot id changed, and otherwise `the job's keeper was killed`.
- **Why:** `ssh` exits with 255 both when the connection fails and when the command does, so only a record kept where the command ran can tell them apart. The keeper is the command's parent, so it knows how the command ended, a signal included, and a rename means a reader never sees half a record.
- **Trade-off accepted:** a reboot, or a killed keeper, leaves the command's own outcome unknown, and the reason says which. Both are rare, and a keeper of the keeper could be killed the same way.
- **Rejected:** no process waiting for the command, with `exit` written by whatever is on the channel, which a broken channel leaves with no writer; reading the exit code from the channel; a keeper of the keeper.

### 61. A command's exit ends its process group

- **Decision, changed:** "the wrapper stops whatever is left" becomes "the keeper stops whatever is left".
- **Why, added:** the keeper sits outside the command's group, so it signals the whole group and never itself.
- **Rejected, added:** the keeper inside the command's group, as its leader, which every stop's signals reach and which must list the group's members to stop all but itself, with tools that differ between Linux, macOS and BusyBox.

### 62. A stop goes through the keeper, which also keeps the deadline by the wall clock

- **Decision:** `cancel_job` and `shell-gate cancel` record that the job is stopping and send a stopper over a second channel, which checks the keeper's start time and asks it to stop. The keeper keeps the job's deadline, its start plus `timeout_s`, checked against the wall clock once a second. Either way the keeper stops the command's group, `TERM` then `KILL` after 10 seconds, and records the result in `exit`, with `kill_confirmed`. The stopper waits up to 15 seconds for `exit`; only when the keeper is gone and the command's group still lives does it signal the group itself. When no `exit` has appeared 30 seconds after the deadline, the layer sends a stopper. A job whose target cannot be reached then, nor at the one last look decision 59 gives it, ends as `timed_out` with `kill_confirmed: false`.
- **Why:** one process stops every job the same way, whatever asked, and the one that saw the group end is the one that records it. The deadline holds on the target whether or not the gate machine can reach it. `sleep` waits on a clock that stops while the machine sleeps, so a deadline by the wall clock is what makes a laptop's sleep count, as decision 59 already counts it.
- **Trade-off accepted:** a clock step moves the deadline by the size of the step.
- **Rejected:** keeping `timeout_s` on the gate machine only, which leaves a command running on a target the gate machine cannot reach; a timer that sleeps for `timeout_s`, whose clock stops while the machine sleeps; every stopper signalling the group itself, three ways to stop a job and two writers of its final state.

### 63. Every stored id is checked against a start time that never changes

- **Decision, changed:** "the command's group and each reader" becomes "the keeper, the command's group and each reader".

### 64. Every protocol runs commands through its own wrapper, which meets one interface

- **Decision, changed:** the list of results gains "a keeper detached in a group of its own that waits for the command in another", "a deadline by the wall clock", "a stop through the keeper", and "the ending from the keeper's `exit` record", in place of "its own timer for `timeout_s`" and "the exit code from its file".

### 72. `shell-gate target test` checks a target the way a job uses it

- **Decision, changed:** in place of "a `sleep` it then stops over a second connection", the test runs a short job through the real wrapper, closes its first channel, checks over a new one that the keeper and the command still run, and stops it through a stopper, checking that `exit` says `stopped` with `kill_confirmed`.
- **Why, added:** a target that kills a session's processes when the session ends, such as one with `KillUserProcesses=yes`, kills every job with its channel, and only a test that closes the channel finds it.

## Changes to the other documents

| Document | Change |
|---|---|
| `wrappers.md` | A section "The processes of a job" with the roles, the job's folder and the keeper's steps, in place of the bullets on detaching, the timer, the exit code and stopping; the `self` wrapper notes that its scope holds the keeper too; "Adding a protocol" lists the keeper |
| `failure-handling.md` | Rows for a command killed by the out-of-memory killer (`failed`, naming the signal), a killed keeper (`lost` with its reason, and the backup stopper), a reboot (`lost`, `the target rebooted`), and a job that does not survive its channel (`target test`); the rows on stopping, the timer, leftovers and "No exit code" follow the keeper |
| `mcp-interface.md` | The `failed` and `lost` rows of the job states, and `kill_confirmed` coming from the keeper |
| `targets.md` | Testing a target, and its table of failures |
| `testing.md` | The cases tried above, on Linux and macOS and through the container; a keeper killed mid-job; a command killed with `KILL` from outside; a laptop that sleeps past a `self` job's deadline; a target with `KillUserProcesses=yes` failing `target test` |

## Open points for the pull request

- The signal a stopper sends the keeper, such as `USR1`, and the format of `exit`, such as one `key=value` per line.
- The intervals: the keeper's check once a second, the stopper's 15 seconds, the backup's 30 seconds.
- Whether macOS ends a session's processes in any setup, as `KillUserProcesses=yes` does on Linux.
- `mkfifo` on every target: BusyBox and macOS have it; anything else is checked by `target test`.
