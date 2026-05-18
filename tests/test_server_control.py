from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import config
from app import main as app_main
from app.config import Settings
from app.server_control import PortInUseError, ProxyRuntime, ProxyService


class ProxyServiceTestCase(unittest.TestCase):
    def tearDown(self) -> None:
        config.get_settings.cache_clear()

    def test_set_auth_enabled_updates_config_and_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.toml"
            config_path.write_text(
                "[proxy]\n"
                'listen_host = "127.0.0.1"\n'
                "listen_port = 11434\n"
                'olala_base_url = "http://upstream.test"\n'
                'sqlite_path = "proxy.db"\n'
                'api_keys = ["secret-key"]\n'
                "auth_enabled = true\n"
                "local_bypass = true\n",
                encoding="utf-8",
            )
            original_settings = app_main.settings
            app_main.settings = Settings(
                listen_host="127.0.0.1",
                listen_port=11434,
                olala_base_url="http://upstream.test",
                sqlite_path=Path(temp_dir) / "proxy.db",
                request_preview_limit=20000,
                app_title="Test Monitor",
                api_keys=("secret-key",),
                auth_enabled=True,
                local_bypass=True,
                config_path=config_path,
            )
            service = ProxyService()
            service._runtime = ProxyRuntime(
                host="127.0.0.1",
                port=11434,
                upstream_url="http://upstream.test",
                monitor_url="http://127.0.0.1:11434/_monitor",
                config_path=str(config_path),
                auth_enabled=True,
            )
            original_resolve_path = config._resolve_path
            config._resolve_path = lambda _path: config_path  # type: ignore[assignment]
            try:
                enabled = service.set_auth_enabled(False)
                self.assertFalse(enabled)
                self.assertFalse(app_main.settings.auth_enabled)
                self.assertFalse(service.runtime.auth_enabled if service.runtime else True)
                self.assertIn("auth_enabled = false", config_path.read_text(encoding="utf-8"))
            finally:
                config._resolve_path = original_resolve_path  # type: ignore[assignment]
                app_main.settings = original_settings

    def test_start_fails_when_lan_port_is_already_in_use(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            occupied_port = 49152
            config_path = Path(temp_dir) / "config.toml"
            config_path.write_text(
                "[proxy]\n"
                'listen_host = "127.0.0.1"\n'
                f"listen_port = {occupied_port}\n"
                'olala_base_url = "http://upstream.test"\n'
                'sqlite_path = "proxy.db"\n'
                'api_keys = ["secret-key"]\n'
                "auth_enabled = true\n"
                "local_bypass = true\n",
                encoding="utf-8",
            )
            original_resolve_path = config._resolve_path
            config._resolve_path = lambda _path: config_path  # type: ignore[assignment]
            service = ProxyService()
            try:
                with patch(
                    "app.server_control._assert_port_available",
                    side_effect=PortInUseError("127.0.0.1", occupied_port),
                ):
                    with self.assertRaises(PortInUseError) as context:
                        service.start()
                self.assertEqual(context.exception.host, "127.0.0.1")
                self.assertEqual(context.exception.port, occupied_port)
            finally:
                config._resolve_path = original_resolve_path  # type: ignore[assignment]
                config.get_settings.cache_clear()

    def test_uvicorn_uses_app_object_instead_of_import_string(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.toml"
            config_path.write_text(
                "[proxy]\n"
                'listen_host = "127.0.0.1"\n'
                "listen_port = 49153\n"
                'olala_base_url = "http://upstream.test"\n'
                'sqlite_path = "proxy.db"\n'
                'api_keys = ["secret-key"]\n'
                "auth_enabled = true\n"
                "local_bypass = true\n",
                encoding="utf-8",
            )
            original_resolve_path = config._resolve_path
            config._resolve_path = lambda _path: config_path  # type: ignore[assignment]
            service = ProxyService()
            try:
                with patch("app.server_control._assert_port_available"):
                    with patch("app.server_control._wait_until_reachable"):
                        with patch("app.server_control.threading.Thread"):
                            runtime = service.start()
                self.assertEqual(runtime.host, "127.0.0.1")
                self.assertIs(service._server.config.app, app_main.app)
            finally:
                service.stop()
                config._resolve_path = original_resolve_path  # type: ignore[assignment]
                config.get_settings.cache_clear()

    def test_open_monitor_uses_runtime_monitor_url(self) -> None:
        service = ProxyService()
        service._runtime = ProxyRuntime(
            host="192.168.3.164",
            port=11434,
            upstream_url="http://127.0.0.1:11434",
            monitor_url="http://192.168.3.164:11434/_monitor",
            config_path="config.toml",
            auth_enabled=True,
        )
        with patch("app.server_control.webbrowser.open") as open_mock:
            service.open_monitor()
        open_mock.assert_called_once_with("http://192.168.3.164:11434/_monitor")

    def test_stop_signals_server_joins_thread_and_clears_runtime(self) -> None:
        service = ProxyService()
        server = Mock(should_exit=False)
        thread = Mock()
        service._server = server  # type: ignore[assignment]
        service._thread = thread  # type: ignore[assignment]
        service._runtime = ProxyRuntime(
            host="192.168.3.164",
            port=11434,
            upstream_url="http://127.0.0.1:11434",
            monitor_url="http://192.168.3.164:11434/_monitor",
            config_path="config.toml",
            auth_enabled=True,
        )

        service.stop()

        self.assertTrue(server.should_exit)
        thread.join.assert_called_once_with(timeout=8)
        self.assertIsNone(service._server)
        self.assertIsNone(service._thread)
        self.assertIsNone(service._runtime)

    def test_proxy_reachable_checks_runtime_host_and_port(self) -> None:
        service = ProxyService()
        service._runtime = ProxyRuntime(
            host="192.168.3.164",
            port=11434,
            upstream_url="http://127.0.0.1:11434",
            monitor_url="http://192.168.3.164:11434/_monitor",
            config_path="config.toml",
            auth_enabled=True,
        )
        service._thread = Mock(is_alive=Mock(return_value=True))  # type: ignore[assignment]
        service._server = object()  # type: ignore[assignment]
        with patch("app.server_control._can_connect", return_value=True) as can_connect:
            self.assertTrue(service.proxy_reachable())
        can_connect.assert_called_once_with("192.168.3.164", 11434, timeout=0.4)

    def test_upstream_reachable_checks_runtime_upstream_url(self) -> None:
        service = ProxyService()
        service._runtime = ProxyRuntime(
            host="192.168.3.164",
            port=11434,
            upstream_url="http://127.0.0.1:11434",
            monitor_url="http://192.168.3.164:11434/_monitor",
            config_path="config.toml",
            auth_enabled=True,
        )
        with patch("app.server_control._url_reachable", return_value=True) as reachable:
            self.assertTrue(service.upstream_reachable())
        reachable.assert_called_once_with("http://127.0.0.1:11434")


if __name__ == "__main__":
    unittest.main()
