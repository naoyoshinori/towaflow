#!/usr/bin/env bash
# Unified test orchestrator for TowaFlow.
# Specification: docs/design/testing.md
#
# Usage:
#   bash tools/test.sh [options] [-- <extra-pytest-args>]
#
# Options:
#   --profile quick|fast|deep   Select execution profile (default: fast)
#   --layer <name>[,<name>...]  Restrict to layers: unit, backend, frontend, e2e, docs, js
#   --domain <name>[,<name>...] Restrict to domains: work, conversation, workspace, catalog,
#                               agent_acl, platform, architecture
#   --shard <index>/<total>     Deterministic 1-based shard split (e.g. 1/3)
#   --plan                      Resolve and print the Test Plan without executing tests
#   --without-e2e               Exclude layer_e2e explicitly
#   --allow-blocked             Permit missing optional capabilities (e.g. Chromium) locally
#   --strict                    Fail on any blocked test (default in CI)
#   --deep [group]              Shorthand for --profile deep (groups: cli, daemon,
#                               browser, e2e, network, events)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-python3}"
cd "$ROOT"

usage() {
  cat >&2 <<'EOF'
Usage: bash tools/test.sh [options] [-- <extra-pytest-args>]

Options:
  --profile quick|fast|deep   Select execution profile (default: fast)
  --layer <name>[,<name>...]  Restrict to layers (unit, backend, frontend, e2e, docs, js)
  --domain <name>[,<name>...] Restrict to domains (work, conversation, workspace, catalog, agent_acl, platform, architecture)
  --shard <index>/<total>     Deterministic 1-based shard split (e.g. 1/3)
  --plan                      Resolve and print the Test Plan without executing tests
  --without-e2e               Exclude layer_e2e explicitly
  --allow-blocked             Permit missing optional capabilities (e.g. Chromium) locally
  --strict                    Fail on any blocked test
  --deep [group]              Shorthand for --profile deep (cli|daemon|browser|e2e|network|events)
  -h, --help                  Show this help message
EOF
}

PROFILE="fast"
PROFILE_EXPLICIT=0
LAYERS_CSV=""
DOMAINS_CSV=""
SHARD=""
PLAN_ONLY=0
WITHOUT_E2E=0
ALLOW_BLOCKED=0
STRICT=0
DEEP_GROUP=""
EXTRA_PYTEST_ARGS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --profile)
      [[ $# -ge 2 ]] || { echo "ERROR: --profile requires a value." >&2; usage; exit 2; }
      case "$2" in
        quick|fast|deep) PROFILE="$2"; PROFILE_EXPLICIT=1 ;;
        *) echo "ERROR: invalid profile '$2' (expected quick, fast, or deep)." >&2; usage; exit 2 ;;
      esac
      shift 2
      ;;
    --layer)
      [[ $# -ge 2 ]] || { echo "ERROR: --layer requires a value." >&2; usage; exit 2; }
      LAYERS_CSV="${LAYERS_CSV:+$LAYERS_CSV,}$2"
      shift 2
      ;;
    --domain)
      [[ $# -ge 2 ]] || { echo "ERROR: --domain requires a value." >&2; usage; exit 2; }
      DOMAINS_CSV="${DOMAINS_CSV:+$DOMAINS_CSV,}$2"
      shift 2
      ;;
    --shard)
      [[ $# -ge 2 ]] || { echo "ERROR: --shard requires a value." >&2; usage; exit 2; }
      SHARD="$2"
      shift 2
      ;;
    --plan)
      PLAN_ONLY=1
      shift
      ;;
    --without-e2e)
      WITHOUT_E2E=1
      shift
      ;;
    --allow-blocked)
      ALLOW_BLOCKED=1
      shift
      ;;
    --strict)
      STRICT=1
      shift
      ;;
    --deep)
      if [[ "$PROFILE_EXPLICIT" == 1 && "$PROFILE" != "deep" ]]; then
        echo "ERROR: cannot combine --profile $PROFILE with --deep." >&2
        exit 2
      fi
      PROFILE="deep"
      PROFILE_EXPLICIT=1
      if [[ $# -ge 2 ]]; then
        case "$2" in
          cli|daemon|browser|e2e|network|events)
            if [[ -n "$DEEP_GROUP" ]]; then
              echo "ERROR: specify at most one --deep group." >&2
              exit 2
            fi
            DEEP_GROUP="$2"
            shift 2
            continue
            ;;
        esac
      fi
      shift
      ;;
    --)
      shift
      EXTRA_PYTEST_ARGS+=("$@")
      break
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: unknown argument '$1'." >&2
      usage
      exit 2
      ;;
  esac
done

if [[ "$STRICT" == 1 && "$ALLOW_BLOCKED" == 1 ]]; then
  echo "ERROR: --strict and --allow-blocked cannot be combined." >&2
  exit 2
fi

# Resolve --deep <group> shorthand into layers/targets/markers
EXTRA_MARKER_CLAUSES=()
TARGET_PATHS=()
if [[ -n "$DEEP_GROUP" ]]; then
  case "$DEEP_GROUP" in
    cli)
      LAYERS_CSV="backend"
      TARGET_PATHS+=("tests/scenarios/backend/test_cli.py")
      ;;
    daemon)
      LAYERS_CSV="backend"
      EXTRA_MARKER_CLAUSES+=("daemon_setup")
      ;;
    browser)
      LAYERS_CSV="frontend"
      ;;
    e2e)
      LAYERS_CSV="e2e"
      ;;
    network)
      LAYERS_CSV="backend"
      EXTRA_MARKER_CLAUSES+=("deep")
      TARGET_PATHS+=("tests/scenarios/backend/test_network_requests.py")
      ;;
    events)
      LAYERS_CSV="backend"
      EXTRA_MARKER_CLAUSES+=("deep")
      TARGET_PATHS+=("tests/scenarios/backend/test_change_stream.py")
      ;;
  esac
fi

# Validate and partition layers across Python and JS runtimes
PY_LAYERS=()
RUN_JS=0
if [[ -z "$LAYERS_CSV" ]]; then
  RUN_PYTHON=1
  RUN_JS=1
else
  RUN_PYTHON=0
  IFS=',' read -r -a RAW_LAYERS <<< "$LAYERS_CSV"
  for layer in "${RAW_LAYERS[@]}"; do
    case "$layer" in
      unit|backend|frontend|e2e|docs)
        PY_LAYERS+=("layer_${layer}")
        RUN_PYTHON=1
        ;;
      js)
        RUN_JS=1
        ;;
      *)
        echo "ERROR: invalid layer '$layer' (expected unit, backend, frontend, e2e, docs, or js)." >&2
        exit 2
        ;;
    esac
  done
fi

if [[ "$WITHOUT_E2E" == 1 && "${#PY_LAYERS[@]}" == 1 && "${PY_LAYERS[0]}" == "layer_e2e" && "$RUN_JS" == 0 ]]; then
  echo "ERROR: --without-e2e conflicts with --layer e2e." >&2
  exit 2
fi

# Validate domains
PY_DOMAINS=()
if [[ -n "$DOMAINS_CSV" ]]; then
  IFS=',' read -r -a RAW_DOMAINS <<< "$DOMAINS_CSV"
  for dom in "${RAW_DOMAINS[@]}"; do
    case "$dom" in
      work|conversation|workspace|catalog|agent_acl|platform|architecture)
        PY_DOMAINS+=("domain_${dom}")
        ;;
      *)
        echo "ERROR: invalid domain '$dom'." >&2
        exit 2
        ;;
    esac
  done
fi

# Extract any -m passed after -- so it intersects cleanly instead of overwriting profile -m
FILTERED_EXTRA_ARGS=()
USER_SET_WORKERS=0
i=0
while [[ $i -lt ${#EXTRA_PYTEST_ARGS[@]} ]]; do
  arg="${EXTRA_PYTEST_ARGS[$i]}"
  if [[ "$arg" == "-m" && $((i + 1)) -lt ${#EXTRA_PYTEST_ARGS[@]} ]]; then
    EXTRA_MARKER_CLAUSES+=("${EXTRA_PYTEST_ARGS[$((i + 1))]}")
    i=$((i + 2))
    continue
  elif [[ "$arg" == -m* && "$arg" != "-m" ]]; then
    EXTRA_MARKER_CLAUSES+=("${arg#-m}")
    i=$((i + 1))
    continue
  elif [[ "$arg" == "--junitxml" || "$arg" == --junitxml=* || "$arg" == "--junit-xml" || "$arg" == --junit-xml=* ]]; then
    echo "ERROR: --junitxml cannot be overridden; tools/test.sh manages junit-python.xml under .test-results/<run-id>/." >&2
    exit 2
  elif [[ "$arg" == "-n" || "$arg" == -n* || "$arg" == "--numprocesses" || "$arg" == --numprocesses=* ]]; then
    USER_SET_WORKERS=1
  fi
  FILTERED_EXTRA_ARGS+=("$arg")
  i=$((i + 1))
done

# Build exact pytest -m expression
case "$PROFILE" in
  quick) MARKER_EXPR="(quick)" ;;
  fast)  MARKER_EXPR="(quick or fast)" ;;
  deep)  MARKER_EXPR="(quick or fast or deep)" ;;
esac

if [[ ${#PY_LAYERS[@]} -gt 0 ]]; then
  LAYER_JOINED="$(IFS='|'; echo "${PY_LAYERS[*]}")"
  LAYER_JOINED="${LAYER_JOINED//|/ or }"
  MARKER_EXPR="${MARKER_EXPR} and (${LAYER_JOINED})"
fi

if [[ ${#PY_DOMAINS[@]} -gt 0 ]]; then
  DOMAIN_JOINED="$(IFS='|'; echo "${PY_DOMAINS[*]}")"
  DOMAIN_JOINED="${DOMAIN_JOINED//|/ or }"
  MARKER_EXPR="${MARKER_EXPR} and (${DOMAIN_JOINED})"
fi

if [[ "$WITHOUT_E2E" == 1 ]]; then
  MARKER_EXPR="${MARKER_EXPR} and not layer_e2e"
fi

for clause in "${EXTRA_MARKER_CLAUSES[@]}"; do
  MARKER_EXPR="${MARKER_EXPR} and (${clause})"
done

# Verify pytest is installed when Python tests are part of the plan
if [[ "$RUN_PYTHON" == 1 ]]; then
  if ! "$PYTHON" -m pytest --version >/dev/null 2>&1; then
    echo "ERROR: pytest is not installed for $PYTHON. Install development dependencies with: $PYTHON -m pip install --require-hashes -r requirements-dev.txt" >&2
    exit 1
  fi
fi

# Run-scoped temporary directory
TEST_TMPDIR="$(mktemp -d "${TMPDIR:-/tmp}/towaflow-testrun.XXXXXX")"
export TMPDIR="$TEST_TMPDIR" TEMP="$TEST_TMPDIR" TMP="$TEST_TMPDIR"
RUN_DIR=""
CHILD_PID=""
cleanup_tmpdir() {
  rm -rf "$TEST_TMPDIR"
}
handle_signal() {
  local rc="$1"
  trap - INT TERM
  if [[ -n "$CHILD_PID" ]]; then
    kill -TERM "$CHILD_PID" 2>/dev/null || true
  fi
  exit "$rc"
}
trap cleanup_tmpdir EXIT
trap 'handle_signal 130' INT
trap 'handle_signal 143' TERM

export PYTHONPATH="$ROOT/src:$ROOT${PYTHONPATH:+:$PYTHONPATH}"

# Determine worker strategy
BROWSER_ONLY=0
if [[ ${#PY_LAYERS[@]} == 1 && "${PY_LAYERS[0]}" == "layer_frontend" ]]; then
  BROWSER_ONLY=1
fi

BROWSER_WORKERS="${TOWAFLOW_BROWSER_JOBS:-$("$PYTHON" -c 'import os; print(max(1, (os.cpu_count() or 1) // 2))')}"
if [[ "$BROWSER_ONLY" == 1 ]]; then
  WORKERS="$BROWSER_WORKERS"
  PYTHON_WORKERS="$BROWSER_WORKERS"
else
  WORKERS="auto"
  PYTHON_WORKERS="auto"
fi

# Discover native JS test files (unclassified by domain, so deselected when --domain is set)
JS_TEST_DIR="${TOWAFLOW_JS_TEST_DIR:-$ROOT/tests/js}"
JS_FILES=()
if [[ "$RUN_JS" == 1 && -z "$DOMAINS_CSV" && -d "$JS_TEST_DIR" ]]; then
  while IFS= read -r f; do
    JS_FILES+=("$f")
  done < <(find "$JS_TEST_DIR" -type f -name '*.test.mjs' | sort)
fi

# Build base pytest arguments
PYTEST_COMMON_ARGS=(-m "$MARKER_EXPR")
if [[ -n "$SHARD" ]]; then
  PYTEST_COMMON_ARGS+=(--shard "$SHARD")
fi
if [[ ${#TARGET_PATHS[@]} -gt 0 ]]; then
  PYTEST_COMMON_ARGS+=("${TARGET_PATHS[@]}")
fi
if [[ ${#FILTERED_EXTRA_ARGS[@]} -gt 0 ]]; then
  PYTEST_COMMON_ARGS+=("${FILTERED_EXTRA_ARGS[@]}")
fi

# Collect Python test plan into temporary scratch space (shared by --plan and execution pre-flight)
PLAN_JSON="$TEST_TMPDIR/plan.json"
if [[ "$RUN_PYTHON" == 1 ]]; then
  set +e
  "$PYTHON" -m pytest --collect-only -q --towaflow-plan-json "$PLAN_JSON" "${PYTEST_COMMON_ARGS[@]}" >/dev/null
  PY_COLLECT_RC=$?
  set -e
  if [[ "$PY_COLLECT_RC" != 0 && "$PY_COLLECT_RC" != 5 ]]; then
    "$PYTHON" -m pytest --collect-only -q "${PYTEST_COMMON_ARGS[@]}" || true
    exit "$PY_COLLECT_RC"
  fi
fi

# Dry-run --plan mode: print plan and exit without creating or modifying .test-results/
if [[ "$PLAN_ONLY" == 1 ]]; then
  "$PYTHON" -m tests.support.reporting plan \
    --plan-json "$PLAN_JSON" \
    --profile "$PROFILE" \
    --marker-expr "$MARKER_EXPR" \
    --layers "${LAYERS_CSV:-all}" \
    --domains "${DOMAINS_CSV:-all}" \
    --shard "${SHARD:-none}" \
    --workers "$WORKERS" \
    --run-python "$RUN_PYTHON" \
    --js-count "${#JS_FILES[@]}" \
    --strict "$STRICT"
  exit $?
fi

if [[ "$STRICT" == 1 ]]; then
  export TOWAFLOW_TEST_STRICT=1
fi

# Capture run start timestamp and serialized extra args via Python (no external date dependency)
RUN_TIMING="$("$PYTHON" -c 'import time; from datetime import UTC, datetime; print(datetime.now(UTC).isoformat().replace("+00:00", "Z")); print(f"{time.monotonic():.6f}")')"
STARTED_AT="${RUN_TIMING%%$'\n'*}"
START_MONO="${RUN_TIMING#*$'\n'}"
EXTRA_ARGS_JSON="$("$PYTHON" -c 'import json, sys; print(json.dumps(sys.argv[1:]))' "${EXTRA_PYTEST_ARGS[@]+"${EXTRA_PYTEST_ARGS[@]}"}")"

# Evaluate capabilities and canonical blocked decision
PREFLIGHT_JSON="$TEST_TMPDIR/preflight.json"
"$PYTHON" -m tests.support.reporting preflight \
  --plan-json "$PLAN_JSON" \
  --run-python "$RUN_PYTHON" \
  --js-count "${#JS_FILES[@]}" \
  --strict "$STRICT" \
  --allow-blocked "$ALLOW_BLOCKED" \
  --out-json "$PREFLIGHT_JSON"

PREFLIGHT_EVAL="$("$PYTHON" - "$PREFLIGHT_JSON" <<'PY'
import json, sys
d = json.loads(open(sys.argv[1], encoding="utf-8").read())["decision"]
print(d["action"])
print(d["exit_code"])
print("1" if d["run_python_after_block"] else "0")
print("1" if d["run_js_after_block"] else "0")
print(",".join(d["exclude_python_caps"]))
print(d["message"])
PY
)"
{
  IFS= read -r DECISION_ACTION || true
  IFS= read -r DECISION_EXIT_CODE || true
  IFS= read -r EXEC_PYTHON || true
  IFS= read -r EXEC_JS || true
  IFS= read -r EXCLUDE_PY_CAPS || true
  IFS= read -r DECISION_MESSAGE || true
} <<< "$PREFLIGHT_EVAL"

# Allocate run directory under .test-results/ (execution mode only)
RESULTS_ROOT="${TOWAFLOW_TEST_RESULTS_ROOT:-$ROOT/.test-results}"
RUN_ID="$("$PYTHON" -m tests.support.reporting prepare --results-root "$RESULTS_ROOT" --owner-pid "$$")"
RUN_DIR="$RESULTS_ROOT/$RUN_ID"
export TOWAFLOW_TEST_RESULTS_DIR="$RUN_DIR"

EFFECTIVE_MARKER_EXPR="$MARKER_EXPR"
OVERALL_RC=0
PY_RC="none"
JS_RC="none"

if [[ "$DECISION_ACTION" == "zero_tests" ]]; then
  echo "ERROR: $DECISION_MESSAGE" >&2
  OVERALL_RC="$DECISION_EXIT_CODE"
elif [[ "$DECISION_ACTION" == "fail_blocked" ]]; then
  echo "ERROR: $DECISION_MESSAGE" >&2
  OVERALL_RC="$DECISION_EXIT_CODE"
else
  if [[ -n "$DECISION_MESSAGE" ]]; then
    echo "$DECISION_MESSAGE" >&2
  fi

  if [[ -n "$EXCLUDE_PY_CAPS" ]]; then
    IFS=',' read -r -a EXCL_ARR <<< "$EXCLUDE_PY_CAPS"
    for cap in "${EXCL_ARR[@]}"; do
      EFFECTIVE_MARKER_EXPR="(${EFFECTIVE_MARKER_EXPR}) and not ${cap}"
    done
    PYTEST_COMMON_ARGS[1]="$EFFECTIVE_MARKER_EXPR"
  fi

  if [[ "$EXEC_PYTHON" == 1 ]]; then
    PYTEST_RUN_ARGS=()
    if [[ "$USER_SET_WORKERS" == 0 ]]; then
      PYTEST_RUN_ARGS+=(-n "$WORKERS" --dist loadscope)
    fi
    PYTEST_RUN_ARGS+=(--junitxml="$RUN_DIR/junit-python.xml")
    PYTEST_RUN_ARGS+=("${PYTEST_COMMON_ARGS[@]}")
    set +e
    "$PYTHON" -m pytest "${PYTEST_RUN_ARGS[@]}" &
    CHILD_PID=$!
    wait "$CHILD_PID"
    PY_RC=$?
    CHILD_PID=""
    set -e
    if [[ "$PY_RC" != 0 ]]; then
      OVERALL_RC=$PY_RC
    fi
  fi

  if [[ "$EXEC_JS" == 1 && ${#JS_FILES[@]} -gt 0 ]]; then
    set +e
    node --test \
      --test-reporter=spec --test-reporter-destination=stdout \
      --test-reporter=junit --test-reporter-destination="$RUN_DIR/junit-js.xml" \
      "${JS_FILES[@]}" &
    CHILD_PID=$!
    wait "$CHILD_PID"
    JS_RC=$?
    CHILD_PID=""
    set -e
    if [[ "$JS_RC" != 0 && "$OVERALL_RC" == 0 ]]; then
      OVERALL_RC=$JS_RC
    fi
  fi
fi

DURATION_SEC="$("$PYTHON" -c 'import sys, time; print(f"{max(0.0, time.monotonic() - float(sys.argv[1])):.6f}")' "$START_MONO")"

"$PYTHON" -m tests.support.reporting finalize \
  --results-root "$RESULTS_ROOT" \
  --run-dir "$RUN_DIR" \
  --preflight-json "$PREFLIGHT_JSON" \
  --started-at "$STARTED_AT" \
  --duration-sec "$DURATION_SEC" \
  --exit-code "$OVERALL_RC" \
  --python-exit-code "$PY_RC" \
  --js-exit-code "$JS_RC" \
  --profile "$PROFILE" \
  --layers "${LAYERS_CSV:-all}" \
  --domains "${DOMAINS_CSV:-all}" \
  --without-e2e "$WITHOUT_E2E" \
  --extra-args-json "$EXTRA_ARGS_JSON" \
  --marker-expr "$MARKER_EXPR" \
  --effective-marker-expr "$EFFECTIVE_MARKER_EXPR" \
  --shard "${SHARD:-none}" \
  --python-workers "$PYTHON_WORKERS" \
  --browser-workers "$BROWSER_WORKERS"

exit "$OVERALL_RC"
