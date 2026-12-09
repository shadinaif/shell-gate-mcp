set -euo pipefail

echo "to stdout"
echo "to stderr" >&2
exit "$ARG_CODE"
