#!/usr/bin/env bash
# Build dist/tfdiff: one executable file (a Python zipapp) that runs anywhere
# with Python >= 3.8 and terraform on PATH. No pip packages needed.
#
#   ./build.sh
#   scp dist/tfdiff laptop:~/.local/bin/tfdiff
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

# Run the tests first: never ship a broken build.
(cd "$ROOT" && python3 -m unittest discover -s tests -q)

cp "$ROOT"/lib/cli.py "$ROOT"/lib/plan_view.py "$ROOT"/lib/plan_diff.py "$STAGE/"

mkdir -p "$ROOT/dist"
python3 -m zipapp "$STAGE" \
  --main cli:main \
  --python "/usr/bin/env python3" \
  --compress \
  --output "$ROOT/dist/tfdiff"
chmod 755 "$ROOT/dist/tfdiff"

VERSION="$("$ROOT/dist/tfdiff" version)"
SUM="$(sha256sum "$ROOT/dist/tfdiff" | cut -d' ' -f1)"
echo "$SUM  tfdiff" >"$ROOT/dist/tfdiff.sha256"
echo "built dist/tfdiff ($VERSION, $(du -h "$ROOT/dist/tfdiff" | cut -f1), sha256 ${SUM:0:12}...)"
