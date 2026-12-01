# VDEF · Clip-native video data engine

VDEF is a single-process Python prototype for organizing multimodal video data around addressable Clips and Tracks. It provides append-only payload segments, per-Clip metadata, WAL-backed updates, snapshot reads, and compaction. The prototype is intended for correctness and workload research. Distributed writers and production training integration are not implemented.

## Quick start

Python 3.10+ is required. The core engine and tests use the standard library.

```bash
git clone https://github.com/KaedeharaKazuhaJYuh/video-data-engine.git
cd video-data-engine/prototype
python -m unittest discover -s tests -v
python -m vde.cli gen ./demo --videos 4 --clips-per-video 8
python -m vde.cli info ./demo
python -m vde.cli read ./demo --clip c00000003 --track text
python -m vde.cli update ./demo --clip c00000003 --set label=cat
python -m vde.cli find ./demo --tag label:cat
```

Generated clips contain synthetic bytes and exercise storage behavior. See [VDEF-1 format](docs/VDEF-1-format.md) for the binary layout, metadata contract, and recovery rules.

## Current guarantees and limits

- Clip reads verify extent bounds, Track IDs, chunk header fields, and CRC-32.
- Attribute values are validated and deep-copied when passed in or returned.
- WAL replay requires a contiguous committed version sequence. Missing committed operations fail closed. Uncommitted tail records and bytes beyond committed Segment lengths are discarded.
- Segment and payload sizes are bounded. Chunks roll over to the next Segment before crossing its configured size.
- An active in-process snapshot prevents compaction. One Engine instance owns a dataset directory. Multi-process coordination is outside the prototype's scope.

## Tests and benchmark

```bash
python -m unittest discover -s tests -v
python -m vde.bench --root .bench-data --videos 16 --clips-per-video 16
python bench/run_scheduler.py
```

The microbenchmark uses synthetic payloads and reports results for one host and run configuration. It is not evidence of production training throughput. The scheduler program is a discrete-event simulation, not a measurement of real GPU utilization.

## Research roadmap

1. **Correctness**. Stabilize VDEF-1, recovery and fault-injection coverage.
2. **Comparative evaluation**. Test 1K, 10K and 100K Clips, latency percentiles, read/write mixes, snapshot and compaction costs, and ablations against appropriate baselines.
3. **Training workloads**. Add real media ingestion and PyTorch data loading when FFmpeg, PyTorch, and a licensed dataset are available. Measure real loader wait and training throughput.
4. **Scale-out**. Evaluate metadata memory, native hot paths, sharded indexes, object storage, tiering, and only then multi-writer consistency.

Currently only phase-one hardening and a small synthetic microbenchmark are present. SQLite/WebDataset/Lance comparisons at scale and real-video/GPU training measurements remain to be run.

## Repository map

- `prototype/vde/` — storage engine, command-line interface, microbenchmark, scheduler simulation
- `prototype/tests/` — persistence, isolation, corruption, and fault-injection tests
- `prototype/bench/` — benchmark inputs and sample outputs
- `docs/VDEF-1-format.md` — format contract
- `docs/02-技术方案.md`, `docs/03-评测方案.md` — technical and evaluation designs

MIT licensed. See [LICENSE](LICENSE).
