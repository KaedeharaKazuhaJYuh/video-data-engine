"""Synthetic scale and read/write-mix evaluation for VDEF and SQLite.

Run from prototype/: python bench/scale_eval.py --clips 1000 10000 100000
The 100K case may take a long time because the reference VDEF engine commits
each mutation independently. Use --quick for a small smoke run.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sqlite3
import tarfile
import tempfile
import time
import tracemalloc
import io
from pathlib import Path

from vde.engine import Engine


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    position = (len(ordered) - 1) * p / 100
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def summary(values: list[float]) -> dict[str, float]:
    return {f"p{p}": round(percentile(values, p), 4) for p in (50, 95, 99)}


def run_case(count: int, read_percent: int, seed: int, snapshot_count: int) -> dict:
    rng = random.Random(seed)
    with tempfile.TemporaryDirectory(prefix="vdef-scale-") as tmp:
        vdef_root = Path(tmp) / "vdef"
        sqlite_path = Path(tmp) / "baseline.sqlite"
        engine = Engine.open(str(vdef_root), create=True, sync=True)
        db = sqlite3.connect(sqlite_path)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE clips (id TEXT PRIMARY KEY, video TEXT, t0 REAL, payload BLOB, label TEXT, reviewed INTEGER NOT NULL DEFAULT 0)")
        tar_path = Path(tmp) / "webdataset.tar"

        payload = b"v" * 1024
        start = time.perf_counter()
        for i in range(count):
            cid = f"c{i:08d}"
            video = f"v{i // 100:06d}"
            engine.add_clip(video, float(i % 100), float(i % 100) + 1, {"video": payload}, {"label": f"l{i % 8}"}, cid)
            db.execute("INSERT INTO clips (id, video, t0, payload, label) VALUES (?, ?, ?, ?, ?)",
                       (cid, video, float(i % 100), payload, f"l{i % 8}"))
        db.commit()
        ingest_seconds = time.perf_counter() - start
        ids = [f"c{i:08d}" for i in range(count)]
        tar_members = {}
        with tarfile.open(tar_path, "w") as archive:
            for cid in ids:
                info = tarfile.TarInfo(f"{cid}.video")
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))
                tar_members[cid] = info.name

        operation_count = min(max(100, count), 5000)
        read_count = round(operation_count * read_percent / 100)
        update_count = operation_count - read_count
        choices = [rng.choice(ids) for _ in range(operation_count)]
        vdef_reads, sqlite_reads, tar_reads, vdef_updates, sqlite_updates, cow_replaces = [], [], [], [], [], []
        tar_archive = tarfile.open(tar_path, "r:")
        for cid in choices[:read_count]:
            start = time.perf_counter()
            engine.get_clip(cid, ["video"])
            vdef_reads.append((time.perf_counter() - start) * 1000)
            start = time.perf_counter()
            db.execute("SELECT payload FROM clips WHERE id=?", (cid,)).fetchone()
            sqlite_reads.append((time.perf_counter() - start) * 1000)
            start = time.perf_counter()
            member = tar_archive.extractfile(tar_members[cid])
            if member is None or len(member.read()) != len(payload):
                raise IOError(f"missing WebDataset tar member {cid}")
            tar_reads.append((time.perf_counter() - start) * 1000)
        tar_archive.close()
        for i, cid in enumerate(choices[read_count:]):
            attrs = {"reviewed": bool(i % 2)}
            start = time.perf_counter()
            engine.update_attrs(cid, attrs)
            vdef_updates.append((time.perf_counter() - start) * 1000)
            start = time.perf_counter()
            db.execute("UPDATE clips SET reviewed=? WHERE id=?", (i % 2, cid))
            db.commit()
            sqlite_updates.append((time.perf_counter() - start) * 1000)

        tracemalloc.start()
        snapshot_start = time.perf_counter()
        snapshots = [engine.snapshot() for _ in range(snapshot_count)]
        snapshot_create_ms = (time.perf_counter() - snapshot_start) * 1000
        snapshot_alloc_current, snapshot_alloc_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        snapshot_clip_count = sum(len(snapshot.clip_ids()) for snapshot in snapshots)
        snapshot_metadata_bytes = sum(
            len(json.dumps(snapshot._clips, separators=(",", ":"))) for snapshot in snapshots
        )
        replace_count = min(count, max(10, count // 100))
        replacement = b"r" * len(payload)
        for i in range(replace_count):
            start = time.perf_counter()
            engine.replace_track(ids[i], "video", replacement)
            cow_replaces.append((time.perf_counter() - start) * 1000)
        dead_bytes_before_compaction = engine.stats()["dead_bytes"]
        del snapshots
        compact_start = time.perf_counter()
        compact_result = engine.compact()
        compact_ms = (time.perf_counter() - compact_start) * 1000
        db.close()
        engine.close()
        return {
            "clips": count,
            "read_percent": read_percent,
            "ingest_seconds": round(ingest_seconds, 3),
            "vdef_read_ms": summary(vdef_reads),
            "sqlite_read_ms": summary(sqlite_reads),
            "webdataset_tar_read_ms": summary(tar_reads),
            "vdef_update_ms": summary(vdef_updates),
            "sqlite_update_ms": summary(sqlite_updates),
            "cow_replace_ms": summary(cow_replaces),
            "snapshot_count": snapshot_count,
            "snapshot_clip_count_total": snapshot_clip_count,
            "snapshot_metadata_bytes_json_proxy_total": snapshot_metadata_bytes,\n            "snapshot_allocated_bytes_current": snapshot_alloc_current,\n            "snapshot_allocated_bytes_peak": snapshot_alloc_peak,
            "snapshot_create_ms": round(snapshot_create_ms, 3),
            "compaction_ms": round(compact_ms, 3),
            "dead_bytes_before_compaction": dead_bytes_before_compaction,
            "reclaimed_bytes": compact_result["reclaimed_bytes"],
            "sqlite_sync": "FULL",
            "vdef_sync": True,
        }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--clips", nargs="+", type=int, default=[1000, 10000, 100000])
    parser.add_argument("--read-ratios", nargs="+", type=int, default=[90, 50, 10])
    parser.add_argument("--snapshot-counts", nargs="+", type=int, default=[1, 2])
    parser.add_argument("--seed", type=int, default=19)
    parser.add_argument("--out", default="bench/scale_results.json")
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    if args.quick:
        args.clips = [100]
        args.read_ratios = [90, 50, 10]
        args.snapshot_counts = [1, 2]
    results = [run_case(n, ratio, args.seed, snapshots)
               for n in args.clips for ratio in args.read_ratios
               for snapshots in args.snapshot_counts]
    output = {"results": results, "note": "Synthetic payload benchmark. VDEF fsyncs payloads, WAL and Manifest. SQLite uses WAL with synchronous=FULL and commits each update. The WebDataset-style tar baseline keeps a member index and reads from an uncompressed tar shard. Host, filesystem and cache state affect results. Not production training evidence."}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
