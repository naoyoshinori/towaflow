"""Layer boundaries of src/towaflow, checked from the import statements alone.

Documented in docs/design/architecture.md.
"""

from __future__ import annotations

import ast
import tomllib
import unittest
from pathlib import Path

import pytest

pytestmark = [pytest.mark.domain_architecture, pytest.mark.quick]

ROOT = Path(__file__).resolve().parents[2] / "src"
PACKAGE = "towaflow"
# The only module outside towaflow.api that may use it: the one that composes the application.
MAY_IMPORT_API = {"towaflow.app"}

# MCP stdio bridge isolation: `towaflow.mcp_server` is replaced by `towaflow_runtime.mcp_server`,
# invoked only via `towaflow.cli.mcp`, which must stay decoupled from daemon/service/orchestration/execution internals.
CLI_MCP_MODULE = f"{PACKAGE}.cli.mcp"
FORBIDDEN_CLI_MCP_SUBPACKAGES = {"api", "services", "orchestration", "agents", "database", "config", "execution"}
FORBIDDEN_CLI_MCP_ROOT_MODULES = {
    f"{PACKAGE}.app",
    f"{PACKAGE}.daemon_server",
    f"{PACKAGE}.initialize",
    f"{PACKAGE}.__main__",
}

# Explicit bounded-context isolation sets for Catalog (Knowledge / Presets / Container Profiles) vs Work / Conversation.
CATALOG_SERVICE_MODULES = (
    f"{PACKAGE}.services.knowledge",
    f"{PACKAGE}.services.presets",
    f"{PACKAGE}.services.container_profiles",
)
WORK_AND_CONVERSATION_SERVICE_MODULES = frozenset(
    {
        f"{PACKAGE}.services.tasks",
        f"{PACKAGE}.services.queues",
        f"{PACKAGE}.services.jobs",
        f"{PACKAGE}.services.workflows",
        f"{PACKAGE}.services.job_transitions",
        f"{PACKAGE}.services.job_messages",
        f"{PACKAGE}.services.job_snapshots",
        f"{PACKAGE}.services.job_logs",
        f"{PACKAGE}.services.job_directory",
        f"{PACKAGE}.services.chats",
        f"{PACKAGE}.services.conversations",
        f"{PACKAGE}.services.agent_requests",
        f"{PACKAGE}.services.auto_approval",
    }
)
WORK_AND_CONVERSATION_ORM_SYMBOLS = frozenset(
    {
        "TaskRow",
        "QueueRow",
        "JobRow",
        "WorkflowRow",
        "ChatRow",
        "ConversationRow",
        "TurnRow",
        "MessageRow",
        "AgentRequestRow",
    }
)
JOB_QUEUE_ORCHESTRATION_MODULES = (
    f"{PACKAGE}.orchestration.queue_worker",
    f"{PACKAGE}.orchestration.job_execution",
    f"{PACKAGE}.orchestration.workflow_runtime",
)

# Top-level subpackages that a given subpackage must never import (eager or lazy).
FORBIDDEN_PACKAGE_IMPORTS: dict[str, set[str]] = {
    "infra": {"config", "database", "execution", "services", "orchestration", "agents", "api", "cli"},
    "config": {"database", "execution", "services", "orchestration", "agents", "api", "cli"},
    "database": {"config", "execution", "services", "orchestration", "agents", "api", "cli"},
    "execution": {"config", "services", "orchestration", "agents", "api", "cli"},
    "services": {"agents", "orchestration", "api", "cli"},
    "agents": {"services", "orchestration", "api", "cli"},
    "api": {"database", "agents"},
    "cli": {"api", "services", "orchestration", "agents"},
}

# Third-party persistence and web frameworks that towaflow.infra must never import (eager or lazy).
FORBIDDEN_INFRA_EXTERNAL_IMPORTS: set[str] = {"sqlalchemy", "fastapi", "pydantic"}


def module_name(path: Path) -> str:
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def modules() -> dict[str, Path]:
    return {module_name(path): path for path in (ROOT / PACKAGE).rglob("*.py")}


def package_of(name: str, path: Path) -> str:
    return name if path.name == "__init__.py" else name.rpartition(".")[0]


def top_subpackage(name: str) -> str | None:
    parts = name.split(".")
    return parts[1] if len(parts) >= 2 and parts[0] == PACKAGE else None


def imports(
    name: str,
    path: Path,
    known: set[str],
    *,
    top_level_only: bool,
    include_type_checking: bool = True,
) -> set[str]:
    """The towaflow modules this file imports.

    - ``top_level_only=True`` leaves out imports inside functions and under ``if TYPE_CHECKING``.
    - ``include_type_checking=False`` skips ``if TYPE_CHECKING`` branches entirely while retaining
      runtime eager and function-level lazy imports.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()

    def visit(node: ast.AST, runs_at_load: bool) -> None:
        for child in ast.iter_child_nodes(node):
            is_type_checking = isinstance(child, ast.If) and "TYPE_CHECKING" in ast.unparse(child.test)
            if is_type_checking and not include_type_checking:
                continue
            loaded = runs_at_load and not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            if is_type_checking:
                loaded = False
            if isinstance(child, ast.Import):
                for alias in child.names:
                    add(alias.name, loaded)
            elif isinstance(child, ast.ImportFrom):
                base = child.module or ""
                if child.level:
                    anchor = package_of(name, path).split(".")
                    anchor = anchor[: len(anchor) - (child.level - 1)]
                    base = ".".join([*anchor, *([base] if base else [])])
                for alias in child.names:
                    add(f"{base}.{alias.name}" if f"{base}.{alias.name}" in known else base, loaded)
            else:
                visit(child, loaded)

    def add(target: str, loaded: bool) -> None:
        if target in known and target != name and (loaded or not top_level_only):
            found.add(target)

    visit(tree, True)
    return found


def cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """The groups of modules that import each other, directly or through others (Tarjan's strongly connected parts)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    result: list[list[str]] = []

    def connect(node: str) -> None:
        index[node] = low[node] = len(index)
        stack.append(node)
        on_stack.add(node)
        for other in sorted(graph[node]):
            if other not in index:
                connect(other)
                low[node] = min(low[node], low[other])
            elif other in on_stack:
                low[node] = min(low[node], index[other])
        if low[node] == index[node]:
            group = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                group.append(member)
                if member == node:
                    break
            if len(group) > 1:
                result.append(sorted(group))

    for node in sorted(graph):
        if node not in index:
            connect(node)
    return result


def forbidden_package_violations(
    graph: dict[str, set[str]],
    rules: dict[str, set[str]] = FORBIDDEN_PACKAGE_IMPORTS,
) -> dict[str, list[str]]:
    offenders: dict[str, list[str]] = {}
    for name, targets in sorted(graph.items()):
        src_pkg = top_subpackage(name)
        forbidden = rules.get(src_pkg or "")
        if not forbidden:
            continue
        used = sorted(target for target in targets if top_subpackage(target) in forbidden)
        if used:
            offenders[name] = used
    return offenders


def cli_mcp_violations(graph: dict[str, set[str]]) -> list[str]:
    """Return forbidden outbound targets for ``towaflow.cli.mcp``."""
    return sorted(
        target
        for target in graph.get(CLI_MCP_MODULE, set())
        if top_subpackage(target) in FORBIDDEN_CLI_MCP_SUBPACKAGES or target in FORBIDDEN_CLI_MCP_ROOT_MODULES
    )


ORM_TABLES_MODULE = f"{PACKAGE}.database.tables"
DATABASE_PACKAGE = f"{PACKAGE}.database"


def _root_attr_name(node: ast.AST) -> str | None:
    cur = node
    while isinstance(cur, ast.Attribute):
        cur = cur.value
    return cur.id if isinstance(cur, ast.Name) else None


def _is_orm_tables_module(mod: str) -> bool:
    return mod == ORM_TABLES_MODULE or mod.startswith(f"{ORM_TABLES_MODULE}.")


def catalog_orm_violations_in_source(
    module_name: str,
    source: str,
    *,
    filename: str = "<string>",
) -> list[str]:
    """Detect forbidden Work/Conversation ORM dependencies in a Catalog module.

    Catches:
    - direct or aliased ``from ... import <ForbiddenRow>``
    - wildcard imports from ``towaflow.database.tables``
    - module-level imports of ``towaflow.database.tables`` (``import towaflow.database.tables``
      or ``from towaflow.database import tables``)
    - attribute references to forbidden ORM models via any imported ``database`` / ``tables`` alias
    """
    tree = ast.parse(source, filename=filename)
    pkg = module_name.rsplit(".", 1)[0] if "." in module_name else module_name
    violations: set[str] = set()
    db_or_tables_aliases: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                if _is_orm_tables_module(alias.name):
                    violations.add(alias.name)
                    db_or_tables_aliases.add(bound)
                elif alias.name == DATABASE_PACKAGE or alias.name.startswith(f"{DATABASE_PACKAGE}."):
                    db_or_tables_aliases.add(bound)
        elif isinstance(node, ast.ImportFrom):
            base = _resolve_relative_import(pkg, node.module, node.level)
            for alias in node.names:
                if alias.name == "*":
                    if base and _is_orm_tables_module(base):
                        violations.add(f"{base}.*")
                    continue
                if alias.name in WORK_AND_CONVERSATION_ORM_SYMBOLS:
                    violations.add(alias.name)
                if base:
                    full = f"{base}.{alias.name}"
                    if full == ORM_TABLES_MODULE:
                        violations.add(full)
                        db_or_tables_aliases.add(alias.asname or alias.name)
                    elif full == DATABASE_PACKAGE:
                        db_or_tables_aliases.add(alias.asname or alias.name)

    if db_or_tables_aliases:
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and node.attr in WORK_AND_CONVERSATION_ORM_SYMBOLS
                and _root_attr_name(node.value) in db_or_tables_aliases
            ):
                violations.add(node.attr)

    return sorted(violations)


def _resolve_relative_import(package: str, module: str | None, level: int) -> str | None:
    if level == 0:
        return module
    parts = package.split(".")
    if level > len(parts):
        return None
    anchor = parts[: len(parts) - level + 1]
    if module:
        return ".".join(anchor + module.split("."))
    return ".".join(anchor)


def catalog_isolation_violations(
    graph: dict[str, set[str]],
    orm_violations_by_module: dict[str, list[str]],
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Return ``(forbidden_service_imports, forbidden_orm_references)`` for Catalog service modules."""
    service_offenders: dict[str, list[str]] = {}
    orm_offenders: dict[str, list[str]] = {}
    for mod in CATALOG_SERVICE_MODULES:
        bad_services = sorted(graph.get(mod, set()) & WORK_AND_CONVERSATION_SERVICE_MODULES)
        if bad_services:
            service_offenders[mod] = bad_services
        bad_orms = sorted(set(orm_violations_by_module.get(mod, ())))
        if bad_orms:
            orm_offenders[mod] = bad_orms
    return service_offenders, orm_offenders


def external_imports(source: str, *, filename: str = "<string>") -> set[str]:
    """Top-level non-relative external package names imported anywhere in *source* (eager or lazy)."""
    tree = ast.parse(source, filename=filename)
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found


class ArchitectureBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = modules()
        cls.known = set(cls.files)

    def test_modules_do_not_import_each_other_in_a_circle(self):
        graph = {name: imports(name, path, self.known, top_level_only=True) for name, path in self.files.items()}
        self.assertEqual(cycles(graph), [])

    def test_modules_do_not_form_runtime_lazy_import_cycles(self):
        graph = {
            name: imports(name, path, self.known, top_level_only=False, include_type_checking=False)
            for name, path in self.files.items()
        }
        self.assertEqual(cycles(graph), [])

    def test_cli_mcp_stays_isolated_and_delegates_to_towaflow_runtime(self):
        self.assertNotIn(f"{PACKAGE}.mcp_server", self.known)
        self.assertIn(CLI_MCP_MODULE, self.known)
        graph = {name: imports(name, path, self.known, top_level_only=False) for name, path in self.files.items()}
        self.assertEqual(cli_mcp_violations(graph), [])
        ext = external_imports(
            self.files[CLI_MCP_MODULE].read_text(encoding="utf-8"), filename=str(self.files[CLI_MCP_MODULE])
        )
        self.assertIn("towaflow_runtime", ext)

    def test_only_the_application_module_uses_the_api_package_from_outside_it(self):
        offenders = {}
        for name, path in self.files.items():
            if name == f"{PACKAGE}.api" or name.startswith(f"{PACKAGE}.api.") or name in MAY_IMPORT_API:
                continue
            used = sorted(
                target
                for target in imports(name, path, self.known, top_level_only=False)
                if target == f"{PACKAGE}.api" or target.startswith(f"{PACKAGE}.api.")
            )
            if used:
                offenders[name] = used
        self.assertEqual(offenders, {})

    def test_lower_and_cli_packages_respect_documented_layer_boundaries(self):
        graph = {name: imports(name, path, self.known, top_level_only=False) for name, path in self.files.items()}
        self.assertEqual(forbidden_package_violations(graph), {})

    def test_version_module_is_a_leaf_and_subpackages_do_not_import_package_root(self):
        version_mod = f"{PACKAGE}._version"
        self.assertIn(version_mod, self.known)
        self.assertEqual(imports(version_mod, self.files[version_mod], self.known, top_level_only=False), set())
        root_importers = sorted(
            name
            for name, path in self.files.items()
            if name != PACKAGE and PACKAGE in imports(name, path, self.known, top_level_only=False)
        )
        self.assertEqual(root_importers, [])
        pyproject = tomllib.loads((ROOT.parent / "pyproject.toml").read_text(encoding="utf-8"))
        from towaflow import __version__ as root_version
        from towaflow._version import __version__ as leaf_version

        self.assertEqual(leaf_version, pyproject["project"]["version"])
        self.assertEqual(root_version, leaf_version)

    def test_chat_runtime_does_not_import_agent_request_orm_directly(self):
        path = self.files[f"{PACKAGE}.orchestration.chat_runtime"]
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    imported_names.add(alias.name)
        self.assertNotIn("AgentRequestRow", imported_names)
        self.assertNotIn("OPEN_STATES", imported_names)

    def test_infra_does_not_import_forbidden_framework_libraries(self):
        offenders: dict[str, list[str]] = {}
        for name, path in sorted(self.files.items()):
            if top_subpackage(name) != "infra":
                continue
            used = sorted(
                external_imports(path.read_text(encoding="utf-8"), filename=str(path))
                & FORBIDDEN_INFRA_EXTERNAL_IMPORTS
            )
            if used:
                offenders[name] = used
        self.assertEqual(offenders, {})

    def test_turn_channel_and_turn_persistence_remain_decoupled(self):
        channel_mod = f"{PACKAGE}.orchestration.turn_channel"
        persistence_mod = f"{PACKAGE}.orchestration.turn_persistence"
        tool_log_mod = f"{PACKAGE}.orchestration.tool_log"
        channel_imports = imports(channel_mod, self.files[channel_mod], self.known, top_level_only=False)
        persistence_imports = imports(persistence_mod, self.files[persistence_mod], self.known, top_level_only=False)
        tool_log_imports = imports(tool_log_mod, self.files[tool_log_mod], self.known, top_level_only=False)

        forbidden_channel_pkgs = {"database", "services", "execution"}
        self.assertEqual(
            sorted(t for t in channel_imports if top_subpackage(t) in forbidden_channel_pkgs),
            [],
        )
        self.assertNotIn(persistence_mod, channel_imports)
        self.assertNotIn(f"{PACKAGE}.orchestration.agent_turns", channel_imports)
        self.assertNotIn(channel_mod, persistence_imports)
        self.assertNotIn(f"{PACKAGE}.orchestration.agent_turns", persistence_imports)
        self.assertNotIn(channel_mod, tool_log_imports)

    def test_definition_services_remain_isolated_by_bounded_context(self):
        agent_tools_mod = f"{PACKAGE}.services.agent_tools"
        workflows_mod = f"{PACKAGE}.services.workflows"
        common_mod = f"{PACKAGE}.services.definition_common"
        self.assertNotIn(f"{PACKAGE}.services.definitions", self.known)

        agent_tool_imports = imports(agent_tools_mod, self.files[agent_tools_mod], self.known, top_level_only=False)
        workflow_imports = imports(workflows_mod, self.files[workflows_mod], self.known, top_level_only=False)
        common_imports = imports(common_mod, self.files[common_mod], self.known, top_level_only=False)

        self.assertNotIn(workflows_mod, agent_tool_imports)
        self.assertNotIn(agent_tools_mod, workflow_imports)
        self.assertNotIn(agent_tools_mod, common_imports)
        self.assertNotIn(workflows_mod, common_imports)
        self.assertNotIn(f"{PACKAGE}.database.tables", common_imports)

        def imported_symbols(path: Path) -> set[str]:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            names: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        names.add(alias.name)
            return names

        workflow_symbols = imported_symbols(self.files[workflows_mod])
        self.assertNotIn("AgentToolRow", workflow_symbols)
        self.assertNotIn("AgentPresetRow", workflow_symbols)

        agent_tool_symbols = imported_symbols(self.files[agent_tools_mod])
        self.assertNotIn("WorkflowRow", agent_tool_symbols)
        self.assertNotIn("WorkspaceRow", agent_tool_symbols)

    def test_conversations_service_is_pure_and_shared_by_chats_and_job_messages(self):
        conv_mod = f"{PACKAGE}.services.conversations"
        chats_mod = f"{PACKAGE}.services.chats"
        job_msgs_mod = f"{PACKAGE}.services.job_messages"
        conv_imports = imports(conv_mod, self.files[conv_mod], self.known, top_level_only=False)
        chats_imports = imports(chats_mod, self.files[chats_mod], self.known, top_level_only=False)
        job_msgs_imports = imports(job_msgs_mod, self.files[job_msgs_mod], self.known, top_level_only=False)

        self.assertEqual(
            sorted(t for t in conv_imports if top_subpackage(t) in {"orchestration", "api", "agents", "cli"}),
            [],
        )
        self.assertNotIn(chats_mod, conv_imports)
        self.assertNotIn(job_msgs_mod, conv_imports)
        self.assertIn(conv_mod, chats_imports)
        self.assertIn(conv_mod, job_msgs_imports)

    def test_chat_runtime_and_job_queue_runtimes_remain_mutually_decoupled(self):
        chat_mod = f"{PACKAGE}.orchestration.chat_runtime"
        chat_imports = imports(chat_mod, self.files[chat_mod], self.known, top_level_only=False)
        for other in JOB_QUEUE_ORCHESTRATION_MODULES:
            self.assertNotIn(other, chat_imports)
            other_imports = imports(other, self.files[other], self.known, top_level_only=False)
            self.assertNotIn(chat_mod, other_imports)

    def test_catalog_services_do_not_depend_on_work_or_conversation_models_or_services(self):
        graph = {
            mod: imports(mod, self.files[mod], self.known, top_level_only=False) for mod in CATALOG_SERVICE_MODULES
        }
        orm_refs = {
            mod: catalog_orm_violations_in_source(
                mod, self.files[mod].read_text(encoding="utf-8"), filename=str(self.files[mod])
            )
            for mod in CATALOG_SERVICE_MODULES
        }
        service_offenders, orm_offenders = catalog_isolation_violations(graph, orm_refs)
        self.assertEqual(service_offenders, {})
        self.assertEqual(orm_offenders, {})

    def test_the_checks_see_what_they_should(self):
        self.assertIn(f"{PACKAGE}.api.app_factory", self.known)
        self.assertIn(
            f"{PACKAGE}.api.app_factory",
            imports(f"{PACKAGE}.app", self.files[f"{PACKAGE}.app"], self.known, top_level_only=True),
        )
        self.assertEqual(cycles({"a": {"b"}, "b": {"a"}, "c": {"a"}}), [["a", "b"]])
        # a lazy import counts for the second rule but not for the first
        lazy = imports(
            f"{PACKAGE}.database.session", self.files[f"{PACKAGE}.database.session"], self.known, top_level_only=False
        )
        eager = imports(
            f"{PACKAGE}.database.session", self.files[f"{PACKAGE}.database.session"], self.known, top_level_only=True
        )
        self.assertIn(f"{PACKAGE}.database.tables", lazy - eager)
        self.assertNotIn(f"{PACKAGE}.orchestration.notifier", lazy)
        self.assertEqual(
            forbidden_package_violations(
                {
                    f"{PACKAGE}.infra.logs": {f"{PACKAGE}.execution.command_runner", f"{PACKAGE}.infra.redaction"},
                    f"{PACKAGE}.database.core": {f"{PACKAGE}.services.instructions", f"{PACKAGE}.infra.clock"},
                    f"{PACKAGE}.config.runtime": {f"{PACKAGE}.infra.request_policy"},
                    f"{PACKAGE}.cli.daemon": {f"{PACKAGE}.orchestration.agent_runtime"},
                    f"{PACKAGE}.services.agent_requests": {f"{PACKAGE}.agents.contract"},
                    f"{PACKAGE}.agents.command": {f"{PACKAGE}.orchestration.agent_turns"},
                    f"{PACKAGE}.execution.process_runner": {f"{PACKAGE}.services.jobs"},
                    f"{PACKAGE}.api.definition_routes": {f"{PACKAGE}.agents.acp.probe", f"{PACKAGE}.database.core"},
                }
            ),
            {
                f"{PACKAGE}.cli.daemon": [f"{PACKAGE}.orchestration.agent_runtime"],
                f"{PACKAGE}.infra.logs": [f"{PACKAGE}.execution.command_runner"],
                f"{PACKAGE}.database.core": [f"{PACKAGE}.services.instructions"],
                f"{PACKAGE}.services.agent_requests": [f"{PACKAGE}.agents.contract"],
                f"{PACKAGE}.agents.command": [f"{PACKAGE}.orchestration.agent_turns"],
                f"{PACKAGE}.execution.process_runner": [f"{PACKAGE}.services.jobs"],
                f"{PACKAGE}.api.definition_routes": [f"{PACKAGE}.agents.acp.probe", f"{PACKAGE}.database.core"],
            },
        )
        sample = (
            "import sqlalchemy\n"
            "from fastapi import FastAPI\n"
            "from .clock import now_utc\n"
            "def lazy():\n"
            "    from pydantic import BaseModel\n"
        )
        self.assertEqual(
            external_imports(sample) & FORBIDDEN_INFRA_EXTERNAL_IMPORTS,
            {"sqlalchemy", "fastapi", "pydantic"},
        )
        # TYPE_CHECKING-only edges are excluded when include_type_checking=False, while runtime lazy imports remain.
        turn_runner = f"{PACKAGE}.agents.acp.turn_runner"
        self.assertIn(
            f"{PACKAGE}.agents.acp.session",
            imports(turn_runner, self.files[turn_runner], self.known, top_level_only=False, include_type_checking=True),
        )
        self.assertNotIn(
            f"{PACKAGE}.agents.acp.session",
            imports(
                turn_runner, self.files[turn_runner], self.known, top_level_only=False, include_type_checking=False
            ),
        )
        self.assertIn(
            f"{PACKAGE}.database.tables",
            imports(
                f"{PACKAGE}.database.session",
                self.files[f"{PACKAGE}.database.session"],
                self.known,
                top_level_only=False,
                include_type_checking=False,
            ),
        )
        # cli.mcp rule detects forbidden outbound targets.
        self.assertEqual(
            cli_mcp_violations(
                {
                    CLI_MCP_MODULE: {
                        f"{PACKAGE}.cli.common",
                        f"{PACKAGE}.services.tasks",
                        f"{PACKAGE}.app",
                    },
                }
            ),
            [f"{PACKAGE}.app", f"{PACKAGE}.services.tasks"],
        )
        # Catalog isolation rule detects service imports, direct/aliased ORM symbol imports,
        # wildcard imports, and module-level imports of database.tables.
        knowledge_mod = f"{PACKAGE}.services.knowledge"
        presets_mod = f"{PACKAGE}.services.presets"
        self.assertEqual(
            catalog_orm_violations_in_source(knowledge_mod, "from ..database.tables import KnowledgeRow\n"),
            [],
        )
        self.assertEqual(
            catalog_orm_violations_in_source(knowledge_mod, "import towaflow.database.tables\n"),
            [ORM_TABLES_MODULE],
        )
        self.assertEqual(
            catalog_orm_violations_in_source(
                knowledge_mod,
                "from towaflow.database import tables as tbl\nX = tbl.TaskRow\n",
            ),
            ["TaskRow", ORM_TABLES_MODULE],
        )
        self.assertEqual(
            catalog_orm_violations_in_source(
                presets_mod,
                "from ..database.tables import ChatRow as C\nimport towaflow.database as db\nY = db.tables.JobRow\n",
            ),
            ["ChatRow", "JobRow"],
        )
        self.assertEqual(
            catalog_orm_violations_in_source(presets_mod, "from ..database.tables import *\n"),
            [f"{ORM_TABLES_MODULE}.*"],
        )
        self.assertEqual(
            catalog_isolation_violations(
                {
                    knowledge_mod: {f"{PACKAGE}.services.jobs", f"{PACKAGE}.services.audit"},
                    presets_mod: {f"{PACKAGE}.services.chats"},
                },
                {
                    knowledge_mod: catalog_orm_violations_in_source(
                        knowledge_mod, "from ..database.tables import KnowledgeRow, TaskRow\n"
                    ),
                    presets_mod: catalog_orm_violations_in_source(
                        presets_mod, "from ..database import tables\nX = tables.ChatRow\n"
                    ),
                },
            ),
            (
                {
                    knowledge_mod: [f"{PACKAGE}.services.jobs"],
                    presets_mod: [f"{PACKAGE}.services.chats"],
                },
                {
                    knowledge_mod: ["TaskRow"],
                    presets_mod: ["ChatRow", ORM_TABLES_MODULE],
                },
            ),
        )


if __name__ == "__main__":
    unittest.main()
