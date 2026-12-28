"""Run a started Queue: take its Jobs one at a time, execute them, and stop the Queue on the first one that fails."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Lock, Thread, current_thread

from sqlalchemy import select

from ..agents.factory import AgentAdapterFactory
from .agent_runtime import AgentRuntime, AgentRuntimeError
from .agent_turns import AgentTurns
from ..infra.concurrency import RunLimiter
from ..infra.logs import event
from .job_execution import JobExecutionRuntime
from ..services.jobs import JobConflict, JobError, JobService, transition_job
from ..database import Database
from ..database.tables import JobRow, QueueRow
from ..services.queues import QueueConflict, QueueError, QueueService, stop_queue_in_session
from ..services.system_settings import DEFAULT_MAX_CONCURRENT_RUNS, read_system_runtime
from ..execution.process_runner import ProcessRunner
from .workflow_runtime import WorkflowRuntimeError

_ACTIVE = ("running", "verifying", "user_input_required")
DEFAULT_MAX_CONCURRENT_QUEUES = DEFAULT_MAX_CONCURRENT_RUNS


class QueueWorker:
    def __init__(
        self,
        database: Database,
        *,
        execution: JobExecutionRuntime | None = None,
        turns: AgentTurns | None = None,
        factory: AgentAdapterFactory | None = None,
        runner: ProcessRunner | None = None,
        jobs: JobService | None = None,
        queues: QueueService | None = None,
        max_concurrent: int | None = None,
        limiter: RunLimiter | None = None,
        towaflow_home: Path | None = None,
    ):
        self.database = database
        self.jobs = jobs if jobs is not None else JobService(database)
        self.queues = queues if queues is not None else QueueService(database)
        resolved_runner = runner or (factory.runner if factory is not None else None)
        resolved_home = towaflow_home or database.path.parent
        self.execution = execution or JobExecutionRuntime(
            database,
            agent_runtime=AgentRuntime(
                database, turns=turns, factory=factory, runner=resolved_runner, towaflow_home=resolved_home
            ),
            runner=resolved_runner,
            towaflow_home=resolved_home,
        )
        self._max_concurrent = max(1, int(max_concurrent)) if max_concurrent is not None else None
        self._limiter = limiter if limiter is not None else RunLimiter()
        self._lock = Lock()
        self._threads: dict[tuple[str, int], Thread] = {}
        # A Queue has at most one worker. `_active` says so under the lock (a thread that has decided to end is no
        # longer active, even while it is still returning).
        self._active: set[tuple[str, int]] = set()
        self._reserved: set[tuple[str, int]] = set()
        self._cancel: dict[tuple[str, int], Event] = {}
        self._closed = False  # set by request_shutdown(): no Queue or Job starts after it

    def _current_limit(self) -> int:
        if self._max_concurrent is not None:
            return self._max_concurrent
        with self.database.read() as session:
            return read_system_runtime(session)["max_concurrent_runs"]

    @contextmanager
    def reserve(self, workspace_name: str, queue_number: int) -> Iterator[None]:
        """Reserve a concurrency slot before marking the Queue running in DB; release it if start does not succeed."""
        key = (workspace_name, queue_number)
        run_key = ("queue", workspace_name, queue_number)
        limit = self._current_limit()
        reserved = False
        with self._lock:
            if not self._closed and key not in self._active and key not in self._reserved:
                if not self._limiter.try_acquire(run_key, limit=limit):
                    raise QueueConflict(
                        f"{limit} runs are already active; stop a Chat or Queue before starting another"
                    )
                self._reserved.add(key)
                reserved = True
        try:
            yield
        finally:
            if reserved:
                with self._lock:
                    self._reserved.discard(key)
                    if key not in self._active:
                        self._limiter.release(run_key)

    def recover(self) -> None:
        """Jobs left open by a previous daemon have no worker: close them as cancelled, stop their Queues."""
        with self.database.transaction() as session:
            interrupted = list(session.scalars(select(JobRow).where(JobRow.state.in_(_ACTIVE))))
            for job in interrupted:
                in_verifying = job.state == "verifying"
                transition_job(
                    session,
                    job,
                    expected=_ACTIVE,
                    to="cancelled",
                    exec_result=job.exec_result if in_verifying else "cancelled",
                    workflow_result="cancelled" if in_verifying else job.workflow_result,
                )
            for queue in session.scalars(select(QueueRow).where(QueueRow.state == "running")):
                stop_queue_in_session(queue)
            for job in interrupted:
                JobService.requeue_copy(session, job, who="runtime", client="runtime")

    def start(self, workspace_name: str, queue_number: int) -> None:
        key = (workspace_name, queue_number)
        run_key = ("queue", workspace_name, queue_number)
        limit = self._current_limit()
        with self._lock:
            if self._closed:
                return  # the daemon is stopping; recover() closes what a Queue left open at the next start
            if key in self._active:
                return
            if not self._limiter.try_acquire(run_key, limit=limit):
                raise QueueConflict(f"{limit} runs are already active; stop a Chat or Queue before starting another")
            self._active.add(key)
            thread = Thread(target=self._work, args=key, daemon=True)
            self._threads[key] = thread
            try:
                thread.start()
            except BaseException:
                self._active.discard(key)
                self._threads.pop(key, None)
                if key not in self._reserved:
                    self._limiter.release(run_key)
                raise
            event("queue", "Queue started", workspace=workspace_name, queue=queue_number)

    def _work(self, workspace_name: str, queue_number: int) -> None:
        """The Queue's worker thread: runs the loop, then leaves the Queue without a worker."""
        key = (workspace_name, queue_number)
        run_key = ("queue", workspace_name, queue_number)
        try:
            self._loop(workspace_name, queue_number)
        finally:
            with self._lock:
                self._active.discard(key)
                self._limiter.release(run_key)
                if self._threads.get(key) is current_thread():
                    del self._threads[key]  # finished threads are not kept

    def cancel(self, workspace_name: str, job_number: int) -> None:
        with self._lock:
            signal = self._cancel.get((workspace_name, job_number))
        if signal is not None:
            signal.set()

    def request_shutdown(self) -> None:
        """Start no more Queues or Jobs and cancel the running Jobs. Idempotent; does not wait."""
        with self._lock:
            self._closed = True
            for signal in self._cancel.values():
                signal.set()

    def wait_for_shutdown(self, deadline: float) -> list[str]:
        """Wait for the Queue threads until `deadline` (a time.monotonic() value), not a timeout per thread. Returns
        the Queues whose thread is still running, as `workspace/QUEUE#n`."""
        with self._lock:
            threads = list(self._threads.items())
        for _, thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        return [f"{workspace}/QUEUE#{number}" for (workspace, number), thread in threads if thread.is_alive()]

    def wait_idle(self, wait_sec: float = 30) -> list[str]:
        """Wait for the running Queue threads without stopping anything. Returns the Queues still running."""
        return self.wait_for_shutdown(time.monotonic() + wait_sec)

    def shutdown(self, wait_sec: float = 30) -> list[str]:
        """Both phases in one call, for a caller that has only the Queue worker."""
        self.request_shutdown()
        return self.wait_idle(wait_sec)

    def _loop(self, workspace_name: str, queue_number: int) -> None:
        while True:
            try:
                job = self.jobs.begin_next(workspace_name, queue_number)
            except (JobConflict, JobError):
                return  # the queue was stopped or deleted
            if job is None:
                return  # drained or stopped by preflight check
            key = (workspace_name, job.number)
            cancel = Event()
            with self._lock:
                self._cancel[key] = cancel
                if self._closed:
                    cancel.set()  # picked up while the daemon was stopping: it ends at once, as cancelled
            event("queue", "Job picked up", workspace=workspace_name, queue=queue_number, job=job.number)
            try:
                self._execute(workspace_name, job.number, cancel)
            finally:
                with self._lock:
                    self._cancel.pop(key, None)
            state = self.jobs.get(workspace_name, job.number).state
            if state != "completed":
                # `end_job` ended the Job and, in the same transaction, stopped the Queue and made the copy
                event(
                    "queue",
                    "Queue stopped",
                    level=logging.WARNING,
                    workspace=workspace_name,
                    queue=queue_number,
                    job=job.number,
                    job_state=state,
                )
                try:  # safety net: the invariant is that the Queue is stopped already
                    if self.queues.get(workspace_name, queue_number).state == "running":
                        self.queues.stop(workspace_name, queue_number)
                except QueueError:
                    pass  # stopped (or deleted) meanwhile
                return

    def _execute(self, workspace_name: str, job_number: int, cancel: Event) -> None:
        try:
            self.execution.execute(workspace_name, job_number, cancel=cancel)
        except (AgentRuntimeError, WorkflowRuntimeError):
            pass  # a preparation failure is already recorded; a Job cancelled before it began has nothing to record
        except Exception:  # a defect, not a configuration error: keep the traceback in the log
            logging.getLogger("towaflow.queue").exception("job %s #%s failed unexpectedly", workspace_name, job_number)
        try:  # whatever happened, a Job must not stay open without a worker
            current = self.jobs.get(workspace_name, job_number)
            if current.state in _ACTIVE:
                if current.state == "verifying":
                    self.jobs.finish(
                        workspace_name,
                        job_number,
                        state="failed",
                        exec_result=current.exec_result,
                        workflow_result="failed",
                    )
                else:
                    self.jobs.finish(workspace_name, job_number, state="failed", exec_result="error")
        except JobError:
            pass
