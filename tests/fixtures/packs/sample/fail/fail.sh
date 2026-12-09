set -euo pipefail

echo "about to fail"
echo "E: something broke" >&2
exit 3
