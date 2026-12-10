#!/usr/bin/env bash
# Run one Gemini-via-Antigravity (`agy`) image-generation job in this project
# (switchable backend alongside tools/codex_imagegen.sh; Queue setting `image_backend = gemini`).
#
# Usage: tools/agy_imagegen.sh <job-name> <prompt-file> [reference.png ...]
#
# Uses the exact same .codex_jobs/<job>/ contract (prompt.md, log.txt, result.md, exit_code, .done)
# so tools/view_batch.py tracks, validates, pauses on quota/503, and retries identically to Codex.
set -uo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
PY="${AGY_PYTHON:-python}"
if ! command -v "$PY" >/dev/null 2>&1; then
  PY=python3
fi
exec "$PY" -X utf8 "$SCRIPT_DIR/agy_imagegen_helper.py" run "$@"
