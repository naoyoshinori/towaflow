"""Queue, Job, Job message and Job log routes with unified envelopes, Job cancel, and ETag concurrency."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Literal

from fastapi import FastAPI, Query, Request, Response

from ..orchestration.agent_turns import AgentTurns
from ..orchestration.chat_runtime import ChatAgentRuntime, ChatAgentUnavailable, ChatBusy
from ..services.job_logs import JobLogError, JobLogService, JobLogUnavailable
from ..services.job_messages import JobMessage, JobMessageService
from ..services.jobs import Job, JobError, JobNotFound, JobService
from ..orchestration.queue_worker import QueueWorker
from ..services.queues import Queue, QueueError, QueueService
from .authentication import actor
from .concurrency import if_match_header, parse_if_match, set_etag
from .errors import error_response
from .pagination import (
    ListResponse,
    PagedResponse,
    PageNumber,
    PageSize,
    SortOrder,
    StreamLimit,
    StreamResponse,
    paged,
    stream_envelope,
)
from .params import JobState, PositiveNumber, WorkspaceName
from .schemas import (
    ChatMessageCreate,
    JobCreate,
    JobResponse,
    JobSummaryResponse,
    JobUpdate,
    LogChunkResponse,
    MessageItem,
    MessageKind,
    MessageRole,
    QueueCreate,
    QueueListOrderUpdate,
    QueueOrderUpdate,
    QueueResponse,
    QueueUpdate,
)


def _queue_view(item: Queue) -> dict:
    return {
        "workspace_name": item.workspace_name,
        "number": item.number,
        "name": item.name,
        "state": item.state,
        "work_directory": item.work_directory,
        "preset": item.preset,
        "workflow": item.workflow,
        "sort_order": item.sort_order,
        "version": item.version,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


_FINISHED_JOB_STATES = frozenset({"completed", "failed", "cancelled"})


def _default_job_runtime(item: Job, turns: AgentTurns | None = None) -> dict:
    if item.state == "user_input_required":
        state = "waiting_input"
        phase = None
        active_turn = turns.get(("job", item.workspace_name, item.number)) if turns is not None else None
        active_turn_id = active_turn.turn if active_turn is not None else None
        open_count = 1
    elif item.state == "running":
        state = "running"
        active_turn = turns.get(("job", item.workspace_name, item.number)) if turns is not None else None
        active_turn_id = active_turn.turn if active_turn is not None else None
        phase = (turns.phase_of(("job", item.workspace_name, item.number)) if turns is not None else None) or "working"
        open_count = 0
    else:
        state = "idle"
        phase = None
        active_turn_id = None
        open_count = 0
    return {
        "state": state,
        "phase": phase,
        "active_turn_id": active_turn_id,
        "open_request_count": open_count,
        "has_background_activity": False,
    }


def _job_view(item: Job, turns: AgentTurns | None = None, runtime: dict | None = None) -> dict:
    phase = (
        turns.phase_of(("job", item.workspace_name, item.number))
        if turns is not None and item.state == "running"
        else None
    )
    if item.state == "running" and phase is None:
        phase = "working"
    return {
        "workspace_name": item.workspace_name,
        "number": item.number,
        "task_number": item.task_number,
        "task_title": item.task_title,
        "task_content": item.task_content,
        "queue_number": item.queue_number,
        "queue_position": item.queue_position,
        "state": item.state,
        "phase": phase,
        "preset": item.preset,
        "agent_session_id": item.agent_session_id,
        "workflow": item.workflow,
        "exec_result": item.exec_result,
        "workflow_result": item.workflow_result,
        "version": item.version,
        "started_at": item.started_at,
        "finished_at": item.finished_at,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        "runtime": runtime if runtime is not None else _default_job_runtime(item, turns),
    }


def _job_message_view(item: JobMessage) -> dict:
    return {
        "id": item.id,
        "turn_id": item.turn_id,
        "role": item.role,
        "kind": item.kind,
        "content": item.content,
        "payload": item.payload,
        "created_at": item.created_at,
    }


def register_queue_job_routes(
    app: FastAPI,
    *,
    queue_worker: QueueWorker | None,
    queues: QueueService | None,
    jobs: JobService | None,
    job_messages: JobMessageService | None,
    job_logs: JobLogService | None,
    turns: AgentTurns | None = None,
    chat_agent: ChatAgentRuntime | None = None,
) -> None:
    def runtime_for(item: Job) -> dict:
        if chat_agent is not None:
            return chat_agent.runtime_state(item.workspace_name, item.number, owner="job", owner_id=item.id)
        return _default_job_runtime(item, turns)

    def views_for(workspace_name: str, items: list[Job]) -> list[dict]:
        if chat_agent is not None and items:
            runtime_map = chat_agent.runtime_states(workspace_name, items, owner="job")
            return [_job_view(item, turns, runtime_map.get(item.id)) for item in items]
        return [_job_view(item, turns) for item in items]

    if queues is not None:

        @app.get(
            "/api/v1/workspaces/{workspace_name}/queues",
            response_model=ListResponse[QueueResponse],
            operation_id="listQueues",
        )
        def list_queues(workspace_name: WorkspaceName):
            return {"items": [_queue_view(item) for item in queues.list(workspace_name)]}

        @app.post(
            "/api/v1/workspaces/{workspace_name}/queues",
            status_code=201,
            response_model=QueueResponse,
            operation_id="createQueue",
        )
        def create_queue(workspace_name: WorkspaceName, body: QueueCreate, request: Request, response: Response):
            created = queues.create(workspace_name, **body.model_dump(), who=actor(request), client="web-api")
            set_etag(response, created.version)
            return _queue_view(created)

        @app.put(
            "/api/v1/workspaces/{workspace_name}/queues/order",
            response_model=ListResponse[QueueResponse],
            operation_id="reorderQueues",
        )
        def reorder_queues(workspace_name: WorkspaceName, body: QueueListOrderUpdate, request: Request):
            ordered = queues.reorder(workspace_name, body.numbers, who=actor(request), client="web-api")
            return {"items": [_queue_view(item) for item in ordered]}

        @app.get(
            "/api/v1/workspaces/{workspace_name}/queues/{queue_number}",
            response_model=QueueResponse,
            operation_id="getQueue",
        )
        def get_queue(workspace_name: WorkspaceName, queue_number: PositiveNumber, response: Response):
            item = queues.get(workspace_name, queue_number)
            set_etag(response, item.version)
            return _queue_view(item)

        @app.patch(
            "/api/v1/workspaces/{workspace_name}/queues/{queue_number}",
            response_model=QueueResponse,
            operation_id="updateQueue",
        )
        def update_queue(
            workspace_name: WorkspaceName,
            queue_number: PositiveNumber,
            body: QueueUpdate,
            request: Request,
            response: Response,
        ):
            payload = body.model_dump(exclude_unset=True)
            if not payload:
                raise QueueError("at least one field is required")
            updated = queues.update(
                workspace_name,
                queue_number,
                **payload,
                expected_version=parse_if_match(if_match_header(request)),
                who=actor(request),
                client="web-api",
            )
            set_etag(response, updated.version)
            return _queue_view(updated)

        @app.delete(
            "/api/v1/workspaces/{workspace_name}/queues/{queue_number}",
            status_code=204,
            operation_id="deleteQueue",
        )
        def delete_queue(workspace_name: WorkspaceName, queue_number: PositiveNumber, request: Request):
            queues.delete(
                workspace_name,
                queue_number,
                expected_version=parse_if_match(if_match_header(request)),
                who=actor(request),
                client="web-api",
            )
            return Response(status_code=204)

        @app.post(
            "/api/v1/workspaces/{workspace_name}/queues/{queue_number}/start",
            status_code=202,
            response_model=QueueResponse,
            operation_id="startQueue",
        )
        def start_queue(
            workspace_name: WorkspaceName, queue_number: PositiveNumber, request: Request, response: Response
        ):
            if queue_worker is not None:
                with queue_worker.reserve(workspace_name, queue_number):
                    started = queues.start(workspace_name, queue_number, who=actor(request), client="web-api")
                    queue_worker.start(workspace_name, queue_number)
            else:
                started = queues.start(workspace_name, queue_number, who=actor(request), client="web-api")
            set_etag(response, started.version)
            return _queue_view(started)

        @app.post(
            "/api/v1/workspaces/{workspace_name}/queues/{queue_number}/cancel",
            status_code=202,
            response_model=QueueResponse,
            operation_id="cancelQueue",
        )
        def cancel_queue(
            workspace_name: WorkspaceName, queue_number: PositiveNumber, request: Request, response: Response
        ):
            queue, job_number = queues.cancel(workspace_name, queue_number, who=actor(request), client="web-api")
            if job_number is not None and queue_worker is not None:
                queue_worker.cancel(workspace_name, job_number)
            set_etag(response, queue.version)
            return _queue_view(queue)

    if jobs is not None:

        @app.get(
            "/api/v1/workspaces/{workspace_name}/queues/{queue_number}/jobs",
            response_model=ListResponse[JobSummaryResponse],
            operation_id="listQueueJobs",
        )
        def list_queue_jobs(workspace_name: WorkspaceName, queue_number: PositiveNumber):
            return {"items": views_for(workspace_name, jobs.queue_jobs(workspace_name, queue_number))}

        @app.put(
            "/api/v1/workspaces/{workspace_name}/queues/{queue_number}/order",
            response_model=ListResponse[JobSummaryResponse],
            operation_id="reorderQueue",
        )
        def reorder_queue(
            workspace_name: WorkspaceName, queue_number: PositiveNumber, body: QueueOrderUpdate, request: Request
        ):
            reordered = jobs.reorder(
                workspace_name, queue_number, body.job_numbers, who=actor(request), client="web-api"
            )
            return {"items": views_for(workspace_name, reordered)}

        @app.get(
            "/api/v1/workspaces/{workspace_name}/jobs",
            response_model=PagedResponse[JobSummaryResponse],
            operation_id="listJobs",
        )
        def list_jobs(
            workspace_name: WorkspaceName,
            scope: Literal["all", "finished", "waiting", "active"] = "all",
            state: Annotated[list[JobState] | None, Query()] = None,
            task_number: int | None = Query(default=None, ge=1),
            queue_number: int | None = Query(default=None, ge=1),
            q: str | None = None,
            sort: Literal["number", "title", "state", "finished_at", "started_at", "created_at"] = "number",
            order: SortOrder | None = None,
            page: int = PageNumber,
            page_size: int = PageSize,
        ):
            result = jobs.list(
                workspace_name,
                scope=scope,
                state=state,
                task_number=task_number,
                queue_number=queue_number,
                q=q,
                sort=sort,
                order=order,
                page=page,
                page_size=page_size,
            )
            return paged(result, page, page_size, views_for(workspace_name, result.items))

        @app.post(
            "/api/v1/workspaces/{workspace_name}/jobs",
            status_code=201,
            response_model=JobResponse,
            operation_id="createJob",
        )
        def create_job(workspace_name: WorkspaceName, body: JobCreate, request: Request, response: Response):
            created = jobs.create(
                workspace_name, **body.model_dump(exclude_unset=True), who=actor(request), client="web-api"
            )
            set_etag(response, created.version)
            return _job_view(created, turns, runtime_for(created))

        @app.get(
            "/api/v1/workspaces/{workspace_name}/jobs/{job_number}",
            response_model=JobResponse,
            operation_id="getJob",
        )
        def get_job(workspace_name: WorkspaceName, job_number: PositiveNumber, response: Response):
            item = jobs.get(workspace_name, job_number)
            set_etag(response, item.version)
            return _job_view(item, turns, runtime_for(item))

        @app.patch(
            "/api/v1/workspaces/{workspace_name}/jobs/{job_number}",
            response_model=JobResponse,
            operation_id="updateJob",
        )
        def update_job(
            workspace_name: WorkspaceName,
            job_number: PositiveNumber,
            body: JobUpdate,
            request: Request,
            response: Response,
        ):
            payload = body.model_dump(exclude_unset=True)
            if not payload:
                raise JobError("at least one field is required")
            updated = jobs.update(
                workspace_name,
                job_number,
                **payload,
                expected_version=parse_if_match(if_match_header(request)),
                who=actor(request),
                client="web-api",
            )
            set_etag(response, updated.version)
            return _job_view(updated, turns, runtime_for(updated))

        @app.delete(
            "/api/v1/workspaces/{workspace_name}/jobs/{job_number}",
            status_code=204,
            operation_id="deleteJob",
        )
        def delete_job(workspace_name: WorkspaceName, job_number: PositiveNumber, request: Request):
            existing = jobs.get(workspace_name, job_number) if chat_agent is not None else None
            jobs.delete(
                workspace_name,
                job_number,
                expected_version=parse_if_match(if_match_header(request)),
                who=actor(request),
                client="web-api",
            )
            if chat_agent is not None and existing is not None:
                chat_agent.close_session(existing.id, workspace_name, job_number, owner="job")
            return Response(status_code=204)

        @app.post(
            "/api/v1/workspaces/{workspace_name}/jobs/{job_number}/cancel",
            status_code=202,
            response_model=JobResponse,
            operation_id="cancelJob",
        )
        def cancel_job(workspace_name: WorkspaceName, job_number: PositiveNumber, request: Request):
            existing = jobs.get(workspace_name, job_number)
            if existing.state in _FINISHED_JOB_STATES:
                if chat_agent is not None:
                    chat_agent.cancel(workspace_name, job_number, owner="job", owner_id=existing.id)
                return _job_view(existing, turns, runtime_for(existing))
            cancelled, stopped_active = jobs.cancel(workspace_name, job_number, who=actor(request), client="web-api")
            if stopped_active and queue_worker is not None:
                queue_worker.cancel(workspace_name, job_number)
            return _job_view(cancelled, turns, runtime_for(cancelled))

    if job_logs is not None:

        @app.get(
            "/api/v1/workspaces/{workspace_name}/jobs/{job_number}/logs",
            response_model=LogChunkResponse,
            operation_id="getJobLogs",
        )
        def get_job_logs(
            workspace_name: WorkspaceName,
            job_number: PositiveNumber,
            source: str,
            offset: int = Query(default=0, ge=0),
            limit: int = Query(default=262144, ge=1, le=262144),
            tail: bool = Query(default=False),
        ):
            try:
                return asdict(
                    job_logs.read(workspace_name, job_number, source=source, offset=offset, limit=limit, tail=tail)
                )
            except JobNotFound:
                return error_response(404, "not_found", "job not found")
            except JobLogUnavailable as exc:
                return error_response(404, "not_found", str(exc))
            except JobLogError as exc:
                return error_response(400, "invalid_request", str(exc))

    if job_messages is not None:

        @app.get(
            "/api/v1/workspaces/{workspace_name}/jobs/{job_number}/messages",
            response_model=StreamResponse[MessageItem],
            operation_id="listJobMessages",
        )
        def list_job_messages(
            workspace_name: WorkspaceName,
            job_number: PositiveNumber,
            after_id: int | None = Query(default=None, ge=0),
            before_id: int | None = Query(default=None, ge=1),
            tail: bool = Query(default=False),
            limit: int = StreamLimit,
            role: Annotated[list[MessageRole] | None, Query()] = None,
            kind: Annotated[list[MessageKind] | None, Query()] = None,
        ):
            items, has_more = job_messages.list(
                workspace_name,
                job_number,
                after_id=after_id,
                before_id=before_id,
                tail=tail,
                limit=limit,
                role=role,
                kind=kind,
                with_more=True,
            )
            next_after_id = items[-1].id if items else after_id
            return stream_envelope(
                [_job_message_view(item) for item in items], has_more=has_more, next_after_id=next_after_id
            )

        @app.post(
            "/api/v1/workspaces/{workspace_name}/jobs/{job_number}/messages",
            status_code=202,
            response_model=MessageItem,
            operation_id="createJobMessage",
        )
        def create_job_message(
            workspace_name: WorkspaceName, job_number: PositiveNumber, body: ChatMessageCreate, request: Request
        ):
            instructions_data = list(body.instructions) if body.instructions else None
            job_messages.validate_message_input(role=body.role, text=body.content, instructions=instructions_data)
            if jobs is not None:
                jobs.get(workspace_name, job_number)  # 404 before the Agent is resolved
            if chat_agent is None or body.role != "user":
                message = job_messages.add_message(
                    workspace_name,
                    job_number,
                    role=body.role,
                    text=body.content,
                    instructions=instructions_data,
                    who=actor(request),
                    client="web-api",
                )
                return _job_message_view(message)

            try:
                plan = chat_agent.check(
                    workspace_name,
                    job_number,
                    body.content,
                    instructions=instructions_data,
                    owner="job",
                )
            except ChatBusy as exc:
                return error_response(409, "conflict", str(exc))
            except ChatAgentUnavailable as exc:
                return error_response(503, "service_unavailable", str(exc))
            try:
                message = job_messages.add_message(
                    workspace_name,
                    job_number,
                    role=body.role,
                    text=body.content,
                    instructions=instructions_data,
                    turn_id=plan["turn_id"],
                    who=actor(request),
                    client="web-api",
                )
            except BaseException:
                chat_agent.release(plan)
                raise
            chat_agent.start(plan)
            return _job_message_view(message)
