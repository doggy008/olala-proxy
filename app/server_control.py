from __future__ import annotations

import asyncio
from dataclasses import replace
import socket
import threading
import time
import webbrowser
from dataclasses import dataclass
from typing import Callable

import uvicorn

from app import config


UVICORN_LOG_CONFIG = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "null": {
            "class": "logging.NullHandler",
        },
    },
    "loggers": {
        "uvicorn": {"handlers": ["null"], "level": "INFO", "propagate": False},
        "uvicorn.error": {"handlers": ["null"], "level": "INFO", "propagate": False},
        "uvicorn.access": {"handlers": ["null"], "level": "INFO", "propagate": False},
    },
}


class PortInUseError(RuntimeError):
    def __init__(self, host: str, port: int) -> None:
        super().__init__(
            f"LAN port {host}:{port} is already in use. Proxy was not started. "
            "This port is intended to be exposed on your local network."
        )
        self.host = host
        self.port = port


class ProxyStartTimeoutError(RuntimeError):
    def __init__(self, host: str, port: int) -> None:
        super().__init__(f"Proxy did not become reachable at {host}:{port}.")
        self.host = host
        self.port = port


@dataclass(frozen=True)
class ProxyRuntime:
    host: str
    port: int
    upstream_url: str
    monitor_url: str
    config_path: str
    auth_enabled: bool


class ProxyService:
    def __init__(self, *, on_status: Callable[[str], None] | None = None) -> None:
        self._on_status = on_status or (lambda _message: None)
        self._thread: threading.Thread | None = None
        self._server: uvicorn.Server | None = None
        self._runtime: ProxyRuntime | None = None
        self._lock = threading.Lock()

    @property
    def runtime(self) -> ProxyRuntime | None:
        return self._runtime

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and self._server is not None

    def proxy_reachable(self) -> bool:
        runtime = self._runtime
        return runtime is not None and self.is_running() and _can_connect(runtime.host, runtime.port, timeout=0.4)

    def upstream_reachable(self) -> bool:
        runtime = self._runtime
        if runtime is not None:
            return _url_reachable(runtime.upstream_url)
        settings = config.get_settings()
        return _url_reachable(settings.olala_base_url)

    def start(self) -> ProxyRuntime:
        with self._lock:
            if self.is_running() and self._runtime is not None:
                return self._runtime

            config.get_settings.cache_clear()
            settings = config.get_settings()
            public_host = config.resolve_listen_host(settings)
            _assert_port_available(public_host, settings.listen_port)
            from app import main as app_main

            app_main.reload_runtime_settings(settings)
            runtime = ProxyRuntime(
                host=public_host,
                port=settings.listen_port,
                upstream_url=settings.olala_base_url,
                monitor_url=f"http://{public_host}:{settings.listen_port}/_monitor",
                config_path=str(settings.config_path),
                auth_enabled=settings.auth_enabled,
            )
            server_config = uvicorn.Config(
                app_main.app,
                host=public_host,
                port=settings.listen_port,
                log_level="info",
                access_log=False,
                log_config=UVICORN_LOG_CONFIG,
            )
            self._server = uvicorn.Server(server_config)
            self._runtime = runtime
            self._thread = threading.Thread(target=self._run_server, name="olala-proxy-server", daemon=True)
            self._thread.start()
            _wait_until_reachable(public_host, settings.listen_port)
            self._on_status(f"Proxy running at {runtime.monitor_url}")
            return runtime

    def stop(self) -> None:
        with self._lock:
            server = self._server
            thread = self._thread
            if server is not None:
                server.should_exit = True
        if thread is not None:
            thread.join(timeout=8)
        with self._lock:
            self._server = None
            self._thread = None
            self._runtime = None
            self._on_status("Proxy stopped")

    def open_monitor(self) -> None:
        runtime = self._runtime
        if runtime is not None:
            webbrowser.open(runtime.monitor_url)

    def auth_enabled(self) -> bool:
        config.get_settings.cache_clear()
        return config.get_settings().auth_enabled

    def set_auth_enabled(self, enabled: bool) -> bool:
        from app import main as app_main

        config_path = app_main.settings.config_path
        config.write_auth_enabled(enabled, config_path)
        settings = config.load_settings_from_path(config_path)

        app_main.update_auth_runtime(settings.auth_enabled)
        runtime = self._runtime
        if runtime is not None:
            self._runtime = replace(runtime, auth_enabled=settings.auth_enabled)
        self._on_status("Authentication enabled" if settings.auth_enabled else "Authentication disabled")
        return settings.auth_enabled

    def _run_server(self) -> None:
        try:
            asyncio.run(self._serve())
        except Exception as exc:
            self._on_status(f"Proxy failed: {exc}")

    async def _serve(self) -> None:
        if self._server is None:
            return
        await self._server.serve()


def _assert_port_available(host: str, port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError as exc:
            raise PortInUseError(host, port) from exc


def _wait_until_reachable(host: str, port: int, *, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _can_connect(host, port, timeout=0.2):
            return
        time.sleep(0.1)
    raise ProxyStartTimeoutError(host, port)


def _can_connect(host: str, port: int, *, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _url_reachable(url: str) -> bool:
    parsed = url.split("://", 1)[-1]
    host_port = parsed.split("/", 1)[0]
    host = host_port
    port = 80
    if host_port.startswith("[") and "]" in host_port:
        host = host_port[1:].split("]", 1)[0]
        remainder = host_port.split("]", 1)[1]
        if remainder.startswith(":"):
            port = int(remainder[1:])
    elif ":" in host_port:
        host, port_str = host_port.rsplit(":", 1)
        try:
            port = int(port_str)
        except ValueError:
            return False
    elif url.startswith("https://"):
        port = 443
    return _can_connect(host, port, timeout=0.4)
