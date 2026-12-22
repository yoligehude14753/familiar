# 简报卡的全文网页（docs/design/output-format.md）：widget.letter 的要点、表格、正文、来源排成一页，样子对齐动态页的卡片（web styles.css 的令牌），
# 使用统一暖色。正文 Markdown 不放行原始 HTML；页面不带脚本、不发任何网络请求（CSP），端上产物预览的沙箱 iframe 里打开。
from __future__ import annotations

from html import escape

from ..works.builders import md_html

CSP = ("<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; "
       "img-src data: blob:; font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'\">")

CSS = """
:root{--bg:#fffaf2;--card:#fff;--fill:#fff0d8;--line:#eedcc6;--text:#49250f;--muted:#795d49;--link:#9c480d;--shadow:0 1px 2px #49250f0a,0 4px 16px #49250f0d;color-scheme:light}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:400 15px/1.65 -apple-system,BlinkMacSystemFont,system-ui,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;letter-spacing:-.01em}
main{max-width:760px;margin:0 auto;padding:24px 16px 48px;display:flex;flex-direction:column;gap:12px}
.card{background:var(--card);border-radius:24px;padding:16px 18px;box-shadow:var(--shadow)}
h1{font-weight:600;font-size:22px;line-height:28px;margin:0 0 4px}
.byline{color:var(--muted);font-size:13px}
h2{font-weight:600;font-size:13px;line-height:18px;color:var(--muted);margin:0 0 8px}
.points{margin:0;padding-left:1.2em}.points li{margin:4px 0}
.tbl{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:14px}
th,td{text-align:left;vertical-align:top;padding:8px 10px;border-bottom:1px solid var(--line)}
th{font-weight:600;background:var(--fill)}
.body h1,.body h2,.body h3{font-weight:600;color:var(--text);margin:18px 0 8px}.body h1{font-size:19px}.body h2{font-size:17px}.body h3{font-size:15px}
.body>:first-child{margin-top:0}.body>:last-child{margin-bottom:0}
.body pre{background:var(--fill);padding:10px 12px;border-radius:12px;overflow-x:auto;font-size:13px}
.body code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.92em}
.body blockquote{margin:8px 0;padding:2px 12px;border-left:3px solid var(--line);color:var(--muted)}
a{color:var(--link);text-decoration:none}a:hover{text-decoration:underline}
.sources{margin:0;padding-left:1.2em;font-size:13px}
"""


def table_html(table: dict | None) -> str:
    if not table:
        return ""
    head = "".join(f"<th>{escape(c)}</th>" for c in table["columns"])
    rows = "".join("<tr>" + "".join(f"<td>{escape(c)}</td>" for c in r) + "</tr>" for r in table["rows"])
    return f"<div class='tbl'><table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>"


def _safe_url(u: str) -> str:
    return u if u.startswith(("https://", "http://")) else ""


def render(title: str, *, byline: str = "", emoji: str = "", points: list[str] | None = None, table: dict | None = None,
           body_md: str = "", sources: list[dict] | None = None, lang: str = "zh", page_index: bool = False, page_note: str = "") -> str:
    """一页全文（widget.letter 的产物）。容量只限展示（agent-execution-contract §2.5）：卡面画不下的要点、行、列都落在这里，
    所以 page_index=True 时页头写出总数（"要点（全部 9 条）"），page_note 是「卡上只显示前几条」那句说明；内容本身一条不删、不改。"""
    zh = lang != "en"
    parts = [f"<section class='card'><h1>{escape((emoji + ' ' + title).strip())}</h1>"
             + (f"<div class='byline'>{escape(byline)}</div>" if byline else "") + "</section>"]
    if points:
        head = (f"Key points (all {len(points)})" if page_index else "Key points") if not zh else \
               (f"要点（全部 {len(points)} 条）" if page_index else "要点")
        parts.append(f"<section class='card'><h2>{head}</h2><ul class='points'>"
                     + "".join(f"<li>{escape(x)}</li>" for x in points) + "</ul></section>")
    if table:
        head = (f"Table (all {len(table['rows'])} rows)" if page_index else "") if not zh else \
               (f"表格（全部 {len(table['rows'])} 行）" if page_index else "")
        parts.append(f"<section class='card'>{f'<h2>{head}</h2>' if head else ''}{table_html(table)}</section>")
    if body_md.strip():
        parts.append(f"<section class='card body'>{md_html(body_md)}</section>")
    if page_note:
        parts.append(f"<section class='card'><div class='byline'>{escape(page_note)}</div></section>")
    if sources:
        items = "".join(f"<li><a href='{escape(u)}' target='_blank' rel='noopener noreferrer'>{escape(x['title'])}</a></li>"
                        if (u := _safe_url(str(x.get("url") or ""))) else f"<li>{escape(x['title'])}</li>" for x in sources)
        parts.append(f"<section class='card'><h2>{'来源' if zh else 'Sources'}</h2><ul class='sources'>{items}</ul></section>")
    return (f"<!doctype html><html lang='{'zh-CN' if zh else 'en'}'><head><meta charset='utf-8'>{CSP}"
            f"<meta name='viewport' content='width=device-width, initial-scale=1'><title>{escape(title)}</title><style>{CSS}</style></head>"
            f"<body><main>{''.join(parts)}</main></body></html>")
