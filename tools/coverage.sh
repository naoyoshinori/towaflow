#!/usr/bin/env bash
# Measure Python line and branch coverage across unit and fast backend scenario tests.
# Usage: bash tools/coverage.sh [--html]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-python3}"
cd "$ROOT"

usage() {
  echo "Usage: bash tools/coverage.sh [--html]" >&2
}

GENERATE_HTML=0
for arg in "$@"; do
  case "$arg" in
    --html) GENERATE_HTML=1 ;;
    -h|--help) usage; exit 0 ;;
    *) usage; exit 2 ;;
  esac
done

if ! "$PYTHON" -m coverage --version >/dev/null 2>&1; then
  echo "ERROR: coverage is not installed for $PYTHON. Install development dependencies with: $PYTHON -m pip install -e '.[dev]'" >&2
  exit 1
fi

if ! "$PYTHON" -m pytest --version >/dev/null 2>&1; then
  echo "ERROR: pytest is not installed for $PYTHON. Install development dependencies with: $PYTHON -m pip install --require-hashes -r requirements-dev.txt" >&2
  exit 1
fi

TEST_TMPDIR="$(mktemp -d "${TMPDIR:-/tmp}/towaflow-covrun.XXXXXX")"
export TMPDIR="$TEST_TMPDIR" TEMP="$TEST_TMPDIR" TMP="$TEST_TMPDIR"
cleanup_tmpdir() {
  rm -rf "$TEST_TMPDIR"
}
trap cleanup_tmpdir EXIT
trap 'cleanup_tmpdir; exit 130' INT
trap 'cleanup_tmpdir; exit 143' TERM

export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

COVERAGE_MARKER_EXPR="(quick or fast) and (layer_unit or layer_backend)"

echo "==> coverage erase"
"$PYTHON" -m coverage erase

echo "==> coverage run (pytest -m \"$COVERAGE_MARKER_EXPR\")"
"$PYTHON" -m coverage run -m pytest -m "$COVERAGE_MARKER_EXPR"

echo "==> coverage report"
"$PYTHON" -m coverage report

if [[ "$GENERATE_HTML" == 1 ]]; then
  echo "==> coverage html (htmlcov/)"
  "$PYTHON" -m coverage html
fi
