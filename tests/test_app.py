from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import RequestRepository
from app import main as app_main


class ProxyAppTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "proxy.db"
        self.original_repository = app_main.repository
        self.original_settings = app_main.settings
        self.original_async_client = app_main.httpx.AsyncClient
        app_main.settings = Settings(
            listen_host="127.0.0.1",
            listen_port=11434,
            olala_base_url="http://upstream.test",
            sqlite_path=self.db_path,
            request_preview_limit=20000,
            app_title="Test Monitor",
            api_keys=("test-key",),
            auth_enabled=True,
            local_bypass=True,
            config_path=self.db_path.parent / "config.toml",
        )
        app_main.repository = RequestRepository(self.db_path)

    def tearDown(self) -> None:
        app_main.repository.close()
        app_main.repository = self.original_repository
        app_main.settings = self.original_settings
        app_main.httpx.AsyncClient = self.original_async_client
        self.temp_dir.cleanup()

    def _patch_upstream(self, upstream_app: FastAPI) -> None:
        class RoutedAsyncClient(httpx.AsyncClient):
            def __init__(self, *args, **kwargs):
                kwargs["transport"] = httpx.ASGITransport(app=upstream_app)
                super().__init__(*args, **kwargs)

        app_main.httpx.AsyncClient = RoutedAsyncClient

    def _client(self) -> TestClient:
        return TestClient(app_main.app, client=("127.0.0.1", 50000))

    def test_non_stream_request_is_forwarded_and_logged(self) -> None:
        upstream = FastAPI()

        @upstream.post("/v1/generate")
        async def generate(request: Request):
            payload = await request.json()
            return JSONResponse({"ok": True, "prompt": payload["prompt"]})

        self._patch_upstream(upstream)

        with self._client() as client:
            response = client.post(
                "/v1/generate?trace=1",
                json={"model": "llama3", "prompt": "hello", "stream": False},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["prompt"], "hello")

            logs = client.get("/_monitor/api/requests").json()
            self.assertEqual(logs["total"], 1)
            item = logs["items"][0]
            self.assertEqual(item["path"], "/v1/generate")
            self.assertEqual(item["client_host"], "127.0.0.1")
            self.assertEqual(item["model"], "llama3")
            self.assertEqual(item["status_code"], 200)
            self.assertGreater(item["request_bytes"], 0)
            self.assertGreater(item["response_bytes"], 0)
            self.assertFalse(item["is_stream"])

            detail = client.get(f"/_monitor/api/requests/{item['id']}").json()
            self.assertEqual(detail["query_string"], "trace=1")
            self.assertEqual(detail["client_host"], "127.0.0.1")
            self.assertEqual(detail["model"], "llama3")
            self.assertIn('"prompt":"hello"', detail["request_body"].replace(" ", ""))
            self.assertIn('"ok":true', detail["response_body"].replace(" ", ""))

    def test_non_stream_openai_usage_is_logged(self) -> None:
        upstream = FastAPI()

        @upstream.post("/v1/responses")
        async def responses():
            return JSONResponse(
                {
                    "id": "resp_1",
                    "output_text": "hello",
                    "usage": {
                        "input_tokens": 11,
                        "input_tokens_details": {"cached_tokens": 3},
                        "output_tokens": 7,
                        "output_tokens_details": {"reasoning_tokens": 2},
                        "total_tokens": 18,
                    },
                }
            )

        self._patch_upstream(upstream)

        with self._client() as client:
            response = client.post("/v1/responses", json={"model": "gpt-test", "input": "hi"})
            self.assertEqual(response.status_code, 200)

            logs = client.get("/_monitor/api/requests").json()
            item = logs["items"][0]
            self.assertEqual(item["input_tokens"], 11)
            self.assertEqual(item["cached_input_tokens"], 3)
            self.assertEqual(item["output_tokens"], 7)
            self.assertEqual(item["reasoning_tokens"], 2)
            self.assertEqual(item["total_tokens"], 18)
            self.assertEqual(item["token_usage_source"], "openai_response_usage")

            stats = client.get("/_monitor/api/stats").json()
            self.assertEqual(stats["total_input_tokens"], 11)
            self.assertEqual(stats["total_output_tokens"], 7)
            self.assertEqual(stats["total_reasoning_tokens"], 2)
            self.assertEqual(stats["total_tokens"], 18)

    def test_openai_chat_completion_usage_is_logged(self) -> None:
        upstream = FastAPI()

        @upstream.post("/v1/chat/completions")
        async def chat_completions():
            return JSONResponse(
                {
                    "id": "chatcmpl_1",
                    "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                    "usage": {
                        "prompt_tokens": 64000,
                        "completion_tokens": 120,
                        "total_tokens": 64120,
                    },
                }
            )

        self._patch_upstream(upstream)

        with self._client() as client:
            response = client.post(
                "/v1/chat/completions",
                json={"model": "gpt-test", "messages": [{"role": "user", "content": "hi"}]},
            )
            self.assertEqual(response.status_code, 200)

            logs = client.get("/_monitor/api/requests").json()
            item = logs["items"][0]
            self.assertEqual(item["input_tokens"], 64000)
            self.assertEqual(item["output_tokens"], 120)
            self.assertEqual(item["total_tokens"], 64120)
            self.assertEqual(item["token_usage_source"], "openai_chat_completion_usage")

    def test_openai_power_of_1024_prompt_tokens_falls_back_to_request_estimate(self) -> None:
        upstream = FastAPI()

        @upstream.post("/v1/chat/completions")
        async def chat_completions():
            return JSONResponse(
                {
                    "id": "chatcmpl_1",
                    "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                    "usage": {
                        "prompt_tokens": 4096,
                        "completion_tokens": 7,
                        "total_tokens": 4103,
                    },
                }
            )

        self._patch_upstream(upstream)

        with self._client() as client:
            response = client.post(
                "/v1/chat/completions",
                json={"model": "gpt-test", "messages": [{"role": "user", "content": "abcd" * 100}]},
            )
            self.assertEqual(response.status_code, 200)

            logs = client.get("/_monitor/api/requests").json()
            item = logs["items"][0]
            self.assertNotEqual(item["input_tokens"], 4096)
            self.assertGreater(item["input_tokens"], 100)
            self.assertEqual(item["output_tokens"], 7)
            self.assertEqual(item["total_tokens"], item["input_tokens"] + 7)
            self.assertEqual(item["token_usage_source"], "openai_request_estimate")

    def test_stream_request_is_aggregated_and_logged_once(self) -> None:
        upstream = FastAPI()

        @upstream.post("/chat")
        async def chat():
            async def iterator():
                yield b'{"message":"first"}\n'
                yield b'{"message":"second"}\n'
                yield b'{"done":true}\n'

            return StreamingResponse(iterator(), media_type="application/x-ndjson")

        self._patch_upstream(upstream)

        with self._client() as client:
            with client.stream("POST", "/chat", json={"model": "llama3", "stream": True}) as response:
                self.assertEqual(response.status_code, 200)
                body = b"".join(response.iter_bytes())

            self.assertIn(b'{"message":"first"}', body)
            logs = client.get("/_monitor/api/requests").json()
            self.assertEqual(logs["total"], 1)
            item = logs["items"][0]
            self.assertTrue(item["is_stream"])
            self.assertEqual(item["response_bytes"], len(body))

            detail = client.get(f"/_monitor/api/requests/{item['id']}").json()
            self.assertIn('"done":true', detail["response_body"].replace(" ", ""))

    def test_ollama_chat_non_stream_usage_is_logged(self) -> None:
        upstream = FastAPI()

        @upstream.post("/api/chat")
        async def chat():
            return JSONResponse(
                {
                    "model": "llama3",
                    "message": {"role": "assistant", "content": "hello"},
                    "done": True,
                    "prompt_eval_count": 31,
                    "eval_count": 9,
                }
            )

        self._patch_upstream(upstream)

        with self._client() as client:
            response = client.post("/api/chat", json={"model": "llama3", "messages": [], "stream": False})
            self.assertEqual(response.status_code, 200)

            logs = client.get("/_monitor/api/requests").json()
            item = logs["items"][0]
            self.assertEqual(item["path"], "/api/chat")
            self.assertEqual(item["input_tokens"], 31)
            self.assertEqual(item["output_tokens"], 9)
            self.assertEqual(item["total_tokens"], 40)
            self.assertEqual(item["token_usage_source"], "ollama_chat_usage")

    def test_ollama_chat_stream_usage_is_logged_from_final_event(self) -> None:
        upstream = FastAPI()

        @upstream.post("/api/chat")
        async def chat():
            async def iterator():
                yield b'{"model":"llama3","message":{"content":"hel"},"done":false}\n'
                yield b'{"model":"llama3","message":{"content":"lo"},"done":false}\n'
                yield b'{"model":"llama3","done":true,"prompt_eval_count":44,"eval_count":12}\n'

            return StreamingResponse(iterator(), media_type="application/x-ndjson")

        self._patch_upstream(upstream)

        with self._client() as client:
            with client.stream("POST", "/api/chat", json={"model": "llama3", "messages": [], "stream": True}) as response:
                self.assertEqual(response.status_code, 200)
                body = b"".join(response.iter_bytes())

            self.assertIn(b'"done":true', body)
            logs = client.get("/_monitor/api/requests").json()
            item = logs["items"][0]
            self.assertTrue(item["is_stream"])
            self.assertEqual(item["input_tokens"], 44)
            self.assertEqual(item["output_tokens"], 12)
            self.assertEqual(item["total_tokens"], 56)
            self.assertEqual(item["token_usage_source"], "ollama_chat_usage")

    def test_stream_openai_completed_usage_is_logged(self) -> None:
        upstream = FastAPI()

        @upstream.post("/v1/responses")
        async def responses():
            async def iterator():
                yield b'data: {"type":"response.output_text.delta","delta":"Hel"}\n\n'
                yield b'data: {"type":"response.output_text.delta","delta":"lo"}\n\n'
                yield (
                    b'data: {"type":"response.completed","response":{"usage":'
                    b'{"input_tokens":12,"input_tokens_details":{"cached_tokens":4},'
                    b'"output_tokens":8,"output_tokens_details":{"reasoning_tokens":1},'
                    b'"total_tokens":20}}}\n\n'
                )

            return StreamingResponse(iterator(), media_type="text/event-stream")

        self._patch_upstream(upstream)

        with self._client() as client:
            with client.stream(
                "POST",
                "/v1/responses",
                json={"model": "gpt-test", "input": "hi", "stream": True},
            ) as response:
                self.assertEqual(response.status_code, 200)
                body = b"".join(response.iter_bytes())

            self.assertIn(b"response.output_text.delta", body)
            logs = client.get("/_monitor/api/requests").json()
            item = logs["items"][0]
            self.assertTrue(item["is_stream"])
            self.assertEqual(item["input_tokens"], 12)
            self.assertEqual(item["cached_input_tokens"], 4)
            self.assertEqual(item["output_tokens"], 8)
            self.assertEqual(item["reasoning_tokens"], 1)
            self.assertEqual(item["total_tokens"], 20)
            self.assertEqual(item["token_usage_source"], "openai_stream_usage")
            detail = client.get(f"/_monitor/api/requests/{item['id']}").json()
            self.assertEqual(detail["output_text_delta"], "Hello")

    def test_openai_stream_zero_usage_falls_back_to_request_estimate(self) -> None:
        upstream = FastAPI()

        @upstream.post("/v1/responses")
        async def responses():
            async def iterator():
                yield b'data: {"type":"response.output_text.delta","delta":"ok"}\n\n'
                yield (
                    b'data: {"type":"response.completed","response":{"usage":'
                    b'{"input_tokens":0,"input_tokens_details":{"cached_tokens":0},'
                    b'"output_tokens":0,"output_tokens_details":{"reasoning_tokens":0},'
                    b'"total_tokens":0}}}\n\n'
                )

            return StreamingResponse(iterator(), media_type="text/event-stream")

        self._patch_upstream(upstream)

        with self._client() as client:
            long_prompt = "abcd" * 100
            with client.stream(
                "POST",
                "/v1/responses",
                json={"model": "gpt-test", "input": long_prompt, "stream": True},
            ) as response:
                self.assertEqual(response.status_code, 200)
                _ = b"".join(response.iter_bytes())

            logs = client.get("/_monitor/api/requests").json()
            item = logs["items"][0]
            self.assertGreater(item["input_tokens"], 100)
            self.assertEqual(item["output_tokens"], 0)
            self.assertEqual(item["total_tokens"], item["input_tokens"])
            self.assertEqual(item["token_usage_source"], "openai_request_estimate")

    def test_malformed_stream_events_leave_usage_empty(self) -> None:
        upstream = FastAPI()

        @upstream.post("/v1/responses")
        async def responses():
            async def iterator():
                yield b"data: not-json\n\n"
                yield b'data: {"type":"response.output_text.delta","delta":"ok"}\n\n'
                yield b"data: [DONE]\n\n"

            return StreamingResponse(iterator(), media_type="text/event-stream")

        self._patch_upstream(upstream)

        with self._client() as client:
            with client.stream(
                "POST",
                "/v1/responses",
                json={"model": "gpt-test", "input": "hi", "stream": True},
            ) as response:
                self.assertEqual(response.status_code, 200)
                body = b"".join(response.iter_bytes())

            self.assertIn(b"not-json", body)
            logs = client.get("/_monitor/api/requests").json()
            item = logs["items"][0]
            self.assertGreater(item["input_tokens"], 0)
            self.assertIsNone(item["output_tokens"])
            self.assertEqual(item["total_tokens"], item["input_tokens"])
            self.assertEqual(item["token_usage_source"], "openai_request_estimate")

    def test_stream_request_progress_is_recorded_during_iteration(self) -> None:
        class SpyDispatcher:
            def __init__(self) -> None:
                self.progress_updates: list[dict[str, object]] = []
                self.final_updates: list[dict[str, object]] = []

            def submit_progress(self, request_id: str, payload: dict[str, object]) -> None:
                self.progress_updates.append({"request_id": request_id, **payload})

            def submit_finalize(self, request_id: str, payload: dict[str, object]) -> None:
                self.final_updates.append({"request_id": request_id, **payload})

        class FakeResponse:
            def __init__(self) -> None:
                self.status_code = 200
                self.headers = httpx.Headers({"content-type": "application/x-ndjson"})
                self.closed = False

            async def aiter_raw(self):
                yield b'{"message":"first"}\n'
                await asyncio.sleep(0.6)
                yield b'{"message":"second"}\n'

            async def aclose(self) -> None:
                self.closed = True

        spy_dispatcher = SpyDispatcher()

        async def scenario() -> None:
            response = await app_main._stream_proxy_response(
                request_id="stream-1",
                log_dispatcher=spy_dispatcher,  # type: ignore[arg-type]
                upstream_response=FakeResponse(),
                response_headers={"content-type": "application/x-ndjson"},
                started_monotonic=0.0,
                is_stream=True,
            )
            iterator = response.body_iterator
            first_chunk = await iterator.__anext__()
            self.assertIn(b'{"message":"first"}', first_chunk)
            self.assertEqual(len(spy_dispatcher.progress_updates), 1)

            await asyncio.sleep(0.65)
            self.assertGreaterEqual(len(spy_dispatcher.progress_updates), 2)
            first_progress = spy_dispatcher.progress_updates[-1]
            self.assertEqual(first_progress["response_bytes"], len(first_chunk))
            self.assertIn('"message":"first"', str(first_progress["response_body"]).replace(" ", ""))
            self.assertNotIn('"message":"second"', str(first_progress["response_body"]).replace(" ", ""))

            second_chunk = await iterator.__anext__()
            self.assertIn(b'{"message":"second"}', second_chunk)

            remaining = [chunk async for chunk in iterator]
            self.assertEqual(remaining, [])
            self.assertEqual(len(spy_dispatcher.final_updates), 1)
            final_update = spy_dispatcher.final_updates[0]
            self.assertIn('"message":"second"', str(final_update["response_body"]).replace(" ", ""))

        asyncio.run(scenario())

    def test_upstream_failure_returns_502_and_is_logged(self) -> None:
        class BrokenAsyncClient(httpx.AsyncClient):
            async def send(self, *args, **kwargs):
                raise httpx.ConnectError("upstream unavailable")

        app_main.httpx.AsyncClient = BrokenAsyncClient

        with self._client() as client:
            response = client.post("/embeddings", json={"model": "nomic-embed-text", "prompt": "hello"})
            self.assertEqual(response.status_code, 502)
            payload = response.json()
            self.assertEqual(payload["detail"], "failed to reach olala upstream")

            logs = client.get("/_monitor/api/requests").json()
            self.assertEqual(logs["total"], 1)
            item = logs["items"][0]
            self.assertEqual(item["status_code"], 502)

            detail = client.get(f"/_monitor/api/requests/{item['id']}").json()
            self.assertIn("upstream unavailable", detail["error_text"])

    def test_root_request_is_forwarded(self) -> None:
        upstream = FastAPI()

        @upstream.get("/")
        async def index():
            return JSONResponse({"hello": "world"})

        self._patch_upstream(upstream)

        with self._client() as client:
            response = client.get("/")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"hello": "world"})

            logs = client.get("/_monitor/api/requests").json()
            self.assertEqual(logs["total"], 0)

    def test_monitor_requests_are_not_logged(self) -> None:
        with self._client() as client:
            monitor_page = client.get("/_monitor")
            self.assertEqual(monitor_page.status_code, 200)

            stats = client.get("/_monitor/api/stats")
            self.assertEqual(stats.status_code, 200)

            logs = client.get("/_monitor/api/requests").json()
            self.assertEqual(logs["total"], 0)

    def test_browser_asset_requests_are_forwarded_without_logging(self) -> None:
        upstream = FastAPI()

        @upstream.get("/favicon.ico")
        async def favicon():
            return Response(content=b"icon", media_type="image/x-icon")

        self._patch_upstream(upstream)

        with self._client() as client:
            response = client.get("/favicon.ico")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"icon")

            logs = client.get("/_monitor/api/requests").json()
            self.assertEqual(logs["total"], 0)

    def test_well_known_requests_are_forwarded_without_logging(self) -> None:
        upstream = FastAPI()

        @upstream.get("/.well-known/openid-configuration")
        async def well_known():
            return JSONResponse({"issuer": "upstream"})

        self._patch_upstream(upstream)

        with self._client() as client:
            response = client.get("/.well-known/openid-configuration")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"issuer": "upstream"})

            logs = client.get("/_monitor/api/requests").json()
            self.assertEqual(logs["total"], 0)

    def test_request_list_defaults_to_ten_items_per_page(self) -> None:
        upstream = FastAPI()

        @upstream.get("/api/paged")
        async def paged():
            return JSONResponse({"ok": True})

        self._patch_upstream(upstream)

        with self._client() as client:
            for _ in range(12):
                response = client.get("/api/paged")
                self.assertEqual(response.status_code, 200)

            first_page = client.get("/_monitor/api/requests").json()
            self.assertEqual(first_page["limit"], 10)
            self.assertEqual(first_page["total"], 12)
            self.assertEqual(len(first_page["items"]), 10)

            second_page = client.get("/_monitor/api/requests?offset=10").json()
            self.assertEqual(len(second_page["items"]), 2)

    def test_remote_proxy_request_requires_bearer_token(self) -> None:
        app_main.settings = Settings(
            listen_host="127.0.0.1",
            listen_port=11434,
            olala_base_url="http://upstream.test",
            sqlite_path=self.db_path,
            request_preview_limit=20000,
            app_title="Test Monitor",
            api_keys=("secret-key",),
            auth_enabled=True,
            local_bypass=False,
            config_path=self.db_path.parent / "config.toml",
        )
        upstream = FastAPI()

        @upstream.get("/api/tags")
        async def tags():
            return JSONResponse({"models": []})

        self._patch_upstream(upstream)

        with self._client() as client:
            unauthorized = client.get("/api/tags")
            self.assertEqual(unauthorized.status_code, 401)

            authorized = client.get("/api/tags", headers={"Authorization": "Bearer secret-key"})
            self.assertEqual(authorized.status_code, 200)
            self.assertEqual(authorized.json(), {"models": []})

    def test_monitor_api_requires_bearer_token_when_local_bypass_is_disabled(self) -> None:
        app_main.settings = Settings(
            listen_host="127.0.0.1",
            listen_port=11434,
            olala_base_url="http://upstream.test",
            sqlite_path=self.db_path,
            request_preview_limit=20000,
            app_title="Test Monitor",
            api_keys=("secret-key",),
            auth_enabled=True,
            local_bypass=False,
            config_path=self.db_path.parent / "config.toml",
        )

        with self._client() as client:
            monitor_page = client.get("/_monitor")
            self.assertEqual(monitor_page.status_code, 200)

            unauthorized = client.get("/_monitor/api/stats")
            self.assertEqual(unauthorized.status_code, 401)

            authorized = client.get("/_monitor/api/stats", headers={"Authorization": "Bearer secret-key"})
            self.assertEqual(authorized.status_code, 200)

    def test_auth_can_be_disabled_for_monitor_only_mode(self) -> None:
        app_main.settings = Settings(
            listen_host="127.0.0.1",
            listen_port=11434,
            olala_base_url="http://upstream.test",
            sqlite_path=self.db_path,
            request_preview_limit=20000,
            app_title="Test Monitor",
            api_keys=("secret-key",),
            auth_enabled=False,
            local_bypass=False,
            config_path=self.db_path.parent / "config.toml",
        )
        upstream = FastAPI()

        @upstream.get("/api/tags")
        async def tags():
            return JSONResponse({"models": []})

        self._patch_upstream(upstream)

        with TestClient(app_main.app) as client:
            response = client.get("/api/tags")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"models": []})

            stats = client.get("/_monitor/api/stats")
            self.assertEqual(stats.status_code, 200)

    def test_monitor_page_does_not_expose_auth_toggle(self) -> None:
        with self._client() as client:
            response = client.get("/_monitor")
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("authEnabledToggle", response.text)
            self.assertNotIn("id=\"apiKeyInput\"", response.text)
            self.assertNotIn("id=\"saveApiKeyButton\"", response.text)
            self.assertIn("modalApiKeyInput", response.text)


if __name__ == "__main__":
    unittest.main()
