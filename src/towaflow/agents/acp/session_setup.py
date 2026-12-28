"""Starting an ACP session: the Agent's session settings, the capabilities it reports and the MCP server it is given."""

from __future__ import annotations

import logging
import re
from typing import Any

from ...infra.logs import event as log
from .backend import towaflow_mcp_server
from .client import AcpCancelledError, AcpError, AcpProtocolError

__all__ = [
    "AUTH_REQUIRED_CODE",
    "apply_session_config",
    "towaflow_mcp_server",
    "supports_close",
    "supports_load",
    "supports_resume",
    "with_sign_in_hint",
]

AUTH_REQUIRED_CODE = -32000  # ACP's "Authentication required"
_AUTH_WORDS = re.compile(r"\bauth|log ?in\b|sign ?in\b|credential|api key|unauthori[sz]ed", re.IGNORECASE)


def _allowed_values(option: dict) -> list | None:
    """The values a configuration option accepts (flat or grouped choices), or None when it lists none."""
    choices = option.get("options")
    if not isinstance(choices, list):
        return None
    values: list = []
    for item in choices:
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("options"), list):
            values.extend(inner.get("value") for inner in item["options"] if isinstance(inner, dict))
        else:
            values.append(item.get("value"))
    return values


def apply_session_config(
    client: Any,
    response: Any,
    session_id: str,
    config: dict,
    owner: str,
    *,
    timeout: float,
    new_session: bool,
    cancel: Any = None,
) -> dict[str, Any]:
    """Set the Agent's session settings from ``response`` (what session/new, resume or load answered).

    Returns the updated ``{"configOptions": ..., "modes": ...}`` dict so a persistent session can reapply changes if
    the Agent's ``session_settings`` is edited between turns.
    """
    response = response if isinstance(response, dict) else {}
    options = [dict(item) for item in response.get("configOptions") or [] if isinstance(item, dict)]
    modes = dict(response["modes"]) if isinstance(response.get("modes"), dict) else None
    if not options and modes is None:
        if new_session:
            raise AcpProtocolError(f"{owner}: the ACP Agent reports no settings, so session_settings cannot be applied")
        log(
            "agent",
            "resumed ACP session reports no settings; session_settings not applied again",
            level=logging.WARNING,
        )
        return {"configOptions": [], "modes": None}

    def refuse(key: str, why: str) -> AcpProtocolError:
        return AcpProtocolError(f"{owner}: session_settings {key!r} {why}")

    def _call(method: str, params: dict[str, Any]) -> Any:
        if cancel is not None:
            return client.call(method, params, timeout=timeout, cancel=cancel)
        return client.call(method, params, timeout=timeout)

    for key, desired in config.items():
        option = next((item for item in options if (item.get("id") or item.get("configId")) == key), None)
        if option is not None:
            if option.get("type") == "boolean":
                if not isinstance(desired, bool):
                    raise refuse(key, "must be true or false")
            else:
                allowed = _allowed_values(option)
                if allowed is not None and desired not in allowed:
                    raise refuse(key, f"must be one of: {', '.join(str(value) for value in allowed)}")
            if option.get("currentValue") != desired:
                try:
                    result = _call(
                        "session/set_config_option", {"sessionId": session_id, "configId": key, "value": desired}
                    )
                except AcpCancelledError:
                    raise
                except AcpError as exc:
                    raise refuse(key, f"was refused by the Agent: {exc}") from exc
                if isinstance(result, dict) and isinstance(result.get("configOptions"), list):
                    options = [dict(item) for item in result["configOptions"] if isinstance(item, dict)]
                else:
                    option["currentValue"] = desired
        elif key == "mode" and modes is not None:
            available = [item.get("id") for item in modes.get("availableModes") or [] if isinstance(item, dict)]
            if desired not in available:
                raise refuse(key, f"must be one of: {', '.join(str(value) for value in available)}")
            if modes.get("currentModeId") != desired:
                try:
                    _call("session/set_mode", {"sessionId": session_id, "modeId": desired})
                except AcpCancelledError:
                    raise
                except AcpError as exc:
                    raise refuse(key, f"was refused by the Agent: {exc}") from exc
                modes["currentModeId"] = desired
        else:
            raise refuse(key, "is not supported by this Agent")
    return {"configOptions": options, "modes": modes}


def _has_session_capability(capabilities: dict, key: str) -> bool:
    if not isinstance(capabilities, dict):
        return False
    session_caps = capabilities.get("sessionCapabilities") or capabilities.get("session_capabilities")
    if not isinstance(session_caps, dict) or key not in session_caps:
        return False
    value = session_caps[key]
    return value is not None and value is not False


def supports_resume(capabilities: dict) -> bool:
    return _has_session_capability(capabilities, "resume")


def supports_load(capabilities: dict) -> bool:
    if isinstance(capabilities, dict) and (capabilities.get("loadSession") or capabilities.get("load_session")):
        return True
    return _has_session_capability(capabilities, "load")


def supports_close(capabilities: dict) -> bool:
    return _has_session_capability(capabilities, "close")


def with_sign_in_hint(message: str, code: int | None, auth_methods: list, *, container: bool = False) -> str:
    """The message of a failure, with what the person can do when the Agent says it is not signed in."""
    if code != AUTH_REQUIRED_CODE and not _AUTH_WORDS.search(message):
        return message
    names = [str(m["name"]) for m in auth_methods if isinstance(m, dict) and m.get("name")]
    offered = f" It offers: {'; '.join(names[:6])}." if names else ""
    if container:
        return (
            f"{message}\nThe ACP Agent is not signed in.{offered} Configure the provider API key environment "
            "variable or mount persistent authentication credentials in the Workspace's Container Profile, "
            "then send the message again."
        )
    return (
        f"{message}\nThe ACP Agent is not signed in.{offered} Sign in with the Agent's own command on the machine "
        "that runs TowaFlow (as the same operating-system user), then send the message again."
    )
