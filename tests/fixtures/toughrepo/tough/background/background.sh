set -euo pipefail

sleep 300 &
echo "background $!"
echo "to stderr" >&2
echo "last line"
exit 3
