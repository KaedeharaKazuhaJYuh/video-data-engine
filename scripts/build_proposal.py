"""把 proposal_content.py 渲染为 Markdown 与 Word 申报书。

用法：python scripts/build_proposal.py
输出：
    docs/01-课题申报书.md
    docs/01-课题申报书.docx
"""

from __future__ import annotations

import os
import re
import sys

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import proposal_content as C  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_MD = os.path.join(ROOT, "docs", "01-课题申报书.md")
OUT_DOCX = os.path.join(ROOT, "docs", "01-课题申报书.docx")

BODY_FONT = "宋体"
HEAD_FONT = "黑体"
INK = RGBColor(0x1F, 0x29, 0x37)
ACCENT = RGBColor(0x1D, 0x4E, 0xD8)
GRAY = RGBColor(0x5B, 0x67, 0x7A)


# --------------------------------------------------------------------- markdown
def to_markdown() -> str:
    lines = [f"# {C.TITLE}", "", f"> {C.SUBTITLE}", ""]
    lines.append("| 项 | 内容 |")
    lines.append("| --- | --- |")
    for k, v in C.META:
        lines.append(f"| {k} | {v} |")
    lines.append("")
    for item in C.CONTENT:
        kind = item[0]
        if kind == "h1":
            lines += ["", f"## {item[1]}", ""]
        elif kind == "h2":
            lines += ["", f"### {item[1]}", ""]
        elif kind == "p":
            lines += [item[1], ""]
        elif kind == "note":
            lines += [f"> {item[1]}", ""]
        elif kind == "ul":
            lines += [f"- {x}" for x in item[1]] + [""]
        elif kind == "ol":
            lines += [f"{i}. {x}" for i, x in enumerate(item[1], 1)] + [""]
        elif kind == "table":
            t = item[1]
            if t.get("caption"):
                lines += [f"**{t['caption']}**", ""]
            lines.append("| " + " | ".join(t["headers"]) + " |")
            lines.append("| " + " | ".join(["---"] * len(t["headers"])) + " |")
            for row in t["rows"]:
                lines.append("| " + " | ".join(str(c) for c in row) + " |")
            lines.append("")
        elif kind == "img":
            lines += [f"![{item[2]}]({item[1]})", "", f"*{item[2]}*", ""]
        elif kind == "pagebreak":
            lines += ["", "---", ""]
    return "\n".join(lines)


# ------------------------------------------------------------------------- docx
def set_cell_shading(cell, hex_color: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_color)
    tc_pr.append(shd)


def set_run_font(run, name: str, size: float, bold: bool = False, color=None) -> None:
    run.font.name = name
    run.font.size = Pt(size)
    run.font.bold = bold
    run._element.rPr.rFonts.set(qn("w:eastAsia"), name)
    if color is not None:
        run.font.color.rgb = color


def add_field(paragraph, instr: str) -> None:
    run = paragraph.add_run()
    fld1 = OxmlElement("w:fldChar")
    fld1.set(qn("w:fldCharType"), "begin")
    it = OxmlElement("w:instrText")
    it.set(qn("xml:space"), "preserve")
    it.text = instr
    fld2 = OxmlElement("w:fldChar")
    fld2.set(qn("w:fldCharType"), "end")
    run._r.append(fld1)
    run._r.append(it)
    run._r.append(fld2)


def add_rich_text(paragraph, text: str, font: str = BODY_FONT, size: float = 12,
                  color=INK) -> None:
    """支持 **加粗** 的最小富文本。"""
    parts = re.split(r"(\*\*.+?\*\*)", text)
    for part in parts:
        if not part:
            continue
        bold = part.startswith("**") and part.endswith("**")
        run = paragraph.add_run(part[2:-2] if bold else part)
        set_run_font(run, font, size, bold=bold, color=color)


def style_document(doc: Document) -> None:
    normal = doc.styles["Normal"]
    normal.font.name = BODY_FONT
    normal.font.size = Pt(12)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), BODY_FONT)

    for name, size in (("Heading 1", 17), ("Heading 2", 14)):
        st = doc.styles[name]
        st.font.name = HEAD_FONT
        st.font.size = Pt(size)
        st.font.bold = True
        st.font.color.rgb = INK
        st.element.rPr.rFonts.set(qn("w:eastAsia"), HEAD_FONT)


def setup_page(doc: Document) -> None:
    sec = doc.sections[0]
    sec.page_width = Cm(21.0)
    sec.page_height = Cm(29.7)
    sec.top_margin = Cm(2.4)
    sec.bottom_margin = Cm(2.4)
    sec.left_margin = Cm(2.6)
    sec.right_margin = Cm(2.6)

    header = sec.header.paragraphs[0]
    header.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = header.add_run(C.TITLE)
    set_run_font(run, HEAD_FONT, 9, color=GRAY)

    footer = sec.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r1 = footer.add_run("— ")
    set_run_font(r1, BODY_FONT, 9, color=GRAY)
    add_field(footer, "PAGE")
    r2 = footer.add_run(" —")
    set_run_font(r2, BODY_FONT, 9, color=GRAY)


def build_cover(doc: Document) -> None:
    for _ in range(2):
        doc.add_paragraph()
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run("课 题 申 报 书")
    set_run_font(run, HEAD_FONT, 30, bold=True, color=ACCENT)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(C.TITLE)
    set_run_font(run, HEAD_FONT, 22, bold=True, color=INK)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run("—— 视频多模态数据引擎关键技术研究")
    set_run_font(run, BODY_FONT, 14, color=GRAY)

    for _ in range(3):
        doc.add_paragraph()

    table = doc.add_table(rows=len(C.META), cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    _fix_table_layout(table, [3.6, 9.0], total_cm=13.2)
    for i, (k, v) in enumerate(C.META):
        row = table.rows[i]
        row.cells[0].width = Cm(3.6)
        row.cells[1].width = Cm(9.0)
        for j, text in enumerate((k, v)):
            cell = row.cells[j]
            cell.width = Cm(3.6) if j == 0 else Cm(9.0)
            para = cell.paragraphs[0]
            para.alignment = WD_ALIGN_PARAGRAPH.CENTER if j == 0 else WD_ALIGN_PARAGRAPH.LEFT
            run = para.add_run(text)
            set_run_font(run, BODY_FONT, 12, bold=(j == 0), color=INK)
    # 去掉封面表格边框观感：保留默认，简洁即可

    # 封面不再重复日期（编制日期已在信息表中）

    doc.add_page_break()


def build_body(doc: Document) -> None:
    for item in C.CONTENT:
        kind = item[0]
        if kind == "h1":
            h = doc.add_heading(level=1)
            run = h.add_run(item[1])
            set_run_font(run, HEAD_FONT, 17, bold=True, color=INK)
            h.paragraph_format.space_before = Pt(20)
            h.paragraph_format.space_after = Pt(10)
            h.paragraph_format.keep_with_next = True
        elif kind == "h2":
            h = doc.add_heading(level=2)
            run = h.add_run(item[1])
            set_run_font(run, HEAD_FONT, 14, bold=True, color=ACCENT)
            h.paragraph_format.space_before = Pt(12)
            h.paragraph_format.space_after = Pt(6)
            h.paragraph_format.keep_with_next = True
        elif kind == "p":
            p = doc.add_paragraph()
            p.paragraph_format.first_line_indent = Cm(0.74)
            p.paragraph_format.line_spacing = 1.5
            p.paragraph_format.space_after = Pt(6)
            add_rich_text(p, item[1])
        elif kind == "note":
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.6)
            p.paragraph_format.line_spacing = 1.3
            run = p.add_run("说明：" + item[1])
            set_run_font(run, BODY_FONT, 10.5, color=GRAY)
        elif kind == "ul":
            for text in item[1]:
                p = doc.add_paragraph(style="List Bullet")
                p.paragraph_format.line_spacing = 1.4
                add_rich_text(p, text)
        elif kind == "ol":
            for i, text in enumerate(item[1], 1):
                p = doc.add_paragraph()
                p.paragraph_format.left_indent = Cm(0.74)
                p.paragraph_format.line_spacing = 1.3
                add_rich_text(p, f"[{i}] {text}", size=10.5)
        elif kind == "table":
            add_table(doc, item[1])
        elif kind == "img":
            path = os.path.join(ROOT, item[1])
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(6)
            p.add_run().add_picture(path, width=Cm(15.6))
            cap = doc.add_paragraph()
            cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = cap.add_run(item[2])
            set_run_font(run, BODY_FONT, 9.5, color=GRAY)
            cap.paragraph_format.space_after = Pt(10)
        elif kind == "pagebreak":
            doc.add_page_break()


def _fix_table_layout(table, widths_cm, total_cm: float = 15.6) -> None:
    """固定列宽：Word 默认 autofit 会忽略单元格宽度。"""
    scale = total_cm / sum(widths_cm)
    widths = [w * scale for w in widths_cm]
    tbl_pr = table._tbl.tblPr
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tbl_pr.append(layout)
    for j, w in enumerate(widths):
        table.columns[j].width = Cm(w)
    for row in table.rows:
        for j, w in enumerate(widths):
            row.cells[j].width = Cm(w)


def add_table(doc: Document, spec: dict) -> None:
    if spec.get("caption"):
        cap = doc.add_paragraph()
        cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = cap.add_run(spec["caption"])
        set_run_font(run, HEAD_FONT, 10, bold=True, color=INK)
        cap.paragraph_format.space_before = Pt(6)
        cap.paragraph_format.space_after = Pt(4)

    headers = spec["headers"]
    rows = spec["rows"]
    table = doc.add_table(rows=len(rows) + 1, cols=len(headers))
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False

    # 表头跨页重复、行内容不跨页拆分
    tr_pr = table.rows[0]._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:tblHeader"))
    for row in table.rows:
        rpr = row._tr.get_or_add_trPr()
        rpr.append(OxmlElement("w:cantSplit"))

    widths = spec.get("widths")
    for j, h in enumerate(headers):
        cell = table.rows[0].cells[j]
        set_cell_shading(cell, "E8EEF9")
        para = cell.paragraphs[0]
        para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = para.add_run(h)
        set_run_font(run, HEAD_FONT, 10, bold=True, color=INK)
        if widths:
            cell.width = Cm(widths[j])

    for i, row in enumerate(rows, start=1):
        for j, val in enumerate(row):
            cell = table.rows[i].cells[j]
            para = cell.paragraphs[0]
            para.alignment = WD_ALIGN_PARAGRAPH.CENTER if j == 0 and len(headers) > 2 else WD_ALIGN_PARAGRAPH.LEFT
            run = para.add_run(str(val))
            set_run_font(run, BODY_FONT, 10, color=INK)
            if widths:
                cell.width = Cm(widths[j])

    if widths:
        _fix_table_layout(table, widths)

    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_after = Pt(4)


def build_docx() -> None:
    doc = Document()
    style_document(doc)
    setup_page(doc)
    build_cover(doc)
    build_body(doc)
    doc.core_properties.title = C.TITLE
    doc.core_properties.subject = C.SUBTITLE
    doc.core_properties.author = "VDEF 课题组"
    doc.save(OUT_DOCX)


def main() -> None:
    md = to_markdown()
    with open(OUT_MD, "w", encoding="utf-8") as f:
        f.write(md)
    print("written", OUT_MD, len(md), "chars")
    build_docx()
    print("written", OUT_DOCX)


if __name__ == "__main__":
    main()

