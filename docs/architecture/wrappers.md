# Wrappers

Every command runs on its target through a wrapper: fixed code that ships with the engine and travels with each job, so nothing of shell-gate's is installed anywhere. Each protocol has its own wrapper, and every wrapper meets the one interface below, so a job behaves the same, and its states mean the same, on every target. A new protocol is added by writing a wrapper that meets it.

The **channel** is how the layer reaches a target's wrapper: an SSH connection for an SSH target, a local process for a `self` target. A **second channel** is another one opened beside it, such as to stop a command.

## The interface

Every wrapper gives these results, whatever its protocol.

### Starting a command

- **One command line, built the same way for every protocol.** The `ARG_` variables come first, each quoted with `shlex.quote`, then `<bash 5> -c '<wrapper>'`. An `exec` command's elements are quoted into the same line. A POSIX shell parses that line once, so the trap described in [commands.md](commands.md#the-command-line-trap) applies on every target, and the same guards stop it.
- **`bash` 5 or newer, found the same way.** A short POSIX snippet before the wrapper tries `/opt/homebrew/bin/bash`, `/usr/local/bin/bash`, `/usr/bin/bash` and `/bin/bash` in that order and takes the first that is version 5 or newer. When none is, the job fails before anything runs, naming each `bash` found and its version.
- **A script arrives whole.** It comes on standard input on the same channel, after its length. The wrapper saves it as `script.sh` in the job's folder and runs it only once all of it has arrived, so a channel that breaks while sending never runs half a script.
- **The command runs detached, in a process group of its own.** The wrapper turns on job control, `set -m`, starts the command in the background with stdin from `/dev/null` and its output into the job's file, and lets it go with `disown`. `bash` alone does this, the same on Linux and macOS. Without a terminal there is no hang-up signal to guard against, so no new session is needed.
- **It runs in the home folder of the user it runs as.** A command that needs another folder takes it as an argument.
- **Every command gets the same clean environment.** The wrapper starts it with `env -i`: `HOME` of the user it runs as, the fixed `PATH`, and the command's `ARG_` variables, nothing else. Nothing from the login, the user's startup files or the layer reaches it, so `LANG` is unset and tools run in the `C` locale. A pack then finds the same tools and prints in the same form on every target, and a tool outside the fixed `PATH` is called by its full path.
- **The fixed `PATH` is one list, the same on every system:** `/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/local/sbin:/usr/bin:/usr/sbin:/bin:/sbin:/snap/bin`. Homebrew's folders come first, for an Apple-silicon Mac, `/usr/local` next, for an Intel Mac's Homebrew and tools installed by hand, then the system's own folders, `sbin` included for admin tools, and Ubuntu's `/snap/bin` last, where tools such as `lxc` live. A folder that does not exist on a system is skipped by the shell, so no step needs to tell the systems apart, as with the `bash` list.

### The job's folder: `job_dir`

- **Every job has a folder, `<job_dir>/<job id>/`, readable only by the user the command runs as.** It holds `script.sh`, `output`, `exit`, `reader.pid` and the wrapper's own records.
- **`job_dir` is `~/.shell-gate/jobs/` by default,** in that user's home. A target may set its own: an absolute path, or one starting with `~/`, which is expanded where the command runs. Anything else stops startup. A folder whose parent the user cannot write to, such as under `/var/lib`, is created by the engineer beforehand.
- **A `job_dir` may contain spaces,** on Linux and macOS alike, so the wrapper quotes it, and every path under it, wherever it uses one, and the tests run a job in a `job_dir` with a space in its name.
- **Before using `job_dir`, the wrapper and `target test` check it:** it is a real folder, not a link, owned by that user, readable only by that user, and the user can create files in it. Otherwise they refuse, so job output never lands in a folder another user prepared. `target test` creates the folder when it does not exist, and fails when it cannot.
- **The layer removes the job's folder** as soon as it has read the job to its end, since every line is already in the job's `output.jsonl` on the laptop. A folder left behind, by a job that ended as `lost` or a removal that failed, is removed the next time the layer reaches that target, once no process of the job's group is left there, as `kill -0` on the group shows, after the start-time check below.

### Output and following

- **stdout and stderr go into one `output` file,** each line marked by a small tagger in the wrapper as from stdout or stderr, so `!` for stderr keeps working. Lines from the two streams keep about the order in which they were written; the order within each stream is exact.
- **The wrapper streams the output over the same channel.** After detaching the command, it stays and sends the `output` file's new lines as they are written, until the `exit` file appears and the file has been read to its end. The stream is framed, so the layer tells the output apart from the wrapper's own messages, such as the process group's id.
- **The layer keeps its place as a byte offset,** the number of bytes of `output` it has read, saved in the job's folder on the laptop, so a restarted server knows it too. After a broken channel or a restart, it opens a new channel and runs the wrapper in a mode that streams `output` from that offset onward.
- **Only one reader per job.** The streaming part of the wrapper writes its process id, and that process's start time, to `reader.pid` in the job's folder. A reader started later stops the one named there before it starts, if it is still that same process, since an old reader on a dead channel would otherwise wait until its next write.

### Surviving the layer

- **A broken channel does not touch the command.** The layer tries to open a new channel every 30 seconds until the job's `timeout_s` passes. The job stays `running` meanwhile, and `wait_job` says `reconnecting: true`. If the target still can't be reached when `timeout_s` passes, the job ends as `timed_out` with `kill_confirmed: false`, saying the wrapper on the target stops it.
- **A restarted server picks running jobs up again,** on every target. At its next start, before it accepts a request, it opens a new channel to each running job and reads on from where it stopped, under the same rules as after a broken channel, as described in [mcp-interface.md](mcp-interface.md#why-jobs-and-not-one-call).
- **Removing or changing a target while its jobs run loses them.** The layer follows a job by its target's name, with the target's definition as it is now, not as it was when the job started. A reload or restart that removes the target, or changes its `protocol`, `host`, `port`, `user`, `run_as` or `job_dir`, leaves the layer looking for the job where it no longer is. A job still followed over its open channel ends as usual. One that needs a new channel, after a broken channel or a restart, ends as `lost`: either its target was removed, or its files were not found where the target now points. A stop goes over a second channel to where the target now points, so it ends with `kill_confirmed: false`. The command runs on where it started until it ends or its own timer stops it, and its folder there is never removed by the layer. A changed `jump` only changes the route, and the job is followed on if the new route reaches the same server. The docs warn the engineer to remove or change a target only when it has no running job.
- **The wrapper keeps `timeout_s` itself.** It starts a timer beside the command and, when `timeout_s` passes, records in the job's folder that it timed out, and then stops the command's process group itself, `TERM` then `KILL` after 10 seconds. The time limit then holds whether or not the layer can reach the command.

### Ending and stopping

- **The exit code is read from its file,** never from the channel's own exit code, so a command that exits with the same code a broken channel gives, such as `ssh`'s 255, is never mistaken for one. The wrapper writes the `exit` file when the command exits by itself.
- **The first thing the wrapper sends back is the process group's id and its start time.** The layer keeps them in the job's folder on the laptop; they are never shown as output.
- **A stored id is checked against its start time before it is used.** A process id or group id can belong to another process of the same user after a reboot, or once the numbers wrap around, such as another job's command. So right after the wrapper starts the command, and each reader, it reads that process's start time with the same command it uses later to check it, `ps -o lstart= -p <id>`, and saves that output beside the id. It never works the time out itself. Before any `kill -0`, `TERM`, `KILL` or stop of an old reader, it runs the same command again and acts only when the output is unchanged; otherwise the process it recorded is gone.
- **On `cancel_job` or `timeout_s`,** the layer first records in the job's folder on the laptop that it is stopping the job, and why, so that a crash or restart right after cannot turn a stopped job into a `lost` one. It then opens a second channel and sends `TERM` to the whole group, then `KILL` 10 seconds later if anything is still running.
- **The job's state says whether the kill was confirmed.** `cancelled` and `timed_out` carry `kill_confirmed`, false with the reason when the second channel fails or the group does not end, so the agent knows the command may still be running.
- **A command stopped by the layer or by the timer gets its final state,** `cancelled` or `timed_out`, from whoever stopped it, not from a file.
- **`lost` means the outcome is unknown.** If something else ends the command, such as an out-of-memory killer, a person or a reboot, and no `exit` file and no process of the job is left, the job ends as `lost`, saying how it ended is unknown.

## The SSH wrapper

- **The channel is an SSH connection,** made with the system's OpenSSH client and every forced option, as described in [targets.md](targets.md#how-the-layer-runs-ssh). The command line goes as the SSH command, and the target user's login shell, which must be POSIX-compatible, parses it once, as described in [targets.md](targets.md#the-user-on-the-server).
- **`job_dir` is in the target user's home on the server,** unless the target sets its own.
- **A broken channel is a dropped connection,** which happens whenever the laptop sleeps or changes network. `ServerAliveInterval` notices it within about 45 seconds.
- **A second channel is a second SSH connection,** with the same key and options.
- **The command line shows in `ps` on the server while it starts,** `ARG_` values included, so other users of the server can briefly see them, as described in [configuration.md](configuration.md#limits). Values are small in practice, and the script itself never travels in the command line.

## The `self` wrapper

- **The channel is a local process.** For another `run_as` user, the layer runs `sudo -n -u <run_as> env -i HOME=<its home> PATH=<fixed PATH> /bin/sh -c '<command line>'`; when `run_as` is the layer's own user, the same without `sudo`. `/bin/sh` parses the command line once, as a login shell does over SSH. `env -i` keeps the layer's own environment out of every command, as described in [targets.md](targets.md#the-laptop-as-a-target-self).
- **`job_dir` is in the `run_as` user's home on the laptop,** `~/.shell-gate/jobs/` unless the target sets its own, apart from the layer's own storage folder.
- **A broken channel is the local process ending,** such as when the server stops. A new channel is a new local process as the `run_as` user, running the wrapper in its streaming mode.
- **A second channel is a second local process** as the `run_as` user.
- **The command line shows in `ps` on the laptop while it starts,** `ARG_` values included, as it does on a server. Other users of the laptop are trusted: the layer keeps its secrets readable only by their owner, but does not hide its processes.
- **The channel starts in a new session, with no terminal.** The layer starts every `self` channel detached from any terminal it may have itself, such as when `shell-gate serve` runs in one. `sudo` then never gives the command a pseudo-terminal, which its `use_pty` setting, on by default since `sudo` 1.9.14, does whenever it runs from a terminal. A command on the laptop therefore runs without a terminal, as one over SSH does, and nothing hangs up on it when the channel ends.
- **Under systemd, each command gets its own scope.** When the server itself runs as a systemd service, as the Linux unit in [topology.md](topology.md#running-the-server) runs it, systemd stops every process the service started whenever it stops, restarts or recovers the service, whatever their user or process group. So the layer starts every `self` channel through `systemd-run --user --scope --quiet` before `sudo`, which runs it exactly as before, attached and with the same pipes, but in a group of its own that the service's stop never reaches. The layer tells it runs under systemd from its own control group. Elsewhere, on macOS or in a terminal, it starts the channel as it is, since nothing there stops a command in its own process group.
- **The command keeps running when the server stops,** detached like a command on a server, and the next start follows it on.

## Adding a protocol

- **A new protocol brings its own wrapper,** which meets every part of the interface above: one command line, `bash` 5 found the same way, the same clean environment, a script that arrives whole, a detached command in its own group, `job_dir` and its checks, one tagged output file, framed streaming from a byte offset, one reader, surviving a broken channel and a restart, its own timer, the exit code from its file, stopping over a second channel with `kill_confirmed`, and the start-time check.
- **It defines its channel and its second channel,** and where its `job_dir` lives.
- **The tests that prove the interface run against every protocol's wrapper,** as described in [testing.md](testing.md), so a protocol that misses any part fails them.
