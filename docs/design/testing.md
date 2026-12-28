# Testing Architecture & Policy

This document is the single reference for TowaFlow's test authoring rules, classification model, execution contracts, and architectural invariants, shared by local scripts (`tools/test.sh`, `tools/check.sh`, `tools/coverage.sh`) and CI (`.github/workflows/ci.yml`).

## Authoring Principles

- **Test observable behavior, not internals**: Prefer feature scenarios through HTTP APIs, CLI entry points, or real browser journeys over coupling assertions to private helpers, call sequences, CSS class names, or incidental DOM nesting. Keep unit tests selective for isolated logic with meaningful edge cases.
- **Prefer real SQLite & services over mocks**: Use real SQLite fixtures and live daemons/browsers rather than stubbing application layers or fulfilling backend API routes with hardcoded JSON. Limit test doubles to external boundaries (OS/process probes, `globalThis.fetch` in `tests/js/`, fake agents in `tests/support/agents.py` / `fake_acp.py`, and targeted fault injection).
- **Clock control**: Obtain UTC time in production code via `towaflow.infra.clock` (`utc_now` / `now_utc`) and override it in tests with `towaflow.infra.clock.override_clock` (or explicit `clock=` injection) rather than monkey-patching `datetime`.
- **Frontend locator priority** (enforced by `tests/unit/test_frontend_selector_policy.py`):
  1. Accessible roles and labels (`get_by_role`, `get_by_label`).
  2. Stable `data-testid` attributes for copy-sensitive actions, structural regions, and field errors (`data-testid="field-error"`).
  3. Shared workflows in `tests/support/screens.py`.
  Avoid CSS class selectors, CSS ID selectors (`#...`), DOM element identity checks, and `localStorage` key injection. `BrowserCase` fails on uncaught page errors, console errors, and unexpected dialogs.
- **`unittest.TestCase` vs. native `pytest`**: Keep `unittest.TestCase` and the shared harness base classes (`BackendCase`, `BrowserCase`, `CliCase`, `EndToEnd`) for stateful scenarios and daemon/browser lifecycles. Stateless tabular unit tests under `tests/unit/` may use plain `pytest` functions with `@pytest.mark.parametrize`.
- **Static typing**: `mypy` checks `tests/support/`, `tests/conftest.py`, `tests/docs/`, and `tests/e2e/` alongside `src/towaflow/`.

## System Boundaries

- **Verification orchestration (`tools/test.sh`, `tools/check.sh`, `tools/coverage.sh`, CI)**: Parses profile/layer/domain/shard flags, verifies required runtime capabilities up front, invokes native runtimes (`pytest`, `node --test`), and returns canonical exit codes. Static checks (`ruff`, `mypy`, `check_docs.py`, `check_dead_code.py`, `check_css.py`, OpenAPI/TS/schema drift checks, `tsc`) belong strictly to `tools/check.sh`; coverage runs separately via `tools/coverage.sh` (diagnostic only, no CI gate).
- **Test catalog & selection (`pyproject.toml`, `tests/conftest.py`, `tests/support/sharding.py`)**: Enforces `--strict-markers`, auto-applies directory default `Layer`/`Tier`/`Capability` markers, validates mandatory `Domain` classification, and computes deterministic `--shard` slices.
- **SUT harness (`tests/support/`)**: Isolates tests from daemon internals via environment bootstrappers (`env/`), API/CLI/SSE/fake-agent drivers (`drivers/`), contract oracles (`oracles/`), condition-based waiters (`waiters/`), and Playwright screen abstractions (`screens.py`).
- **Observability (`.test-results/<run-id>/`)**: Persists `summary.json`, `junit-python.xml`, `junit-js.xml`, `durations.txt`, and redacted failure-only diagnostic bundles (`failures/`).

## 4-Axis Classification

Every Python test carries flat boolean pytest markers across four orthogonal axes (JavaScript tests in `tests/js/*.test.mjs` run natively via `node --test` as `Layer=js`, `Tier=quick`, `Capability=requires_node`):

| Axis | Cardinality | Markers |
| --- | --- | --- |
| **Layer** | Exactly 1 | `layer_unit`, `layer_backend`, `layer_frontend`, `layer_e2e`, `layer_docs` (plus CLI `--layer js`) |
| **Tier** | Exactly 1 | `quick`, `fast`, `deep` |
| **Domain** | 1 or more | `domain_work`, `domain_conversation`, `domain_workspace`, `domain_catalog`, `domain_agent_acl`, `domain_platform`, `domain_architecture` |
| **Capability** | 0 or more | `requires_node`, `requires_chromium`, `requires_subprocess`, `requires_network_loopback` |

Plus the operational isolation marker `daemon_setup` for daemon lifecycle setup tests (`test_cli_setup.py`).

Directory defaults applied by `tests/conftest.py`:
- `tests/unit/` → `layer_unit`, `fast` (pure in-memory tests may override to `@pytest.mark.quick`)
- `tests/docs/` → `layer_docs`, `quick`
- `tests/scenarios/backend/` → `layer_backend`, `fast` (heavy scenarios override to `deep` / `@deep`)
- `tests/scenarios/frontend/` → `layer_frontend`, `deep`, `requires_chromium`, `requires_subprocess`
- `tests/e2e/` → `layer_e2e`, `deep`, `requires_subprocess`

Collection fails immediately (`pytest.UsageError`) if any Python test has missing or conflicting `Layer`/`Tier` markers or lacks a registered `domain_*` marker (`domain_unclassified_count == 0`).

## Execution Profiles, Sharding & Exit Codes

| Profile | Pytest `-m` | JS tests | Typical use |
| --- | --- | --- | --- |
| `quick` | `quick` | Included | Tight local edit loop |
| `fast` (default) | `quick or fast` | Included | Pre-commit and primary CI matrix |
| `deep` | `quick or fast or deep` | Included | Pre-push and full CI suite |

- **`--plan`**: Resolves collection, filters, shard slice, and capability checks without executing tests or touching `.test-results/`.
- **Deterministic sharding (`--shard <index>/<total>`)**: Groups Python tests by module/file scope and assigns them via `sha256(scope_key) % total` with deterministic rebalancing so `1/N..N/N` forms an exact partition with non-empty shards whenever `len(scopes) >= N`.
- **Parallelism & timeouts**: Python uses `pytest-xdist` (`-n auto --dist loadscope` for unit/backend; bounded `TOWAFLOW_BROWSER_JOBS` for frontend). Per-test timeouts default to `60s` (`quick`/`fast`) and `180s` (`deep`), overridable via `TOWAFLOW_TEST_TIMEOUT`. Failed tests are never silently auto-retried.
- **Process-group cleanup**: Subprocess fixtures launch children with `start_new_session=True` and reap the entire process group (`SIGTERM` → `SIGKILL`) on teardown or abort.
- **Canonical exit codes**: `0` (pass), `1` (failed, timed out, or unpermitted `blocked` capability), `2` (invalid CLI flags), `5` (zero selected tests).

## Failure-Only Redacted Diagnostics

- Passing and skipped tests never persist failure logs or Playwright traces.
- Browser tracing runs with `screenshots=False, snapshots=True` (retain on failure only)—raster screenshots are never persisted because rendered secrets cannot be redacted.
- All failure artifacts (`summary.json`, `durations.txt`, `daemon.log`, `console.log`, `failure.txt`, and allowlisted UTF-8 entries inside `browser-trace.zip`) are scrubbed via `towaflow.infra.redaction` plus runtime daemon token and session cookie values.

## Automated Architectural Invariants (`domain_architecture`)

- **Package & bounded-context boundaries** (`tests/unit/test_architecture_boundaries.py`): Detects import cycles, layer violations, `mcp_server` leakage, catalog/execution/conversation decoupling regressions, and framework imports in `infra`.
- **Frontend structural invariants** (`tests/unit/test_web_frontend_invariants.py`): Verifies ES module boundaries, cycle freedom, and OpenAPI JSDoc types via a pure-Python JS structural inspector (`tests/support/oracles/js_inspector.py`).
- **Contract & doc drift**: OpenAPI, TypeScript types, SQLite schema docs, CSS tokens, and Markdown links/anchors/English-only checks run in `tools/check.sh`.

## Related Documents

- [Contributing](../../CONTRIBUTING.md)
- [Architecture & Domain Model](architecture.md)
