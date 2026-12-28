"""A scripted stand-in for an ACP CLI over stdio JSON-RPC 2.0, used by the ACP adapter tests.

What the server advertises and does on each turn is configured by the JSON file in `FAKE_ACP_SCENARIO`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
import contextlib


def send(payload: dict[str, Any]) -> None:
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def read_lines(inbox: list[dict[str, Any]], cond: threading.Condition) -> None:
    for raw in sys.stdin:
        text = raw.strip()
        if not text:
            continue
        try:
            msg = json.loads(text)
        except ValueError:
            continue
        with cond:
            inbox.append(msg)
            cond.notify_all()
    with cond:
        inbox.append({"_eof": True})
        cond.notify_all()


def main() -> int:
    scenario_path = os.environ.get("FAKE_ACP_SCENARIO")
    scenario: dict[str, Any] = json.loads(Path(scenario_path).read_text(encoding="utf-8")) if scenario_path else {}
    record_path = os.environ.get("FAKE_ACP_RECORD")
    if record_path:
        Path(record_path).write_text(
            json.dumps(
                {
                    "argv": sys.argv,
                    "cwd": os.getcwd(),
                    "has_launch_token": "TOWAFLOW_LAUNCH_TOKEN" in os.environ,
                }
            ),
            encoding="utf-8",
        )

    calls_path = os.environ.get("FAKE_ACP_CALLS")

    def log_call(method: str, **params: Any) -> None:
        """Append the RPC methods the server received, so a test can see initialize / new / resume / load / prompt."""
        if calls_path:
            with open(calls_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"method": method, "params": params}, ensure_ascii=False) + "\n")

    inbox: list[dict[str, Any]] = []
    cond = threading.Condition()
    threading.Thread(target=read_lines, args=(inbox, cond), daemon=True).start()

    session_id = scenario.get("session_id", "acp_ses_0001")
    known_sessions = set(scenario.get("known_sessions", [session_id]))
    cancelled = threading.Event()
    resumed_in_process = False  # this process continued a session (resume / load): `resume_steps` then apply
    turn_index = 0
    bg_procs: list[subprocess.Popen] = []
    mcp_env: dict[str, str] = {}

    def pop_message(predicate=None, timeout: float | None = None):
        deadline = None if timeout is None else time.monotonic() + timeout
        with cond:
            while True:
                for idx, item in enumerate(inbox):
                    if item.get("_eof"):
                        return item
                    if item.get("method") == "session/cancel":
                        cancelled.set()
                        inbox.pop(idx)
                        continue
                    if predicate is None or predicate(item):
                        return inbox.pop(idx)
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        return None
                    cond.wait(rem)
                else:
                    cond.wait()

    while True:
        msg = pop_message()
        if msg is None or msg.get("_eof"):
            return 0
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}

        if method in (
            "initialize",
            "session/new",
            "session/resume",
            "session/load",
            "session/prompt",
            "session/set_mode",
            "session/set_config_option",
            "session/close",
        ):
            log_call(
                method,
                **{
                    k: v
                    for k, v in params.items()
                    if k
                    in ("cwd", "sessionId", "clientCapabilities", "mcpServers", "modeId", "configId", "value", "prompt")
                },
            )
        if method == "initialize":
            caps = scenario.get("capabilities", {"loadSession": True, "sessionCapabilities": {"resume": {}}})
            send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": scenario.get("protocolVersion", 1),
                        "agentCapabilities": caps,
                        "agentInfo": {"name": "Fake ACP", "version": "1.0.0"},
                        "authMethods": scenario.get("authMethods", []),
                    },
                }
            )
        elif method == "session/new":
            for server in params.get("mcpServers") or []:
                if isinstance(server, dict) and server.get("name") == "towaflow":
                    mcp_env = {e["name"]: e["value"] for e in server.get("env") or [] if isinstance(e, dict)}
            if scenario.get("auth_error"):
                send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": "authentication required"}})
            else:
                known_sessions.add(session_id)
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"sessionId": session_id, **scenario.get("session_extra", {})},
                    }
                )
        elif method == "session/close":
            send({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "session/set_mode":
            if "set_mode_error" in scenario:
                send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": scenario["set_mode_error"]}})
            else:
                send({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "session/set_config_option":
            if "set_config_error" in scenario:
                send(
                    {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": scenario["set_config_error"]}}
                )
            else:
                # the answer lists every option again; a scenario can make one option depend on another
                chosen = {params.get("configId"): params.get("value")}
                options = [
                    {**option, "currentValue": chosen.get(option.get("id"), option.get("currentValue"))}
                    for option in scenario.get("session_extra", {}).get("configOptions", [])
                ]
                send({"jsonrpc": "2.0", "id": req_id, "result": {"configOptions": options}})
        elif method == "session/resume":
            sid = params.get("sessionId")
            resumed_in_process = True
            for server in params.get("mcpServers") or []:
                if isinstance(server, dict) and server.get("name") == "towaflow":
                    mcp_env = {e["name"]: e["value"] for e in server.get("env") or [] if isinstance(e, dict)}
            if sid not in known_sessions:
                send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": f"unknown session {sid}"}})
            else:
                send({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": sid, **scenario.get("resume_extra", {})}})
        elif method == "session/load":
            sid = params.get("sessionId")
            resumed_in_process = True
            for server in params.get("mcpServers") or []:
                if isinstance(server, dict) and server.get("name") == "towaflow":
                    mcp_env = {e["name"]: e["value"] for e in server.get("env") or [] if isinstance(e, dict)}
            for text in scenario.get("replay_assistant_texts", []):
                send(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {
                            "sessionId": sid,
                            "update": {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": text},
                            },
                        },
                    }
                )
            send({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": sid, **scenario.get("resume_extra", {})}})
        elif method == "session/prompt":
            sid = params.get("sessionId")
            if not isinstance(sid, str) or sid not in known_sessions:
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32603, "message": f"trajectory not found: {sid}"},
                    }
                )
                continue
            user_text = (params.get("prompt") or [{}])[0].get("text", "")
            # Echo user prompt like real agy acp does
            send(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "user_message_chunk",
                            "content": {"type": "text", "text": user_text},
                        },
                    },
                }
            )
            turn_steps = scenario.get("turn_steps")
            if resumed_in_process and "resume_steps" in scenario:
                steps = scenario["resume_steps"]
            elif isinstance(turn_steps, list) and turn_steps:
                steps = turn_steps[min(turn_index, len(turn_steps) - 1)]
            else:
                steps = scenario.get("steps", [])
            turn_index += 1
            cancelled.clear()
            stop_reason = run_steps(sid, user_text, steps, pop_message, cancelled, bg_procs=bg_procs, mcp_env=mcp_env)
            if stop_reason is not None:
                send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": stop_reason}})
            else:
                send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": "scripted prompt failure"}})


def session_info(sid: str, title: Any) -> dict[str, Any]:
    update = {"sessionUpdate": "session_info_update", "title": title}
    return {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": update}}


def run_steps(
    sid: str,
    user_text: str,
    steps: list[dict[str, Any]],
    pop_message,
    cancelled: threading.Event,
    *,
    bg_procs: list[subprocess.Popen] | None = None,
    mcp_env: dict[str, str] | None = None,
) -> str | None:
    if bg_procs is None:
        bg_procs = []
    if mcp_env is None:
        mcp_env = {}
    for step in steps:
        if cancelled.is_set():
            return "cancelled"
        if "sleep" in step:
            deadline = time.monotonic() + float(step["sleep"])
            while time.monotonic() < deadline:
                pop_message(lambda _m: False, timeout=0.05)
                if cancelled.is_set():
                    return "cancelled"
        elif "spawn_bg" in step:
            cfg = step["spawn_bg"] if isinstance(step["spawn_bg"], dict) else {}
            secs = float(cfg.get("seconds", 60))
            detached = bool(cfg.get("detached", False))
            proc = subprocess.Popen(
                [sys.executable, "-c", f"import time; time.sleep({secs})"],
                start_new_session=detached,
            )
            bg_procs.append(proc)
            Path(cfg.get("pid_file", "bg_pid.json")).write_text(
                json.dumps({"agent_pid": os.getpid(), "bg_pid": proc.pid}), encoding="utf-8"
            )
        elif "kill_bg" in step:
            for proc in list(bg_procs):
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    with contextlib.suppress(Exception):
                        proc.kill()
            bg_procs.clear()
        elif "check_bg" in step:
            alive_count = sum(1 for proc in bg_procs if proc.poll() is None)
            send(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": f"[bg_alive:{alive_count}]"},
                        },
                    },
                }
            )
        elif "call_mcp_tasks" in step:
            import urllib.error
            import urllib.request

            url = mcp_env.get("TOWAFLOW_TURN_URL", "")
            token = mcp_env.get("TOWAFLOW_TURN_TOKEN", "")
            req = urllib.request.Request(
                f"{url}/api/v1/agent-turn/tasks",
                headers={"Authorization": f"Bearer {token}"},
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    status = resp.status
            except urllib.error.HTTPError as err:
                status = err.code
            send(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": f"[mcp_tasks:{status}]"},
                        },
                    },
                }
            )
        elif "call_mcp_knowledge" in step:
            import urllib.error
            import urllib.request

            url = mcp_env.get("TOWAFLOW_TURN_URL", "")
            token = mcp_env.get("TOWAFLOW_TURN_TOKEN", "")
            payload = json.dumps(step["call_mcp_knowledge"]).encode("utf-8")
            req = urllib.request.Request(
                f"{url}/api/v1/agent-turn/knowledge",
                data=payload,
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    status = resp.status
            except urllib.error.HTTPError as err:
                status = err.code
            send(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": f"[mcp_knowledge:{status}]"},
                        },
                    },
                }
            )
        elif "spawn_hang" in step:
            # a child and a grandchild that outlive a polite stop: the Daemon must end the whole process group
            child = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    "import subprocess, sys, time\n"
                    "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
                    "print(g.pid, flush=True)\ntime.sleep(600)",
                ],
                stdout=subprocess.PIPE,
                text=True,
            )
            assert child.stdout is not None
            grandchild = int(child.stdout.readline())
            Path("pids.json").write_text(
                json.dumps({"agent": [os.getpid()], "child": [child.pid], "grandchild": [grandchild]}),
                encoding="utf-8",
            )
            Path("started").write_text("1", encoding="utf-8")
            while not cancelled.is_set():
                pop_message(lambda _m: False, timeout=0.05)
            return "cancelled"
        elif "thought" in step:
            send(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "agent_thought_chunk",
                            "content": {"type": "text", "text": step["thought"]},
                        },
                    },
                }
            )
        elif "title" in step and "tool" not in step:  # the Agent names the session: a string, or null for "none yet"
            send(session_info(sid, step["title"]))
        elif "text" in step:
            text = step["text"].replace("{{user}}", user_text)
            send(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}},
                    },
                }
            )
        elif "tool" in step:
            t = step["tool"]
            send(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": t.get("update", "tool_call"),
                            "toolCallId": t["id"],
                            "name": t.get("name", "run_command"),
                            "kind": t.get("kind", "execute"),
                            "status": t.get("status", "in_progress"),
                            "title": t.get("title", "cmd"),
                            **{key: t[key] for key in ("rawInput", "rawOutput") if key in t},
                        },
                    },
                }
            )
        elif "permissions" in step:  # several requests at once, answered in the order given
            asked = step["permissions"]
            for p in asked:
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": p["id"],
                        "method": "session/request_permission",
                        "params": {
                            "sessionId": sid,
                            "toolCall": p.get(
                                "toolCall",
                                {
                                    "toolCallId": p["id"],
                                    "kind": "execute",
                                    "title": "ls",
                                    "rawInput": {"command": "ls"},
                                },
                            ),
                            "options": [
                                {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                                {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
                            ],
                        },
                    }
                )
            for p in asked:
                reply = pop_message(lambda m, rid=p["id"]: "id" in m and m["id"] == rid and "method" not in m)
                if reply is None or reply.get("_eof"):
                    return "cancelled"
                outcome = (reply.get("result") or {}).get("outcome") or {}
                if outcome.get("outcome") == "cancelled":
                    return "cancelled"
                send(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {
                            "sessionId": sid,
                            "update": {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": f"[perm:{p['id']}:{outcome.get('optionId')}]"},
                            },
                        },
                    }
                )
        elif "permission" in step:
            p = step["permission"]
            rpc_id = p.get("id", "1")
            send(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "method": "session/request_permission",
                    "params": {
                        "sessionId": sid,
                        "toolCall": p.get(
                            "toolCall",
                            {
                                "toolCallId": "c1",
                                "name": "run_command",
                                "kind": "execute",
                                "title": "ls",
                                "rawInput": {"command": "ls"},  # a command is read from the structured input only
                            },
                        ),
                        "options": p.get(
                            "options",
                            [
                                {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                                {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
                            ],
                        ),
                    },
                }
            )
            reply = pop_message(lambda m, rid=rpc_id: "id" in m and m["id"] == rid and "method" not in m)
            if reply is None or reply.get("_eof"):
                return "cancelled"
            outcome = (reply.get("result") or {}).get("outcome") or {}
            if outcome.get("outcome") == "cancelled":
                return "cancelled"
            send(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": f"[perm:{outcome.get('optionId')}]"},
                        },
                    },
                }
            )
        elif "elicitation" in step:
            e = step["elicitation"]
            rpc_id = e.get("id", "e1")
            send(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "method": "elicitation/create",
                    "params": {
                        "sessionId": sid,
                        "mode": e.get("mode", "form"),
                        "message": e.get("message", "The agent has a question."),
                        "requestedSchema": e.get("schema"),
                    },
                }
            )
            reply = pop_message(lambda m, rid=rpc_id: "id" in m and m["id"] == rid and "method" not in m)
            if reply is None or reply.get("_eof"):
                return "cancelled"
            result = reply.get("result") or {}
            if result.get("action") == "cancel":
                return "cancelled"
            send(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {
                                "type": "text",
                                "text": f"[elicit:{json.dumps(result, sort_keys=True, separators=(',', ':'))}]",
                            },
                        },
                    },
                }
            )
        elif "client_request" in step:
            cr = step["client_request"]
            rpc_id = cr.get("id", "req_unadvertised")
            send({"jsonrpc": "2.0", "id": rpc_id, "method": cr["method"], "params": cr.get("params", {})})
            reply = pop_message(lambda m, rid=rpc_id: "id" in m and m["id"] == rid and "method" not in m)
            if reply is None or reply.get("_eof"):
                return "cancelled"
            code = (reply.get("error") or {}).get("code")
            send(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": f"[client_err:{code}]"},
                        },
                    },
                }
            )
        elif "error" in step:
            return None
        elif "exit" in step:
            os._exit(int(step["exit"]))
    return "end_turn"


if __name__ == "__main__":
    raise SystemExit(main())
