# shell-gate wrapper: starter, keeper, reader and stopper of one job, run by bash 5 on the target.
set -u
export LC_ALL=C
SG_PATH=/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/local/sbin:/usr/bin:/usr/sbin:/bin:/sbin:/snap/bin
SG_OS=$(uname -s)
SG_CHUNK=2000

frame() { printf 'SG1 %s\n' "$*"; }
fail() { frame "FAIL $*"; exit 0; }

starttime() {
  local pid=$1 st
  [[ -n $pid ]] || return 1
  if [[ $SG_OS == Linux ]]; then
    { read -r st < "/proc/$pid/stat"; } 2>/dev/null || return 1
    st=${st##*) }
    local -a f
    read -r -a f <<< "$st"
    printf '%s' "${f[19]}"
  else
    st=$(TZ=UTC0 ps -o lstart= -p "$pid" 2>/dev/null) || return 1
    [[ -n $st ]] || return 1
    printf '%s' "${st// /_}"
  fi
}

same_process() {
  local now
  now=$(starttime "$1") || return 1
  [[ -n $now && $now == "$2" ]]
}

bootid() {
  local id
  if [[ $SG_OS == Linux ]]; then
    read -r id < /proc/sys/kernel/random/boot_id
  else
    id=$(sysctl -n kern.bootsessionuuid)
  fi
  printf '%s' "$id"
}

fsize() {
  local n
  if [[ -f $1 ]]; then n=$(wc -c < "$1"); printf '%s' "$((n))"; else printf 0; fi
}

resolve_jobdir() {
  SG_JD=$SG_JOBDIR
  case $SG_JD in
    '~/'*) SG_JD=$HOME/${SG_JD#'~/'} ;;
  esac
}

check_jobdir() {
  resolve_jobdir
  if [[ ! -e $SG_JD && ! -L $SG_JD ]]; then
    if [[ $SG_JOBDIR_DEFAULT == 1 ]]; then
      mkdir -p "$SG_JD" 2>/dev/null && chmod 700 "$SG_JD" || fail "jobdir_create $SG_JD"
    else
      fail "jobdir_missing $SG_JD"
    fi
  fi
  [[ -L $SG_JD ]] && fail "jobdir_link $SG_JD"
  [[ -d $SG_JD ]] || fail "jobdir_not_folder $SG_JD"
  [[ -O $SG_JD ]] || fail "jobdir_owner $SG_JD"
  local mode
  mode=$(ls -ld "$SG_JD")
  [[ ${mode:4:6} == ------ ]] || fail "jobdir_open $SG_JD"
  [[ -w $SG_JD && -x $SG_JD ]] || fail "jobdir_not_writable $SG_JD"
}

read_started() {
  SG_KPID='' SG_KST='' SG_GPID='' SG_GST=''
  [[ -f started ]] || return 0
  local role pid st
  while read -r role pid st; do
    case $role in
      keeper) SG_KPID=$pid SG_KST=$st ;;
      group) SG_GPID=$pid SG_GST=$st ;;
    esac
  done < started
}

send_started() {
  read_started
  [[ -n $SG_KPID ]] && frame "STARTED keeper=$SG_KPID:$SG_KST group=${SG_GPID:-}:${SG_GST:-}"
}

group_alive() {
  [[ -n $SG_GPID ]] && same_process "$SG_GPID" "$SG_GST"
}

gone_report() {
  local ran=0 boot=same rec='' key value
  [[ -f ran ]] && ran=1
  if [[ -f job ]]; then
    for key in $(< job); do
      value=${key#*=}
      [[ $key == boot=* ]] && rec=$value
    done
  fi
  [[ -n $rec && $rec != "$(bootid)" ]] && boot=changed
  local alive=0
  group_alive && alive=1
  frame "GONE ran=$ran boot=$boot group=$alive"
}

tagger() {
  local t=$1 l i n
  while IFS= read -r l || [[ -n $l ]]; do
    n=${#l}
    if (( n <= SG_CHUNK )); then
      printf '%s.%s\n' "$t" "$l"
      continue
    fi
    for (( i = 0; i + SG_CHUNK < n; i += SG_CHUNK )); do
      printf '%s+%s\n' "$t" "${l:i:SG_CHUNK}"
    done
    printf '%s.%s\n' "$t" "${l:i}"
  done
}

group_empty() {
  ! kill -0 -- "-$1" 2>/dev/null
}

end_group() {
  local g=$1 i
  group_empty "$g" && return 0
  kill -TERM -- "-$g" 2>/dev/null
  for (( i = 0; i < 50; i++ )); do group_empty "$g" && return 0; sleep 0.2; done
  kill -KILL -- "-$g" 2>/dev/null
  for (( i = 0; i < 25; i++ )); do group_empty "$g" && return 0; sleep 0.2; done
  return 1
}

write_exit() {
  printf 'code=%s signal=%s how=%s kill_confirmed=%s time=%s\n' "$1" "$2" "$3" "$4" "$EPOCHSECONDS" > exit.tmp
  mv exit.tmp exit
}

keeper() {
  cd "$SG_DIR" || exit 0
  local stopreq=0 how=exited deadline=0 key cpid rc sig code kc i tg1 tg2
  trap 'stopreq=1' USR1
  trap ':' TERM HUP INT
  local me=$BASHPID
  printf 'keeper %s %s\n' "$me" "$(starttime "$me")" >> started
  for key in $(< job); do
    [[ $key == deadline=* ]] && deadline=${key#deadline=}
  done
  if ! mkfifo out.fifo err.fifo go.fifo; then
    write_exit '' '' failed 1
    exit 0
  fi
  local -a argenv=() cmd=()
  for key in $(compgen -e); do
    [[ $key == ARG_* ]] && argenv+=("$key=${!key}")
  done
  if (( SG_LEN > 0 )); then cmd=("$BASH" "$SG_DIR/script.sh"); else cmd=("$@"); fi
  tagger o < out.fifo >> output &
  tg1=$!
  tagger e < err.fifo >> output &
  tg2=$!
  exec 7<>go.fifo
  exec 8<go.fifo
  set -m
  (
    exec 7>&-
    trap - TERM HUP INT USR1
    IFS= read -r -u 8 g || exit 0
    exec 8<&-
    [[ $g == go ]] || exit 0
    : > ran
    cd "$HOME" 2>/dev/null || cd /
    exec /usr/bin/env -i HOME="$HOME" PATH="$SG_PATH" "${argenv[@]}" "${cmd[@]}" \
      < /dev/null > "$SG_DIR/out.fifo" 2> "$SG_DIR/err.fifo"
  ) &
  cpid=$!
  set +m
  exec 8<&-
  printf 'group %s %s\n' "$cpid" "$(starttime "$cpid")" >> started
  printf 'go\n' >&7
  while kill -0 "$cpid" 2>/dev/null; do
    if (( stopreq )); then how=stopped; break; fi
    if (( EPOCHSECONDS >= deadline )); then how=timed_out; break; fi
    if [[ -f ran ]]; then read -r -t 0.25 -u 7 _ 2>/dev/null; else sleep 0.25; fi
  done
  exec 7>&-
  if [[ $how != exited ]]; then
    kill -TERM -- "-$cpid" 2>/dev/null
  fi
  kc=1
  end_group "$cpid" || kc=0
  wait "$cpid"
  rc=$?
  sig=''
  code=$rc
  if (( rc > 128 )); then
    sig=$(kill -l "$((rc - 128))" 2>/dev/null) || sig=''
    [[ -n $sig ]] && code=''
  fi
  for (( i = 0; i < 50; i++ )); do
    kill -0 "$tg1" 2>/dev/null || kill -0 "$tg2" 2>/dev/null || break
    sleep 0.2
  done
  kill "$tg1" "$tg2" 2>/dev/null
  [[ $how == exited && ! -f ran ]] && how=never
  write_exit "$code" "$sig" "$how" "$kc"
}

reader() {
  local off=$SG_OFFSET size n ex
  resolve_jobdir
  [[ -d $SG_JD/$SG_JOB ]] || { frame MISSING; exit 0; }
  cd "$SG_JD/$SG_JOB" || { frame MISSING; exit 0; }
  if [[ -f reader.pid ]]; then
    local opid ost
    read -r opid ost < reader.pid
    if [[ -n ${opid:-} && $opid != "$BASHPID" ]] && same_process "$opid" "${ost:-}"; then
      kill "$opid" 2>/dev/null
    fi
  fi
  local me=$BASHPID
  printf '%s %s\n' "$me" "$(starttime "$me")" > reader.pid
  send_started
  if [[ -z $SG_KPID ]]; then
    if [[ -f exit ]]; then read -r ex < exit; frame "EXIT $ex"; exit 0; fi
    frame NEVER
    exit 0
  fi
  while :; do
    size=$(fsize output)
    if (( size > off )); then
      n=$(( size - off ))
      (( n > 1048576 )) && n=1048576
      frame "D $n"
      tail -c "+$(( off + 1 ))" output | head -c "$n"
      off=$(( off + n ))
      continue
    fi
    if [[ -f exit ]]; then
      size=$(fsize output)
      (( size > off )) && continue
      read -r ex < exit
      frame "EXIT $ex"
      exit 0
    fi
    if ! same_process "$SG_KPID" "$SG_KST"; then
      [[ -f exit ]] && continue
      gone_report
      exit 0
    fi
    sleep 0.25
  done
}

stopper() {
  local ex i c
  resolve_jobdir
  [[ -d $SG_JD/$SG_JOB ]] || { frame MISSING; exit 0; }
  cd "$SG_JD/$SG_JOB" || { frame MISSING; exit 0; }
  printf '%s\n' "$SG_REASON" > stop
  read_started
  if [[ -f exit ]]; then read -r ex < exit; frame "EXIT $ex"; exit 0; fi
  if [[ -z $SG_KPID ]]; then frame NEVER; exit 0; fi
  if same_process "$SG_KPID" "$SG_KST"; then
    kill -USR1 "$SG_KPID" 2>/dev/null
    for (( i = 0; i < 75; i++ )); do
      if [[ -f exit ]]; then read -r ex < exit; frame "EXIT $ex"; exit 0; fi
      [[ -d $SG_JD/$SG_JOB ]] || { frame MISSING; exit 0; }
      sleep 0.2
    done
    frame 'STOP confirmed=0 why=no_exit'
    exit 0
  fi
  if group_alive; then
    c=1
    end_group "$SG_GPID" || c=0
    frame "STOP confirmed=$c why=keeper_gone"
    exit 0
  fi
  [[ -f exit ]] && { read -r ex < exit; frame "EXIT $ex"; exit 0; }
  gone_report
}

cleaner() {
  resolve_jobdir
  local d=$SG_JD/$SG_JOB
  [[ -d $d ]] || { frame CLEANED; exit 0; }
  cd "$d" || exit 0
  read_started
  if [[ ! -f exit ]]; then
    if [[ -n $SG_KPID ]] && same_process "$SG_KPID" "$SG_KST"; then frame 'BUSY keeper'; exit 0; fi
    if group_alive; then frame 'BUSY group'; exit 0; fi
  fi
  cd / && rm -rf -- "$d" && frame CLEANED
}

starter() {
  local i sz now
  check_jobdir
  SG_DIR=$SG_JD/$SG_JOB
  mkdir -m 700 "$SG_DIR" 2>/dev/null || fail "jobfolder_exists $SG_DIR"
  cd "$SG_DIR" || fail "jobfolder_exists $SG_DIR"
  if (( SG_LEN > 0 )); then
    head -c "$SG_LEN" > script.part
    sz=$(fsize script.part)
    (( sz == SG_LEN )) || exit 0
    mv script.part script.sh
  fi
  now=$EPOCHSECONDS
  printf 'start=%s deadline=%s boot=%s\n' "$now" "$(( now + SG_TIMEOUT ))" "$(bootid)" > job
  set -m
  SG_MODE=keeper SG_DIR=$SG_DIR "$BASH" -c "$BASH_EXECUTION_STRING" "$0" "$@" < /dev/null > /dev/null 2>&1 &
  disown
  set +m
  for (( i = 0; i < 200; i++ )); do
    read_started
    [[ -n $SG_GPID || -f exit ]] && break
    sleep 0.05
  done
  SG_OFFSET=0
  reader
}

case $SG_MODE in
  start) starter "$@" ;;
  keeper) keeper "$@" ;;
  read) reader ;;
  stop) stopper ;;
  clean) cleaner ;;
  probe) frame "PROBE bash=$BASH_VERSION value=${SG_PROBE:-}" ;;
  *) fail "mode $SG_MODE" ;;
esac
