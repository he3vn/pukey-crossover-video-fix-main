#!/usr/bin/env bash
set -euo pipefail

ACTION="$1"
shift || true

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
cd "$ROOT"

find_python3() {
  local py
  py="$(command -v python3 2>/dev/null || true)"
  if [ -n "$py" ] && { [ "$py" != "/usr/bin/python3" ] || xcode-select -p >/dev/null 2>&1; }; then
    echo "$py"
    return 0
  fi

  for candidate in \
    /opt/homebrew/bin/python3 \
    /usr/local/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/*/bin/python3; do
    if [ -x "$candidate" ]; then
      echo "$candidate"
      return 0
    fi
  done

  return 1
}

if ! PY="$(find_python3)"; then
  echo "Python 3 is needed to run this tool."
  echo "If macOS pops up 'Command Line Developer Tools', click Install, then run this again."
  python3 --version >/dev/null 2>&1 || true
  read -r -p "Press Return to close..."
  exit 1
fi

PYTHONDONTWRITEBYTECODE=1 "$PY" "$HERE/manage_fix.py" "$ACTION" --pause "$@"
