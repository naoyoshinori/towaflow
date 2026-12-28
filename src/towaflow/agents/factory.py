"""Choose the adapter of an Agent by its type."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Protocol

from ..execution.process_registry import ProcessRegistry
from ..execution.process_runner import ProcessRunner
from ..execution.turn_credentials import TurnCredentials
from .acp.adapter import DEFAULT_BACKGROUND_WAIT_TIMEOUT_SEC, AcpAdapter
from .acp.pool import AcpSessionPool
from .command import CommandAdapter
from .contract import AdapterError, AgentAdapter, AgentSpec

# Builds a new adapter for one turn from what the factory shares between turns.
AdapterBuilder = Callable[["AgentAdapterFactory"], AgentAdapter]


class _RuntimeSettingsProvider(Protocol):
    def get_runtime(self) -> Mapping[str, Any]: ...


def _command(factory: AgentAdapterFactory) -> AgentAdapter:
    return CommandAdapter(factory.runner)


def _acp(factory: AgentAdapterFactory) -> AgentAdapter:
    if factory.system_settings is not None:
        runtime = factory.system_settings.get_runtime()
        wait_timeout = float(runtime["background_wait_timeout_sec"])
    else:
        wait_timeout = float(DEFAULT_BACKGROUND_WAIT_TIMEOUT_SEC)
    return AcpAdapter(
        registry=factory.registry,
        pool=factory.acp_pool,
        env_policy=factory.acp_pool.env_policy,
        background_wait_timeout_sec=wait_timeout,
    )


class AgentAdapterFactory:
    """One adapter per turn, backed by a shared ``AcpSessionPool`` for persistent ACP sessions.

    Agent types are registered with a builder. The application composes one factory and gives it to the Chat and Job
    runtimes, so both resolve a type and share the ACP session pool the same way. The registry is internal: there is
    no loading of outside code.
    """

    def __init__(
        self,
        *,
        runner: ProcessRunner | None = None,
        registry: ProcessRegistry | None = None,
        credentials: TurnCredentials | None = None,
        acp_pool: AcpSessionPool | None = None,
        system_settings: _RuntimeSettingsProvider | None = None,
        defaults: bool = True,
    ):
        self.runner = runner
        self.registry = registry if registry is not None else (runner.registry if runner is not None else None)
        self.system_settings = system_settings
        env_policy = runner.env_policy if runner is not None else None
        self.acp_pool = (
            acp_pool
            if acp_pool is not None
            else AcpSessionPool(registry=self.registry, credentials=credentials, env_policy=env_policy)
        )
        self._builders: dict[str, AdapterBuilder] = {}
        if defaults:
            self.register("command", _command)
            self.register("acp", _acp)

    def register(self, agent_type: str, builder: AdapterBuilder) -> None:
        if agent_type in self._builders:
            raise ValueError(f"Agent type {agent_type!r} is already registered")
        self._builders[agent_type] = builder

    @property
    def types(self) -> tuple[str, ...]:
        return tuple(self._builders)

    def create(self, agent: AgentSpec) -> AgentAdapter:
        builder = self._builders.get(agent.type)
        if builder is None:
            raise AdapterError(f"Agent {agent.name!r}: unsupported Agent type {agent.type!r}")
        return builder(self)
