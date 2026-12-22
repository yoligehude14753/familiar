# artifact 工具：生成、修改、导出、分享和删除产物（文件、网页、网页应用）。（X35 拆分，纯搬家）
from __future__ import annotations

from typing import TYPE_CHECKING

from ...works.artifacts import UploadNotArtifact
from ...base.tool_api import Action, action_tool
from .. import ToolRegistry
from .._common import visible_session, ws_rel
from .._schema import INT, STR, WRITERS

if TYPE_CHECKING:
    pass


def create_file_card(app, artifact_id: str, session_id: str | None, *, chars: int | None = None) -> dict:
    """根据已登记的产物创建独立文件卡。RPC 没有会话时，由交付该卡的回复认领。"""
    row = app.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (artifact_id,))
    if not row:
        raise KeyError(artifact_id)
    data = app.artifacts.card(row)
    if chars is not None:
        data["chars"] = chars
    return app.presentations.create("file", data, session_id)


async def artifact_create(app, ctx, a):
    """卡建在用户看得到的会话（子 agent 往上找），token 记进本轮 published：子 agent 交回时带给父会话自动挂上，回复结束的 collect 不再重复建卡。"""
    vis = visible_session(app, ctx.session_id)
    r = app.artifacts.create(a["title"], a["content"], a.get("kind") or "markdown", session_id=vis, ext=a.get("ext"))
    p = create_file_card(app, r["artifact_id"], vis, chars=r["chars"])
    ctx.turn.setdefault("published", []).append(p["embed_token"])
    return {**r, **p}


async def artifact_publish(app, ctx, a):
    """把工作区里已有的文件挂成文件卡（以前做的、子 agent 写的、改完重交的）。卡建在用户看得到的会话里，本轮回复结束时挂上。"""
    path = (a.get("path") or "").strip()
    if not path:
        return {"error": "缺少参数 path"}
    try:
        rel = ws_rel(app, path)
    except ValueError:
        return {"error": f"路径不在工作区里：{path}"}
    file_path = app.ws.path(rel)
    if not file_path.is_file():
        return {"error": f"工作区里没有这个文件：{rel}"}
    if file_path.stat().st_size == 0:
        return {"error": f"{rel} 是空文件，先把内容写好"}
    if app.artifacts.is_upload(rel):
        return {"error": str(UploadNotArtifact(rel))}
    r = app.artifacts.publish(rel, visible_session(app, ctx.session_id), title=(a.get("title") or "").strip() or None)
    ctx.turn.setdefault("published", []).append(r["embed_token"])
    return {"artifact_id": r["artifact_id"], "path": rel, "name": r["file"].get("name"), "embed_token": r["embed_token"],
            "note": "把 embed_token 原样写进回复，文件卡会显示在那里。"}


def register(reg: ToolRegistry) -> None:
    """注册 artifact 工具（T16，懒加载组）。受众照旧工具：create/edit/inspect/list/status/actions/invoke/export 是 writers，delete/restore/share/unshare 只在用户对话里。"""
    from ...works.builders import FORMATS, TEXT_FORMATS, tool_create_app, tool_create_file, tool_create_web_static, tool_delete, tool_edit, tool_export, tool_inspect, tool_invoke_action, tool_list, tool_list_actions, tool_restore, tool_revert, tool_share, tool_status, tool_unshare, tool_version, tool_versions

    B, ARR = {"type": "boolean"}, {"type": "array", "items": {"type": "object"}}
    W, CHAT = WRITERS, frozenset({"chat", "side"})
    ID = {"artifact_id": STR}
    acts = {
        "create_file": Action(tool_create_file, {"format": {"type": "string", "enum": list(FORMATS + TEXT_FORMATS)}, "title": STR, "filename": STR, "content": STR,
                                                  "ext": STR, "html": STR, "slides": ARR, "sheets": ARR, "page_size": STR, "landscape": B, "accent": STR},
                              ["title"],  # format 不必填：只给 content 时按 markdown 生成（handler 的既有行为，必填会让契约和实现对不上）
                              "生成文件并登记成产物，返回 embed_token（文件卡）。format：docx（content 写 Markdown：标题、列表、表格、引用、代码、图片用工作区路径）；"
                              "pdf（content 写 Markdown，或 html 给整页 HTML；page_size A4/Letter，landscape）；pptx（slides：每页 {layout: title/section/bullets/two_column/image/table, "
                              "title, subtitle?, bullets?（字符串数组，嵌套数组是下一级）, left/right?: {title, bullets}, image?, caption?, table?: [[…]], notes?}，16:9）；"
                              "xlsx（sheets：每张 {name, rows: [[…]]（第一行是表头，= 开头是公式）, column_widths?, number_formats?: {列字母: 格式}, chart?: {type: bar/line/pie, "
                              "categories: 列号, values: [列号]}，列号从 0 起（A 列是 0），number_formats 的键写列字母或从 0 起的列号}；公式里不能用 WEBSERVICE、HYPERLINK 这类联网函数，会按文字存）；"
                              "markdown/text/csv/json/html/code（content 写全文；code 用 ext 写语言后缀 py、ts、sh…；html 里引用的工作区图片、css、js 会自动内联）。"
                              "给他看的结果（要点、对比、清单、没点名格式的报告）用 widget.result 交，不要存成 .md 代替卡片；他点名要文件格式时才用这里。filename 可选，不写用 title。", audiences=W),
        "create_web": Action(tool_create_web_static, {"title": STR, "files": ARR, "entry": STR}, ["title", "files"],
                             "做多文件静态网页（HTML/CSS/JS/图片），由 Familiar 托管成能直接打开的网址，返回 embed_token（网页卡）和 site_url。files: [{path, content}]，"
                             "图片等二进制用 {path, from: 工作区里的文件}；entry 默认 index.html。只能用相对路径互相引用；没有后端。要存数据用 localStorage（由 Familiar 代存，"
                             "每个网页最多 2 MB，换设备打开也在；sessionStorage 只在当前页面有效），不要用 cookie、IndexedDB。", audiences=W),
        "create_app": Action(tool_create_app, {"title": STR, "files": ARR}, ["title", "files"],
                             "做要反复打开用的交互式网页（记账、习惯打卡、小游戏、计算器）：和 create_web 一样托管、一样的 files 和 localStorage 规则，另补网页应用 manifest。"
                             "files 里必须有 index.html；页面加载时从 localStorage 读、改动立刻写回。返回 embed_token 和 site_url。之后接着改用 edit。", audiences=W),
        "edit": Action(tool_edit, {"artifact_id": STR, "old_string": STR, "new_string": STR, "replace_all": B, "file": STR, "title": STR, "content": STR, "html": STR,
                                   "slides": ARR, "sheets": ARR, "page_size": STR, "landscape": B, "accent": STR, "files": ARR, "delete_files": {"type": "array", "items": STR},
                                   "edits": {"type": "array", "items": {"type": "object", "properties": {"file": STR, "old_string": STR, "new_string": STR, "replace_all": B}}}},
                       ["artifact_id"],
                       "原地修改产物（同一个 artifact_id，每次改动记一版，旧版本用 versions / version / revert 取回），返回新的 embed_token、version（现在是第几版）"
                       "和 diff（这次实际改了什么：回复里只说 diff 里有的）。用 old_string/new_string 改局部（生成的文件改的是生成时的内容，"
                       "网页用 file 指定改哪个文件；只换正文，版式名、图片路径、公式、数字格式、图表设置不会被替换），或整份替换：docx/文本 用 content，pdf 用 content 或 html，pptx 用 slides，xlsx 用 sheets；"
                       "pdf 改纸张用 page_size（A4/A3/A5/Letter/Legal）、横版用 landscape，docx 也认 landscape，pptx 换主色用 accent（#RRGGBB）；网页可用 files 增改文件、delete_files 删文件，"
                       "一次改多处用 edits:[{file, old_string, new_string, replace_all?}]（按顺序改，任何一处没找到整次不改、记一版）；"
                       "title 改标题（文件名跟着改）。给了这个格式不认的字段会报错。", audiences=W),
        "versions": Action(tool_versions, ID, ["artifact_id"],
                           "列出产物的版本（第 1 版最早，最后一版是现在的）。用户要「之前那版」时先用它和 version 找，找不到就照实说没有。", audiences=W),
        "version": Action(tool_version, {"artifact_id": STR, "version": INT, "file": STR}, ["artifact_id", "version"],
                          "看某一版：文件清单、和上一版相比改了什么（diff）、网页的只读预览地址；给 file 时带上那一版这个文件的内容。", audiences=W),
        "revert": Action(tool_revert, {"artifact_id": STR, "version": INT}, ["artifact_id", "version"],
                         "把产物换回某一版的内容（记成新的一版，旧版本都还在），返回新的 embed_token 和 diff。要保留之后的某个改动，revert 后再用 edit 补上。", audiences=W),
        "inspect": Action(tool_inspect, {"artifact_id": STR, "path": STR}, [],
                          "查看产物的结构和内容：文档标题层级与正文、每页幻灯片、工作表行列与样例、PDF 文字、网页文件清单；给 artifact_id，或工作区里的 path。", audiences=W),
        "list": Action(tool_list, {"kind": STR, "query": STR, "limit": INT}, [],
                       "列出产物（最新在前）。kind: doc/slides/sheet/web/app 或具体类型（docx/pptx/xlsx/pdf/web_static/web_app/markdown/html/csv）；query 按标题筛。", audiences=W),
        "actions": Action(tool_list_actions, ID, ["artifact_id"], "列出这个产物能做的操作（export_pdf 另存 PDF、rebuild 按原内容重新生成）。", audiences=W),
        "invoke": Action(tool_invoke_action, {"artifact_id": STR, "operation": STR}, ["artifact_id", "operation"],
                         "执行 actions 列出的操作（operation 填操作名）。export_pdf 生成一个新的 PDF 产物；rebuild 原地重建。返回新的 embed_token。", audiences=W),
        "publish": Action(artifact_publish, {"path": STR, "title": STR}, ["path"],
                          "把工作区里已有的文件（pptx、docx、pdf、表格、图片、网页等）挂成文件卡给用户：以前做的、子 agent 写的、改完要重新交的都用它。"
                          "本轮新写进 outputs/ 的文件会自动挂卡，不用再调。返回 embed_token，原样写进回复。"),
        "share": Action(tool_share, ID, ["artifact_id"],
                        "用户要发给别人看时，给产物一个只读分享链接：share_url 不用登录就能看（unshare 撤销），url 是应用内地址。", audiences=CHAT,
                        approval_fn=lambda app, a: "ask" if getattr(app.cfg, "share_link_ask", False) and not app.artifacts.is_shared(str(a.get("artifact_id") or "")) else "never"),
        "unshare": Action(tool_unshare, ID, ["artifact_id"], "撤销产物的只读分享链接（之前发出去的 share_url 立刻打不开）。", audiences=CHAT),
        "export": Action(tool_export, {"artifact_id": STR, "to": {"type": "string", "enum": ["pdf", "zip", "original"]}}, ["artifact_id"],
                         "导出产物给用户下载：to=pdf 另存一份 PDF，zip 打包（网页整站或单个文件），original 原格式（默认）。返回下载卡的 embed_token 和下载地址。", audiences=W),
        "status": Action(tool_status, ID, ["artifact_id"], "看产物现在的状态：ready / missing、文件名、大小、最后修改时间、能不能原地改、网页地址。", audiences=W),
        "delete": Action(tool_delete, {"artifact_id": STR, "confirmed": {"type": "boolean"}}, ["artifact_id"],
                         "删除产物：移进回收站（30 天内可以 restore 恢复）。只认用户本人这一轮的话：他明确要删（或回答了你问的「要删吗」）才带 confirmed:true 调；"
                         "「别忘了带上删除线」「先别删」「要不要删？」这种不是要删。没带 confirmed 会回 needs_confirmation，先问他，等他回复同意再调一次。", audiences=CHAT),
        "restore": Action(tool_restore, ID, ["artifact_id"], "从回收站恢复产物（删除后 30 天内），文件卡和链接重新能打开。", audiences=CHAT),
    }
    reg.register(action_tool("artifact", "产物：生成、修改、查看版本、导出、分享和删除文件、网页与网页应用。", acts,
                             summary="生成和管理产物：Office/PDF/文本文件、托管网页和网页应用，修改、版本与回滚、导出、分享、删除与恢复",
                             read_only=("inspect", "list", "actions", "status"), volatile=("status",),
                             ask_first=("create_file", "create_web", "create_app", "edit", "revert", "invoke", "export"), approval="never"))
