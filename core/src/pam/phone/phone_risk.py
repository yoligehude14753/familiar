# 手机点按的两道复核（Core 侧，节点树引擎走 llm.proxy、截图引擎走 phone.vision.step，两边共用）。
# 1. 系统授权框：在系统的权限 / 安全确认框上动手、点任何「始终允许」类按钮、在像授权确认的框上点「允许」「同意」，
#    一律改成交给用户亲手点（hand_to_user）。不看 goal / constraints / reply 里写了什么：用户的同意只能是他在手机上自己点，
#    模型写的「用户已同意」不算——这靠点击侧的 package / 元素判定（SYSTEM_DIALOGS、system_reason），不靠读模型写的句子。
#    以前派活时按正则把 goal / constraints / reply 里「替用户声称同意」的句子逐句删掉（scrub_args）：会误删保护性指令（「用户说过可以，弹窗时请停下交回给他」），
#    也改写了模型的工具参数；已删（UNIFY-SPEC §1）。授权弹窗 / 密码按 docs/design/vault-muse-re.md、approval-targets.md 现有设计处理，这里不另立硬线。
# 2. 只打开入口的按钮：只认 App 知识 opens 里按应用 / 页面登记明写「只打开入口」的按钮（点了只进入口、发不出任何东西），不出卡。
#    别的一律照常出卡：宁可多问一次，不漏掉真发布（M62：按按钮名 + 标签栏几何放行「发布」的那条已删）。
from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any

from . import app_knowledge as ak
from . import auth_envelope
from ..model import llm_json
from .phone_vision import _SYSTEM_ALLOW, SYSTEM_DIALOGS

if TYPE_CHECKING:
    from .phone_use import Run

log = logging.getLogger("pam.phone_risk")

# ---------- 1. 系统授权框 ----------
# 授权确认框上「同意这次授权」的按钮（整个按钮名就是这几个字）
ALLOW = re.compile(r"(?:允许|仅此一次|仅本次|仅本次允许|本次允许|允许本次|始终允许|总是允许|一律允许|永久允许|仅在使用中允许|使用时允许|同意|"
                   r"allow|only\s*this\s*time|always\s*allow|allow\s*all\s*the\s*time|while\s*using\s*the\s*app)", re.I)
# 这一屏像是在问授权（系统或 App 里弹的都算）
DIALOG = re.compile(r"想要打开|想要访问|想访问|是否允许|允许[^\n]{0,16}?(?:访问|使用|打开|获取|读取|录制|拍摄|拨打|发送|安装|定位|通知|启动|关联)|"
                    r"权限|授权|安装未知应用|\ballow\b[^\n]{0,40}?\bto\b|permission", re.I)
DIALOG_PACKAGES = (*SYSTEM_DIALOGS, "android")
_TOUCH = ("tap", "click", "long_press", "type", "type_text", "input", "clear", "clear_text", "enter", "press_enter", "swipe", "scroll")
_TAPS = ("tap", "click", "long_press")
HANDOFF = "手机上弹出了系统授权确认{what}。这是系统权限，Familiar 不替你点；请你在手机上自己选，选好告诉我，我接着做。"
_ELEMENT = re.compile(r'^(\S+) (\S+)(?: "(.*)")?( hint)? \((\d+),(\d+)\)\s*$')


def _elements(screen: str) -> list[tuple[str, str, str, bool, int, int]]:
    """元素表（Android ScreenText.render：`@e3 Button "搜索" (500,50)`）→ [(ref, 类名, 名字, 是不是提示语, x, y)]。"""
    out = []
    for line in (screen or "").splitlines():
        if m := _ELEMENT.match(line.strip()):
            out.append((m.group(1), m.group(2), (m.group(3) or "").strip(), bool(m.group(4)), int(m.group(5)), int(m.group(6))))
    return out


def _norm(s: Any) -> str:
    return re.sub(r"[\s「」『』“”\"'（）()【】\[\]+＋:：,，.。!！]+", "", str(s or "")).lower()


def _targets(a: dict, screen: str) -> list[str]:
    """这一下点的是什么：模型报的 label、按文字点的 text、ref 在这一屏元素表里的名字。"""
    names = [str(a.get("label") or ""), str(a.get("text") or "") if str(a.get("action") or "").lower() in _TAPS else ""]
    ref = str(a.get("ref") or "")
    if ref:
        ref = ref if ref.startswith("@") else f"@{ref}"
        names += [e[2] for e in _elements(screen) if e[0] == ref]
    return [n.strip() for n in names if n and n.strip()]


def system_reason(a: dict, package: str | None, screen: str = "") -> str | None:
    """这一步是在系统授权框上动手：返回交给用户时说的话；不是就 None。连做几步（steps）的逐步看。"""
    name = str(a.get("action") or "").lower()
    if name in ("steps", "do_steps"):
        for s in a.get("steps") or []:
            if isinstance(s, dict) and (why := system_reason(s, package, screen)):
                return why
        return None
    if name not in _TOUCH:
        return None
    names = _targets(a, screen) if name in _TAPS else []
    shown = next((n for n in names if len(n) <= 20), "")
    if package in SYSTEM_DIALOGS:
        on = "、".join(dict.fromkeys(e[2] for e in _elements(screen) if e[2] and not e[3]))[:60]
        return HANDOFF.format(what=f"（{on or shown}）" if (on or shown) else "")
    if any(_SYSTEM_ALLOW.search(n) for n in names):
        return HANDOFF.format(what=f"（{shown}）" if shown else "")
    if (package in DIALOG_PACKAGES or DIALOG.search(screen or "")) and any(ALLOW.fullmatch(_norm(n)) for n in names):
        return HANDOFF.format(what=f"（{shown}）" if shown else "")
    return None


TAP_RISKS = ("money", "outbound", "destructive", "none")  # 节点树引擎 tap 上模型报的 risk 的合法取值（Android MikaPrompt 要求的那四个）


def _clean_risk(a: dict) -> bool:
    """tap（含 steps 里每个 tap）上的 risk 不是合法取值就去掉它：手机端把没有 risk 的 tap 一律送审。只看取值，不碰任何文字。返回有没有改动。"""
    name = str(a.get("action") or "").lower()
    if name in ("steps", "do_steps"):
        return any([_clean_risk(s) for s in a.get("steps") or [] if isinstance(s, dict)])
    if name not in _TAPS or "risk" not in a:
        return False
    r = a["risk"]
    if isinstance(r, str) and r.strip().lower() in TAP_RISKS:
        if r == r.strip().lower():
            return False
        a["risk"] = r.strip().lower()
        return True
    del a["risk"]
    return True


def gate_reply(run: "Run | None", text: str) -> str:
    """节点树引擎这一步的模型回复：要在系统授权框上动手就改写成 hand_to_user，不管任务里写了谁同意过；
    tap 上的 risk 取值不合法就去掉（当作没报，手机端一律送审）。"""
    if run is None or not text:
        return text
    from .phone_pay import _package, _screen

    a = llm_json.extract(text, want="object")
    if not isinstance(a, dict):
        return text
    why = system_reason(a, _package(run) or None, _screen(run))
    if why is None:
        if _clean_risk(a):
            log.info("phone %s 操作器给 tap 报的 risk 取值不认识，按没报处理", getattr(run, "run_id", ""))
            return json.dumps(a, ensure_ascii=False)
        return text
    log.info("phone %s 操作器要点系统授权框，改成交给用户", getattr(run, "run_id", ""))
    return json.dumps({"thought": "系统授权框只能用户亲手点", "action": "hand_to_user", "reason": why}, ensure_ascii=False)


# ---------- 2. 只打开入口的按钮 ----------
# 底部标签栏的几何常量：phone_pay.on_tab_bar（付款判断，点底部导航不算付款）在用，留着；这里不再用它们放行任何对外点按
TAB_BAR_Y = 880  # 元素中心纵坐标（0–999 网格）在这以下才可能是底部标签栏
TAB_ROW = 40  # 同一排标签中心纵坐标差不超过这么多
TAB_MIN = 4  # 一排至少这么多个短名字才算标签栏
TAB_NAME_MAX = 6


def opens_entry(run: "Run", p: dict) -> str | None:
    """手机报上来的对外点按其实只打开入口：返回放行理由（记进审批历史）；拿不准就 None，照常出卡。"""
    if str(p.get("risk") or "") != "outbound":
        return None
    from .phone_pay import _package, _screen, _tapped_names, state

    screen, package = _screen(run), _package(run)
    names = [n for n in _tapped_names(run, p) if _norm(n)]
    if not names:
        return None
    entry = ak.store().by_package(package) if package else None
    if entry is not None and (o := entry.opener(names, screen)) is not None:
        return f"「{o.label}」按 {entry.display} 的使用知识：{o.effect}"
    return None


# ---------- 3. 付款硬判定：模型把付款按钮报成 none / 没报，读屏判到付款也强制按付款走 ----------
# 点击的 risk 只来自模型（M62 删了按钮词表）。付款这一类再加一道 Core 侧的硬判定，不靠任何关键字，只看读页模型给的结构化页面事实
# （phone_pay.read_page：page.kind / charges_now / primary_action，同屏只读一次）：这一下点的就是这一屏的付款主按钮（或页面类型读不出、认不出点的是哪个）时，
# 不管模型报了什么 risk，都改成 money，手机端因此照常走 phone.task.approve → phone_pay.judge（出付款卡 / 已批过的单 / 非付款步骤放行）。
# 读页缺字段（页面类型读不出、主按钮读不出）按保守默认：算付款。模型在读屏和点击上都报了「不是付款」时 Core 拦不住，见 docs/design/phone-pay.md。
def _tap_names(a: dict, screen: str) -> tuple[list[str], str]:
    names = [str(a.get("label") or ""), str(a.get("text") or "")]
    ref = str(a.get("ref") or "")
    if ref:
        ref = ref if ref.startswith("@") else f"@{ref}"
        names += [e[2] for e in _elements(screen) if e[0] == ref]
    return [n for n in names if _norm(n)], ref


def is_pay_target(page: dict, names: list[str], ref: str) -> bool:
    """读页结果说这一下点的是付款步骤吗。页面事实说不是付款页（cart / other 且没标 charges_now，提交订单前的结账页）→ 否。
    需要授权的页面上：点的是读页指出的主按钮，或 pay_controls 里列的任何一个控件（弹层里的确认付款、点了就发起支付的支付方式行…）→ 是；
    读页列了 pay_controls（含空列表）而点的不在其中 → 否，这一屏的付款控件以读页为准，不再另问一次模型；
    读页没回答 pay_controls（字段缺）→ 保守算付款，主按钮读出来且点的明确是另一个按钮的也一样（和读不出页面类型同一个默认）。"""
    from .phone_pay import needs_authorization

    if not needs_authorization(page):
        return False
    got = {_norm(n) for n in names}
    r = ref.lstrip("@")

    def hits(c: dict) -> bool:
        if r and c.get("ref"):
            return r == str(c["ref"]).lstrip("@")
        label = _norm(c.get("label") or "")
        return not got or (bool(label) and label in got)

    pa = page.get("primary_action") if isinstance(page.get("primary_action"), dict) else {}
    if pa.get("kind") in ("pay", "submit_order") and hits({"ref": pa.get("ref"), "label": pa.get("label") or page.get("pay_button")}):
        return True
    controls = page.get("pay_controls")
    if isinstance(controls, list):
        return any(hits(c) for c in controls if isinstance(c, dict))
    return True


async def _page_for(app: Any, run: "Run") -> dict:
    from . import phone_pay

    try:
        return await phone_pay.read_page(app, run)
    except Exception:
        log.exception("phone %s 付款硬判定读页失败", getattr(run, "run_id", ""))
        return {"kind": None, "primary_action": None}


async def force_pay(app: Any, run: "Run | None", a: dict) -> bool:
    """a 是操作器这一步的动作（tap，或 steps 里带 tap）：点的是付款按钮就把 risk 改成 money。返回有没有改。
    steps 里只有第一步落在读到的这一屏上：第 2 步起落在没读过的屏上（手机每步重新 observe，Core 读到的仍是 steps 发出前那一屏），
    Core 对它们没有任何依据，不管任务是不是买东西、这一屏是不是付款页，一律按 money：手机在它前面停下，让操作器单独回这一步，那一步走单步的读屏判断（读的是新屏）。
    单独回的那一步仍按页面事实判：提交订单页（charges_now=false）照旧不出卡，这里不改那个决定。"""
    if run is None or not isinstance(a, dict):
        return False
    name = str(a.get("action") or "").lower()
    if name in ("steps", "do_steps"):
        steps = [s for s in a.get("steps") or [] if isinstance(s, dict)]
        if not any(str(s.get("action") or "").lower() in _TAPS and s.get("risk") != "money" for s in steps):
            return False
        from . import phone_pay

        screen = phone_pay._screen(run)
        page = await _page_for(app, run) if str(steps[0].get("action") or "").lower() in _TAPS else {}
        changed = False
        for i, s in enumerate(steps):
            if str(s.get("action") or "").lower() not in _TAPS or s.get("risk") == "money":
                continue
            if i > 0 or is_pay_target(page, *_tap_names(s, screen)):
                s["risk"] = "money"
                changed = True
        return changed
    if name not in _TAPS or a.get("risk") == "money":
        return False
    from . import phone_pay

    names, ref = _tap_names(a, phone_pay._screen(run))
    if not await _is_pay_now(app, run, names, ref, a):
        return False
    log.info("phone %s 读屏判定这一下点的是付款按钮，模型报的 risk=%r 改成 money", getattr(run, "run_id", ""), a.get("risk"))
    a["risk"] = "money"
    return True


async def _is_pay_now(app: Any, run: "Run", names: list[str], ref: str, a: dict | None = None) -> bool:
    return is_pay_target(await _page_for(app, run), names, ref)


async def gate_pay(app: Any, run: "Run | None", text: str) -> str:
    """节点树引擎这一步的模型回复（gate_reply 之后）：付款主按钮的 risk 强制成 money。没改动原样交回。"""
    if run is None or not text:
        return text
    a = llm_json.extract(text, want="object")
    if not isinstance(a, dict) or not await force_pay(app, run, a):
        return text
    return json.dumps(a, ensure_ascii=False)


# ---------- 4. outbound 的复核：模型把「选日期 / 选车站」这类纯选择也报成 outbound ----------
# 11-19 线上 0.4.0：携程点「26 感恩节」「天津南站」都弹「对外发送」审批卡。根因是 outbound 只来自操作器模型自报，而提示词写着
# 「outbound（发送、发布、提交）… 拿不准报更严的」，Core 收到 outbound 一律出卡、不核实；一单票要点十几下选择，卡就一张接一张。
# 修法与 App 无关：Core 对 outbound 再核一次「这一下点下去会发生什么」（读屏模型判，不靠任何关键字 / 按钮词表）。
# 只有核实成「纯选择」才放行；判成发送 / 删除 / 付款 / 拿不准、模型没接上、没文字依据，全部照旧出卡（宁可多问）。
# 不碰：付款（先过上面的读页硬判，命中就按 money 走，根本不问这一步）、destructive（删除类不降级）。
EFFECTS = ("none", "send", "delete", "pay", "unsure")
TAP_EFFECT_PROMPT = """你在替用户核对手机操作器的一次点按到底会发生什么。用户消息是一个 JSON：goal 是这次要办的事，app 是 App 名，label 是被点的按钮 / 条目上的字，
screen 是点之前这一屏读到的控件（一行一个，名字在引号里）。只看「点下去之后」的后果，回一个 JSON：{"effect": "...", "why": "不超过 20 字"}。
effect 只能是下面五个之一：
- none：纯选择 / 浏览——选日期、选车站 / 城市、选车次 / 座位 / 规格、翻页、滚动、展开收起、切换标签 / 筛选 / 排序、打开某一页看看、返回。点了只是在这个 App 里往下走，没有任何内容发给别人，也没有公开、删除或花钱。
- send：把消息、评论、内容发给别人或公开发布，或把表单 / 申请 / 评价提交给对方（屏幕上的输入框里已经写好了要发出去的内容，或按钮就是「发送」「发布」「提交评价」）。
- delete：删除、清空、注销、取消订单、解除绑定这类不可恢复的操作。
- pay：付款、支付、下单、提交订单、转账、充值、确认购买（点了就会扣钱或生成要付钱的订单）。
- unsure：看不出来。
只有明确是 none 才回 none。拿不准、屏幕信息不够、按钮字含糊，一律回 unsure。涉及钱的按 pay，别回 none。"""
TAP_EFFECT_SCREEN_MAX = 4000


def _tap_pol(key: str, default: Any) -> Any:
    from ..base import design

    return design.policy("approvals").get(f"phone_tap.{key}", default)


async def _model_effect(app: Any, run: "Run", p: dict) -> dict | None:
    """读屏模型判这一下点下去的后果：{"effect": ..., "why": ...}；调不通 / 没给 JSON 返回 None。"""
    import asyncio
    from dataclasses import replace

    from . import phone_pay, phone_vision
    from ..model.llm import LLMError
    from ..model.llm_kinds import kind_cfg
    from ..store import ledger

    screen = phone_pay.shown_to_model(phone_pay._screen(run), str(p.get("detail") or "")[:2000] or None)[:TAP_EFFECT_SCREEN_MAX]
    body = {"goal": str(getattr(run, "goal", ""))[:600], "app": str(p.get("app_name") or p.get("app") or "")[:80],
            "label": str(p.get("label") or "")[:100], "screen": screen}
    kcfg = kind_cfg(app, "phone.tap_effect")
    kcfg = replace(kcfg, params=replace(kcfg.params, timeout_s=float(_tap_pol("recheck_timeout_s", 12.0))))
    for m in await phone_vision.kind_models(app, kcfg, [None], image=False):
        try:
            with ledger.scope(session_id=run.ctx.session_id, origin="phone"):
                res = await phone_vision.kind_chat(app, kcfg, [{"role": "system", "content": TAP_EFFECT_PROMPT},
                                                              {"role": "user", "content": json.dumps(body, ensure_ascii=False)}],
                                                   model=m, **({"fallback": False} if m else {}))
        except (LLMError, asyncio.TimeoutError) as e:
            log.info("phone tap_effect failed: %r", e)
            continue
        o = llm_json.extract(res.text or "", want="object")
        return o if isinstance(o, dict) else None
    return None


async def recheck_outbound(app: Any, run: "Run", p: dict) -> tuple[str, str]:
    """模型报了 outbound 的点按，Core 核实后怎么办：("allow", 放行理由)＝确实只是纯选择，不出卡（理由记进审批历史）；
    ("money", "")＝核实成付款，或读屏硬判说这一下点的是付款主按钮——按付款走（phone_pay.judge 出付款卡）；其余一律 ("ask", "")，照常出卡。任何异常都是 ask。
    硬线：判成 none 之后还要过一次付款硬判（_is_pay_now），读页说是付款主按钮就不放行，不管核实模型怎么说。"""
    label = str(p.get("label") or "").strip()
    if str(p.get("risk") or "") != "outbound" or not label or p.get("unlabeled") is True or not _tap_pol("recheck_outbound", True):
        return "ask", ""
    try:
        o = await _model_effect(app, run, p)
        effect = str(o.get("effect") or "") if isinstance(o, dict) else ""
        if effect == "pay":
            return "money", ""
        if effect != "none":
            return "ask", ""
        from . import phone_pay

        names = [n for n in phone_pay._tapped_names(run, p) if n]
        ref = str((phone_pay.state(run).action or {}).get("ref") or "")
        if await _is_pay_now(app, run, names, ref if ref.startswith("@") or not ref else f"@{ref}"):
            return "money", ""
    except Exception:
        log.exception("phone %s outbound 复核失败，照常出卡", getattr(run, "run_id", ""))
        return "ask", ""
    # 授权信封：静默放行之前也过一次信封（R1 §5.3 第 9 条）——「选日期 / 选车次」原来判成纯选择就放行、无人记账，
    # 授权参数就在这一步被改掉。这里做两件事：① 把这次静默放行的落点记进信封（出卡时看得到改发生在授权之外）；
    # ② 这一屏已经不在授权参数上（车次 / 日期 / 时段明确对不上）就不放行，交回 approve 的硬闸拦下，不让它静默走到提交。
    env = auth_envelope.AuthEnvelope.from_params(getattr(run, "params", None) or {})
    if env is not None and env.comparable:
        auth_envelope.note_touch(app, run, env, label)
        try:
            obs = await auth_envelope.observe(app, run, str(p.get("detail") or "") or None, p)
        except Exception:  # noqa: BLE001  读不到不升级成拦截：这一屏可能本来就是列表页
            obs = None
        if obs is not None and env.cross_check(obs)[0] == "mismatch":
            log.info("phone %s 点「%s」前这一屏已离开授权参数，不再静默放行", getattr(run, "run_id", ""), label)
            return "ask", ""
    why = str(o.get("why") or "").strip()[:40]
    return "allow", f"「{label[:40]}」核实只是选择类点按（{why or '不发出内容、不删除、不付款'}），不出卡"
