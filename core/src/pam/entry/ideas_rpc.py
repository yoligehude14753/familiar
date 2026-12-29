# 点子的接口（ideas.*）：从 rpc.py 搬来（X37 批 ③），行为与返回结构不变。

from __future__ import annotations

import asyncio
import logging

from ..base import locale as i18n
from ..jobs import bg
from ..store.db import write_off_loop
from ..store.events import IDEAS_UPDATED
from ..feeds.ideas import SOURCES as IDEA_SOURCES, pick_icon
from ..base.rpc_base import Route, RpcError, need


log = logging.getLogger("pam.ideas_rpc")

MAX_IDEAS_RANGE = (1, 20)  # 与 conf/config_check.py 里 ideas.max_ideas 的范围一致


def routes(app, background) -> "list[Route]":
    # ---------- ideas / goals / tasks ----------
    async def ideas_list(p: dict, conn) -> dict:
        """点子页列表（specs/ideas-cards.md K1）：只下发列表要显示的字段；数组顺序即显示顺序（hero → 各分区）。"""
        return await bg.current().thread(read_ideas, kind="control_read", name="ideas.list")

    def read_ideas() -> dict:
        # brief 也会读取进行中点子的审批状态，整页一起离开事件循环。
        out = []
        for i in app.ideas.sectioned():
            # 只下发列表行要画的字段（K1）；状态、会话、赞踩、分类等详情字段走 ideas.get
            b = app.ideas.brief(i)
            out.append({"idea_id": b["idea_id"], "icon": pick_icon(i.get("icon") or "", i.get("domain")), "title": b["title"], "summary": b["summary"],
                        "labels": {"source": i.get("source") if i.get("source") in IDEA_SOURCES else None, "date": i.get("date_label") or ""},
                        "build_status": b["build_status"], "section": i["section"]})
            if b.get("catalog_id"):
                out[-1].update(catalog_id=b["catalog_id"], catalog_version=b["catalog_version"])
        return {"ideas": out}

    async def ideas_get(p: dict, conn) -> dict:
        """点子详情（ideas-detail C01）：不按状态过滤；不下发 action、契约、signal、分数、lane。"""
        need(p, "idea_id")
        return {"idea": await bg.current().thread(app.ideas.detail, p["idea_id"], kind="control_read", name="ideas.get")}

    async def ideas_generate(p: dict, conn) -> dict:
        """手动生成点子：后台跑 ideas.generate（force，跳过"无新信号"短路），立即返回；完成由 ideas.generate 照常发 ideas.updated，失败补发 change=failed。"""
        mx = None
        if p.get("max_ideas"):
            try:
                mx = int(p["max_ideas"])
            except (TypeError, ValueError, OverflowError):
                raise RpcError("bad_request", "max_ideas 必须是整数") from None
            if not MAX_IDEAS_RANGE[0] <= mx <= MAX_IDEAS_RANGE[1]:  # 和 config 里 ideas.max_ideas 同一范围；它会直接进提示词和 schema 的 maxItems
                raise RpcError("bad_request", f"max_ideas 必须在 {MAX_IDEAS_RANGE[0]}–{MAX_IDEAS_RANGE[1]} 之间")

        async def run():
            try:
                return await app.ideas.generate(max_ideas=mx, trigger="manual", force=True)
            except Exception:
                # 原始异常只进日志；事件只带错误码，端上若接这个事件按码出文案，不会把原始错误露给用户
                log.exception("ideas.generate failed")
                app.bus.emit(IDEAS_UPDATED, {"change": "failed", "error": "generate_failed"})
                raise

        background(run())
        return {"job": "started"}

    async def ideas_execute(p: dict, conn) -> dict:
        """C03：进行中 / 已完成不重跑（回原会话），没做成在同一会话重试，忽略 / 失效 / 过期回 idea_unavailable。"""
        need(p, "idea_id")
        from ..feeds.ideas import IdeaUnavailable

        if p.get("materials") is not None and (not isinstance(p["materials"], dict) or
                not all(isinstance(k, str) and isinstance(v, str) for k, v in p["materials"].items())):
            raise RpcError("bad_request", "materials 必须是前置 ID 到 file_id 的对象")
        try:
            idea = await bg.current().thread(app.ideas.get, p["idea_id"], kind="control_read", name="ideas.execute")
            if idea.get("catalog_id") and app.modules.enabled("inspiration") and idea["build_status"] not in ("in_progress", "complete"):
                await app.inspiration.refresh_readiness(idea["catalog_id"], mode="user", materials=p.get("materials"))
            loop = asyncio.get_running_loop()

            def claim_and_start():
                status, sid, retry = app.ideas.claim(p["idea_id"], p.get("materials"))
                if status == "accepted":
                    # 领取一旦提交，即使请求此时被取消，也必须把执行交回事件循环。
                    loop.call_soon_threadsafe(background, app.ideas.do(p["idea_id"], session_id=sid, retry=retry))
                return {"session_id": sid, "status": status}

            return await write_off_loop(claim_and_start)
        except IdeaUnavailable as e:
            message = i18n.t("idea.unavailable", i18n.effective(app))
            if e.readiness and e.readiness.get("blockers"):
                en = i18n.effective(app) == "en"
                labels = {"connection_required": "连接所需服务" if not en else "Connect the required service",
                          "material_required": "提供所需材料" if not en else "Provide the required material",
                          "runtime_missing": "准备所需运行环境" if not en else "Prepare the required runtime",
                          "device_offline": "连接所需设备" if not en else "Connect the required device",
                          "fixture_missing": "示例材料暂不可用" if not en else "Demo fixture is unavailable",
                          "package_invalid": "技能包无法使用" if not en else "The skill package is invalid"}
                detail = "；".join(labels.get(b["code"], b.get("message", "")) for b in e.readiness["blockers"])
                if detail:
                    message += f"：{detail}"
            raise RpcError("idea_unavailable", message) from e

    async def ideas_feedback(p: dict, conn) -> dict:
        need(p, "idea_id", "kind")
        if p["kind"] == "dismiss":
            await write_off_loop(app.ideas.dismiss, p["idea_id"])
        elif p["kind"] in ("like", "dislike", "none"):
            await write_off_loop(app.ideas.feedback, p["idea_id"], p["kind"])
        else:
            raise RpcError("bad_request", "kind 取 like / dislike / none / dismiss")
        return {}

    return [
        Route("ideas.list", ideas_list, owner="U25-entry-shell", kind="read"),
        Route("ideas.get", ideas_get, owner="U25-entry-shell", kind="read"),
        Route("ideas.generate", ideas_generate, owner="U25-entry-shell", kind="write", audience="cli"),
        Route("ideas.execute", ideas_execute, owner="U25-entry-shell", kind="write"),
        Route("ideas.feedback", ideas_feedback, owner="U25-entry-shell", kind="write"),
    ]
