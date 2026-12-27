#!/usr/bin/env bash
# Usage: run.sh rehearsal|pilot. Needs the KV213_* variables of ../client213/bridge/README.md
# (KV213_OUT unused), PY, BASELINE_SRC and CANDIDATE_SRC.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
for arm in baseline candidate; do
  src=$BASELINE_SRC
  [ "$arm" = candidate ] && src=$CANDIDATE_SRC
  PYTHONPATH="$src" "$PY" -B "$here/pilot.py" "$1" "$arm"
done
