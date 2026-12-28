#!/usr/bin/env bash
# Run the repository static verification checks in one command, and optionally the test suite.
# Default (no flags): ruff check, ruff format --check, docs, OpenAPI/TS/schema checks, and tsc.
#   --fast    Also run the fast test suite (bash tools/test.sh).
#   --deep    Also run the full deep test suite (bash tools/test.sh --deep).
#   --strict  Fail if tsc is not installed locally instead of printing a skip notice.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-python3}"
cd "$ROOT"

usage() {
  echo "Usage: bash tools/check.sh [--fast|--deep] [--strict]" >&2
}

TEST_MODE=""
STRICT=0
for arg in "$@"; do
  case "$arg" in
    --fast)
      if [[ -n "$TEST_MODE" ]]; then
        echo "ERROR: specify at most one of --fast or --deep." >&2
        usage
        exit 2
      fi
      TEST_MODE="fast"
      ;;
    --deep)
      if [[ -n "$TEST_MODE" ]]; then
        echo "ERROR: specify at most one of --fast or --deep." >&2
        usage
        exit 2
      fi
      TEST_MODE="deep"
      ;;
    --strict) STRICT=1 ;;
    -h|--help) usage; exit 0 ;;
    *) usage; exit 2 ;;
  esac
done

export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

echo "==> ruff check"
"$PYTHON" -m ruff check .

echo "==> ruff format --check"
"$PYTHON" -m ruff format --check .

echo "==> mypy"
if "$PYTHON" -m mypy --version >/dev/null 2>&1; then
  "$PYTHON" -m mypy
elif command -v mypy >/dev/null 2>&1; then
  mypy --python-executable "$PYTHON"
elif [[ "$STRICT" == 1 ]]; then
  echo "ERROR: mypy is not installed (--strict requires Python type checking)." >&2
  exit 1
else
  echo "NOTE: mypy not installed; skipping Python type check. Report as unverified."
fi

echo "==> check_docs"
"$PYTHON" tools/check_docs.py

echo "==> check_dead_code"
"$PYTHON" tools/check_dead_code.py

echo "==> check_css"
"$PYTHON" tools/check_css.py

echo "==> export_openapi --check"
"$PYTHON" tools/export_openapi.py --check

echo "==> export_api_docs --check"
"$PYTHON" tools/export_api_docs.py --check

echo "==> generate_ts_types --check"
"$PYTHON" tools/generate_ts_types.py --check

echo "==> export_schema --check"
"$PYTHON" tools/export_schema.py --check

echo "==> tsc --noEmit"
if command -v tsc >/dev/null 2>&1; then
  tsc -p jsconfig.json --noEmit
elif command -v npx >/dev/null 2>&1 && npx --no-install tsc --version >/dev/null 2>&1; then
  npx --no-install tsc -p jsconfig.json --noEmit
elif [[ "$STRICT" == 1 ]]; then
  echo "ERROR: tsc is not installed (--strict requires frontend type checking)." >&2
  exit 1
else
  echo "NOTE: tsc not installed; skipping frontend type check (jsconfig.json). Report as unverified."
fi

if [[ "$TEST_MODE" == "fast" ]]; then
  echo "==> test.sh (fast)"
  PYTHON="$PYTHON" bash tools/test.sh
elif [[ "$TEST_MODE" == "deep" ]]; then
  echo "==> test.sh --deep"
  PYTHON="$PYTHON" bash tools/test.sh --deep
fi

echo "All checks passed."
