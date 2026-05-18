from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin
from uuid import uuid4

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.config import ROOT_DIR, Settings, get_settings
from app.db import RequestRepository
from app.log_dispatcher import LogDispatcher
from app.token_usage import empty_usage, parse_non_stream_usage, parse_ollama_chat_usage, parse_stream_usage


settings = get_settings()
templates = Jinja2Templates(directory=str(ROOT_DIR / "templates"))
repository = RequestRepository(settings.sqlite_path)
MONITOR_PREFIX = "/_monitor"
WELL_KNOWN_PREFIX = "/.well-known"
STREAM_PROGRESS_FLUSH_INTERVAL = 0.5
MODEL_PATH_PREFIXES = ("/api/", "/v1/")
MODEL_PATHS = {
    "/api",
    "/v1",
    "/chat",
    "/generate",
    "/embeddings",
    "/embed",
    "/completion",
    "/completions",
    "/models",
    "/tags",
}
IGNORED_BROWSER_PATHS = {
    "/",
    "/favicon.ico",
    "/robots.txt",
    "/apple-touch-icon.png",
    "/apple-touch-icon-precomposed.png",
}


def reload_runtime_settings(new_settings: Settings) -> None:
    global settings, repository
    repository.close()
    settings = new_settings
    repository = RequestRepository(settings.sqlite_path)


def update_auth_runtime(enabled: bool) -> None:
    global settings
    settings = replace(settings, auth_enabled=enabled)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _truncate_text(value: str | None) -> str | None:
    if value is None:
        return None
    if len(value) <= settings.request_preview_limit:
        return value
    return value[: settings.request_preview_limit]


def _headers_to_dict(headers: httpx.Headers | dict[str, str]) -> dict[str, str]:
    return {key: value for key, value in headers.items()}


def _filter_request_headers(headers: dict[str, str]) -> dict[str, str]:
    filtered = dict(headers)
    filtered.pop("host", None)
    filtered.pop("content-length", None)
    return filtered


def _guess_streaming(request_body: bytes, content_type: str | None) -> bool:
    if content_type and "application/x-ndjson" in content_type:
        return True
    try:
        payload = json.loads(request_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    return bool(payload.get("stream"))


def _extract_request_model(request_body: bytes) -> str | None:
    try:
        payload = json.loads(request_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    model = payload.get("model")
    return model if isinstance(model, str) and model else None


def _is_internal_monitor_path(path: str) -> bool:
    return path == MONITOR_PREFIX or path.startswith(f"{MONITOR_PREFIX}/")


def _should_skip_logging(path: str) -> bool:
    return not _is_model_related_path(path)


def _is_model_related_path(path: str) -> bool:
    if path in IGNORED_BROWSER_PATHS:
        return False
    if path == WELL_KNOWN_PREFIX or path.startswith(f"{WELL_KNOWN_PREFIX}/"):
        return False
    if path in MODEL_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in MODEL_PATH_PREFIXES)


def _is_loopback_client(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return host == "::1" or host.startswith("127.")


def _is_authorized(request: Request) -> bool:
    if not settings.auth_enabled:
        return True
    if settings.local_bypass and _is_loopback_client(request):
        return True
    if not settings.api_keys:
        return False
    authorization = request.headers.get("authorization", "")
    scheme, _, token = authorization.partition(" ")
    return scheme.lower() == "bearer" and bool(token) and token in settings.api_keys


def _require_authorized(request: Request) -> None:
    if not _is_authorized(request):
        raise HTTPException(
            status_code=401,
            detail="missing or invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )


def _require_local_or_authorized(request: Request) -> None:
    if settings.local_bypass and _is_loopback_client(request):
        return
    _require_authorized(request)


@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    repository.initialize()
    http_client = httpx.AsyncClient(timeout=None)
    log_dispatcher = LogDispatcher(repository)
    await log_dispatcher.start()
    app_instance.state.http_client = http_client
    app_instance.state.log_dispatcher = log_dispatcher
    try:
        yield
    finally:
        await log_dispatcher.stop()
        await http_client.aclose()
        repository.close()


app = FastAPI(title=settings.app_title, lifespan=lifespan)
app.mount(f"{MONITOR_PREFIX}/static", StaticFiles(directory=str(ROOT_DIR / "static")), name="static")


@app.get(f"{MONITOR_PREFIX}/healthz")
async def healthcheck() -> dict[str, str]:
    return {"status": "ok"}


@app.get(MONITOR_PREFIX, response_class=HTMLResponse)
async def monitor_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="monitor.html",
        context={
            "title": settings.app_title,
            "monitor_prefix": MONITOR_PREFIX,
        },
    )


@app.get(f"{MONITOR_PREFIX}/api/requests")
async def list_requests(
    request: Request,
    limit: int = Query(default=10, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    path: str | None = Query(default=None),
    status_code: int | None = Query(default=None),
) -> dict[str, Any]:
    _require_authorized(request)
    await request.app.state.log_dispatcher.flush()
    items = repository.list_logs(limit=limit, offset=offset, path=path, status_code=status_code)
    total = repository.count_logs(path=path, status_code=status_code)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@app.get(f"{MONITOR_PREFIX}/api/requests/{{log_id}}")
async def get_request(request: Request, log_id: int) -> dict[str, Any]:
    _require_authorized(request)
    await request.app.state.log_dispatcher.flush()
    item = repository.get_log(log_id)
    if item is None:
        raise HTTPException(status_code=404, detail="request log not found")
    return item


@app.get(f"{MONITOR_PREFIX}/api/stats")
async def get_stats(request: Request) -> dict[str, Any]:
    _require_authorized(request)
    await request.app.state.log_dispatcher.flush()
    return repository.get_stats()


@app.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
)
async def proxy_request(path: str, request: Request) -> Response:
    request_body = await request.body()
    request_headers = _headers_to_dict(request.headers)
    filtered_headers = _filter_request_headers(request_headers)
    http_client: httpx.AsyncClient = request.app.state.http_client
    log_dispatcher: LogDispatcher = request.app.state.log_dispatcher
    upstream_path = f"/{path}" if path else "/"
    if _is_internal_monitor_path(upstream_path):
        raise HTTPException(status_code=404, detail="not found")
    _require_authorized(request)
    skip_logging = _should_skip_logging(upstream_path)
    query_string = str(request.url.query)
    upstream_url = urljoin(settings.olala_base_url.rstrip("/") + "/", upstream_path.lstrip("/"))
    if query_string:
        upstream_url = f"{upstream_url}?{query_string}"

    is_stream = _guess_streaming(request_body, request_headers.get("content-type"))
    request_model = _extract_request_model(request_body)
    started_monotonic = time.perf_counter()
    request_id: str | None = None
    if not skip_logging:
        request_id = uuid4().hex
        started_at = _utc_now()
        log_dispatcher.submit_create(
            request_id,
            {
                "started_at": started_at,
                "method": request.method,
                "path": upstream_path,
                "query_string": query_string,
                "upstream_url": upstream_url,
                "client_host": request.client.host if request.client else None,
                "model": request_model,
                "request_headers": request_headers,
                "request_body": _truncate_text(request_body.decode("utf-8", errors="replace")),
                "request_bytes": len(request_body),
                "is_stream": is_stream,
            },
        )

    transport_error: str | None = None
    upstream_response: httpx.Response | None = None
    try:
        upstream_request = http_client.build_request(
            method=request.method,
            url=upstream_url,
            headers=filtered_headers,
            content=request_body,
        )
        upstream_response = await http_client.send(upstream_request, stream=True)
    except httpx.HTTPError as exc:
        transport_error = str(exc)

    if transport_error is not None or upstream_response is None:
        finished_at = _utc_now()
        duration_ms = (time.perf_counter() - started_monotonic) * 1000
        if request_id is not None:
            log_dispatcher.submit_finalize(
                request_id,
                {
                    "finished_at": finished_at,
                    "status_code": 502,
                    "response_headers": {},
                    "response_body": None,
                    "response_bytes": 0,
                    "duration_ms": duration_ms,
                    "is_stream": is_stream,
                    "error_text": transport_error or "unknown upstream error",
                    **empty_usage(),
                },
            )
        return JSONResponse(
            status_code=502,
            content={"detail": "failed to reach olala upstream", "error": transport_error},
        )

    response_headers = _headers_to_dict(upstream_response.headers)
    response_content_type = response_headers.get("content-type", "")
    is_stream = is_stream or "application/x-ndjson" in response_content_type

    if is_stream:
        return await _stream_proxy_response(
            request_id=request_id,
            log_dispatcher=log_dispatcher,
            upstream_response=upstream_response,
            response_headers=response_headers,
            started_monotonic=started_monotonic,
            is_stream=True,
            upstream_path=upstream_path,
            request_body=request_body,
        )

    response_body = await upstream_response.aread()
    await upstream_response.aclose()
    finished_at = _utc_now()
    duration_ms = (time.perf_counter() - started_monotonic) * 1000
    token_usage = (
        parse_ollama_chat_usage(response_body)
        if upstream_path == "/api/chat"
        else parse_non_stream_usage(response_body, request_body)
    )
    if request_id is not None:
        log_dispatcher.submit_finalize(
            request_id,
            {
                "finished_at": finished_at,
                "status_code": upstream_response.status_code,
                "response_headers": response_headers,
                "response_body": _truncate_text(response_body.decode("utf-8", errors="replace")),
                "response_bytes": len(response_body),
                "duration_ms": duration_ms,
                "is_stream": False,
                "error_text": None,
                **token_usage.without_delta(),
            },
        )
    passthrough_headers = {
        key: value
        for key, value in response_headers.items()
        if key.lower() not in {"content-length", "transfer-encoding", "connection"}
    }
    return Response(
        content=response_body,
        status_code=upstream_response.status_code,
        headers=passthrough_headers,
        media_type=response_headers.get("content-type"),
    )


async def _stream_proxy_response(
    *,
    request_id: str | None,
    log_dispatcher: LogDispatcher,
    upstream_response: httpx.Response,
    response_headers: dict[str, str],
    started_monotonic: float,
    is_stream: bool,
    upstream_path: str = "",
    request_body: bytes | None = None,
) -> StreamingResponse:
    collected = bytearray()
    status_code = upstream_response.status_code

    if request_id is not None:
        log_dispatcher.submit_progress(
            request_id,
            {
                "status_code": status_code,
                "response_headers": response_headers,
                "response_body": "",
                "response_bytes": 0,
                "is_stream": is_stream,
                "error_text": None,
            },
        )

    async def progress_pump():
        last_reported_bytes = 0
        while True:
            await asyncio.sleep(STREAM_PROGRESS_FLUSH_INTERVAL)
            current_bytes = len(collected)
            if request_id is None or current_bytes == 0 or current_bytes == last_reported_bytes:
                continue
            log_dispatcher.submit_progress(
                request_id,
                {
                    "status_code": status_code,
                    "response_headers": response_headers,
                    "response_body": _truncate_text(collected.decode("utf-8", errors="replace")),
                    "response_bytes": current_bytes,
                    "is_stream": is_stream,
                    "error_text": None,
                },
            )
            last_reported_bytes = current_bytes

    progress_task = None
    if request_id is not None:
        progress_task = asyncio.create_task(progress_pump(), name=f"stream-progress-{request_id}")

    async def iterator():
        error_text: str | None = None
        try:
            async for chunk in upstream_response.aiter_raw():
                collected.extend(chunk)
                yield chunk
        except Exception as exc:
            error_text = str(exc)
            raise
        finally:
            if progress_task is not None:
                progress_task.cancel()
                with suppress(asyncio.CancelledError):
                    await progress_task
            await upstream_response.aclose()
            finished_at = _utc_now()
            duration_ms = (time.perf_counter() - started_monotonic) * 1000
            token_usage = (
                parse_ollama_chat_usage(bytes(collected))
                if upstream_path == "/api/chat"
                else parse_stream_usage(bytes(collected), request_body)
            )
            if request_id is not None:
                log_dispatcher.submit_finalize(
                    request_id,
                    {
                        "finished_at": finished_at,
                        "status_code": status_code,
                        "response_headers": response_headers,
                        "response_body": _truncate_text(collected.decode("utf-8", errors="replace")),
                        "response_bytes": len(collected),
                        "duration_ms": duration_ms,
                        "is_stream": is_stream,
                        "error_text": error_text,
                        **token_usage.without_delta(),
                    },
                )

    passthrough_headers = {
        key: value
        for key, value in response_headers.items()
        if key.lower() not in {"content-length", "transfer-encoding", "connection"}
    }
    return StreamingResponse(
        iterator(),
        status_code=status_code,
        headers=passthrough_headers,
        media_type=response_headers.get("content-type"),
    )
