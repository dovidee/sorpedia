#!/bin/sh
# Installs the scope guard root-owned under /etc/claude-code/guard and merges its hooks and
# permission rules into /etc/claude-code/managed-settings.json (a timestamped backup is kept).
# Run as: sudo sh .claude/guard/install.sh <home directory of the user who runs Claude Code> [--sandbox]
# --sandbox also turns on the strict Bash sandbox (sandbox-fragment.json). On Linux it needs bubblewrap and socat,
# and a sandboxed command cannot reach servers on the host's localhost.
set -eu
[ "$(id -u)" = 0 ] || { echo "Run with sudo." >&2; exit 1; }
[ $# -ge 1 ] && [ $# -le 2 ] && [ -d "$1" ] || { echo "usage: sudo sh install.sh <user_home> [--sandbox]" >&2; exit 1; }
[ $# = 1 ] || [ "$2" = --sandbox ] || { echo "usage: sudo sh install.sh <user_home> [--sandbox]" >&2; exit 1; }
SRC=$(cd "$(dirname "$0")" && pwd)
DEST=/etc/claude-code/guard
SETTINGS=/etc/claude-code/managed-settings.json
STATE="$1/.local/state/claude-guard"
OWNER=$(stat -c %U "$1")
sudo -u "$OWNER" -H python3 -I "$SRC/tests/test_guard.py" >/dev/null 2>&1 || { echo "Tests fail; not installing. Run: python3 -I $SRC/tests/test_guard.py -v" >&2; exit 1; }
install -d -o root -g root -m 755 "$DEST"
install -o root -g root -m 644 "$SRC/guard.py" "$SRC/policy.json" "$DEST/"
python3 -I "$DEST/guard.py" manifest >/dev/null
chmod 644 "$DEST/manifest.json"
[ ! -f "$SETTINGS" ] || cp -p "$SETTINGS" "$SETTINGS.bak-$(date +%Y%m%d%H%M%S)"
if [ $# = 2 ]; then
  python3 -I "$SRC/merge_settings.py" "$SETTINGS" "$SRC/settings-fragment.json" "$DEST" "$STATE" "$SRC/sandbox-fragment.json" "$SRC"
else
  python3 -I "$SRC/merge_settings.py" "$SETTINGS" "$SRC/settings-fragment.json" "$DEST" "$STATE"
fi
chmod 644 "$SETTINGS"
echo "Installed. Restart Claude Code, then check /hooks, /sandbox and the 'Scope guard active' message."
