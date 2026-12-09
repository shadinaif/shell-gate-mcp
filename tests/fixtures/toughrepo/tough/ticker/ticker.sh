set -euo pipefail

for ((n = 1; n <= ARG_COUNT; n++)); do
  if ((n % 2)); then echo "tick $n"; else echo "tock $n" >&2; fi
  sleep "$ARG_PAUSE"
done
