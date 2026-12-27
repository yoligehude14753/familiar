# widget 工具：聊天卡片（result 交结果、选项、图片选择、卡片状态）和各类卡的 handler。（X35 拆分，纯搬家）
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from ...base import design, locale as i18n
from ...chat import result_route
from ...chat import presentations as pres_mod
from ...works.artifacts import UploadNotArtifact
from ...base.imgmeta import CHAT_IMAGE_EXT, image_size
from ...base.tool_api import Action, action_tool
from ...base.toolresult import failed
from .._common import url_domain, url_seen, visible_session, ws_rel
from .._schema import INT, STR, STRS, USER_FACING, WRITERS, S
from ..reply import create_options

if TYPE_CHECKING:
    pass


async def artifact_letter(app, ctx, a):
    """简报卡（letter）：标题、署名、要点、表格、来源直接在聊天里显示（F49）；全文另存一页网页产物（pam.report_page，样子同动态卡片），
    点“打开”在应用内看（docs/design/output-format.md）。
    容量只限展示（agent-execution-contract §2.5）：要点多几条、表格多几行几列是版式的事——内容全量落库、全量进全文页，
    卡面画前 N 条 / 前 N 行，回包里的 capacity 把这件事讲清楚，一个字都不改。"""
    points = [str(x).strip() for x in a.get("points") or [] if str(x).strip()]
    table, err = _letter_table(a.get("table"))  # 只判结构（渲染不了才报错）；放不下交给 _letter_fit
    if err:
        return {"error": err}
    sources = []
    for x in a.get("sources") or []:
        x = x if isinstance(x, dict) else {"title": str(x)}
        url = str(x.get("url") or "").strip()
        if url and not url_seen(app, ctx, url):
            return {"error": f"来源链接只能用这轮对话里工具真实拿到的网址：{url}"}
        if (x.get("title") or url):
            sources.append({"title": str(x.get("title") or url_domain(url)).strip(), **({"url": url} if url else {})})
    body_md = (a.get("body_md") or "").strip()
    if not body_md and not points and not table:
        return {"error": "body_md、points、table 至少给一个"}
    from ...chat.report_page import render as report_page

    from ._letter_fit import fit, page_parts

    pol_t, pol_o = design.policy("tools"), design.policy("output")
    # 键名读新的（card_points / card_table_rows / card_table_columns），旧键留着回退：用户 ~/.pam/design 里的覆盖不改也照样生效
    card_points = int(pol_t.get("letter.card_points", pol_t.get("letter.max_points", 8)))
    card_rows = int(pol_o.get("letter.card_table_rows", pol_o.get("letter.table_max_rows", 12)))
    card_cols = int(pol_o.get("letter.card_table_columns", pol_o.get("letter.table_max_columns", 6)))
    lang = i18n.effective(app)
    data_fit, page_note, capacity = fit(points, table, card_points=card_points, card_rows=card_rows, card_cols=card_cols, lang=lang)
    page = report_page(a["title"], byline=a.get("byline", ""), emoji=a.get("emoji", ""), body_md=body_md, sources=sources,
                       lang=lang, page_note=page_note, **page_parts(points, table))
    vis = visible_session(app, ctx.session_id)  # 同 artifact.create：子 agent 建的简报卡也建在可见会话、随交回自动挂
    r = app.artifacts.create(a["title"], page, "html", session_id=vis)
    body = re.sub(r"\s+", " ", re.sub(r"[#>*_`\[\]|]", "", body_md)).strip()
    p = app.presentations.create("letter", {"artifact_id": r["artifact_id"], "title": a["title"], "byline": a.get("byline", ""), "emoji": a.get("emoji", ""),
                                            "body_preview": body[:160], "sources": sources, "path": r["path"], "page": True, "chars": len(body_md),
                                            "chars_page": len(page), **data_fit,
                                            **({"shape": a["shape"]} if a.get("shape") else {}),
                                            "content": {"type": "briefing", "data": {"id": r["artifact_id"], "path": r["path"]}}},
                                    vis)
    ctx.turn.setdefault("published", []).append(p["embed_token"])
    return {**r, **p, "capacity": {**capacity, **({"note": _capacity_note(capacity, lang != "en")} if _moved(capacity) else {})}}


def _moved(capacity: dict) -> bool:
    """卡面没画全（要点多、行多、或列宽到画不下）：说明必须给，否则模型以为要删内容。"""
    return bool(capacity["moved_to_page"]["points"] or capacity["moved_to_page"]["rows"] or capacity["table_in_page"])


def _capacity_note(capacity: dict, zh: bool) -> str:
    """回包里那句「内容都在，只是卡上没画全」：治的是模型看见卡面少一条就去合并金额 / 删条目。"""
    if zh:
        out = [f"内容已按原样全部保存：{capacity['points_total']} 条要点、{capacity['rows_total']} 行表格都在",
               f"卡上只显示前 {capacity['points_shown']} 条要点" if capacity["points_more"] else ""]
        out.append(f"表格 {capacity['cols_total']} 列，卡面放不下" if capacity["table_in_page"]
                   else (f"卡上只画前 {capacity['rows_shown']} 行" if capacity["moved_to_page"]["rows"] else ""))
        return "，".join([x for x in out if x]) + "，其余在全文页里；不要再改写、删减或合并任何一条。"
    out = [f"Everything is saved as written: {capacity['points_total']} points and {capacity['rows_total']} rows",
           f"the card shows the first {capacity['points_shown']} points" if capacity["points_more"] else ""]
    out.append(f"the table is {capacity['cols_total']} columns wide, too wide for the card"
               if capacity["table_in_page"] else (f"the card draws the first {capacity['rows_shown']} rows" if capacity["moved_to_page"]["rows"] else ""))
    return ", ".join([x for x in out if x]) + "; the rest is on the full page. Do not rewrite, drop or merge anything."


def _letter_table(t) -> tuple[dict | None, str]:
    """简报卡的表格结构 {columns:[…], rows:[[…]]}：只判渲染不了的结构（不是对象、没有列名或行、某行格子比列名多），行短了补空格子。
    几列几行画得下是版式的事，归 _letter_fit 管，这里不因为放不下报错。"""
    if not t:
        return None, ""
    if not isinstance(t, dict) or not isinstance(t.get("columns"), list) or not isinstance(t.get("rows"), list):
        return None, "table 写成 {columns: [列名…], rows: [[格子…], …]}"
    cols = [str(c).strip() for c in t["columns"]]
    rows = [[str(c if c is not None else "").strip() for c in r] for r in t["rows"] if isinstance(r, list)]
    if not cols or not rows:
        return None, "table 要有列名和至少一行"
    if any(len(r) > len(cols) for r in rows):
        return None, "有一行的格子比列名多"
    return {"columns": cols, "rows": [r + [""] * (len(cols) - len(r)) for r in rows]}, ""


async def widget_list(app, ctx, a):
    items = []
    for it in a.get("items") or []:
        if not isinstance(it, dict) or not str(it.get("title") or "").strip():
            continue
        row = {"title": str(it["title"]).strip(), "subtitle": str(it.get("subtitle") or "").strip()}
        if it.get("send_text") and it.get("url"):
            return {"error": f"一项只能有 send_text 或 url 其中一个：{row['title']}"}
        if it.get("send_text"):
            row |= {"kind": "send_message", "sendText": str(it["send_text"]).strip()}
        elif it.get("url"):
            url = str(it["url"]).strip()
            if not re.match(r"^https?://", url) or not url_seen(app, ctx, url):
                return {"error": f"只能用搜索或打开网页拿到的真实链接：{url}"}
            row |= {"kind": "external_link", "url": url}
        items.append(row)
    if not items:
        return {"error": "items 不能为空"}
    cap = int(design.policy("tools").get("widgets.list_max_items", 20))
    # 清单卡也一样只限展示（agent-execution-contract §2.5）：一项都不丢，卡面画前 cap 项，回包说清还有几项没画出来
    shown = min(len(items), max(0, cap))
    p = app.presentations.create("generic_list", {"title": str(a.get("title") or "").strip(), "items": items, "items_shown": shown,
                                                  "items_more": len(items) - shown}, ctx.session_id)
    return {**p, "items_shown": shown, "items_more": len(items) - shown}


async def widget_image(app, ctx, a):
    """图片卡（chat-messages E21）：工作区里的图片登记成产物，聊天里按图片显示（单张 / 两列网格），点开全屏看。"""
    paths = [p for p in (a.get("paths") or ([a["path"]] if a.get("path") else [])) if isinstance(p, str) and p.strip()]
    if not paths:
        return {"error": "缺少参数 paths"}
    images = []
    for path in paths[:20]:
        try:
            rel = ws_rel(app, path.strip())
        except ValueError:
            return {"error": f"路径不在工作区里：{path}"}
        f = app.ws.path(rel)
        if not f.is_file():
            return {"error": f"工作区里没有这个文件：{rel}"}
        if f.suffix.lower().lstrip(".") not in CHAT_IMAGE_EXT:  # media-images M3：两端都能直接画的才建图片卡，SVG/HEIC/TIFF 等发成文件
            return {"error": f"{rel} 不是聊天里能直接显示的图片（png/jpg/gif/webp），用 artifact.publish 发成文件"}
        if app.artifacts.is_upload(rel):
            return {"error": str(UploadNotArtifact(rel))}
        art = app.artifacts.register(rel, session_id=visible_session(app, ctx.session_id))
        info = app.artifacts.file_info(art)
        if info["viewer"] != "image":
            return {"error": f"{rel} 不是图片"}
        size = image_size(f)
        images.append({"artifact_id": art["artifact_id"], "url": info["url"], "name": info["name"], "alt": (a.get("alt") or "").strip(),
                       **({"width": size[0], "height": size[1]} if size else {})})
    data = {"images": images, **({"caption": a["caption"].strip()} if (a.get("caption") or "").strip() else {})}
    p = app.presentations.create("image", data, visible_session(app, ctx.session_id))
    ctx.turn.setdefault("published", []).append(p["embed_token"])
    return {**p, "note": "把 embed_token 原样写进回复，图片会显示在那里。"}


async def widget_link(app, ctx, a):
    url = str(a.get("url") or "").strip()
    if not re.match(r"^https?://", url):
        return {"error": "url 必须是 http/https，并且是真实拿到的链接"}
    if not url_seen(app, ctx, url):
        return {"error": "只能用搜索或打开网页拿到的真实链接（这个网址没在本轮对话的工具结果里出现过）"}
    return app.presentations.create("external_link", {"url": url, "title": str(a.get("title") or "").strip(), "domain": url_domain(url),  # 不拿域名兜底 title：第三行已经是域名（§6.2）
                                                      "description": str(a.get("description") or "").strip()}, ctx.session_id)


async def widget_map(app, ctx, a):
    """地点卡（地图卡最简版，cards-widgets §9，自定）：不收经纬度，端上用系统地图按地址打开。"""
    cap = int(design.policy("tools").get("widgets.map_max_places", 10))
    places = [{"name": str(x.get("name") or "").strip(), "address": str(x.get("address") or "").strip(), "note": str(x.get("note") or "").strip()}
              for x in a.get("places") or [] if isinstance(x, dict)]
    places = [x for x in places if x["name"] and x["address"]]
    if not 1 <= len(places) <= cap:
        return {"error": f"places 需要 1–{cap} 个，每个都要有 name 和 address"}
    return app.presentations.create("local_map", {"title": str(a.get("title") or "").strip(), "places": places}, ctx.session_id)


HTML_MAX = 512 << 10  # 卡片里内联的 HTML 上限（内联资源之后）


PICK_MIN, PICK_MAX = 2, 12


AUDIENCE = {"generic_list": USER_FACING, "external_link": USER_FACING, "local_map": USER_FACING, "image": USER_FACING, "html_widget": WRITERS}


# 每种卡原来的入口：工具开关和主动回合「先问再做」的闸认的是这些名字，经 result 出同一种东西照样按它判（entries）
ENTRY = {"letter": "widget.letter", "generic_list": "widget.list", "external_link": "widget.link", "local_map": "widget.map", "image": "widget.image",
         "html_widget": "widget.html", "file": "artifact.create_file"}


# 旧入口按内容认 shape
OLD_SHAPE = {"list": result_route.shape_of_list, "link": lambda a: "link", "image": lambda a: "images", "map": lambda a: "places",
             "letter": result_route.shape_of_letter, "html": lambda a: "interactive"}


# result 的参数说明，按用得上它的 shape 分段：这个受众出不了的 shape，它的参数也不列
PARAMS = [(("points", "compare", "report"), "title；points（几条都收，卡面显示前几条，其余进全文页）、table {columns, rows}、body_md 全文、sources [{title, url?}]"),
          (("checklist", "links"), "items [{title, subtitle?, send_text? | url?}]"), (("link",), "url、description"),
          (("places",), "places [{name, address, note?}]"), (("images",), "paths（工作区图片）、caption"),
          (("interactive",), "html 或 path（小工具：沙箱、不联网，height 80–1200 像素；大页面、多文件网站用 artifact.create_web）")]


# 卡片 HTML 的 CSP：脚本、样式只能内联，图片字体只认 data:/blob:，不发任何网络请求（端上 iframe 另加 sandbox，不带 allow-same-origin）
HTML_CSP = ("<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "img-src data: blob:; font-src data:; media-src data: blob:; connect-src 'none'; form-action 'none'; base-uri 'none'\">")


def _with_csp(html: str, head_extra: str = "") -> str:
    head = HTML_CSP + head_extra
    m = re.search(r"(?is)<head[^>]*>", html)
    if m:
        return html[:m.end()] + head + html[m.end():]
    m = re.search(r"(?is)<html[^>]*>", html)
    if m:
        return html[:m.end()] + "<head>" + head + "</head>" + html[m.end():]
    return f"<!doctype html><html><head><meta charset=\"utf-8\">{head}</head><body>{html}</body></html>"


def create_html_card(app, artifact_id: str, title: str, html: str, session_id: str | None, *,
                     height: int | float | None = None, head_extra: str = "",
                     delivery_owner: str | None = None, delivery: dict | None = None, **extra) -> dict:  # default-ok: None = 无交付归属（普通网页卡）
    """用已登记的网页生成沙箱预览，共用禁联网策略和高度限制。

    交付归属走通用 `delivery_owner` / `delivery`；旧调用方按 provider 登记的标识仍能识别归属。
    """
    from ...works.artifacts import delivery_owner_hooks, delivery_owner_items

    if delivery_owner is None and extra:
        for owner, hooks in delivery_owner_items():
            flag = getattr(hooks, "card_flag", None)
            if flag and extra.get(flag):
                delivery_owner = owner
                break
    if delivery_owner is not None and not isinstance(delivery_owner, str):
        raise TypeError("create_html_card() got invalid delivery_owner")
    if not delivery_owner and delivery is not None:
        raise TypeError("create_html_card() got delivery without delivery_owner")
    if not delivery_owner and extra:
        raise TypeError(f"create_html_card() got unexpected keyword arguments: {', '.join(sorted(extra))}")
    data = {"artifact_id": artifact_id, "title": title, "html": _with_csp(html, head_extra),
            "sandbox": "allow-scripts", "network": False, "url": f"/v1/artifacts/{artifact_id}/file"}
    if isinstance(height, (int, float)) and height:
        data["height"] = max(80, min(1200, int(height)))
    if delivery_owner:
        data["delivery_owner"] = delivery_owner
        if delivery is not None:
            data["delivery"] = delivery
        hooks = delivery_owner_hooks(delivery_owner)
        fn = getattr(hooks, "card_meta", None) if hooks is not None else None
        meta = {"delivery_owner": delivery_owner}
        if callable(fn):
            card_extra = fn(meta)
            if isinstance(card_extra, dict):
                data.update(card_extra)
    return app.presentations.create("html_widget", data, session_id)



def clone_html_card(app, data: dict, session_id: str | None) -> dict:
    """同一张网页卡要换一条消息挂时按原数据再建一张（旧消息仍留原卡）；建卡位置统一登记在这里。"""
    return app.presentations.create("html_widget", data, session_id)

async def _html(app, ctx, a):
    """内联 HTML 卡：html 字符串或工作区 html 文件 path；存成产物（相对路径资源内联），卡里带加了 CSP 的 HTML，点开全屏看产物。"""
    html, path, title = a.get("html"), str(a.get("path") or "").strip(), str(a.get("title") or "").strip()
    if bool(isinstance(html, str) and html.strip()) == bool(path):
        return {"error": "html 和 path 给一个：html 写整段 HTML，path 指向工作区里的 .html 文件"}
    vis = visible_session(app, ctx.session_id)
    if path:
        try:
            rel = ws_rel(app, path)
        except ValueError:
            return {"error": f"路径不在工作区里：{path}"}
        f = app.ws.path(rel)
        if not f.is_file() or f.suffix.lower() not in (".html", ".htm"):
            return {"error": f"工作区里没有这个 html 文件：{rel}"}
        if app.artifacts.is_upload(rel):
            return {"error": str(UploadNotArtifact(rel))}
        row = app.artifacts.register(rel, session_id=vis, title=title or None)  # 登记时相对路径资源已内联
        text = app.ws.path(row["path"]).read_text(errors="replace", encoding="utf-8")
        aid, title = row["artifact_id"], title or row["title"]
    else:
        if not title:
            m = re.search(r"(?is)<title[^>]*>(.*?)</title>", html)
            title = re.sub(r"\s+", " ", m.group(1)).strip()[:80] if m else "网页卡"
        r = app.artifacts.create(title, html, "html", session_id=vis)
        text, aid = app.ws.path(r["path"]).read_text(errors="replace", encoding="utf-8"), r["artifact_id"]
    if len(text.encode()) > HTML_MAX:
        return {"error": f"HTML 太大（内联资源后超过 {HTML_MAX >> 10} KB）；大的页面用 artifact.create_web"}
    p = create_html_card(app, aid, title, text, vis, height=a.get("height"))
    ctx.turn.setdefault("published", []).append(p["embed_token"])
    return {**p, "artifact_id": aid}


async def _image_picker(app, ctx, a):
    """图片选择卡：几张工作区图片（paths）或已登记的图片产物（artifact_ids），用户点选一张或几张；选完作为用户消息发回会话（chat.image_picker.select）。"""
    vis = visible_session(app, ctx.session_id)
    refs = [("path", p) for p in a.get("paths") or [] if isinstance(p, str) and p.strip()] + \
           [("artifact_id", x) for x in a.get("artifact_ids") or [] if isinstance(x, str) and x.strip()]
    if not PICK_MIN <= len(refs) <= PICK_MAX:
        return {"error": f"需要 {PICK_MIN}–{PICK_MAX} 张图（paths 或 artifact_ids）"}
    labels = [str(x).strip() for x in a.get("labels") or []]
    images = []
    for i, (k, v) in enumerate(refs):
        if k == "path":
            try:
                rel = ws_rel(app, v.strip())
            except ValueError:
                return {"error": f"路径不在工作区里：{v}"}
            if not app.ws.path(rel).is_file():
                return {"error": f"工作区里没有这个文件：{rel}"}
            if app.artifacts.is_upload(rel):
                return {"error": str(UploadNotArtifact(rel))}
            art = app.artifacts.register(rel, session_id=vis)
        else:
            art = app.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (v.strip(),))
            if not art:
                return {"error": f"没有这个产物：{v}"}
        f = app.ws.path(art["path"])
        if f.suffix.lower().lstrip(".") not in CHAT_IMAGE_EXT:
            return {"error": f"{art['path']} 不是聊天里能直接显示的图片（png/jpg/gif/webp）"}
        info = app.artifacts.file_info(art)
        size = image_size(f)
        images.append({"artifact_id": art["artifact_id"], "url": info["url"], "name": info["name"],
                       **({"label": labels[i]} if i < len(labels) and labels[i] else {}), **({"width": size[0], "height": size[1]} if size else {})})
    multiple = bool(a.get("multiple"))
    mx = max(1, min(len(images), int(a.get("max_select") or len(images)))) if multiple else 1
    data = {"prompt": str(a.get("prompt") or "").strip(), "images": images, "multiple": multiple, "max_select": mx}
    p = app.presentations.create("image_picker", data, vis)
    ctx.turn.setdefault("published", []).append(p["embed_token"])
    return {**p, "note": "把 embed_token 原样写进回复；用户选完，选择会作为他的下一条消息回来，不要替他选。"}


async def _file(app, ctx, a):
    from ...works.builders import tool_create_file

    fmt = str(a.get("format") or "").strip() or result_route.file_format()
    return await tool_create_file(app, ctx, {"format": fmt, "title": a.get("title"), "content": a.get("content") or result_route.as_markdown(a),
                                             **({"filename": a["filename"]} if a.get("filename") else {})})


BUILD = {"letter": artifact_letter, "generic_list": widget_list, "external_link": widget_link, "local_map": widget_map,
         "image": widget_image, "html_widget": _html, "file": _file}


def _shapes(audience: str | None = None, app=None) -> list[str]:
    """这个受众出得了的 shape。给了 app：按他现在的产出偏好会出的那种卡算，卡给这个受众、它的入口在设置里也开着才列（和调用时拦的是同一回事）。
    不给 app：路由表里某种产出偏好下出的卡给这个受众就算，不看开关。不给受众 = 不看受众。"""
    from ...chat.output_prefs import pref

    p = pref(app) if app is not None else None
    ok = lambda card: (audience is None or audience in AUDIENCE.get(card, WRITERS)) and (app is None or app.modules.tool_ok(ENTRY[card]))  # noqa: E731
    return [s for s, row in result_route.table().items()
            if (ok(result_route.card_for(s, p)) if p else any(ok(c) for k, c in row.items() if k != "label"))]


def _result_desc(audience: str | None = None, app=None) -> str:
    shapes = _shapes(audience, app)
    return ("交一份做出来的结果：说明它是什么（shape），程序按他的产出偏好选卡，返回 embed_token 原样写进回复。shape：" + result_route.describe(shapes) + "。"
            "按内容给参数：" + "；".join(text for need, text in PARAMS if set(need) & set(shapes)) + "；他点名文件格式时给 format。网址只用工具真实拿到的。")


def _route(app, a: dict) -> tuple[str, str]:
    """(shape, 卡种)；shape 不认识时卡种为空。"""
    from ...chat.output_prefs import pref

    shape = "deliverable" if str(a.get("format") or "").strip() else str(a.get("shape") or "").strip()
    return shape, (result_route.card_for(shape, pref(app)) if shape in result_route.shapes() else "")


def entries(app, display: str, a: dict) -> tuple[str, ...]:
    """这次 widget 调用除了它自己的名字，还要按哪些名字过工具开关和主动回合的闸：实际出的那种卡原来的入口；旧入口另外算上 result。
    新旧入口出同一种东西，受同样的拦。不是交结果的调用返回空。"""
    tool, _, act = display.partition(".")
    if tool != "widget" or act not in ("result", *OLD_SHAPE):
        return ()
    old = act != "result"
    try:
        card = _route(app, {**a, "shape": OLD_SHAPE[act](a), "format": None} if old else a)[1]
    except (TypeError, AttributeError):  # 参数类型不对：认不出 shape，handler 自己会报错
        card = ""
    return tuple(n for n in ("widget.result" if old else "", ENTRY.get(card, "")) if n and n != display)


async def _result(app, ctx, a):
    """交一份结果：shape 说明它是什么，按 policies/output.toml [route] 和产出偏好出卡（docs/design/cards.md）。"""
    shape, card = _route(app, a)
    if not card:
        return {"error": f"shape 只能是 {' / '.join(_shapes(ctx.audience, app))}"}
    aud = AUDIENCE.get(card)
    if aud and ctx.audience not in aud:
        return {"error": f"这里出不了 {shape} 这类结果的卡"}
    # 同一轮里交一模一样的结果（模型以为没交成、或点子执行被追问后重交）：沿用已出的那张卡，不再落一份产物 + 一张卡；
    # 只记成功的：结构性校验没过（table 不是 {columns, rows}、某行格子比列名多、shape 不对）的调用什么都没落，改完再交照常出卡。
    # 容量（要点几条、表格几行几列）不在校验里：放不下只影响卡面显示，内容照存（_letter_fit）。
    key = json.dumps([shape, {k: v for k, v in a.items() if k != "action"}], ensure_ascii=False, sort_keys=True, default=str)
    done = ctx.turn.setdefault("result_cards", {})
    if key in done:
        return {**done[key], "duplicate": True, "note": "同样的结果这一轮已经交过，沿用那张卡，embed_token 不变，不要再交一遍。"}
    r = await BUILD[card](app, ctx, a)
    if failed(r):
        return r
    done[key] = {**r, "shape": shape, "card": card}
    return done[key]


def _routed(old: str):
    async def handler(app, ctx, a):
        return await _result(app, ctx, {**a, "shape": OLD_SHAPE[old](a), "format": None})
    return handler


async def _state(app, ctx, a):
    """读或合并更新一张卡的 state：给 state 就合并并推给各端，不给就只读。只能动本会话（子 agent 往上找到的可见会话）里的卡。"""
    given = [str(a.get(k) or "").strip() for k in ("presentation_id", "embed_token")]
    pid = next((x for x in map(pres_mod.card_id, given) if x), "")
    if not pid:
        bad = next((x for x in given if x), "")
        return {"error": f"认不出这张卡：{bad}。给 presentation_id（wgt_…）或 embed_token（[[widget:wgt_…]]）" if bad else "给 presentation_id 或 embed_token"}
    try:
        p = app.presentations.get(pid)
    except KeyError:
        return {"error": f"没有这张卡：{pid}"}
    if p["session_id"] not in (None, ctx.session_id, visible_session(app, ctx.session_id)):
        return {"error": "这张卡不在这个会话里"}
    patch = a.get("state")
    if patch is None:
        return {"presentation_id": pid, "kind": p["kind"], "state": p["state"]}
    if not isinstance(patch, dict) or not patch:
        return {"error": "state 要是非空对象（合并进卡片现有状态）"}
    try:
        st = app.presentations.set_state(pid, patch)
    except ValueError as e:
        return {"error": str(e)}
    return {"presentation_id": pid, "kind": p["kind"], "state": st, "updated": True}


def register(reg, app=None) -> None:
    U, W = USER_FACING, WRITERS
    OBJS = {"type": "array", "items": {"type": "object"}}
    places = {"type": "array", "items": S({"name": STR, "address": STR, "note": STR}, ["name", "address"])}
    tbl = S({"columns": STRS, "rows": {"type": "array", "items": STRS}}, ["columns", "rows"])
    acts = {
        # 说明和 shape 按受众、按设置里的工具开关现算：关掉的那类卡不列（调了也会被拒，agent._exec_tool_body）
        "result": Action(_result, {}, ["shape"], audiences=W, desc_fn=lambda audience=None: _result_desc(audience, app),
                         params_fn=lambda audience=None: {"properties": {"shape": {"type": "string", "enum": _shapes(audience, app)},
                                                                         "format": {"type": "string"}, "filename": STR}}),
        "options": Action(create_options, {"prompt": STR, "options": STRS}, ["options"],
                          "一键选项卡：文字由你写，写成他会说的话；何时必须放见系统提示「卡片和选项」。每条消息最多一组。返回 embed_token，原样放在回复最后。"
                          "Tier 1 能直接做的（建定时任务、盯盘、提醒、记成一个目标）不要拿选项卡问「要不要」，当轮直接做完，事后告诉他。", audiences=U),
        # 旧入口（hidden）：历史会话和已有技能里的调用照常执行，按内容认出 shape 后走 result 的同一条路；不下发，result 的各类参数就取自这几个动作
        "list": Action(_routed("list"), {"title": STR, "items": OBJS}, ["items"], audiences=U, hidden=True),
        "link": Action(_routed("link"), {"url": STR, "title": STR, "description": STR}, ["url"], audiences=U, hidden=True),
        "image": Action(_routed("image"), {"paths": STRS, "caption": STR, "alt": STR}, ["paths"], audiences=U, hidden=True),
        "map": Action(_routed("map"), {"title": STR, "places": places}, ["places"], audiences=U, hidden=True),
        "letter": Action(_routed("letter"), {"title": STR, "byline": STR, "emoji": STR, "points": STRS, "sources": OBJS, "body_md": STR, "table": tbl},
                         ["title"], hidden=True),
        "html": Action(_routed("html"), {"html": STR, "path": STR, "title": STR, "height": INT}, [], audiences=W, hidden=True),
        "image_picker": Action(_image_picker, {"prompt": STR, "paths": STRS, "artifact_ids": STRS, "labels": STRS, "multiple": {"type": "boolean"}, "max_select": INT}, [],
                               f"图片选择卡：给 {PICK_MIN}–{PICK_MAX} 张图（paths 是工作区图片，artifact_ids 是已有的图片产物，比如刚生成的），让用户点选一张（默认）或几张（multiple=true，max_select 上限）。"
                               "labels 是每张图的短名字（可省）。用户选完，选择会作为他的下一条消息回来；发完卡就结束这轮，不要替他选。返回 embed_token。", audiences=U),
        "state": Action(_state, {"presentation_id": STR, "embed_token": STR, "state": {"type": "object"}}, [],
                        "读或更新一张卡的状态：presentation_id（wgt_…）或 embed_token（[[widget:wgt_…]]，光写 wgt_… 也行）指定卡；给 state 就合并进现有状态并推到各端（例如 html 卡的数据、进度），不给就只读。"
                        "用户点选写的 selected* 字段不能改。", audiences=U),
    }
    reg.register(action_tool("widget", "卡片：交结果（result，程序选卡）、一键选项、图片选择，或读写卡片状态。", acts, resident=True,
                             summary="聊天卡片：交结果、选项、图片选择、卡片状态", ask_first=("html",), approval="never"))
