"""Durable Firebase-backed upload/delete queue workers."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

from firebase_manager import FirebaseManager
from storage_manager import StorageManager

BatchCompleteCallback = Callable[[Any, str], Awaitable[None]]


class QueueManager:
    def __init__(self, firebase: FirebaseManager, storage: StorageManager,
                 *, retry_seconds: int = 20,
                 on_batch_complete: BatchCompleteCallback | None = None) -> None:
        self.firebase = firebase
        self.storage = storage
        self.retry_seconds = retry_seconds
        self.on_batch_complete = on_batch_complete
        self.log = logging.getLogger("cloudstoringbot.queue")
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._queued: set[str] = set()
        self._lock = asyncio.Lock()
        self._worker: asyncio.Task | None = None
        self._stopping = False
        self._bot: Any = None

    async def start(self, bot: Any) -> None:
        self._bot = bot
        self._stopping = False
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run(), name="cloudstoring-upload-worker")
        await self.recover_pending()

    async def stop(self) -> None:
        self._stopping = True
        if self._worker:
            self._worker.cancel()
            try:
                await self._worker
            except asyncio.CancelledError:
                pass
            self._worker = None

    async def enqueue(self, file_id: str) -> None:
        if not file_id or file_id in self._queued:
            return
        self._queued.add(file_id)
        await self._queue.put(file_id)

    async def recover_pending(self) -> None:
        if not self.firebase.enabled:
            return
        try:
            for file_id in await asyncio.to_thread(self.firebase.list_due_uploads, 100):
                await self.enqueue(file_id)
        except Exception:
            self.log.exception("Could not recover pending uploads from Firebase")

    async def scan_pending(self) -> None:
        await self.recover_pending()
        await self.retry_due_deletes()

    async def _run(self) -> None:
        while not self._stopping:
            file_id = await self._queue.get()
            try:
                async with self._lock:
                    outcome = await self.storage.process_upload(self._bot, file_id)
                if outcome in {"complete", "failed", "partial"}:
                    item = await asyncio.to_thread(self.firebase.get_file, file_id)
                    if item and item.get("batch_id"):
                        await self._notify_if_batch_finished(str(item["batch_id"]))
            except asyncio.CancelledError:
                raise
            except Exception:
                self.log.exception("Unhandled upload worker error for %s", file_id)
                try:
                    await asyncio.to_thread(self.firebase.schedule_upload_retry, file_id, self.retry_seconds)
                except Exception:
                    self.log.exception("Could not reschedule upload %s", file_id)
            finally:
                self._queued.discard(file_id)
                self._queue.task_done()

    async def finalize_batch(self, batch_id: str) -> None:
        await self._notify_if_batch_finished(batch_id)

    async def _notify_if_batch_finished(self, batch_id: str) -> None:
        result = await asyncio.to_thread(self.firebase.maybe_complete_batch, batch_id)
        if result and result.get("should_notify") and self.on_batch_complete:
            try:
                await self.on_batch_complete(self._bot, batch_id)
            except Exception:
                self.log.exception("Batch completion notification failed for %s", batch_id)

    async def retry_due_deletes(self) -> None:
        if not self.firebase.enabled or self._bot is None:
            return
        try:
            for file_id in await asyncio.to_thread(self.firebase.list_due_deletes, 30):
                all_done = True
                blocked_sides = []
                for side in ("A", "B"):
                    item = await asyncio.to_thread(self.firebase.get_file, file_id)
                    if not item:
                        break
                    copy_info = (item.get("copies") or {}).get(side) or {}
                    if copy_info.get("delete_status") == "deleted":
                        continue
                    if copy_info.get("delete_status") == "blocked":
                        all_done = False
                        blocked_sides.append(side)
                        continue
                    ok = await self.storage.delete_copy(self._bot, file_id, side)
                    if not ok:
                        all_done = False
                        latest = await asyncio.to_thread(self.firebase.get_file, file_id) or {}
                        latest_info = (latest.get("copies") or {}).get(side) or {}
                        if latest_info.get("delete_status") == "blocked":
                            blocked_sides.append(side)
                if all_done:
                    await asyncio.to_thread(self.firebase.finish_delete, file_id)
                else:
                    message = (
                        "Telegram 48-hour delete limit blocked side(s): " + ",".join(blocked_sides)
                        if blocked_sides else "One or both channel deletions are still pending"
                    )
                    await asyncio.to_thread(self.firebase.schedule_delete_retry, file_id, 60, message)
        except Exception:
            self.log.exception("Delete retry worker failed")
