#!/usr/bin/env python3
"""
notes_to_docx.py — Convert notes.md (from make_notes.py) into a cleanly
formatted Word document: real heading styles, bullets, bold terms, hyperlinks,
page numbers — no Markdown artifacts in the output.

Usage:
  python notes_to_docx.py --dir work/youtube [-o output.docx]

If the notes contain Bengali (or other complex-script) text, fonts are set to
"Noto Sans Bengali" so Word/WPS pick a proper complex-script font.
"""
import argparse
import json
import os
import re
import sys

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.shared import Pt, RGBColor, Inches

BENGALI = re.compile(r"[\u0980-\u09FF]")
LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def log(m):
    print(f"[docx] {m}", flush=True)


# ---------------------------------------------------------------- helpers
def set_run_font(run, name, size=None, bold=None, italic=None, color=None):
    run.font.name = name
    rPr = run._r.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rFonts.set(qn(attr), name)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.bold = bold
    if italic is not None:
        run.italic = italic
    if color is not None:
        run.font.color.rgb = RGBColor.from_string(color)


def add_hyperlink(paragraph, text, url, size, color="1F4E79"):
    r_id = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    hl = OxmlElement("w:hyperlink")
    hl.set(qn("r:id"), r_id)
    r = OxmlElement("w:r")
    rPr = OxmlElement("w:rPr")
    c = OxmlElement("w:color"); c.set(qn("w:val"), color); rPr.append(c)
    u = OxmlElement("w:u"); u.set(qn("w:val"), "single"); rPr.append(u)
    sz = OxmlElement("w:sz"); sz.set(qn("w:val"), str(int(size * 2))); rPr.append(sz)
    szcs = OxmlElement("w:szCs"); szcs.set(qn("w:val"), str(int(size * 2))); rPr.append(szcs)
    r.append(rPr)
    t = OxmlElement("w:t"); t.text = text; t.set(qn("xml:space"), "preserve")
    r.append(t)
    hl.append(r)
    paragraph._p.append(hl)


def add_page_number(paragraph):
    run = paragraph.add_run()
    f1 = OxmlElement("w:fldChar"); f1.set(qn("w:fldCharType"), "begin")
    it = OxmlElement("w:instrText"); it.set(qn("xml:space"), "preserve"); it.text = "PAGE"
    f2 = OxmlElement("w:fldChar"); f2.set(qn("w:fldCharType"), "end")
    run._r.append(f1); run._r.append(it); run._r.append(f2)


def no_split(row, header=False):
    trPr = row._tr.get_or_add_trPr()
    if header:
        trPr.append(OxmlElement("w:tblHeader"))
    trPr.append(OxmlElement("w:cantSplit"))


def table_pct_width(table, pct=100):
    tblPr = table._tbl.tblPr
    tblW = tblPr.find(qn("w:tblW"))
    if tblW is None:
        tblW = OxmlElement("w:tblW"); tblPr.append(tblW)
    tblW.set(qn("w:w"), str(pct * 50))
    tblW.set(qn("w:type"), "pct")


# ---------------------------------------------------------------- inline md
def add_inline(par, text, size, base_font):
    """Render **bold**, *italic* and `code` runs (links are handled by add_inline_links)."""
    pattern = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`|\*[^*\n]+\*)")
    pos = 0
    for m in pattern.finditer(text):
        if m.start() > pos:
            r = par.add_run(text[pos:m.start()])
            set_run_font(r, base_font, size)
        tok = m.group(0)
        if tok.startswith("**"):
            r = par.add_run(tok[2:-2])
            set_run_font(r, base_font, size, bold=True)
        elif tok.startswith("`"):
            r = par.add_run(tok[1:-1])
            set_run_font(r, "Consolas", size - 0.5)
        else:
            r = par.add_run(tok[1:-1])
            set_run_font(r, base_font, size, italic=True)
        pos = m.end()
    if pos < len(text):
        r = par.add_run(text[pos:])
        set_run_font(r, base_font, size)


def add_inline_links(par, text, size, base_font):
    """Like add_inline but renders [text](url) as real hyperlinks."""
    pos = 0
    for m in LINK_RE.finditer(text):
        if m.start() > pos:
            add_inline(par, text[pos:m.start()], size, base_font)
        add_hyperlink(par, m.group(1), m.group(2), size)
        pos = m.end()
    if pos < len(text):
        add_inline(par, text[pos:], size, base_font)


# ---------------------------------------------------------------- document
def build_doc(md, meta, out_path):
    body_font = "Noto Sans Bengali" if BENGALI.search(md) else "Calibri"
    doc = Document()

    # page setup: A4, standard margins
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Inches(8.27), Inches(11.69)
    sec.top_margin = sec.bottom_margin = Inches(1.0)
    sec.left_margin, sec.right_margin = Inches(1.18), Inches(0.98)

    # Normal style: body font + 1.3 line spacing
    normal = doc.styles["Normal"]
    normal.font.name = body_font
    normal.font.size = Pt(11)
    normal.paragraph_format.line_spacing = 1.3
    normal.paragraph_format.space_after = Pt(4)
    rPr = normal.element.get_or_add_rPr()
    rF = rPr.find(qn("w:rFonts"))
    if rF is None:
        rF = OxmlElement("w:rFonts"); rPr.append(rF)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rF.set(qn(attr), body_font)

    # heading styles: black, bold, sized (Word default headings are blue)
    sizes = {1: 16, 2: 13.5, 3: 12, 4: 11}
    for lvl, pt in sizes.items():
        st = doc.styles[f"Heading {lvl}"]
        st.font.name = body_font
        st.font.size = Pt(pt)
        st.font.bold = True
        st.font.color.rgb = RGBColor(0x1F, 0x1F, 0x1F)
        st.paragraph_format.space_before = Pt(14 if lvl == 1 else 10)
        st.paragraph_format.space_after = Pt(5)
        st.paragraph_format.line_spacing = 1.3

    # footer: plain page number
    fp = sec.footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    fr = fp.add_run()
    fr.font.size = Pt(9)
    add_page_number(fp)

    lines = md.splitlines()
    i, first_heading = 0, True
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped == "---":
            i += 1
            continue

        # tables | a | b |
        if stripped.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|?$", lines[i + 1].strip()):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                rows.append(cells)
                i += 1
            rows.pop(1)  # separator row
            table = doc.add_table(rows=len(rows), cols=len(rows[0]))
            table.style = "Table Grid"
            table.alignment = WD_TABLE_ALIGNMENT.CENTER
            table.autofit = True
            table_pct_width(table)
            for ri, row in enumerate(rows):
                no_split(table.rows[ri], header=ri == 0)
                for ci, cell in enumerate(row):
                    c = table.cell(ri, ci)
                    c.paragraphs[0].paragraph_format.line_spacing = 1.15
                    add_inline(c.paragraphs[0], cell, 10, body_font)
                    if ri == 0:
                        for r_ in c.paragraphs[0].runs:
                            r_.bold = True
            doc.add_paragraph()
            continue

        # headings
        m = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if m:
            level = len(m.group(1))
            text = m.group(2).strip()
            if level == 1 and first_heading:
                p = doc.add_paragraph()
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p.paragraph_format.space_after = Pt(2)
                r = p.add_run(re.sub(r"\*+", "", text))
                set_run_font(r, body_font, 20, bold=True)
                first_heading = False
            else:
                text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
                doc.add_heading(text, level=min(level, 4))
            i += 1
            continue

        # meta line right under the title (first italic line)
        if first_heading is False and stripped.startswith("*") and stripped.endswith("*") \
                and not stripped.startswith("**"):
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_after = Pt(12)
            r = p.add_run(stripped.strip("*"))
            set_run_font(r, body_font, 9.5, italic=True, color="595959")
            i += 1
            continue

        # blockquote
        if stripped.startswith("> "):
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.25)
            p.paragraph_format.space_before = Pt(4)
            add_inline(p, stripped[2:], 10.5, body_font)
            for r_ in p.runs:
                r_.italic = True
                r_.font.color.rgb = RGBColor(0x59, 0x59, 0x59)
            pPr = p._p.get_or_add_pPr()
            pbdr = OxmlElement("w:pBdr")
            left = OxmlElement("w:left")
            left.set(qn("w:val"), "single"); left.set(qn("w:sz"), "12")
            left.set(qn("w:space"), "4"); left.set(qn("w:color"), "BFBFBF")
            pbdr.append(left); pPr.append(pbdr)
            i += 1
            continue

        # bullets (with nesting by indent)
        m = re.match(r"^(\s*)[-*]\s+(.*)$", line)
        if m:
            indent = len(m.group(1).expandtabs(2))
            style = "List Bullet 2" if indent >= 2 else "List Bullet"
            p = doc.add_paragraph(style=style)
            p.paragraph_format.line_spacing = 1.3
            add_inline_links(p, m.group(2), 11, body_font)
            i += 1
            continue

        # numbered list
        m = re.match(r"^(\s*)(\d+)[.)]\s+(.*)$", line)
        if m:
            p = doc.add_paragraph(style="List Number")
            p.paragraph_format.line_spacing = 1.3
            add_inline_links(p, m.group(3), 11, body_font)
            i += 1
            continue

        # paragraph
        p = doc.add_paragraph()
        add_inline_links(p, stripped, 11, body_font)
        i += 1

    doc.save(out_path)
    return out_path


# ---------------------------------------------------------------- self-check
def self_check(path):
    doc = Document(path)
    problems = []
    n_paras = len(doc.paragraphs)
    n_tables = len(doc.tables)
    for p in doc.paragraphs:
        t = p.text
        if "**" in t or re.search(r"(^|\s)#{1,4}\s", t) or "|---" in t or "](" in t:
            problems.append(t[:80])
    if problems:
        print("[docx] SELF-CHECK FAILED — Markdown residue in output:", file=sys.stderr)
        for pr in problems[:8]:
            print(f"  …{pr}", file=sys.stderr)
        sys.exit(1)
    log(f"self-check OK: {n_paras} paragraphs, {n_tables} table(s), no Markdown residue")


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", required=True, help="work directory containing notes.md")
    ap.add_argument("-o", "--out", help="output .docx path (default: <dir>/<title>-notes.docx)")
    args = ap.parse_args()

    md_path = os.path.join(args.dir, "notes.md")
    if not os.path.isfile(md_path):
        print(f"[docx] ERROR: {md_path} not found — run make_notes.py first", file=sys.stderr)
        sys.exit(1)
    md = open(md_path, encoding="utf-8").read()
    meta = {}
    if os.path.isfile(os.path.join(args.dir, "meta.json")):
        meta = json.load(open(os.path.join(args.dir, "meta.json"), encoding="utf-8"))

    title = meta.get("title") or (md.splitlines()[0].lstrip("# ").strip() if md.strip() else "notes")
    slug = re.sub(r"[^\w\- ]+", "", title).strip().replace(" ", "-")[:60] or "notes"
    out = args.out or os.path.join(args.dir, f"{slug}-notes.docx")

    build_doc(md, meta, out)
    log(f"saved: {out}")
    self_check(out)


if __name__ == "__main__":
    main()
