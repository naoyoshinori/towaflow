"""Docker Compose container orchestration for isolated ACP Agent sessions."""

from __future__ import annotations

import contextlib
import copy
import posixpath
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from towaflow_runtime.protocol import (
    METHOD_RUNNER_HELLO,
    PROTOCOL_VERSION,
    decode_frame,
    encode_frame,
    make_request,
)

from ..infra.platform import ProcessTree
from ..infra.redaction import redact_text
from ..infra.work_directory import WorkDirectoryError, check_work_directory
from .process_registry import DEFAULT_COMPOSE_DOWN_TIMEOUT_SEC, ProcessRegistry, down_compose_project
from .process_runner import EnvPolicy, ProcessRunner

MAX_COMPOSE_YAML_BYTES = 64 * 1024
DEFAULT_PULL_TIMEOUT_SEC = 300.0
DEFAULT_DOWN_TIMEOUT_SEC = DEFAULT_COMPOSE_DOWN_TIMEOUT_SEC
RUNNER_PROTOCOL_VERSION = PROTOCOL_VERSION

# Host Docker CLI connection and plugin-discovery variables required by ``docker compose`` itself (e.g. DinD,
# rootless Docker, Colima, custom contexts, Windows CLI plugins under %ProgramFiles% / %ProgramData%), never
# forwarded into the container via ``override.yaml``.
_DOCKER_CLI_HOST_ENV = frozenset(
    {
        "DOCKER_HOST",
        "DOCKER_CERT_PATH",
        "DOCKER_TLS_VERIFY",
        "DOCKER_CONTEXT",
        "DOCKER_CONFIG",
        "XDG_RUNTIME_DIR",
        "PROGRAMFILES",
        "PROGRAMDATA",
        "PROGRAMFILES(X86)",
        "SYSTEMDRIVE",
        "HOMEDRIVE",
        "HOMEPATH",
        "WINDIR",
        "HOME",
        "USERPROFILE",
    }
)

# Host-path and runtime-internal variables that must never overwrite the container's own environment.
CONTAINER_EXCLUDED_ENV = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TMPDIR",
        "VIRTUAL_ENV",
        "PYTHONPATH",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "XDG_RUNTIME_DIR",
        "DOCKER_HOST",
        "DOCKER_CERT_PATH",
        "DOCKER_TLS_VERIFY",
        "DOCKER_CONTEXT",
        "DOCKER_CONFIG",
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "COMSPEC",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMFILES",
        "PROGRAMDATA",
        "PROGRAMFILES(X86)",
        "HOMEDRIVE",
        "HOMEPATH",
        "WINDIR",
        "TEMP",
        "TMP",
        "PATHEXT",
        "TOWAFLOW_LAUNCH_TOKEN",
        "TOWAFLOW_HOME",
        "TOWAFLOW_WORK_DIR",
        "TOWAFLOW_WORK_DIR_NAME",
    }
)

_LOG = logging.getLogger("towaflow.execution.compose")


class ComposeError(RuntimeError):
    """Base error for Docker Compose runtime failures."""


class ComposeValidationError(ComposeError):
    """Static or Docker Compose validation failed for a ContainerProfile."""


class ComposeCancelledError(ComposeError):
    """A Docker Compose pull or startup operation was cancelled."""


@dataclass(frozen=True)
class ComposeSpec:
    """Parameters describing one isolated Docker Compose session."""

    project_name: str
    compose_yaml: str
    service: str
    work_directory: Path | None = None
    env_policy: EnvPolicy = field(default_factory=EnvPolicy)
    pull_timeout_sec: float = DEFAULT_PULL_TIMEOUT_SEC
    towaflow_home: Path | None = None
    docker_executable: str = "docker"


_WORK_DIR_VAR_RE = re.compile(
    r"(\$\$)|\$(?:TOWAFLOW_WORK_DIR(?![A-Za-z0-9_])|\{TOWAFLOW_WORK_DIR(?:(?::?[-?+])[^}]*)?\})"
)
_WORK_DIR_ANY_VAR_RE = re.compile(
    r"(\$\$)|\$(?:TOWAFLOW_WORK_DIR(?:_NAME)?(?![A-Za-z0-9_])|\{TOWAFLOW_WORK_DIR(?:_NAME)?(?:(?::?[-?+])[^}]*)?\})"
)


def work_directory_name(work_directory: Path) -> str:
    """Return the resolved directory basename for ``TOWAFLOW_WORK_DIR_NAME``, falling back to ``'work'``."""
    return work_directory.resolve().name or "work"


def _value_references_work_dir(value: Any) -> bool:
    if isinstance(value, str):
        if "TOWAFLOW_WORK_DIR" not in value:
            return False
        return any(match.group(1) is None for match in _WORK_DIR_ANY_VAR_RE.finditer(value))
    if isinstance(value, dict):
        return any(_value_references_work_dir(k) or _value_references_work_dir(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_value_references_work_dir(item) for item in value)
    return False


def _extract_volume_target(entry: Any) -> str | None:
    if isinstance(entry, str):
        if len(entry) >= 3 and entry[1] == ":" and entry[2] in ("/", "\\"):
            rest = entry[2:]
            idx = rest.find(":")
            if idx == -1:
                return None
            target_part = rest[idx + 1 :]
        elif ":" in entry:
            target_part = entry.split(":", 1)[1]
        else:
            return None
        target = target_part.split(":", 1)[0].strip()
        return target or None
    if isinstance(entry, dict):
        raw_target = entry.get("target")
        return raw_target.strip() if isinstance(raw_target, str) and raw_target.strip() else None
    return None


def _is_path_within_target(working_dir: str, target: str) -> bool:
    norm_wd = posixpath.normpath(working_dir.strip())
    norm_target = posixpath.normpath(target.strip())
    if not norm_wd or not norm_target:
        return False
    return norm_wd == norm_target or norm_wd.startswith(norm_target.rstrip("/") + "/")


def _strip_work_dir_volumes(parsed: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Return a copy of ``parsed`` with volume mounts referencing ``TOWAFLOW_WORK_DIR*`` removed.

    When a service's ``working_dir`` points into a stripped volume target (e.g. ``/workspace``),
    omit ``working_dir`` as well so the container falls back to the image's default ``WORKDIR``
    rather than creating an unmounted root-owned directory.
    """
    services = parsed.get("services")
    if not isinstance(services, dict):
        return parsed, False
    result = copy.deepcopy(parsed)
    changed = False
    for svc_def in result["services"].values():
        if not isinstance(svc_def, dict):
            continue
        volumes = svc_def.get("volumes")
        if not isinstance(volumes, list):
            continue
        kept: list[Any] = []
        stripped_targets: list[str] = []
        for item in volumes:
            if _value_references_work_dir(item):
                changed = True
                target = _extract_volume_target(item)
                if target:
                    stripped_targets.append(target)
            else:
                kept.append(item)
        if len(kept) != len(volumes):
            if kept:
                svc_def["volumes"] = kept
            else:
                svc_def.pop("volumes", None)
            working_dir = svc_def.get("working_dir")
            if isinstance(working_dir, str) and any(
                _is_path_within_target(working_dir, target) for target in stripped_targets
            ):
                svc_def.pop("working_dir", None)
    return (result, True) if changed else (parsed, False)


def compose_requires_work_directory(compose_yaml: str) -> bool:
    """Return True when ``compose_yaml`` requires ``work_directory`` outside optional volume mounts."""
    if not isinstance(compose_yaml, str) or "TOWAFLOW_WORK_DIR" not in compose_yaml:
        return False
    try:
        parsed = yaml.safe_load(compose_yaml)
    except yaml.YAMLError:
        return False
    if isinstance(parsed, dict):
        parsed, _ = _strip_work_dir_volumes(parsed)
    return _value_references_work_dir(parsed)


def _expand_work_dir_var(text: str, work_directory: Path | None) -> str:
    if work_directory is None or "TOWAFLOW_WORK_DIR" not in text:
        return text
    resolved = str(work_directory.resolve())

    def _replace(match: re.Match[str]) -> str:
        return match.group(1) if match.group(1) is not None else resolved

    return _WORK_DIR_VAR_RE.sub(_replace, text)


def _is_towaflow_home_mount(
    source: str,
    towaflow_home: Path | None,
    *,
    work_directory: Path | None = None,
) -> bool:
    text = source.strip()
    if not text:
        return False
    if "$TOWAFLOW_HOME" in text or "${TOWAFLOW_HOME" in text:
        return True
    if towaflow_home is None:
        return False
    expanded = _expand_work_dir_var(text, work_directory)
    # Named volumes (no path separator and not starting with '.' or '~') are not host bind mounts.
    if "/" not in expanded and "\\" not in expanded and not expanded.startswith((".", "~")):
        return False
    try:
        resolved_home = towaflow_home.expanduser().resolve()
        candidate = Path(expanded).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    return (
        candidate == resolved_home or candidate.is_relative_to(resolved_home) or resolved_home.is_relative_to(candidate)
    )


def _extract_volume_source(entry: Any) -> str | None:
    if isinstance(entry, str):
        # Short syntax: [SOURCE:]TARGET[:MODE]. Avoid splitting Windows drive letters like C:\...
        if len(entry) >= 3 and entry[1] == ":" and entry[2] in ("/", "\\"):
            rest = entry[2:]
            idx = rest.find(":")
            return entry[: idx + 2] if idx != -1 else None
        if ":" not in entry:
            return None
        return entry.split(":", 1)[0]
    if isinstance(entry, dict):
        if entry.get("type", "bind") != "bind":
            return None
        src = entry.get("source")
        return src if isinstance(src, str) else None
    return None


def validate_compose_yaml(
    compose_yaml: str,
    service: str,
    *,
    towaflow_home: Path | None = None,
    work_directory: Path | None = None,
    require_work_directory_if_referenced: bool = False,
) -> dict[str, Any]:
    """Statically validate user-authored ``compose_yaml`` and target ``service`` before invoking Docker."""
    if not isinstance(compose_yaml, str) or not compose_yaml.strip():
        raise ComposeValidationError("compose_yaml must not be empty")
    if "\x00" in compose_yaml:
        raise ComposeValidationError("compose_yaml must not contain NUL bytes")
    encoded = compose_yaml.encode("utf-8")
    if len(encoded) > MAX_COMPOSE_YAML_BYTES:
        raise ComposeValidationError(f"compose_yaml exceeds the {MAX_COMPOSE_YAML_BYTES} byte (64 KiB) limit")
    service_name = service.strip() if isinstance(service, str) else ""
    if not service_name or "\x00" in service_name:
        raise ComposeValidationError("service must not be empty")

    try:
        parsed = yaml.safe_load(compose_yaml)
    except yaml.YAMLError as exc:
        raise ComposeValidationError(f"compose_yaml is not valid YAML: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ComposeValidationError("compose_yaml must be a YAML mapping")

    services = parsed.get("services")
    if not isinstance(services, dict) or service_name not in services:
        raise ComposeValidationError(f"compose_yaml must define services.{service_name}")
    target_service = services.get(service_name)
    if not isinstance(target_service, dict):
        raise ComposeValidationError(f"services.{service_name} must be a YAML mapping")

    if work_directory is None:
        parsed, _ = _strip_work_dir_volumes(parsed)
    if require_work_directory_if_referenced and work_directory is None and _value_references_work_dir(parsed):
        raise ComposeValidationError(
            "this Container Profile references ${TOWAFLOW_WORK_DIR} or ${TOWAFLOW_WORK_DIR_NAME}, "
            "so the Workspace must configure a work_directory"
        )

    for svc_name, svc_def in services.items():
        if not isinstance(svc_def, dict):
            continue
        volumes = svc_def.get("volumes")
        if not isinstance(volumes, list):
            continue
        for item in volumes:
            source = _extract_volume_source(item)
            if source is not None and _is_towaflow_home_mount(source, towaflow_home, work_directory=work_directory):
                raise ComposeValidationError(f"services.{svc_name} must not bind-mount TOWAFLOW_HOME")
    return parsed


def forwarded_container_env_keys(filtered_env: Mapping[str, str]) -> list[str]:
    """Select key-only environment variable names safe to forward into the container via ``override.yaml``."""
    return sorted(key for key in filtered_env if key.upper() not in CONTAINER_EXCLUDED_ENV)


RESIDENT_ENTRYPOINT = ["/bin/sh", "-c"]
RESIDENT_COMMAND = ["trap 'kill $pid 2>/dev/null; exit 0' TERM INT; while :; do sleep 3600 & pid=$!; wait $pid; done"]


def build_override(
    *,
    project_name: str,
    service: str,
    filtered_env: Mapping[str, str],
    resident: bool = False,
    workspace_name: str | None = None,
) -> dict[str, Any]:
    """Generate the minimal Docker Compose override mapping for ``service`` without embedding secret values."""
    labels: dict[str, str] = {
        "towaflow.managed": "true",
        "towaflow.project": project_name,
    }
    if resident:
        labels["towaflow.scope"] = "workspace"
        if workspace_name:
            labels["towaflow.workspace"] = workspace_name
    override_service: dict[str, Any] = {
        "init": True,
        "labels": labels,
    }
    if resident:
        override_service["restart"] = "no"
        override_service["entrypoint"] = list(RESIDENT_ENTRYPOINT)
        override_service["command"] = list(RESIDENT_COMMAND)
    env_keys = forwarded_container_env_keys(filtered_env)
    if env_keys:
        override_service["environment"] = env_keys
    return {"services": {service: override_service}}


def docker_compose_available(docker_executable: str = "docker") -> bool:
    """Return True when ``docker compose version`` succeeds on this host."""
    try:
        proc = subprocess.run(  # noqa: S603
            [docker_executable, "compose", "version"],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _detect_fixed_port_warnings(config_payload: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    services = config_payload.get("services")
    if not isinstance(services, dict):
        return warnings
    for svc_name, svc_def in services.items():
        if not isinstance(svc_def, dict):
            continue
        ports = svc_def.get("ports")
        if not isinstance(ports, list):
            continue
        for entry in ports:
            published = None
            if isinstance(entry, dict):
                published = entry.get("published")
            elif isinstance(entry, str) and ":" in entry:
                published = entry.split(":", 1)[0]
            if published not in (None, "", 0, "0"):
                warnings.append(
                    f"Service {svc_name!r} publishes fixed host port {published!r}, which may conflict across "
                    "concurrent sessions."
                )
    return warnings


def _run_cancellable(
    argv: list[str],
    *,
    env: Mapping[str, str],
    timeout_sec: float,
    cancel: threading.Event | None = None,
) -> tuple[int, str, str]:
    """Run a short-lived Docker Compose subprocess with cancellation and timeout support."""
    if cancel is not None and cancel.is_set():
        raise ComposeCancelledError("Docker Compose operation was cancelled")
    try:
        proc = subprocess.Popen(  # noqa: S603
            argv,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            **ProcessTree.popen_options(),
        )
    except OSError as exc:
        raise ComposeError(f"cannot start Docker Compose: {exc}") from exc

    tree = ProcessTree(proc)
    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []

    def _drain(stream, bucket: list[bytes]) -> None:
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    break
                bucket.append(chunk)
        except OSError:
            pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, stdout_chunks), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, stderr_chunks), daemon=True)
    t_out.start()
    t_err.start()
    deadline = time.monotonic() + timeout_sec
    cancelled = False
    timed_out = False
    try:
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                cancelled = True
                tree.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=2.0)
                if proc.poll() is None:
                    tree.kill()
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=2.0)
                break
            if time.monotonic() >= deadline:
                timed_out = True
                tree.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=2.0)
                if proc.poll() is None:
                    tree.kill()
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=2.0)
                break
            time.sleep(0.05)
    finally:
        t_out.join(timeout=1.0)
        t_err.join(timeout=1.0)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
        tree.close()

    stdout_text = b"".join(stdout_chunks).decode("utf-8", errors="replace")
    stderr_text = b"".join(stderr_chunks).decode("utf-8", errors="replace")
    if cancelled:
        raise ComposeCancelledError("Docker Compose operation was cancelled")
    if timed_out:
        raise ComposeError(f"Docker Compose timed out after {int(timeout_sec)}s: {redact_text(stderr_text[-400:])}")
    return proc.returncode if proc.returncode is not None else -1, stdout_text, stderr_text


class ComposeSession:
    """Manages the temporary compose files, two-phase startup, and safe teardown of one Compose project."""

    def __init__(
        self,
        spec: ComposeSpec,
        *,
        registry: ProcessRegistry | None = None,
        host_environ: Mapping[str, str] | None = None,
        resident: bool = False,
        workspace_name: str | None = None,
    ) -> None:
        self.spec = spec
        self.registry = registry
        self._host_environ = host_environ
        self.resident = resident
        self.workspace_name = workspace_name
        self._temp_dir: Path | None = None
        self._compose_file: Path | None = None
        self._override_file: Path | None = None
        self._env: dict[str, str] = {}
        self._record_id: int | None = None
        self._cleaned = False
        self._lock = threading.Lock()

    @property
    def compose_files(self) -> tuple[Path, ...]:
        if self._compose_file is None or self._override_file is None:
            return ()
        return (self._compose_file, self._override_file)

    def prepare(self) -> tuple[Path, Path]:
        """Validate ``compose_yaml`` and materialize ``compose.yaml`` + ``override.yaml`` in a 0700 temp directory."""
        validated_compose = validate_compose_yaml(
            self.spec.compose_yaml,
            self.spec.service,
            towaflow_home=self.spec.towaflow_home,
            work_directory=self.spec.work_directory,
            require_work_directory_if_referenced=True,
        )
        effective_compose_yaml = self.spec.compose_yaml
        if self.spec.work_directory is None and "TOWAFLOW_WORK_DIR" in self.spec.compose_yaml:
            raw_parsed = yaml.safe_load(self.spec.compose_yaml)
            if isinstance(raw_parsed, dict):
                _, stripped_changed = _strip_work_dir_volumes(raw_parsed)
                if stripped_changed:
                    effective_compose_yaml = yaml.safe_dump(validated_compose, sort_keys=False)
        source_env = os.environ if self._host_environ is None else self._host_environ
        filtered_env = ProcessRunner._environment(source_env, env_policy=self.spec.env_policy)
        override = build_override(
            project_name=self.spec.project_name,
            service=self.spec.service,
            filtered_env=filtered_env,
            resident=self.resident,
            workspace_name=self.workspace_name,
        )
        compose_cli_env = dict(filtered_env)
        for key, value in source_env.items():
            if key.upper() in _DOCKER_CLI_HOST_ENV:
                compose_cli_env[key] = value
        # Expose resolved work_directory and its basename to docker compose CLI variable interpolation
        # (${TOWAFLOW_WORK_DIR}, ${TOWAFLOW_WORK_DIR_NAME}) without forwarding them into the container.
        for key in list(compose_cli_env):
            if key.upper() in ("TOWAFLOW_WORK_DIR", "TOWAFLOW_WORK_DIR_NAME"):
                compose_cli_env.pop(key, None)
        if self.spec.work_directory is not None:
            resolved_dir = self.spec.work_directory.resolve()
            compose_cli_env["TOWAFLOW_WORK_DIR"] = str(resolved_dir)
            compose_cli_env["TOWAFLOW_WORK_DIR_NAME"] = resolved_dir.name or "work"

        temp_dir = Path(tempfile.mkdtemp(prefix="towaflow-compose-"))
        with contextlib.suppress(OSError):
            temp_dir.chmod(0o700)
        compose_path = temp_dir / "compose.yaml"
        override_path = temp_dir / "override.yaml"
        compose_path.write_text(effective_compose_yaml, encoding="utf-8")
        override_path.write_text(yaml.safe_dump(override, sort_keys=False), encoding="utf-8")
        for path in (compose_path, override_path):
            with contextlib.suppress(OSError):
                path.chmod(0o600)

        self._temp_dir = temp_dir
        self._compose_file = compose_path
        self._override_file = override_path
        self._env = compose_cli_env
        return compose_path, override_path

    def _base_argv(self) -> list[str]:
        if self._compose_file is None or self._override_file is None:
            raise ComposeError("ComposeSession.prepare() must be called before starting")
        return [
            self.spec.docker_executable,
            "compose",
            "-p",
            self.spec.project_name,
            "-f",
            str(self._compose_file),
            "-f",
            str(self._override_file),
        ]

    def register(self, purpose: str = "acp") -> None:
        if self.registry is not None and self._record_id is None:
            self._record_id = self.registry.register_compose(self.spec.project_name, purpose=purpose)

    def config_json(self, *, timeout_sec: float = 15.0, cancel: threading.Event | None = None) -> dict[str, Any]:
        rc, out, err = _run_cancellable(
            [*self._base_argv(), "config", "--format", "json"],
            env=self._env,
            timeout_sec=timeout_sec,
            cancel=cancel,
        )
        if rc != 0:
            raise ComposeValidationError(f"docker compose config failed: {redact_text(err.strip() or out.strip())}")
        try:
            loaded = json.loads(out)
        except ValueError as exc:
            raise ComposeValidationError(f"docker compose config returned invalid JSON: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ComposeValidationError("docker compose config did not return a JSON object")
        return loaded

    def pull_missing(self, *, cancel: threading.Event | None = None) -> None:
        """Phase 1: pull missing images with an extended cancellable timeout."""
        rc, out, err = _run_cancellable(
            [*self._base_argv(), "pull", "--policy", "missing"],
            env=self._env,
            timeout_sec=self.spec.pull_timeout_sec,
            cancel=cancel,
        )
        if rc != 0:
            detail = redact_text((err.strip() or out.strip())[-500:])
            raise ComposeError(f"docker compose pull failed (exit {rc}): {detail}")

    def up_detached(self, *, timeout_sec: float = 60.0, cancel: threading.Event | None = None) -> None:
        """Start the resident Compose stack in the background without ``--wait``."""
        rc, out, err = _run_cancellable(
            [*self._base_argv(), "up", "-d"],
            env=self._env,
            timeout_sec=timeout_sec,
            cancel=cancel,
        )
        if rc != 0:
            detail = redact_text((err.strip() or out.strip())[-500:])
            raise ComposeError(f"docker compose up -d failed (exit {rc}): {detail}")

    def is_service_running(self, *, timeout_sec: float = 5.0) -> bool:
        """Return True when ``spec.service`` is currently reported running by Docker Compose."""
        with self._lock:
            if self._cleaned or self._compose_file is None or self._override_file is None:
                return False
        try:
            rc, out, _err = _run_cancellable(
                [*self._base_argv(), "ps", "--status", "running", "--services"],
                env=self._env,
                timeout_sec=timeout_sec,
            )
        except ComposeError:
            return False
        if rc != 0:
            return False
        running_services = {line.strip() for line in out.splitlines() if line.strip()}
        return self.spec.service in running_services

    def spawn_runner(self) -> subprocess.Popen[bytes]:
        """Phase 2 (ephemeral): launch ``towaflow-runner`` over stdio inside a one-off ``run --rm`` container."""
        argv = [
            *self._base_argv(),
            "run",
            "--rm",
            "--no-TTY",
            "--interactive",
            "--pull",
            "never",
            "--entrypoint",
            "",
            self.spec.service,
            "towaflow-runner",
        ]
        try:
            return subprocess.Popen(  # noqa: S603
                argv,
                env=dict(self._env),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                **ProcessTree.popen_options(),
            )
        except OSError as exc:
            raise ComposeError(f"cannot start Docker Compose runner: {exc}") from exc

    def spawn_exec_runner(self) -> subprocess.Popen[bytes]:
        """Launch ``towaflow-runner`` over stdio inside an already-running Workspace container via ``exec -T``."""
        if self.spec.work_directory is not None:
            try:
                check_work_directory(self.spec.work_directory)
            except WorkDirectoryError as exc:
                raise ComposeError(str(exc)) from exc
        argv = [
            *self._base_argv(),
            "exec",
            "-T",
            self.spec.service,
            "towaflow-runner",
        ]
        try:
            return subprocess.Popen(  # noqa: S603
                argv,
                env=dict(self._env),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                **ProcessTree.popen_options(),
            )
        except OSError as exc:
            raise ComposeError(f"cannot exec Docker Compose runner: {exc}") from exc

    def down(self, *, timeout_sec: int = DEFAULT_DOWN_TIMEOUT_SEC) -> None:
        """Tear down the Compose project (never passing ``-v``), remove temp files, and release registry record."""
        with self._lock:
            if self._cleaned:
                return
            self._cleaned = True
            compose_files = self.compose_files
            temp_dir = self._temp_dir
            env = dict(self._env) if self._env else None
            record_id = self._record_id
            self._record_id = None

        down_ok = True
        if record_id is not None or compose_files:
            down_ok = down_compose_project(
                self.spec.project_name,
                docker_executable=self.spec.docker_executable,
                timeout_sec=timeout_sec,
                compose_files=compose_files,
                env=env,
            )
            if not down_ok:
                _LOG.warning("docker compose down failed for project %s", self.spec.project_name)
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        if self.registry is not None and record_id is not None and down_ok:
            self.registry.release(record_id)


def probe_compose_profile(
    compose_yaml: str,
    service: str,
    *,
    env_policy: EnvPolicy | None = None,
    towaflow_home: Path | None = None,
    pull_timeout_sec: float = DEFAULT_PULL_TIMEOUT_SEC,
    hello_timeout_sec: float = 30.0,
    docker_executable: str = "docker",
    registry: ProcessRegistry | None = None,
    host_environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Validate Compose YAML, inspect resolved config for fixed host ports, pull missing images, and verify
    ``runner.hello`` inside the container."""
    warnings: list[str] = []
    if not docker_compose_available(docker_executable):
        return {
            "ok": False,
            "message": "Docker Compose is not available on this host",
            "warnings": warnings,
            "result": None,
        }

    project_name = f"towaflow-probe-{os.urandom(4).hex()}"
    with tempfile.TemporaryDirectory(prefix="towaflow-profile-probe-") as work_dir:
        spec = ComposeSpec(
            project_name=project_name,
            compose_yaml=compose_yaml,
            service=service,
            work_directory=Path(work_dir),
            env_policy=env_policy or EnvPolicy(),
            pull_timeout_sec=pull_timeout_sec,
            towaflow_home=towaflow_home,
            docker_executable=docker_executable,
        )
        session = ComposeSession(spec, registry=registry, host_environ=host_environ)
        proc: subprocess.Popen[bytes] | None = None
        try:
            session.prepare()
            config_data = session.config_json()
            warnings = _detect_fixed_port_warnings(config_data)
            session.register(purpose="acp")
            session.pull_missing()
            proc = session.spawn_runner()
            hello_result = _exchange_runner_hello(proc, timeout_sec=hello_timeout_sec)
            return {
                "ok": True,
                "message": None,
                "warnings": warnings,
                "result": hello_result,
            }
        except ComposeError as exc:
            return {
                "ok": False,
                "message": redact_text(str(exc)),
                "warnings": warnings,
                "result": None,
            }
        finally:
            if proc is not None:
                if proc.stdin is not None:
                    with contextlib.suppress(OSError, ValueError):
                        proc.stdin.close()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=2.0)
                if proc.poll() is None:
                    with contextlib.suppress(OSError):
                        proc.kill()
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=2.0)
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        with contextlib.suppress(OSError, ValueError):
                            stream.close()
            session.down()


def _exchange_runner_hello(proc: subprocess.Popen[bytes], *, timeout_sec: float) -> dict[str, Any]:
    from .._version import __version__

    if proc.stdin is None or proc.stdout is None:
        raise ComposeError("runner stdio pipes are unavailable")
    stderr_chunks: list[str] = []

    def _read_stderr() -> None:
        if proc.stderr is None:
            return
        try:
            while True:
                line = proc.stderr.readline()
                if not line:
                    break
                stderr_chunks.append(line.decode("utf-8", errors="replace"))
        except OSError:
            pass

    stderr_thread = threading.Thread(target=_read_stderr, daemon=True)
    stderr_thread.start()

    request = make_request(
        1,
        METHOD_RUNNER_HELLO,
        {"host_version": __version__, "protocol_version": RUNNER_PROTOCOL_VERSION},
    )
    try:
        proc.stdin.write(encode_frame(request))
        proc.stdin.flush()
    except OSError as exc:
        raise ComposeError(f"failed to send runner.hello: {exc}") from exc

    reply_box: list[dict[str, Any] | None] = []

    def _read_reply() -> None:
        if proc.stdout is None:
            return
        try:
            while True:
                line = proc.stdout.readline()
                if not line:
                    break
                try:
                    msg = decode_frame(line)
                except ValueError:
                    continue
                if msg is not None and msg.get("id") == 1 and "method" not in msg:
                    reply_box.append(msg)
                    return
        except OSError:
            pass

    reader = threading.Thread(target=_read_reply, daemon=True)
    reader.start()
    reader.join(timeout=timeout_sec)
    stderr_thread.join(timeout=0.3)
    tail = redact_text("".join(stderr_chunks).strip()[-400:])
    if not reply_box:
        if reader.is_alive():
            raise ComposeError(f"timed out waiting for towaflow-runner hello ({int(timeout_sec)}s)")
        suffix = f": {tail}" if tail else ""
        raise ComposeError(f"towaflow-runner exited before responding to runner.hello{suffix}")

    msg = reply_box[0]
    if msg is None:
        raise ComposeError("towaflow-runner returned an empty runner.hello reply")
    if "error" in msg:
        err = msg.get("error") or {}
        raise ComposeError(str(err.get("message") or "towaflow-runner rejected runner.hello"))
    result = msg.get("result")
    if not isinstance(result, dict):
        raise ComposeError("towaflow-runner returned an invalid runner.hello result")
    if result.get("protocol_version") != RUNNER_PROTOCOL_VERSION:
        raise ComposeError(
            f"incompatible towaflow-runner protocol version {result.get('protocol_version')!r}; "
            f"expected {RUNNER_PROTOCOL_VERSION}"
        )
    raw_cwd = result.get("cwd")
    if not isinstance(raw_cwd, str) or not raw_cwd.startswith("/") or "\x00" in raw_cwd:
        raise ComposeError(f"towaflow-runner returned an invalid working directory in runner.hello: {raw_cwd!r}")
    return result
