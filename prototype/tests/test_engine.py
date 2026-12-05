"""VDEF 原型单元测试。

运行：cd prototype && python -m unittest discover -s tests -v
"""

from __future__ import annotations

from unittest.mock import patch

import json
import os
import shutil
import threading
import time
import unittest
import uuid
import zlib

import vde.engine as engine_module
from vde.engine import ClipNotFound, CommitUncertainError, CorruptChunkError, Engine


class EngineTest(unittest.TestCase):
    def setUp(self) -> None:
        work = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_work")
        os.makedirs(work, exist_ok=True)
        self.root = os.path.join(work, "case-" + uuid.uuid4().hex[:8])
        os.makedirs(self.root)
        self.eng = Engine.open(self.root, create=True, segment_size=1 << 20)

    def tearDown(self) -> None:
        self.eng.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def _add(self, video="v1", t0=0.0, label="cat"):
        return self.eng.add_clip(
            video, t0, t0 + 2.0,
            {"video": b"V" * 4096, "audio": b"A" * 512, "text": "一只猫".encode()},
            attrs={"label": label},
        )

    def test_roundtrip(self):
        cid = self._add()
        data = self.eng.get_clip(cid)
        self.assertEqual(data["video"], b"V" * 4096)
        self.assertEqual(data["text"].decode(), "一只猫")
        self.assertEqual(self.eng.attrs(cid)["label"], "cat")

    def test_track_only_read(self):
        cid = self._add()
        data = self.eng.get_clip(cid, tracks=["text"])
        self.assertEqual(list(data), ["text"])
        self.assertEqual(len(data["text"]), len("一只猫".encode()))

    def test_attr_update_is_millisecond_scale(self):
        cid = self._add()
        ms = self.eng.update_attrs(cid, {"label": "dog", "reviewed": True})
        self.assertLess(ms, 200.0)
        self.assertEqual(self.eng.attrs(cid)["label"], "dog")
        self.assertTrue(self.eng.attrs(cid)["reviewed"])
        self.assertEqual(len(self.eng.query(tag="label:dog")), 1)
        self.assertEqual(len(self.eng.query(tag="label:cat")), 0)

    def test_checkpoint_scheduler_retries_transient_failure(self):
        cid = self._add()
        original = self.eng.checkpoint
        calls = {"count": 0}
        def flaky_checkpoint():
            calls["count"] += 1
            if calls["count"] == 1:
                raise OSError("injected transient checkpoint failure")
            return original()
        self.eng.checkpoint = flaky_checkpoint
        self.eng._checkpoint_due = True
        self.eng._schedule_checkpoint()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and self.eng.stats()["checkpoint_runs"] == 0:
            time.sleep(0.01)
        self.assertGreaterEqual(calls["count"], 2)
        self.assertGreater(self.eng.stats()["checkpoint_runs"], 0)
        self.assertEqual(self.eng.attrs(cid)["label"], "cat")

    def test_checkpoint_scheduler_runs_in_background(self):
        with patch.object(engine_module, "CHECKPOINT_EVERY", 1):
            cid = self._add()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if self.eng.stats()["checkpoint_runs"] > 0:
                    break
                time.sleep(0.01)
            self.assertGreater(self.eng.stats()["checkpoint_runs"], 0)
            self.assertEqual(self.eng.attrs(cid)["label"], "cat")

    def test_replace_track(self):
        cid = self._add()
        self.eng.replace_track(cid, "video", b"N" * 8192)
        self.assertEqual(self.eng.get_clip(cid, ["video"])["video"], b"N" * 8192)
        self.assertEqual(self.eng.stats()["dead_bytes"], 4096 + 12)

    def test_delete(self):
        cid = self._add()
        self.eng.delete_clip(cid)
        with self.assertRaises(ClipNotFound):
            self.eng.get_clip(cid)
        self.assertEqual(self.eng.query(), [])

    def test_snapshot_isolation(self):
        cid = self._add(label="cat")
        snap = self.eng.snapshot()
        self.eng.update_attrs(cid, {"label": "dog"})
        self.assertEqual(snap.attrs(cid)["label"], "cat")
        self.assertEqual(self.eng.attrs(cid)["label"], "dog")
        snap_data = snap.get_clip(cid, ["video"])
        self.assertEqual(snap_data["video"], b"V" * 4096)

    def test_attr_update_changes_only_affected_tags(self):
        cid = self._add(label="cat")
        self.eng.update_attrs(cid, {"reviewed": True})
        self.eng.update_attrs(cid, {"label": "dog"})
        self.assertEqual(self.eng.query(tag="label:cat"), [])
        self.assertEqual(self.eng.query(tag="label:dog", video="v1"), [cid])
        self.assertEqual(self.eng.query(tag="reviewed:True"), [cid])

    def test_wal_recovery_rejects_missing_committed_record(self):
        cid = self._add()
        self.eng.replace_track(cid, "video", b"new committed payload")
        wal = os.path.join(self.root, "wal.log")
        with open(wal, "rb+") as stream:
            first = stream.readline()
            stream.truncate(len(first))
        with self.assertRaisesRegex(Exception, "WAL missing committed version"):
            Engine.open(self.root)
        with open(wal, "rb") as stream:
            self.assertEqual(stream.read(), first)

    def test_wal_recovery_discards_torn_utf8_tail(self):
        cid = self._add()
        with open(os.path.join(self.root, "wal.log"), "ab") as stream:
            stream.write(bytes([0xe4, 0xb8]))
        reopened = Engine.open(self.root)
        self.assertEqual(reopened.attrs(cid)["label"], "cat")
        reopened.close()

    def test_nested_attrs_are_copied_on_write_and_read(self):
        nested = {"caption": {"tokens": ["cat"]}}
        cid = self.eng.add_clip("v1", 0, 2, {"text": b"x"}, attrs=nested)
        nested["caption"]["tokens"].append("mutated")
        observed = self.eng.attrs(cid)
        observed["caption"]["tokens"].append("outside")
        self.assertEqual(self.eng.attrs(cid)["caption"]["tokens"], ["cat"])
        patch_data = {"caption": {"tokens": ["updated"]}}
        self.eng.update_attrs(cid, patch_data)
        patch_data["caption"]["tokens"].append("mutated")
        self.assertEqual(self.eng.attrs(cid)["caption"]["tokens"], ["updated"])

    def test_chunk_and_metadata_limits(self):
        with self.assertRaises(ValueError):
            self.eng.add_clip("v1", 2, 1, {"video": b"x"})
        with self.assertRaises(ValueError):
            self.eng.add_clip("v1", 0, 1, {"video": b"x"}, attrs={"x": float("nan")})
        with self.assertRaises(ValueError):
            self.eng.add_clip("v1", 0, 1, {"video": b"x" * (1 << 20)})
        with self.assertRaises(ValueError):
            Engine.open(self.root + "-bad", create=True, segment_size=8)

    def test_segment_rollover_respects_configured_size(self):
        small_root = self.root + "-small"
        eng = Engine.open(small_root, create=True, segment_size=5000)
        try:
            eng.add_clip("v", 0, 1, {"video": b"a" * 3000})
            eng.add_clip("v", 1, 2, {"video": b"b" * 3000})
            self.assertTrue(all(size <= 5000 for size in eng._seg_sizes.values()))
        finally:
            eng.close()
            shutil.rmtree(small_root, ignore_errors=True)

    def test_track_id_corruption_is_detected(self):
        cid = self._add()
        path = self.eng._segments[1]
        with open(path, "r+b") as stream:
            stream.seek(8)
            stream.write(b"\xff")
        with self.assertRaisesRegex(CorruptChunkError, "track id mismatch"):
            self.eng.get_clip(cid, ["video"])

    def test_manifest_failure_does_not_advance_memory_state(self):
        cid = self._add()
        old_version = self.eng.stats()["version"]
        with patch.object(self.eng, "_write_manifest", side_effect=OSError("before replace")):
            with self.assertRaises(CommitUncertainError):
                self.eng.replace_track(cid, "video", b"lost")
        self.assertEqual(self.eng.stats()["version"], old_version)
        self.assertEqual(self.eng.get_clip(cid, ["video"])["video"], b"V" * 4096)
        with self.assertRaisesRegex(Exception, "reopen"):
            self.eng.update_attrs(cid, {"label": "blocked"})

    def test_manifest_rename_then_directory_fsync_failure_is_uncertain(self):
        import vde.engine as engine_module
        cid = self._add()
        old_version = self.eng.stats()["version"]
        with patch("vde.engine._fsync_directory", side_effect=OSError("injected dir fsync failure")):
            with self.assertRaises(engine_module.CommitUncertainError) as caught:
                self.eng.replace_track(cid, "video", b"committed")
        self.assertEqual(caught.exception.version, old_version + 1)
        self.assertEqual(self.eng.stats()["version"], old_version + 1)
        self.assertEqual(self.eng.get_clip(cid, ["video"])["video"], b"committed")
        with self.assertRaisesRegex(Exception, "reopen"):
            self.eng.update_attrs(cid, {"label": "blocked"})
        reopened = Engine.open(self.root)
        try:
            self.assertEqual(reopened.get_clip(cid, ["video"])["video"], b"committed")
            self.assertEqual(reopened.stats()["version"], old_version + 1)
        finally:
            reopened.close()

    def test_wal_only_attribute_commit_recovers_before_checkpoint(self):
        cid = self._add(label="before")
        manifest_path = os.path.join(self.root, "MANIFEST")
        with open(manifest_path, encoding="utf-8") as stream:
            manifest_version = json.load(stream)["version"]
        self.eng.update_attrs(cid, {"label": "after"})
        self.assertEqual(self.eng.stats()["version"], manifest_version + 1)
        with open(manifest_path, encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["version"], manifest_version)
        reopened = Engine.open(self.root)
        try:
            self.assertEqual(reopened.attrs(cid)["label"], "after")
            self.assertEqual(reopened.stats()["version"], manifest_version + 1)
        finally:
            reopened.close()

    def test_wal_fsync_failure_has_uncertain_outcome_and_requires_reopen(self):
        import vde.engine as engine_module
        cid = self._add(label="before")
        old_version = self.eng.stats()["version"]
        with patch("vde.engine.os.fsync", side_effect=OSError("injected WAL fsync failure")):
            with self.assertRaises(engine_module.CommitUncertainError) as caught:
                self.eng.update_attrs(cid, {"label": "after"})
        self.assertEqual(caught.exception.version, old_version + 1)
        self.assertEqual(self.eng.attrs(cid)["label"], "before")
        with self.assertRaisesRegex(Exception, "reopen"):
            self.eng.update_attrs(cid, {"label": "blocked"})
        reopened = Engine.open(self.root)
        try:
            self.assertEqual(reopened.attrs(cid)["label"], "after")
            self.assertEqual(reopened.stats()["version"], old_version + 1)
        finally:
            reopened.close()

    def test_structural_wal_fsync_failure_uses_uncertain_error(self):
        import vde.engine as engine_module

        cid = self._add()
        old_version = self.eng.stats()["version"]
        real_fsync = engine_module.os.fsync
        calls = 0

        def fail_wal_fsync(fd):
            nonlocal calls
            calls += 1
            if calls == 2:  # Segment fsync succeeds; WAL fsync fails.
                raise OSError("injected WAL fsync failure")
            return real_fsync(fd)

        with patch("vde.engine.os.fsync", side_effect=fail_wal_fsync):
            with self.assertRaises(engine_module.CommitUncertainError) as caught:
                self.eng.replace_track(cid, "video", b"not-yet-committed")

        self.assertEqual(caught.exception.version, old_version + 1)
        self.assertEqual(self.eng.stats()["version"], old_version)
        self.assertEqual(self.eng.get_clip(cid, ["video"])["video"], b"V" * 4096)
        with self.assertRaisesRegex(Exception, "reopen"):
            self.eng.update_attrs(cid, {"label": "blocked"})

        reopened = Engine.open(self.root)
        try:
            self.assertEqual(reopened.stats()["version"], old_version)
            self.assertEqual(reopened.get_clip(cid, ["video"])["video"], b"V" * 4096)
        finally:
            reopened.close()

    def test_wal_envelope_and_legacy_formats_replay(self):
        cid = self._add()
        wal = os.path.join(self.root, "wal.log")
        with open(wal, encoding="utf-8") as stream:
            envelope = json.loads(stream.readline())
        self.assertEqual(envelope["format"], 2)
        envelope["format"] = 1
        with open(wal, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(envelope, separators=(",", ":")) + "\n")
        reopened = Engine.open(self.root)
        self.assertEqual(reopened.get_clip(cid)["video"], b"V" * 4096)
        envelope.pop("format")
        with open(wal, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(envelope, separators=(",", ":")) + "\n")
        reopened = Engine.open(self.root)
        self.assertEqual(reopened.get_clip(cid)["video"], b"V" * 4096)
        with open(wal, encoding="utf-8") as stream:
            envelope = json.loads(stream.readline())
        with open(wal, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(envelope["record"], separators=(",", ":")) + "\n")
        reopened = Engine.open(self.root)
        self.assertEqual(reopened.attrs(cid)["label"], "cat")

    def test_wal_rejects_committed_operation_with_unknown_fields(self):
        self._add()
        wal = os.path.join(self.root, "wal.log")
        with open(wal, encoding="utf-8") as stream:
            envelope = json.loads(stream.readline())
        op = envelope["record"]
        op["surprise"] = True
        body = json.dumps(op, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
        envelope["crc32"] = zlib.crc32(body) & 0xFFFFFFFF
        with open(wal, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(envelope, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n")
        with self.assertRaisesRegex(Exception, "invalid committed WAL operation"):
            Engine.open(self.root)

    def test_native_batch_reader_matches_python_and_checks_crc(self):
        from vde import native
        if not native.AVAILABLE:
            self.skipTest("optional Rust extension is not installed")
        cid = self._add()
        expected = self.eng.get_clip(cid)
        with patch("vde.native._read_extents", return_value=None):
            self.assertEqual(expected, self.eng.get_clip(cid))
        ext = self.eng._clips[cid]["tracks"]["video"]
        with open(self.eng._segments[ext["seg"]], "r+b") as stream:
            stream.seek(ext["off"])
            byte = stream.read(1)
            stream.seek(ext["off"])
            stream.write(bytes([byte[0] ^ 1]))
        with self.assertRaises(CorruptChunkError):
            self.eng.get_clip(cid)


    def test_reader_pin_allows_compaction_and_defers_segment_unlink(self):
        import vde.engine as engine_module
        cid = self._add()
        old_seg_id = self.eng._clips[cid]["tracks"]["video"]["seg"]
        old_path = self.eng._segments[old_seg_id]
        read_entered = threading.Event()
        release_read = threading.Event()
        compact_done = threading.Event()
        outcomes = {}
        original = engine_module._read_tracks

        def delayed_read(*args, **kwargs):
            read_entered.set()
            if not release_read.wait(5):
                raise TimeoutError("test did not release reader")
            return original(*args, **kwargs)

        def reader():
            try:
                outcomes["data"] = self.eng.get_clip(cid, ["video"])
            except Exception as exc:
                outcomes["read_error"] = exc

        def compactor():
            try:
                outcomes["compact"] = self.eng.compact()
            except Exception as exc:
                outcomes["compact_error"] = exc
            finally:
                compact_done.set()

        with patch("vde.engine._read_tracks", side_effect=delayed_read):
            read_thread = threading.Thread(target=reader)
            read_thread.start()
            self.assertTrue(read_entered.wait(2))
            self.assertEqual(self.eng._reader_pins.get(old_seg_id), 1)
            compact_thread = threading.Thread(target=compactor)
            compact_thread.start()
            try:
                self.assertTrue(compact_done.wait(3), "compaction blocked behind an active read")
                self.assertTrue(os.path.exists(old_path), "pinned Segment was removed too early")
            finally:
                release_read.set()
            read_thread.join(5)
            compact_thread.join(5)
        self.assertFalse(read_thread.is_alive())
        self.assertFalse(compact_thread.is_alive())
        self.assertNotIn("read_error", outcomes)
        self.assertNotIn("compact_error", outcomes)
        self.assertEqual(outcomes["data"]["video"], b"V" * 4096)
        self.assertFalse(os.path.exists(old_path), "retired Segment was not removed after last reader")

    def test_compaction_pins_source_against_another_compactor(self):
        import vde.engine as engine_module

        cid = self._add()
        old_sid = self.eng._clips[cid]["tracks"]["video"]["seg"]
        old_path = self.eng._segments[old_sid]
        first_read = threading.Event()
        release_first = threading.Event()
        call_lock = threading.Lock()
        calls = {"count": 0}
        outcomes = {}
        original = engine_module._read_extent

        def delayed_first_read(*args, **kwargs):
            with call_lock:
                calls["count"] += 1
                should_wait = calls["count"] == 1
            if should_wait:
                first_read.set()
                if not release_first.wait(5):
                    raise TimeoutError("test did not release first compactor")
            return original(*args, **kwargs)

        def run_compaction(name):
            try:
                outcomes[name] = self.eng.compact()
            except Exception as exc:
                outcomes[name + "_error"] = exc

        with patch("vde.engine._read_extent", side_effect=delayed_first_read):
            first = threading.Thread(target=run_compaction, args=("first",))
            first.start()
            self.assertTrue(first_read.wait(2))
            self.assertEqual(self.eng._reader_pins.get(old_sid), 1)

            second = threading.Thread(target=run_compaction, args=("second",))
            second.start()
            second.join(5)
            try:
                self.assertFalse(second.is_alive())
                self.assertNotIn("second_error", outcomes)
                self.assertTrue(os.path.exists(old_path), "first compactor's source was unlinked")
            finally:
                release_first.set()
            first.join(5)

        self.assertFalse(first.is_alive())
        self.assertNotIn("first_error", outcomes)
        self.assertFalse(os.path.exists(old_path), "retired source was not removed after both compactions")
        self.assertEqual(self.eng.get_clip(cid, ["video"])["video"], b"V" * 4096)

    def test_empty_compaction_does_not_reuse_pinned_segment_id(self):
        import vde.engine as engine_module

        cid = self._add()
        old_sid = self.eng._clips[cid]["tracks"]["video"]["seg"]
        old_path = self.eng._segments[old_sid]
        entered = threading.Event()
        release = threading.Event()
        result = {}

        original = engine_module._read_tracks

        def delayed_read(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test did not release reader")
            return original(*args, **kwargs)

        def reader():
            try:
                result["data"] = self.eng.get_clip(cid, ["video"])
            except Exception as exc:
                result["read_error"] = exc

        with patch("vde.engine._read_tracks", side_effect=delayed_read):
            thread = threading.Thread(target=reader)
            thread.start()
            self.assertTrue(entered.wait(2))
            self.eng.delete_clip(cid)
            self.eng.compact()  # Empty output used to reset the allocator to ID 1.
            new_cid = self._add(video="new")
            new_sid = self.eng._clips[new_cid]["tracks"]["video"]["seg"]
            new_path = self.eng._segments[new_sid]
            self.assertNotEqual(old_sid, new_sid)
            release.set()
            thread.join(5)

        self.assertFalse(thread.is_alive())
        self.assertNotIn("read_error", result)
        self.assertEqual(result["data"]["video"], b"V" * 4096)
        self.assertFalse(os.path.exists(old_path))
        self.assertTrue(os.path.exists(new_path))
        self.assertEqual(self.eng.get_clip(new_cid, ["video"])["video"], b"V" * 4096)

    def test_compaction_copy_merges_writes_without_retry(self):
        import vde.engine as engine_module

        cid = self._add()
        entered = threading.Event()
        release = threading.Event()
        writer_done = threading.Event()
        outcomes = {}
        original = engine_module._read_extent

        def delayed_read(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test did not release compaction")
            return original(*args, **kwargs)

        def compactor():
            try:
                outcomes["compact"] = self.eng.compact()
            except Exception as exc:
                outcomes["compact_error"] = exc

        def writer():
            try:
                self.eng.update_attrs(cid, {"label": "during-compaction"})
            except Exception as exc:
                outcomes["write_error"] = exc
            finally:
                writer_done.set()

        with patch("vde.engine._read_extent", side_effect=delayed_read):
            compact_thread = threading.Thread(target=compactor)
            compact_thread.start()
            self.assertTrue(entered.wait(2))
            write_thread = threading.Thread(target=writer)
            write_thread.start()
            try:
                self.assertTrue(writer_done.wait(2), "writer blocked during compaction copy")
            finally:
                release.set()
            compact_thread.join(5)
            write_thread.join(5)

        self.assertFalse(compact_thread.is_alive())
        self.assertFalse(write_thread.is_alive())
        self.assertNotIn("write_error", outcomes)
        self.assertNotIn("compact_error", outcomes)
        self.assertEqual(outcomes["compact"]["published_version"], self.eng._version)
        self.assertEqual(self.eng.attrs(cid)["label"], "during-compaction")
        self.assertEqual(self.eng.get_clip(cid, ["video"])["video"], b"V" * 4096)

    def test_snapshot_pickle_uses_file_backed_metadata(self):
        import gc
        import pickle

        cid = self._add(label="cat")
        snapshot = self.eng.snapshot()
        encoded = pickle.dumps(snapshot)
        self.assertLess(len(encoded), 4096)
        restored = pickle.loads(encoded)
        self.assertEqual(restored.clip_ids(), [cid])
        self.assertEqual(restored.attrs(cid)["label"], "cat")
        self.assertEqual(restored.get_clip(cid, ["video"])["video"], b"V" * 4096)
        self.assertEqual(restored.clip_id_at(0), cid)
        self.assertEqual(restored.clip_count(), 1)
        metadata_path = restored._ipc_meta_path
        restored.close()
        del restored
        snapshot.close()
        del snapshot
        gc.collect()
        self.assertFalse(os.path.exists(metadata_path))

    def test_snapshot_records_are_shared_until_a_clip_changes(self):
        cid = self._add(label="cat")
        snap = self.eng.snapshot()
        original = self.eng._clips[cid]
        self.assertIs(snap._clips[cid], original)
        self.eng.update_attrs(cid, {"label": "dog"})
        self.assertIsNot(self.eng._clips[cid], original)
        self.assertIs(snap._clips[cid], original)
        self.assertEqual(snap.attrs(cid)["label"], "cat")
        self.assertEqual(self.eng.attrs(cid)["label"], "dog")

    def test_persistence_and_wal_replay(self):
        cid = self._add(label="cat")
        self.eng.update_attrs(cid, {"label": "dog"})
        self.eng.close()
        eng2 = Engine.open(self.root)
        self.assertEqual(eng2.attrs(cid)["label"], "dog")
        self.assertEqual(eng2.get_clip(cid, ["video"])["video"], b"V" * 4096)
        eng2.close()


    def test_wal_checksum_detects_committed_corruption(self):
        self._add()
        wal = os.path.join(self.root, "wal.log")
        with open(wal, "r+", encoding="utf-8") as stream:
            envelope = json.loads(stream.readline())
            envelope["record"]["clip"]["attrs"]["label"] = "tampered"
            stream.seek(0)
            stream.write(json.dumps(envelope, separators=(",", ":")) + "\n")
            stream.truncate()
        with self.assertRaisesRegex(Exception, "WAL checksum mismatch"):
            Engine.open(self.root)

    def test_wal_rejects_unknown_committed_envelope_version(self):
        self._add()
        wal = os.path.join(self.root, "wal.log")
        with open(wal, "r+", encoding="utf-8") as stream:
            envelope = json.loads(stream.readline())
            envelope["format"] = 3
            stream.seek(0)
            stream.write(json.dumps(envelope, separators=(",", ":")) + "\n")
            stream.truncate()
        with self.assertRaisesRegex(Exception, "unsupported or malformed committed WAL envelope"):
            Engine.open(self.root)

    def test_uncommitted_wal_tail_is_dropped(self):
        cid = self._add()
        self.eng.close()
        wal = os.path.join(self.root, "wal.log")
        with open(wal, "a", encoding="utf-8") as f:
            f.write(json.dumps({"v": 999, "op": "set_attrs", "id": cid,
                                "attrs": {"label": "phantom"}}) + "\n")
        eng2 = Engine.open(self.root)
        self.assertEqual(eng2.attrs(cid)["label"], "cat")
        eng2.close()
        with open(wal, encoding="utf-8") as f:
            self.assertNotIn("phantom", f.read())

    def test_checksum_detects_corruption(self):
        cid = self._add()
        seg = os.path.join(self.root, "seg-000001.vdchunk")
        with open(seg, "r+b") as f:
            f.seek(20)
            f.write(b"\x00\x00\x00\x00")
        with self.assertRaises(CorruptChunkError):
            self.eng.get_clip(cid, ["video"])

    def test_query_filters(self):
        c1 = self._add("v1", 0.0, "cat")
        c2 = self._add("v1", 10.0, "dog")
        c3 = self._add("v2", 0.0, "cat")
        self.assertEqual(self.eng.query(video="v1"), [c1, c2])
        self.assertEqual(self.eng.query(tag="label:cat"), [c1, c3])
        self.assertEqual(self.eng.query(tag="label:cat", video="v2"), [c3])
        self.assertEqual(self.eng.query(t0=5.0, t1=20.0), [c2])

    def test_compaction_reclaims_dead_space(self):
        cid = self._add()
        for _ in range(5):
            self.eng.replace_track(cid, "video", b"N" * 4096)
        before = self.eng.stats()["dead_bytes"]
        self.assertGreater(before, 0)
        res = self.eng.compact()
        self.assertGreater(res["reclaimed_bytes"], 0)
        self.assertEqual(self.eng.stats()["dead_bytes"], 0)
        self.assertEqual(self.eng.get_clip(cid, ["video"])["video"], b"N" * 4096)
        cid2 = self._add("v9", 0.0, "cat")
        self.assertEqual(self.eng.get_clip(cid2, ["audio"])["audio"], b"A" * 512)


    def test_interrupted_commit_then_reopen_and_write(self):
        cid = self._add()
        with patch.object(self.eng, "_write_manifest", side_effect=OSError("interrupted")):
            with self.assertRaises(CommitUncertainError):
                self.eng.replace_track(cid, "video", b"uncommitted payload")
        self.eng.close()
        self.eng = Engine.open(self.root)
        self.assertEqual(self.eng.get_clip(cid, ["video"])["video"], b"V" * 4096)
        self.eng.replace_track(cid, "video", b"committed")
        self.assertEqual(self.eng.get_clip(cid, ["video"])["video"], b"committed")

    def test_compaction_preserves_active_snapshot(self):
        cid = self._add()
        snap = self.eng.snapshot()
        old_path = snap._segments[self.eng._clips[cid]["tracks"]["video"]["seg"]]
        self.eng.replace_track(cid, "video", b"new")
        self.eng.compact(max_segments=1)
        self.assertEqual(snap.get_clip(cid, ["video"])["video"], b"V" * 4096)
        self.assertTrue(os.path.exists(old_path))
        snap.close()
        self.assertFalse(os.path.exists(old_path))
        self.assertEqual(self.eng.get_clip(cid, ["video"])["video"], b"new")

    def test_bounded_compaction_never_deletes_concurrent_new_segment(self):
        import vde.engine as engine_module

        cid = self._add()
        entered = threading.Event()
        release = threading.Event()
        original = engine_module._read_extent
        outcome = {}

        def delayed(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test did not release compaction")
            return original(*args, **kwargs)

        def run_compaction():
            try:
                outcome["result"] = self.eng.compact(max_segments=1)
            except Exception as exc:
                outcome["error"] = exc

        with patch("vde.engine._read_extent", side_effect=delayed):
            thread = threading.Thread(target=run_compaction)
            thread.start()
            self.assertTrue(entered.wait(2))
            new_id = self._add(video="concurrent")
            new_sid = self.eng._clips[new_id]["tracks"]["video"]["seg"]
            new_path = self.eng._segments[new_sid]
            release.set()
            thread.join(5)

        self.assertNotIn("error", outcome)
        self.assertTrue(os.path.exists(new_path))
        self.assertIn(new_sid, self.eng._segments)
        self.assertEqual(self.eng.get_clip(new_id, ["video"])["video"], b"V" * 4096)
        self.assertEqual(outcome["result"]["compacted_segments"], 1)

    def test_bounded_compaction_advances_one_segment_at_a_time(self):
        self.eng.close()
        self.eng = Engine.open(self.root, segment_size=5000)
        ids = [self._add(video=f"v{i}") for i in range(3)]
        before = self.eng.stats()["segments"]
        result = self.eng.compact(max_segments=1, max_input_bytes=5000)
        self.assertEqual(result["compacted_segments"], 1)
        self.assertLessEqual(result["input_bytes"], 5000)
        self.assertGreaterEqual(self.eng.stats()["segments"], before)
        for cid in ids:
            self.assertEqual(self.eng.get_clip(cid, ["video"])["video"], b"V" * 4096)

    def test_default_id_survives_delete_and_reopen(self):
        first, second = self._add(), self._add()
        self.eng.delete_clip(first)
        third = self._add()
        self.eng.delete_clip(third)
        self.eng.close()
        self.eng = Engine.open(self.root)
        self.assertNotIn(self._add(), (first, second, third))


if __name__ == "__main__":
    unittest.main()
