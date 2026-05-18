from __future__ import annotations

import os
import secrets
import socket
import sys
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
ROOT_DIR = RESOURCE_DIR
APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent

DEFAULT_API_KEY_PREFIX = "sk-olala-"


def _default_config_text() -> str:
    return f"""[proxy]
listen_host = "auto_lan"
listen_port = 11434
olala_base_url = "http://127.0.0.1:11434"
sqlite_path = "data/proxy.db"
request_preview_limit = 1048576
app_title = "Olala Proxy Monitor"
api_keys = ["{generate_api_key()}"]
auth_enabled = true
local_bypass = true
"""


def generate_api_key() -> str:
    return DEFAULT_API_KEY_PREFIX + secrets.token_urlsafe(32)


@dataclass(frozen=True)
class Settings:
    listen_host: str
    listen_port: int
    olala_base_url: str
    sqlite_path: Path
    request_preview_limit: int
    app_title: str
    api_keys: tuple[str, ...]
    auth_enabled: bool
    local_bypass: bool
    config_path: Path


@lru_cache
def get_settings() -> Settings:
    config_path = _resolve_path(os.getenv("OLALA_PROXY_CONFIG_PATH", "config.toml"))
    return load_settings_from_path(config_path)


def ensure_default_config(config_path: Path | None = None) -> Path:
    target = config_path or _resolve_path(os.getenv("OLALA_PROXY_CONFIG_PATH", "config.toml"))
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_default_config_text(), encoding="utf-8")
    return target


def write_auth_enabled(enabled: bool, config_path: Path | None = None) -> None:
    target = ensure_default_config(config_path)
    payload = _load_raw_config(target)
    proxy_config = payload.get("proxy", {})
    if not isinstance(proxy_config, dict):
        proxy_config = {}
    proxy_config["auth_enabled"] = enabled
    payload["proxy"] = proxy_config
    target.write_text(_toml_dumps(payload), encoding="utf-8")
    get_settings.cache_clear()


def resolve_listen_host(settings: Settings) -> str:
    if settings.listen_host != "auto_lan":
        return settings.listen_host
    return detect_lan_ip()


def detect_lan_ip() -> str:
    candidates: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            candidates.append(sock.getsockname()[0])
    except OSError:
        pass

    try:
        hostname = socket.gethostname()
        candidates.extend(socket.gethostbyname_ex(hostname)[2])
    except OSError:
        pass

    for candidate in candidates:
        if _is_lan_ipv4(candidate):
            return candidate
    raise RuntimeError(
        "Could not detect a LAN IPv4 address. Set listen_host in config.toml, for example 192.168.1.20."
    )


def _resolve_path(path_str: str) -> Path:
    path = Path(path_str)
    if path.is_absolute():
        return path
    return APP_DIR / path


def _load_file_config(config_path: Path) -> dict[str, Any]:
    if not config_path.exists():
        return {}
    payload = _load_raw_config(config_path)
    proxy_config = payload.get("proxy", {})
    return {str(key): value for key, value in proxy_config.items()}


def load_settings_from_path(config_path: Path) -> Settings:
    ensure_default_config(config_path)
    file_config = _load_file_config(config_path)
    sqlite_path = file_config.get("sqlite_path") or os.getenv("OLALA_PROXY_SQLITE_PATH", "data/proxy.db")
    path_obj = Path(sqlite_path)
    if not path_obj.is_absolute():
        path_obj = config_path.parent / path_obj
    return Settings(
        listen_host=str(file_config.get("listen_host") or os.getenv("OLALA_PROXY_LISTEN_HOST", "auto_lan")),
        listen_port=int(file_config.get("listen_port") or os.getenv("OLALA_PROXY_LISTEN_PORT", "11434")),
        olala_base_url=file_config.get("olala_base_url")
        or os.getenv("OLALA_PROXY_OLALA_BASE_URL", "http://127.0.0.1:11434"),
        sqlite_path=path_obj,
        request_preview_limit=int(
            file_config.get("request_preview_limit")
            or os.getenv("OLALA_PROXY_REQUEST_PREVIEW_LIMIT", str(1024 * 1024))
        ),
        app_title=file_config.get("app_title")
        or os.getenv("OLALA_PROXY_APP_TITLE", "Olala Proxy Monitor"),
        api_keys=_resolve_api_keys(file_config),
        auth_enabled=_resolve_bool(
            file_config.get("auth_enabled"),
            os.getenv("OLALA_PROXY_AUTH_ENABLED"),
            default=True,
        ),
        local_bypass=_resolve_bool(
            file_config.get("local_bypass"),
            os.getenv("OLALA_PROXY_LOCAL_BYPASS"),
            default=True,
        ),
        config_path=config_path,
    )


def _load_raw_config(config_path: Path) -> dict[str, Any]:
    if not config_path.exists():
        return {}
    with config_path.open("rb") as handle:
        payload = tomllib.load(handle)
    return payload if isinstance(payload, dict) else {}


def _resolve_api_keys(file_config: dict[str, Any]) -> tuple[str, ...]:
    env_value = os.getenv("OLALA_PROXY_API_KEYS")
    if env_value is not None:
        return tuple(key.strip() for key in env_value.split(",") if key.strip())
    value = file_config.get("api_keys", [])
    if isinstance(value, str):
        return (value,) if value else ()
    if isinstance(value, list):
        return tuple(str(key) for key in value if str(key))
    return ()


def _resolve_bool(value: Any, env_value: str | None, *, default: bool) -> bool:
    raw = env_value if env_value is not None else value
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _toml_dumps(payload: dict[str, Any]) -> str:
    lines: list[str] = []
    for section, values in payload.items():
        if not isinstance(values, dict):
            continue
        lines.append(f"[{section}]")
        for key, value in values.items():
            lines.append(f"{key} = {_toml_value(value)}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _is_lan_ipv4(value: str) -> bool:
    if value.startswith("127.") or value == "0.0.0.0":
        return False
    parts = value.split(".")
    if len(parts) != 4:
        return False
    try:
        return all(0 <= int(part) <= 255 for part in parts)
    except ValueError:
        return False
