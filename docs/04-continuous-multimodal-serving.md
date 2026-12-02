# 持续更新视频训练数据的一致、多模态低开销访问设计

## 问题定义

训练期间，数据集仍会接收新视频、修正标签、替换解码产物或增加音频/文本 Track。训练任务需要一份明确的数据版本；同一 Clip 的视频、音频、时间戳和属性必须来自同一次提交，并按同一时间轴对齐。更新必须继续进入数据集，但不能让训练批次混用新旧版本，也不能因全局锁和全量 Compaction 让 GPU 等数据。

本设计针对单机多进程训练与持续 ingest/标注更新。多机多写者和对象存储事务暂不纳入原型承诺。

## 目标服务契约

1. **任务级快照**：每个训练 epoch 或明确刷新点 pin 一个 dataset_version。整个 epoch 只读该版本；新提交在下一次切换时可见。
2. **Clip 级原子可见性**：一个 Clip 的视频、音频、文本和属性在同一 WAL/Manifest 事务中发布。未完成上传或解码的 Track 不进入 Catalog。
3. **时间轴明确**：时间戳使用整数 tick 加显式 timebase，保留原视频 PTS/DTS 和音频 sample index；映射到 Clip 时间轴时存储 offset/trim/pad 规则。禁止只用浮点秒作为唯一事实来源。
4. **读写隔离**：writer 追加新 Segment 和 WAL；reader 通过版本化不可变 Catalog 和 Reader Pin 读。发布时仅短暂切换根版本指针。
5. **有界后台维护**：Compaction 以 Segment/字节预算分批推进，只改写选中的旧 Segment；并发写入继续落到新 Segment。每批提交后保存进度和 Manifest 版本，崩溃后从已提交版本重试。
6. **有界预取与回压**：DataLoader worker 只提交 extent 读取请求；按 batch 合并相邻读取，prefetch 深度受主机内存、GPU 空闲和队列水位约束。GPU 无法消费时收缩预取。

PyTorch DataLoader 支持多进程 worker、预取和 persistent workers；因此 Dataset 应在 worker 启动后惰性打开只读句柄，并固定版本，而不是让每个样本反复创建进程或复制 Catalog。参见 [PyTorch DataLoader 文档](https://docs.pytorch.org/docs/stable/data.html)。

## 建议的数据路径

### 写入侧

1. FFmpeg demux/decode 时保留 stream timebase、frame PTS、audio start PTS 和 sample rate。
2. 对一个视频生成 frame/audio/text Tracks，先写临时文件或未发布 Segment。
3. 完成 checksum、样本数、时间范围和跨模态校验。
4. 原子提交 extent 元数据和数据集版本；任何失败都不发布半个 Clip。
5. ingest 与 annotation 分开排队，避免大视频解码占满 metadata commit 临界区。

FFmpeg 时间戳以各自 stream timebase 表达，可能有不连续或重映射；摄取层应保留原值和转换记录。参见 [FFmpeg 文档](https://ffmpeg.org/ffmpeg.html) 和 [ffprobe 文档](https://www.ffmpeg.org/ffprobe-all.html)。

### 读取侧

1. 训练启动时申请快照 token：manifest_version、catalog_path、segment_map。
2. sampler 产出 Clip ID；batch collate 按 Segment ID 和 offset 排序、合并相邻 extent，减少随机 seek。
3. worker 使用 pread 或独立文件句柄读取，不共享可变 seek 指针；验证 chunk header/CRC 后返回 byte tensor 或解码 tensor。
4. 统一输出 frame PTS、audio sample interval、text span、属性及版本号，collate 检查所有 Track 属于同一 Clip 和 snapshot。
5. 训练进程记录 batch wait、decode、H2D、GPU idle 时间；达到 epoch 边界后再刷新版本。

### Compaction 与回收

- 后台维护按“候选 Segment 集合 + 输入 Manifest 版本”启动。Segment 选择按 dead/live bytes、读取热度和 pinned-reader 年龄排序。
- 只复制一个预算批次；发布时以事务方式替换该批次 extent，合并期间到达的写入增量，未选择的 Segment 保持原样。
- 每批提交记录 compaction generation、输入版本、输出 Segment 和完成游标。重启时验证 generation 后继续；过时输出作为 orphan 清理。
- 旧 Segment 只有在所有 reader/snapshot/compaction pin 归零且新 Manifest 持久化后才回收。
- 对长时间 pin 的训练任务设告警和空间预算；不强制删除仍被读取的文件。

Delta Lake 的并发协议采用写入新文件、检查并发布新版本的思路；冲突取决于读写触及的数据文件。这里借鉴按影响范围检查并提交，不照搬其表格/对象存储实现。参见 [Delta Lake concurrency control](https://docs.delta.io/concurrency-control/)。

## 可验证研究假设

- **H1 一致性**：持续 ingest 和标签更新时，训练 epoch 内没有跨版本 Clip，也没有视频、音频、文本错配。
- **H2 低开销读取**：按 Segment 批读取与有界预取能降低 P95/P99 batch wait 和 GPU idle，相比逐 Track 随机打开文件更明显。
- **H3 维护不饥饿**：Compaction 在持续写入负载下仍以有界批次推进，写入延迟不会因整库重启复制而不断放大。
- **H4 有场景优势**：优势可能来自多 Track 一致读取、可更新索引或多版本训练访问；纯随机属性读写并无已证实优势。已有 1K Clip 合成并发测试中 SQLite 吞吐高于 VDEF，因此不预设 VDEF 普遍更快。

## 实验设计

| 维度 | 配置 |
| --- | --- |
| 数据规模 | 1K / 10K / 100K Clip；再加 1 小时以上真实视频与真实训练集 |
| 训练负载 | 顺序 epoch、随机 Clip、固定比例多 Track、重复采样/困难样本采样 |
| 更新负载 | 新增视频、属性修订、音频/文本补录、Track 替换；训练时持续发生 |
| 并发 | 1/4/8/16 reader worker；1 writer 起步；再测多个训练任务 |
| 对照 | 同机 VDEF、SQLite；Lance keyed read 单列；WebDataset 顺序流单列 |
| 持久性 | VDEF sync + WAL/Manifest；SQLite WAL FULL；记录确切提交边界 |
| 重复 | 每配置至少 5 次独立重复；固定 seed/trace；轮换后端顺序；报告中位数、P50/P95/P99 和离散度 |
| 指标 | sample/s、batch wait P50/P95/P99、CPU decode、GPU idle、H2D、RSS、提交延迟、Compaction 落后字节和 pin 年龄 |
| 正确性 | snapshot 版本校验、跨模态 PTS/样本边界校验、故障注入、更新后逐 epoch 读取结果 |

先用合成数据验证隔离、维护推进和并发曲线；再在授权真实视频集和 GPU 上运行训练。报告 codec、分辨率、帧率、音频采样率、GPU、解码方式、驱动/CUDA/PyTorch/FFmpeg 版本。没有该环境时只报告合成与 CPU DataLoader 结果，不推断 GPU 吞吐。

## 当前实现与缺口

当前原型提供 WAL/Manifest、Snapshot、Reader Pin、FFmpeg 时间轴信息、PyTorch Dataset 和合成吞吐基准。本轮增加 Compaction 源 Segment Pin 与并发更新合并实现及回归用例。它还不是按字节游标推进的多批次持久 Compaction；真正做到有界增量维护，还需 per-Segment generation、已提交游标和恢复测试。

当前 CI 只有 GitHub runner 和合成媒体，没有授权真实训练语料或 GPU 实测环境。因此真实语料/GPU 训练和 GPU idle/吞吐仍是未完成实验，不记录虚构结论。

## 参考资料

- PyTorch, [torch.utils.data / DataLoader](https://docs.pytorch.org/docs/stable/data.html)
- FFmpeg, [ffmpeg manual](https://ffmpeg.org/ffmpeg.html); [ffprobe manual](https://www.ffmpeg.org/ffprobe-all.html)
- Delta Lake, [Concurrency control](https://docs.delta.io/concurrency-control/)
