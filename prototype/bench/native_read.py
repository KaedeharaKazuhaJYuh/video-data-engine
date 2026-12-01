"""Measure optional Rust batch reads against the Python fallback."""
import argparse
import json
import os
import statistics
import tempfile
import time
from pathlib import Path

from vde import native
from vde.engine import Engine


def percentile(values, p):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round((len(ordered) - 1) * p))]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--iterations", type=int, default=1000)
    parser.add_argument("--out")
    args = parser.parse_args()
    if args.iterations < 10:
        parser.error("--iterations must be at least 10")
    if not native.AVAILABLE:
        raise SystemExit("Rust extension unavailable; build it first (see README)")
    native_reader = native._read_extents
    results = {}
    try:
        with tempfile.TemporaryDirectory(prefix="vde-native-bench-") as root:
            engine = Engine.open(os.path.join(root, "data"), create=True, sync=False)
            clip_id = engine.add_clip("bench", 0, 1, {
                "video": os.urandom(262144), "audio": os.urandom(65536),
                "text": os.urandom(4096), "meta": os.urandom(4096),
            })
            for name, implementation in (("rust", native_reader), ("python", None)):
                native._read_extents = implementation
                for _ in range(20):
                    engine.get_clip(clip_id)
                samples = []
                for _ in range(args.iterations):
                    started = time.perf_counter_ns()
                    engine.get_clip(clip_id)
                    samples.append((time.perf_counter_ns() - started) / 1e6)
                results[name] = {
                    "p50_ms": round(percentile(samples, .50), 6),
                    "p95_ms": round(percentile(samples, .95), 6),
                    "p99_ms": round(percentile(samples, .99), 6),
                    "mean_ms": round(statistics.mean(samples), 6),
                }
            engine.close()
    finally:
        native._read_extents = native_reader
    rust_p50 = results["rust"]["p50_ms"]
    python_p50 = results["python"]["p50_ms"]
    output = {
        "iterations": args.iterations, "tracks": 4, "track_bytes": 335872,
        "rust": results["rust"], "python_fallback": results["python"],
        "p50_speedup_ratio_python_over_rust": round(python_p50 / rust_p50, 4) if rust_p50 else None,
        "note": "Synthetic same-Segment multi-Track read; one host/run, warm cache. Ratio above 1 means Rust was faster. Not a production throughput claim.",
    }
    serialized = json.dumps(output, indent=2)
    if args.out:
        Path(args.out).write_text(serialized, encoding="utf-8")
    print(serialized)


if __name__ == "__main__":
    main()
