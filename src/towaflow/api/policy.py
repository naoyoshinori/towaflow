"""Who may call which route: the one place that says what a route needs.

`required(method, path)` answers for the URL path, whether it is a concrete request path (`/api/v1/workspaces/alpha/
tasks`) or an OpenAPI template (`/api/v1/workspaces/{workspace_name}/tasks`): only the segments' names and the method
count. The middleware enforces it and the OpenAPI document publishes it as `x-permission`, so the two cannot drift
apart. Route access across every OpenAPI operation is verified in tests/scenarios/backend/test_authentication.py.
"""

from __future__ import annotations

API_PREFIX = "/api/v1"
WORKSPACES_PREFIX = f"{API_PREFIX}/workspaces/"

READ_METHODS = ("GET", "HEAD")


def required(method: str, path: str) -> str | None:
    """What role a credential must hold for this request (``viewer``, ``user``, ``admin``), or None when any
    authenticated caller may use it.

    * ``viewer``: read-only inside allowed Workspaces, plus read-only on ``knowledge``, ``agent-presets``,
      ``agent-tools`` (summaries unless ``admin``), ``client-preferences``, and listing allowed Workspaces.
    * ``user``: all mutations inside allowed Workspaces, plus mutating ``knowledge``, ``agent-presets``, and
      ``client-preferences``.
    * ``admin``: creating Workspaces, mutating/probing/previewing ``agent-tools``, ``system/settings/*``, ``audit``,
      and ``tokens``.
    """
    method = method.upper()
    reading = method in READ_METHODS
    segments = path.split("/")[3:]
    if not segments:
        return None
    if segments[0] in {"tokens", "audit"}:
        return "admin"
    if len(segments) >= 3 and segments[:2] == ["system", "settings"]:
        return "admin"
    if segments[0] in {"agent-tools", "container-profiles"}:
        return "viewer" if reading else "admin"
    if segments[0] in {"agent-presets", "knowledge", "client-preferences"}:
        return "viewer" if reading else "user"
    if segments[0] == "workspaces":
        if len(segments) == 1:
            return "viewer" if reading else "admin"
        if len(segments) == 2 and segments[1] == "probe-agent":
            return "admin"
        if len(segments) >= 3 and segments[2] in {"probe-agent", "container"}:
            return "admin"
        return "viewer" if reading else "user"
    return None


def workspace_name_in_path(path: str) -> str | None:
    """The Workspace a path is about (`/api/v1/workspaces/<name>/...`), or None for a path that is about no
    Workspace."""
    if not path.startswith(WORKSPACES_PREFIX):
        return None
    candidate = path[len(WORKSPACES_PREFIX) :].split("/", 1)[0] or None
    if candidate == "probe-agent":
        return None
    return candidate
