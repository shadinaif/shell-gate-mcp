# shell-gate wrapper: runs one job's command detached under a keeper, and streams its output back as frames.
# Arguments: mode job_id job_dir timeout_s offset reason probe -- [exec elements...]
LC_ALL=C
PATH=/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/local/sbin:/usr/bin:/usr/sbin:/bin:/sbin:/snap/bin
FIXED=$PATH
mode=$1 job=$2 dir=$3 timeout=$4 offset=$5 reason=$6 probe=$7
shift 8

frame() { printf 'SG1 %s\n' "$*"; }
fail() { frame "FAIL $*"; exit 1; }

if [[ -r /proc/self/stat ]]; then
  starttime() {
    local s
    s=$(< "/proc/$1/stat") 2>/dev/null || return 1
    s=${s##*) }
    set -- $s
    printf '%s' "${20}"
  }
  bootid() { printf '%s' "$(< /proc/sys/kernel/random/boot_id)"; }
  mode_of() { stat -c %a "$1"; }
else
  starttime() {
    local s
    s=$(TZ=UTC0 ps -o lstart= -p "$1" 2>/dev/null) || return 1
    s=$(printf '%s' $s)
    [[ -n $s ]] || return 1
    printf '%s' "${s// /_}"
  }
  bootid() { sysctl -n kern.bootsessionuuid; }
  mode_of() { stat -f %Lp "$1"; }
fi

# alive PID START: the process with that id is still the one recorded, checked by its start time.
alive() {
  [[ -n $1 && -n $2 ]] || return 1
  local now
  now=$(starttime "$1") || return 1
  [[ $now == "$2" ]]
}

resolve_dir() {
  default=0
  if [[ -z $dir ]]; then
    jobs="$HOME/.shell-gate/jobs"
    default=1
  elif [[ $dir == '~/'* ]]; then
    jobs="$HOME/${dir:2}"
  else
    jobs=$dir
  fi
  folder="$jobs/$job"
}

check_dir() {
  if [[ ! -e $jobs && ! -L $jobs ]]; then
    if (( default )); then
      (umask 077 && mkdir -p -- "$jobs") || fail "job_dir $jobs could not be created"
    else
      fail "job_dir $jobs does not exist; it must be created beforehand"
    fi
  fi
  [[ -L $jobs ]] && fail "job_dir $jobs is a link"
  [[ -d $jobs ]] || fail "job_dir $jobs is not a folder"
  [[ -O $jobs ]] || fail "job_dir $jobs belongs to another user"
  local perms
  perms=$(mode_of "$jobs") || fail "job_dir $jobs cannot be read"
  (( 8#$perms & 8#077 )) && fail "job_dir $jobs can be read by others"
  local test="$jobs/.write-test.$$"
  { : > "$test"; } 2>/dev/null || fail "no file can be created in job_dir $jobs"
  rm -f -- "$test"
}

read_started() {
  kpid='' kstart='' gpid='' gstart=''
  [[ -f $folder/started ]] || return 0
  local kind pid start
  while read -r kind pid start; do
    case $kind in
      keeper) kpid=$pid kstart=$start ;;
      group) gpid=$pid gstart=$start ;;
    esac
  done < "$folder/started"
}

record() {
  local key value
  while IFS='=' read -r key value; do
    [[ $key == "$1" ]] && { printf '%s' "$value"; return 0; }
  done < "$folder/job"
  return 1
}

group_alive() {
  [[ -n $gpid ]] || return 1
  alive "$gpid" "$gstart" && return 0
  kill -0 "$gpid" 2>/dev/null && return 1
  kill -0 -- "-$gpid" 2>/dev/null
}

# The keeper: detached in a process group of its own, it runs the command in a second group and ends every job.
keeper() {
  cd "$folder" || exit 1
  local me=$BASHPID
  printf 'keeper %s %s\n' "$me" "$(starttime "$me")" >> started
  trap ':' TERM HUP INT
  usr1=0 ticked=0
  trap 'usr1=1' USR1
  trap 'ticked=1' USR2
  mkfifo out.fifo err.fifo go.fifo || exit 1
  tagger o < out.fifo &
  local tag_out=$!
  tagger e < err.fifo &
  local tag_err=$!
  exec 7<> go.fifo
  local -a vars=()
  local name
  while IFS= read -r name; do
    [[ $name == ARG_* ]] && vars+=("$name=${!name}")
  done < <(compgen -e)
  set -m
  (
    exec 7>&- 8< go.fifo
    trap - TERM HUP INT USR1 USR2
    read -r -u 8 g || exit 0
    [[ $g == go ]] || exit 0
    exec 8<&-
    : > ran
    cd -- "$HOME" || { echo "cannot enter the home folder $HOME" >&2; exit 126; }
    if (( $# )); then
      exec /usr/bin/env -i "HOME=$HOME" "PATH=$FIXED" "${vars[@]}" "$@"
    fi
    exec /usr/bin/env -i "HOME=$HOME" "PATH=$FIXED" "${vars[@]}" "$BASH" "$folder/script.sh"
  ) < /dev/null > out.fifo 2> err.fifo &
  cpid=$!
  set +m
  printf 'group %s %s\n' "$cpid" "$(starttime "$cpid")" >> started
  printf 'go\n' >&7
  exec 7>&-
  ( while sleep 1; do kill -USR2 "$me" 2>/dev/null || exit 0; done ) &
  local ticker=$!
  leader_reaped=0 st=0
  local how=''
  while ! reap_leader; do
    if [[ -f stop ]]; then how=stopped; break; fi
    usr1=0
    local deadline
    deadline=$(record deadline) || deadline=0
    if (( EPOCHSECONDS >= deadline )); then how=timed_out; break; fi
  done
  [[ -n $how ]] || how=exited
  local confirmed=1
  if [[ $how != exited ]] || ! group_gone; then
    end_group || confirmed=0
  fi
  local code='-' signal='-'
  if (( st > 128 )); then
    signal=$(kill -l $(( st - 128 )) 2>/dev/null) || signal=$(( st - 128 ))
  elif [[ $how == exited ]]; then
    code=$st
  fi
  drain "$tag_out" "$tag_err"
  kill "$ticker" 2>/dev/null
  printf '%s %s %s %s %s\n' "$how" "$code" "$signal" "$confirmed" "$EPOCHSECONDS" > exit.tmp
  mv -f exit.tmp exit
}

# reap_leader: wait for the command once; 0 when it was reaped, 1 when a tick or a stop request came first.
reap_leader() {
  (( leader_reaped )) && return 0
  ticked=0 usr1=0
  wait "$cpid"
  local status=$?
  (( ticked || usr1 )) && return 1
  st=$status
  leader_reaped=1
  return 0
}

group_gone() {
  (( leader_reaped )) || return 1
  ! kill -0 -- "-$cpid" 2>/dev/null
}

# end_group: TERM the command's group, KILL whatever is left 10 seconds later, and say whether it is empty.
end_group() {
  local signal start
  for signal in TERM KILL; do
    kill "-$signal" -- "-$cpid" 2>/dev/null
    start=$EPOCHSECONDS
    while (( EPOCHSECONDS - start < 10 )); do
      reap_leader || continue
      group_gone && return 0
      sleep 0.1
    done
  done
  group_gone
}

drain() {
  local pid start=$EPOCHSECONDS
  for pid in "$@"; do
    while kill -0 "$pid" 2>/dev/null && (( EPOCHSECONDS - start < 10 )); do
      ticked=0
      wait "$pid" 2>/dev/null
      (( ticked )) || break
    done
    kill "$pid" 2>/dev/null
  done
}

# tagger STREAM: append each line of a stream to `output`, marked with its stream, in records of at most 2000 bytes.
tagger() {
  trap - USR1 USR2
  local stream=$1 line
  exec 3>> output
  while IFS= read -r line || [[ -n $line ]]; do
    while (( ${#line} > 2000 )); do
      printf '%s+ %s\n' "$stream" "${line:0:2000}" >&3
      line=${line:2000}
    done
    printf '%s. %s\n' "$stream" "$line" >&3
  done
}

# reader: stream `output` from the offset, then the `exit` record, or say what is left when the keeper is gone.
reader() {
  [[ -d $folder ]] || { frame MISSING; exit 0; }
  local rpid rstart
  if [[ -f $folder/reader.pid ]] && read -r rpid rstart < "$folder/reader.pid" && [[ $rpid != "$$" ]]; then
    alive "$rpid" "$rstart" && kill -TERM "$rpid" 2>/dev/null
  fi
  printf '%s %s\n' "$$" "$(starttime "$$")" > "$folder/reader.pid"
  read_started
  if [[ -z $kpid ]]; then
    frame NOKEEPER
    rm -rf -- "$folder"
    exit 0
  fi
  while [[ -z $gpid ]] && alive "$kpid" "$kstart"; do
    sleep 0.05
    read_started
  done
  [[ -n $gpid ]] && frame "STARTED $kpid $kstart $gpid $gstart $(record boot)"
  local size checked=$EPOCHSECONDS
  while :; do
    send_output
    if [[ -f $folder/exit ]]; then
      send_output
      frame "EXIT $(< "$folder/exit")"
      exit 0
    fi
    if (( EPOCHSECONDS != checked )) || [[ -z $gpid ]]; then
      checked=$EPOCHSECONDS
      if ! alive "$kpid" "$kstart"; then
        [[ -f $folder/exit ]] && continue
        send_output
        local ran=0 group=0 boot=same
        [[ -f $folder/ran ]] && ran=1
        group_alive && group=1
        [[ $(record boot) == "$(bootid)" ]] || boot=changed
        frame "GONE $ran $group $boot"
        exit 0
      fi
    fi
    sleep 0.2
  done
}

send_output() {
  [[ -f $folder/output ]] || return 0
  local size
  size=$(wc -c < "$folder/output")
  size=$(( size + 0 ))
  if (( size > offset )); then
    local count=$(( size - offset ))
    frame "D $count"
    tail -c "+$(( offset + 1 ))" "$folder/output" | head -c "$count"
    offset=$size
  fi
}

starter() {
  check_dir
  (umask 077 && mkdir -- "$folder") || fail "the job folder $folder could not be created"
  local length
  IFS= read -r length || exit 0
  [[ $length =~ ^[0-9]+$ ]] || exit 0
  head -c "$length" > "$folder/script.part"
  local got
  got=$(wc -c < "$folder/script.part")
  (( got == length )) || exit 0
  mv -f -- "$folder/script.part" "$folder/script.sh"
  local start=$EPOCHSECONDS
  printf 'start=%s\ndeadline=%s\nboot=%s\n' "$start" "$(( start + timeout ))" "$(bootid)" > "$folder/job.tmp"
  mv -f -- "$folder/job.tmp" "$folder/job"
  # Job control in a subshell gives the keeper a process group of its own and leaves this shell, the reader,
  # where it was, so ending the channel ends the reader.
  ( set -m; keeper "$@" < /dev/null > /dev/null 2>&1 & )
  local waited=0
  while (( waited < 200 )) && ! grep -q '^keeper ' "$folder/started" 2>/dev/null; do
    sleep 0.05
    waited=$(( waited + 1 ))
  done
  reader
}

stopper() {
  [[ -d $folder ]] || { frame MISSING; frame 'STOP missing 0'; exit 0; }
  read_started
  printf '%s\n' "$reason" > "$folder/stop.tmp"
  mv -f -- "$folder/stop.tmp" "$folder/stop"
  local start
  if alive "$kpid" "$kstart"; then
    kill -USR1 "$kpid" 2>/dev/null
    start=$EPOCHSECONDS
    while (( EPOCHSECONDS - start < 15 )); do
      if [[ -f $folder/exit ]]; then
        local record
        record=$(< "$folder/exit")
        frame "EXIT $record"
        set -- $record
        frame "STOP keeper $4"
        exit 0
      fi
      sleep 0.2
    done
    frame 'STOP timeout 0'
    exit 0
  fi
  if [[ -f $folder/exit ]]; then
    local record
    record=$(< "$folder/exit")
    frame "EXIT $record"
    set -- $record
    frame "STOP keeper $4"
    exit 0
  fi
  if ! group_alive; then
    frame 'STOP none 1'
    exit 0
  fi
  local signal
  for signal in TERM KILL; do
    kill "-$signal" -- "-$gpid" 2>/dev/null
    start=$EPOCHSECONDS
    while (( EPOCHSECONDS - start < 10 )); do
      group_alive || { frame 'STOP group 1'; exit 0; }
      sleep 0.2
    done
  done
  frame 'STOP group 0'
}

cleaner() {
  [[ -d $folder ]] || { frame MISSING; exit 0; }
  read_started
  local tries=0
  while alive "$kpid" "$kstart" && [[ -f $folder/exit ]] && (( tries < 40 )); do
    sleep 0.05
    tries=$(( tries + 1 ))
  done
  if alive "$kpid" "$kstart" || group_alive; then
    frame BUSY
    exit 0
  fi
  rm -rf -- "$folder"
  frame CLEANED
}

status() {
  read_started
  local keeper=0 group=0 done=0
  alive "$kpid" "$kstart" && keeper=1
  group_alive && group=1
  [[ -f $folder/exit ]] && done=1
  frame "STATUS $keeper $group $done"
}

frame HELLO
resolve_dir
case $mode in
  start) starter "$@" ;;
  read) reader ;;
  stop) stopper ;;
  clean) cleaner ;;
  status) status ;;
  probe)
    frame "PROBE ${SHELL:-/bin/sh}"
    check_dir
    frame "QUOTE $(printf '%s' "$probe" | od -An -tx1 | tr -d ' \n')"
    ;;
  *) fail "unknown mode $mode" ;;
esac
