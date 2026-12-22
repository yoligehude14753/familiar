# 手机读屏在 Core 这一侧（docs/design/screen-msg.md）。手机只报读到的事实，判断都在这里：
# plan()：screen.plan 回给手机的节奏（policies/ingest.toml [screen]，能热改；手机问不到用同样的默认值）。
# expand()：一次读屏一条上报（摘要 + 最大那个列表的结构事实 + 比上次新多出来的几行 + 识字结果）。新多出来的行哪些算有人发来的消息在这里定：
#   聊天 App 名单里的、或者两边都有气泡又不是并排格子的列表，有标题、列表在最底下；时间 / 系统提示（center）、读不出内容的图片行不算。
#   算的拆成 kind=chat 的几条，和通知走同一条事件链（android.screen_chat_item → im_patrol.drop_seen → inbox → event.in）。
from __future__ import annotations

from ..base import design
from ..base.rpc_base import Route

PLAN: dict = {"debounce_ms": 2000, "max_wait_ms": 6000, "slow_read_ms": 150, "slow_gap_factor": 20.0, "max_gap_ms": 60000, "ocr": True, "ocr_text_below": 20}


def plan() -> dict:
    p = design.policy("ingest")
    out: dict = {}
    for k, d in PLAN.items():
        v = p.get(f"screen.{k}", d)
        try:
            out[k] = bool(v) if isinstance(d, bool) else type(d)(v)
        except (TypeError, ValueError):
            out[k] = d
    return out


def _message_list(pkg: str, lst: dict) -> bool:
    from .inbox import IM_PACKAGES
    from .android import CHAT_PACKAGES

    if not str(lst.get("title") or "").strip() or lst.get("at_bottom") is not True or lst.get("side_by_side") is True:
        return False
    return pkg in CHAT_PACKAGES or pkg in IM_PACKAGES or lst.get("both_sides") is True


def expand(item: dict) -> list[dict]:
    """一条读屏上报 → [它自己, 算消息的新行各一条 kind=chat]。旧端直接报的 kind=chat 原样留着。"""
    lst = item.get("list")
    if item.get("kind") == "chat" or not isinstance(lst, dict):
        return [item]
    added = [r for r in lst.get("added") or [] if isinstance(r, dict)]
    pkg = str(item.get("package") or "")
    if not added or not _message_list(pkg, lst):
        return [item]
    ctx = [r for r in lst.get("before") or [] if isinstance(r, dict)]
    out = [item]
    for r in added:
        if r.get("side") != "center" and r.get("media") is not True and str(r.get("text") or "").strip():
            out.append({"kind": "chat", "ts_ms": item.get("ts_ms"), "package": pkg, "app": item.get("app"), "conversation": lst.get("title"),
                        "group": lst.get("group") is True, "both_sides": lst.get("both_sides") is True, "side": r.get("side"), "sender": r.get("sender"),
                        "text": r.get("text"), "before": ctx[-4:], **({"ocr": True} if lst.get("from") == "ocr" else {})})
        ctx.append(r)
    return out


def routes(app) -> "list[Route]":
    async def screen_plan(p, conn):
        return plan()

    return [Route("screen.plan", screen_plan, owner="U11-ingest", kind="read")]
