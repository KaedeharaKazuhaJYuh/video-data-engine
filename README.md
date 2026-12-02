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
- Active Snapshots pin their Segment files while bounded Compaction publishes a new mapping. Retired files are unlinked after the final reader/Snapshot/Compaction pin is released. One Engine instance owns a dataset directory; multi-process writers remain outside scope.

## Tests and benchmark

```bash
python -m compileall -q vde bench tests
python -m bench.scale_eval --quick --out /tmp/vdef-scale-smoke.json
python -m unittest discover -s tests -v
python -m vde.bench --root .bench-data --videos 16 --clips-per-video 16
python -m bench.run_scheduler
python -m bench.scale_eval --clips 1000 10000 --read-ratios 90 50 10 --snapshot-counts 1 2
python -m bench.scale_eval --clips 100000 --read-ratios 90 50 10 --snapshot-counts 1 --out bench/scale_100k.json
python -m bench.backends_eval --clips 1000 10000 100000 --out bench/backend_results.json
python -m bench.ablation_eval --clips 1000 --updates 200 --snapshot-counts 0 1 10 --out bench/ablation_results.json
python -m bench.train_probe --videos /data/authorized-videos --dataset /data/vdef-corpus --device cuda --workers 4 --steps 500
```

The microbenchmark uses synthetic payloads and reports results for one host and run configuration. It is not evidence of production training throughput. The scheduler program is a discrete-event simulation, not a measurement of real GPU utilization.

`bench/scale_eval.py` reports P50/P95/P99 for randomly interleaved reads and updates at each requested read ratio. Its Tar comparison uses an explicit member-offset index and direct reads from an uncompressed Tar shard; it is not the WebDataset package or streaming loader. SQLite and indexed-Tar comparisons are synthetic baselines. `bench/backends_eval.py` adds a real LanceDB keyed-read/update path and a genuine WebDataset sequential streaming path. These access patterns are intentionally reported separately because WebDataset has no comparable keyed update interface.

Fresh COW snapshot measurements after the fixed evaluator (5 repeated runs, Linux x86_64, Python 3.12.14) are recorded in [phase4_snapshot_results.json](prototype/bench/phase4_snapshot_results.json). Times are milliseconds; memory is the median Python `tracemalloc` allocation, not process RSS. Dataset construction used `sync=False` and is outside the timed interval. The mixed evaluator similarly prepares and checkpoints its fixture before the timed synchronous workload.

| Clips | 1 snapshot P50 / P95 ms; bytes | 10 snapshots P50 / P95 ms; bytes |
| ---: | ---: | ---: |
| 1K | 0.0083 / 0.0586; 26,696 | 0.0556 / 0.0778; 264,432 |
| 10K | 0.0312 / 0.6398; 208,040 | 0.7971 / 4.3347; 2,080,272 |
| 100K | 0.6411 / 3.1252; 3,845,288 | 17.4223 / 24.0304; 38,452,752 |

The five-sample P95 is a small-run estimate and is sensitive to host scheduling. The benchmark runs again in CI; compare the same commit and runner before attributing differences to code.

旧规模评测脚本曾有语法错误，且将读取与更新分批执行，旧结果已弃用。修正版现已交错执行读写；完整 1K/10K/100K 规模矩阵与 LanceDB/WebDataset 后端结果已提交为 [scale_mixed_reference.json](prototype/bench/scale_mixed_reference.json) 和 [backend_comparison_reference.json](prototype/bench/backend_comparison_reference.json)。Tar 对照是未压缩 Tar 的索引随机读取，不代表 WebDataset。

### 并发读写对照（同机、同负载、同持久化语义）

GitHub Actions run [46847427240](https://github.com/KaedeharaKazuhaJYuh/video-data-engine/actions/runs/46847427240) 在同一 Ubuntu 26.04 runner、Python 3.12.16、4 vCPU 上运行。每种读写比例均为 1K Clips、600 个随机交错操作、4 个读线程、2 个写线程、1 KiB payload；VDEF 使用 `sync=True`，SQLite 使用 WAL + `synchronous=FULL`，每次更新都提交。后端执行顺序按比例交替，减少固定先后顺序影响。

| 读/写比例 | VDEF ops/s | SQLite ops/s | VDEF 读 P50/P95/P99（ms） | VDEF 写 P50/P95/P99（ms） |
| ---: | ---: | ---: | ---: | ---: |
| 90/ 10 | 12,120.5 | 27,564.42 | 0.1646 / 1.1747 / 4.6898 | 0.3812 / 1.5928 / 5.3252 |
| 50/ 50 | 5,273.78 | 7,109.5 | 0.1597 / 5.668 / 30.362 | 0.2989 / 1.0641 / 5.0474 |
| 10/ 90 | 3,342.53 | 5,059.01 | 1.7155 / 42.3257 / 54.8351 | 0.2923 / 0.9581 / 14.09 |

详细延迟、SQLite 分位数和环境元数据见 [fair_concurrency_reference.json](prototype/bench/fair_concurrency_reference.json)。这是单次小规模合成测量，SQLite 在三个比例下的总吞吐均高于 VDEF；它不能代表不同硬件、冷缓存或真实训练数据。Lance keyed update 与 WebDataset 顺序流使用不同访问/持久化契约，继续在独立基准中报告，不混入该排名。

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

A five-repeat GitHub Actions sweep measured equal total payload size (335,872 bytes), 1,000 calls per repeat, warm cache, and 1/2/4 Tracks on one Linux runner:

| Tracks | Rust P50 ms | Python P50 ms | Python/Rust ratio |
| ---: | ---: | ---: | ---: |
| 1 | 0.060840 | 0.060671 | 1.00 |
| 2 | 0.024376 | 0.070404 | 2.89 |
| 4 | 0.028187 | 0.089604 | 3.18 |

The 1-Track path does not invoke the native batch reader. For same-Segment multi-Track reads, the repeated run shows a Rust win on this synthetic runner; it suggests the native batch path amortizes Python per-Track read overhead. Treat this as a workload-specific result, not a general throughput claim. Rust remains optional, with the Python fallback available. Keep the native path for batched reads; consider C++ or Go only if future end-to-end training measurements identify a different hot path. The expanded per-repeat results are archived as a GitHub Actions artifact.



## Real media ingestion and PyTorch

FFmpeg and FFprobe are needed for local video ingestion. The ingester samples a JPEG frame at each Clip midpoint, extracts matching mono 16 kHz signed 16-bit PCM when audio exists, and writes a JSON time-alignment record to the text Track.

```bash
python -m vde.media_cli ./videos ./dataset --clip-seconds 2
```

The optional `VDEFDataset` adapter reads a retained VDEF snapshot and returns encoded frame bytes, PCM bytes, timeline metadata, and attributes. It supports spawned multi-process read-only DataLoader workers; worker processes reopen no write handle, and a parent-held snapshot pins the read version. Snapshot pickling writes metadata to a temporary SQLite catalog and serializes a small descriptor instead of copying the full Python Clip map into each worker. The adapter deliberately leaves image/audio decoding and transforms to the caller. Run `python -m unittest discover -s tests -v` to execute the FFmpeg-generated media integration test when FFmpeg is installed.

The ingester launches one FFmpeg decode pipeline per source video, streams sampled JPEG frames into temporary files, and slices PCM audio per Clip. Short final intervals retain their exact timeline bounds and reuse the last available frame where necessary. The integration test uses synthetic FFmpeg video and audio. `bench/train_probe.py` now provides a local end-to-end entry point for a mounted corpus and CUDA device. It measures one-pass FFmpeg ingest, multi-worker JPEG decode, loader wait, and a small self-supervised reconstruction step. This probe has not been run here because no corpus or GPU runner is attached; it measures pipeline readiness, not model quality.

## Research roadmap

1. **Correctness**. Stabilize VDEF-1, recovery and fault-injection coverage.
2. **Comparative evaluation**. The SQLite scaling harness is now available for 1K, 10K and 100K synthetic Clips, latency percentiles, read/write mixes, snapshot counts, and compaction. LanceDB and WebDataset evaluation adapters and explicit WAL checkpoint/COW-MVCC ablation harnesses are available in `prototype/bench/`.
3. **Training workloads**. FFmpeg ingestion and a snapshot-backed PyTorch Dataset adapter are available. A licensed real-video corpus and PyTorch installation are still required to measure real loader wait and training throughput.
4. **Scale-out**. Evaluate metadata memory, native hot paths, sharded indexes, object storage, tiering, and only then multi-writer consistency.

Current validation includes phase-one correctness tests, the synthetic scale harness, snapshot measurements, and spawned CPU PyTorch DataLoader integration. CI now runs the 1K/10K/100K mixed workload, LanceDB/WebDataset comparison, and WAL/COW-MVCC ablations and archives their JSON results. The real-corpus/GPU probe requires a licensed local corpus and an available CUDA host; its output is not claimed until run on that host.

## Phase 4 progress

Snapshots copy the outer Clip map and share immutable Clip records; spawned workers receive a small file-backed metadata descriptor. An attribute or Track update creates a new record for that Clip, so older snapshots keep the prior value. Normal Clip reads also reuse immutable records without deep-copying them. The regression test checks sharing and snapshot isolation.

The checked-in table above measures 1K, 10K and 100K Clips with 1 and 10 snapshots. It reports Python allocation tracing (not total process RSS); sync is disabled only during fixture ingestion, and the timed region includes snapshot creation only. In-process creation remains O(number of Clips), while spawned workers avoid copying that Python dictionary. CI now measures worker RSS, descriptor size and read throughput separately. Persistent maps, sharded metadata indexes, object storage, tiering, and distributed writers remain future work. The optional Rust batch reader is correct, but the first CI microbenchmark below was slower than the Python fallback; treat it as an experimental path, not an optimization win.

## Bounded maintenance and contention metrics

`Engine.compact(max_segments=..., max_input_bytes=...)` rewrites a bounded input set. Concurrently created Segments are preserved by construction, active Snapshots remain readable, and each pass reports input bytes and Segment count. Engine stats expose aggregate global-lock wait, acquisition count, checkpoint runs and checkpoint time. WAL threshold crossing marks checkpoint maintenance due without adding Catalog serialization to the committing write; explicit maintenance or `close()` performs the checkpoint.

Linux CI runs independent spawn-worker memory/read measurements and a sustained reader/writer/Compaction stress workload. These synthetic results diagnose metadata and lock costs; real-corpus GPU throughput remains a separate experiment.

The post-lock-change CI reference archives a 224-byte spawned Snapshot descriptor at both 1K and 10K Clips. A 15-second stress run completed 153,851 reads, 15,465 updates, and 20 bounded Compactions without errors. Aggregate global-lock wait fell from 56.9 seconds in the preceding run to 0.95 seconds, while the lower write count exposes a remaining writer-fairness tradeoff. See [snapshot_process_stress_reference.json](prototype/bench/snapshot_process_stress_reference.json) and [fair_concurrency_post_lock_reference.json](prototype/bench/fair_concurrency_post_lock_reference.json). These are CI diagnostics, not production SLOs.

## Repository map

- `prototype/vde/` — storage engine, command-line interface, microbenchmark, scheduler simulation
- `prototype/tests/` — persistence, isolation, corruption, and fault-injection tests
- `prototype/bench/` — benchmark inputs and sample outputs
- `prototype/vde/media.py`, `media_cli.py`, `torch_dataset.py` — FFmpeg ingestion and optional training adapter
- `prototype/bench/scale_eval.py` — scale, latency, mixed workload, snapshot, and SQLite comparison harness
- `docs/VDEF-1-format.md` — format contract
- `docs/02-技术方案.md`, `docs/03-评测方案.md` — technical and evaluation designs

MIT licensed. See [LICENSE](LICENSE).


## WAL v2 mixed-workload result

The new WAL v2 path commits metadata-only `set_attrs` operations with a checksummed, synchronously flushed WAL record. It no longer replaces and syncs the Manifest for each attribute update. Add/delete/Track changes still publish a Manifest; checkpoints fold the WAL into the Catalog and Manifest.

On the Linux CI runner, the 90% read / 10% update workload showed lower attribute-update P50 after WAL v2:

| Clips | Before, VDEF P50 | WAL v2, VDEF P50 | SQLite P50 |
| ---: | ---: | ---: | ---: |
| 1K | 1.1916 ms | 0.3221 ms | 0.0195 ms |
| 10K | 0.9391 ms | 0.2933 ms | 0.0265 ms |
| 100K | 0.9241 ms | 0.2896 ms | 0.0320 ms |

These are successive GitHub-hosted runs, so the roughly 3.2–3.7× VDEF improvement is indicative rather than a controlled same-machine comparison. VDEF updates remain slower than SQLite. At 100K Clips, VDEF read P50 was 0.017 ms, compared with 0.0093 ms for SQLite and 0.0031 ms for indexed Tar. Compaction took about 25 seconds at 100K. Full P50/P95/P99 results for all nine size/ratio cells are archived in the [WAL v2 CI run](https://github.com/KaedeharaKazuhaJYuh/video-data-engine/actions/runs/46812123670).
