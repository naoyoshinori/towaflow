"""System settings and generic client-preferences routes."""

from __future__ import annotations

from dataclasses import asdict

from fastapi import FastAPI, Request, Response

from ..services.client_preferences import ClientPreferenceService
from ..services.agent_tools import AgentToolService
from ..services.workflows import WorkflowService
from ..services.system_settings import SystemSettingsError, SystemSettingsService
from .authentication import actor
from .schemas import (
    ClientPreferencesResponse,
    ClientPreferencesUpdate,
    SystemRetrySettingsPatch,
    SystemRetrySettingsPut,
    SystemRetrySettingsResponse,
    SystemRuntimeSettingsPatch,
    SystemRuntimeSettingsPut,
    SystemRuntimeSettingsResponse,
)


def register_settings_routes(
    app: FastAPI,
    *,
    agent_tools: AgentToolService | None,
    workflows: WorkflowService | None,
    system_settings: SystemSettingsService | None,
    client_preferences: ClientPreferenceService | None = None,
) -> None:
    _ = (agent_tools, workflows)

    if system_settings is not None:

        @app.get(
            "/api/v1/system/settings/runtime",
            response_model=SystemRuntimeSettingsResponse,
            operation_id="getSystemRuntimeSettings",
        )
        def get_system_runtime_settings():
            return system_settings.get_runtime()

        @app.patch(
            "/api/v1/system/settings/runtime",
            response_model=SystemRuntimeSettingsResponse,
            operation_id="patchSystemRuntimeSettings",
        )
        def patch_system_runtime_settings(body: SystemRuntimeSettingsPatch, request: Request):
            values = body.model_dump(exclude_unset=True)
            if not values:
                raise SystemSettingsError("at least one runtime setting is required")
            return system_settings.set_runtime(values, replace=False, who=actor(request), client="web-api")

        @app.put(
            "/api/v1/system/settings/runtime",
            response_model=SystemRuntimeSettingsResponse,
            operation_id="replaceSystemRuntimeSettings",
        )
        def replace_system_runtime_settings(body: SystemRuntimeSettingsPut, request: Request):
            return system_settings.set_runtime(body.model_dump(), replace=True, who=actor(request), client="web-api")

        @app.get(
            "/api/v1/system/settings/retry",
            response_model=SystemRetrySettingsResponse,
            operation_id="getSystemRetrySettings",
        )
        def get_system_retry_settings():
            return system_settings.get_retry()

        @app.patch(
            "/api/v1/system/settings/retry",
            response_model=SystemRetrySettingsResponse,
            operation_id="patchSystemRetrySettings",
        )
        def patch_system_retry_settings(body: SystemRetrySettingsPatch, request: Request):
            values = body.model_dump(exclude_unset=True)
            if not values:
                raise SystemSettingsError("at least one retry setting is required")
            return system_settings.set_retry(values, replace=False, who=actor(request), client="web-api")

        @app.put(
            "/api/v1/system/settings/retry",
            response_model=SystemRetrySettingsResponse,
            operation_id="replaceSystemRetrySettings",
        )
        def replace_system_retry_settings(body: SystemRetrySettingsPut, request: Request):
            return system_settings.set_retry(body.model_dump(), replace=True, who=actor(request), client="web-api")

    if client_preferences is not None:

        @app.get(
            "/api/v1/client-preferences/{namespace}",
            response_model=ClientPreferencesResponse,
            operation_id="getClientPreferences",
        )
        def get_client_preferences(namespace: str):
            return asdict(client_preferences.get_namespace(namespace))

        @app.patch(
            "/api/v1/client-preferences/{namespace}",
            response_model=ClientPreferencesResponse,
            operation_id="patchClientPreferences",
        )
        def patch_client_preferences(namespace: str, body: ClientPreferencesUpdate, request: Request):
            return asdict(
                client_preferences.patch_namespace(namespace, body.values, who=actor(request), client="web-api")
            )

        @app.put(
            "/api/v1/client-preferences/{namespace}",
            response_model=ClientPreferencesResponse,
            operation_id="replaceClientPreferences",
        )
        def replace_client_preferences(namespace: str, body: ClientPreferencesUpdate, request: Request):
            return asdict(
                client_preferences.put_namespace(namespace, body.values, who=actor(request), client="web-api")
            )

        @app.delete(
            "/api/v1/client-preferences/{namespace}/{key}",
            status_code=204,
            operation_id="deleteClientPreferenceKey",
        )
        def delete_client_preference_key(namespace: str, key: str, request: Request):
            client_preferences.delete_key(namespace, key, who=actor(request), client="web-api")
            return Response(status_code=204)
