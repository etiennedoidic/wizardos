#!/bin/sh
# Run the WizardOS UI demo locally. No dependencies beyond Python 3.12+.
# Usage: dev/demo.sh        (PORT=9000 dev/demo.sh to change the port)
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)

if ! command -v python3 >/dev/null 2>&1; then
  echo "demo.sh: python3 not found. Install Python 3.12 or newer." >&2
  exit 1
fi
if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)'; then
  echo "demo.sh: need python3 >= 3.12, found $(python3 --version 2>&1)." >&2
  exit 1
fi

PORT=${PORT:-8733}
case "$PORT" in
  *[!0-9]*) echo "demo.sh: PORT must be a number." >&2; exit 1 ;;
esac

[ -n "${WOS_DATA:-}" ] || WOS_DATA="${TMPDIR:-/tmp}/wos-demo-data"
mkdir -p "$WOS_DATA"
export WOS_PORT="$PORT" WOS_DATA

echo "WizardOS demo"
echo "  repo:  $ROOT"
echo "  data:  $WOS_DATA"
echo "  shell: http://127.0.0.1:$PORT/shell/"
echo "  intake: http://127.0.0.1:$PORT/apps/pensieve/ui/intake.html"
echo "  Ctrl-C to stop."

cd "$ROOT"
if [ -f core/server.py ]; then
  exec python3 core/server.py
else
  echo "  (core/server.py not found: serving files only, no /api)"
  exec python3 -m http.server "$PORT" --bind 127.0.0.1 --directory "$ROOT"
fi
