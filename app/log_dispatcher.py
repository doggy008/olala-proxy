from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Literal

from app.db import RequestRepository


@dataclass(slots=True)
class LogEvent:
    event_type: Literal["create", "progress", "finalize"]
    request_id: str
    payload: dict[str, Any]


class LogDispatcher:
    def __init__(self, repository: RequestRepository) -> None:
        self.repository = repository
        self.queue: asyncio.Queue[LogEvent | None] = asyncio.Queue()
        self.worker_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self.worker_task is None:
            self.worker_task = asyncio.create_task(self._worker(), name="log-dispatcher-worker")

    async def stop(self) -> None:
        if self.worker_task is None:
            return
        await self.flush()
        await self.queue.put(None)
        await self.worker_task
        self.worker_task = None

    async def flush(self) -> None:
        await self.queue.join()

    def submit_create(self, request_id: str, payload: dict[str, Any]) -> None:
        self._submit(LogEvent(event_type="create", request_id=request_id, payload=payload))

    def submit_progress(self, request_id: str, payload: dict[str, Any]) -> None:
        self._submit(LogEvent(event_type="progress", request_id=request_id, payload=payload))

    def submit_finalize(self, request_id: str, payload: dict[str, Any]) -> None:
        self._submit(LogEvent(event_type="finalize", request_id=request_id, payload=payload))

    def _submit(self, event: LogEvent) -> None:
        if self.worker_task is None:
            raise RuntimeError("log dispatcher has not been started")
        self.queue.put_nowait(event)

    async def _worker(self) -> None:
        while True:
            event = await self.queue.get()
            try:
                if event is None:
                    return
                if event.event_type == "create":
                    await asyncio.to_thread(self.repository.insert_log, event.request_id, event.payload)
                elif event.event_type == "progress":
                    await asyncio.to_thread(self.repository.update_log_progress, event.request_id, event.payload)
                else:
                    await asyncio.to_thread(self.repository.finalize_log, event.request_id, event.payload)
            finally:
                self.queue.task_done()

