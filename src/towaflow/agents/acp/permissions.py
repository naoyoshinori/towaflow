"""Answering what an ACP Agent asks of the Client during a turn (permission requests, questions, unknown methods)."""

from __future__ import annotations

import logging
import threading
from typing import Any

from ..contract import AgentEvent, AgentProtocolRequest, TurnObserver
from .backend import AcpTransportBackend
from .client import AcpError
from .mapper import AcpTurnState
import contextlib


def handle_agent_request(
    client: AcpTransportBackend,
    lock: threading.Lock,
    state: AcpTurnState,
    msg: dict[str, Any],
    observer: TurnObserver,
    cancel: threading.Event | None = None,
) -> None:
    """Shared Agent-to-Client request handler (permission requests, elicitation forms, and unsupported methods)."""
    with lock:
        req = state.feed_request(msg)
    if req is None:
        try:
            if msg.get("method") == "elicitation/create":
                client.send_result(msg["id"], {"action": "decline"})
            else:
                client.send_error(msg["id"], -32601, f"Method not supported: {msg.get('method')}")
        except AcpError:
            pass
        return
    if cancel is not None and cancel.is_set():
        with lock:
            state.pending.pop(req.external_id, None)
        _decline_request(client, msg["id"], req.kind)
        return
    if req.kind == "permission" and _auto_approve(client, lock, state, msg, req, observer):
        return
    try:
        observer.event(AgentEvent("agent.request.asked", {"external_id": req.external_id, **req.payload}))
    except Exception:
        logging.getLogger("towaflow.agent").exception("an Agent turn observer failed")
    try:
        observer.request_asked(req)
    except Exception:
        logging.getLogger("towaflow.agent").exception("an ACP request could not be recorded")
        with lock:
            state.pending.pop(req.external_id, None)
        _decline_request(client, msg["id"], req.kind)


def _decline_request(client: AcpTransportBackend, rpc_id: Any, kind: str) -> None:
    try:
        if kind == "question":
            client.send_result(rpc_id, {"action": "decline"})
        else:
            client.send_result(rpc_id, {"outcome": {"outcome": "cancelled"}})
    except AcpError:
        pass


def _auto_approve(
    client: AcpTransportBackend,
    lock: threading.Lock,
    state: AcpTurnState,
    msg: dict[str, Any],
    req: AgentProtocolRequest,
    observer: TurnObserver,
) -> bool:
    with lock:
        pending = state.pending.get(req.external_id)
    option_id = pending[2].get("once") if pending is not None else None
    if option_id is None:
        logging.getLogger("towaflow.agent").debug(
            "ACP permission request offers no allow_once option; skipping auto-approval"
        )
        return False
    try:
        rule = observer.auto_approve(req)
    except Exception:
        logging.getLogger("towaflow.agent").exception("the automatic approval of an ACP request failed")
        return False
    if rule is None:
        return False
    with lock:
        state.pending.pop(req.external_id, None)
    with contextlib.suppress(AcpError):
        client.send_result(msg["id"], {"outcome": {"outcome": "selected", "optionId": option_id}})
    return True
