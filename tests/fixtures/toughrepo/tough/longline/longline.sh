set -euo pipefail

head -c "$ARG_LENGTH" /dev/zero | tr '\0' 'x'
echo
echo "after"
