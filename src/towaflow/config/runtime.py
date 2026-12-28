"""Strict v1 installation configuration."""

from __future__ import annotations

import ipaddress
import os
import secrets
import ssl
from tomllib import TOMLDecodeError, loads as toml_loads
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from collections.abc import Mapping


from ..infra.request_policy import LOOPBACK_NAMES, parse_host, parse_origin


class RuntimeConfigError(ValueError):
    """Raised for invalid v1 installation configuration."""


@dataclass(frozen=True)
class DaemonSettings:
    host: str = "127.0.0.1"
    port: int = 8765
    allowed_hosts: tuple[str, ...] = LOOPBACK_NAMES
    allow_from: tuple[str, ...] = ()
    proxy_from: tuple[str, ...] = ()
    tls_cert: Path | None = None
    tls_key: Path | None = None


@dataclass(frozen=True)
class SecuritySettings:
    session_lifetime_hours: int = 12
    session_idle_minutes: int = 60
    env_policy: str = "allowlist"
    pass_env: tuple[str, ...] = ()


@dataclass(frozen=True)
class LoggingSettings:
    level: str = "INFO"
    max_file_mib: int = 20
    backup_count: int = 5


@dataclass(frozen=True)
class UiSettings:
    enabled: bool = True
    directory: Path | None = None
    allowed_origins: tuple[str, ...] = ()


@dataclass(frozen=True)
class RuntimeConfig:
    home: Path
    launch_token: str
    daemon: DaemonSettings = field(default_factory=DaemonSettings)
    security: SecuritySettings = field(default_factory=SecuritySettings)
    logging: LoggingSettings = field(default_factory=LoggingSettings)
    ui: UiSettings = field(default_factory=UiSettings)


_ALLOWED_KEYS = {
    "daemon": {"host", "port", "allowed_hosts", "allow_from", "proxy_from", "tls_cert", "tls_key"},
    "security": {"session_lifetime_hours", "session_idle_minutes", "env_policy", "pass_env"},
    "logging": {"level", "max_file_mib", "backup_count"},
    "ui": {"enabled", "directory", "allowed_origins"},
}


def resolve_home(environ: Mapping[str, str] | None = None) -> Path:
    """Resolve ``TOWAFLOW_HOME`` (default ``~/.towaflow``), rejecting empty or whitespace-only values."""
    env = os.environ if environ is None else environ
    raw = env.get("TOWAFLOW_HOME")
    if raw is None:
        return Path("~/.towaflow").expanduser().resolve()
    if not raw.strip():
        raise RuntimeConfigError("TOWAFLOW_HOME must not be empty")
    return Path(raw).expanduser().resolve()


def _integer(value: Any, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise RuntimeConfigError(f"{name} must be an integer from {low} to {high}")
    return value


def _non_empty_strings(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or any(not isinstance(item, str) or not item.strip() for item in value):
        raise RuntimeConfigError(f"{name} must be a non-empty array of non-empty strings (comment it out to disable)")
    return tuple(value)


def _required_path(value: Any, name: str, base: Path) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeConfigError(f"{name} must be a non-empty path string (comment it out to disable)")
    path = Path(value)
    return path if path.is_absolute() else (base / path).resolve()


def _check_keys(raw: Mapping[str, Any]) -> None:
    unknown_sections = set(raw) - set(_ALLOWED_KEYS)
    if unknown_sections:
        raise RuntimeConfigError(f"unknown configuration section: {sorted(unknown_sections)[0]}")
    for section, values in raw.items():
        if not isinstance(values, dict):
            raise RuntimeConfigError(f"{section} must be a TOML table")
        unknown = set(values) - _ALLOWED_KEYS[section]
        if unknown:
            raise RuntimeConfigError(f"unknown configuration key: {section}.{sorted(unknown)[0]}")


def load_runtime_config(*, environ: Mapping[str, str] | None = None, home: Path | None = None) -> RuntimeConfig:
    env = os.environ if environ is None else environ
    selected_home = home.expanduser().resolve() if home is not None else resolve_home(env)
    path = selected_home / "config.toml"
    try:
        raw = toml_loads(path.read_text("utf-8")) if path.exists() else {}
    except (OSError, TOMLDecodeError) as exc:
        raise RuntimeConfigError(f"cannot read {path}: {exc}") from exc
    _check_keys(raw)
    d = raw.get("daemon", {})
    s = raw.get("security", {})
    log_values = raw.get("logging", {})
    u = raw.get("ui", {})
    host = d.get("host", "127.0.0.1")
    if not isinstance(host, str) or not host.strip():
        raise RuntimeConfigError("daemon.host must be a non-empty string")
    allowed_hosts = (
        _non_empty_strings(d["allowed_hosts"], "daemon.allowed_hosts") if "allowed_hosts" in d else LOOPBACK_NAMES
    )
    for entry in allowed_hosts:
        if parse_host(entry) is None:
            raise RuntimeConfigError(f"daemon.allowed_hosts contains invalid host: {entry!r}")
    allow_from = _non_empty_strings(d["allow_from"], "daemon.allow_from") if "allow_from" in d else ()
    proxy_from = _non_empty_strings(d["proxy_from"], "daemon.proxy_from") if "proxy_from" in d else ()
    for name, networks in (("daemon.allow_from", allow_from), ("daemon.proxy_from", proxy_from)):
        for network in networks:
            try:
                ipaddress.ip_network(network, strict=False)
            except ValueError as exc:
                raise RuntimeConfigError(f"{name} contains invalid CIDR: {network}") from exc
    cert = _required_path(d["tls_cert"], "daemon.tls_cert", path.parent) if "tls_cert" in d else None
    key = _required_path(d["tls_key"], "daemon.tls_key", path.parent) if "tls_key" in d else None
    if (cert is None) != (key is None):
        raise RuntimeConfigError("daemon.tls_cert and daemon.tls_key must be set together")
    for name, file_path in (("daemon.tls_cert", cert), ("daemon.tls_key", key)):
        if file_path is not None and not file_path.is_file():
            raise RuntimeConfigError(f"{name} is not a file: {file_path}")
    if cert is not None and key is not None:
        try:
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(certfile=str(cert), keyfile=str(key))
        except (ssl.SSLError, OSError) as exc:
            raise RuntimeConfigError(f"invalid daemon TLS certificate/key: {exc}") from exc
    launch_token = env.get("TOWAFLOW_LAUNCH_TOKEN")
    if launch_token is not None and not launch_token.strip():
        raise RuntimeConfigError("TOWAFLOW_LAUNCH_TOKEN must not be empty")
    if launch_token is None:
        launch_token = secrets.token_urlsafe(32)
    env_policy = s.get("env_policy", "allowlist")
    if not isinstance(env_policy, str) or env_policy not in {"allowlist", "inherit"}:
        raise RuntimeConfigError("security.env_policy must be allowlist or inherit")
    pass_env = _non_empty_strings(s["pass_env"], "security.pass_env") if "pass_env" in s else ()
    session_lifetime_hours = _integer(s.get("session_lifetime_hours", 12), "security.session_lifetime_hours", 1, 720)
    session_idle_minutes = _integer(s.get("session_idle_minutes", 60), "security.session_idle_minutes", 5, 1440)
    if session_idle_minutes > session_lifetime_hours * 60:
        raise RuntimeConfigError("security.session_idle_minutes must not exceed security.session_lifetime_hours")
    level = log_values.get("level", "INFO")
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        raise RuntimeConfigError("logging.level must be DEBUG, INFO, WARNING, or ERROR")
    ui_enabled = u.get("enabled", True)
    if not isinstance(ui_enabled, bool):
        raise RuntimeConfigError("ui.enabled must be a boolean")
    ui_directory = _required_path(u["directory"], "ui.directory", path.parent) if "directory" in u else None
    env_ui_dir = env.get("TOWAFLOW_WEB_UI_DIR")
    if env_ui_dir is not None:
        if not env_ui_dir.strip():
            raise RuntimeConfigError("TOWAFLOW_WEB_UI_DIR must not be empty")
        ui_directory = Path(env_ui_dir).expanduser().resolve()
    allowed_origins = _non_empty_strings(u["allowed_origins"], "ui.allowed_origins") if "allowed_origins" in u else ()
    for origin in allowed_origins:
        if parse_origin(origin) is None:
            raise RuntimeConfigError(f"ui.allowed_origins contains invalid origin: {origin!r}")
    if ui_enabled and ui_directory is not None:
        if not ui_directory.is_dir():
            raise RuntimeConfigError(f"ui.directory is not a readable directory: {ui_directory}")
        if not (ui_directory / "index.html").is_file():
            raise RuntimeConfigError(f"ui.directory does not contain index.html: {ui_directory}")
    return RuntimeConfig(
        home=selected_home,
        launch_token=launch_token,
        daemon=DaemonSettings(
            host=host,
            port=_integer(d.get("port", 8765), "daemon.port", 0, 65535),
            allowed_hosts=allowed_hosts,
            allow_from=allow_from,
            proxy_from=proxy_from,
            tls_cert=cert,
            tls_key=key,
        ),
        security=SecuritySettings(
            session_lifetime_hours=session_lifetime_hours,
            session_idle_minutes=session_idle_minutes,
            env_policy=env_policy,
            pass_env=pass_env,
        ),
        logging=LoggingSettings(
            level=level,
            max_file_mib=_integer(log_values.get("max_file_mib", 20), "logging.max_file_mib", 1, 1024),
            backup_count=_integer(log_values.get("backup_count", 5), "logging.backup_count", 0, 100),
        ),
        ui=UiSettings(
            enabled=ui_enabled,
            directory=ui_directory,
            allowed_origins=allowed_origins,
        ),
    )
