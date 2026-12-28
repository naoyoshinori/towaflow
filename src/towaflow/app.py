"""Composition root for the approved v1 daemon application."""

from __future__ import annotations
import asyncio
import contextlib
import logging
from collections.abc import Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool
from .agents.acp.pool import AcpSessionPool
from .agents.acp.probe import probe_acp
from .agents.factory import AgentAdapterFactory
from .orchestration.queue_worker import QueueWorker
from .services.agent_requests import AgentRequestService
from .orchestration.agent_turns import AgentTurns
from .orchestration.turn_persistence import recover_interrupted_turns
from .services.idempotency import IDEMPOTENCY_PRUNE_INTERVAL_SECONDS, IdempotencyService
from .orchestration.chat_runtime import ChatAgentRuntime
from .orchestration.execution_target import make_acp_backend_factory, probe_workspace_agent
from .orchestration.turn_mcp import TurnMcpDispatcher
from .orchestration.workspace_container_coordinator import WorkspaceContainerCoordinator
from .services.client_preferences import ClientPreferenceService
from .services.container_profiles import ContainerProfileService
from .orchestration.lifecycle import stop_execution
from .services.chats import ChatService
from .config.runtime import RuntimeConfig, load_runtime_config
from .services.job_logs import JobLogService
from .services.job_messages import JobMessageService
from .services.jobs import JobService
from .database import Database
from .database.core import SCHEMA_VERSION
from .services.database_hooks import install_database_hooks
from .orchestration.notifier import ChangeNotifier
from .api.app_factory import ApiServices, create_api_app
from .services.audit import AuditService
from .services.agent_tools import AgentToolService
from .services.workflows import WorkflowService
from .services.workspaces import WorkspaceService
from .services.queues import QueueService
from .services.knowledge import KnowledgeService
from .services.presets import PresetService
from .services.tasks import TaskService
from .services.config_issues import reconcile_database
from .execution.compose_runtime import docker_compose_available, probe_compose_profile
from .execution.process_registry import ProcessRegistry
from .execution.process_runner import EnvPolicy, ProcessRunner
from .execution.workspace_containers import WorkspaceContainerManager
from .services.notifications import NotificationService, prune_dismissed
from .services.revisions import prune_revisions
from .infra.concurrency import RunLimiter
from .infra.request_policy import RequestPolicy
from .services.tokens import TokenService
from .services.system_settings import ACP_POOL_HEADROOM, SystemSettingsService


async def _prune_idempotency_keys(store: IdempotencyService) -> None:
    """Delete expired Idempotency-Keys every hour for as long as the Daemon runs."""
    while True:
        await asyncio.sleep(IDEMPOTENCY_PRUNE_INTERVAL_SECONDS)
        try:
            await run_in_threadpool(store.prune_expired)
        except Exception:
            logging.getLogger("towaflow.api").exception("could not prune expired Idempotency-Keys")


def create_app(
    *,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
    policy: RequestPolicy | None = None,
    config: RuntimeConfig | None = None,
) -> FastAPI:
    """Open an exact-version v1 Database and compose its current API slices."""
    resolved_config = config if config is not None else load_runtime_config(home=home, environ=environ)
    database = Database(resolved_config.home / "towaflow.db")
    notifier: ChangeNotifier | None = None
    try:
        notifier = ChangeNotifier()
        install_database_hooks(database, notifier=notifier)
        reconcile_database(database)  # the configuration notifications start from what the Database holds now
        prune_dismissed(database)  # keep dismissed notification history bounded over long-running daemons
        prune_revisions(database)  # keep Task/Knowledge revision history bounded on startup
        requests = AgentRequestService(database)
        requests.interrupt_all()  # no Agent turn survives a restart
        recover_interrupted_turns(database)  # close any Chat/Job turns left running by a crash or restart
        registry = ProcessRegistry(database)
        registry.terminate_orphans()  # what an earlier daemon left running (it was killed) is ended before work resumes
        turns = AgentTurns(requests)
        system_settings = SystemSettingsService(database)
        workspaces = WorkspaceService(database)
        queues = QueueService(database)
        jobs = JobService(database)
        env_policy = EnvPolicy(mode=resolved_config.security.env_policy, pass_env=resolved_config.security.pass_env)
        tasks_service = TaskService(database)
        knowledge_service = KnowledgeService(database)
        mcp_dispatcher = TurnMcpDispatcher(
            tasks=tasks_service,
            knowledge=knowledge_service,
        )
        workspace_containers = WorkspaceContainerManager(
            registry=registry,
            on_state_change=lambda ws_id, ws_name, _state: notifier.publish(ws_id, ws_name, ("workspaces",)),
        )
        acp_backend_factory = make_acp_backend_factory(
            mcp_handler=mcp_dispatcher.dispatch,
            towaflow_home=resolved_config.home,
            workspace_containers=workspace_containers,
        )
        runner = ProcessRunner(registry=registry, env_policy=env_policy)
        acp_pool = AcpSessionPool(
            registry=registry,
            credentials=turns.credentials,
            env_policy=env_policy,
            max_sessions_provider=lambda: system_settings.get_runtime()["max_concurrent_runs"] + ACP_POOL_HEADROOM,
            backend_factory=acp_backend_factory,
        )
        # Chat and Job turns resolve Agent types through the same registry and share the persistent ACP session pool
        adapters = AgentAdapterFactory(
            runner=runner,
            registry=registry,
            credentials=turns.credentials,
            acp_pool=acp_pool,
            system_settings=system_settings,
        )
        run_limiter = RunLimiter()
        worker = QueueWorker(
            database,
            turns=turns,
            factory=adapters,
            runner=runner,
            jobs=jobs,
            queues=queues,
            limiter=run_limiter,
            towaflow_home=resolved_config.home,
        )
        worker.recover()
        chat_agent = ChatAgentRuntime(database, turns=turns, factory=adapters, limiter=run_limiter)
        container_coordinator = WorkspaceContainerCoordinator(
            database,
            manager=workspace_containers,
            acp_pool=acp_pool,
            chat_agent=chat_agent,
        )
        idempotency = IdempotencyService(database)
        idempotency.recover()
        container_profiles = ContainerProfileService(
            database,
            probe_port=lambda compose_yaml, service: probe_compose_profile(
                compose_yaml,
                service,
                env_policy=env_policy,
                towaflow_home=resolved_config.home,
                registry=registry,
            ),
            towaflow_home=resolved_config.home,
        )
        services = ApiServices(
            workspaces=workspaces,
            agent_tools=AgentToolService(
                database,
                probe_port=lambda command, options="": probe_acp(
                    command, options, registry=registry, env_policy=env_policy
                ),
            ),
            container_profiles=container_profiles,
            workflows=WorkflowService(database),
            tasks=tasks_service,
            knowledge=knowledge_service,
            presets=PresetService(database),
            chats=ChatService(database),
            chat_agent=chat_agent,
            acp_pool=acp_pool,
            turns=turns,
            mcp_dispatcher=mcp_dispatcher,
            workspace_agent_probe=lambda workspace_name, **kwargs: probe_workspace_agent(
                database,
                workspace_name,
                backend_factory=acp_backend_factory,
                registry=registry,
                env_policy=env_policy,
                **kwargs,
            ),
            workspace_containers=container_coordinator,
            docker_compose_available=docker_compose_available,
            requests=requests,
            queue_worker=worker,
            queues=queues,
            jobs=jobs,
            job_messages=JobMessageService(database),
            job_logs=JobLogService(workspaces, jobs, towaflow_home=resolved_config.home),
            tokens=TokenService(database),
            audit=AuditService(database),
            system_settings=system_settings,
            client_preferences=ClientPreferenceService(database),
            notifier=notifier,
            notification_store=NotificationService(database),
            idempotency=idempotency,
        )
        app = create_api_app(
            services,
            launch_token=resolved_config.launch_token,
            schema_version=SCHEMA_VERSION,
            session_lifetime=resolved_config.security.session_lifetime_hours * 3600,
            session_idle=resolved_config.security.session_idle_minutes * 60,
            policy=policy,
            ui_enabled=resolved_config.ui.enabled,
            ui_directory=resolved_config.ui.directory,
        )
        app.state.database = database
        app.state.notifier = notifier
        app.state.queue_worker = worker
        app.state.chat_agent = chat_agent
        app.state.acp_pool = acp_pool
        app.state.workspace_containers = workspace_containers
        app.state.workspace_container_coordinator = container_coordinator
        app.state.turns = turns

        @asynccontextmanager
        async def lifespan(_app):
            pruner = asyncio.create_task(_prune_idempotency_keys(idempotency))
            try:
                yield
            finally:
                pruner.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await pruner
                # cancel Chat turns and Queue Jobs, stop resident ACP sessions, then tear down Workspace containers
                # within one 30 s budget before closing Database
                notifier.close_all()
                turns.close_all()
                await asyncio.to_thread(
                    stop_execution,
                    [chat_agent, worker, acp_pool, workspace_containers],
                    database.close,
                )

        app.router.lifespan_context = lifespan
        return app
    except BaseException:
        if notifier is not None:
            notifier.close_all()
        database.close()
        raise
