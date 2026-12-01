"""VDEF 原型单元测试。

运行：cd prototype && python -m unittest discover -s tests -v
"""

from __future__ import annotations

from unittest.mock import patch

import json
import os
import shutil
import unittest
import uuid

from vde.engine import ClipNotFound, CorruptChunkError, Engine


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
        self.eng.update_attrs(cid, {"label": "dog"})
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

    def test_persistence_and_wal_replay(self):
        cid = self._add(label="cat")
        self.eng.update_attrs(cid, {"label": "dog"})
        self.eng.close()
        eng2 = Engine.open(self.root)
        self.assertEqual(eng2.attrs(cid)["label"], "dog")
        self.assertEqual(eng2.get_clip(cid, ["video"])["video"], b"V" * 4096)
        eng2.close()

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
            with self.assertRaises(OSError):
                self.eng.replace_track(cid, "video", b"uncommitted payload")
        self.eng.close()
        self.eng = Engine.open(self.root)
        self.assertEqual(self.eng.get_clip(cid, ["video"])["video"], b"V" * 4096)
        self.eng.replace_track(cid, "video", b"committed")
        self.assertEqual(self.eng.get_clip(cid, ["video"])["video"], b"committed")

    def test_compaction_preserves_active_snapshot(self):
        cid = self._add()
        snap = self.eng.snapshot()
        self.eng.replace_track(cid, "video", b"new")
        with self.assertRaisesRegex(Exception, "active snapshots"):
            self.eng.compact()
        self.assertEqual(snap.get_clip(cid, ["video"])["video"], b"V" * 4096)
        del snap
        self.eng.compact()
        self.assertEqual(self.eng.get_clip(cid, ["video"])["video"], b"new")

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
