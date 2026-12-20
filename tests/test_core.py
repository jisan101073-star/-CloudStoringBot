from __future__ import annotations

import asyncio
import copy
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

PROJECT_ROOT = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, PROJECT_ROOT)

from firebase_manager import FirebaseManager
from link_manager import LinkManager
from storage_manager import StorageManager


class FakeDatabase:
    def __init__(self):
        self.data = {}

    def reference(self, path, app=None):
        return FakeReference(self, path.strip("/"))


class FakeReference:
    def __init__(self, db, path):
        self.db = db
        self.path = path

    def _parts(self):
        return [part for part in self.path.split("/") if part]

    def get(self):
        node = self.db.data
        for part in self._parts():
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        return copy.deepcopy(node)

    def set(self, value):
        parts = self._parts()
        if not parts:
            self.db.data = copy.deepcopy(value) if value is not None else {}
            return
        node = self.db.data
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        if value is None:
            node.pop(parts[-1], None)
        else:
            node[parts[-1]] = copy.deepcopy(value)

    def update(self, values):
        if not self.path:
            for key_path, value in values.items():
                FakeReference(self.db, key_path).set(value)
            return
        current = self.get() or {}
        if not isinstance(current, dict):
            current = {}
        for key, value in values.items():
            if value is None:
                current.pop(key, None)
            else:
                current[key] = copy.deepcopy(value)
        self.set(current)

    def delete(self):
        self.set(None)

    def transaction(self, callback):
        value = self.get()
        result = callback(value)
        self.set(result)
        return copy.deepcopy(result)


class FakeBot:
    def __init__(self, fail_calls=None):
        self.fail_calls = set(fail_calls or [])
        self.calls = []
        self.next_message_id = 100
        self.deleted = []

    async def copy_message(self, *, chat_id, from_chat_id, message_id):
        side_call = (chat_id, message_id)
        self.calls.append(side_call)
        if side_call in self.fail_calls:
            raise RuntimeError("temporary channel unavailable")
        self.next_message_id += 1
        return type("Result", (), {"message_id": self.next_message_id})()

    async def delete_message(self, *, chat_id, message_id):
        self.deleted.append((chat_id, message_id))


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDatabase()
        self.firebase = FirebaseManager(app=object(), db_module=self.db)
        for pair in range(1, 6):
            self.firebase.save_channel_slot(f"A{pair}", -100000 - pair, f"A{pair}")
            self.firebase.save_channel_slot(f"B{pair}", -200000 - pair, f"B{pair}")

    def register_item(self, batch_id, file_id, owner=77, unique=None, update_id=1):
        return self.firebase.register_item(
            file_id=file_id,
            batch_id=batch_id,
            owner_id=owner,
            source_chat_id=owner,
            source_message_id=update_id,
            file_name=f"file-{file_id}",
            media_type="video",
            unique_file_id=unique,
            update_id=update_id,
        )

    def test_batch_link_delivery_list_and_delete(self):
        batch_id = "a" * 32
        self.firebase.create_batch(77, batch_id)
        for n in range(3):
            self.assertTrue(self.register_item(batch_id, f"{n:024x}", update_id=n + 1)["ok"])
        self.firebase.finalize_batch(77, batch_id)
        storage = StorageManager(self.firebase, retry_seconds=1)
        bot = FakeBot()
        for n in range(3):
            self.assertEqual(asyncio.run(storage.process_upload(bot, f"{n:024x}")), "complete")
        # link not valid until the batch is completed
        self.assertIsNone(self.firebase.get_batch_deliverables(batch_id))
        self.assertIsNotNone(self.firebase.maybe_complete_batch(batch_id))
        items = self.firebase.get_batch_deliverables(batch_id)
        self.assertEqual(len(items), 3)
        rows, total = self.firebase.list_user_batches(77)
        self.assertEqual((total, rows[0]["file_count"]), (1, 3))
        self.assertEqual(self.firebase.list_user_batches(99)[1], 0)
        # one link per batch
        links = LinkManager("CloudStoring_Bot")
        link = links.make_batch_link(batch_id)
        self.assertTrue(link.endswith("?start=b_" + batch_id))
        self.assertEqual(LinkManager.parse_batch_payload("b_" + batch_id), batch_id)
        self.assertIsNone(LinkManager.parse_batch_payload("b_xyz"))
        # delivery sends every file
        user_bot = FakeBot()
        for item in items:
            self.assertTrue(asyncio.run(storage.retrieve_to_user(user_bot, item["file_id"], 77))[0])
        self.assertEqual(len(user_bot.calls), 3)
        # only the owner can delete
        self.assertIsNone(self.firebase.begin_delete_batch(batch_id, 99))
        file_ids = self.firebase.begin_delete_batch(batch_id, 77)
        self.assertEqual(len(file_ids), 3)
        self.assertIsNone(self.firebase.get_batch_deliverables(batch_id))  # link dead at once
        for file_id in file_ids:
            self.firebase.begin_delete(file_id, 77)
            for side in ("A", "B"):
                self.assertTrue(asyncio.run(storage.delete_copy(bot, file_id, side)))
            self.firebase.finish_delete(file_id)
        self.assertEqual(self.firebase.get_batch(batch_id)["status"], "deleted")
        self.assertEqual(self.firebase.list_user_batches(77)[1], 0)
        self.assertEqual(len(bot.deleted), 6)


    def test_batch_reserves_one_pair_for_all_items(self):
        self.firebase.create_batch(77, "batch-one")
        pairs = []
        for index in range(30):
            fid = f"{index + 1:024x}"
            result = self.register_item("batch-one", fid, update_id=index + 1)
            self.assertTrue(result["ok"], result)
            pairs.append(result["pair"])
        self.assertEqual(set(pairs), {1})
        items = self.firebase.get_batch_items("batch-one")
        self.assertEqual(len(items), 30)
        for item in items:
            self.assertEqual(item["copies"]["A"]["channel_id"], -100001)
            self.assertEqual(item["copies"]["B"]["channel_id"], -200001)

    def test_next_batch_rotates_to_next_pair(self):
        self.firebase.create_batch(77, "batch-one")
        first = self.register_item("batch-one", "1" * 24)
        self.firebase.finalize_batch(77, "batch-one")
        self.firebase.create_batch(77, "batch-two")
        second = self.register_item("batch-two", "2" * 24, update_id=2)
        self.assertEqual(first["pair"], 1)
        self.assertEqual(second["pair"], 2)

    def test_duplicate_media_is_rejected(self):
        self.firebase.create_batch(77, "batch-one")
        first = self.register_item("batch-one", "1" * 24, unique="telegram-unique-file-id")
        second = self.register_item("batch-one", "2" * 24, unique="telegram-unique-file-id", update_id=2)
        self.assertTrue(first["ok"])
        self.assertFalse(second["ok"])
        self.assertEqual(second["reason"], "duplicate")

    def test_limit_is_200(self):
        self.firebase.create_batch(77, "batch-one")
        last_result = None
        for index in range(200):
            fid = f"{index + 1000:024x}"
            last_result = self.register_item("batch-one", fid, update_id=index + 1000)
            self.assertTrue(last_result["ok"], last_result)
        self.assertEqual(last_result["count"], 200)
        self.assertTrue(last_result["auto_finalized"])
        self.assertEqual(self.firebase.get_batch("batch-one")["status"], "finalizing")
        rejected = self.register_item("batch-one", "f" * 24, update_id=5000)
        self.assertFalse(rejected["ok"])
        self.assertEqual(rejected["reason"], "no_active_batch")

    def test_duplicate_channel_id_cannot_be_assigned_twice(self):
        with self.assertRaises(ValueError):
            self.firebase.save_channel_slot("A2", -100001, "Duplicate")

    def test_channel_slot_save_populates_precreated_empty_pair_and_reads_back(self):
        # Match the user's existing Firebase layout: pair nodes exist but are empty.
        self.db.data = {
            "CloudStoringBot": {
                "storage_pairs": {str(pair): {} for pair in range(1, 6)},
                "users": {"keep-existing-user": {"value": True}},
            }
        }
        result = self.firebase.save_channel_slot(
            "A1", -1009876543210, "Storing A=1", ""
        )
        pair_one = self.db.data["CloudStoringBot"]["storage_pairs"]["1"]
        self.assertEqual(pair_one["channel_a"], -1009876543210)
        self.assertEqual(pair_one["channel_a_meta"]["title"], "Storing A=1")
        self.assertTrue(result["verified"])
        self.assertEqual(self.firebase.get_channel_slots()["A1"]["channel_id"], -1009876543210)
        self.assertTrue(self.db.data["CloudStoringBot"]["users"]["keep-existing-user"]["value"])

    def test_channel_slot_save_reports_firebase_write_errors(self):
        original_reference = self.db.reference

        def failing_reference(path, app=None):
            ref = original_reference(path, app=app)
            if path.rstrip("/").endswith("CloudStoringBot/storage_pairs/1"):
                def fail_update(_values):
                    raise PermissionError("simulated Firebase write denial")
                ref.update = fail_update
            return ref

        self.db.reference = failing_reference
        with self.assertRaisesRegex(RuntimeError, "Could not save A1 to Firebase"):
            self.firebase.save_channel_slot("A1", -1009876543001, "Storing A=1")

    def test_channel_slot_save_preserves_the_other_channel_in_pair(self):
        self.db.data = {"CloudStoringBot": {"storage_pairs": {"1": {}}}}
        self.firebase.save_channel_slot("A1", -1009876543001, "Storing A=1")
        self.firebase.save_channel_slot("B1", -1009876543002, "Storing B=1")
        pair_one = self.firebase.get_pair_config(1)
        self.assertEqual(pair_one["channel_a"], -1009876543001)
        self.assertEqual(pair_one["channel_b"], -1009876543002)
        ready, missing = self.firebase.all_pairs_ready()
        self.assertFalse(ready)
        self.assertIn("A2", missing)

    def test_admin_channel_snapshot_and_upload_readiness_use_same_slots(self):
        slots = self.firebase.get_channel_slots()
        self.assertEqual(slots["A1"]["channel_id"], -100001)
        self.assertEqual(slots["B1"]["channel_id"], -200001)
        self.assertTrue(self.firebase.all_pairs_ready()[0])

        self.firebase.ref("storage_pairs/3/channel_b").delete()
        slots = self.firebase.get_channel_slots()
        ready, missing = self.firebase.all_pairs_ready()
        self.assertIsNone(slots["B3"]["channel_id"])
        self.assertFalse(ready)
        self.assertIn("B3", missing)

    def test_malformed_channel_id_is_reported_as_missing_not_crash(self):
        self.firebase.ref("storage_pairs/2/channel_a").set("not-a-channel-id")
        slots = self.firebase.get_channel_slots()
        self.assertIsNone(slots["A2"]["channel_id"])
        ready, missing = self.firebase.all_pairs_ready()
        self.assertFalse(ready)
        self.assertIn("A2", missing)

    def test_firebase_root_isolation(self):
        self.db.data["OtherBot"] = {"users": {"1": {"keep": True}}}
        self.firebase.create_batch(77, "isolated-batch")
        self.assertEqual(self.db.data["OtherBot"]["users"]["1"]["keep"], True)
        self.assertIn("CloudStoringBot", self.db.data)
        self.assertIn("isolated-batch", self.db.data["CloudStoringBot"]["batches"])

    def test_rotation_state_survives_new_manager_instance(self):
        self.firebase.create_batch(77, "batch-one")
        first = self.register_item("batch-one", "1" * 24, update_id=100)
        restarted = FirebaseManager(app=object(), db_module=self.db)
        old, new = restarted.create_batch(88, "batch-two")
        second = restarted.register_item(
            file_id="2" * 24, batch_id="batch-two", owner_id=88,
            source_chat_id=88, source_message_id=2, file_name="second.mp4",
            media_type="video", unique_file_id=None, update_id=101,
        )
        self.assertEqual(first["pair"], 1)
        self.assertEqual(second["pair"], 2)

    def test_update_id_replay_is_rejected(self):
        self.firebase.create_batch(77, "batch-one")
        first = self.register_item("batch-one", "1" * 24, update_id=501)
        second = self.register_item("batch-one", "2" * 24, update_id=501)
        self.assertTrue(first["ok"])
        self.assertEqual(second["reason"], "duplicate_update")


class AsyncStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = FakeDatabase()
        self.firebase = FirebaseManager(app=object(), db_module=self.db)
        for pair in range(1, 6):
            self.firebase.save_channel_slot(f"A{pair}", -100000 - pair, f"A{pair}")
            self.firebase.save_channel_slot(f"B{pair}", -200000 - pair, f"B{pair}")
        self.firebase.create_batch(77, "batch-async")
        result = self.firebase.register_item(
            file_id="a" * 24, batch_id="batch-async", owner_id=77,
            source_chat_id=77, source_message_id=555, file_name="clip.mp4",
            media_type="video", unique_file_id="file-unique", update_id=9,
        )
        self.assertTrue(result["ok"])
        self.storage = StorageManager(self.firebase, retry_seconds=1)

    async def test_partial_copy_keeps_first_and_retries_only_second(self):
        channel_b = -200001
        bot = FakeBot(fail_calls={(channel_b, 555)})
        outcome = await self.storage.process_upload(bot, "a" * 24)
        self.assertEqual(outcome, "partial")
        item = self.firebase.get_file("a" * 24)
        self.assertIsNotNone(item["copies"]["A"]["message_id"])
        self.assertIsNone(item["copies"]["B"]["message_id"])
        self.assertEqual(bot.calls, [(-100001, 555), (-200001, 555)])

        bot.fail_calls.clear()
        outcome = await self.storage.process_upload(bot, "a" * 24)
        self.assertEqual(outcome, "complete")
        item = self.firebase.get_file("a" * 24)
        self.assertEqual(item["copies"]["A"]["message_id"], 101)
        self.assertEqual(item["copies"]["B"]["channel_id"], -200001)
        self.assertEqual(item["copies"]["B"]["message_id"], 102)
        # A was not copied a second time during the retry.
        self.assertEqual(bot.calls, [(-100001, 555), (-200001, 555), (-200001, 555)])

    async def test_link_active_only_after_batch_finalized_and_dual_copy_complete(self):
        bot = FakeBot()
        outcome = await self.storage.process_upload(bot, "a" * 24)
        self.assertEqual(outcome, "complete")
        item = self.firebase.get_file("a" * 24)
        self.assertFalse(item["link_active"])
        self.firebase.finalize_batch(77, "batch-async")
        result = self.firebase.maybe_complete_batch("batch-async")
        self.assertTrue(result)
        item = self.firebase.get_file("a" * 24)
        self.assertTrue(item["link_active"])

    async def test_retrieval_falls_back_to_same_pair_b(self):
        bot = FakeBot()
        await self.storage.process_upload(bot, "a" * 24)
        self.firebase.finalize_batch(77, "batch-async")
        self.firebase.maybe_complete_batch("batch-async")

        class FallbackBot(FakeBot):
            async def copy_message(self, *, chat_id, from_chat_id, message_id):
                if from_chat_id == -100001:
                    raise RuntimeError("message to copy not found")
                return await super().copy_message(chat_id=chat_id, from_chat_id=from_chat_id, message_id=message_id)

        fallback_bot = FallbackBot()
        ok, side = await self.storage.retrieve_to_user(fallback_bot, "a" * 24, 999)
        self.assertTrue(ok)
        self.assertEqual(side, "B")
        self.assertEqual(fallback_bot.calls[0][0], 999)


    async def test_delete_older_than_48_hours_is_blocked_honestly(self):
        bot = FakeBot()
        await self.storage.process_upload(bot, "a" * 24)
        self.firebase.finalize_batch(77, "batch-async")
        self.firebase.maybe_complete_batch("batch-async")
        self.firebase.begin_delete("a" * 24, 77)
        old_time = (datetime.now(timezone.utc) - timedelta(hours=49)).isoformat()
        self.firebase.ref("files/a" + "a" * 23 + "/copies/A").update({"verified_at": old_time})

        deleted_a = await self.storage.delete_copy(bot, "a" * 24, "A")
        deleted_b = await self.storage.delete_copy(bot, "a" * 24, "B")
        self.assertFalse(deleted_a)
        self.assertTrue(deleted_b)
        item = self.firebase.get_file("a" * 24)
        self.assertEqual(item["copies"]["A"]["delete_status"], "blocked")
        self.assertEqual(item["copies"]["B"]["delete_status"], "deleted")
        self.firebase.schedule_delete_retry("a" * 24, 60, "blocked by Telegram age limit")
        self.assertEqual(self.firebase.ref("delete_queue/a" + "a" * 23).get()["state"], "blocked")
        self.assertEqual(self.firebase.list_due_deletes(), [])
        self.assertNotIn((-100001, item["copies"]["A"]["message_id"]), bot.deleted)

    async def test_delete_copy_uses_saved_channel_and_message_mapping(self):
        bot = FakeBot()
        await self.storage.process_upload(bot, "a" * 24)
        item = self.firebase.get_file("a" * 24)
        ok_a = await self.storage.delete_copy(bot, "a" * 24, "A")
        ok_b = await self.storage.delete_copy(bot, "a" * 24, "B")
        self.assertTrue(ok_a and ok_b)
        self.assertIn((-100001, item["copies"]["A"]["message_id"]), bot.deleted)
        self.assertIn((-200001, item["copies"]["B"]["message_id"]), bot.deleted)


class LinkTests(unittest.TestCase):
    def test_payload_and_link(self):
        manager = LinkManager("@CloudStoringBot")
        file_id = "0123456789abcdef01234567"
        link = manager.make_link(file_id)
        self.assertEqual(link, "https://t.me/CloudStoringBot?start=f_0123456789abcdef01234567")
        self.assertEqual(manager.parse_payload("f_" + file_id), file_id)
        self.assertIsNone(manager.parse_payload("f_not-a-valid-id"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
