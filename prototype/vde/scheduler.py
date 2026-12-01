"""存算协同调度仿真（discrete-event simulation）.

真实系统中，"解码 → Tokenize → 训练消费"是一条跨 CPU/GPU/NPU 的流水线：
存储侧按 Clip 供给数据，算力侧按批次消费。若预取策略与消费速率不匹配，
就会出现 IO 阻塞（队列打满）或算力空转（GPU 等数据）。

本模块用离散事件仿真对比三种调度策略：

* ``serial``   —— 读一个、算一个（无预取，最保守）；
* ``batch``    —— 固定批次屏障：IO 全部完成后再计算，批次之间不重叠；
* ``pipeline`` —— 连续预取 + 有界缓冲 + 背压，可选 AIMD 自适应窗口。

仿真参数（IO/GPU 服务时间、并发度、抖动）均可配置，结果用于方案论证，
不代表特定硬件的绝对性能。
"""

from __future__ import annotations

import heapq
import math
import random
from dataclasses import dataclass, replace
from typing import Dict, List


@dataclass
class SimConfig:
    clips: int = 4000
    io_workers: int = 6
    gpu_workers: int = 2
    io_mean_ms: float = 8.0
    gpu_mean_ms: float = 10.0
    io_cv: float = 0.35
    gpu_cv: float = 0.15
    io_spike_pct: float = 0.0     # 慢盘/长尾请求占比
    io_spike_factor: float = 8.0
    batch: int = 64
    window: int = 64
    adaptive: bool = True
    seed: int = 7


def _lognormal(rng: random.Random, mean: float, cv: float) -> float:
    sigma2 = math.log(1.0 + cv * cv)
    mu = math.log(mean) - sigma2 / 2.0
    return rng.lognormvariate(mu, math.sqrt(sigma2))


def _sample_io(rng: random.Random, cfg: SimConfig) -> float:
    d = _lognormal(rng, cfg.io_mean_ms, cfg.io_cv)
    if cfg.io_spike_pct and rng.random() < cfg.io_spike_pct:
        d *= cfg.io_spike_factor
    return max(0.2, d)


def _stage_makespan(durations: List[float], workers: int) -> float:
    """固定并发度下，按顺序把作业分配给最早空闲的 worker。"""
    free = [0.0] * max(1, workers)
    for d in durations:
        i = min(range(len(free)), key=lambda k: free[k])
        free[i] += d
    return max(free) if free else 0.0


def simulate(cfg: SimConfig, policy: str = "pipeline") -> Dict[str, float]:
    if policy not in ("serial", "batch", "pipeline"):
        raise ValueError(policy)
    rng = random.Random(cfg.seed)
    io = [_sample_io(rng, cfg) for _ in range(cfg.clips)]
    gpu = [_lognormal(rng, cfg.gpu_mean_ms, cfg.gpu_cv) for _ in range(cfg.clips)]
    gpu_total = sum(gpu)
    io_total = sum(io)

    if policy == "serial":
        makespan = io_total + gpu_total
        return {"policy": policy, "makespan_ms": makespan, "gpu_util": gpu_total / makespan,
                "io_util": io_total / (makespan * cfg.io_workers),
                "throughput": cfg.clips / (makespan / 1000.0), "window_avg": 1.0}

    if policy == "batch":
        makespan = 0.0
        for start in range(0, cfg.clips, cfg.batch):
            makespan += _stage_makespan(io[start:start + cfg.batch], cfg.io_workers)
            makespan += _stage_makespan(gpu[start:start + cfg.batch], cfg.gpu_workers)
        return {"policy": policy, "makespan_ms": makespan,
                "gpu_util": gpu_total / (makespan * cfg.gpu_workers),
                "io_util": io_total / (makespan * cfg.io_workers),
                "throughput": cfg.clips / (makespan / 1000.0), "window_avg": float(cfg.batch)}

    # ------------------------------------------------------------ pipeline
    window = min(8, cfg.window) if cfg.adaptive else cfg.window
    buffer: List[int] = []
    inflight = 0
    nxt = 0
    done = 0
    now = 0.0
    events: List[tuple] = []          # (time, seq, kind, idx)
    seq = 0
    gpu_free: List[float] = [0.0] * cfg.gpu_workers
    gpu_busy = 0.0
    window_sum = 0.0
    window_ticks = 0

    def dispatch_io(t: float) -> None:
        nonlocal nxt, inflight, seq
        while nxt < cfg.clips and inflight < cfg.io_workers and (len(buffer) + inflight) < window:
            idx = nxt
            nxt += 1
            inflight += 1
            seq += 1
            heapq.heappush(events, (t + io[idx], seq, "io", idx))

    def dispatch_gpu(t: float) -> None:
        nonlocal seq, gpu_busy
        while buffer and any(x <= t for x in gpu_free):
            idx = buffer.pop(0)
            k = min(range(len(gpu_free)), key=lambda i: gpu_free[i])
            gpu_free[k] = t + gpu[idx]
            gpu_busy += gpu[idx]
            seq += 1
            heapq.heappush(events, (t + gpu[idx], seq, "gpu", idx))

    dispatch_io(0.0)
    while events:
        t, _, kind, idx = heapq.heappop(events)
        now = t
        if kind == "io":
            inflight -= 1
            buffer.append(idx)
            if cfg.adaptive and len(buffer) <= 1:
                window = min(cfg.window, max(window + 1, int(window * 1.5)))
            dispatch_gpu(t)
            dispatch_io(t)
        else:
            done += 1
            dispatch_gpu(t)
            dispatch_io(t)
            if cfg.adaptive and len(buffer) > window * 0.8:
                window = max(1, int(window * 0.9))
        window_sum += window
        window_ticks += 1
        if not events and done < cfg.clips:
            break

    return {
        "policy": "pipeline-adaptive" if cfg.adaptive else "pipeline",
        "makespan_ms": now,
        "gpu_util": gpu_busy / (now * cfg.gpu_workers) if now else 0.0,
        "io_util": min(1.0, io_total / (now * cfg.io_workers)) if now else 0.0,
        "throughput": cfg.clips / (now / 1000.0) if now else 0.0,
        "window_avg": (window_sum / window_ticks) if window_ticks else window,
    }


def compare(cfg: SimConfig) -> List[Dict[str, float]]:
    out = [
        simulate(cfg, "serial"),
        simulate(cfg, "batch"),
        simulate(replace(cfg, adaptive=False), "pipeline"),
        simulate(replace(cfg, adaptive=True), "pipeline"),
    ]
    for r in out:
        r["gpu_util"] = round(r["gpu_util"], 4)
        r["io_util"] = round(r["io_util"], 4)
        r["makespan_s"] = round(r["makespan_ms"] / 1000.0, 2)
        r["throughput"] = round(r["throughput"], 1)
        r["window_avg"] = round(r["window_avg"], 1)
        r.pop("makespan_ms", None)
    return out
