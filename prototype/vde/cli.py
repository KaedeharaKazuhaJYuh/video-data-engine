"""VDEF 命令行入口。

示例：
    python -m vde.cli gen  ./demo --videos 4 --clips-per-video 8
    python -m vde.cli info ./demo
    python -m vde.cli read ./demo --clip c00000003 --track text
    python -m vde.cli update ./demo --clip c00000003 --set label=cat --set reviewed=true
    python -m vde.cli find ./demo --tag label:cat
    python -m vde.cli bench ./demo --videos 8 --clips-per-video 8
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys

from .bench import print_report, run_bench
from .engine import Engine, VDEFError


def _parse_value(text: str):
    low = text.lower()
    if low in ("true", "false"):
        return low == "true"
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def cmd_gen(args) -> int:
    root = args.root
    if os.path.exists(root) and os.listdir(root):
        print(f"目录非空：{root}", file=sys.stderr)
        return 2
    eng = Engine.open(root, create=True)
    rng = random.Random(args.seed)
    n = 0
    for v in range(args.videos):
        for c in range(args.clips_per_video):
            t0 = c * 2.0
            tracks = {
                "video": rng.randbytes(args.video_kb * 1024),
                "audio": rng.randbytes(args.audio_kb * 1024),
                "text": f"clip {v}-{c} 的多模态描述".encode("utf-8"),
            }
            eng.add_clip(f"v{v:03d}", t0, t0 + 2.0, tracks,
                         attrs={"label": f"cls{c % 4}", "quality": round(rng.random(), 3)})
            n += 1
    eng.close()
    print(f"已生成 {n} 个 clip -> {os.path.abspath(root)}")
    return 0


def cmd_info(args) -> int:
    eng = Engine.open(args.root)
    st = eng.stats()
    eng.close()
    print(json.dumps(st, ensure_ascii=False, indent=2))
    return 0


def cmd_read(args) -> int:
    eng = Engine.open(args.root)
    tracks = [args.track] if args.track else None
    data = eng.get_clip(args.clip, tracks=tracks)
    eng.close()
    for name, payload in data.items():
        print(f"{name}: {len(payload)} bytes, sha256={__import__('hashlib').sha256(payload).hexdigest()[:16]}")
    return 0


def cmd_update(args) -> int:
    attrs = {}
    for item in args.set or []:
        if "=" not in item:
            print(f"非法属性 {item!r}", file=sys.stderr)
            return 2
        k, v = item.split("=", 1)
        attrs[k] = _parse_value(v)
    eng = Engine.open(args.root)
    ms = eng.update_attrs(args.clip, attrs)
    eng.close()
    print(f"更新 {args.clip} 完成，耗时 {ms:.3f} ms，属性 {attrs}")
    return 0


def cmd_find(args) -> int:
    eng = Engine.open(args.root)
    hits = eng.query(tag=args.tag, video=args.video, limit=args.limit)
    eng.close()
    print(f"命中 {len(hits)} 个 clip")
    for cid in hits:
        print(cid)
    return 0


def cmd_bench(args) -> int:
    rep = run_bench(args.root, videos=args.videos, clips_per_video=args.clips_per_video)
    print_report(rep)
    out = os.path.join(os.path.dirname(__file__), "..", "bench", "results.json")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(os.path.abspath(out), "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    return 0


def cmd_compact(args) -> int:
    eng = Engine.open(args.root)
    res = eng.compact()
    eng.close()
    print(json.dumps({k: res[k] for k in ("reclaimed_bytes",)}, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vde", description="VDEF clip-native video data engine")
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("gen", help="生成合成数据集")
    g.add_argument("root")
    g.add_argument("--videos", type=int, default=4)
    g.add_argument("--clips-per-video", type=int, default=8)
    g.add_argument("--video-kb", type=int, default=256)
    g.add_argument("--audio-kb", type=int, default=32)
    g.add_argument("--seed", type=int, default=7)
    g.set_defaults(func=cmd_gen)

    i = sub.add_parser("info", help="查看数据集统计")
    i.add_argument("root")
    i.set_defaults(func=cmd_info)

    r = sub.add_parser("read", help="按 clip 读取（可只读某个 track）")
    r.add_argument("root")
    r.add_argument("--clip", required=True)
    r.add_argument("--track", default=None)
    r.set_defaults(func=cmd_read)

    u = sub.add_parser("update", help="毫秒级属性更新")
    u.add_argument("root")
    u.add_argument("--clip", required=True)
    u.add_argument("--set", action="append", metavar="k=v")
    u.set_defaults(func=cmd_update)

    f = sub.add_parser("find", help="按标签/视频检索")
    f.add_argument("root")
    f.add_argument("--tag", default=None)
    f.add_argument("--video", default=None)
    f.add_argument("--limit", type=int, default=None)
    f.set_defaults(func=cmd_find)

    b = sub.add_parser("bench", help="运行基准测试")
    b.add_argument("root")
    b.add_argument("--videos", type=int, default=8)
    b.add_argument("--clips-per-video", type=int, default=8)
    b.set_defaults(func=cmd_bench)

    c = sub.add_parser("compact", help="压缩回收")
    c.add_argument("root")
    c.set_defaults(func=cmd_compact)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except VDEFError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
