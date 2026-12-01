# VDEF · Clip 原生视频数据引擎

VDEF 是一个面向多模态视频数据的单机 Python 存储原型。它将视频片段（Clip）作为寻址单位，把视频、音频、文本等 Track 分开存储，让调用方按需读取载荷，并在保留旧快照的同时更新标签或替换 Track。

## 快速开始

运行环境为 Python 3.10+，核心原型仅使用标准库。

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

`gen` 生成合成载荷，用于演示存储和索引行为。命令请在 `prototype/` 下运行。

## 存储与一致性

- **按 Track 读取**。Catalog 保存 Track 在 Segment 中的偏移与长度，读取时校验载荷 CRC。
- **局部更新**。标签变更写入 WAL，Track 替换通过写时复制追加新载荷。Manifest 记录提交版本。
- **快照和回收**。快照保留创建时的元数据与载荷引用。压缩会重写存活载荷，须等当前 Engine 的快照全部释放后再执行。
- **恢复检查**。重开时校验已提交的 WAL 版本是否连续，清理未提交尾部，并报告缺失的已提交记录。

原型按单 Engine 实例管理一个数据目录。跨进程读写协调、持久版本的 diff、血缘追踪和真实训练流水线属于后续工作。

## 复现实验

```bash
python -m vde.bench --root .bench-data --videos 16 --clips-per-video 16
python bench/run_scheduler.py
```

存储基准在 `--root` 下为每次运行创建独立子目录。调度脚本将结果写到 `bench/scheduler_results.json`。

| 操作 | VDEF 平均耗时 | 同粒度对照 |
| --- | ---: | ---: |
| 随机读取 256 KiB | 0.318 ms | 直接偏移读取 0.256 ms |
| 属性更新并逐条提交 | 3.994 ms | SQLite WAL/FULL 0.590 ms |

数据来自 Windows 上的 256 Clip 合成测试。VDEF 读取额外执行 CRC 校验。当前样本中，同粒度直接读和 SQLite 分别更快。固定与自适应窗口流水线的对照来自离散事件仿真，结果衡量模拟吞吐。

## 代码与文档

| 路径 | 用途 |
| --- | --- |
| `prototype/vde/` | 存储引擎、CLI、基准与调度仿真 |
| `prototype/tests/` | 存储行为与恢复回归测试 |
| `prototype/bench/` | 基准结果与调度实验脚本 |
| [技术方案](docs/02-技术方案.md) | 数据格式、读写路径与扩展设计 |
| [评测方案](docs/03-评测方案.md) | 指标、工作负载与实验设计 |

项目采用 [MIT 许可](LICENSE)。
