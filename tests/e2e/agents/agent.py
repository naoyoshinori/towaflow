"""A dummy Command Agent for the end-to-end tests: it needs no model, no key and no network.

Usage: agent.py MODE [PROMPT]
The Job's prompt is not parsed; each scenario registers an Agent with the mode it needs. Every mode runs in the
Queue's work directory (the Agent's cwd) and records the processes it starts in ``pids.json`` there.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


def record(**pids: int) -> None:
    path = Path("pids.json")
    known = json.loads(path.read_text()) if path.exists() else {}
    known.update({name: [*known.get(name, []), pid] for name, pid in pids.items()})
    path.write_text(json.dumps(known))


def main(mode: str, prompt: str) -> int:
    if mode == "ok":
        Path("feature.txt").write_text("done\n")
        print("feature written")
        return 0
    if mode == "fail":
        print("the Agent could not do it", file=sys.stderr)
        return 3
    if mode == "hang":  # a process tree: this process, a child in its group, and a grandchild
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
        record(agent=os.getpid(), child=child.pid, grandchild=grandchild)
        Path("started").write_text("1")
        time.sleep(600)
        return 0
    if mode == "echo":  # a reply that shows what the Agent was given
        print(f"echo: {prompt}")
        return 0
    if mode == "cwd":  # the directory the Agent runs in
        print(os.getcwd())
        return 0
    if mode == "wait":  # answers once the scenario creates ``release`` in the work directory (at most 60 seconds)
        for _ in range(1200):
            if Path("release").exists():
                break
            time.sleep(0.05)
        print("released")
        return 0
    if mode == "stream":  # writes a first part at once, the rest once ``release`` exists (at most 60 seconds)
        print("part one", flush=True)
        for _ in range(1200):
            if Path("release").exists():
                break
            time.sleep(0.05)
        print("part two")
        return 0
    if mode == "big":  # more output than TowaFlow keeps (5 MiB)
        sys.stdout.write("x" * (6 * 1024 * 1024))
        return 0
    if mode == "session":  # given {{ session_id }}: it shows the session ID it received
        print(f"session {prompt}")
        return 0
    if mode.startswith("mcp-"):  # an Agent that talks to `towaflow mcp` through the MCP SDK, as a real Agent CLI does
        return mcp_agent(mode)
    print(f"unknown mode {mode!r}", file=sys.stderr)
    return 2


def mcp_agent(mode: str) -> int:
    """Calls `towaflow mcp` over stdio for Task and Knowledge tool tests."""
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {k: v for k, v in os.environ.items() if k.startswith("TOWAFLOW_") or k == "PYTHONPATH"}
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "towaflow", "mcp"],
        env=env,
    )

    async def call(session, name, arguments):
        result = await session.call_tool(name, arguments)
        text = "".join(getattr(part, "text", "") for part in result.content)
        return f"ERROR {text}" if result.is_error else text

    async def run() -> int:
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            Path("tools.json").write_text(json.dumps(sorted(tool.name for tool in (await session.list_tools()).tools)))
            if mode == "mcp-work":
                print("tools:", ",".join(sorted(tool.name for tool in (await session.list_tools()).tools)))
                task_created = await call(session, "task_create", {"title": "Agent task", "content": "Do it"})
                print("task:", task_created)
                task_num = int(task_created.split("#")[1].split()[0])
                print("task_list:", (await call(session, "task_list", {"q": "Agent"})).replace("\n", " | "))
                print("task_get:", (await call(session, "task_get", {"task_number": task_num})).replace("\n", " | "))
                print(
                    "task_update:",
                    (
                        await call(
                            session,
                            "task_update",
                            {"task_number": task_num, "expected_version": 1, "status": "in_progress"},
                        )
                    ).replace("\n", " | "),
                )
                print(
                    "task_stale:",
                    (
                        await call(
                            session,
                            "task_update",
                            {"task_number": task_num, "expected_version": 1, "status": "done"},
                        )
                    ).replace("\n", " | "),
                )
                made = await call(
                    session, "knowledge_create", {"type": "instruction", "title": "Agent proc", "content": "Steps"}
                )
                print("made:", made)
                kid = int(made.split("#")[1].split()[0])
                await call(session, "knowledge_create", {"type": "note", "title": "Agent note two", "content": "More"})
                print(
                    "list:",
                    (await call(session, "knowledge_list", {"types": ["instruction"], "q": "Agent"})).replace(
                        "\n", " | "
                    ),
                )
                print("get:", (await call(session, "knowledge_get", {"knowledge_id": kid})).replace("\n", " | "))
                print(
                    "k_update:",
                    (
                        await call(
                            session,
                            "knowledge_update",
                            {"knowledge_id": kid, "expected_version": 1, "content": "Updated steps"},
                        )
                    ).replace("\n", " | "),
                )
                print(
                    "k_stale:",
                    (
                        await call(
                            session,
                            "knowledge_update",
                            {"knowledge_id": kid, "expected_version": 1, "title": "Race"},
                        )
                    ).replace("\n", " | "),
                )
                print(
                    "bad:",
                    (await call(session, "knowledge_create", {"type": "bogus", "title": "x", "content": "y"})).replace(
                        "\n", " | "
                    ),
                )
        return 0

    return anyio.run(run)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else ""))
