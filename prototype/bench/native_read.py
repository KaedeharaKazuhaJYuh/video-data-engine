"""Measure Rust/Python FFI break-even across same-Segment Track counts."""
import argparse
import json
import os
import statistics
import tempfile
import time
from pathlib import Path

from vde import native
from vde.engine import Engine

TRACKS = ["video", "audio", "text", "meta"]
TOTAL_BYTES = 335872


def percentile(values, p):
    ordered = sorted(values)
    position = (len(ordered) - 1) * p
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def measure(engine, clip_id, tracks, iterations):
    native_reader = native._read_extents
    results = {}
    try:
        for name, implementation in (("rust", native_reader), ("python_fallback", None)):
            native._read_extents = implementation
            for _ in range(20):
                engine.get_clip(clip_id, tracks)
            samples = []
            for _ in range(iterations):
                started = time.perf_counter_ns()
                engine.get_clip(clip_id, tracks)
                samples.append((time.perf_counter_ns() - started) / 1e6)
            results[name] = {
                "p50_ms": round(percentile(samples, .50), 6),
                "p95_ms": round(percentile(samples, .95), 6),
                "p99_ms": round(percentile(samples, .99), 6),
                "mean_ms": round(statistics.mean(samples), 6),
            }
    finally:
        native._read_extents = native_reader
    rust_p50 = results["rust"]["p50_ms"]
    python_p50 = results["python_fallback"]["p50_ms"]
    return {
        "tracks": len(tracks), "track_names": tracks,
        "total_track_bytes": TOTAL_BYTES,
        "rust": results["rust"], "python_fallback": results["python_fallback"],
        "p50_speedup_ratio_python_over_rust":
            round(python_p50 / rust_p50, 4) if rust_p50 else None,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--iterations", type=int, default=1000)
    parser.add_argument("--out")
    args = parser.parse_args()
    if args.iterations < 10:
        parser.error("--iterations must be at least 10")
    if not native.AVAILABLE:
        raise SystemExit("Rust extension unavailable; build it first (see README)")
    results = []
    with tempfile.TemporaryDirectory(prefix="vde-native-bench-") as root:
        engine = Engine.open(os.path.join(root, "data"), create=True, sync=False)
        for count in (1, 2, 4):
            tracks = TRACKS[:count]
            base, remainder = divmod(TOTAL_BYTES, count)
            payloads = {
                name: os.urandom(base + (1 if index < remainder else 0))
                for index, name in enumerate(tracks)
            }
            clip_id = engine.add_clip(f"bench-{count}", 0, 1, payloads)
            results.append(measure(engine, clip_id, tracks, args.iterations))
        engine.close()

    output = {
        "iterations_per_implementation": args.iterations,
        "mode": "end-to-end Engine.get_clip latency, same-Segment payloads, warm cache",
        "results": results,
        "note": "Rust activates only for multi-Track reads. Equal total bytes across 1/2/4 tracks reveal call-count effects; Python/Rust differences include Python-to-Rust argument conversion, file I/O, CRC checks, and returned Python bytes. Ratio above 1 means Rust was faster.",
    }
    serialized = json.dumps(output, indent=2)
    if args.out:
        Path(args.out).write_text(serialized, encoding="utf-8")
    print(serialized)


if __name__ == "__main__":
    main()
