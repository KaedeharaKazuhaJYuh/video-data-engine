"""运行调度仿真对比并输出 JSON（供文档与 PPT 引用）。

用法：cd prototype && python bench/run_scheduler.py
输出：prototype/bench/scheduler_results.json
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vde.scheduler import SimConfig, compare  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scheduler_results.json")


def main() -> None:
    scenarios = []
    for name, spike in (("平稳 IO", 0.0), ("5% 长尾 IO", 0.05)):
        cfg = SimConfig(clips=4000, io_workers=6, gpu_workers=2, io_mean_ms=8.0,
                        gpu_mean_ms=10.0, io_spike_pct=spike, adaptive=True, seed=11)
        scenarios.append({
            "name": name,
            "config": cfg.__dict__,
            "results": compare(cfg),
        })
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(scenarios, f, ensure_ascii=False, indent=2)
    for sc in scenarios:
        print(f"== {sc['name']} ==")
        for r in sc["results"]:
            print(f"  {r['policy']:<20} GPU 利用率 {r['gpu_util']*100:5.1f}%  "
                  f"吞吐 {r['throughput']:6.1f} clips/s  用时 {r['makespan_s']}s")
    print("written", OUT)


if __name__ == "__main__":
    main()
