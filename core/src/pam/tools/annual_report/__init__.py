# annual_report 工具（v3.3）：一个 action 工具 annual_report(action=usage|generate|reangle|restyle|latest)，
# 各动作分别转发给同名 RPC 实现（pam/annual_report/rpc.py），口径全在那一边；这里只做三件事：
# 参数整理、异常换成给模型看的结果（err）、把选中的年报卡记进本轮回复。
# v3.3：产出是 **5 屏**（p1 年度账单 / p2 与谁共事 / p3 时间节律 / p4 主题与标签 / p5 收官海报），没有第 6 屏；
# 新增 reangle（只重算第 5 屏的视角，不重扫盘）；restyle 留作对齐入口，值一律折成视角。
from __future__ import annotations

import logging
import sqlite3
from functools import partial  # Bg.thread 只收位置参数：业务关键字必须先用 partial 绑进 fn
from typing import TYPE_CHECKING, Any

from ...base import clock
from ...base.rpc_base import RpcError
from ...base.tool_api import Action, action_tool
from ...chat.presentations import card_id
from ...jobs import bg as jobs_bg
from .. import ToolRegistry, err
from .._schema import STR
from ..artifact import create_file_card

if TYPE_CHECKING:
    from ...app import App
    from ...base.tool_api import ToolContext

CHAT = frozenset({"chat", "side"})  # 聊天与旁聊，与 artifact 工具同一个叫法；主动产出 / 子任务不经这里

# ctx.turn 上的标记：这一轮已经把成品（卡片 / 网页 / 文件卡）交出去了，回复里不再摆选项（用户 12-17）。
# 键名故意是**通用的**（不叫 no_options / annual_report）：判据是「交没交成品」，不是「是不是年报」——
# 别的产物类工具打同一个键就自动复用这条拒绝，tools/reply 也只认这个键、不认是哪个工具交的。
DELIVERABLE_DELIVERED = "deliverable_delivered"
# 保留别名（值不变）：老代码 / 既有测试仍按 NO_OPTIONS 读这个键，语义已经是「成品已交付」。
NO_OPTIONS = DELIVERABLE_DELIVERED

log = logging.getLogger(__name__)


def _mark_control_input(app: "App", ctx: "ToolContext", action: str) -> dict[str, Any] | None:
    """固定当前会话的真实输入消息 id，并为以后重扫合并一个内部用途标志。

    `ctx.turn["user_mid"]` 是 `_save_input` 在新建 / 认领排队输入两条路径写下的消息主键，
    不是回合 id。没有聊天输入（定时 / RPC）时不猜最近一句；有会话但定位不到输入时返回
    空 user_mid，让扫描端本轮停用该会话的引文而仍计入能核实的用量。
    """
    session_id = str(getattr(ctx, "session_id", "") or "")
    turn = getattr(ctx, "turn", None)
    user_mid = str(turn.get("user_mid") or "") if isinstance(turn, dict) else ""
    if not session_id:
        return None
    if user_mid:
        try:
            from ...annual_report.privacy import REPORT_CONTROL_META_KEY

            setter = getattr(getattr(app, "session_store", None), "message_meta_set", None)
            if callable(setter):
                changed = setter([user_mid], {REPORT_CONTROL_META_KEY: action}, role="user")
                try:
                    persisted = int(changed) > 0
                except (TypeError, ValueError):
                    persisted = False
                if not persisted:
                    log.warning(
                        "annual_report 控制输入标记未持久化 action=%s mid=%s returned=%r；本轮仍用即时边界排除",
                        action, user_mid, changed)
            else:
                log.warning(
                    "annual_report 控制输入标记未持久化 action=%s mid=%s：message_meta_set 不可用；本轮仍用即时边界排除",
                    action, user_mid)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, sqlite3.Error) as exc:
            # 写标志失败不挡本轮：下面的即时边界仍排除这条消息；下一次重扫缺少持久标志则是降级风险。
            log.warning("annual_report 控制输入标记写入失败 action=%s mid=%s: %r", action, user_mid, exc)
    # 受理时点冻结费用快照上界：已经在库里的真实轮次保留；工具开跑后新落库的本轮核对/生成轮次
    # 不追补进这次年报 census（数据库行本身不删，供 API 账单与以后快照使用）。
    return {"session_id": session_id, "user_mid": user_mid, "captured_at": clock.now_local().timestamp()}


def attach_card(ctx: "ToolContext", r: dict) -> dict:
    """聊天只挂一张可翻阅的年报。预览不可用时才挂文件卡。

    工具返回体给模型看的顶层原有引用也必须指向同一张选中卡。RPC
    自身仍保留原文件卡引用，服务既有客户端；这里仅生成供模型继续写回复的副本，
    避免模型照抄顶层旧 token 时把文件卡和预览卡同时绑到一条消息。
    """
    preview = r.get("preview")
    use_preview = bool(
        isinstance(preview, dict)
        and (preview.get("presentation_id") or card_id(preview.get("embed_token")))
    )
    if use_preview:
        card = preview
    else:
        card = r
    tok = card.get("embed_token")
    pid = card.get("presentation_id") or card_id(tok)
    if pid:
        ids = ctx.turn.setdefault("attach_ids", [])
        if pid not in ids:
            ids.append(pid)
            if tok:
                ctx.turn.setdefault("published", []).append(tok)
        ctx.turn[DELIVERABLE_DELIVERED] = True
    if use_preview and pid:
        return {**r, "presentation_id": pid, "embed_token": tok}
    return r


def _deliver_report(app: "App", ctx: "ToolContext", result: dict) -> dict:
    """为聊天选一张有效年报卡。已被历史消息认领的预览重建一张，历史消息仍持有原卡。"""
    if not result.get("ok"):
        return result
    pid = result.get("presentation_id") or card_id(result.get("embed_token"))
    try:
        card = app.presentations.get(pid)
    except KeyError as exc:
        return err(exc)
    if card["kind"] != "file" or not result.get("artifact_id") or card["data"].get("artifact_id") != result["artifact_id"]:
        return {"error": "年度总结的文件卡与产物不匹配"}
    preview = result.get("preview")
    preview_pid = (preview.get("presentation_id") or card_id(preview.get("embed_token"))) if isinstance(preview, dict) else None
    if preview_pid:
        try:
            preview_card = app.presentations.get(preview_pid)
        except KeyError:
            preview_card = None
        if (preview_card is None or preview_card["kind"] != "html_widget"
                or preview_card["data"].get("artifact_id") != result["artifact_id"]
                or not preview_card["data"].get("html")):
            preview = None
            result = {**result, "preview": None}
        elif preview_card["message_id"] or preview_card["session_id"] not in (None, ctx.session_id):
            from ..widget import clone_html_card
            fresh_preview = clone_html_card(app, preview_card["data"], None)
            preview = {**preview, "presentation_id": fresh_preview["presentation_id"],
                       "embed_token": fresh_preview["embed_token"]}
            result = {**result, "preview": preview}
    if (not preview and (card["message_id"] or card["session_id"] not in (None, ctx.session_id))):
        fresh = create_file_card(app, result["artifact_id"], None)
        result = {**result, "presentation_id": fresh["presentation_id"], "embed_token": fresh["embed_token"]}
    return attach_card(ctx, result)


async def annual_usage(app: "App", ctx: "ToolContext", a: dict) -> dict:
    """查询本机当前可读记录中的年度用量，不创建或更新报告。"""
    from ...annual_report import rpc

    _mark_control_input(app, ctx, "usage")
    try:
        return await jobs_bg.current().thread(rpc.usage, app, kind="annual_report", name="annual_report.usage")
    except RpcError as e:
        return err(e)


async def annual_generate(app: "App", ctx: "ToolContext", a: dict) -> dict:
    """出一份今年的年终总结：不带 force 时复用上次扫好的盘面（几秒内出结果），force=true 重扫一遍盘。"""
    from ...annual_report import rpc

    boundary = _mark_control_input(app, ctx, "generate")
    try:
        options = {"language": a["language"]} if a.get("language") in ("zh", "en") else {}
        if boundary:
            options["exclude"] = boundary
        r = await jobs_bg.current().thread(partial(rpc.generate, app, force=bool(a.get("force")), **options),
                                           kind="annual_report", name="annual_report.generate")
    except RpcError as e:
        return err(e)
    return _deliver_report(app, ctx, r)


async def annual_reangle(app: "App", ctx: "ToolContext", a: dict) -> dict:
    """换个视角重出第 5 屏：只用上次扫好的盘面，不重扫；不传 angle 就换下一个视角。"""
    from ...annual_report import rpc

    _mark_control_input(app, ctx, "reangle")
    angle = a.get("angle")
    try:
        r = await jobs_bg.current().thread(partial(rpc.reangle, app, angle=(str(angle) if angle else None)),
                                           kind="annual_report", name="annual_report.reangle")
    except RpcError as e:
        return err(e)
    return _deliver_report(app, ctx, r)


async def annual_restyle(app: "App", ctx: "ToolContext", a: dict) -> dict:
    """对齐入口：老参数 style 折成视角后走同一条重算路径（不重扫盘、数字与事实不动）。"""
    from ...annual_report import rpc

    _mark_control_input(app, ctx, "restyle")
    try:
        r = await jobs_bg.current().thread(partial(rpc.restyle, app, style=str(a["style"])),
                                           kind="annual_report", name="annual_report.restyle")
    except RpcError as e:
        return err(e)
    return _deliver_report(app, ctx, r)


async def annual_latest(app: "App", ctx: "ToolContext", a: dict) -> dict:
    """上次那份年终总结长什么样（只读）：没生成过时回空态，不报错。"""
    from ...annual_report import rpc

    _mark_control_input(app, ctx, "latest")
    try:
        result = await jobs_bg.current().thread(rpc.latest, app,
                                                kind="annual_report", name="annual_report.latest")
        if result.get("ok"):
            return _deliver_report(app, ctx, result)
        return result
    except RpcError as e:
        return err(e)


def annual_report_tool():
    """建 annual_report 工具：各动作共用一张卡（action 必填），usage 和 latest 只读，approval 恒 never
    （只读本机记录 + 本机生成，不联网不改用户的文件）。

    v5 补口径（主对话里的助手常拿目录名字面去产物 HTML 里搜，搜不到就把正确的账本判成错的）：
    卡片上的项目名是**展示名**（人话化 / 用户自己在 work_graph 里起的名字 / 二级归纳），本来就不等于目录名；
    核对数字看返回里的 `census_digest` 与 `verify`，别按目录名去 HTML 里搜字。这句同时写进工具描述与 latest 动作说明。

    v6 补口径（用户说「导出 Word / 写个摘要 / 发给人看」时，助手是照产物内容另写一份文档，那份文档也是产品文案）：
    衍生文案沿用同一套词——指一次运行写 Session 或「对话」，别把黑名单里的旧叫法写回去；
    返回体里的 `writing_rules.derived_documents` 给了词表与替换建议，generate 与 latest 都带。

    账单口径：`billing` 是唯一账单视图；顶层 `tokens_total` / `cost_usd` 只在总额完整时给数，
    不完整或未计价时为 null。已知小计与是否已计价看 `billing.total` / `billing.cost`，不把已知小计当完整总额。"""
    A = lambda h, p, r, d: Action(h, p, r, d, audiences=CHAT)  # noqa: E731  # 仅在用户对话里可用
    return action_tool(
        "annual_report",
        "查今年的 AI 用量、费用估算或记录范围用 usage。查看已有报告用 latest。"
        "只有用户明确要求制作年终总结才用 generate，生成可翻阅的 5 屏报告。用户暂缓或拒绝生成时，不要制作报告。"
        " 核对口径：卡片上的项目名是展示名（人话化 / 用户自己起的名字），不是目录名，可能与目录名不同；"
        "核对数字请看返回里的 census_digest（tokens_total / sessions_total / projects_count）与 verify，"
        "不要按目录名去 HTML 里搜字。"
        " 账单口径：tokens_total / cost_usd 只在总额完整时给数，不完整或未计价时为 null；"
        "已知小计、是否已计价与说明看 billing.total / billing.cost / billing.note，不把已知小计当完整总额。"
        " 扫描口径：报告标注扫描开始于 census.generated_at（本地时间），以本次实际读到的记录为准；"
        "它不是按该时刻严格截取的全量或全年最终实时值，之后新记录的用量不会自动补进这份报告，"
        "引用数字时保留扫描开始时间，只有用户明确要求更新数据才重扫。"
        " 写作口径：用户说「导出 Word」「写个摘要」「发给人看」时，衍生文案沿用同一套词（写 Session 或「对话」），"
        "别把黑名单里的旧叫法写回去；词表与替换建议见返回里的 writing_rules。",
        {
            "usage": A(annual_usage, {}, [],
                       "按当前读取权限重新统计本机今年的用量与工具覆盖范围。只读，无需先生成报告。"
                       "区分实测、估算和未计量。不能据此认定其他设备、共用账号中的个人归属、实际扣费或合同价。"),
            "generate": A(annual_generate, {"force": {"type": "boolean"},
                                            "language": {"type": "string", "enum": ["zh", "en"],
                                                         "description": "仅当用户明确指定成品语言时传入，默认省略，不询问。"}},
                          [], "出一份今年的年终总结（读本机的 Session 记录，保存一份 HTML 产物，聊天只显示一张可翻页的报告卡）。不带 force 复用上次扫好的盘面；"
                              "明确要求重做报告并更新数据才传 force=true。仅重查数字用 usage。"
                              "报告与导出的图片都标出扫描开始于 census.generated_at（本地时间），以本次实际读到的记录为准；"
                              "它不是按该时刻严格截断的全年最终实时值。"
                              "返回里带 writing_rules：用户接着说「导出 Word」「写摘要」时，衍生文案照这套词写。"),
            "reangle": A(annual_reangle, {"angle": STR}, [],
                         "只换第 5 屏那个收官视角，重出叙事与网页（不重扫盘、不换盘面）。angle：diagnosis（诊断）/ roast（吐槽）/"
                             "hype（吹爆）/ magazine（杂志）；不传就自动换下一个视角。用户说「换个视角」「再换一个说法」时用它。"),
            "restyle": A(annual_restyle, {"style": STR}, ["style"],
                         "换个视角重出同一份（旧参数名 style，对齐老调用）：值可以传上面四个视角名，也可以传旧的风格名，"
                         "数字和事实一律不动，不重扫盘。"),
            "latest": A(annual_latest, {}, [],
                        "上次那份年终总结的标题、头条、视角、几个总量数字和产物 id（只读，不扫盘、不重新渲染）。没生成过时回空态。"
                        "回包里同样带 verify、census_digest（数字取自落盘盘面）与 billing（唯一账单视图）；"
                        "tokens_total / cost_usd 不完整或未计价为 null，已知小计与计价状态以 billing 为准，别按目录名去 HTML 里搜。"
                        "回包里也带 writing_rules：接着要「导出 Word」「写摘要」时，衍生文案照这套词写。"),
        },
        summary="只读查询今年 AI 用量和覆盖范围，制作或查看 5 屏年终总结、切换视角",
        read_only=("usage", "latest"), approval="never")


def register(reg: ToolRegistry) -> None:
    reg.register(annual_report_tool())
