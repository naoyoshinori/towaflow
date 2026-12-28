"""Default AgentAdapterFactory composition for runtime callers."""

from __future__ import annotations

from ..agents.factory import AgentAdapterFactory
from ..database import Database
from ..services.system_settings import SystemSettingsService
from ..execution.process_registry import ProcessRegistry
from ..execution.process_runner import ProcessRunner
from ..execution.turn_credentials import TurnCredentials


def default_factory(
    database: Database,
    runner: ProcessRunner | None = None,
    credentials: TurnCredentials | None = None,
) -> AgentAdapterFactory:
    """The factory a runtime builds for itself: its processes are recorded in the Database."""
    registry = ProcessRegistry(database)
    return AgentAdapterFactory(
        runner=runner or ProcessRunner(registry=registry),
        registry=registry,
        credentials=credentials,
        system_settings=SystemSettingsService(database),
    )
