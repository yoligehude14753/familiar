# file 工具在工作区里的读写：写保护、写后提交、.doc 等 Office 老格式转换、图片交给能看图的模型。（X35 拆分，纯搬家）
from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from ...base import design, textread, locale as i18n
from ...guard import subproc
from ...jobs import bg
from ...base.imgmeta import CHAT_IMAGE_EXT, image_size
from ...base.tool_api import ToolContext
from ...store.workspace import version_note
from .._common import ws_rel
from .._schema import USER_FACING

if TYPE_CHECKING:
    from ...app import App


PROTECTED = ("MEMORY.md", "USER.md", "SOUL.md", "IDENTITY.md", "AGENTS.md", "TOOLS.md")  # 子 agent / 定时 worker 只读（逆向 B3；人设文件归主助理）


DIARY = re.compile(r"^memory/\d{4}-\d{2}-\d{2}\.md$")


def _guard_write(app: "App", ctx: ToolContext, path: str, mode: str) -> str:
    if ctx.turn.get("project_id"):
        return ws_rel(app, path)
    rel = ws_rel(app, path, fold=PROTECTED)
    bots = getattr(app, "bots", None)
    if rel == "USER.md" and bots is not None and bots.bot_of_session(ctx.session_id):  # 多 Bot（collab.md §3.2）：USER.md 共用、只有主 Bot 写
        raise PermissionError("Only the main assistant can edit your profile. Other assistants can use their own memory." if i18n.effective(app) == "en"
                              else "只有主助理能修改你的资料，其他助理可以在各自的记忆里记录。")
    if ctx.audience in ("subagent", "worker") and rel in PROTECTED:
        raise PermissionError("This information is read-only here. Include any changes in the result." if i18n.effective(app) == "en"
                              else "这些内容在这里是只读的，请把要补充的内容写进结果里。")
    if rel == "AGENTS.md":  # 模型自己的指令（每轮注入）：只有用户本人的对话里才能直接改；后台 / 定时 / 主动回合想改的走「提议 + 用户确认」（mem/agents_proposals，用户 Q13）
        from ...base.tool_api import user_driven

        if not user_driven(ctx):
            raise PermissionError("只能在用户的对话里按要求修改做事规则。请把建议写进结果，交给用户确认。" if i18n.effective(app) != "en"
                                  else "Only change instructions at the user's request in their chat. Include suggested changes in the result for approval.")
    from ...initiative.proactive_settings import guard_write

    guard_write(ctx, rel, app)
    if rel.startswith(("memory/people/", "memory/groups/")) and ctx.audience in ("chat", "side", "subagent", "worker", "delivery") \
            and not design.policy("relationships").get("pages.chat_write", False):  # R-REL-08：人物页只有 relationships 管线一个写手
        raise PermissionError("People pages are kept by the background process: record the user's own words with memory.note" if i18n.effective(app) == "en"
                              else "人物页由后台整理：把用户的原话用 memory.note 记下")
    if rel in ("MEMORY.md", "USER.md") and ctx.audience in USER_FACING and design.policy("memory").get("note.single_writer", True):
        raise PermissionError("Profiles and memories are organized automatically. Use memory.note to record new details." if i18n.effective(app) == "en"
                              else "资料和记忆会自动整理。需要记录时请用 memory.note。")
    app.skills.guard_write(rel)  # R-SK-06：自带 skill 只读，改做法走 amends
    if DIARY.match(rel) and mode != "append" and app.ws.path(rel).exists():
        raise PermissionError("Only append to diary entries. Use mode=append." if i18n.effective(app) == "en" else "日记只追加，请用 mode=append。")
    return rel


async def after_write(app: "App", rel: str, sid: str | None = None) -> dict:
    """只提交并同步这一个文件，返回版本记录结果。"""
    app.skills.after_write(rel)  # R-SK-07：学到的 skill 被会话改过就转为非托管
    fut = app.ws.commit(f"agent write {rel}", paths=[rel])
    if sid:
        app.persona.self_wrote(sid, rel)  # 本会话自己改的人设文件不给自己发改动通知；IDENTITY 变了发 identity.updated
    from ...mem.memory_files import files_changed  # 记忆页（A3:memory-ui）收到后重拉

    if rel == "MEMORY.md" or (rel.startswith("memory/") and rel.endswith(".md")):
        async def index_written():
            await app.memory.areindex_files({rel})
            files_changed(app, rel)

        # 文件已经落盘。即使回合在等待全量重建时取消，也要把这一版同步到索引。
        await asyncio.shield(bg.spawn(index_written(), name="memory.index_written"))
    else:
        files_changed(app, rel)
    if rel == "PROACTIVE_PREFERENCES.md":  # 聊天里改了这个文件：受管块被删或改坏就按 policy 补回（proactive-ui PU-16）
        from ...initiative.proactive_settings import refresh_block

        refresh_block(app)
    return await version_note(fut)


OFFICE_READ = (".pptx", ".docx", ".xlsx", ".pdf")


def is_image(path: str) -> bool:
    return Path(path).suffix.lower().lstrip(".") in CHAT_IMAGE_EXT


async def look_image(app, ctx, rel: str, a: dict, extra: dict | None = None) -> dict:
    """file.read 读到图片：交给能看图的模型（phone_vision.look），结果里是它看到的内容；没看成也给路径，图还能用 widget.result（shape=images）给用户看。"""
    from ...phone import phone_vision

    f = app.ws.path(rel)
    size = image_size(f)
    got = await phone_vision.look(app, f, str(a.get("question") or ""), ctx.session_id)
    out = {**(extra or {}), "path": rel, "bytes": f.stat().st_size, **({"width": size[0], "height": size[1]} if size else {})}
    if "seen" in got:
        return {**out, **got, "note": "seen 是看图的模型照着图写的，你自己没有看到图；要给用户看这张图用 widget.result（shape=images，paths 给上面的 path）。"}
    return {**out, "unseen": got["unseen"], "note": "图没看成，不要描述图里的内容；图在工作区的 path，要给用户看用 widget.result（shape=images）。"}


async def read_local(app, ctx, a, reads):
    path = a.get("path") or a.get("file_path")
    if not path:
        return {"error": "缺少参数 path"}
    rel = ws_rel(app, path)
    if not app.ws.path(rel).exists():
        return {"error": f"文件不存在：{rel}"}
    if ctx.turn.get("project_id") and app.ws.path(rel).is_dir():
        from itertools import islice

        names = (child.name + ("/" if child.is_dir() else "") for child in app.ws.path(rel).iterdir()
                 if not child.name.startswith(".") and child.name != "ITERATION.md" and not child.is_symlink())
        entries = list(islice(names, 201))
        return {"directory": rel, "entries": sorted(entries[:200]), "truncated": len(entries) > 200}
    reads.mark_read(ctx.session_id, rel, _digest(app, rel))
    if is_image(rel):
        return await look_image(app, ctx, rel, a)
    ext = Path(rel).suffix.lower()
    if ext in OFFICE_READ:  # 二进制文档按文本读会解码失败（MVP T8 读上一版 pptx）：给结构和正文摘录
        from ...works.builders import outline, outline_file

        project = ctx.turn.get("project_id")
        row = None if project else app.db.one("SELECT artifact_id FROM artifacts WHERE path=? AND deleted=0", (rel,))
        extra = {"artifact_id": row["artifact_id"]} if row else {}
        if ext == ".pdf":  # PDF 先抽文本层：正文按 offset/limit 分页给，模型才拿得到里面的数字和条款（6F V2-M11 报销制度）
            from ...base import pdfread

            got = await pdfread.read_pdf(app.ws.path(rel), a.get("offset") or 1, a.get("limit") or pdfread.PDF_LINE_LIMIT)
            if got["source"] == "pdf_text":
                return {"path": rel, **extra, **got}
        info = await asyncio.to_thread(outline_file, app.ws.path(rel)) if project else outline(app, {"path": rel})
        if ext == ".pdf":
            return {"path": rel, **extra, **info, "source": "pdf_scan", "chars": 0,
                    "note": "这是扫描件，PDF 里没有文本层，只能给结构（页数和每页开头的摘录），正文读不到；要正文得先 OCR（exec.run 跑 ocrmypdf，再用 file.read 读回来）。"
                            + ("要改这份就用 artifact.edit（带上 artifact_id），改动会记成新的一版、上一版还在。" if row else "")}
        if project:
            return {"path": rel, **info}
        return {"path": rel, **info, **extra,
                "note": "这是文档的结构和正文摘录，不是原始字节。要全文请先转为文本，再用 file.read 分页。" + ("要改这份就用 artifact.edit（带上 artifact_id），改动会记成新的一版、上一版还在。" if row else "")}
    if ext in textread.LEGACY_OFFICE:
        return await _convert_office(app, rel, ext[1:] + "x")
    got = await asyncio.to_thread(textread.read_file, app.ws.path(rel), a.get("offset") or 1, a.get("limit") or textread.LINE_LIMIT)
    if got.get("binary"):
        return {"path": rel, "error": f"{rel} 是二进制文件（{got['bytes']} 字节），不能按文本读"}
    return {"path": rel, **got}


async def _convert_office(app, rel: str, target: str) -> dict:
    """将 .doc/.xls/.ppt 转成对应的 OOXML 文件，再提取结构和正文。"""
    import shutil
    import tempfile

    from ...works.builders import outline_file

    src = app.ws.path(rel)
    format_name = "旧版 Office"
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / f"{src.stem}.{target}"
        if exe:  # 独立的用户配置目录：几个转换同时跑不抢同一把锁
            cmd = [exe, f"-env:UserInstallation={Path(d, 'profile').as_uri()}", "--headless", "--convert-to", target, "--outdir", d, str(src)]
        elif sys.platform == "darwin" and target == "docx" and shutil.which("textutil"):
            cmd = ["textutil", "-convert", "docx", "-output", str(out), str(src)]
        else:
            return {"path": rel, "error": f"{rel} 是{format_name} 格式，这台 Familiar 上没有能转换它的程序（LibreOffice），读不出正文；"
                                          f"可以请用户另存成 .{target} 再发"}
        try:  # 超时 / 用户停止 / 这一轮被撤：subproc.run 都会把转换程序整组结束，不留在后面占内存和用户配置目录
            await subproc.run(cmd, 90, stderr=asyncio.subprocess.DEVNULL)
        except (asyncio.TimeoutError, TimeoutError):
            return {"path": rel, "error": f"{rel} 转换超时，读不出正文"}
        if not out.is_file():
            return {"path": rel, "error": f"{rel} 转换失败（文件可能坏了或加了密码），读不出正文"}
        info = await bg.current().thread(outline_file, out, kind="media_prep", name="file.office_outline", settle=True)
    return {"path": rel, **info, "note": f"这是{format_name} 文件转换后的结构和正文摘录，不是原始字节。"}


def _digest(app, rel: str) -> str:
    import hashlib

    f = app.ws.path(rel)
    if not f.is_file():
        return ""
    h = hashlib.sha256()
    with open(f, "rb") as fh:  # 分块算：大文件不整份读进内存（file.read 本身也是流式读）
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


async def write_local(app, ctx, a, reads):
    mode = a.get("mode") or "overwrite"
    rel = _guard_write(app, ctx, a["path"], mode)
    # 照 Muse（H1）：overwrite 只能覆盖本会话读过的文件，避免盲写盖掉后台作业刚改过的内容
    if mode == "overwrite" and app.ws.path(rel).exists() and app.ws.read(rel).strip():
        if not reads.was_read(ctx.session_id, rel):
            return {"error": f"{rel} 已存在而这次会话还没读过：先 file.read 看当前内容，再整份覆盖，或改用 file.edit / mode=append"}
        seen, cur = reads.read_digest(ctx.session_id, rel), _digest(app, rel)
        if seen and seen != cur:  # 未读过的新版本不能覆盖；冲突回执不带正文，也不更新已读指纹。
            return {"error": f"{rel} 在你读过之后被别处改过了，这次没有写入。请用 file.read 重读后再改（改局部用 file.edit）",
                    "path": rel, "conflict": True, "total_lines": len(app.ws.read(rel).splitlines())}
    text = a["content"]
    if mode == "append":
        cur = app.ws.read(rel)
        text = (cur.rstrip() + "\n" if cur.strip() else "") + text
    if not ctx.turn.get("project_id") and (bad := app.skills.check_write(rel, text)):
        return {"error": bad}
    app.ws.write(rel, text if text.endswith("\n") else text + "\n")
    reads.mark_read(ctx.session_id, rel, _digest(app, rel))  # 自己刚写下的就是最新版
    note = {} if ctx.turn.get("project_id") else await after_write(app, rel, ctx.session_id)
    ctx.turn.setdefault("written", set()).add(rel)  # 回复结束时 artifacts.collect 据此把写出的 .md/.html/.csv 交付物登记成文件卡
    return {"path": rel, "mode": mode, "chars": len(a["content"]), **note}


async def edit_local(app, ctx, a, reads):
    rel = _guard_write(app, ctx, a["path"], "edit")
    cur = app.ws.read(rel)
    old, new = a["old_string"], a["new_string"]
    n = cur.count(old) if old else 0
    if n == 0:
        return {"error": "old_string 没找到；先 file.read 看原文再改"}
    if n > 1 and not a.get("replace_all"):
        return {"error": f"old_string 出现 {n} 次；给更长的上下文或 replace_all=true"}
    text = cur.replace(old, new) if a.get("replace_all") else cur.replace(old, new, 1)
    if not ctx.turn.get("project_id") and (bad := app.skills.check_write(rel, text)):
        return {"error": bad}
    app.ws.write(rel, text)  # 读、比对、写之间没有让出：按此刻的最新内容改
    if reads.was_read(ctx.session_id, rel):
        reads.mark_read(ctx.session_id, rel, _digest(app, rel))
    note = {} if ctx.turn.get("project_id") else await after_write(app, rel, ctx.session_id)
    return {"path": rel, "replaced": n if a.get("replace_all") else 1, **note}
