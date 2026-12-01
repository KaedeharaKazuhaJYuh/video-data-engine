"""基准测试：在真实文件系统上测量原型的读 / 写 / 局部更新行为。

运行：  python -m vde.bench --root .bench-data
结果：  bench/results.json + 控制台表格

所有数字来自本机实测；不同硬件（NVMe / 网络盘）结果会明显不同，
本脚本的目的是验证"机制成立"，而不是给出绝对性能承诺。
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import sqlite3
import statistics
import time
import tempfile
from typing import Dict, List

from .engine import Engine

TRACK_BYTES = {"video": 256 * 1024, "audio": 32 * 1024, "text": 2 * 1024}


def _percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = max(0, min(len(s) - 1, int(round((p / 100.0) * (len(s) - 1)))))
    return s[k]


def _payload(rng: random.Random, size: int) -> bytes:
    return rng.randbytes(size)


def build_dataset(engine: Engine, videos: int, clips_per_video: int, rng: random.Random) -> int:
    total = 0
    for v in range(videos):
        vid = f"v{v:03d}"
        for c in range(clips_per_video):
            t0 = c * 2.0
            tracks = {name: _payload(rng, size) for name, size in TRACK_BYTES.items()}
            engine.add_clip(vid, t0, t0 + 2.0, tracks,
                            attrs={"label": f"cls{c % 4}", "quality": round(rng.random(), 3)})
            total += sum(len(x) for x in tracks.values())
    return total


def _read_monolith(path: str) -> float:
    t = time.perf_counter()
    with open(path, "rb") as f:
        f.read()
    return (time.perf_counter() - t) * 1000.0


def _rewrite_monolith(path: str) -> float:
    t = time.perf_counter()
    tmp = path + ".tmp"
    shutil.copyfile(path, tmp)
    os.replace(tmp, path)
    return (time.perf_counter() - t) * 1000.0


def run_bench(root: str, videos: int = 8, clips_per_video: int = 8,
              reads: int = 100, updates: int = 200, replaces: int = 40,
              seed: int = 7) -> Dict:
    rng = random.Random(seed)
    os.makedirs(root, exist_ok=True)
    root = tempfile.mkdtemp(prefix="run-", dir=root)

    report: Dict = {"config": {"videos": videos, "clips_per_video": clips_per_video,
                               "reads": reads, "updates": updates, "replaces": replaces}}

    # ---------------------------------------------------------- 1) 建库写入
    eng = Engine.open(root, create=True)
    t = time.perf_counter()
    payload_bytes = build_dataset(eng, videos, clips_per_video, rng)
    build_s = time.perf_counter() - t
    st = eng.stats()
    report["ingest"] = {
        "clips": st["clips"], "payload_bytes": payload_bytes,
        "seconds": round(build_s, 3),
        "clips_per_second": round(st["clips"] / build_s, 1),
        "mib_per_second": round(payload_bytes / build_s / (1024 * 1024), 2),
    }

    clip_ids = eng.query()
    monolith = os.path.join(root, "monolith.bin")
    offsets = {}
    with open(monolith, "wb") as f:
        for cid in clip_ids:
            offsets[cid] = f.tell()
            f.write(eng.get_clip(cid, tracks=["video"])["video"])
    monolith_size = os.path.getsize(monolith)
    report["monolith_bytes"] = monolith_size

    # ------------------------------------------------------ 2) 随机读（细粒度）
    lat_vdef: List[float] = []
    read_ids = [rng.choice(clip_ids) for _ in range(reads)]
    for cid in read_ids:
        t = time.perf_counter()
        eng.get_clip(cid, tracks=["video"])
        lat_vdef.append((time.perf_counter() - t) * 1000.0)
    lat_offset = []
    for cid in read_ids:
        t = time.perf_counter()
        with open(monolith, "rb") as f:
            f.seek(offsets[cid])
            payload = f.read(TRACK_BYTES["video"])
        if len(payload) != TRACK_BYTES["video"]:
            raise IOError("short read in offset baseline")
        lat_offset.append((time.perf_counter() - t) * 1000.0)
    lat_mono = [_read_monolith(monolith) for _ in range(max(5, reads // 10))]

    report["random_read"] = {
        "vdef_mean_ms": round(statistics.fmean(lat_vdef), 3),
        "vdef_p50_ms": round(_percentile(lat_vdef, 50), 3),
        "vdef_p95_ms": round(_percentile(lat_vdef, 95), 3),
        "offset_mean_ms": round(statistics.fmean(lat_offset), 3),
        "offset_p95_ms": round(_percentile(lat_offset, 95), 3),
        "vdef_bytes_per_read": TRACK_BYTES["video"],
        "monolith_mean_ms": round(statistics.fmean(lat_mono), 3),
        "monolith_bytes_per_read": monolith_size,
        "bytes_ratio": round(monolith_size / TRACK_BYTES["video"], 1),
    }

    # ---------------------------------------------------- 3) 属性局部更新（毫秒级）
    eng.checkpoint()
    lat_upd: List[float] = []
    changes = [(rng.choice(clip_ids), f"fixed{i % 3}") for i in range(updates)]
    for cid, label in changes:
        t = time.perf_counter()
        eng.update_attrs(cid, {"label": label, "reviewed": True})
        lat_upd.append((time.perf_counter() - t) * 1000.0)
    lat_sqlite = []
    db = sqlite3.connect(os.path.join(root, "attrs.sqlite3"))
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE attrs (id TEXT PRIMARY KEY, label TEXT, reviewed INTEGER)")
        db.executemany("INSERT INTO attrs VALUES (?, '', 0)", ((cid,) for cid in clip_ids))
        db.commit()
        for cid, label in changes:
            t = time.perf_counter()
            db.execute("UPDATE attrs SET label=?, reviewed=1 WHERE id=?", (label, cid))
            db.commit()
            lat_sqlite.append((time.perf_counter() - t) * 1000.0)
    finally:
        db.close()
    st_after = eng.stats()
    wal_bytes = st_after["wal_bytes"]
    per_update_bytes = wal_bytes / max(1, updates) + 700  # manifest 原子替换的近似大小
    lat_rewrite = [_rewrite_monolith(monolith) for _ in range(3)]

    report["attr_update"] = {
        "count": updates,
        "sqlite_mean_ms": round(statistics.fmean(lat_sqlite), 3),
        "sqlite_p95_ms": round(_percentile(lat_sqlite, 95), 3),
        "vdef_mean_ms": round(statistics.fmean(lat_upd), 3),
        "vdef_p50_ms": round(_percentile(lat_upd, 50), 3),
        "vdef_p95_ms": round(_percentile(lat_upd, 95), 3),
        "vdef_bytes_per_update": int(per_update_bytes),
        "monolith_mean_ms": round(statistics.fmean(lat_rewrite), 3),
        "monolith_bytes_per_update": monolith_size,
        "write_amplification_ratio": round(monolith_size / max(1.0, per_update_bytes), 1),
    }

    # --------------------------------------------------------- 4) 内容替换（COW）
    lat_rep: List[float] = []
    for i in range(replaces):
        cid = rng.choice(clip_ids)
        lat_rep.append(eng.replace_track(cid, "video", _payload(rng, TRACK_BYTES["video"])))
    report["track_replace"] = {
        "count": replaces,
        "mean_ms": round(statistics.fmean(lat_rep), 3),
        "p95_ms": round(_percentile(lat_rep, 95), 3),
        "bytes_written": replaces * TRACK_BYTES["video"],
    }

    # ------------------------------------------------------------- 5) 压缩回收
    st_before = eng.stats()
    comp = eng.compact()
    report["compaction"] = {
        "dead_bytes_before": st_before["dead_bytes"],
        "reclaimed_bytes": comp["reclaimed_bytes"],
        "dead_ratio_before": round(st_before["dead_bytes"] / max(1, st_before["allocated_bytes"]), 3),
    }

    # ------------------------------------------------------ 6) 快照一致性
    snap = eng.snapshot()
    target = clip_ids[0]
    old_label = snap.attrs(target)["label"]
    eng.update_attrs(target, {"label": "latest"})
    report["snapshot"] = {
        "snapshot_version": snap.version,
        "engine_version": eng.stats()["version"],
        "snapshot_sees": old_label,
        "engine_sees": eng.attrs(target)["label"],
        "isolated": old_label != "latest" and eng.attrs(target)["label"] == "latest",
    }

    eng.close()
    os.remove(monolith)
    report["final_stats"] = eng.stats()
    return report


def print_report(rep: Dict) -> None:
    print("=" * 74)
    print("VDEF 原型基准测试")
    print("=" * 74)
    ing = rep["ingest"]
    print(f"[写入] {ing['clips']} clips / {ing['payload_bytes']/1048576:.1f} MiB "
          f"耗时 {ing['seconds']}s（{ing['clips_per_second']} clips/s，{ing['mib_per_second']} MiB/s）")
    rd = rep["random_read"]
    print(f"[随机读] VDEF 平均 {rd['vdef_mean_ms']}ms（p95 {rd['vdef_p95_ms']}ms，"
          f"每次 {rd['vdef_bytes_per_read']/1024:.0f} KiB）；"
          f"整文件扫描 {rd['monolith_mean_ms']}ms（每次 {rd['monolith_bytes_per_read']/1048576:.1f} MiB）")
    print(f"         读放大倍数：{rd['bytes_ratio']}x")
    up = rep["attr_update"]
    print(f"[属性更新] VDEF 平均 {up['vdef_mean_ms']}ms（p95 {up['vdef_p95_ms']}ms，"
          f"每次约 {up['vdef_bytes_per_update']/1024:.1f} KiB）；"
          f"整文件重写 {up['monolith_mean_ms']}ms（每次 {up['monolith_bytes_per_update']/1048576:.1f} MiB）")
    print(f"         写放大差距：{up['write_amplification_ratio']}x")
    rp = rep["track_replace"]
    print(f"[内容替换] 平均 {rp['mean_ms']}ms（p95 {rp['p95_ms']}ms，COW 追加写）")
    cp = rep["compaction"]
    print(f"[压缩回收] 回收 {cp['reclaimed_bytes']/1048576:.2f} MiB"
          f"（压缩前垃圾占比 {cp['dead_ratio_before']*100:.1f}%）")
    sn = rep["snapshot"]
    print(f"[快照隔离] {'通过' if sn['isolated'] else '失败'}"
          f"（快照 v{sn['snapshot_version']} 仍读到 {sn['snapshot_sees']}，"
          f"引擎 v{sn['engine_version']} 读到 {sn['engine_sees']}）")
    print("=" * 74)


def main() -> None:
    ap = argparse.ArgumentParser(description="VDEF prototype benchmark")
    ap.add_argument("--root", default=".bench-data")
    ap.add_argument("--videos", type=int, default=8)
    ap.add_argument("--clips-per-video", type=int, default=8)
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "bench", "results.json"))
    args = ap.parse_args()
    rep = run_bench(args.root, args.videos, args.clips_per_video)
    print(f"Indexed offset read: {rep['random_read']['offset_mean_ms']} ms mean")
    print(f"SQLite WAL/FULL update: {rep['attr_update']['sqlite_mean_ms']} ms mean")
    print_report(rep)
    out = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    print(f"结果已写入 {out}")


if __name__ == "__main__":
    main()
