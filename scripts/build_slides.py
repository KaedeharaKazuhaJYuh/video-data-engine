"""生成答辩 PPT（16:9）。

用法：python scripts/build_slides.py
输出：slides/VDEF-课题答辩.pptx
"""

from __future__ import annotations

import os

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION, XL_LABEL_POSITION
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "slides", "VDEF-课题答辩.pptx")

FONT = "微软雅黑"
INK = RGBColor(0x0F, 0x17, 0x2A)
NAVY = RGBColor(0x10, 0x2A, 0x43)
BLUE = RGBColor(0x25, 0x63, 0xEB)
CYAN = RGBColor(0x06, 0xB6, 0xD4)
ORANGE = RGBColor(0xEA, 0x58, 0x0C)
GREEN = RGBColor(0x16, 0xA3, 0x4A)
GRAY = RGBColor(0x64, 0x74, 0x8B)
LIGHT = RGBColor(0xF1, 0xF5, 0xF9)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
CARD = RGBColor(0xF8, 0xFA, 0xFC)

W, H = 13.333, 7.5


def set_font(run, size: float, bold: bool = False, color=INK, name: str = FONT) -> None:
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.name = name
    run.font.color.rgb = color
    rpr = run._r.get_or_add_rPr()
    ea = rpr.find(qn("a:ea"))
    if ea is None:
        ea = rpr.makeelement(qn("a:ea"), {})
        rpr.append(ea)
    ea.set("typeface", name)


def textbox(slide, x, y, w, h, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = box.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = 0
    tf.margin_right = 0
    tf.margin_top = 0
    tf.margin_bottom = 0
    tf.paragraphs[0].alignment = align
    return box


def add_text(slide, x, y, w, h, text: str, size: float, bold=False, color=INK,
             align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP, spacing=1.1,
             space_after=0):
    box = textbox(slide, x, y, w, h, align=align, anchor=anchor)
    lines = text.split("\n")
    for i, line in enumerate(lines):
        p = box.text_frame.paragraphs[0] if i == 0 else box.text_frame.add_paragraph()
        p.alignment = align
        p.line_spacing = spacing
        p.space_after = Pt(space_after)
        run = p.add_run()
        run.text = line
        set_font(run, size, bold, color)
    return box


def rect(slide, x, y, w, h, fill, line=None, radius=False, shadow=False):
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if radius else MSO_SHAPE.RECTANGLE
    shp = slide.shapes.add_shape(shape_type, Inches(x), Inches(y), Inches(w), Inches(h))
    shp.fill.solid()
    shp.fill.fore_color.rgb = fill
    if line is None:
        shp.line.fill.background()
    else:
        shp.line.color.rgb = line
        shp.line.width = Pt(1)
    if radius:
        shp.adjustments[0] = 0.08
    # 移除主题样式引用，避免渲染器回退到带阴影的默认效果
    for style in shp._element.findall(qn("p:style")):
        shp._element.remove(style)
    shp.shadow.inherit = False
    return shp


def slide_header(slide, title: str, kicker: str | None = None, dark: bool = False):
    color = WHITE if dark else INK
    if kicker:
        add_text(slide, 0.9, 0.45, 10, 0.3, kicker.upper(), 11, True,
                 CYAN if dark else BLUE)
        add_text(slide, 0.9, 0.7, 11.6, 0.7, title, 28, True, color)
    else:
        add_text(slide, 0.9, 0.55, 11.6, 0.7, title, 28, True, color)
    rect(slide, 0.9, 1.45, 0.9, 0.06, ORANGE)


def slide_footer(slide, page: int, dark: bool = False):
    color = RGBColor(0x94, 0xA3, 0xB8) if dark else GRAY
    add_text(slide, 0.9, 6.95, 6, 0.3, "VDEF · 视频多模态数据引擎", 9, False, color)
    add_text(slide, 11.4, 6.95, 1.0, 0.3, f"{page:02d}", 9, False, color, PP_ALIGN.RIGHT)


def new_slide(prs):
    return prs.slides.add_slide(prs.slide_layouts[6])


def card(slide, x, y, w, h, title, body, accent=BLUE, title_size=15, body_size=11.5):
    rect(slide, x, y, w, h, CARD, RGBColor(0xE2, 0xE8, 0xF0), radius=True)
    rect(slide, x, y, 0.06, h, accent)
    add_text(slide, x + 0.28, y + 0.22, w - 0.5, 0.4, title, title_size, True, INK)
    add_text(slide, x + 0.28, y + 0.72, w - 0.5, h - 0.9, body, body_size, False, GRAY, spacing=1.25)


# ------------------------------------------------------------------ slides
def cover(prs):
    s = new_slide(prs)
    rect(s, 0, 0, W, H, NAVY)
    rect(s, 0, 0, 0.18, H, ORANGE)
    add_text(s, 1.2, 1.35, 11, 0.4, "课 题 申 报 · 2 0 2 6", 13, True, CYAN)
    add_text(s, 1.2, 1.95, 11, 1.2, "面向多模态视频预训练的", 30, False, WHITE)
    add_text(s, 1.15, 2.65, 11.4, 1.4, "Clip 原生数据引擎", 54, True, WHITE)
    rect(s, 1.2, 4.15, 1.6, 0.08, ORANGE)
    add_text(s, 1.2, 4.45, 11, 0.9,
             "Clip-native storage  ·  millisecond updates  ·  storage-compute co-scheduling",
             14, False, RGBColor(0xC7, 0xD2, 0xE0))
    add_text(s, 1.2, 6.25, 11, 0.4, "汇报人：__________        单位：__________        2026 年 11 月",
             12, False, RGBColor(0x94, 0xA3, 0xB8))


def agenda(prs):
    s = new_slide(prs)
    slide_header(s, "汇报提纲", "agenda")
    items = [
        ("01", "背景与断点", "千亿规模、高频迭代下的四个结构性矛盾"),
        ("02", "目标与指标", "可量化、可验收的 24 个月目标"),
        ("03", "技术方案", "容器格式、局部更新、协同调度、数据闭环"),
        ("04", "实测与计划", "原型数据、进度、团队与预算"),
    ]
    y = 1.95
    for num, title, desc in items:
        add_text(s, 0.9, y, 0.9, 0.7, num, 30, True, RGBColor(0xC7, 0xD2, 0xE0))
        add_text(s, 1.75, y + 0.02, 4.6, 0.45, title, 20, True, INK)
        add_text(s, 1.75, y + 0.48, 7.0, 0.4, desc, 12, False, GRAY)
        rect(s, 0.9, y + 1.05, 11.6, 0.01, RGBColor(0xE2, 0xE8, 0xF0))
        y += 1.2
    slide_footer(s, 2)


def background(prs):
    s = new_slide(prs)
    slide_header(s, "视频成为多模态大模型的主战场", "01 · 背景")
    cards = [
        ("千亿级规模", "单条视频百 MB ~ GB\nClip 数量迈向 10¹¹\n存储吞吐与元数据检索承压", BLUE),
        ("高频数据迭代", "标签修正、负样本剔除\n伪标回流、课程重采样\n数据从只读变为“活数据”", ORANGE),
        ("异构流水线", "解码 → Tokenize → 增强 → 训练\nCPU / GPU / NPU 混合部署\n供给节奏难匹配", GREEN),
    ]
    x = 0.9
    for title, body, color in cards:
        card(s, x, 1.95, 3.65, 3.3, title, body, color, 18, 12.5)
        x += 3.95
    rect(s, 0.9, 5.65, 11.6, 0.9, RGBColor(0xEF, 0xF4, 0xFF), None, radius=True)
    add_text(s, 1.2, 5.85, 11.0, 0.5,
             "但数据供给仍停留在“文件时代”：整文件读取、整文件重写、各管一段的调度。",
             15, True, NAVY)
    slide_footer(s, 3)


def pain_points(prs):
    s = new_slide(prs)
    slide_header(s, "现有基础设施的四个断点", "01 · 背景")
    items = [
        ("① 存储是黑盒", "MP4 / tar / TFRecord 以整文件为语义单元，读 2 秒也要解封装更大范围，无效 IO 占比高。"),
        ("② 更新昂贵", "改一个标签触发 GB 级重写与重新封装；刷库窗口内版本不一致，训练只能停等。"),
        ("③ 调度僵化", "固定批次、固定并发，感知不到下游消费速率与上游 IO 抖动，IO 打满而 GPU 空转。"),
        ("④ 链路割裂", "清洗、标注、训练各维护副本与索引，缺少统一视图、增量 diff 与血缘。"),
    ]
    pos = [(0.9, 1.95), (6.85, 1.95), (0.9, 4.15), (6.85, 4.15)]
    for (title, body), (x, y) in zip(items, pos):
        rect(s, x, y, 5.6, 1.95, CARD, RGBColor(0xE2, 0xE8, 0xF0), radius=True)
        add_text(s, x + 0.3, y + 0.22, 5.0, 0.4, title, 17, True, NAVY)
        add_text(s, x + 0.3, y + 0.75, 5.05, 1.0, body, 11.5, False, GRAY, spacing=1.25)
    slide_footer(s, 4)


def goals(prs):
    s = new_slide(prs)
    slide_header(s, "目标：把数据供给从“搬运”变成“服务”", "02 · 目标")
    kpis = [
        ("≤ 5 ms", "单 Clip 随机读 P99\n256 KiB · NVMe", BLUE),
        ("≤ 10 ms", "属性更新 P99\n单次写入 ≤ 4 KiB", ORANGE),
        ("≥ 85%", "训练 GPU 利用率\n对比基线 +20pp", GREEN),
        ("-50%", "数据迭代周期\n清洗 → 重训", CYAN),
    ]
    x = 0.9
    for big, desc, color in kpis:
        rect(s, x, 1.95, 2.75, 2.3, CARD, RGBColor(0xE2, 0xE8, 0xF0), radius=True)
        rect(s, x, 1.95, 2.75, 0.07, color)
        add_text(s, x + 0.2, 2.2, 2.35, 0.8, big, 30, True, color)
        add_text(s, x + 0.2, 3.05, 2.35, 0.9, desc, 10.5, False, GRAY, spacing=1.2)
        x += 3.0
    add_text(s, 0.9, 4.55, 11.6, 0.35, "总体目标", 14, True, NAVY)
    add_text(s, 0.9, 4.95, 11.6, 1.2,
             "构建 Clip 原生、支持毫秒级局部更新、存算协同调度的视频多模态数据引擎；"
             "形成“格式规范 + 原型系统 + 评测基准”，在千亿级仿真与真实预训练任务上验证。",
             13, False, GRAY, spacing=1.35)
    rect(s, 0.9, 6.05, 11.6, 0.62, RGBColor(0x10, 0x2A, 0x43), None, radius=True)
    add_text(s, 1.2, 6.16, 11.0, 0.4,
             "24 个月  ·  500 万元  ·  12 人团队  ·  4 个阶段", 12, True, WHITE)
    slide_footer(s, 5)


def architecture(prs):
    s = new_slide(prs)
    slide_header(s, "总体架构：三层解耦", "03 · 方案")
    pic = s.shapes.add_picture(os.path.join(ROOT, "docs/assets/architecture-slide.png"),
                               Inches(0.55), Inches(1.62), height=Inches(4.95))
    x = 0.55 + pic.width / 914400 + 0.3
    bullets = [
        ("应用层", "训练框架 / 清洗流水线 / 检索服务"),
        ("引擎层", "MVCC 视图 · 多维索引 · 调度器 · 预取"),
        ("存储层", "Manifest + WAL + Segment · COW · GC"),
        ("底座", "本地 NVMe / 3FS / 对象存储，不重复造 FS"),
    ]
    y = 1.8
    for title, body in bullets:
        add_text(s, x, y, 12.9 - x, 0.35, title, 13, True, BLUE)
        add_text(s, x, y + 0.34, 12.9 - x, 0.6, body, 10.5, False, GRAY, spacing=1.2)
        y += 1.2
    slide_footer(s, 6)


def container(prs):
    s = new_slide(prs)
    slide_header(s, "Clip 原生容器：元数据与载荷分离", "03 · 方案")
    s.shapes.add_picture(os.path.join(ROOT, "docs/assets/layout-slide.png"),
                         Inches(1.05), Inches(1.8), width=Inches(11.2))
    slide_footer(s, 7)


def fast_read(prs):
    s = new_slide(prs)
    slide_header(s, "细粒度读：消除整文件扫描", "03 · 方案")
    add_text(s, 0.9, 1.8, 3.4, 0.4, "VDEF 随机读", 12, True, GRAY)
    add_text(s, 0.9, 2.1, 3.6, 1.0, "0.131 ms", 40, True, BLUE)
    add_text(s, 0.9, 3.1, 3.2, 0.4, "256 KiB / 次 · P95 0.173 ms", 10.5, False, GRAY)
    add_text(s, 5.2, 1.8, 3.4, 0.4, "整文件扫描", 12, True, GRAY)
    add_text(s, 5.2, 2.1, 3.6, 1.0, "19.97 ms", 40, True, ORANGE)
    add_text(s, 5.2, 3.1, 3.4, 0.4, "64 MiB / 次 · 读放大 256×", 10.5, False, GRAY)
    rect(s, 9.3, 1.85, 3.1, 1.75, RGBColor(0xEF, 0xF4, 0xFF), None, radius=True)
    add_text(s, 9.55, 2.05, 2.7, 0.4, "有效 IO 占比", 10.5, False, GRAY)
    add_text(s, 9.55, 2.45, 2.7, 0.8, "↑ 256×", 30, True, NAVY)
    rect(s, 0.9, 3.85, 11.55, 0.01, RGBColor(0xE2, 0xE8, 0xF0))
    points = [
        ("按 extent 定位", "主键 / 标签 / 时间索引命中 Clip，直接 seek 读取 payload，不解析其它轨道。"),
        ("只读所需 Track", "只要文本轨就只读文本 extent；解码器零拷贝直读，避免用户态搬运。"),
        ("合并与预读", "相邻 extent 合并为顺序读；按访问模式自适应预读窗口。"),
    ]
    y = 4.1
    for title, body in points:
        add_text(s, 0.9, y, 3.0, 0.35, title, 14, True, NAVY)
        add_text(s, 3.9, y + 0.02, 8.5, 0.6, body, 11.5, False, GRAY, spacing=1.2)
        y += 0.9
    slide_footer(s, 8)


def update_path(prs):
    s = new_slide(prs)
    slide_header(s, "毫秒级局部更新：WAL + 原子提交", "03 · 方案")
    s.shapes.add_picture(os.path.join(ROOT, "docs/assets/update-path.png"),
                         Inches(0.9), Inches(1.62), width=Inches(9.6))
    x = 10.65
    add_text(s, x, 1.75, 2.6, 0.35, "属性修正", 11, True, GRAY)
    add_text(s, x, 2.02, 2.6, 0.7, "2.8 ms", 30, True, GREEN)
    add_text(s, x, 2.62, 2.6, 0.3, "写入 0.8 KiB", 10, False, GRAY)
    add_text(s, x, 3.2, 2.6, 0.35, "整文件重写", 11, True, GRAY)
    add_text(s, x, 3.47, 2.6, 0.7, "27.8 ms", 26, True, ORANGE)
    add_text(s, x, 4.0, 2.6, 0.3, "写入 64 MiB", 10, False, GRAY)
    rect(s, 0.9, 6.0, 11.55, 0.62, RGBColor(0xEC, 0xFD, 0xF5), None, radius=True)
    add_text(s, 1.15, 6.12, 11.1, 0.4,
             "训练侧持有 MVCC 快照：刷库不停训、不脏读；旧版本在无读者后回收。",
             11.5, True, RGBColor(0x06, 0x5F, 0x46))
    slide_footer(s, 9)


def scheduling(prs):
    s = new_slide(prs)
    slide_header(s, "存算协同调度：让数据追着 GPU 跑", "03 · 方案")
    chart_data = CategoryChartData()
    chart_data.categories = ["串行", "固定批次", "流水线"]
    chart_data.add_series("平稳 IO", (55.8, 77.6, 100.0))
    chart_data.add_series("5% 长尾 IO", (47.7, 68.1, 99.9))
    gf = s.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(0.7), Inches(1.7),
                            Inches(7.7), Inches(4.55), chart_data)
    chart = gf.chart
    chart.has_legend = True
    chart.legend.position = XL_LEGEND_POSITION.BOTTOM
    chart.legend.include_in_layout = False
    chart.font.size = Pt(10)
    chart.font.name = FONT
    plot = chart.plots[0]
    plot.gap_width = 60
    plot.has_data_labels = True
    labels = plot.data_labels
    labels.number_format = '0.0"%"'
    labels.number_format_is_linked = False
    labels.position = XL_LABEL_POSITION.OUTSIDE_END
    labels.font.size = Pt(9)
    colors = [RGBColor(0x94, 0xA3, 0xB8), BLUE]
    for i, series in enumerate(plot.series):
        series.format.fill.solid()
        series.format.fill.fore_color.rgb = colors[i]
    chart.value_axis.minimum_scale = 0
    chart.value_axis.maximum_scale = 110
    chart.value_axis.has_major_gridlines = True
    chart.value_axis.major_gridlines.format.line.color.rgb = RGBColor(0xE2, 0xE8, 0xF0)
    chart.value_axis.tick_labels.font.size = Pt(9)
    chart.category_axis.tick_labels.font.size = Pt(10)

    add_text(s, 8.7, 1.8, 3.9, 0.35, "关键机制", 13, True, NAVY)
    points = [
        ("多级队列", "前台训练 / 预取 / 后台清洗，按 deadline 抢占"),
        ("背压", "缓冲水位约束预取深度，避免 IO 队列打满"),
        ("自适应窗口", "消费速率反馈，AIMD 调节预取并发"),
        ("异构算子", "解码 / Tokenize / 增强 / 训练统一编排"),
    ]
    y = 2.25
    for t, b in points:
        add_text(s, 8.7, y, 3.9, 0.3, t, 11.5, True, BLUE)
        add_text(s, 8.7, y + 0.3, 3.9, 0.55, b, 9.5, False, GRAY, spacing=1.15)
        y += 1.0
    add_text(s, 0.9, 6.55, 11.5, 0.3, "仿真：4000 Clip，IO 6 并发 / GPU 2 并发；真实目标 ≥ 85%", 9.5, False, GRAY)
    slide_footer(s, 10)


def loop(prs):
    s = new_slide(prs)
    slide_header(s, "数据闭环：筛选 → 更新 → 训练 → 反馈", "03 · 方案")
    steps = [
        ("清洗 / 筛选", "规则 + 模型打分\n负样本剔除、去重", BLUE),
        ("增量 diff", "add / remove / relabel\n版本化提交", CYAN),
        ("训练消费", "快照读 + 增量采样\n不中断、可复现", GREEN),
        ("反馈 / 血缘", "异常定位、标注回流\n脏数据反查", ORANGE),
    ]
    x = 0.75
    for title, body, color in steps:
        rect(s, x, 2.2, 2.75, 2.2, CARD, RGBColor(0xE2, 0xE8, 0xF0), radius=True)
        rect(s, x, 2.2, 2.75, 0.07, color)
        add_text(s, x + 0.22, 2.42, 2.35, 0.4, title, 15, True, NAVY)
        add_text(s, x + 0.22, 2.95, 2.35, 1.1, body, 10.5, False, GRAY, spacing=1.2)
        if x < 8.5:
            add_text(s, x + 2.78, 3.0, 0.3, 0.4, "→", 20, True, RGBColor(0x94, 0xA3, 0xB8))
        x += 3.15
    # 回流箭头
    rect(s, 0.9, 4.85, 11.55, 0.01, RGBColor(0xE2, 0xE8, 0xF0))
    add_text(s, 0.9, 5.1, 5.5, 0.4, "每个 Clip 维护血缘：来源、规则、标注版本", 11, False, GRAY)
    add_text(s, 6.6, 5.1, 6.0, 0.4, "训练反馈驱动下一轮清洗，形成数据飞轮", 11, False, GRAY)
    rect(s, 0.9, 5.75, 11.55, 0.75, RGBColor(0x10, 0x2A, 0x43), None, radius=True)
    add_text(s, 1.15, 5.9, 11.1, 0.45,
             "从“天级批处理”到“小时级增量”：数据迭代周期缩短 50%", 13, True, WHITE)
    slide_footer(s, 11)


def results(prs):
    s = new_slide(prs)
    slide_header(s, "原型实测：机制成立", "04 · 实测")
    rows = [
        ("指标", "VDEF", "整文件方案", "差距"),
        ("随机读（256 KiB）", "0.131 ms", "19.97 ms", "读放大 256×"),
        ("属性更新", "2.76 ms / 0.8 KiB", "27.77 ms / 64 MiB", "≈ 8.5 万×"),
        ("内容替换（COW）", "3.69 ms", "整文件重写", "—"),
        ("快照隔离", "通过", "无", "—"),
    ]
    left, top, width, height = Inches(0.9), Inches(1.85), Inches(7.6), Inches(3.0)
    table = s.shapes.add_table(len(rows), 4, left, top, width, height).table
    table.columns[0].width = Inches(2.2)
    table.columns[1].width = Inches(2.1)
    table.columns[2].width = Inches(1.8)
    table.columns[3].width = Inches(1.5)
    for i, row in enumerate(rows):
        for j, val in enumerate(row):
            cell = table.cell(i, j)
            cell.text = ""
            cell.fill.solid()
            cell.fill.fore_color.rgb = NAVY if i == 0 else (WHITE if i % 2 else CARD)
            para = cell.text_frame.paragraphs[0]
            para.alignment = PP_ALIGN.LEFT if j == 0 else PP_ALIGN.CENTER
            run = para.add_run()
            run.text = val
            set_font(run, 11 if i == 0 else 10.5, i == 0,
                     WHITE if i == 0 else (ORANGE if j == 3 else INK))
            cell.margin_left = Inches(0.12)
            cell.margin_top = Inches(0.06)
    add_text(s, 8.9, 1.85, 3.8, 0.35, "怎么读这组数", 13, True, NAVY)
    add_text(s, 8.9, 2.3, 3.8, 2.8,
             "读的收益来自“只取所需字节”，随文件规模线性放大；\n\n"
             "更新的收益来自“只写元数据”，与文件大小解耦；\n\n"
             "绝对延迟受 fsync 限制，生产环境用 group commit 摊薄。",
             10.5, False, GRAY, spacing=1.3)
    rect(s, 0.9, 5.15, 11.6, 0.62, RGBColor(0xEF, 0xF4, 0xFF), None, radius=True)
    add_text(s, 1.15, 5.27, 11.1, 0.4,
             "环境：Windows 11 / 本地 NVMe / Python 3.12，256 Clip ≈ 72.5 MiB，数据为合成 payload。",
             9.5, False, GRAY)
    add_text(s, 0.9, 5.95, 11.6, 0.4,
             "调度仿真：串行 55.8% → 固定批次 77.6% → 流水线 100%（理论上界，真实目标 ≥ 85%）",
             10.5, True, NAVY)
    slide_footer(s, 12)


def innovation(prs):
    s = new_slide(prs)
    slide_header(s, "四个创新点", "04 · 价值")
    items = [
        ("01", "Clip 原生容器", "把寻址与更新粒度从文件下沉到 Clip/Track，结构化剪枝读消除无效 IO。",
         "读放大 ↓ 256×", BLUE),
        ("02", "毫秒级更新 + MVCC", "属性走 WAL、内容走 COW，训练侧快照消费，刷库不停训。",
         "写入 0.8 KiB / 2.8 ms", GREEN),
        ("03", "存算协同调度", "deadline + 背压 + 自适应预取，抑制 IO 阻塞与算力空转。",
         "GPU 利用率 56% → 100%（仿真）", ORANGE),
        ("04", "增量数据闭环", "版本化视图 + diff + 血缘，让数据飞轮可工程化。",
         "迭代周期 ↓ 50%", CYAN),
    ]
    pos = [(0.9, 1.9), (6.85, 1.9), (0.9, 4.15), (6.85, 4.15)]
    for (num, title, body, stat, color), (x, y) in zip(items, pos):
        rect(s, x, y, 5.6, 1.95, CARD, RGBColor(0xE2, 0xE8, 0xF0), radius=True)
        add_text(s, x + 0.28, y + 0.2, 0.8, 0.5, num, 20, True, color)
        add_text(s, x + 1.05, y + 0.25, 4.3, 0.4, title, 16, True, NAVY)
        add_text(s, x + 0.28, y + 0.85, 5.0, 0.8, body, 10.5, False, GRAY, spacing=1.25)
        add_text(s, x + 0.28, y + 1.52, 5.0, 0.3, stat, 11, True, color)
    slide_footer(s, 13)


def plan(prs):
    s = new_slide(prs)
    slide_header(s, "24 个月实施计划", "04 · 计划")
    phases = [
        ("P1", "M1–M6", "格式冻结 · 单机原型 · 基准", BLUE),
        ("P2", "M7–M12", "分布式元数据 · MVCC · 索引", CYAN),
        ("P3", "M13–M18", "异构算子 · 训练接入 · 仿真", GREEN),
        ("P4", "M19–M24", "调优 · 评测 · 开源 · 验收", ORANGE),
    ]
    x = 0.9
    for tag, time, desc, color in phases:
        rect(s, x, 2.0, 2.75, 1.75, CARD, RGBColor(0xE2, 0xE8, 0xF0), radius=True)
        rect(s, x, 2.0, 2.75, 0.07, color)
        add_text(s, x + 0.2, 2.18, 1.0, 0.4, tag, 18, True, color)
        add_text(s, x + 1.0, 2.24, 1.6, 0.3, time, 10, False, GRAY)
        add_text(s, x + 0.2, 2.75, 2.4, 0.9, desc, 10, False, GRAY, spacing=1.2)
        x += 3.05
    add_text(s, 0.9, 4.15, 2.0, 0.3, "团队 12 人", 12, True, NAVY)
    add_text(s, 2.7, 4.15, 9.7, 0.3,
             "存储与格式 3 · 索引 2 · 调度 2 · 评测 2 · 工程化 2 · 负责人 1", 10.5, False, GRAY)
    add_text(s, 0.9, 4.6, 2.0, 0.3, "经费 500 万", 12, True, NAVY)
    add_text(s, 2.7, 4.6, 9.7, 0.3,
             "设备 110 · 劳务 130 · 测试 45 · 间接 90 · 其它 125", 10.5, False, GRAY)
    rect(s, 0.9, 5.25, 11.6, 0.95, RGBColor(0xEF, 0xF4, 0xFF), None, radius=True)
    add_text(s, 1.2, 5.42, 11.0, 0.6,
             "里程碑：M6 格式与原型 · M12 分布式读写 · M18 真实训练接入 · M24 指标验收与开源",
             11.5, True, NAVY)
    slide_footer(s, 14)


def ending(prs):
    s = new_slide(prs)
    rect(s, 0, 0, W, H, NAVY)
    rect(s, 0, 0, 0.18, H, ORANGE)
    add_text(s, 1.2, 2.3, 10, 1.0, "谢谢，请批评指正", 40, True, WHITE)
    add_text(s, 1.2, 3.5, 10, 0.5, "VDEF · 面向多模态视频预训练的 Clip 原生数据引擎", 14, False,
             RGBColor(0xC7, 0xD2, 0xE0))
    rect(s, 1.2, 4.3, 1.6, 0.08, ORANGE)
    add_text(s, 1.2, 4.7, 10, 1.2,
             "仓库：gitee.com/<你的账号>/video-data-engine\n文档：申报书 · 技术方案 · 评测方案 · 答辩要点",
             11, False, RGBColor(0x94, 0xA3, 0xB8), spacing=1.4)


def main() -> None:
    prs = Presentation()
    prs.slide_width = Inches(W)
    prs.slide_height = Inches(H)
    cover(prs)
    agenda(prs)
    background(prs)
    pain_points(prs)
    goals(prs)
    architecture(prs)
    container(prs)
    fast_read(prs)
    update_path(prs)
    scheduling(prs)
    loop(prs)
    results(prs)
    innovation(prs)
    plan(prs)
    ending(prs)
    prs.core_properties.title = "VDEF 课题答辩"
    prs.core_properties.author = "VDEF 课题组"
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    prs.save(OUT)
    print("written", OUT, len(prs.slides), "slides")


if __name__ == "__main__":
    main()
