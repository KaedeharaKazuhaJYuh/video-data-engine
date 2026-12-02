"""Sustained readers/writer/maintenance stress with independent initialization."""
from __future__ import annotations

import argparse
import json
import random
import tempfile
import threading
import time
from pathlib import Path

from vde.engine import Engine


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--clips", type=int, default=1000)
    parser.add_argument("--seconds", type=float, default=10.0)
    parser.add_argument("--readers", type=int, default=4)
    parser.add_argument("--out", default="bench/stress-results.json")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="vdef-stress-") as directory:
        # Initialization is completed and checkpointed before worker timing.
        seed = Engine.open(directory, create=True, sync=False)
        for i in range(args.clips):
            seed.add_clip("v", float(i), float(i + 1), {"video": b"v" * 1024},
                          {"generation": 0}, f"c{i:08d}")
        seed.checkpoint()
        seed.close()
        engine = Engine.open(directory, sync=True)
        stop = threading.Event()
        counts = {"reads": 0, "writes": 0, "compactions": 0, "errors": []}
        guard = threading.Lock()

        def reader(worker):
            rng = random.Random(100 + worker)
            try:
                while not stop.is_set():
                    cid = f"c{rng.randrange(args.clips):08d}"
                    engine.get_clip(cid, ["video"])
                    with guard:
                        counts["reads"] += 1
            except Exception as exc:
                counts["errors"].append(repr(exc))
                stop.set()

        def writer():
            rng = random.Random(200)
            generation = 0
            try:
                while not stop.is_set():
                    generation += 1
                    cid = f"c{rng.randrange(args.clips):08d}"
                    engine.update_attrs(cid, {"generation": generation})
                    with guard:
                        counts["writes"] += 1
            except Exception as exc:
                counts["errors"].append(repr(exc))
                stop.set()

        def maintainer():
            try:
                while not stop.wait(0.25):
                    engine.compact(max_segments=1, max_input_bytes=8 * 1024 * 1024)
                    with guard:
                        counts["compactions"] += 1
            except Exception as exc:
                counts["errors"].append(repr(exc))
                stop.set()

        threads = [threading.Thread(target=reader, args=(i,)) for i in range(args.readers)]
        threads += [threading.Thread(target=writer), threading.Thread(target=maintainer)]
        started = time.perf_counter()
        for thread in threads:
            thread.start()
        stop.wait(args.seconds)
        stop.set()
        for thread in threads:
            thread.join(30)
        elapsed = time.perf_counter() - started
        stats = engine.stats()
        engine.close()
    output = {"seconds": elapsed, **counts, "stats": stats}
    if counts["errors"]:
        raise RuntimeError(json.dumps(output))
    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
