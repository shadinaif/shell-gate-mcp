set -euo pipefail

env | LC_ALL=C sort
printf 'pwd=%s\n' "$PWD"
if tty >/dev/null 2>&1; then echo "tty=yes"; else echo "tty=no"; fi
