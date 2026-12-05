"""VDEF —— Clip 原生视频数据引擎（参考实现 / Reference prototype）.

本模块实现了一套面向"海量短时序片段（Clip）"的存储与索引内核，核心特性：

1. Clip 原生容器：元数据与载荷分离，Clip / Track 粒度寻址，读取时只触碰所需区间；
2. 细粒度随机读写：按 extent 精确定位，避免整文件扫描带来的无效 IO；
3. 毫秒级局部更新：属性修正走 WAL 追加，内容替换走 COW（写时复制）+ 原子提交，
   不重写 GB 级原文件；
4. MVCC 快照：训练任务持有版本快照，后台清洗/标注更新不打断训练消费；
5. 垃圾回收与压缩：回收被替换的旧 extent，控制空间放大。

注意：这是用于方案验证的单机 Python 参考实现，不追求生产级并发与分布式能力；
接口与磁盘格式在 docs/02-技术方案.md 中有完整说明。
"""

from __future__ import annotations

import copy
import errno
import json
import os
import struct
import sqlite3
import tempfile
import threading
import time
import weakref
import zlib
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from . import native as _native

FORMAT_VERSION = 1
MAGIC = b"VDEF\x00\x01"
MANIFEST = "MANIFEST"
CHUNK_HEADER = struct.Struct("<IIBBH")  # crc32, payload_len, track_id, flags, reserved
CHUNK_HEADER_SIZE = CHUNK_HEADER.size  # 12 bytes
TRACK_IDS = {"video": 1, "audio": 2, "text": 3, "meta": 4}
TRACK_NAMES = {v: k for k, v in TRACK_IDS.items()}
DEFAULT_SEGMENT_SIZE = 64 * 1024 * 1024  # 64 MiB
MAX_CHUNK_SIZE = 64 * 1024 * 1024
MAX_ATTR_DEPTH = 32
CHECKPOINT_EVERY = 2048  # 超过该条数的 WAL 自动 checkpoint
WAL_ENVELOPE_VERSION = 2
WAL_SUPPORTED_ENVELOPE_VERSIONS = frozenset((1, WAL_ENVELOPE_VERSION))


class _TimedRLock:
    """RLock wrapper that exposes aggregate contention without changing callers."""

    def __init__(self):
        self._lock = threading.RLock()
        self.wait_seconds = 0.0
        self.acquisitions = 0

    def acquire(self, *args, **kwargs):
        started = time.perf_counter()
        acquired = self._lock.acquire(*args, **kwargs)
        if acquired:
            self.wait_seconds += time.perf_counter() - started
            self.acquisitions += 1
        return acquired

    def release(self):
        return self._lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()
        return False


class VDEFError(Exception):
    """引擎异常基类。"""


class CorruptChunkError(VDEFError):
    """校验和不匹配。"""


class ClipNotFound(VDEFError):
    """Clip 不存在。"""


class CommitUncertainError(VDEFError):
    """WAL/Manifest durable publication failed; reopen and inspect before retrying."""

    def __init__(self, version: int):
        self.version = version
        super().__init__(f"commit outcome uncertain at version {version}; reopen and inspect before retrying")


def _crc(payload: bytes) -> int:
    return zlib.crc32(payload) & 0xFFFFFFFF


def _fsync_directory(path: str) -> None:
    """Persist directory-entry changes where POSIX exposes directory fsync."""
    if os.name == "nt":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(path or ".", flags)
    except OSError as exc:
        if exc.errno in (errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP):
            return
        raise
    try:
        try:
            os.fsync(fd)
        except OSError as exc:
            if exc.errno not in (errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP):
                raise
    finally:
        os.close(fd)


def _atomic_replace(src: str, dst: str, retries: int = 20, sync: bool = True) -> None:
    """Atomically replace a file and persist its parent directory entry."""
    last = None
    for attempt in range(retries):
        try:
            os.replace(src, dst)
            break
        except PermissionError as exc:
            last = exc
            time.sleep(0.005 * (attempt + 1))
    else:
        raise last  # type: ignore[misc]
    if sync:
        _fsync_directory(os.path.dirname(dst))


def _dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


class Extent:
    """一段物理载荷的定位信息（位于某个 segment 内）。"""

    __slots__ = ("seg", "off", "length", "crc")

    def __init__(self, seg: int, off: int, length: int, crc: int):
        self.seg = seg
        self.off = off
        self.length = length
        self.crc = crc

    def to_dict(self) -> dict:
        return {"seg": self.seg, "off": self.off, "len": self.length, "crc": self.crc}

    @classmethod
    def from_dict(cls, d: dict) -> "Extent":
        return cls(d["seg"], d["off"], d["len"], d["crc"])


def _read_tracks(record: dict, wanted: Iterable[str], segments: Dict[int, str],
                 segment_sizes: Optional[Dict[int, int]] = None) -> Dict[str, bytes]:
    """Batch same-Segment Track reads in Rust when the optional extension is installed."""
    grouped = {}
    for name in wanted:
        raw = record["tracks"].get(name)
        if raw is not None:
            grouped.setdefault(raw["seg"], []).append((name, Extent.from_dict(raw)))
    out: Dict[str, bytes] = {}
    for sid, items in grouped.items():
        path = segments[sid]
        size = segment_sizes[sid] if segment_sizes is not None else os.path.getsize(path)
        accelerated = None
        if len(items) > 1:
            accelerated = _native.read_extents(
                path, [(ext.off, ext.length, ext.crc, TRACK_IDS[name]) for name, ext in items], size)
        if accelerated is None:
            for name, ext in items:
                out[name] = _read_extent(path, ext, TRACK_IDS[name], size)
        else:
            out.update((name, payload) for (name, _), payload in zip(items, accelerated))
    return out


def _remove_snapshot_catalog(path: str) -> None:
    for suffix in ("", "-journal", "-wal", "-shm"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass


class Snapshot:
    """Immutable read view; spawn workers use a small file-backed descriptor."""

    def __init__(self, clips: Dict[str, dict], segments: Dict[int, str],
                 segment_sizes: Dict[int, int], version: int, release_pins=None):
        # Records are immutable after publication. Copy the outer mapping so
        # future additions/deletions do not change this view.
        self._clips: Optional[Dict[str, dict]] = dict(clips)
        self._segments = dict(segments)
        self._segment_sizes = dict(segment_sizes)
        self.version = version
        self._ipc_meta_path: Optional[str] = None
        self._ipc_meta_owner = False
        self._ipc_meta_finalizer = None
        self._ipc_conn = None
        self._ipc_lock = threading.RLock()
        self._clip_order = None
        self._pin_finalizer = (
            weakref.finalize(self, release_pins, tuple(self._segments))
            if release_pins is not None else None
        )

    def _ensure_ipc_catalog(self) -> str:
        if self._ipc_meta_path is not None:
            return self._ipc_meta_path
        fd, path = tempfile.mkstemp(prefix="vdef-snapshot-", suffix=".sqlite")
        os.close(fd)
        try:
            connection = sqlite3.connect(path)
            try:
                connection.execute(
                    "CREATE TABLE clip_records (seq INTEGER PRIMARY KEY, clip_id TEXT UNIQUE, record TEXT NOT NULL)"
                )
                connection.executemany(
                    "INSERT INTO clip_records(seq, clip_id, record) VALUES (?, ?, ?)",
                    ((index, cid, _dumps(record))
                     for index, (cid, record) in enumerate((self._clips or {}).items())),
                )
                connection.commit()
            finally:
                connection.close()
        except BaseException:
            _remove_snapshot_catalog(path)
            raise
        self._ipc_meta_path = path
        self._ipc_meta_owner = True
        self._ipc_meta_finalizer = weakref.finalize(self, _remove_snapshot_catalog, path)
        return path

    def __getstate__(self) -> dict:
        path = self._ensure_ipc_catalog()
        # Do not pickle the large Python record map or an open SQLite handle.
        return {
            "_clips": None,
            "_segments": self._segments,
            "_segment_sizes": self._segment_sizes,
            "version": self.version,
            "_ipc_meta_path": path,
        }

    def __setstate__(self, state: dict) -> None:
        self._clips = None
        self._segments = state["_segments"]
        self._segment_sizes = state.get("_segment_sizes", {})
        self.version = state["version"]
        self._ipc_meta_path = state["_ipc_meta_path"]
        self._ipc_meta_owner = False
        self._ipc_meta_finalizer = None
        self._ipc_conn = None
        self._ipc_lock = threading.RLock()
        self._clip_order = None
        self._pin_finalizer = None

    def _connection(self):
        if self._ipc_conn is None:
            if self._ipc_meta_path is None:
                raise VDEFError("snapshot metadata is unavailable")
            uri = Path(self._ipc_meta_path).as_uri() + "?mode=ro"
            self._ipc_conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        return self._ipc_conn

    def _record(self, clip_id: str) -> dict:
        if self._clips is not None:
            rec = self._clips.get(clip_id)
            if rec is None:
                raise ClipNotFound(clip_id)
            return rec
        with self._ipc_lock:
            row = self._connection().execute(
                "SELECT record FROM clip_records WHERE clip_id = ?", (clip_id,)
            ).fetchone()
        if row is None:
            raise ClipNotFound(clip_id)
        return json.loads(row[0])

    def clip_count(self) -> int:
        if self._clips is not None:
            return len(self._clips)
        with self._ipc_lock:
            return int(self._connection().execute("SELECT COUNT(*) FROM clip_records").fetchone()[0])

    def clip_id_at(self, index: int) -> str:
        if self._clips is not None:
            if self._clip_order is None:
                self._clip_order = tuple(self._clips)
            try:
                return self._clip_order[index]
            except IndexError:
                raise IndexError(index) from None
        with self._ipc_lock:
            row = self._connection().execute(
                "SELECT clip_id FROM clip_records WHERE seq = ?", (index,)
            ).fetchone()
        if row is None:
            raise IndexError(index)
        return row[0]

    def clip_ids(self) -> List[str]:
        if self._clips is not None:
            return list(self._clips)
        with self._ipc_lock:
            return [row[0] for row in self._connection().execute(
                "SELECT clip_id FROM clip_records ORDER BY seq"
            )]

    def get_clip(self, clip_id: str, tracks: Optional[Iterable[str]] = None) -> Dict[str, bytes]:
        rec = self._record(clip_id)
        wanted = list(tracks) if tracks is not None else list(rec["tracks"])
        return _read_tracks(rec, wanted, self._segments, self._segment_sizes)

    def attrs(self, clip_id: str) -> dict:
        return copy.deepcopy(self._record(clip_id)["attrs"])

    def find(self, tag: Optional[str] = None, video: Optional[str] = None,
             t0: Optional[float] = None, t1: Optional[float] = None) -> List[str]:
        if self._clips is not None:
            records = self._clips.items()
        else:
            with self._ipc_lock:
                records = [
                    (row[0], json.loads(row[1]))
                    for row in self._connection().execute(
                        "SELECT clip_id, record FROM clip_records ORDER BY seq"
                    )
                ]
        hits = []
        for cid, rec in records:
            if video is not None and rec["video"] != video:
                continue
            if t0 is not None and rec["t1"] <= t0:
                continue
            if t1 is not None and rec["t0"] >= t1:
                continue
            if tag is not None and tag not in _tags_of(rec):
                continue
            hits.append(cid)
        hits.sort(key=lambda c: (self._record(c)["video"], self._record(c)["t0"], c))
        return hits

    def close(self) -> None:
        if self._ipc_conn is not None:
            self._ipc_conn.close()
            self._ipc_conn = None
        if self._ipc_meta_owner and self._ipc_meta_finalizer is not None:
            self._ipc_meta_finalizer()
            self._ipc_meta_owner = False
        if self._pin_finalizer is not None and self._pin_finalizer.alive:
            self._pin_finalizer()


def _tags_of(rec: dict) -> List[str]:
    return [f"{k}:{v}" for k, v in rec.get("attrs", {}).items()]


def _read_extent(path: str, ext: Extent, expected_track: Optional[int] = None,
                 segment_size: Optional[int] = None) -> bytes:
    if ext.off < CHUNK_HEADER_SIZE or ext.length < 0 or ext.length > MAX_CHUNK_SIZE:
        raise CorruptChunkError("extent bounds invalid")
    end = ext.off + ext.length
    if segment_size is not None and end > segment_size:
        raise CorruptChunkError("extent exceeds committed segment size")
    with open(path, "rb") as f:
        f.seek(ext.off - CHUNK_HEADER_SIZE)
        head = f.read(CHUNK_HEADER_SIZE)
        if len(head) != CHUNK_HEADER_SIZE:
            raise CorruptChunkError(f"chunk header truncated in {path}")
        crc, plen, track_id, _flags, _res = CHUNK_HEADER.unpack(head)
        if plen != ext.length or plen > MAX_CHUNK_SIZE:
            raise CorruptChunkError("extent length mismatch")
        if track_id not in TRACK_IDS.values() or (expected_track is not None and track_id != expected_track):
            raise CorruptChunkError("track id mismatch")
        if _flags != 0 or _res != 0:
            raise CorruptChunkError("unsupported chunk flags")
        payload = f.read(plen)
    if len(payload) != plen:
        raise CorruptChunkError("payload truncated")
    if _crc(payload) != crc or crc != ext.crc:
        raise CorruptChunkError("crc mismatch")
    return payload


class Engine:
    """单写多读的 Clip 存储引擎。"""

    def __init__(self, root: str, segment_size: int = DEFAULT_SEGMENT_SIZE, sync: bool = True):
        self.root = os.path.abspath(root)
        if segment_size <= CHUNK_HEADER_SIZE or segment_size > MAX_CHUNK_SIZE + CHUNK_HEADER_SIZE:
            raise ValueError("segment_size out of supported bounds")
        self.segment_size = segment_size
        self.sync = sync
        self._lock = _TimedRLock()
        self._write_lock = threading.Lock()
        self._clips: Dict[str, dict] = {}
        self._reader_pins: Dict[int, int] = {}
        self._retired_segments: Dict[int, str] = {}
        self._segments: Dict[int, str] = {}      # seg id -> absolute path
        self._seg_sizes: Dict[int, int] = {}     # seg id -> current size
        self._next_seg = 1
        self._next_clip = 1
        self._snapshots = weakref.WeakSet()
        self._write_failed = False
        self._version = 0
        self._catalog_version = 0
        self._wal_path = os.path.join(self.root, "wal.log")
        self._wal_lines = 0
        self._checkpoint_due = False
        self._checkpoint_thread = None
        self._checkpoint_io_lock = threading.Lock()
        self._checkpoint_runs = 0
        self._checkpoint_seconds = 0.0
        self._stats = {"appends": 0, "updates": 0, "bytes_written": 0}
        self._tag_index: Dict[str, set] = {}
        self._video_index: Dict[str, set] = {}

    # ------------------------------------------------------------------ open
    @classmethod
    def open(cls, root: str, create: bool = False, segment_size: int = DEFAULT_SEGMENT_SIZE,
             sync: bool = True) -> "Engine":
        eng = cls(root, segment_size=segment_size, sync=sync)
        manifest_path = os.path.join(eng.root, MANIFEST)
        if not os.path.exists(manifest_path):
            if not create:
                raise VDEFError(f"not a VDEF dataset: {eng.root}")
            os.makedirs(eng.root, exist_ok=True)
            eng._init_empty()
            eng._start_checkpoint_scheduler()
            return eng
        eng._load()
        eng._start_checkpoint_scheduler()
        return eng

    def _start_checkpoint_scheduler(self) -> None:
        self._checkpoint_stop = threading.Event()
        self._checkpoint_wakeup = threading.Event()
        self._checkpoint_thread = threading.Thread(
            target=self._checkpoint_worker, name="vdef-checkpoint", daemon=True
        )
        self._checkpoint_thread.start()

    def _checkpoint_worker(self) -> None:
        while not self._checkpoint_stop.is_set():
            self._checkpoint_wakeup.wait()
            self._checkpoint_wakeup.clear()
            if self._checkpoint_stop.is_set():
                break
            try:
                with self._lock:
                    due = self._checkpoint_due and not self._write_failed
                if due:
                    self.checkpoint()
            except Exception:
                # Keep the WAL authoritative and retry with bounded backoff.
                if not self._checkpoint_stop.wait(0.25):
                    with self._lock:
                        retry = self._checkpoint_due and not self._write_failed
                    if retry:
                        self._checkpoint_wakeup.set()

    def _init_empty(self) -> None:
        os.makedirs(self.root, exist_ok=True)
        self._version = 0
        self._catalog_version = 0
        self._write_catalog(0)
        self._write_manifest(0, catalog="catalog.000000.json")
        with open(self._wal_path, "wb") as wal:
            wal.flush()
            if self.sync:
                os.fsync(wal.fileno())
        if self.sync:
            _fsync_directory(self.root)

    def _load(self) -> None:
        with open(os.path.join(self.root, MANIFEST), "r", encoding="utf-8") as f:
            man = json.load(f)
        if not isinstance(man, dict) or man.get("format") != FORMAT_VERSION:
            raise VDEFError("unsupported or malformed manifest")
        version = man.get("version")
        segments = man.get("segments")
        catalog_name = man.get("catalog")
        if type(version) is not int or version < 0 or not isinstance(segments, list):
            raise VDEFError("invalid manifest version or segments")
        if not isinstance(catalog_name, str) or os.path.basename(catalog_name) != catalog_name:
            raise VDEFError("invalid catalog path")
        self._version = version
        self._segments = {}
        self._seg_sizes = {}
        for entry in segments:
            if not isinstance(entry, dict):
                raise VDEFError("invalid segment entry")
            sid, size, name = entry.get("id"), entry.get("size"), entry.get("file")
            if type(sid) is not int or sid < 1 or sid in self._segments:
                raise VDEFError("invalid segment id")
            if type(size) is not int or size < 0 or size > self.segment_size:
                raise VDEFError("segment exceeds configured limit")
            if not isinstance(name, str) or os.path.basename(name) != name:
                raise VDEFError("invalid segment path")
            self._segments[sid] = os.path.join(self.root, name)
            self._seg_sizes[sid] = size
        self._next_seg = max(self._segments, default=0) + 1

        cat_path = os.path.join(self.root, man["catalog"])
        if not os.path.exists(cat_path):
            raise VDEFError(f"catalog missing: {man['catalog']}")
        with open(cat_path, "r", encoding="utf-8") as f:
            cat = json.load(f)
        if not isinstance(cat, dict) or type(cat.get("version")) is not int or not isinstance(cat.get("clips"), dict):
            raise VDEFError("malformed catalog")
        self._catalog_version = cat["version"]
        self._clips = cat["clips"]
        if self._catalog_version > self._version:
            raise VDEFError("catalog version exceeds manifest version")
        for cid, rec in self._clips.items():
            self._validate_record(cid, rec)
        self._replay_wal()
        self._next_clip = max(self._next_clip, man.get("next_clip", 1))
        for cid in self._clips:
            self._reserve_clip_id(cid)
        for sid, path in self._segments.items():
            committed_size = self._seg_sizes[sid]
            actual_size = os.path.getsize(path)
            if actual_size < committed_size:
                raise CorruptChunkError(f"segment shorter than committed size: {path}")
            if actual_size > committed_size:
                with open(path, "r+b") as f:
                    f.truncate(committed_size)
                    if self.sync:
                        os.fsync(f.fileno())
        self._rebuild_indexes()

    def _replay_wal(self) -> None:
        try:
            with open(self._wal_path, "rb") as f:
                raw = f.read()
        except FileNotFoundError:
            raw = b""
        expected = self._catalog_version + 1
        if expected > self._version + 1:
            raise VDEFError("catalog version exceeds manifest version")
        keep = []
        for line in raw.splitlines():
            if not line.strip():
                continue
            try:
                entry = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                break
            envelope_version = 0
            if isinstance(entry, dict) and "record" in entry:
                op = entry.get("record")
                op_version = op.get("v") if isinstance(op, dict) else None
                checksum = entry.get("crc32")
                envelope_version = entry.get("format", 1)
                valid_envelope = (
                    set(entry) <= {"format", "record", "crc32"}
                    and type(envelope_version) is int
                    and envelope_version in WAL_SUPPORTED_ENVELOPE_VERSIONS
                    and type(checksum) is int
                    and isinstance(op, dict)
                )
                if not valid_envelope:
                    if type(op_version) is int and op_version <= self._version:
                        raise VDEFError("unsupported or malformed committed WAL envelope")
                    break
                actual = _crc(_dumps(op).encode("utf-8"))
                if actual != checksum:
                    if type(op_version) is int and op_version <= self._version:
                        raise VDEFError(f"WAL checksum mismatch at version {op_version}")
                    break
            else:
                op = entry  # Legacy format 0: raw operation object without an envelope.
            version = op.get("v") if isinstance(op, dict) else None
            if type(version) is not int or version <= 0:
                break
            if version > self._version:
                if envelope_version == WAL_ENVELOPE_VERSION and op.get("op") == "set_attrs":
                    if version != self._version + 1:
                        raise VDEFError(f"WAL version gap: expected {self._version + 1}, got {version}")
                    # V2 set_attrs is committed by its complete checksummed WAL
                    # record; the Manifest may remain at the previous version.
                    self._version = version
                else:
                    break
            if version <= self._catalog_version:
                continue
            if version != expected:
                raise VDEFError(f"WAL version gap: expected {expected}, got {version}")
            try:
                self._apply(op)
            except Exception as exc:
                raise VDEFError(f"invalid committed WAL operation at version {version}") from exc
            keep.append(line + b"\n")
            expected += 1
        if expected != self._version + 1:
            raise VDEFError(f"WAL missing committed version {expected}")
        retained = b"".join(keep)
        if retained != raw:
            tmp = self._wal_path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(retained)
                f.flush()
                os.fsync(f.fileno())
            _atomic_replace(tmp, self._wal_path)
        self._wal_lines = len(keep)

    # --------------------------------------------------------------- indexes
    def _rebuild_indexes(self) -> None:
        self._tag_index = {}
        self._video_index = {}
        for cid, rec in self._clips.items():
            self._index_add(cid, rec)

    def _index_add(self, cid: str, rec: dict) -> None:
        self._video_index.setdefault(rec["video"], set()).add(cid)
        for tag in _tags_of(rec):
            self._tag_index.setdefault(tag, set()).add(cid)

    def _index_remove(self, cid: str, rec: dict) -> None:
        video = rec["video"]
        videos = self._video_index[video]
        videos.discard(cid)
        if not videos:
            del self._video_index[video]
        self._remove_tags(cid, _tags_of(rec))

    def _remove_tags(self, cid: str, tags: Iterable[str]) -> None:
        for tag in tags:
            bucket = self._tag_index.get(tag)
            if bucket is not None:
                bucket.discard(cid)
                if not bucket:
                    self._tag_index.pop(tag, None)

    # ----------------------------------------------------------------- write
    @staticmethod
    def _validate_attrs(attrs: dict) -> None:
        def visit(value, depth):
            if depth > MAX_ATTR_DEPTH:
                raise ValueError("attribute nesting limit exceeded")
            if value is None or isinstance(value, (str, bool, int)):
                return
            if isinstance(value, float):
                if not (float("-inf") < value < float("inf")):
                    raise ValueError("attribute floats must be finite")
                return
            if isinstance(value, list):
                for item in value:
                    visit(item, depth + 1)
                return
            if isinstance(value, dict) and all(isinstance(k, str) for k in value):
                for item in value.values():
                    visit(item, depth + 1)
                return
            raise ValueError(f"unsupported attribute value: {type(value).__name__}")
        visit(attrs, 0)

    def _require_writable(self) -> None:
        if self._write_failed:
            raise VDEFError("write interrupted; reopen the dataset before writing again")

    def _reserve_clip_id(self, cid: str) -> None:
        suffix = cid[1:]
        if cid.startswith("c") and suffix.isascii() and suffix.isdecimal() and len(suffix) <= 20:
            self._next_clip = max(self._next_clip, int(suffix) + 1)

    def add_clip(self, video: str, t0: float, t1: float, tracks: Dict[str, bytes],
                 attrs: Optional[dict] = None, clip_id: Optional[str] = None) -> str:
        with self._write_lock:
            return self._add_clip(video, t0, t1, tracks, attrs, clip_id)

    def _add_clip(self, video: str, t0: float, t1: float, tracks: Dict[str, bytes],
                 attrs: Optional[dict] = None, clip_id: Optional[str] = None) -> str:
        if not tracks:
            raise ValueError("at least one track is required")
        if not isinstance(video, str) or not video:
            raise ValueError("video must be a non-empty string")
        if not (float("-inf") < float(t0) < float("inf") and float("-inf") < float(t1) < float("inf")) or t1 <= t0:
            raise ValueError("clip interval must be finite and satisfy t0 < t1")
        attrs = copy.deepcopy(attrs or {})
        if not isinstance(attrs, dict):
            raise ValueError("attrs must be a dictionary")
        self._validate_attrs(attrs)
        for name, payload in tracks.items():
            if name not in TRACK_IDS:
                raise ValueError(f"unknown track {name!r}")
            if not isinstance(payload, bytes):
                raise TypeError("track payloads must be bytes")
            if len(payload) > MAX_CHUNK_SIZE:
                raise ValueError(f"track payload exceeds {MAX_CHUNK_SIZE} bytes")
        with self._lock:
            self._require_writable()
            cid = clip_id or f"c{self._next_clip:08d}"
            if cid in self._clips:
                raise VDEFError(f"duplicate clip id {cid}")
            rec = {"id": cid, "video": video, "t0": float(t0), "t1": float(t1),
                   "tracks": {}, "attrs": dict(attrs or {}), "created": time.time()}
            for name, payload in tracks.items():
                if name not in TRACK_IDS:
                    raise ValueError(f"unknown track {name!r}")
                ext = self._append_payload(name, payload)
                rec["tracks"][name] = ext.to_dict()
            self._reserve_clip_id(cid)
            self._commit({"op": "add_clip", "clip": rec})
            self._index_add(cid, self._clips[cid])
            self._stats["appends"] += 1
            return cid

    def update_attrs(self, clip_id: str, attrs: dict) -> float:
        """毫秒级属性更新：只追加一条 WAL，不触碰任何载荷。"""
        if not isinstance(attrs, dict):
            raise ValueError("attrs must be a dictionary")
        attrs = copy.deepcopy(attrs)
        self._validate_attrs(attrs)
        with self._write_lock:
            with self._lock:
                self._require_writable()
                if clip_id not in self._clips:
                    raise ClipNotFound(clip_id)
                base_version = self._version
                old_tags = set(_tags_of(self._clips[clip_id]))
                op = {"op": "set_attrs", "id": clip_id, "attrs": attrs,
                      "v": base_version + 1}
                body = _dumps(op).encode("utf-8")
                line = _dumps({"format": WAL_ENVELOPE_VERSION, "record": op,
                               "crc32": _crc(body)}) + "\n"
            started = time.perf_counter()
            try:
                # The single-writer lock preserves WAL order while readers can
                # continue using the immutable currently published record.
                with open(self._wal_path, "a", encoding="utf-8") as stream:
                    stream.write(line)
                    stream.flush()
                    if self.sync:
                        os.fsync(stream.fileno())
            except OSError as exc:
                with self._lock:
                    self._write_failed = True
                raise CommitUncertainError(base_version + 1) from exc
            with self._lock:
                if self._version != base_version:
                    self._write_failed = True
                    raise VDEFError("single-writer version changed during WAL commit; reopen")
                self._version = base_version + 1
                self._wal_lines += 1
                self._apply(op)
                new_tags = set(_tags_of(self._clips[clip_id]))
                self._remove_tags(clip_id, old_tags - new_tags)
                for tag in new_tags - old_tags:
                    self._tag_index.setdefault(tag, set()).add(clip_id)
                self._stats["updates"] += 1
                if self._wal_lines >= CHECKPOINT_EVERY:
                    self._checkpoint_due = True
                    self._schedule_checkpoint()
            return (time.perf_counter() - started) * 1000.0

    def replace_track(self, clip_id: str, track: str, payload: bytes) -> float:
        with self._write_lock:
            return self._replace_track(clip_id, track, payload)

    def _replace_track(self, clip_id: str, track: str, payload: bytes) -> float:
        """内容替换：COW 追加新 extent，旧 extent 留给 GC。"""
        if track not in TRACK_IDS:
            raise ValueError(f"unknown track {track!r}")
        if not isinstance(payload, bytes):
            raise TypeError("track payloads must be bytes")
        if len(payload) > MAX_CHUNK_SIZE:
            raise ValueError(f"track payload exceeds {MAX_CHUNK_SIZE} bytes")
        with self._lock:
            if clip_id not in self._clips:
                raise ClipNotFound(clip_id)
            t = time.perf_counter()
            ext = self._append_payload(track, payload)
            self._commit({"op": "set_track", "id": clip_id, "track": track, "extent": ext.to_dict()})
            return (time.perf_counter() - t) * 1000.0

    def delete_clip(self, clip_id: str) -> None:
        with self._write_lock:
            self._delete_clip(clip_id)

    def _delete_clip(self, clip_id: str) -> None:
        with self._lock:
            rec = self._clips.get(clip_id)
            if rec is None:
                raise ClipNotFound(clip_id)
            self._commit({"op": "del_clip", "id": clip_id})
            self._index_remove(clip_id, rec)

    def _append_payload(self, track: str, payload: bytes) -> Extent:
        self._require_writable()
        need = CHUNK_HEADER_SIZE + len(payload)
        if need > self.segment_size:
            raise ValueError("chunk including header exceeds configured segment size")
        seg_id = self._current_segment(need)
        path = self._segments[seg_id]
        off = self._seg_sizes.get(seg_id, 0)
        crc = _crc(payload)
        header = CHUNK_HEADER.pack(crc, len(payload), TRACK_IDS[track], 0, 0)
        try:
            with open(path, "ab") as f:
                f.write(header)
                f.write(payload)
                f.flush()
                if self.sync:
                    os.fsync(f.fileno())
        except OSError:
            self._write_failed = True
            raise
        self._seg_sizes[seg_id] = off + CHUNK_HEADER_SIZE + len(payload)
        self._stats["bytes_written"] += CHUNK_HEADER_SIZE + len(payload)
        return Extent(seg_id, off + CHUNK_HEADER_SIZE, len(payload), crc)

    def _current_segment(self, need: int = 0) -> int:
        seg_id = self._next_seg - 1
        if (
            seg_id < 1
            or seg_id not in self._segments
            or self._seg_sizes.get(seg_id, 0) + need > self.segment_size
        ):
            seg_id = self._new_segment()
        return seg_id

    def _new_segment(self) -> int:
        seg_id = self._next_seg
        self._next_seg += 1
        fname = f"seg-{seg_id:06d}.vdchunk"
        path = os.path.join(self.root, fname)
        with open(path, "wb") as segment:
            segment.flush()
            if self.sync:
                os.fsync(segment.fileno())
        if self.sync:
            _fsync_directory(self.root)
        self._segments[seg_id] = path
        self._seg_sizes[seg_id] = 0
        return seg_id

    # ---------------------------------------------------------------- commit
    def _commit(self, op: dict, wal_only: bool = False) -> None:
        self._require_writable()
        new_version = self._version + 1
        op = dict(op)
        op["v"] = new_version
        body = _dumps(op).encode("utf-8")
        line = _dumps({"format": WAL_ENVELOPE_VERSION, "record": op, "crc32": _crc(body)}) + "\n"
        try:
            with open(self._wal_path, "a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
                if self.sync:
                    os.fsync(f.fileno())
            if not wal_only:
                self._write_manifest(new_version)
        except CommitUncertainError:
            self._version = new_version
            self._wal_lines += 1
            self._apply(op)
            self._rebuild_indexes()
            self._write_failed = True
            raise
        except OSError as exc:
            # WAL append/fsync failures have the same recovery contract for
            # WAL-only and Manifest-backed operations: reopen before retrying.
            self._write_failed = True
            raise CommitUncertainError(new_version) from exc
        self._version = new_version
        self._wal_lines += 1
        self._apply(op)
        if self._wal_lines >= CHECKPOINT_EVERY:
            self._checkpoint_due = True
            self._schedule_checkpoint()

    def _schedule_checkpoint(self) -> None:
        """Wake the single background checkpoint worker without doing I/O here."""
        wakeup = getattr(self, "_checkpoint_wakeup", None)
        if wakeup is not None:
            wakeup.set()

    def _write_manifest(self, version: int, catalog: Optional[str] = None) -> None:
        if catalog is None:
            catalog = self._manifest_catalog_name()
        man = {
            "format": FORMAT_VERSION,
            "version": version,
            "next_clip": self._next_clip,
            "catalog": catalog,
            "segments": [
                {"id": sid, "file": os.path.basename(p), "size": self._seg_sizes.get(sid, 0)}
                for sid, p in sorted(self._segments.items())
            ],
            "updated": time.time(),
        }
        tmp = os.path.join(self.root, MANIFEST + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(_dumps(man))
            f.flush()
            if self.sync:
                os.fsync(f.fileno())
        destination = os.path.join(self.root, MANIFEST)
        try:
            _atomic_replace(tmp, destination, sync=self.sync)
        except OSError as exc:
            try:
                with open(destination, "r", encoding="utf-8") as f:
                    visible = json.load(f)
            except (OSError, ValueError):
                raise
            if visible == man:
                raise CommitUncertainError(version) from exc
            raise

    def _manifest_catalog_name(self) -> str:
        return f"catalog.{self._catalog_version:06d}.json"

    def _write_catalog(self, version: int, clips: Optional[Dict[str, dict]] = None) -> None:
        name = f"catalog.{version:06d}.json"
        tmp = os.path.join(self.root, name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(_dumps({"version": version, "clips": self._clips if clips is None else clips}))
            f.flush()
            if self.sync:
                os.fsync(f.fileno())
        _atomic_replace(tmp, os.path.join(self.root, name), sync=self.sync)

    def _validate_record(self, cid: str, rec: dict) -> None:
        try:
            if not isinstance(cid, str) or not isinstance(rec, dict) or rec.get("id") != cid:
                raise ValueError("clip id mismatch")
            if not isinstance(rec.get("video"), str) or not rec["video"]:
                raise ValueError("invalid video id")
            t0, t1 = rec["t0"], rec["t1"]
            if not isinstance(t0, (int, float)) or not isinstance(t1, (int, float)) or not (float("-inf") < t0 < t1 < float("inf")):
                raise ValueError("invalid clip interval")
            attrs, tracks = rec["attrs"], rec["tracks"]
            if not isinstance(attrs, dict) or not isinstance(tracks, dict) or not tracks:
                raise ValueError("invalid attrs or tracks")
            self._validate_attrs(attrs)
            for name, raw in tracks.items():
                if name not in TRACK_IDS or not isinstance(raw, dict):
                    raise ValueError("unknown track or malformed extent")
                ext = Extent.from_dict(raw)
                if type(ext.seg) is not int or ext.seg not in self._segments:
                    raise ValueError("unknown segment")
                if type(ext.off) is not int or type(ext.length) is not int or type(ext.crc) is not int:
                    raise ValueError("extent fields must be integers")
                if ext.off < CHUNK_HEADER_SIZE or ext.length < 0 or ext.length > MAX_CHUNK_SIZE or ext.off + ext.length > self._seg_sizes[ext.seg]:
                    raise ValueError("extent outside committed segment")
        except (KeyError, TypeError, OverflowError) as exc:
            raise VDEFError(f"malformed clip record {cid!r}") from exc
        except ValueError as exc:
            raise VDEFError(f"malformed clip record {cid!r}: {exc}") from exc

    def _validate_operation(self, op: dict) -> None:
        if not isinstance(op, dict):
            raise VDEFError("WAL operation must be an object")
        kind = op.get("op")
        fields = {
            "add_clip": {"op", "v", "clip"},
            "set_attrs": {"op", "v", "id", "attrs"},
            "set_track": {"op", "v", "id", "track", "extent"},
            "del_clip": {"op", "v", "id"},
        }.get(kind)
        if fields is None or set(op) != fields:
            raise VDEFError("unknown or malformed WAL operation")
        if type(op["v"]) is not int or op["v"] <= 0:
            raise VDEFError("invalid WAL operation version")
        if kind == "add_clip":
            rec = op["clip"]
            if not isinstance(rec, dict):
                raise VDEFError("malformed add_clip record")
            cid = rec.get("id")
            if not isinstance(cid, str) or cid in self._clips:
                raise VDEFError("duplicate or invalid add_clip id")
            self._validate_record(cid, rec)
            return
        cid = op["id"]
        if not isinstance(cid, str) or cid not in self._clips:
            raise VDEFError("WAL operation references missing Clip")
        if kind == "set_attrs":
            if not isinstance(op["attrs"], dict):
                raise VDEFError("malformed set_attrs payload")
            self._validate_attrs(op["attrs"])
        elif kind == "set_track":
            track, raw = op["track"], op["extent"]
            if track not in TRACK_IDS or not isinstance(raw, dict):
                raise VDEFError("malformed set_track payload")
            updated = dict(self._clips[cid])
            updated["tracks"] = dict(updated["tracks"])
            updated["tracks"][track] = raw
            self._validate_record(cid, updated)

    def _apply(self, op: dict) -> None:
        self._validate_operation(op)
        kind = op["op"]
        if kind == "add_clip":
            rec = op["clip"]
            self._clips[rec["id"]] = rec
        elif kind == "set_attrs":
            current = self._clips[op["id"]]
            updated = copy.deepcopy(current)
            updated["attrs"].update(copy.deepcopy(op["attrs"]))
            self._clips[op["id"]] = updated
        elif kind == "set_track":
            current = self._clips[op["id"]]
            updated = dict(current)
            updated["tracks"] = dict(current["tracks"])
            updated["tracks"][op["track"]] = dict(op["extent"])
            self._clips[op["id"]] = updated
        elif kind == "del_clip":
            self._clips.pop(op["id"])

    # ------------------------------------------------------------------ read
    def _release_reader_pin(self, segment_ids: Iterable[int]) -> None:
        with self._lock:
            for sid in segment_ids:
                remaining = self._reader_pins.get(sid, 0) - 1
                if remaining > 0:
                    self._reader_pins[sid] = remaining
                    continue
                self._reader_pins.pop(sid, None)
                retired = self._retired_segments.pop(sid, None)
                if retired is not None:
                    try:
                        os.remove(retired)
                        if self.sync:
                            _fsync_directory(self.root)
                    except OSError:
                        # A leftover unreferenced Segment is safe for later cleanup.
                        pass

    def get_clip(self, clip_id: str, tracks: Optional[Iterable[str]] = None) -> Dict[str, bytes]:
        with self._lock:
            rec = self._clips.get(clip_id)
            if rec is None:
                raise ClipNotFound(clip_id)
            wanted = list(tracks) if tracks is not None else list(rec["tracks"])
            segment_ids = {rec["tracks"][name]["seg"] for name in wanted if name in rec["tracks"]}
            segments = {sid: self._segments[sid] for sid in segment_ids}
            sizes = {sid: self._seg_sizes[sid] for sid in segment_ids}
            for sid in segment_ids:
                self._reader_pins[sid] = self._reader_pins.get(sid, 0) + 1
        try:
            return _read_tracks(rec, wanted, segments, sizes)
        finally:
            self._release_reader_pin(segment_ids)

    def attrs(self, clip_id: str) -> dict:
        with self._lock:
            if clip_id not in self._clips:
                raise ClipNotFound(clip_id)
            return copy.deepcopy(self._clips[clip_id]["attrs"])

    def query(self, tag: Optional[str] = None, video: Optional[str] = None,
              t0: Optional[float] = None, t1: Optional[float] = None,
              limit: Optional[int] = None) -> List[str]:
        with self._lock:
            if tag is not None:
                candidates = set(self._tag_index.get(tag, set()))
                if video is not None:
                    candidates &= set(self._video_index.get(video, []))
            elif video is not None:
                candidates = set(self._video_index.get(video, []))
            else:
                candidates = set(self._clips)
            hits = []
            for cid in candidates:
                rec = self._clips[cid]
                if t0 is not None and rec["t1"] <= t0:
                    continue
                if t1 is not None and rec["t0"] >= t1:
                    continue
                hits.append(cid)
            hits.sort(key=lambda c: (self._clips[c]["video"], self._clips[c]["t0"], c))
        return hits if limit is None else hits[:limit]

    def snapshot(self) -> Snapshot:
        with self._lock:
            segment_ids = set(self._segments)
            for sid in segment_ids:
                self._reader_pins[sid] = self._reader_pins.get(sid, 0) + 1
            snapshot = Snapshot(
                self._clips, self._segments, self._seg_sizes, self._version,
                release_pins=self._release_reader_pin,
            )
            self._snapshots.add(snapshot)
            return snapshot

    # ------------------------------------------------------------ maintenance
    def checkpoint(self) -> bool:
        with self._checkpoint_io_lock:
            with self._write_lock:
                return self._checkpoint_impl()

    def _checkpoint_impl(self) -> bool:
        """Merge WAL into a Catalog; serialize outside the global lock.

        Returns False when a concurrent writer advanced the version while the
        Catalog was being written. The WAL remains authoritative and retryable.
        """
        started = time.perf_counter()
        with self._lock:
            self._require_writable()
            version = self._version
            clips = dict(self._clips)
            old_catalog = self._manifest_catalog_name()
            new_name = f"catalog.{version:06d}.json"
        self._write_catalog(version, clips=clips)
        with self._lock:
            if self._version != version:
                try:
                    os.remove(os.path.join(self.root, new_name))
                except OSError:
                    pass
                self._checkpoint_due = True
                return False
            self._write_manifest(version, catalog=new_name)
            self._catalog_version = version
            if old_catalog != new_name:
                try:
                    os.remove(os.path.join(self.root, old_catalog))
                except OSError:
                    pass
            try:
                with open(self._wal_path, "wb") as wal:
                    wal.flush()
                    if self.sync:
                        os.fsync(wal.fileno())
                if self.sync:
                    _fsync_directory(self.root)
            except OSError:
                return True  # Catalog already covers these WAL entries.
            self._wal_lines = 0
            self._checkpoint_due = False
            self._checkpoint_runs += 1
            self._checkpoint_seconds += time.perf_counter() - started
            return True

    def compact(self, max_segments: Optional[int] = None,
                max_input_bytes: Optional[int] = None) -> dict:
        """Rewrite a bounded set of Segments while reads and writes continue.

        Source files are pinned through publication. Active Snapshots keep their
        own pins, so old files are retired and removed only after the last
        Snapshot/reader releases them.
        """
        if max_segments is not None and max_segments < 1:
            raise ValueError("max_segments must be positive")
        if max_input_bytes is not None and max_input_bytes < 1:
            raise ValueError("max_input_bytes must be positive")

        with self._lock:
            self._require_writable()
            base_version = self._version
            base_tracks = {
                cid: copy.deepcopy(rec["tracks"]) for cid, rec in self._clips.items()
            }
            source_segments = dict(self._segments)
            source_sizes = dict(self._seg_sizes)

            live_by_segment = {sid: 0 for sid in source_segments}
            for tracks in base_tracks.values():
                for raw in tracks.values():
                    live_by_segment[raw["seg"]] += raw["len"] + CHUNK_HEADER_SIZE
            candidates = sorted(
                source_segments,
                key=lambda sid: (
                    source_sizes[sid] - live_by_segment.get(sid, 0),
                    source_sizes[sid],
                    -sid,
                ),
                reverse=True,
            )
            selected = []
            selected_bytes = 0
            for sid in candidates:
                if max_segments is not None and len(selected) >= max_segments:
                    break
                size = source_sizes[sid]
                if selected and max_input_bytes is not None and selected_bytes + size > max_input_bytes:
                    break
                selected.append(sid)
                selected_bytes += size
                if max_input_bytes is not None and selected_bytes >= max_input_bytes:
                    break
            selected_ids = set(selected)
            if not selected_ids:
                return {
                    "before": self.stats(), "after": self.stats(),
                    "reclaimed_bytes": 0, "base_version": base_version,
                    "published_version": self._version, "compacted_segments": 0,
                    "input_bytes": 0,
                }

            # Only selected source IDs may be retired by this pass. Segments
            # created by concurrent writers are never part of this deletion set.
            for sid in selected_ids:
                self._reader_pins[sid] = self._reader_pins.get(sid, 0) + 1
            selected_extent_count = sum(
                1 for tracks in base_tracks.values() for raw in tracks.values()
                if raw["seg"] in selected_ids
            )
            first_id = self._next_seg
            self._next_seg += max(1, selected_extent_count)
            before = self.stats()

        staged_extents = {}
        output_segments: Dict[int, str] = {}
        output_sizes: Dict[int, int] = {}
        handles = {}
        cursor = {"id": first_id, "size": 0}
        pins_released = False
        manifest_uncertain = False
        published = False

        def release_source_pins() -> None:
            nonlocal pins_released
            if not pins_released:
                pins_released = True
                self._release_reader_pin(selected_ids)

        def cleanup_staged() -> None:
            for stream in list(handles.values()):
                try:
                    stream.close()
                except OSError:
                    pass
            for path in output_segments.values():
                try:
                    os.remove(path)
                except OSError:
                    pass
            release_source_pins()

        def ensure(need: int) -> int:
            sid = cursor["id"]
            if sid not in output_segments:
                path = os.path.join(self.root, f"seg-{sid:06d}.vdchunk")
                output_segments[sid] = path
                handles[sid] = open(path, "xb")
                output_sizes[sid] = 0
            if cursor["size"] + need > self.segment_size and cursor["size"] > 0:
                cursor["id"] += 1
                cursor["size"] = 0
                sid = cursor["id"]
                if sid not in output_segments:
                    path = os.path.join(self.root, f"seg-{sid:06d}.vdchunk")
                    output_segments[sid] = path
                    handles[sid] = open(path, "xb")
                    output_sizes[sid] = 0
            return sid

        try:
            for cid, tracks in base_tracks.items():
                for name, raw in tracks.items():
                    if raw["seg"] not in selected_ids:
                        continue
                    ext = Extent.from_dict(raw)
                    payload = _read_extent(
                        source_segments[ext.seg], ext, TRACK_IDS[name],
                        source_sizes[ext.seg],
                    )
                    sid = ensure(CHUNK_HEADER_SIZE + len(payload))
                    offset = cursor["size"]
                    crc = _crc(payload)
                    handles[sid].write(
                        CHUNK_HEADER.pack(crc, len(payload), TRACK_IDS[name], 0, 0)
                    )
                    handles[sid].write(payload)
                    cursor["size"] = offset + CHUNK_HEADER_SIZE + len(payload)
                    output_sizes[sid] = cursor["size"]
                    staged_extents[(cid, name)] = Extent(
                        sid, offset + CHUNK_HEADER_SIZE, len(payload), crc
                    ).to_dict()
            for stream in handles.values():
                stream.flush()
                if self.sync:
                    os.fsync(stream.fileno())
            for stream in handles.values():
                stream.close()
            handles.clear()
            if output_segments and self.sync:
                _fsync_directory(self.root)
        except BaseException:
            cleanup_staged()
            raise

        with self._checkpoint_io_lock:
            with self._write_lock:
                with self._lock:
                    try:
                        self._require_writable()
                        merged_clips = {}
                        referenced_ids = set()
                        for cid, current in self._clips.items():
                            merged = copy.deepcopy(current)
                            tracks = {}
                            baseline = base_tracks.get(cid, {})
                            for name, current_raw in current["tracks"].items():
                                staged = staged_extents.get((cid, name))
                                if staged is not None and current_raw == baseline.get(name):
                                    tracks[name] = staged
                                else:
                                    tracks[name] = copy.deepcopy(current_raw)
                                    referenced_ids.add(current_raw["seg"])
                            merged["tracks"] = tracks
                            merged_clips[cid] = merged

                        # Preserve every current Segment that is outside this pass,
                        # including a new append target with no currently referenced
                        # extent. This closes the post-publication new-Segment deletion
                        # race.
                        merged_segments = {
                            sid: path for sid, path in self._segments.items()
                            if sid not in selected_ids
                        }
                        merged_sizes = {
                            sid: size for sid, size in self._seg_sizes.items()
                            if sid not in selected_ids
                        }
                        merged_segments.update(output_segments)
                        merged_sizes.update(output_sizes)
                        for sid in referenced_ids:
                            if sid not in merged_segments:
                                path = self._segments.get(sid)
                                if path is None:
                                    raise VDEFError(
                                        f"concurrent Track references missing Segment {sid}"
                                    )
                                merged_segments[sid] = path
                                merged_sizes[sid] = self._seg_sizes[sid]

                        old_clips, old_segments, old_sizes = self._clips, self._segments, self._seg_sizes
                        old_version = self._version
                        self._clips, self._segments, self._seg_sizes = (
                            merged_clips, merged_segments, merged_sizes
                        )
                        self._version += 1
                        try:
                            self._checkpoint_impl()
                        except CommitUncertainError:
                            manifest_uncertain = True
                            self._write_failed = True
                            raise
                        except OSError:
                            self._clips, self._segments, self._seg_sizes = (
                                old_clips, old_segments, old_sizes
                            )
                            self._version = old_version
                            cleanup_staged()
                            raise

                        # The new Manifest now references staged Segments. From
                        # this point onward, exception cleanup must never unlink them.
                        published = True

                        self._next_seg = max(
                            self._next_seg, max(output_segments, default=0) + 1
                        )
                        removed = False
                        for sid in selected_ids:
                            path = source_segments[sid]
                            if sid in merged_segments:
                                continue
                            if self._reader_pins.get(sid, 0):
                                self._retired_segments[sid] = path
                            else:
                                try:
                                    os.remove(path)
                                    removed = True
                                except OSError:
                                    pass
                        if removed and self.sync:
                            _fsync_directory(self.root)
                        after = self.stats()
                        result = {
                            "before": before,
                            "after": after,
                            "reclaimed_bytes": before["allocated_bytes"] - after["allocated_bytes"],
                            "base_version": base_version,
                            "published_version": self._version,
                            "compacted_segments": len(selected_ids),
                            "input_bytes": selected_bytes,
                        }
                        release_source_pins()
                        return result
                    except BaseException:
                        if manifest_uncertain:
                            release_source_pins()
                        elif not published:
                            cleanup_staged()
                        raise

    def stats(self) -> dict:
        with self._lock:
            live = 0
            for rec in self._clips.values():
                for ext in rec["tracks"].values():
                    live += ext["len"] + CHUNK_HEADER_SIZE
            allocated = sum(self._seg_sizes.values())
            videos = len({r["video"] for r in self._clips.values()})
            return {
                "version": self._version,
                "clips": len(self._clips),
                "videos": videos,
                "live_bytes": live,
                "allocated_bytes": allocated,
                "dead_bytes": max(0, allocated - live),
                "wal_bytes": os.path.getsize(self._wal_path) if os.path.exists(self._wal_path) else 0,
                "segments": len(self._segments),
                "tag_keys": len(self._tag_index),
                "appends": self._stats["appends"],
                "updates": self._stats["updates"],
                "bytes_written": self._stats["bytes_written"],
                "lock_wait_ms": round(self._lock.wait_seconds * 1000.0, 4),
                "lock_acquisitions": self._lock.acquisitions,
                "checkpoint_runs": self._checkpoint_runs,
                "checkpoint_ms_total": round(self._checkpoint_seconds * 1000.0, 4),
                "checkpoint_due": self._checkpoint_due,
            }

    def close(self) -> None:
        stop = getattr(self, "_checkpoint_stop", None)
        wakeup = getattr(self, "_checkpoint_wakeup", None)
        if stop is not None:
            stop.set()
        if wakeup is not None:
            wakeup.set()
        thread = self._checkpoint_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join()
        try:
            self.checkpoint()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False
