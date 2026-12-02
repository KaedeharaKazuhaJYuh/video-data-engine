"""Small, explicit ablations for WAL checkpointing and COW/MVCC reads.

Run from prototype/: python -m bench.ablation_eval --clips 1000 --updates 200
This measures two concrete factors, not hypothetical alternate engines:
(1) normal WAL checkpoint policy versus checkpointing after every update;
(2) retained MVCC snapshot counts while COW-replacing Track payloads.
"""
from __future__ import annotations

import argparse
import gc
import json
import platform
import tempfile
import time
from pathlib import Path

import vde.engine as engine_module
from vde.engine import Engine


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    rank = (len(ordered) - 1) * p / 100
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def summarize(values: list[float]) -> dict[str, float]:
    return {f"p{p}": round(percentile(values, p), 4) for p in (50, 95, 99)}


def create_fixture(root: Path, clips: int) -> Engine:
    engine = Engine.open(str(root), create=True, sync=False)
    for index in range(clips):
        engine.add_clip(f"v{index // 100:06d}", float(index % 100),
                        float(index % 100 + 1), {"video": b"a" * 1024},
                        {"label": "original"}, f"c{index:08d}")
    engine.sync = True
    engine.checkpoint()
    return engine


def wal_checkpoint_case(clips: int, updates: int, each: bool, root: Path) -> dict:
    engine = create_fixture(root, clips)
    old_interval = engine_module.CHECKPOINT_EVERY
    engine_module.CHECKPOINT_EVERY = updates + 1
    timings = []
    try:
        for index in range(updates):
            cid = f"c{index % clips:08d}"
            start = time.perf_counter()
            engine.update_attrs(cid, {"wal_ablation": index})
            if each:
                engine.checkpoint()
            timings.append((time.perf_counter() - start) * 1000)
        start = time.perf_counter()
        engine.checkpoint()
        final_checkpoint_ms = (time.perf_counter() - start) * 1000
        return {"factor": "WAL checkpoint policy",
                "variant": "checkpoint_after_every_update" if each else "checkpoint_after_batch",
                "clips": clips, "updates": updates, "update_ms": summarize(timings),
                "final_checkpoint_ms": round(final_checkpoint_ms, 4),
                "wal_bytes_after_final_checkpoint": engine.stats()["wal_bytes"],
                "sync": True}
    finally:
        engine_module.CHECKPOINT_EVERY = old_interval
        engine.close()


def cow_mvcc_case(clips: int, updates: int, snapshot_count: int, root: Path) -> dict:
    engine = create_fixture(root, clips)
    snapshots = [engine.snapshot() for _ in range(snapshot_count)]
    timings = []
    try:
        for index in range(updates):
            cid = f"c{index % clips:08d}"
            start = time.perf_counter()
            engine.replace_track(cid, "video", b"b" * 1024)
            timings.append((time.perf_counter() - start) * 1000)
        snapshot_consistent = all(
            snapshot.get_clip("c00000000", ["video"])["video"] == b"a" * 1024
            for snapshot in snapshots
        )
        try:
            held = engine.compact()
        except Exception as exc:
            held = {"blocked": True, "reason": str(exc)}
        allocated_with_snapshots = engine.stats()["allocated_bytes"]
        snapshots.clear()
        gc.collect()
        released = engine.compact()
        allocated_after_release = engine.stats()["allocated_bytes"]
        return {"factor": "COW/MVCC snapshot retention",
                "snapshot_count": snapshot_count, "clips": clips, "track_replacements": updates,
                "replace_ms": summarize(timings), "snapshot_isolation_verified": snapshot_consistent,
                "compaction_while_snapshots_held": held,
                "allocated_bytes_with_snapshots": allocated_with_snapshots,
                "compaction_after_snapshot_release": released,
                "allocated_bytes_after_release": allocated_after_release,
                "sync": True}
    finally:
        snapshots.clear()
        engine.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--clips", type=int, default=1000)
    parser.add_argument("--updates", type=int, default=200)
    parser.add_argument("--snapshot-counts", nargs="+", type=int, default=[0, 1, 10])
    parser.add_argument("--out", default="bench/ablation_results.json")
    args = parser.parse_args()
    if args.clips < 1 or args.updates < 1 or any(n < 0 for n in args.snapshot_counts):
        parser.error("clips and updates must be positive; snapshot counts cannot be negative")

    with tempfile.TemporaryDirectory(prefix="vdef-ablation-") as directory:
        base = Path(directory)
        results = [
            wal_checkpoint_case(args.clips, args.updates, False, base / "wal-batched"),
            wal_checkpoint_case(args.clips, args.updates, True, base / "wal-each"),
        ]
        for count in args.snapshot_counts:
            results.append(cow_mvcc_case(args.clips, args.updates, count, base / f"mvcc-{count}"))
    output = {"mode": "wal-cow-mvcc-ablation",
              "python": platform.python_version(), "platform": platform.platform(),
              "fixture_sync": False, "timed_writes_sync": True,
              "results": results,
              "limits": "The WAL factor is checkpoint cadence, not a WAL removal test. Snapshot variants exercise the engine's actual COW/MVCC implementation; they are not a non-MVCC engine baseline."}
    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(output, indent=2)
    target.write_text(serialized, encoding="utf-8")
    print(serialized)


if __name__ == "__main__":
    main()
