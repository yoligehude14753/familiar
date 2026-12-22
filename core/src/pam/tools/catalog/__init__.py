# skill_search / skill_install / connector_search 三个目录类工具。（X35 拆分，纯搬家）
from __future__ import annotations

import asyncio
import shutil
from typing import TYPE_CHECKING

from ..skills.skills import pol as skill_pol
from ...base import toolfail
from ...base.tool_api import Tool
from .. import ToolRegistry
from .._schema import INT, STR, S

if TYPE_CHECKING:
    from ...app import App


def _catalog_on(app: "App") -> bool:
    return getattr(app, "inspiration", None) is not None and app.modules.enabled("inspiration")


async def _skill_search(app: "App", ctx, a):
    res = app.skills.find(a["query"], top_k=a.get("top_k"))
    hits = [{**h, "installed": True} for h in res["skills"]]
    out = {"query": a["query"], **res, "skills": hits}
    catalog = []
    if _catalog_on(app):
        k = max(0, int(skill_pol("search.catalog_top_k", 3)))
        found = await asyncio.to_thread(app.inspiration.search, a["query"], k) if k else {"candidates": []}
        catalog = found["candidates"]
        out["catalog"] = catalog
    if hits and catalog:
        note = ("skills 是已装好的：挑最具体的那个，先 file.read 读它的 SKILL.md 再照做；带 amends 的是对另一份的修订，两份一起读。"
                "catalog 是灵感库里还没装的（installed=false）：已装的都不对口、而 catalog 里有明显对口的，用 skill_install 装上再读它的 SKILL.md。")
    elif hits:
        note = "挑最具体的那个，先 file.read 读它的 SKILL.md 再照做；带 amends 的是对另一份的修订，两份一起读。"
    elif catalog:
        note = "已装的 skill 里没有匹配的；catalog 是灵感库里还没装的（installed=false）。有明显对口的就用 skill_install 装上，再 file.read 它的 SKILL.md 照做；都不对口就自己做。"
    else:
        note = "没有匹配的 skill；可以用 exec.run 和 web_search 自己做，做成了可复用的就存成 skill。"
    return {**out, "note": note}


def _skill_install_approval(app: "App", a: dict) -> str:
    """B10 / D-PAY-17：新装默认模型自己装灵感库 skill 要用户批准（会往工作区写文件并启用）；装过的（重复装只升级）和旧配置（skill_install_ask=false）不问。"""
    if not getattr(app.cfg, "skill_install_ask", False):
        return "never"
    cid = str(a.get("catalog_id") or "").strip()
    try:
        return "never" if cid and app.inspiration.adoption(cid) else "ask"
    except Exception:  # noqa: BLE001  灵感库没开 / 读不到：交给 handler 报错，不在这里卡人
        return "never"


async def _skill_install(app: "App", ctx, a):
    """把灵感库里的一个 skill 装进工作区并添加（同灵感库「添加」，幂等、只拷文件不执行脚本）；记下是 Agent 在哪个会话装的。"""
    cid = str(a.get("catalog_id") or "").strip()
    if not cid:
        return {"error": "缺 catalog_id（用 skill_search 结果 catalog 里的 catalog_id）"}
    if not _catalog_on(app):
        return {"error": "灵感库没开，装不了；照实告诉用户"}
    svc = app.inspiration
    existing = svc.adoption(cid)
    if existing and not existing["enabled"]:
        return {"catalog_id": cid, "installed": True, "enabled": False,
                "error": "用户在灵感库里停用了这个 skill：不要自己重新启用，也不要照它做；需要的话问用户"}
    if not existing:
        used = ctx.turn.setdefault("skill_installs", [])
        cap = int(skill_pol("install.max_per_turn", 2))
        if len(used) >= cap:
            return {"error": f"这一轮已经装了 {len(used)} 个 skill（{', '.join(used)}），先用装好的做；不要一次装一堆"}
        try:
            existing = await asyncio.to_thread(svc.add, cid, {"by": "agent", "session_id": ctx.session_id, "origin": ctx.origin})
        except KeyError:
            return {"error": f"灵感库里没有 {cid}（或它没有公开）；catalog_id 照 skill_search 结果写"}
        except ValueError as e:
            return {"error": str(e)}
        used.append(cid)
    else:
        await asyncio.to_thread(svc.upgrade, cid)  # 加过的：目录出了新版、本地没改过就顺手升上去
        existing = svc.adoption(cid) or existing
    ref = existing["skill_ref"]
    try:
        doc = await asyncio.to_thread(svc.catalog.get, cid)
    except KeyError:
        # 用户加过、后来下架了：本地那份照常能用（DEC-29）
        return {"catalog_id": cid, "skill": ref, "path": f"{app.skills.DIR}/{ref}/SKILL.md", "installed": True, "enabled": True,
                "delisted": True, "added_by": existing.get("added_by"), "needs": [],
                "note": "这个 skill 已从灵感库下架，但用户加过，本地那份照常能用：先 file.read 这个 path 的 SKILL.md 再照做。"}
    needs = []
    for p in doc.get("prerequisites", []):
        item = {"type": p["type"], "description": p["description"], "setup": p.get("setup", "")}
        if p["type"] == "runtime" and p.get("command"):
            item["ready"] = bool(shutil.which(p["command"]))
        needs.append(item)
    return {"catalog_id": cid, "name": doc["entry"]["name"], "skill": ref, "path": f"{app.skills.DIR}/{ref}/SKILL.md",
            "installed": True, "enabled": True, "added_by": existing.get("added_by"), "needs": needs,
            "note": "已装好并加进灵感库（只拷了文件，没跑任何脚本）。现在先 file.read 这个 path 的 SKILL.md，照它的步骤做；"
                    "needs 里 ready=false 的运行环境和缺的材料先补上或如实告诉用户。之后 skill_search 也能搜到它。"}


def _empty_note(why: "toolfail.Fail") -> str:
    """空结果给模型的一句：先说清为什么空（kind），再说这件事能不能换办法（R4：空不等于「你没配置」）。"""
    if why.kind == toolfail.Kind.MODULE_HIDDEN:
        return ("这些服务归的功能这版还没开放（不是用户少配了什么，他在设置里也打不开）：照实说现在做不了，"
                "不给配置步骤，也不要换别的办法替代。")
    if why.kind == toolfail.Kind.MODULE_OFF:
        return f"这些服务归的功能关着：要用得请用户到 设置 › 关于 › 开发者选项 打开「{why.subject}」；不要编连接流程，也不要说他没配置。"
    return "没有匹配的连接器：换个更有区分度的词再搜一次；确实没有就是没有，不要编连接流程，也不要编一个不存在的服务。"


async def _connector_search(app: "App", ctx, a):
    hits = app.connectors.search(a["query"], top_k=int(a.get("top_k") or 5))
    if hits:
        note = "先读 CONNECTOR.md，再用 exec.run 跑它的 status。文档存在不代表已连接。"
        if any(h["connected"] == "disconnected" for h in hits):
            note += f"标着 disconnected 的是用户断开的服务：请用户在「{app.connectors.entry()}」里重新连接，不要换别的办法绕过去。对用户说 name，不说 id。"
        return {"query": a["query"], "connectors": hits, "note": note}
    why = app.connectors.why_empty(a["query"])  # 模块关着 / 真没有 / 查询不匹配：结构里分得清，note 按 kind 说话
    # 搜索本身跑通了（没有结果是正常返回），但「为什么空」要说清：fail 结构 + 人话都由这一层给，
    # 不写成 error（那会让一次没结果的搜索被当成工具失败），替换任务闸按 fail.kind 认这条缺口。
    return {"query": a["query"], "connectors": hits, "note": _empty_note(why), "fail": why.as_dict(),
            "user_wording": toolfail.guidance(why)}


def register(reg: ToolRegistry) -> None:
    T = reg.register
    # T26 skill_search / connector_search
    T(Tool("skill_search", "检索 skill（可复用的做法）。用任务目标和有区分度的词搜；精确名排第一，默认 5 条、最多 20 条，has_more 表示还有。返回名字、短描述和 SKILL.md 路径。"
           "灵感库开着时另带 catalog：灵感库里还没装的候选（installed=false，用 skill_install 装）。",
           S({"query": STR, "top_k": INT}, ["query"]), _skill_search, resident=True, read_only=True, approval="never"))
    T(Tool("skill_install", "把 skill_search 结果 catalog 里的一个灵感库 skill 装进工作区（同用户在灵感库点「添加」：只拷文件、不跑脚本，重复装不变）。"
           "已装的都不对口、catalog 里有明显对口的才装，一轮最多装 2 个；装完返回 SKILL.md 路径，先读它再照做。用户停用过的不会重新启用。",
           S({"catalog_id": STR}, ["catalog_id"]), _skill_install, resident=True, audiences=frozenset({"chat", "side", "subagent", "worker"}),
           approval_fn=_skill_install_approval, scope_fields=("catalog_id",), approval="never"))
    T(Tool("connector_search", "检索连接器文档（各个服务怎么连、有哪些命令）。只返回说明文档，不返回用户内容。",
           S({"query": STR, "top_k": INT}, ["query"]), _connector_search, resident=True, read_only=True, approval="never"))
