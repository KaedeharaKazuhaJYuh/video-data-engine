# VDEF · Clip-native video data engine

VDEF is a single-process Python prototype for organizing multimodal video data around addressable Clips and Tracks. It provides append-only payload segments, per-Clip metadata, WAL-backed updates, snapshot reads, and compaction. The prototype is intended for correctness and workload research. Distributed writers and production training integration are not implemented.

## Quick start

Python 3.10+ is required. The core engine and tests use the standard library. An optional Rust extension provides batched multi-Track reads; without it, the Python reader remains available.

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
python -m compileall -q vde bench tests
python -m bench.scale_eval --quick --out /tmp/vdef-scale-smoke.json
python -m unittest discover -s tests -v
python -m vde.bench --root .bench-data --videos 16 --clips-per-video 16
python bench/run_scheduler.py
python -m bench.scale_eval --clips 1000 10000 --read-ratios 90 50 10 --snapshot-counts 1 2
python -m bench.scale_eval --clips 100000 --read-ratios 90 50 10 --snapshot-counts 1 --out bench/scale_100k.json
```

The microbenchmark uses synthetic payloads and reports results for one host and run configuration. It is not evidence of production training throughput. The scheduler program is a discrete-event simulation, not a measurement of real GPU utilization.

`bench/scale_eval.py` reports P50/P95/P99 for randomly interleaved reads and updates at each requested read ratio. Its Tar comparison uses an explicit member-offset index and direct reads from an uncompressed Tar shard; it is not the WebDataset package or streaming loader. SQLite and Tar comparisons are synthetic baselines, and there is no Lance adapter yet.

Fresh COW snapshot measurements after the fixed evaluator (5 repeated runs, Linux x86_64, Python 3.12.14) are recorded in [phase4_snapshot_results.json](prototype/bench/phase4_snapshot_results.json). Times are milliseconds; memory is the median Python `tracemalloc` allocation, not process RSS. Dataset construction used `sync=False` and is outside the timed interval.

| Clips | 1 snapshot P50 / P95 ms; bytes | 10 snapshots P50 / P95 ms; bytes |
| ---: | ---: | ---: |
| 1K | 0.0083 / 0.0586; 26,696 | 0.0556 / 0.0778; 264,432 |
| 10K | 0.0312 / 0.6398; 208,040 | 0.7971 / 4.3347; 2,080,272 |
| 100K | 0.6411 / 3.1252; 3,845,288 | 17.4223 / 24.0304; 38,452,752 |

The five-sample P95 is a small-run estimate and is sensitive to host scheduling. The benchmark runs again in CI; compare the same commit and runner before attributing differences to code.

| Clips | Read P50 VDEF / SQLite / tar | Read P95 range VDEF / SQLite / tar | Update P50 VDEF / SQLite | Snapshot create, one snapshot | COW compaction |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1K | 0.014 / 0.003 / 0.018 | 0.018–0.033 / 0.004–0.006 / 0.030–0.032 | 0.032 / 0.007 | 7–12 ms | 24–26 ms |
| 10K | 0.020 / 0.006 / 0.129 | 0.030–0.049 / 0.011 / 0.234–0.266 | 0.033 / 0.009 | 90–100 ms | 232–299 ms |
| 100K | 0.034 / 0.015 / 1.329 | 0.069–0.079 / 0.027–0.043 / 3.064–3.484 | 0.035 / 0.009 | 1.0–1.3 s | 2.7–2.9 s |

These are single-run measurements with warm OS caches. SQLite is faster on the tested Clip lookup and attribute update. Tar extraction slows as the index and shard grow. This does not establish a general ranking of these storage systems. Repeat the runs on the target machine before drawing performance conclusions. Detailed outputs are checked in under `prototype/bench/scale_results.json` and `prototype/bench/scale_100k.json`.

### Optional Rust batch reader

From `prototype/`, build and install the optional accelerator:

```bash
python -m pip install maturin
maturin build --release --manifest-path native/Cargo.toml --out native/wheels
python -m pip install native/wheels/*.whl
python -m unittest discover -s tests -v
python -m bench.native_read --iterations 1000
```

It batches Tracks stored in the same Segment, validates VDEF-1 headers and CRC-32, and releases the Python GIL during reads. Without the extension, the existing Python path is used. Run the benchmark on the target host before drawing conclusions; no speedup is claimed without measurements.

## Real media ingestion and PyTorch

FFmpeg and FFprobe are needed for local video ingestion. The ingester samples a JPEG frame at each Clip midpoint, extracts matching mono 16 kHz signed 16-bit PCM when audio exists, and writes a JSON time-alignment record to the text Track.

```bash
python -m vde.media_cli ./videos ./dataset --clip-seconds 2
```

The optional `VDEFDataset` adapter reads a retained VDEF snapshot and returns encoded frame bytes, PCM bytes, timeline metadata, and attributes. Install PyTorch separately to wrap it with `torch.utils.data.DataLoader`. The adapter deliberately leaves image/audio decoding and transforms to the caller. Run `python -m unittest discover -s tests -v` to execute the FFmpeg-generated media integration test when FFmpeg is installed.

The integration test uses a synthetic FFmpeg video and audio signal. No external video corpus, transcript/ASR model, GPU, or real training benchmark is bundled. Results from the synthetic media test validate ingestion and data loading only.

## Research roadmap

1. **Correctness**. Stabilize VDEF-1, recovery and fault-injection coverage.
2. **Comparative evaluation**. The SQLite scaling harness is now available for 1K, 10K and 100K synthetic Clips, latency percentiles, read/write mixes, snapshot counts, and compaction. Lance, WebDataset, and WAL/COW/MVCC ablations remain to be added.
3. **Training workloads**. FFmpeg ingestion and a snapshot-backed PyTorch Dataset adapter are available. A licensed real-video corpus and PyTorch installation are still required to measure real loader wait and training throughput.
4. **Scale-out**. Evaluate metadata memory, native hot paths, sharded indexes, object storage, tiering, and only then multi-writer consistency.

Current validation includes phase-one correctness tests, a synthetic scale harness, and an FFmpeg-generated media integration test. Full 1K/10K/100K runs, WebDataset/Lance comparisons, ablations, and real-corpus/GPU training measurements remain to be run.

## Phase 4 progress

Snapshots now copy the Clip map but share immutable Clip records. An attribute or Track update creates a new record for that Clip, so older snapshots keep the prior value. Normal Clip reads also reuse immutable records without deep-copying them. The regression test checks sharing and snapshot isolation.

The checked-in table above measures 1K, 10K and 100K Clips with 1 and 10 snapshots. It reports Python allocation tracing (not total process RSS); sync is disabled only during fixture ingestion, and the timed region includes snapshot creation only. The outer Clip dictionary is still copied for each snapshot, so creation remains O(number of Clips). Persistent maps, sharded metadata indexes, object storage, tiering, and distributed writers remain future work. An optional Rust batch reader now provides a native path for same-Segment multi-Track reads; its measured benefit remains hardware and workload dependent.

## Repository map

- `prototype/vde/` — storage engine, command-line interface, microbenchmark, scheduler simulation
- `prototype/tests/` — persistence, isolation, corruption, and fault-injection tests
- `prototype/bench/` — benchmark inputs and sample outputs
- `prototype/vde/media.py`, `media_cli.py`, `torch_dataset.py` — FFmpeg ingestion and optional training adapter
- `prototype/bench/scale_eval.py` — scale, latency, mixed workload, snapshot, and SQLite comparison harness
- `docs/VDEF-1-format.md` — format contract
- `docs/02-技术方案.md`, `docs/03-评测方案.md` — technical and evaluation designs

MIT licensed. See [LICENSE](LICENSE).
