"""Tiny Markdown -> HTML converter for the dashboard snapshot (headings, tables, lists, paragraphs)."""

from __future__ import annotations

import html
import re


def _inline(s: str) -> str:
    s = html.escape(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    return re.sub(r"`(.+?)`", r"<code>\1</code>", s)


def md_to_html(md: str) -> str:
    out, table, lst = [], [], False
    for line in md.splitlines() + [""]:
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if not all(re.fullmatch(r":?-{3,}:?", c) for c in cells):
                table.append(cells)
            continue
        if table:
            head, *body = table
            out.append("<table><tr>" + "".join(f"<th>{_inline(c)}</th>" for c in head) + "</tr>")
            out += ["<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in r) + "</tr>" for r in body]
            out.append("</table>")
            table = []
        if line.startswith("- "):
            if not lst:
                out.append("<ul>")
                lst = True
            out.append(f"<li>{_inline(line[2:])}</li>")
            continue
        if lst:
            out.append("</ul>")
            lst = False
        m = re.match(r"^(#{1,4}) (.*)", line)
        if m:
            n = len(m.group(1)) + 1
            out.append(f"<h{n}>{_inline(m.group(2))}</h{n}>")
        elif line.strip():
            out.append(f"<p>{_inline(line)}</p>")
    return "\n".join(out)


CSS = (
    "body{font-family:Segoe UI,Arial,sans-serif;margin:24px;color:#1d2733}h1,h2{color:#1f6f8b}"
    "table{border-collapse:collapse;margin:8px 0 16px;font-size:12px}td,th{border:1px solid #d0d7de;padding:4px 8px}"
    "th{background:#eef3f7}code{background:#f2f2f2;padding:0 3px}"
)


def page(title: str, body_html: str) -> str:
    return f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title><style>{CSS}</style></head><body>{body_html}</body></html>"
