"""生成方案配图：总体架构、存储布局、更新路径对比。

用法：python scripts/make_figures.py
输出：docs/assets/*.png
依赖：Pillow（DSH 运行时自带）
"""

from __future__ import annotations

import os
from typing import Iterable, Tuple

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "docs", "assets")
os.makedirs(ASSETS, exist_ok=True)

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
]

INK = (30, 41, 59)
MUTED = (100, 116, 139)
BG = (247, 249, 252)
WHITE = (255, 255, 255)
BLUE = (37, 99, 235)
BLUE_D = (30, 58, 138)
ORANGE = (234, 88, 12)
GREEN = (22, 163, 74)
PURPLE = (124, 58, 237)
SLATE = (51, 65, 85)


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    for path in ([FONT_CANDIDATES[1]] if bold else []) + FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def text_size(draw: ImageDraw.ImageDraw, txt: str, f) -> Tuple[int, int]:
    box = draw.textbbox((0, 0), txt, font=f)
    return box[2] - box[0], box[3] - box[1]


def rounded(draw, xy, radius, fill, outline=None, width=2):
    draw.rounded_rectangle(xy, radius=radius, fill=fill, outline=outline, width=width)


def box(draw, xy, title, subtitle="", fill=WHITE, outline=BLUE, title_color=INK,
        sub_color=MUTED, title_size=30, sub_size=19, radius=16, pad=14):
    rounded(draw, xy, radius, fill, outline, 2)
    x0, y0, x1, y1 = xy
    ft = font(title_size, bold=True)
    fs = font(sub_size)
    lines = _wrap(draw, subtitle, fs, x1 - x0 - 2 * pad) if subtitle else []
    th = text_size(draw, title, ft)[1]
    sh = sum(text_size(draw, ln, fs)[1] + 6 for ln in lines)
    total = th + (10 + sh if lines else 0)
    ty = y0 + (y1 - y0 - total) / 2
    tw = text_size(draw, title, ft)[0]
    draw.text(((x0 + x1 - tw) / 2, ty), title, font=ft, fill=title_color)
    cy = ty + th + 10
    for ln in lines:
        w = text_size(draw, ln, fs)[0]
        draw.text(((x0 + x1 - w) / 2, cy), ln, font=fs, fill=sub_color)
        cy += text_size(draw, ln, fs)[1] + 6


def _wrap(draw, text: str, f, max_w: int) -> Iterable[str]:
    lines, cur = [], ""
    for ch in text:
        if ch == "\n":
            lines.append(cur)
            cur = ""
            continue
        if text_size(draw, cur + ch, f)[0] > max_w and cur:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines


def arrow(draw, p1, p2, color=SLATE, width=4, head=14):
    draw.line([p1, p2], fill=color, width=width)
    import math
    ang = math.atan2(p2[1] - p1[1], p2[0] - p1[0])
    left = (p2[0] - head * math.cos(ang) + head * 0.55 * math.sin(ang),
            p2[1] - head * math.sin(ang) - head * 0.55 * math.cos(ang))
    right = (p2[0] - head * math.cos(ang) - head * 0.55 * math.sin(ang),
             p2[1] - head * math.sin(ang) + head * 0.55 * math.cos(ang))
    draw.polygon([p2, left, right], fill=color)


def band(draw, xy, label, color):
    x0, y0, x1, y1 = xy
    rounded(draw, xy, 18, (255, 255, 255), (226, 232, 240), 2)
    f = font(21, bold=True)
    draw.text((x0 + 18, y0 + 12), label, font=f, fill=color)


def fig_architecture() -> str:
    W, H = 1800, 1180
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((60, 40), "VDEF 视频多模态数据引擎 · 总体架构", font=font(44, bold=True), fill=INK)
    d.text((60, 104), "Clip 原生存储  ·  毫秒级局部更新  ·  存算协同调度  ·  训练消费闭环",
           font=font(24), fill=MUTED)

    # 应用层
    band(d, (60, 160, 1740, 390), "应用层 / Consumers", BLUE_D)
    box(d, (100, 215, 640, 355), "预训练框架", "PyTorch / DeepSpeed 按批次消费 Clip", WHITE, BLUE)
    box(d, (690, 215, 1230, 355), "数据清洗 / 标注流水线", "负样本剔除、属性修正、增量入库", WHITE, BLUE)
    box(d, (1280, 215, 1700, 355), "多模态检索服务", "标签 / 向量 / 时间多维召回", WHITE, BLUE)

    # 引擎层
    band(d, (60, 420, 1740, 800), "数据引擎层 / VDEF Core", BLUE_D)
    box(d, (100, 475, 880, 620), "Dataset View 与 MVCC 快照",
        "训练持有稳定版本，清洗更新不打断消费", WHITE, PURPLE)
    box(d, (920, 475, 1700, 620), "多维索引",
        "Clip 主键 / 标签倒排 / 时间轴 / 向量索引", WHITE, PURPLE)
    box(d, (100, 650, 880, 775), "存算协同调度器",
        "优先级队列 · 背压 · deadline 感知 · 异构算子编排", WHITE, PURPLE)
    box(d, (920, 650, 1700, 775), "预取 / 缓存 / 批聚合",
        "窗口自适应 · IO 合并 · 零拷贝直读", WHITE, PURPLE)

    # 存储层
    band(d, (60, 830, 1740, 1110), "Clip 原生存储层 / VDEF Store", BLUE_D)
    box(d, (100, 885, 560, 1050), "元数据目录", "MANIFEST + WAL + Catalog", WHITE, GREEN, sub_size=18)
    box(d, (600, 885, 1060, 1050), "Chunk Store", "定长 Segment · COW 追加写", WHITE, GREEN, sub_size=18)
    box(d, (1100, 885, 1370, 1050), "GC / 压缩", "标记清理 · 空间回收", WHITE, GREEN, sub_size=18)
    box(d, (1410, 885, 1700, 1050), "校验与恢复", "CRC · 崩溃重放", WHITE, GREEN, sub_size=18)

    # 底部资源层
    rounded(d, (60, 1110, 1740, 1160), 12, (226, 232, 240))
    d.text((90, 1122), "异构算力：CPU（解码 / Tokenize）    GPU（训练 / 特征）    NPU（推理 / 编码）    本地 NVMe / 分布式对象存储",
           font=font(20), fill=SLATE)

    # 箭头
    arrow(d, (900, 392), (900, 420), BLUE, 5)
    arrow(d, (900, 802), (900, 830), BLUE, 5)
    d.text((920, 396), "读 / 写", font=font(18), fill=MUTED)

    out = os.path.join(ASSETS, "architecture.png")
    img.save(out, optimize=True)
    return out


def fig_layout() -> str:
    W, H = 1800, 950
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((60, 40), "Clip 原生容器：元数据与载荷分离", font=font(40, bold=True), fill=INK)

    # 左侧 catalog
    rounded(d, (60, 170, 520, 720), 18, WHITE, (226, 232, 240), 2)
    d.text((90, 195), "Catalog / Manifest", font=font(28, bold=True), fill=BLUE_D)
    rows = [
        ("clip_id", "→ 视频、时间区间"),
        ("tracks", "→ 每个模态的 extent"),
        ("attrs", "→ 标签、质量分、状态"),
        ("version", "→ 原子提交的版本号"),
        ("segments", "→ 物理段文件列表"),
    ]
    y = 250
    for k, v in rows:
        d.text((90, y), k, font=font(22, bold=True), fill=INK)
        d.text((90, y + 32), v, font=font(20), fill=MUTED)
        y += 90

    # 右侧 segment
    x0, y0, x1 = 620, 200, 1720
    d.text((x0, 165), "Segment 文件（append-only，定长分片）", font=font(24, bold=True), fill=INK)
    ch = 120
    cols = [
        ("Chunk Hdr\n12B", (226, 232, 240)),
        ("Video payload\n256KB", (191, 219, 254)),
        ("Chunk Hdr", (226, 232, 240)),
        ("Audio payload\n32KB", (187, 247, 208)),
        ("Chunk Hdr", (226, 232, 240)),
        ("Text payload\n2KB", (254, 215, 170)),
        ("Chunk Hdr", (226, 232, 240)),
        ("…", (241, 245, 249)),
    ]
    widths = [110, 240, 100, 190, 100, 150, 110, 100]
    x = x0
    for (label, color), w in zip(cols, widths):
        d.rectangle((x, y0, x + w, y0 + ch), fill=color, outline=(203, 213, 225))
        lines = label.split("\n")
        ty = y0 + 24
        for ln in lines:
            tw = text_size(d, ln, font(16))[0]
            d.text((x + (w - tw) / 2, ty), ln, font=font(16), fill=SLATE)
            ty += 26
        x += w

    # 读取路径
    arrow(d, (990, 380), (990, 470), BLUE, 5)
    rounded(d, (620, 480, 1160, 650), 16, (239, 246, 255), BLUE, 2)
    d.text((650, 505), "按 extent 直读", font=font(26, bold=True), fill=BLUE_D)
    d.text((650, 550), "seek → 读 1 个 payload → CRC 校验", font=font(21), fill=SLATE)
    d.text((650, 590), "仅 256 KiB，无整文件扫描", font=font(21), fill=GREEN)

    rounded(d, (1200, 480, 1720, 650), 16, (254, 242, 242), (239, 68, 68), 2)
    d.text((1230, 505), "传统大文件", font=font(26, bold=True), fill=(185, 28, 28))
    d.text((1230, 550), "无内部索引 → 整文件读取 / 全量解封装", font=font(21), fill=SLATE)
    d.text((1230, 590), "GB 级无效 IO", font=font(21), fill=(185, 28, 28))

    # 底部说明
    rounded(d, (60, 690, 1720, 830), 16, WHITE, (226, 232, 240), 2)
    d.text((90, 712), "关键点：Clip 是寻址与更新的最小单元；元数据与载荷解耦后，"
                      "标签修正只写 KB 级元数据，内容替换只追加新 extent。",
           font=font(21), fill=SLATE)

    out = os.path.join(ASSETS, "layout.png")
    img.save(out, optimize=True)
    return out


def fig_update() -> str:
    W, H = 1800, 820
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((60, 40), "一次“标签修正”的写入路径对比", font=font(40, bold=True), fill=INK)

    # 左：传统
    rounded(d, (60, 150, 870, 730), 20, WHITE, (239, 68, 68), 3)
    d.text((90, 175), "传统方案：整文件重写", font=font(28, bold=True), fill=(185, 28, 28))
    steps = ["读出 GB 级源文件", "全量解码 / 重新封装", "写回整文件（临时副本）", "删除旧文件、刷库"]
    y = 250
    for i, s in enumerate(steps, 1):
        d.ellipse((100, y, 138, y + 38), fill=(254, 226, 226))
        d.text((110, y + 8), str(i), font=font(20, bold=True), fill=(185, 28, 28))
        d.text((155, y + 6), s, font=font(24), fill=INK)
        y += 70
    rounded(d, (95, 570, 835, 700), 12, (254, 242, 242))
    d.text((120, 590), "写入量：≈ 原文件大小（GB 级）", font=font(24, bold=True), fill=(185, 28, 28))
    d.text((120, 630), "刷库窗口：秒 ~ 分钟；期间训练读到的版本不稳定", font=font(20), fill=SLATE)

    # 右：VDEF
    rounded(d, (930, 150, 1740, 730), 20, WHITE, GREEN, 3)
    d.text((960, 175), "VDEF：WAL + 原子提交", font=font(28, bold=True), fill=(21, 128, 61))
    steps2 = ["追加 1 条 WAL（约 200 B）", "fsync + 切换 MANIFEST 版本", "内存索引增量更新", "后台合并 / 压缩（可选）"]
    y = 250
    for i, s in enumerate(steps2, 1):
        d.ellipse((970, y, 1008, y + 38), fill=(220, 252, 231))
        d.text((980, y + 8), str(i), font=font(20, bold=True), fill=(21, 128, 61))
        d.text((1025, y + 6), s, font=font(24), fill=INK)
        y += 70
    rounded(d, (965, 570, 1705, 700), 12, (240, 253, 244))
    d.text((990, 590), "写入量：KB 级；延迟：毫秒级", font=font(24, bold=True), fill=(21, 128, 61))
    d.text((990, 630), "旧版本继续可读（MVCC），训练任务无感", font=font(20), fill=SLATE)

    out = os.path.join(ASSETS, "update-path.png")
    img.save(out, optimize=True)
    return out


def main() -> None:
    for fn in (fig_architecture, fig_layout, fig_update):
        print(fn())

    # 供 PPT 使用的去标题版本（避免与幻灯片标题重复）
    crops = [
        ("architecture.png", "architecture-slide.png", 0, 100, 1800, 1180),
        ("layout.png", "layout-slide.png", 0, 120, 1800, 845),
    ]
    for src, dst, left, top, right, bottom in crops:
        img = Image.open(os.path.join(ASSETS, src))
        img.crop((left, top, right, bottom)).save(os.path.join(ASSETS, dst), optimize=True)
        print(os.path.join(ASSETS, dst))


if __name__ == "__main__":
    main()
