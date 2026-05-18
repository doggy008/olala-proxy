from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any


class RequestRepository:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self._connection: sqlite3.Connection | None = None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def initialize(self) -> None:
        with self._lock:
            if self._connection is None:
                self._connection = sqlite3.connect(self.db_path, check_same_thread=False)
                self._connection.row_factory = sqlite3.Row
            conn = self._connection
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS request_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id TEXT UNIQUE,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    method TEXT NOT NULL,
                    path TEXT NOT NULL,
                    query_string TEXT NOT NULL,
                    upstream_url TEXT NOT NULL,
                    client_host TEXT,
                    model TEXT,
                    request_headers TEXT NOT NULL,
                    request_body TEXT,
                    request_bytes INTEGER NOT NULL,
                    status_code INTEGER,
                    response_headers TEXT,
                    response_body TEXT,
                    response_bytes INTEGER,
                    duration_ms REAL,
                    is_stream INTEGER NOT NULL DEFAULT 0,
                    error_text TEXT,
                    input_tokens INTEGER,
                    cached_input_tokens INTEGER,
                    output_tokens INTEGER,
                    reasoning_tokens INTEGER,
                    total_tokens INTEGER,
                    token_usage_source TEXT,
                    output_text_delta TEXT
                )
                """
            )
            self._ensure_column(conn, "request_id", "TEXT")
            self._ensure_column(conn, "client_host", "TEXT")
            self._ensure_column(conn, "model", "TEXT")
            self._ensure_column(conn, "input_tokens", "INTEGER")
            self._ensure_column(conn, "cached_input_tokens", "INTEGER")
            self._ensure_column(conn, "output_tokens", "INTEGER")
            self._ensure_column(conn, "reasoning_tokens", "INTEGER")
            self._ensure_column(conn, "total_tokens", "INTEGER")
            self._ensure_column(conn, "token_usage_source", "TEXT")
            self._ensure_column(conn, "output_text_delta", "TEXT")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_request_logs_request_id ON request_logs(request_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_request_logs_started_at ON request_logs(started_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_request_logs_path ON request_logs(path)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_request_logs_status_code ON request_logs(status_code)"
            )
            conn.commit()

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def insert_log(self, request_id: str, payload: dict[str, Any]) -> None:
        with self._lock:
            conn = self._get_connection()
            conn.execute(
                """
                INSERT INTO request_logs (
                    request_id,
                    started_at,
                    method,
                    path,
                    query_string,
                    upstream_url,
                    client_host,
                    model,
                    request_headers,
                    request_body,
                    request_bytes,
                    is_stream
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    request_id,
                    payload["started_at"],
                    payload["method"],
                    payload["path"],
                    payload["query_string"],
                    payload["upstream_url"],
                    payload.get("client_host"),
                    payload.get("model"),
                    self._dump(payload["request_headers"]),
                    payload["request_body"],
                    payload["request_bytes"],
                    int(payload["is_stream"]),
                ),
            )
            conn.commit()

    def finalize_log(self, request_id: str, payload: dict[str, Any]) -> None:
        with self._lock:
            conn = self._get_connection()
            conn.execute(
                """
                UPDATE request_logs
                SET finished_at = ?,
                    status_code = ?,
                    response_headers = ?,
                    response_body = ?,
                    response_bytes = ?,
                    duration_ms = ?,
                    is_stream = ?,
                    error_text = ?,
                    input_tokens = ?,
                    cached_input_tokens = ?,
                    output_tokens = ?,
                    reasoning_tokens = ?,
                    total_tokens = ?,
                    token_usage_source = ?,
                    output_text_delta = ?
                WHERE request_id = ?
                """,
                (
                    payload["finished_at"],
                    payload["status_code"],
                    self._dump(payload["response_headers"]),
                    payload["response_body"],
                    payload["response_bytes"],
                    payload["duration_ms"],
                    int(payload["is_stream"]),
                    payload["error_text"],
                    payload.get("input_tokens"),
                    payload.get("cached_input_tokens"),
                    payload.get("output_tokens"),
                    payload.get("reasoning_tokens"),
                    payload.get("total_tokens"),
                    payload.get("token_usage_source"),
                    payload.get("output_text_delta"),
                    request_id,
                ),
            )
            conn.commit()

    def update_log_progress(self, request_id: str, payload: dict[str, Any]) -> None:
        with self._lock:
            conn = self._get_connection()
            conn.execute(
                """
                UPDATE request_logs
                SET status_code = ?,
                    response_headers = ?,
                    response_body = ?,
                    response_bytes = ?,
                    is_stream = ?,
                    error_text = ?
                WHERE request_id = ?
                """,
                (
                    payload["status_code"],
                    self._dump(payload["response_headers"]),
                    payload["response_body"],
                    payload["response_bytes"],
                    int(payload["is_stream"]),
                    payload["error_text"],
                    request_id,
                ),
            )
            conn.commit()

    def list_logs(
        self,
        *,
        limit: int,
        offset: int,
        path: str | None = None,
        status_code: int | None = None,
    ) -> list[dict[str, Any]]:
        query = """
            SELECT
                id,
                started_at,
                finished_at,
                method,
                path,
                query_string,
                upstream_url,
                client_host,
                model,
                request_bytes,
                status_code,
                    response_bytes,
                    duration_ms,
                    is_stream,
                    error_text,
                    input_tokens,
                    cached_input_tokens,
                    output_tokens,
                    reasoning_tokens,
                    total_tokens,
                    token_usage_source,
                    output_text_delta
            FROM request_logs
        """
        conditions: list[str] = []
        params: list[Any] = []
        if path:
            conditions.append("path = ?")
            params.append(path)
        if status_code is not None:
            conditions.append("status_code = ?")
            params.append(status_code)
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY started_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        with self._lock:
            conn = self._get_connection()
            rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def count_logs(self, *, path: str | None = None, status_code: int | None = None) -> int:
        query = "SELECT COUNT(*) AS count FROM request_logs"
        conditions: list[str] = []
        params: list[Any] = []
        if path:
            conditions.append("path = ?")
            params.append(path)
        if status_code is not None:
            conditions.append("status_code = ?")
            params.append(status_code)
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        with self._lock:
            conn = self._get_connection()
            row = conn.execute(query, params).fetchone()
        return int(row["count"]) if row else 0

    def get_log(self, log_id: int) -> dict[str, Any] | None:
        with self._lock:
            conn = self._get_connection()
            row = conn.execute(
                """
                SELECT *
                FROM request_logs
                WHERE id = ?
                """,
                (log_id,),
            ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["request_headers"] = self._load(data["request_headers"])
        data["response_headers"] = self._load(data["response_headers"])
        return data

    def get_stats(self) -> dict[str, Any]:
        with self._lock:
            conn = self._get_connection()
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_requests,
                    SUM(CASE WHEN status_code >= 400 OR error_text IS NOT NULL THEN 1 ELSE 0 END) AS error_requests,
                    AVG(duration_ms) AS avg_duration_ms,
                    COALESCE(SUM(request_bytes), 0) AS total_request_bytes,
                    COALESCE(SUM(response_bytes), 0) AS total_response_bytes,
                    COALESCE(SUM(input_tokens), 0) AS total_input_tokens,
                    COALESCE(SUM(cached_input_tokens), 0) AS total_cached_input_tokens,
                    COALESCE(SUM(output_tokens), 0) AS total_output_tokens,
                    COALESCE(SUM(reasoning_tokens), 0) AS total_reasoning_tokens,
                    COALESCE(SUM(total_tokens), 0) AS total_tokens
                FROM request_logs
                """
            ).fetchone()
        return {
            "total_requests": int(row["total_requests"] or 0),
            "error_requests": int(row["error_requests"] or 0),
            "avg_duration_ms": float(row["avg_duration_ms"] or 0.0),
            "total_request_bytes": int(row["total_request_bytes"] or 0),
            "total_response_bytes": int(row["total_response_bytes"] or 0),
            "total_input_tokens": int(row["total_input_tokens"] or 0),
            "total_cached_input_tokens": int(row["total_cached_input_tokens"] or 0),
            "total_output_tokens": int(row["total_output_tokens"] or 0),
            "total_reasoning_tokens": int(row["total_reasoning_tokens"] or 0),
            "total_tokens": int(row["total_tokens"] or 0),
        }

    def _get_connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise RuntimeError("repository has not been initialized")
        return self._connection

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, column_name: str, column_type: str) -> None:
        rows = conn.execute("PRAGMA table_info(request_logs)").fetchall()
        known_columns = {row[1] for row in rows}
        if column_name not in known_columns:
            conn.execute(f"ALTER TABLE request_logs ADD COLUMN {column_name} {column_type}")

    @staticmethod
    def _dump(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False)

    @staticmethod
    def _load(value: str | None) -> Any:
        if value is None:
            return None
        return json.loads(value)
