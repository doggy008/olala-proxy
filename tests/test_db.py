from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.db import RequestRepository


class RequestRepositoryTestCase(unittest.TestCase):
    def test_initialize_adds_client_host_to_existing_database(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "proxy.db"
            conn = sqlite3.connect(db_path)
            conn.execute(
                """
                CREATE TABLE request_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id TEXT UNIQUE,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    method TEXT NOT NULL,
                    path TEXT NOT NULL,
                    query_string TEXT NOT NULL,
                    upstream_url TEXT NOT NULL,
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
                    error_text TEXT
                )
                """
            )
            conn.commit()
            conn.close()

            repository = RequestRepository(db_path)
            try:
                repository.initialize()
                columns = {
                    row[1]
                    for row in repository._get_connection().execute("PRAGMA table_info(request_logs)").fetchall()
                }
                self.assertIn("client_host", columns)
            finally:
                repository.close()


if __name__ == "__main__":
    unittest.main()
