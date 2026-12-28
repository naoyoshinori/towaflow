# Contributing to TowaFlow

Thank you for your interest in contributing to TowaFlow.
For architecture and design specifications, see the [Developer Guide](docs/README.md#developer-guide).

## Development setup

### Prerequisites

- **Python 3.12+** (CI tests Python 3.12 and 3.13)
- **Node.js 22+** (CI uses Node 26 via `.node-version`) for JS unit tests and frontend type checking
- **Linux + Chromium (Playwright)** for E2E process-group tests, browser scenarios, and screenshots
- **Docker with Docker Compose v2** *(optional)* for live Docker E2E tests (`tests/e2e/test_docker_compose_acp.py`) and Container Profile development

### Installing dependencies

Install the hash-pinned external dependencies first, then install `towaflow-runtime`, `towaflow-runner`, and `towaflow` (either from sibling checkouts or from PyPI / GitHub Release wheels):

```bash
git clone https://github.com/naoyoshinori/towaflow
git clone https://github.com/naoyoshinori/towaflow-runtime
git clone https://github.com/naoyoshinori/towaflow-runner
cd towaflow
python3 -m pip install --require-hashes -r requirements.txt -r requirements-dev.txt
python3 -m pip install --no-deps -e ../towaflow-runtime -e ../towaflow-runner
python3 -m pip install --no-deps -e .
```

For browser tests or screenshots, install Chromium via Playwright:

```bash
python3 -m playwright install chromium
```

For live Docker E2E tests (`tests/e2e/test_docker_compose_acp.py`), keep the sibling checkouts alongside `towaflow` or set `TOWAFLOW_E2E_WHEEL_DIR` to a directory containing `towaflow_runtime-*.whl` and `towaflow_runner-*.whl`.

## Repository layout

| Path | Responsibility |
| --- | --- |
| `src/towaflow/` | Domain services, daemon lifecycle, CLI, runtime orchestration |
| `src/towaflow/api/` | FastAPI routers, Pydantic schemas, auth/middleware, OpenAPI, static UI mount |
| `src/towaflow/agents/` | Adapter contract (`contract.py`), factory, ACP and Command adapters |
| `src/towaflow/database/` | SQLite / SQLAlchemy engine, schema (`tables.py`), transactions, hooks |
| `src/towaflow/web/` | Built-in Web UI (HTML, CSS, vanilla ES modules, vendored libraries) |
| `tests/` | Backend/frontend scenarios, E2E, unit, JS (`node --test`), and doc tests |
| `tools/` | Test runner, static checks, OpenAPI/TS/schema generators, doc/CSS checkers, screenshots |
| `docs/` | User guide, design specs (`design/`), generated references (`generated/`) |

## Running checks and tests

Run all static checks (`ruff`, `mypy`, `check_docs`, `check_dead_code`, `check_css`, OpenAPI/TS/schema drift checks, `tsc`):

```bash
bash tools/check.sh          # static checks only (add --strict to require tsc)
bash tools/check.sh --fast   # static checks + default fast test suite
```

Run tests via `tools/test.sh` (see [Testing Architecture](docs/design/testing.md) for layers, profiles, and authoring rules):

```bash
bash tools/test.sh                        # default fast profile (Python quick+fast + JS)
bash tools/test.sh --profile quick        # tight local edit loop
bash tools/test.sh --profile deep         # full suite (CLI, daemon, browser, E2E)
bash tools/test.sh --plan --profile deep  # dry-run Test Plan and capability check
bash tools/test.sh -- tests/scenarios/backend/test_tasks.py
bash tools/test.sh --deep browser         # targeted deep group (cli|daemon|browser|e2e|network|events)
```

Measure local line/branch coverage:

```bash
bash tools/coverage.sh        # add --html for htmlcov/
```

## Regenerating artifacts & screenshots

When API routes, Pydantic schemas, or database tables change, regenerate the checked-in references:

```bash
PYTHONPATH=src python3 tools/export_openapi.py
PYTHONPATH=src python3 tools/export_api_docs.py
python3 tools/generate_ts_types.py
PYTHONPATH=src python3 tools/export_schema.py
```

When Web UI visuals change, capture deterministic screenshots against a disposable demo-seeded daemon (never touches your real `$TOWAFLOW_HOME`):

```bash
PYTHONPATH=src python3 tools/screenshots.py --review          # write desktop + mobile review shots to $TMPDIR
PYTHONPATH=src python3 tools/screenshots.py --review --mobile # mobile (390x844) review shots only
PYTHONPATH=src python3 tools/screenshots.py                   # update docs/img/ screenshots
```

## Submitting changes

- Keep commits and pull requests focused on a single concern.
- Run `bash tools/check.sh --fast` (and the relevant `--deep <group>` when touching UI, CLI, daemon, or E2E paths) before opening a PR.
- Update affected tests and generated references in the same commit.
