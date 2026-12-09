#!/usr/bin/env bash
# Make the separate run_as user the integration tests use for a self target, once per machine, with sudo.
# It gets a home folder, a locked password and a sudo rule letting the current user run any command as it,
# exactly as the setup steps for a self target describe.
set -euo pipefail

user="${SHELL_GATE_TEST_RUN_AS:-shellgate-test}"
me="$(id -un)"

case "$(uname -s)" in
  Linux)
    if ! id "$user" >/dev/null 2>&1; then
      sudo useradd --create-home --shell /bin/bash "$user"
    fi
    ;;
  Darwin)
    if ! id "$user" >/dev/null 2>&1; then
      uid=$(( $(dscl . -list /Users UniqueID | awk '{print $2}' | sort -n | tail -1) + 1 ))
      sudo dscl . -create "/Users/$user"
      sudo dscl . -create "/Users/$user" UserShell /bin/bash
      sudo dscl . -create "/Users/$user" UniqueID "$uid"
      sudo dscl . -create "/Users/$user" PrimaryGroupID 20
      sudo dscl . -create "/Users/$user" NFSHomeDirectory "/Users/$user"
      sudo dscl . -create "/Users/$user" Password '*'
      sudo dscl . -create "/Users/$user" IsHidden 1
      sudo createhomedir -c -u "$user" >/dev/null
    fi
    ;;
  *)
    echo "only Linux and macOS are supported" >&2
    exit 1
    ;;
esac

rule="/etc/sudoers.d/shell-gate-test"
echo "$me ALL=($user) NOPASSWD: ALL" | sudo tee "$rule" >/dev/null
sudo chmod 440 "$rule"
sudo -n -u "$user" true
echo "ready: $me may run any command as $user"
