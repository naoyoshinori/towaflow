"""Subprocess CLI driver for running ``towaflow`` commands in isolated process groups."""

from __future__ import annotations

import contextlib
import subprocess
import sys
import uuid
from pathlib import Path
from typing import NamedTuple

from tests.support.env.process_groups import (
    TAG,
    register_process,
    register_tag,
    terminate_group,
    terminate_tagged,
    unregister_process,
    unregister_tag,
)
from towaflow.infra import auth

SOURCE = Path(auth.__file__).resolve().parents[1]
CLI_TIMEOUT = 60  # seconds for one command: `start -d` and `stop` wait for the daemon


class CliResult(NamedTuple):
    code: int
    out: str
    err: str


def run_cli(
    env: dict[str, str],
    *args: str,
    stdin: str | None = None,
    timeout: float = CLI_TIMEOUT,
) -> CliResult:
    """Run ``towaflow ARGS`` in an isolated process group and return its exit status and output.

    On timeout or interruption, the full process group (and any tagged descendants) is terminated
    via ``SIGTERM -> grace -> SIGKILL`` before re-raising.
    """
    run_env = dict(env)
    owns_tag = TAG not in run_env
    tag = run_env[TAG] if not owns_tag else f"cli-{uuid.uuid4().hex}"
    run_env[TAG] = tag
    if owns_tag:
        register_tag(tag)

    proc = subprocess.Popen(
        [sys.executable, "-m", "towaflow", *args],
        env=run_env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    entry = register_process(proc, tag=tag, label=f"cli:{' '.join(args[:2])}")
    try:
        out, err = proc.communicate(input=stdin if stdin is not None else "", timeout=timeout)
    except BaseException as exc:
        remaining = terminate_group(entry, grace_sec=2.0, reap_tag=True)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
        if remaining:
            raise AssertionError(f"failed to reap processes for tag {tag}: {remaining}") from exc
        if owns_tag:
            unregister_tag(tag)
        raise

    unregister_process(entry)
    if owns_tag:
        remaining = terminate_tagged(tag, grace_sec=1.0)
        if remaining:
            raise AssertionError(f"processes started by run_cli are still running: {remaining}")
        unregister_tag(tag)
    return CliResult(proc.returncode, out, err)
