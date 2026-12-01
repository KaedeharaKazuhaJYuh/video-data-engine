# VDEF · 面向多模态视频预训练的 Clip 原生数据引擎

> 把数据的最小寻址单元，从“文件”下沉到“Clip”。

---

## 这是什么

VDEF 是一套面向视频多模态预训练的**数据引擎**参考实现与课题方案。它围绕“Clip（短时序片段）”重新组织存储、索引、更新与调度：

- **Clip 原生容器**：元数据与载荷分离，按 Clip / Track 粒度寻址，读一个片段只触碰所需字节；
- **毫秒级局部更新**：改标签只写一条 WAL + 原子切换版本；换内容用写时复制追加，不重写整文件；
- **MVCC 快照**：训练任务持有稳定版本，清洗与标注持续更新，刷库不停训、不脏读；
- **存算协同调度**：预取窗口随消费速率自适应，抑制 IO 阻塞与 GPU 空转；
- **增量数据闭环**：Dataset View + diff + 血缘，把筛选、更新、训练串成一条链路。

本仓库既是**课题交付物**（申报书、技术方案、评测方案、答辩材料），也是一个**可运行的参考实现**（Python，单机）。

---

## 快速开始

要求：Python 3.10+，无需第三方依赖。

```bash
cd prototype

# 1) 跑单元测试
python -m unittest discover -s tests -v

# 2) 生成演示数据集并读取
python -m vde.cli gen ./demo --videos 4 --clips-per-video 8
python -m vde.cli info ./demo
python -m vde.cli read ./demo --clip c00000003 --track text

# 3) 毫秒级属性更新 + 检索
python -m vde.cli update ./demo --clip c00000003 --set label=cat
python -m vde.cli find ./demo --tag label:cat

# 4) 基准测试
python -m vde.bench --root .bench-data --videos 16 --clips-per-video 16

# 5) 调度仿真
python bench/run_scheduler.py
```

---

## 原型实测（本机 Windows，256 Clip ≈ 72.5 MiB）

| 操作 | VDEF 平均耗时 | 同粒度基线平均耗时 | 整文件参考 |
| --- | ---: | ---: | ---: |
| 随机读 | 0.318 ms | 偏移读取 0.256 ms | 整文件扫描 19.046 ms |
| 属性更新 | 3.994 ms | SQLite WAL/FULL 0.590 ms | 整文件复制 47.027 ms |

随机读使用同一批 Clip，双方每次打开文件并读取 256 KiB。VDEF 额外验证 CRC。SQLite 与 VDEF 都逐条提交同一批标签更新。整文件列用于展示全文件访问的开销；读写放大倍数取决于这种访问方式。基准的 `--root` 下每次创建新的 `run-*` 子目录。

在相同 worker 数、输入时延序列和 64 Clip 预取上限下，平稳 IO 的固定与自适应流水线均为 200.5 clips/s；5% 长尾 IO 下分别为 199.6 和 195.3 clips/s。数据来自离散事件仿真，衡量的是模拟吞吐。

---

## 仓库结构

```
video-data-engine/
├── README.md                     # 本文件
├── LICENSE                       # MIT
├── docs/
│   ├── 01-课题申报书.docx         # 正式申报书（Word）
│   ├── 01-课题申报书.pdf          # 申报书 PDF（便于直接发送）
│   ├── 01-课题申报书.md           # 同内容 Markdown
│   ├── 02-技术方案.md             # 数据模型 / 格式 / 读写 / 索引 / 调度
│   ├── 03-评测方案.md             # 指标、实验矩阵、原型实测
│   ├── 04-答辩要点.md             # 3 分钟陈述稿 + 20 个高频问答
│   ├── 05-交付说明.md             # 如何提交到 Gitee
│   └── assets/                    # 架构图、布局图、更新路径图
├── prototype/
│   ├── vde/                       # 引擎参考实现
│   │   ├── engine.py              # 容器、WAL、COW、MVCC、GC
│   │   ├── scheduler.py           # 存算协同调度仿真
│   │   ├── bench.py               # 微基准
│   │   └── cli.py                 # 命令行
│   ├── tests/                     # 17 项单元测试
│   └── bench/                     # 基准与调度结果 JSON
├── slides/                        # 答辩 PPT（pptx + pdf）
└── scripts/                       # 文档构建、配图、Gitee 发布脚本
```

---

## 设计一页纸

```
训练 / 清洗 / 检索
        │  快照读、增量 diff
┌───────▼─────────────────────────────┐
│ Dataset View · MVCC                 │
│ 多维索引（主键/标签/时间/向量）      │
│ 存算协同调度（预取/背压/优先级）     │
└───────┬─────────────────────────────┘
        │  extent 寻址
┌───────▼─────────────────────────────┐
│ Manifest + WAL + Catalog            │
│ Segment（append-only）· COW · GC     │
└───────┬─────────────────────────────┘
        │
   NVMe / 3FS / 对象存储
```

![总体架构](docs/assets/architecture.png)

---

## 原型能力边界

| 能力 | 状态 |
| --- | --- |
| Clip/Track 粒度读写、CRC 校验 | ✅ |
| WAL 属性更新、Manifest 原子提交、崩溃重放 | ✅ |
| COW 内容替换、引用回收、compact | ✅ |
| MVCC 快照与快照隔离 | ✅ |
| 标签 / 视频 / 时间检索 | ✅ |
| 向量索引、混合过滤 | ⏳ 设计中 |
| 分布式元数据、对象存储、异构算子 | ⏳ 设计中 |
| 调度策略 | ✅ 仿真验证 |

---

原型按单 Engine 实例使用。同一数据目录应由一个 Engine 实例管理；多进程读写和跨实例快照协调属于后续工作。持有快照期间，`compact()` 会拒绝运行，待快照释放后可重试。写入遇到 I/O 错误时，应重新打开数据集完成恢复，再继续写入。Dataset View 的版本 diff、血缘及真实训练接入仍处于设计阶段。

## 路线图

- **M1–M6**：格式冻结、单机原型、基准框架（当前）
- **M7–M12**：Rust 重写关键路径、分布式元数据、MVCC 压测
- **M13–M18**：向量检索、异构算子 DAG、训练框架接入
- **M19–M24**：对象存储与冷热分层、评测、开源

---

## 参与与许可

欢迎 issue / PR。代码与文档以 [MIT](LICENSE) 协议开放。

