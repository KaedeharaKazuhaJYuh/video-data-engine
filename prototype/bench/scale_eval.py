"""Synthetic scale and interleaved read/write evaluation for VDEF and baselines.

Run from prototype/: python -m bench.scale_eval --clips 1000 10000 100000
Use --quick for a CI smoke test. --snapshot-only isolates snapshot scaling.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import platform
import random
import sqlite3
import tarfile
import tempfile
import time
import tracemalloc
from pathlib import Path

import vde.engine as engine_module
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


def run_snapshot_scale(counts: list[int], snapshot_counts: list[int], seed: int, repeats: int) -> dict:
    results = []
    for count in counts:
        with tempfile.TemporaryDirectory(prefix="vdef-snapshot-scale-") as tmp:
            engine = Engine.open(str(Path(tmp) / "vdef"), create=True, sync=False)
            old_checkpoint_every = engine_module.CHECKPOINT_EVERY
            engine_module.CHECKPOINT_EVERY = count + 1
            try:
                payload = b"x" * 32
                for i in range(count):
                    cid = f"c{i:08d}"
                    engine.add_clip(f"v{i // 100:06d}", float(i % 100), float(i % 100) + 1,
                                    {"video": payload}, {"label": f"l{i % 8}"}, cid)
                for snapshot_count in snapshot_counts:
                    times, current_bytes, peak_bytes = [], [], []
                    for _ in range(repeats):
                        tracemalloc.start()
                        tracemalloc.reset_peak()
                        start = time.perf_counter()
                        snapshots = [engine.snapshot() for _ in range(snapshot_count)]
                        times.append((time.perf_counter() - start) * 1000)
                        current, peak = tracemalloc.get_traced_memory()
                        current_bytes.append(current)
                        peak_bytes.append(peak)
                        tracemalloc.stop()
                        del snapshots
                    results.append({
                        "clips": count,
                        "snapshot_count": snapshot_count,
                        "repeats": repeats,
                        "snapshot_create_ms": summary(times),
                        "snapshot_allocated_bytes_current_p50": int(percentile(current_bytes, 50)),
                        "snapshot_allocated_bytes_peak_p50": int(percentile(peak_bytes, 50)),
                        "snapshot_clip_refs_total": count * snapshot_count,
                    })
            finally:
                engine_module.CHECKPOINT_EVERY = old_checkpoint_every
                engine.close()
    return {
        "mode": "snapshot-only",
        "seed": seed,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "sync": False,
        "note": "Snapshot timing/allocation reports five repeated runs by default. tracemalloc is Python allocation, not process RSS. Dataset creation is outside the timed region; sync=False reduces fixture ingest cost. Compare only equivalent hosts.",
        "results": results,
    }

def run_case(count: int, read_percent: int, seed: int, snapshot_count: int) -> dict:
    if not 0 <= read_percent <= 100:
        raise ValueError("read ratio must be in [0, 100]")
    rng = random.Random(seed)
    with tempfile.TemporaryDirectory(prefix="vdef-scale-") as tmp:
        vdef_root = Path(tmp) / "vdef"
        sqlite_path = Path(tmp) / "baseline.sqlite"
        engine = Engine.open(str(vdef_root), create=True, sync=False)
        db = sqlite3.connect(sqlite_path)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE clips (id TEXT PRIMARY KEY, video TEXT, t0 REAL, payload BLOB, label TEXT, reviewed INTEGER NOT NULL DEFAULT 0)")
        tar_path = Path(tmp) / "indexed-tar.tar"
        payload = b"v" * 1024
        old_checkpoint_every = engine_module.CHECKPOINT_EVERY
        engine_module.CHECKPOINT_EVERY = count + 1
        start = time.perf_counter()
        for i in range(count):
            cid = f"c{i:08d}"
            video = f"v{i // 100:06d}"
            t0 = float(i % 100)
            engine.add_clip(video, t0, t0 + 1, {"video": payload}, {"label": f"l{i % 8}"}, cid)
            db.execute("INSERT INTO clips (id, video, t0, payload, label) VALUES (?, ?, ?, ?, ?)",
                       (cid, video, t0, payload, f"l{i % 8}"))
        db.commit()
        engine_module.CHECKPOINT_EVERY = old_checkpoint_every
        ingest_seconds = time.perf_counter() - start
        # Build the large fixture without per-record fsync, then establish a
        # durable baseline before timing. Timed updates remain sync=True.
        engine.sync = True
        engine.checkpoint()
        ids = [f"c{i:08d}" for i in range(count)]

        with tarfile.open(tar_path, "w") as archive:
            for cid in ids:
                info = tarfile.TarInfo(f"{cid}.video")
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))
        with tarfile.open(tar_path, "r:") as archive:
            tar_index = {member.name: (member.offset_data, member.size)
                         for member in archive.getmembers() if member.isfile()}

        operation_count = min(max(100, count), 5000)
        read_count = round(operation_count * read_percent / 100)
        update_count = operation_count - read_count
        operations = ["read"] * read_count + ["update"] * update_count
        rng.shuffle(operations)
        vdef_reads, sqlite_reads, tar_reads = [], [], []
        vdef_updates, sqlite_updates = [], []
        with open(tar_path, "rb") as tar_file:
            for i, operation in enumerate(operations):
                cid = rng.choice(ids)
                if operation == "read":
                    start = time.perf_counter()
                    engine.get_clip(cid, ["video"])
                    vdef_reads.append((time.perf_counter() - start) * 1000)
                    start = time.perf_counter()
                    db.execute("SELECT payload FROM clips WHERE id=?", (cid,)).fetchone()
                    sqlite_reads.append((time.perf_counter() - start) * 1000)
                    offset, size = tar_index[f"{cid}.video"]
                    start = time.perf_counter()
                    tar_file.seek(offset)
                    data = tar_file.read(size)
                    if len(data) != len(payload):
                        raise IOError(f"short indexed tar read for {cid}")
                    tar_reads.append((time.perf_counter() - start) * 1000)
                else:
                    reviewed = i % 2
                    start = time.perf_counter()
                    engine.update_attrs(cid, {"reviewed": bool(reviewed)})
                    vdef_updates.append((time.perf_counter() - start) * 1000)
                    start = time.perf_counter()
                    db.execute("UPDATE clips SET reviewed=? WHERE id=?", (reviewed, cid))
                    db.commit()
                    sqlite_updates.append((time.perf_counter() - start) * 1000)

        tracemalloc.start()
        tracemalloc.reset_peak()
        snapshot_start = time.perf_counter()
        snapshots = [engine.snapshot() for _ in range(snapshot_count)]
        snapshot_create_ms = (time.perf_counter() - snapshot_start) * 1000
        snapshot_alloc_current, snapshot_alloc_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        snapshot_clip_count = sum(len(snapshot.clip_ids()) for snapshot in snapshots)
        snapshot_metadata_bytes = sum(
            len(json.dumps(snapshot._clips, separators=(",", ":"))) for snapshot in snapshots
        )
        replace_count = min(count, max(1, count // 100))
        replacement = b"r" * len(payload)
        cow_replaces = []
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
            "clips": count, "read_percent": read_percent,
            "operation_count": operation_count, "read_operations": read_count,
            "update_operations": update_count,
            "ingest_seconds": round(ingest_seconds, 3),
            "vdef_read_ms": summary(vdef_reads), "sqlite_read_ms": summary(sqlite_reads),
            "indexed_tar_read_ms": summary(tar_reads),
            "vdef_update_ms": summary(vdef_updates), "sqlite_update_ms": summary(sqlite_updates),
            "cow_replace_ms": summary(cow_replaces),
            "snapshot_count": snapshot_count,
            "snapshot_clip_count_total": snapshot_clip_count,
            "snapshot_metadata_bytes_json_proxy_total": snapshot_metadata_bytes,
            "snapshot_allocated_bytes_current": snapshot_alloc_current,
            "snapshot_allocated_bytes_peak": snapshot_alloc_peak,
            "snapshot_create_ms": round(snapshot_create_ms, 3),
            "compaction_ms": round(compact_ms, 3),
            "dead_bytes_before_compaction": dead_bytes_before_compaction,
            "reclaimed_bytes": compact_result["reclaimed_bytes"],
            "sqlite_sync": "FULL", "vdef_sync": True,
            "fixture_ingest_sync": False, "fixture_checkpointed_before_timing": True,
        }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--clips", nargs="+", type=int, default=[1000, 10000, 100000])
    parser.add_argument("--read-ratios", nargs="+", type=int, default=[90, 50, 10])
    parser.add_argument("--snapshot-counts", nargs="+", type=int, default=[1, 2])
    parser.add_argument("--seed", type=int, default=19)
    parser.add_argument("--out", default="bench/scale_results.json")
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--snapshot-only", action="store_true")
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if args.quick:
        args.clips, args.read_ratios, args.snapshot_counts = [100], [90, 50, 10], [1]
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    if args.snapshot_only:
        output = run_snapshot_scale(args.clips, args.snapshot_counts, args.seed, args.repeats)
    else:
        results = [run_case(n, ratio, args.seed, snapshots)
                   for n in args.clips for ratio in args.read_ratios
                   for snapshots in args.snapshot_counts]
        output = {
            "mode": "interleaved-rw",
            "seed": args.seed,
            "python": platform.python_version(),
            "platform": platform.platform(),
            "results": results,
            "note": "Synthetic 1 KiB payload benchmark. VDEF and SQLite use synchronous durability; reads and updates are interleaved at the requested ratio. The tar comparator uses a prebuilt member-offset index and direct uncompressed-tar seeks; this is not the WebDataset package or its streaming loader. Host, filesystem and cache state affect results; not production training evidence.",
        }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(output, indent=2)
    out.write_text(serialized, encoding="utf-8")
    print(serialized)


if __name__ == "__main__":
    main()
