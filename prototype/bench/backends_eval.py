"""Optional LanceDB and real WebDataset baselines.

Run from prototype/: python -m bench.backends_eval --clips 1000 10000 100000
The Lance path measures keyed random reads and row updates. WebDataset is
measured as a one-pass sequential training stream; it does not provide a
comparable keyed random-update interface.
"""
from __future__ import annotations

import argparse
import json
import platform
import random
import tempfile
import time
from pathlib import Path


def pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = (len(ordered) - 1) * p / 100
    lo = int(index)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (index - lo)


def stats(values: list[float]) -> dict[str, float]:
    return {f"p{p}": round(pct(values, p), 4) for p in (50, 95, 99)}


def lance_case(count: int, operations: int, seed: int, root: Path) -> dict:
    try:
        import lancedb
    except ImportError as exc:
        raise RuntimeError("install the optional dependency with: pip install lancedb") from exc

    uri = str(root / f"lance-{count}")
    rows = [
        {"clip_id": f"c{i:08d}", "video": f"v{i // 100:06d}",
         "t0": float(i % 100), "payload": b"v" * 1024,
         "reviewed": False}
        for i in range(count)
    ]
    start = time.perf_counter()
    db = lancedb.connect(uri)
    table = db.create_table("clips", data=rows, mode="overwrite")
    ingest = time.perf_counter() - start

    rng = random.Random(seed)
    reads, updates = [], []
    for i in range(operations):
        clip_id = f"c{rng.randrange(count):08d}"
        if i % 2 == 0:
            start = time.perf_counter()
            result = table.search().where(f"clip_id = '{clip_id}'").select(["payload"]).limit(1).to_list()
            if len(result) != 1 or len(result[0]["payload"]) != 1024:
                raise RuntimeError(f"Lance read mismatch for {clip_id}")
            reads.append((time.perf_counter() - start) * 1000)
        else:
            start = time.perf_counter()
            table.update(where=f"clip_id = '{clip_id}'", values={"reviewed": bool(i % 4)})
            updates.append((time.perf_counter() - start) * 1000)
    return {"backend": "LanceDB", "clips": count, "payload_bytes": 1024,
            "ingest_seconds": round(ingest, 3), "read_ms": stats(reads),
            "update_ms": stats(updates), "operations": operations,
            "mode": "random keyed reads + row updates"}


def webdataset_case(count: int, root: Path) -> dict:
    try:
        import webdataset as wds
    except ImportError as exc:
        raise RuntimeError("install the optional dependency with: pip install webdataset") from exc

    shard = root / f"webdataset-{count}.tar"
    payload = b"v" * 1024
    start = time.perf_counter()
    with wds.TarWriter(str(shard)) as writer:
        for i in range(count):
            writer.write({"__key__": f"c{i:08d}", "video.bin": payload,
                          "json": json.dumps({"video": f"v{i // 100:06d}", "t0": i % 100}).encode()})
    ingest = time.perf_counter() - start

    bytes_read = 0
    start = time.perf_counter()
    dataset = wds.WebDataset(str(shard), shardshuffle=False).to_tuple("video.bin")
    for sample in dataset:
        if len(sample[0]) != len(payload):
            raise RuntimeError("WebDataset returned an unexpected payload length")
        bytes_read += len(sample[0])
    elapsed = time.perf_counter() - start
    if bytes_read != count * len(payload):
        raise RuntimeError("WebDataset stream ended before all samples were read")
    return {"backend": "WebDataset", "clips": count, "payload_bytes": 1024,
            "ingest_seconds": round(ingest, 3), "stream_seconds": round(elapsed, 3),
            "samples_per_second": round(count / max(elapsed, 1e-12), 2),
            "mib_per_second": round(bytes_read / max(elapsed, 1e-12) / (1024 * 1024), 2),
            "streamed_samples": count, "mode": "sequential WebDataset pipeline",
            "note": "Sequential training stream; random keyed reads and row updates are not supported comparisons."}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--clips", nargs="+", type=int, default=[1000, 10000, 100000])
    parser.add_argument("--operations", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=19)
    parser.add_argument("--out", default="bench/backend_results.json")
    args = parser.parse_args()
    if any(n < 1 for n in args.clips) or args.operations < 1:
        parser.error("clip and operation counts must be positive")

    with tempfile.TemporaryDirectory(prefix="vdef-backends-") as directory:
        root = Path(directory)
        results = []
        for count in args.clips:
            results.append(lance_case(count, args.operations, args.seed, root))
            results.append(webdataset_case(count, root))
    output = {
        "mode": "optional-real-backends",
        "python": platform.python_version(),
        "platform": platform.platform(),
        "seed": args.seed,
        "results": results,
        "comparison_note": "LanceDB and WebDataset have different access contracts. LanceDB numbers are for random keyed reads plus updates; WebDataset is full sequential streaming. Do not rank these as one equivalent mixed workload.",
    }
    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(output, indent=2)
    target.write_text(serialized, encoding="utf-8")
    print(serialized)


if __name__ == "__main__":
    main()
