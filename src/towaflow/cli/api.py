"""The CLI's Web API client (docs/design/web-api.md): transport and error translation only."""

from __future__ import annotations

import json
from urllib.parse import quote, urlencode

from . import daemon_client
from .common import CliError, UsageError, default_home

NOT_RUNNING = "daemon is not running; start it with 'towaflow start'"


class Api:
    """Business operations go through the daemon's Web API v1; nothing here touches the Database."""

    def __init__(self, client: daemon_client.DaemonClient) -> None:
        self._client = client

    def request(self, method: str, path: str, body: dict | None = None, query: dict | None = None):
        if query:
            path += "?" + urlencode({k: v for k, v in query.items() if v is not None})
        try:
            return self._client.request(method, path, body)
        except daemon_client.DaemonError as exc:
            if exc.status == 0:
                raise CliError(NOT_RUNNING) from exc
            if exc.status == 401:
                raise CliError(
                    "the daemon rejected the start-up token; restart the daemon with 'towaflow restart'"
                ) from exc
            raise CliError(str(exc)) from exc

    def workspace_path(self, workspace: str, *parts: object) -> str:
        return "/workspaces/" + "/".join([quote(workspace, safe=""), *(str(part) for part in parts)]).rstrip("/")


def connect() -> Api:
    """The API of the running daemon; the CLI never starts one or falls back to the Database."""
    found = daemon_client.find(default_home())
    if found is None:
        raise CliError(NOT_RUNNING)
    return Api(found)


def require_workspace(args) -> str:
    workspace = getattr(args, "workspace", None)
    if not workspace:
        raise UsageError("workspace is required: use -p NAME")
    return workspace


def print_json(value) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=True))
