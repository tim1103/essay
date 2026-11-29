"""服务端预览产物生成：文本解码、Markdown、HTML 净化、Excel 转净化表格。"""
from __future__ import annotations

import html as htmllib
import re
from html.parser import HTMLParser

# ---------------- 文本解码 ----------------

TEXT_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "gbk", "big5", "shift_jis", "latin-1")


def decode_bytes(raw: bytes) -> tuple[str, str]:
    for enc in TEXT_ENCODINGS:
        try:
            return raw.decode(enc), enc
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8(replace)"


# ---------------- HTML 净化 ----------------

ALLOWED_TAGS = {
    "a", "abbr", "article", "aside", "b", "blockquote", "br", "caption", "center", "code", "col",
    "colgroup", "dd", "del", "div", "dl", "dt", "em", "figcaption", "figure", "footer", "h1", "h2",
    "h3", "h4", "h5", "h6", "header", "hr", "i", "img", "ins", "kbd", "li", "main", "mark", "ol",
    "p", "pre", "q", "s", "samp", "section", "small", "span", "strike", "strong", "sub", "sup",
    "table", "tbody", "td", "tfoot", "th", "thead", "tr", "u", "ul", "style",
}
ALLOWED_ATTRS = {
    "class", "style", "colspan", "rowspan", "align", "valign", "width", "height", "border",
    "cellpadding", "cellspacing", "src", "href", "alt", "title", "start", "type", "color", "size",
}
DROP_TAGS = {
    "script", "iframe", "frame", "frameset", "object", "embed", "applet", "form", "input",
    "button", "select", "textarea", "link", "meta", "base", "svg", "math", "template", "noscript",
    "audio", "video", "source", "canvas",
}
_SAFE_URL = re.compile(r"^(?:/(?!/)|#|data:image/(?:png|jpe?g|gif|webp|avif);base64,)", re.I)


class _Sanitizer(HTMLParser):
    def __init__(self, allow_style_tag: bool = True):
        super().__init__(convert_charrefs=False)
        self.out: list[str] = []
        self.skip_depth = 0
        self.allow_style_tag = allow_style_tag
        self.in_style = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in DROP_TAGS or (tag == "style" and not self.allow_style_tag):
            if tag not in ("meta", "link", "base", "br", "img", "input", "source"):
                self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag not in ALLOWED_TAGS:
            return
        if tag == "style":
            self.in_style = True
            self.out.append("<style>")
            return
        safe_attrs = []
        for name, value in attrs:
            name = (name or "").lower()
            if name.startswith("on") or name not in ALLOWED_ATTRS:
                continue
            value = value or ""
            if name in ("href", "src"):
                if not _SAFE_URL.match(value.strip()):
                    continue
            if name == "style" and re.search(r"expression|javascript:|behavior:", value, re.I):
                continue
            safe_attrs.append(f'{name}="{htmllib.escape(value, quote=True)}"')
        attr_text = (" " + " ".join(safe_attrs)) if safe_attrs else ""
        self.out.append(f"<{tag}{attr_text}>")

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if tag in DROP_TAGS or tag not in ALLOWED_TAGS:
            return
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in DROP_TAGS or (tag == "style" and not self.allow_style_tag):
            if self.skip_depth:
                self.skip_depth -= 1
            return
        if self.skip_depth:
            return
        if tag == "style":
            self.out.append("</style>")
            self.in_style = False
            return
        if tag in ALLOWED_TAGS and tag not in ("br", "img", "hr", "col"):
            self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if self.skip_depth:
            return
        if self.in_style:
            data = _clean_css(data)
            self.out.append(data)
            return
        self.out.append(htmllib.escape(data, quote=False))

    def handle_entityref(self, name):
        if not self.skip_depth:
            self.out.append(f"&{name};")

    def handle_charref(self, name):
        if not self.skip_depth:
            self.out.append(f"&#{name};")

    def handle_comment(self, data):
        return


def _clean_css(css: str) -> str:
    css = re.sub(r"@import[^;]+;", "", css, flags=re.I)
    css = re.sub(r"url\(\s*['\"]?(?!#|data:|/)[^)]*\)", "none", css, flags=re.I)
    css = re.sub(r"expression\s*\(", "none(", css, flags=re.I)
    return css


def sanitize_html(raw_html: str, allow_style_tag: bool = True) -> str:
    parser = _Sanitizer(allow_style_tag=allow_style_tag)
    try:
        parser.feed(raw_html)
        parser.close()
    except Exception:
        # 兜底：整体转义
        return "<pre>" + htmllib.escape(raw_html) + "</pre>"
    return "".join(parser.out)


# ---------------- Markdown ----------------

try:
    from markdown_it import MarkdownIt

    _md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})

    def render_markdown(text: str) -> str:
        return sanitize_html(_md.render(text), allow_style_tag=False)

except ImportError:  # pragma: no cover
    def render_markdown(text: str) -> str:
        out = []
        for block in (text or "").split("\n\n"):
            block = block.strip()
            if not block:
                continue
            if block.startswith("#"):
                level = min(len(block) - len(block.lstrip("#")), 6)
                out.append(f"<h{level}>{htmllib.escape(block.lstrip('# ').strip())}</h{level}>")
            else:
                out.append("<p>" + htmllib.escape(block).replace("\n", "<br>") + "</p>")
        return "".join(out)


# ---------------- Excel → 净化 HTML 表格 ----------------

MAX_SHEET_ROWS = 500


def _fmt_cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        if abs(v - int(v)) < 1e-9:
            return str(int(v))
        return f"{v:.10g}"
    return str(v)


def _build_table(rows: list[list], merges: dict, ncols: int) -> str:
    """merges: {(r,c): (rowspan, colspan)}；被合并覆盖的单元格不渲染。"""
    covered = set()
    for (r0, c0), (rs, cs) in merges.items():
        for rr in range(r0, r0 + rs):
            for cc in range(c0, c0 + cs):
                if (rr, cc) != (r0, c0):
                    covered.add((rr, cc))

    parts = ['<table class="sheet-table"><thead>']
    in_thead = True
    for r, row in enumerate(rows):
        if r == 1:
            parts.append("</thead><tbody>")
            in_thead = False
        parts.append("<tr>")
        for c in range(ncols):
            if (r, c) in covered:
                continue
            if c >= len(row):
                parts.append("<td></td>")
                continue
            val = row[c]
            if val is None and (r, c) in merges:
                continue
            span = merges.get((r, c))
            attr = ""
            if span:
                rs, cs = span
                if rs > 1:
                    attr += f' rowspan="{rs}"'
                if cs > 1:
                    attr += f' colspan="{cs}"'
            text = htmllib.escape(_fmt_cell(val))
            tag = "th" if r == 0 else "td"
            parts.append(f"<{tag}{attr}>{text}</{tag}>")
        parts.append("</tr>")
    if in_thead:
        parts.append("</thead><tbody></tbody>")
    else:
        parts.append("</tbody>")
    parts.append("</table>")
    return "".join(parts)


def _mark_merges(cells, nrows, ncols):
    merges = {}
    for rlo, rhi, clo, chi in cells:
        if rlo >= nrows or clo >= ncols:
            continue
        merges[(rlo, clo)] = (min(rhi, nrows) - rlo, min(chi, ncols) - clo)
    return merges


def _blank_covered(rows, merges):
    for (r, c), (rs, cs) in merges.items():
        for rr in range(r, min(r + rs, len(rows))):
            for cc in range(c, min(c + cs, len(rows[rr]))):
                if (rr, cc) != (r, c):
                    rows[rr][cc] = None


def excel_to_sheets(path: str, ext: str) -> list[dict]:
    """返回 [{'name','html','rows','truncated'}]"""
    ext = ext.lower()
    if ext == ".xls":
        return _xls_to_sheets(path)
    return _xlsx_to_sheets(path)


def _xlsx_to_sheets(path: str) -> list[dict]:
    from openpyxl import load_workbook

    wb = load_workbook(path, data_only=True, read_only=False)
    sheets = []
    for ws in wb.worksheets:
        nrows = ws.max_row or 0
        ncols = ws.max_column or 0
        truncated = nrows > MAX_SHEET_ROWS
        limit = min(nrows, MAX_SHEET_ROWS)
        rows = []
        for r in range(1, limit + 1):
            row = []
            for c in range(1, ncols + 1):
                cell = ws.cell(row=r, column=c)
                row.append(cell.value)
            rows.append(row)
        merges = {}
        for rng in ws.merged_cells.ranges:
            rlo, rhi = rng.min_row, rng.max_row
            clo, chi = rng.min_col, rng.max_col
            if rlo <= limit:
                merges[(rlo - 1, clo - 1)] = (min(rhi, limit) - rlo + 1, chi - clo + 1)
        _blank_covered(rows, merges)
        sheets.append({
            "name": ws.title,
            "html": _build_table(rows, merges, ncols),
            "rows": nrows,
            "truncated": truncated,
        })
    return sheets


def _xls_to_sheets(path: str) -> list[dict]:
    import xlrd
    from datetime import datetime

    book = xlrd.open_workbook(path)
    sheets = []
    for sh in book.sheets():
        nrows = sh.nrows
        ncols = sh.ncols
        truncated = nrows > MAX_SHEET_ROWS
        limit = min(nrows, MAX_SHEET_ROWS)
        rows = []
        for r in range(limit):
            row = []
            for c in range(ncols):
                cell = sh.cell(r, c)
                val = cell.value
                if cell.ctype == xlrd.XL_CELL_DATE:
                    try:
                        val = datetime(*xlrd.xldate_as_tuple(val, book.datemode)).strftime("%Y-%m-%d")
                    except Exception:
                        pass
                elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                    val = "是" if val else "否"
                row.append(val)
            rows.append(row)
        merges = _mark_merges(sh.merged_cells, limit, ncols)
        _blank_covered(rows, merges)
        sheets.append({
            "name": sh.name,
            "html": _build_table(rows, merges, ncols),
            "rows": nrows,
            "truncated": truncated,
        })
    return sheets


def sheets_to_html(sheets: list[dict]) -> str:
    """把多工作表包成可切换的单文件 HTML（供 Shadow DOM 内联渲染）。"""
    if not sheets:
        return '<p class="empty">工作表为空</p>'
    nav = "".join(
        f'<button class="sheet-tab{" active" if i == 0 else ""}" data-i="{i}">{htmllib.escape(s["name"])}</button>'
        for i, s in enumerate(sheets)
    )
    body = "".join(
        f'<section class="sheet-pane{" active" if i == 0 else ""}" data-i="{i}">'
        f'{s["html"]}'
        + (f'<p class="sheet-note">仅显示前 {MAX_SHEET_ROWS} 行，共 {s["rows"]} 行</p>' if s["truncated"] else "")
        + "</section>"
        for i, s in enumerate(sheets)
    )
    return f'<div class="sheets"><nav class="sheet-tabs">{nav}</nav><div class="sheet-body">{body}</div></div>'
