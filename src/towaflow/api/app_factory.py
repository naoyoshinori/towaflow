"""Composition of the Web API v1 application from the services it serves."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from fastapi import FastAPI

from ..services.agent_requests import AgentRequestService
from ..services.container_profiles import ContainerProfileService
from ..orchestration.agent_turns import AgentTurns
from ..orchestration.turn_mcp import TurnMcpDispatcher
from ..orchestration.workspace_container_coordinator import WorkspaceContainerCoordinator
from .admin_routes import register_admin_routes
from .agent_routes import register_agent_routes
from .authentication import Authenticator
from .common_routes import register_common_routes
from .container_profile_routes import register_container_profile_routes
from .definition_routes import register_definition_routes
from .errors import install_error_handlers
from .knowledge_routes import register_knowledge_routes
from .preset_routes import register_preset_routes
from .middleware import install_middleware
from .openapi import install_openapi
from .queue_job_routes import register_queue_job_routes
from .settings_routes import register_settings_routes
from .sse_tickets import SseTicketStore
from .static import mount_web_ui
from .task_chat_routes import register_task_chat_routes
from .turn_routes import register_turn_routes
from .workspace_routes import WorkspaceAgentProbePort, register_workspace_routes
from ..services.audit import AuditService
from ..orchestration.chat_runtime import ChatAgentRuntime
from ..services.chats import ChatService
from ..services.client_preferences import ClientPreferenceService
from ..services.agent_tools import AgentToolService
from ..services.workflows import WorkflowService
from ..services.idempotency import IdempotencyService
from ..services.job_logs import JobLogService
from ..services.job_messages import JobMessageService
from ..services.jobs import JobService
from ..services.knowledge import KnowledgeService
from ..services.presets import PresetService
from ..services.notifications import NotificationService
from ..orchestration.notifier import ChangeNotifier
from ..orchestration.queue_worker import QueueWorker
from ..services.queues import QueueService
from ..infra.request_policy import RequestPolicy
from ..services.sessions import Sessions
from ..services.system_settings import SystemSettingsService
from ..services.tasks import TaskService
from ..services.tokens import TokenService
from ..services.workspaces import WorkspaceService


class AcpSessionEvictor(Protocol):
    """Minimal eviction contract used by HTTP routes when AgentTool, ContainerProfile, or Workspace settings change."""

    def evict_idle_for_agent(self, agent_name: str) -> int: ...
    def evict_idle_for_workspace(self, workspace_name: str) -> int: ...
    def evict_idle_for_container_profile(self, container_profile_name: str) -> int: ...


@dataclass(frozen=True)
class ApiServices:
    """The services the HTTP layer serves. A route group whose service is absent is registered without it."""

    workspaces: WorkspaceService
    agent_tools: AgentToolService | None = None
    container_profiles: ContainerProfileService | None = None
    workflows: WorkflowService | None = None
    tasks: TaskService | None = None
    knowledge: KnowledgeService | None = None
    presets: PresetService | None = None
    chats: ChatService | None = None
    chat_agent: ChatAgentRuntime | None = None
    acp_pool: AcpSessionEvictor | None = None
    turns: AgentTurns | None = None
    mcp_dispatcher: TurnMcpDispatcher | None = None
    workspace_agent_probe: WorkspaceAgentProbePort | None = None
    workspace_containers: WorkspaceContainerCoordinator | None = None
    docker_compose_available: Callable[[], bool] | bool = False
    requests: AgentRequestService | None = None
    queue_worker: QueueWorker | None = None
    queues: QueueService | None = None
    jobs: JobService | None = None
    job_messages: JobMessageService | None = None
    job_logs: JobLogService | None = None
    tokens: TokenService | None = None
    audit: AuditService | None = None
    system_settings: SystemSettingsService | None = None
    client_preferences: ClientPreferenceService | None = None
    notifier: ChangeNotifier | None = None
    notification_store: NotificationService | None = None
    idempotency: IdempotencyService | None = None
    sse_tickets: SseTicketStore | None = None


def create_api_app(
    services: ApiServices,
    *,
    launch_token: str,
    schema_version: int,
    session_lifetime: int = 12 * 3600,
    session_idle: int = 60 * 60,
    policy: RequestPolicy | None = None,
    ui_enabled: bool = True,
    ui_directory: Path | None = None,
) -> FastAPI:
    service = services.workspaces
    agent_tools, workflows, tasks, knowledge = (
        services.agent_tools,
        services.workflows,
        services.tasks,
        services.knowledge,
    )
    chats, chat_agent = services.chats, services.chat_agent
    acp_pool, turns, requests, queue_worker = (
        services.acp_pool,
        services.turns,
        services.requests,
        services.queue_worker,
    )
    queues, jobs, job_messages, job_logs = services.queues, services.jobs, services.job_messages, services.job_logs
    tokens, audit, system_settings = services.tokens, services.audit, services.system_settings
    client_preferences, notifier = services.client_preferences, services.notifier
    notification_store, idempotency = services.notification_store, services.idempotency
    sse_tickets = services.sse_tickets
    sessions = Sessions(lifetime=session_lifetime, idle=session_idle)
    ticket_store = sse_tickets if sse_tickets is not None else SseTicketStore()

    app = FastAPI(title="TowaFlow Web API v1", docs_url=None, redoc_url=None, openapi_url="/api/v1/openapi.json")

    authenticator = Authenticator(
        launch_token=launch_token,
        tokens=tokens,
        sessions=sessions,
        sse_tickets=ticket_store,
    )

    def workspace_id(name: str) -> int | None:
        return service.resolve_id(name)

    install_middleware(
        app,
        authenticator=authenticator,
        workspace_id=workspace_id,
        policy=policy,
        idempotency=idempotency,
    )
    install_error_handlers(app)

    register_common_routes(
        app,
        service=service,
        tokens=tokens,
        notifier=notifier,
        launch_token=launch_token,
        sessions=sessions,
        authenticator=authenticator,
        sse_tickets=ticket_store,
        ui_enabled=ui_enabled,
        system_settings=system_settings,
        schema_version=schema_version,
        docker_compose_available=services.docker_compose_available,
    )

    register_admin_routes(app, tokens=tokens, audit=audit, notification_store=notification_store)

    register_settings_routes(
        app,
        agent_tools=agent_tools,
        workflows=workflows,
        system_settings=system_settings,
        client_preferences=client_preferences,
    )

    register_workspace_routes(
        app,
        service=service,
        acp_pool=acp_pool,
        workspace_agent_probe=services.workspace_agent_probe,
        container_coordinator=services.workspace_containers,
    )

    register_container_profile_routes(
        app,
        container_profiles=services.container_profiles,
        acp_pool=acp_pool,
        container_coordinator=services.workspace_containers,
    )

    register_definition_routes(app, agent_tools=agent_tools, workflows=workflows, acp_pool=acp_pool)

    register_knowledge_routes(app, knowledge=knowledge)
    register_preset_routes(app, presets=services.presets)

    register_queue_job_routes(
        app,
        queue_worker=queue_worker,
        queues=queues,
        jobs=jobs,
        job_messages=job_messages,
        job_logs=job_logs,
        turns=turns,
        chat_agent=chat_agent,
    )

    register_task_chat_routes(app, tasks=tasks, chats=chats, chat_agent=chat_agent)
    register_agent_routes(app, chats=chats, turns=turns, requests=requests, jobs=jobs, authenticator=authenticator)
    register_turn_routes(
        app,
        turns=turns,
        tasks=tasks,
        knowledge=knowledge,
        dispatcher=services.mcp_dispatcher,
    )

    install_openapi(app)
    mount_web_ui(app, enabled=ui_enabled, directory=ui_directory)

    return app
