"""Measure spawn Snapshot descriptor size, child RSS, and read throughput."""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import pickle
import platform
import resource
import tempfile
import time
from pathlib import Path

from vde.engine import Engine


def _worker(encoded, reads, result):
    snapshot = pickle.loads(encoded)
    ids = snapshot.clip_ids()
    started = time.perf_counter()
    total = 0
    for index in range(reads):
        total += len(snapshot.get_clip(ids[index % len(ids)], ["video"])["video"])
    elapsed = time.perf_counter() - started
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    result.put({"seconds": elapsed, "reads_per_second": reads / elapsed,
                "bytes": total, "max_rss_kib": rss})
    snapshot.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--clips", nargs="+", type=int, default=[1000, 10000])
    parser.add_argument("--workers", nargs="+", type=int, default=[1, 4])
    parser.add_argument("--reads-per-worker", type=int, default=500)
    parser.add_argument("--out", default="bench/snapshot-process-results.json")
    args = parser.parse_args()
    ctx = mp.get_context("spawn")
    rows = []
    for clips in args.clips:
        with tempfile.TemporaryDirectory(prefix="vdef-snapshot-process-") as directory:
            engine = Engine.open(directory, create=True, sync=False)
            for i in range(clips):
                engine.add_clip("v", float(i), float(i + 1), {"video": b"v" * 1024},
                                {}, f"c{i:08d}")
            snapshot = engine.snapshot()
            encoded = pickle.dumps(snapshot)
            for worker_count in args.workers:
                queue = ctx.Queue()
                processes = [ctx.Process(target=_worker,
                                         args=(encoded, args.reads_per_worker, queue))
                             for _ in range(worker_count)]
                started = time.perf_counter()
                for process in processes:
                    process.start()
                measured = [queue.get(timeout=120) for _ in processes]
                for process in processes:
                    process.join(120)
                    if process.exitcode != 0:
                        raise RuntimeError(f"worker exit code {process.exitcode}")
                wall = time.perf_counter() - started
                rows.append({
                    "clips": clips, "workers": worker_count,
                    "reads_per_worker": args.reads_per_worker,
                    "snapshot_pickle_bytes": len(encoded),
                    "wall_seconds": round(wall, 4),
                    "aggregate_reads_per_second": round(
                        worker_count * args.reads_per_worker / wall, 2),
                    "worker_max_rss_kib": [item["max_rss_kib"] for item in measured],
                })
            snapshot.close()
            engine.close()
    output = {"mode": "spawn snapshot process cost", "python": platform.python_version(),
              "platform": platform.platform(), "results": rows}
    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
