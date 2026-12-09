set -euo pipefail

echo "start"
echo "to stderr" >&2
sleep "$ARG_SECONDS"
echo "end"
