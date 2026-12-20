"""Firebase Realtime Database access, isolated under CloudStoringBot/."""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any

ROOT = "CloudStoringBot"
MAX_BATCH_ITEMS = 200
PAIR_ORDER = (1, 2, 3, 4, 5)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_key(value: str) -> str:
    return str(value).replace(".", "_").replace("$", "_").replace("[", "_").replace("]", "_").replace("#", "_").replace("/", "_")


class FirebaseManager:
    """Synchronous Firebase wrapper. Call blocking methods with asyncio.to_thread."""

    def __init__(self, database_url: str = "", service_account_json: str = "", *,
                 app: Any = None, db_module: Any = None) -> None:
        self.log = logging.getLogger("cloudstoringbot.firebase")
        self._lock = threading.RLock()
        self.app = app
        self.db = db_module
        self.enabled = False
        if app is not None and db_module is not None:
            self.enabled = True
            return
        if not database_url or not service_account_json:
            self.log.warning("Firebase is not configured; upload/storage actions are disabled.")
            return
        try:
            import firebase_admin
            from firebase_admin import credentials, db
            info = json.loads(service_account_json)
            try:
                self.app = firebase_admin.get_app("cloudstoringbot")
            except ValueError:
                self.app = firebase_admin.initialize_app(
                    credentials.Certificate(info),
                    {"databaseURL": database_url},
                    name="cloudstoringbot",
                )
            self.db = db
            self.enabled = True
            self.log.info("Firebase initialized. All bot data is isolated under %s/", ROOT)
        except Exception:
            self.log.exception("Firebase initialization failed")
            self.enabled = False

    def ref(self, path: str = ""):
        if not self.enabled:
            raise RuntimeError("Firebase is not configured")
        full_path = ROOT if not path else f"{ROOT}/{path.strip('/')}"
        return self.db.reference(full_path, app=self.app)

    def _root_update(self, updates: dict[str, Any]) -> None:
        if not self.enabled:
            raise RuntimeError("Firebase is not configured")
        clean = {f"{ROOT}/{k.strip('/')}" if k else ROOT: v for k, v in updates.items()}
        self.db.reference("/", app=self.app).update(clean)

    def save_user(self, user: Any) -> None:
        if not self.enabled:
            return
        now = utc_now()
        path = f"users/{user.id}"
        ref = self.ref(path)
        old = ref.get() or {}
        payload = {
            "user_id": int(user.id),
            "first_name": user.first_name or "",
            "last_name": user.last_name or "",
            "username": user.username or "",
            "language_code": user.language_code or "",
            "last_seen": now,
            "status": "active",
        }
        if not old.get("created_at"):
            payload["created_at"] = now
        ref.update(payload)

    def set_storage_access(self, user_id: int, allowed: bool) -> None:
        self.ref(f"users/{user_id}/storage_access").set(bool(allowed))

    def has_storage_access(self, user_id: int) -> bool:
        return bool(self.ref(f"users/{user_id}/storage_access").get())

    # ---------- Storage channel setup ----------
    def get_pair_config(self, pair: int) -> dict | None:
        value = self.ref(f"storage_pairs/{pair}").get()
        return value if isinstance(value, dict) else None

    def get_all_pair_configs(self) -> dict:
        """Return storage_pairs as {"1": {...}, ...}.

        Firebase Realtime Database turns nodes with sequential integer keys
        (1, 2, 3...) into a JSON ARRAY (index 0 = None) once enough of them
        exist. Without this normalisation the bot saw no channels at all.
        """
        value = self.ref("storage_pairs").get()
        if isinstance(value, dict):
            return {str(k): v for k, v in value.items()}
        if isinstance(value, list):
            return {str(i): v for i, v in enumerate(value) if isinstance(v, dict)}
        return {}

    def get_channel_slots(self) -> dict[str, dict[str, Any]]:
        """Return one normalized snapshot of all ten channel slots.

        The Admin Panel, permission checker, and upload readiness check all use
        this method so they cannot interpret the same Firebase data differently.
        """
        config = self.get_all_pair_configs()
        slots: dict[str, dict[str, Any]] = {}
        for pair in PAIR_ORDER:
            row = config.get(str(pair), config.get(pair, {}))
            if not isinstance(row, dict):
                row = {}
            for side, field, meta_field in (
                ("A", "channel_a", "channel_a_meta"),
                ("B", "channel_b", "channel_b_meta"),
            ):
                slot = f"{side}{pair}"
                raw_id = row.get(field)
                channel_id = None
                try:
                    channel_id = int(raw_id) if raw_id not in (None, "", 0, "0") else None
                except (TypeError, ValueError):
                    channel_id = None
                meta = row.get(meta_field)
                if not isinstance(meta, dict):
                    meta = {}
                slots[slot] = {
                    "channel_id": channel_id,
                    "title": str(meta.get("title") or ""),
                    "username": str(meta.get("username") or ""),
                }
        return slots

    def save_channel_slot(self, slot: str, channel_id: int, title: str = "", username: str = "") -> dict[str, Any]:
        """Save one slot and verify the exact value by reading it back.

        The canonical schema is:
        CloudStoringBot/storage_pairs/<pair>/channel_a|channel_b
        and the paired *_meta fields. Empty pre-created pair nodes are supported.
        """
        slot = str(slot).strip().upper()
        if len(slot) != 2 or slot[0] not in "AB" or slot[1] not in "12345":
            raise ValueError("Invalid storage slot. Use A1-A5 or B1-B5.")
        try:
            channel_id = int(channel_id)
        except (TypeError, ValueError) as exc:
            raise ValueError("Channel ID must be a numeric Telegram Channel ID.") from exc
        if channel_id >= 0:
            raise ValueError("Invalid Channel ID. A Telegram Channel ID should be negative (usually starts with -100).")

        pair = int(slot[1])
        side_key = "channel_a" if slot[0] == "A" else "channel_b"
        meta_key = "channel_a_meta" if slot[0] == "A" else "channel_b_meta"

        with self._lock:
            all_config = self.get_all_pair_configs()
            for other_pair, cfg in all_config.items():
                if not isinstance(cfg, dict):
                    continue
                for other_slot, field in ((f"A{other_pair}", "channel_a"), (f"B{other_pair}", "channel_b")):
                    if other_slot == slot:
                        continue
                    raw_existing = cfg.get(field)
                    if raw_existing in (None, "", 0, "0"):
                        continue
                    try:
                        existing_id = int(raw_existing)
                    except (TypeError, ValueError):
                        continue
                    if existing_id == channel_id:
                        raise ValueError(f"This channel is already assigned to {other_slot}.")

            timestamp = utc_now()
            payload = {
                side_key: channel_id,
                meta_key: {
                    "title": str(title or "")[:256],
                    "username": str(username or "").lstrip("@")[:64],
                    "verified_at": timestamp,
                },
                "updated_at": timestamp,
            }
            path = f"storage_pairs/{pair}"
            try:
                # One atomic update preserves the other side of this Pair.
                self.ref(path).update(payload)
                saved_pair = self.get_pair_config(pair) or {}
                saved_id = saved_pair.get(side_key)
                if saved_id is None or int(saved_id) != channel_id:
                    raise RuntimeError(
                        f"Firebase write verification failed at {ROOT}/{path}/{side_key}."
                    )
                saved_meta = saved_pair.get(meta_key)
                if not isinstance(saved_meta, dict):
                    raise RuntimeError(
                        f"Firebase metadata verification failed at {ROOT}/{path}/{meta_key}."
                    )
                self.log.info(
                    "Storage channel saved and verified: slot=%s channel_id=%s path=%s/%s/%s",
                    slot, channel_id, ROOT, path, side_key,
                )
                return {
                    "slot": slot,
                    "channel_id": channel_id,
                    "title": str(saved_meta.get("title") or ""),
                    "username": str(saved_meta.get("username") or ""),
                    "firebase_path": f"{ROOT}/{path}",
                    "verified": True,
                }
            except Exception as exc:
                self.log.exception(
                    "Could not save/verify storage channel: slot=%s channel_id=%s path=%s/%s",
                    slot, channel_id, ROOT, path,
                )
                raise RuntimeError(
                    f"Could not save {slot} to Firebase ({ROOT}/{path}). {type(exc).__name__}: {str(exc)[:180]}"
                ) from exc

    def seed_env_channel_if_missing(self, slot: str, channel_id: int, title: str = "") -> bool:
        """Legacy ENV bootstrap; never overwrites a channel selected in Admin Panel."""
        slot = slot.upper()
        pair = int(slot[1])
        side_key = "channel_a" if slot[0] == "A" else "channel_b"
        current = self.get_pair_config(pair) or {}
        if current.get(side_key):
            return False
        self.save_channel_slot(slot, channel_id, title)
        return True

    def all_pairs_ready(self) -> tuple[bool, list[str]]:
        slots = self.get_channel_slots()
        missing: list[str] = []
        seen_ids: dict[int, str] = {}
        for pair in PAIR_ORDER:
            for slot in (f"A{pair}", f"B{pair}"):
                channel_id = slots[slot]["channel_id"]
                if channel_id is None:
                    missing.append(slot)
                    continue
                if channel_id in seen_ids:
                    missing.append(f"{slot} duplicates {seen_ids[channel_id]}")
                else:
                    seen_ids[channel_id] = slot
        return not missing, missing

    # ---------- Batch/session lifecycle ----------
    def create_batch(self, user_id: int, batch_id: str) -> tuple[dict | None, dict]:
        """Close the previous session and create the next receiving batch."""
        if not self.enabled:
            raise RuntimeError("Firebase is not configured")
        with self._lock:
            old_id = self.ref(f"users/{user_id}/active_batch_id").get()
            old_batch = None
            updates: dict[str, Any] = {}
            if old_id:
                old_batch = self.ref(f"batches/{old_id}").get()
                if isinstance(old_batch, dict) and old_batch.get("status") == "receiving":
                    old_batch["status"] = "finalizing" if int(old_batch.get("file_count", 0)) else "completed_empty"
                    old_batch["finalized_at"] = utc_now()
                    updates[f"batches/{old_id}"] = old_batch
            new_batch = {
                "batch_id": batch_id,
                "owner_id": int(user_id),
                "status": "receiving",
                "pair": None,
                "channel_a_id": None,
                "channel_b_id": None,
                "file_count": 0,
                "created_at": utc_now(),
                "finalized_at": None,
                "completion_notified": False,
                "prompt_chat_id": None,
                "prompt_message_id": None,
            }
            updates[f"batches/{batch_id}"] = new_batch
            updates[f"users/{user_id}/active_batch_id"] = batch_id
            updates[f"user_batches/{user_id}/{batch_id}"] = True
            self._root_update(updates)
            return old_batch, new_batch

    def set_batch_prompt(self, batch_id: str, chat_id: int, message_id: int) -> None:
        self.ref(f"batches/{batch_id}").update({
            "prompt_chat_id": int(chat_id), "prompt_message_id": int(message_id)
        })

    def get_active_batch(self, user_id: int) -> dict | None:
        batch_id = self.ref(f"users/{user_id}/active_batch_id").get()
        if not batch_id:
            return None
        batch = self.ref(f"batches/{batch_id}").get()
        return batch if isinstance(batch, dict) and batch.get("status") == "receiving" else None

    def get_batch(self, batch_id: str) -> dict | None:
        value = self.ref(f"batches/{batch_id}").get()
        return value if isinstance(value, dict) else None

    def finalize_batch(self, user_id: int, batch_id: str | None = None) -> dict | None:
        with self._lock:
            active_id = self.ref(f"users/{user_id}/active_batch_id").get()
            target = batch_id or active_id
            if not target:
                return None
            batch = self.get_batch(target)
            if not isinstance(batch, dict) or int(batch.get("owner_id", 0)) != int(user_id):
                return None
            if batch.get("status") == "receiving":
                batch["status"] = "finalizing" if int(batch.get("file_count", 0)) else "completed_empty"
                batch["finalized_at"] = utc_now()
                updates = {f"batches/{target}": batch}
                if active_id == target:
                    updates[f"users/{user_id}/active_batch_id"] = None
                self._root_update(updates)
            return batch

    def reserve_pair_for_batch(self, batch_id: str) -> tuple[int, int, int]:
        """Reserve exactly one pair for a batch; same batch always gets same pair."""
        with self._lock:
            batch = self.get_batch(batch_id)
            if not isinstance(batch, dict):
                raise RuntimeError("Batch not found")
            if batch.get("pair"):
                return int(batch["pair"]), int(batch["channel_a_id"]), int(batch["channel_b_id"])
            ready, missing = self.all_pairs_ready()
            if not ready:
                raise RuntimeError("Storage channels not configured: " + ", ".join(missing))

            rotation_ref = self.ref("settings/next_pair")
            def rotate(value):
                try:
                    current = int(value or 1)
                except (TypeError, ValueError):
                    current = 1
                if current not in PAIR_ORDER:
                    current = 1
                return 1 if current == 5 else current + 1

            next_pair = int(rotation_ref.transaction(rotate) or 2)
            pair = 5 if next_pair == 1 else next_pair - 1
            cfg = self.get_pair_config(pair) or {}
            channel_a, channel_b = cfg.get("channel_a"), cfg.get("channel_b")
            if not channel_a or not channel_b:
                # Rotation may advance only if configuration changes concurrently; no item is registered.
                raise RuntimeError(f"Pair {pair} is missing a channel configuration")
            self.ref(f"batches/{batch_id}").update({
                "pair": pair,
                "channel_a_id": int(channel_a),
                "channel_b_id": int(channel_b),
                "pair_reserved_at": utc_now(),
            })
            return pair, int(channel_a), int(channel_b)

    # ---------- Item registration / duplicate protection ----------
    def register_item(self, *, file_id: str, batch_id: str, owner_id: int,
                      source_chat_id: int, source_message_id: int,
                      file_name: str, media_type: str, unique_file_id: str | None,
                      update_id: int) -> dict:
        """Atomically create file metadata, queue entry and indexes."""
        with self._lock:
            batch = self.get_batch(batch_id)
            if not isinstance(batch, dict) or batch.get("status") != "receiving":
                return {"ok": False, "reason": "no_active_batch"}
            prior_update = self.ref(f"updates/{int(update_id)}").get()
            if prior_update:
                return {"ok": False, "reason": "duplicate_update", "existing_file_id": str(prior_update)}
            count = int(batch.get("file_count", 0))
            if count >= MAX_BATCH_ITEMS:
                return {"ok": False, "reason": "limit_reached", "count": count}

            dedupe_hash = None
            if unique_file_id:
                import hashlib
                dedupe_hash = hashlib.sha256(unique_file_id.encode("utf-8")).hexdigest()
                existing_id = self.ref(f"dedupe/{owner_id}/{dedupe_hash}").get()
                if existing_id:
                    existing = self.get_file(str(existing_id))
                    if isinstance(existing, dict) and existing.get("status") not in {"deleted", "failed"}:
                        return {"ok": False, "reason": "duplicate", "existing_file_id": str(existing_id)}

            pair, channel_a, channel_b = self.reserve_pair_for_batch(batch_id)
            # reserve_pair_for_batch updates Firebase; reload so the batch write below
            # cannot overwrite its just-reserved Pair fields with stale values.
            batch = self.get_batch(batch_id) or batch
            count = int(batch.get("file_count", 0))
            if count >= MAX_BATCH_ITEMS:
                return {"ok": False, "reason": "limit_reached", "count": count}

            now = utc_now()
            item = {
                "file_id": file_id,
                "owner_id": int(owner_id),
                "batch_id": batch_id,
                "pair": pair,
                "file_name": file_name[:256],
                "media_type": media_type,
                "source_chat_id": int(source_chat_id),
                "source_message_id": int(source_message_id),
                "source_update_id": int(update_id),
                "unique_file_id_hash": dedupe_hash,
                "copies": {
                    "A": {"channel_id": channel_a, "message_id": None, "status": "pending", "verified": False},
                    "B": {"channel_id": channel_b, "message_id": None, "status": "pending", "verified": False},
                },
                "status": "pending",
                "link_active": False,
                "created_at": now,
                "updated_at": now,
                "attempts": {"A": 0, "B": 0},
                "last_error": None,
                "verification_method": None,
            }
            batch["file_count"] = count + 1
            batch["updated_at"] = now
            updates: dict[str, Any] = {
                f"files/{file_id}": item,
                f"upload_queue/{file_id}": {
                    "file_id": file_id, "batch_id": batch_id, "owner_id": int(owner_id),
                    "state": "pending", "created_at": now, "created_at_epoch": time.time(),
                    "retry_after": 0, "attempts": 0,
                },
                f"batch_items/{batch_id}/{file_id}": True,
                f"user_files/{owner_id}/{file_id}": True,
                f"updates/{int(update_id)}": file_id,
                f"links/{file_id}": {
                    "file_id": file_id, "owner_id": int(owner_id), "batch_id": batch_id,
                    "pair": pair, "status": "pending", "created_at": now,
                },
                f"batches/{batch_id}": batch,
            }
            if dedupe_hash:
                updates[f"dedupe/{owner_id}/{dedupe_hash}"] = file_id
            self._root_update(updates)
            auto_finalized = batch["file_count"] >= MAX_BATCH_ITEMS
            if auto_finalized:
                self.finalize_batch(owner_id, batch_id)
            return {
                "ok": True, "file_id": file_id, "count": batch["file_count"],
                "pair": pair, "channel_a_id": channel_a, "channel_b_id": channel_b,
                "auto_finalized": auto_finalized,
            }

    def get_file(self, file_id: str) -> dict | None:
        value = self.ref(f"files/{file_id}").get()
        return value if isinstance(value, dict) else None

    def update_copy_success(self, file_id: str, side: str, message_id: int) -> None:
        side = side.upper()
        now = utc_now()
        self.ref(f"files/{file_id}/copies/{side}").update({
            "message_id": int(message_id), "status": "saved",
            "verified": True,
            "verified_at": now,
            "verification": "Telegram copyMessage returned a MessageId",
        })
        self.ref(f"files/{file_id}").update({"status": "partial", "updated_at": now})
        self.ref(f"upload_queue/{file_id}").update({"state": "partial", "retry_after": 0})

    def update_copy_error(self, file_id: str, side: str, error: str) -> None:
        now = utc_now()
        item = self.get_file(file_id) or {}
        attempts = item.get("attempts") or {"A": 0, "B": 0}
        attempts[side.upper()] = int(attempts.get(side.upper(), 0)) + 1
        self.ref(f"files/{file_id}").update({
            "status": "partial", "updated_at": now, "attempts": attempts,
            "last_error": {"side": side.upper(), "message": error[:500], "at": now},
        })
        self.ref(f"upload_queue/{file_id}").update({
            "state": "partial", "attempts": int((self.ref(f"upload_queue/{file_id}/attempts").get() or 0)) + 1,
            "last_error": error[:500],
        })

    def mark_item_complete(self, file_id: str) -> dict:
        item = self.get_file(file_id)
        if not isinstance(item, dict):
            raise RuntimeError("File record disappeared")
        copies = item.get("copies") or {}
        for side in ("A", "B"):
            if not isinstance(copies.get(side), dict) or not copies[side].get("message_id") or not copies[side].get("verified"):
                raise RuntimeError("Both storage copies are not verified")
        batch = self.get_batch(str(item["batch_id"])) or {}
        link_active = batch.get("status") in {"finalizing", "completed", "completed_with_errors"}
        now = utc_now()
        self._root_update({
            f"files/{file_id}/status": "complete",
            f"files/{file_id}/link_active": bool(link_active),
            f"files/{file_id}/verification_method": "Both copyMessage calls returned MessageId values; Telegram Bot API has no getMessage-by-ID method.",
            f"files/{file_id}/updated_at": now,
            f"links/{file_id}/status": "active" if link_active else "pending",
            f"links/{file_id}/activated_at": now if link_active else None,
            f"upload_queue/{file_id}": None,
        })
        return self.get_file(file_id) or item

    def mark_item_failed(self, file_id: str, error: str) -> None:
        now = utc_now()
        self._root_update({
            f"files/{file_id}/status": "failed",
            f"files/{file_id}/link_active": False,
            f"files/{file_id}/last_error": {"message": error[:500], "at": now},
            f"files/{file_id}/updated_at": now,
            f"links/{file_id}/status": "failed",
            f"links/{file_id}/activated_at": None,
            f"upload_queue/{file_id}": None,
        })

    def schedule_upload_retry(self, file_id: str, delay_seconds: int) -> None:
        self.ref(f"upload_queue/{file_id}").update({
            "state": "partial", "retry_after": time.time() + max(1, delay_seconds),
        })

    def list_due_uploads(self, limit: int = 30) -> list[str]:
        rows = self.ref("upload_queue").get() or {}
        if not isinstance(rows, dict):
            return []
        now = time.time()
        due = []
        for file_id, row in rows.items():
            if not isinstance(row, dict):
                continue
            if row.get("state") == "processing" and float(row.get("lock_until", 0) or 0) > now:
                continue
            if float(row.get("retry_after", 0) or 0) <= now:
                due.append((float(row.get("created_at_epoch", 0) or 0), str(file_id)))
        due.sort()
        return [fid for _, fid in due[:limit]]

    def claim_upload(self, file_id: str, lease_seconds: int = 180) -> bool:
        import uuid
        ref = self.ref(f"upload_queue/{file_id}")
        now = time.time()
        token = uuid.uuid4().hex
        def claim(value):
            if not isinstance(value, dict):
                return value
            if value.get("state") == "processing" and float(value.get("lock_until", 0) or 0) > now:
                return value
            value["state"] = "processing"
            value["lock_until"] = now + lease_seconds
            value["lock_token"] = token
            return value
        committed = ref.transaction(claim)
        return isinstance(committed, dict) and committed.get("lock_token") == token

    # ---------- Batch completion / link activation ----------
    def get_batch_items(self, batch_id: str) -> list[dict]:
        index = self.ref(f"batch_items/{batch_id}").get() or {}
        if not isinstance(index, dict):
            return []
        all_files = self.ref("files").get() or {}
        output = [all_files[str(file_id)] for file_id in index
                  if isinstance(all_files, dict) and isinstance(all_files.get(str(file_id)), dict)]
        output.sort(key=lambda x: x.get("created_at", ""))
        return output

    def maybe_complete_batch(self, batch_id: str) -> dict | None:
        with self._lock:
            batch = self.get_batch(batch_id)
            if not isinstance(batch, dict) or batch.get("status") != "finalizing":
                return None
            items = self.get_batch_items(batch_id)
            if not items:
                batch["status"] = "completed_empty"
                self.ref(f"batches/{batch_id}").set(batch)
                return None
            pending = [x for x in items if x.get("status") in {"pending", "partial", "copying"}]
            if pending:
                return None
            failed = [x for x in items if x.get("status") == "failed"]
            complete_ids = [x["file_id"] for x in items if x.get("status") == "complete"]
            batch["status"] = "completed_with_errors" if failed else "completed"
            batch["completed_at"] = utc_now()
            batch["complete_count"] = len(complete_ids)
            batch["failed_count"] = len(failed)
            batch["completion_notified"] = True
            updates = {f"batches/{batch_id}": batch}
            for file_id in complete_ids:
                updates[f"files/{file_id}/link_active"] = True
                updates[f"links/{file_id}/status"] = "active"
                updates[f"links/{file_id}/activated_at"] = utc_now()
            self._root_update(updates)
            return {"batch": batch, "items": items, "should_notify": True}

    def list_user_files(self, user_id: int, limit: int = 10, offset: int = 0) -> tuple[list[dict], int]:
        ids = self.ref(f"user_files/{user_id}").get() or {}
        if not isinstance(ids, dict):
            return [], 0
        all_files = self.ref("files").get() or {}
        items = []
        if isinstance(all_files, dict):
            for file_id in ids:
                item = all_files.get(str(file_id))
                if isinstance(item, dict) and item.get("status") == "complete" and item.get("link_active"):
                    items.append(item)
        items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        total = len(items)
        return items[offset:offset + limit], total

    def count_user_pending(self, user_id: int) -> int:
        rows = self.ref(f"user_files/{user_id}").get() or {}
        count = 0
        all_files = self.ref("files").get() or {}
        if isinstance(rows, dict) and isinstance(all_files, dict):
            for file_id in rows:
                item = all_files.get(str(file_id))
                if isinstance(item, dict) and item.get("status") in {"pending", "partial", "copying"}:
                    count += 1
        return count

    # ---------- One link per batch ----------
    def list_user_batches(self, user_id: int, limit: int = 8, offset: int = 0) -> tuple[list[dict], int]:
        """Return the user's finished batches that still have at least one live file."""
        ids = self.ref(f"user_batches/{user_id}").get() or {}
        if not isinstance(ids, dict):
            return [], 0
        all_batches = self.ref("batches").get() or {}
        all_files = self.ref("files").get() or {}
        if not isinstance(all_batches, dict) or not isinstance(all_files, dict):
            return [], 0
        grouped: dict[str, list[dict]] = {}
        for item in all_files.values():
            if (isinstance(item, dict) and item.get("status") == "complete" and item.get("link_active")
                    and int(item.get("owner_id", 0)) == int(user_id)):
                grouped.setdefault(str(item.get("batch_id")), []).append(item)
        rows = []
        for batch_id in ids:
            batch = all_batches.get(str(batch_id))
            if not isinstance(batch, dict) or batch.get("status") not in {"completed", "completed_with_errors"}:
                continue
            files = sorted(grouped.get(str(batch_id), []), key=lambda x: x.get("created_at", ""))
            if not files:
                continue
            rows.append({
                "batch_id": str(batch_id),
                "pair": batch.get("pair"),
                "created_at": batch.get("created_at"),
                "file_count": len(files),
                "names": [str(f.get("file_name", "File")) for f in files],
            })
        rows.sort(key=lambda x: x.get("created_at") or "", reverse=True)
        return rows[offset:offset + limit], len(rows)

    def get_batch_deliverables(self, batch_id: str) -> list[dict] | None:
        """Files to send for a batch link, in upload order; None if the link is not valid."""
        batch = self.get_batch(batch_id)
        if not isinstance(batch, dict) or batch.get("status") not in {"completed", "completed_with_errors"}:
            return None
        items = [x for x in self.get_batch_items(batch_id)
                 if x.get("status") == "complete" and x.get("link_active")]
        return items or None

    def begin_delete_batch(self, batch_id: str, owner_id: int) -> list[str] | None:
        """Invalidate the batch link at once and return the file IDs that must be deleted."""
        with self._lock:
            batch = self.get_batch(batch_id)
            if not isinstance(batch, dict) or int(batch.get("owner_id", 0)) != int(owner_id):
                return None
            if batch.get("status") == "deleted":
                return []
            now = utc_now()
            self._root_update({
                f"batches/{batch_id}/status": "deleting",
                f"batches/{batch_id}/delete_requested_at": now,
            })
            return [str(x["file_id"]) for x in self.get_batch_items(batch_id)
                    if x.get("status") != "deleted"]

    def maybe_finish_batch_delete(self, batch_id: str) -> bool:
        with self._lock:
            batch = self.get_batch(batch_id)
            if not isinstance(batch, dict) or batch.get("status") != "deleting":
                return False
            if any(x.get("status") != "deleted" for x in self.get_batch_items(batch_id)):
                return False
            owner_id = batch.get("owner_id")
            updates = {
                f"batches/{batch_id}/status": "deleted",
                f"batches/{batch_id}/deleted_at": utc_now(),
            }
            if owner_id:
                updates[f"user_batches/{owner_id}/{batch_id}"] = None
            self._root_update(updates)
            return True

    # ---------- Delete lifecycle ----------
    def begin_delete(self, file_id: str, owner_id: int) -> dict | None:
        with self._lock:
            item = self.get_file(file_id)
            if not isinstance(item, dict) or int(item.get("owner_id", 0)) != int(owner_id):
                return None
            if item.get("status") in {"deleting", "deleted"}:
                return item
            now = utc_now()
            item["status"] = "deleting"
            item["link_active"] = False
            item["delete_requested_at"] = now
            item["updated_at"] = now
            self._root_update({
                f"files/{file_id}": item,
                f"links/{file_id}": {"status": "invalid", "invalidated_at": now},
                f"delete_queue/{file_id}": {"file_id": file_id, "state": "pending", "created_at": now, "retry_after": 0},
            })
            return item

    def mark_delete_side_done(self, file_id: str, side: str) -> None:
        self.ref(f"files/{file_id}/copies/{side.upper()}").update({
            "delete_status": "deleted", "deleted_at": utc_now(), "delete_error": None,
        })

    def mark_delete_side_blocked(self, file_id: str, side: str, error: str) -> None:
        """Record a Telegram-side permanent limitation without claiming deletion."""
        self.ref(f"files/{file_id}/copies/{side.upper()}").update({
            "delete_status": "blocked", "delete_error": error[:500],
            "delete_blocked_at": utc_now(),
        })

    def schedule_delete_retry(self, file_id: str, delay_seconds: int, error: str = "") -> None:
        item = self.get_file(file_id) or {}
        copies = item.get("copies") or {}
        unresolved = [
            (copies.get(side) or {}).get("delete_status")
            for side in ("A", "B")
            if (copies.get(side) or {}).get("delete_status") != "deleted"
        ]
        permanently_blocked = bool(unresolved) and all(state == "blocked" for state in unresolved)
        self.ref(f"delete_queue/{file_id}").update({
            "state": "blocked" if permanently_blocked else "pending",
            "retry_after": 0 if permanently_blocked else time.time() + max(1, delay_seconds),
            "last_error": error[:500],
        })

    def finish_delete(self, file_id: str) -> None:
        item = self.get_file(file_id)
        if not item:
            self.ref(f"delete_queue/{file_id}").delete()
            return
        owner_id = int(item["owner_id"])
        dedupe_hash = item.get("unique_file_id_hash")
        updates: dict[str, Any] = {
            f"files/{file_id}/status": "deleted",
            f"files/{file_id}/link_active": False,
            f"files/{file_id}/deleted_at": utc_now(),
            f"user_files/{owner_id}/{file_id}": None,
            f"delete_queue/{file_id}": None,
            f"links/{file_id}/status": "invalid",
        }
        if dedupe_hash:
            updates[f"dedupe/{owner_id}/{dedupe_hash}"] = None
        self._root_update(updates)
        if item.get("batch_id"):
            self.maybe_finish_batch_delete(str(item["batch_id"]))

    def list_due_deletes(self, limit: int = 30) -> list[str]:
        rows = self.ref("delete_queue").get() or {}
        if not isinstance(rows, dict):
            return []
        now = time.time()
        due = []
        for file_id, row in rows.items():
            if (isinstance(row, dict) and row.get("state") != "blocked"
                    and float(row.get("retry_after", 0) or 0) <= now):
                due.append(str(file_id))
        return due[:limit]

    def get_file_link_status(self, file_id: str) -> dict | None:
        item = self.get_file(file_id)
        if not isinstance(item, dict):
            return None
        return item
