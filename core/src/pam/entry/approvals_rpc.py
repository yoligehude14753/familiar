# 审批、授权、权限索引的接口（approvals.* / approval.decide / grants.* / permissions.index）：从 rpc.py 搬来（X37 批 ①），行为与返回结构不变。

from __future__ import annotations

import logging
import re
import time

import json

from ..base import locale as i18n
from ..guard import credentials, safety
from ..jobs import bg, origins
from ..identity import trust
from ..base.rpc_base import Field, Route, RpcError, Schema, need
from ..tasking.sentinel import grant_scope_value
from ..base.timeconv import ms


log = logging.getLogger("pam.approvals_rpc")

# ---------- 双层权限的 RPC 出口（W02 / P16）：上层软件总闸 > 下层 Agent 执行模式 ----------
# 事件名是跨路契约（W09 / W10 订阅它刷新三挡选择器与常驻警示标），改名等于改契约。
PERMISSIONS_UPDATED = "permissions.updated"
# 上层总闸：任何 Agent 执行模式下都不放开的几条。这里只作展示（设置页「软件权限与安全底线」那一区），执法在各处原位：
# credpaths（file/exec 的凭证拒绝）、对外发送 / 付款审批（sentinel 的 outward / payment）、C1 外泄闸（tools/web）、
# OS 能力与数据源开关（各端 / modules）。
SOFTWARE_FLOOR = ("os_capabilities", "data_sources", "credpaths", "outward_approval", "egress_guard")
# 写档位的参数契约：只收 execution_mode 一个键，值只能是三个枚举之一（多一个键、别的值一律 bad_request）
_MODE_SCHEMA = Schema(fields={"execution_mode": Field("str", required=True, enum=("read_only", "workspace", "full"))})


def _mode_view(app) -> dict:
    """三挡的现状 + 枚举 + 相对固定的旁边几个数（危险命令授权的寿命与次数），端上照着画选择器与说明。"""
    from ..base import design
    from ..conf import config as conf

    pol = design.policy("approvals")
    return {"execution_mode": conf.execution_mode(app.cfg), "modes": list(conf.EXECUTION_MODES), "default": conf.EXECUTION_MODE_DEFAULT,
            "software_floor": list(SOFTWARE_FLOOR), "read_only_message": conf.READ_ONLY_REFUSAL,
            "danger_grant_ttl_s": max(60.0, float(pol.get("danger_grant_ttl_s", 8 * 3600))),
            "danger_grant_max_uses": max(1, int(pol.get("danger_grant_max_uses", 20)))}

# ---------- 读接口脱敏（B6 设计，A1 收口） ----------
# approvals.list 是读接口，approval.decide 是写接口：payload 是工具原始参数（shell 命令里可能有内联密钥、付款参数里有收款账号 /
# 金额、配密钥的动作里有密文槽），端上要的是「这张卡是什么」，不是「这一刀怎么切」。所以只在读这一侧递归脱敏；
# 决定 / 执行读的是库里的原文（tasking.approval_decide.row_of → ad.check / ad.apply → sentinel.decide），
# 不经过这里，批准、改卡、重新调工具拿到的仍是真参数。
#
# 键名规则只有一个定义处（照 eval/golden/v3/semantic.blinds_key 的单一入口写法：两处列表会漂移，漂移的那份就是漏点）：
#   1) 密钥类直接复用 credentials 的分节规则（key / token / secret / password / passwd，含 access_token、apiKey、DB_PASSWORD）；
#   2) 卡号 / 账号 / 金额另列（这几样在 card 列里本来就显示，读接口不再回第二份明文）；
#   3) sec_digest 与 SECRET_ 引用不遮：前者是规范哈希（决定路径拿它核对参数没被改过），后者是密文代号，执行那一下才换回真值。
_PAYLOAD_KEEP = frozenset({"sec_digest"})
_REF = re.compile(r"(?:PAM_)?SECRET_[0-9a-f]{8}")  # SECRET_xxxxxxxx / ${PAM_SECRET_xxxxxxxx}（结构化 Secret 的槽）
_REF_SLOT = re.compile(r"\x00(\d+)\x00")  # 遮之前的占位：先扣住引用，遮完再放回去
_PAY_KEYS = re.compile(r"(?i)^(?:amount\w*|total\w*|subtotal\w*|price\w*|balance\w*|fee\w*|"
                       r"card_?no|card_?number|pan|cvv2?|cvc|account\w*|acct\w*|iban|payee\w*|bank_?account)$")


def _payload_kind(name) -> str:
    """这个键的值怎么脱敏：'' 原样递归（结构 / 展示字段）、'secret' 整值遮、'money' 整值遮（数字也遮）。"""
    n = str(name or "")
    if n in _PAYLOAD_KEEP or _REF.fullmatch(n):
        return ""
    if _PAY_KEYS.match(n):
        return "money"
    return "secret" if credentials._secret_name(n) else ""


def _blind_text(app, text: str, lang: str) -> str:
    """一段文字：密文引用原样留着，其余按 Redactor 的规则遮。
    用 mask_text（stash=False）：读接口回出去的 SECRET_ 代号等于把「以后还能再用一次」的凭据发给端上，只换遮盖词、不新封代号。"""
    refs: list[str] = []

    def hold(m):
        refs.append(m.group(0))
        return f"\x00{len(refs) - 1}\x00"

    guarded = _REF.sub(hold, text)
    out = app.redactor.mask_text(guarded, lang)
    return _REF_SLOT.sub(lambda m: refs[int(m.group(1))], out) if refs else out


def _blind_hidden(v, lang: str):
    """被点名的键（password / token / card_number / amount_minor …）：整个值换遮盖词；引用形式的密文槽留着（执行时才换真值）。"""
    if isinstance(v, str):
        s = v.strip()
        return v if (not s or _REF.fullmatch(s)) else safety.mask(lang)
    if v is None or isinstance(v, bool):
        return v
    return safety.mask(lang)  # 数字（金额）、对象、数组：这里的值本身就是敏感内容，不再往下看


def _blind_payload(app, obj, lang: str):
    """payload 递归脱敏（键名规则 + Redactor 在字符串上兜底）。结构（dict 的键、列表长度）一份不差，只换值。"""
    if isinstance(obj, dict):
        return {k: (_blind_hidden(v, lang) if _payload_kind(k) else _blind_payload(app, v, lang)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_blind_payload(app, v, lang) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_blind_payload(app, v, lang) for v in obj)
    if isinstance(obj, str):
        return _blind_text(app, obj, lang) if obj else obj
    return obj


def approval_of(app, d: dict) -> dict | None:
    """新设备登录被谁批准的（access.decide → auth.set_approval）：{by_node_id, by_name, at, route}；口令登录、免登录、老数据为 null。"""
    if not d.get("approved_at"):
        return None
    by = d.get("approved_by") or ""
    b = app.auth.device(by) if by else None
    name = ((b.get("custom_name") or b.get("display_name") or "") if b else "")
    return {"by_node_id": by or None, "by_name": "" if name == by else name, "at": ms(d["approved_at"]), "route": d.get("approved_route") or None}


def routes(app) -> "list[Route]":
    async def approvals_list(p: dict, conn) -> dict:
        return {"approvals": await bg.current().thread(read_approvals, p, kind="control_read", name="approvals.list")}

    def read_approvals(p: dict) -> list[dict]:
        sn = app.sentinel
        if p.get("session_id"):  # 审批卡（cards-approval）：该会话待批 + 最近 50 条已决定，端上据此重建卡片与状态行
            rows = sn.for_session(str(p["session_id"]), limit=int(p.get("limit") or 50))
        else:
            rows = sn.list("pending")
        lang = i18n.effective(app)
        out = []
        for r in rows:
            view = sn.view(r)  # 卡片来源和已授权范围也要查库。
            out.append({**view, "tool": r["tool"], "payload": _blind_payload(app, json.loads(r["payload"]), lang),
                        "scope": json.loads(r["scope"]), "reason": r["reason"],
                        "payment": view["payment"] or sn.approval_of(r["tool"]) == "payment"})
        return out

    async def approvals_delete(p: dict, conn) -> dict:
        """删聊天里一张已结束的审批卡：{approval_id} -> {ok:true}，发 approval.deleted。还在等批准的 → pending（先批准 / 拒绝）；不存在 → not_found。"""
        from ..tasking.sentinel import NotDeletable

        trust.require(trust.who_of(conn), "owner_device", msg="只有已登录的设备能删审批卡")
        need(p, "approval_id")
        try:
            return app.sentinel.delete_card(str(p["approval_id"]))
        except NotDeletable as e:
            raise RpcError("pending", "这张卡还在等你批准，先批准或拒绝") from e

    async def approval_decide(p: dict, conn) -> dict:
        """点审批卡的按钮（M65：点和说是同一条路）。这里只做不需要模型的校验，然后发一条来源是「点击」的固定用户消息，和打字一样交给主模型，
        接口自己用 ad.apply 先把这个决定落库（推 approval.decided），再发那条点击消息让主模型回一句；返回已决定的卡 + 消息回执。
        有等待者时（主回合的工具调用、手机 / 浏览器 / 工作流任务正在等这张卡）只落库 + 叫醒它，不发那条点击消息：
        等待者自己接着做，再发一条只会多出用户气泡、多排一条、多跑一轮。
        已决定过的卡再点：not_pending（幂等，不重复执行、不重复发气泡）。「不用了」只是收起一张留着的卡，不起回复（options.md §3 的 dismiss 项）。"""
        from ..tasking import approval_decide as ad
        from ..chat import user_input
        from ..tasking.sentinel import decider

        trust.require(trust.who_of(conn), "owner_device_or_local_ops", origin=getattr(conn, "origin", None), msg="只有已登录的设备能批准或拒绝审批")
        need(p, "approval_id", "decision")
        row = ad.row_of(app, p["approval_id"])
        # 端能带的字段，别的不收。option_id 是卡上实际下发的那个选项（端从 view.options 里点的那一个）：
        # 决定、范围、寿命都由 Core 按这张卡自己的选项解析，端另填的 scope / lifetime 只当待核对的声明，不是写权。
        q = {"decision": p["decision"], "option_id": p.get("option_id"), "via": p.get("via"), "scope": p.get("scope"),
             "lifetime": p.get("lifetime"), "body": p.get("body"), "keep": p.get("keep")}
        who = conn.who if conn is not None else {}
        dev = app.db.one("SELECT display_name, custom_name FROM devices WHERE node_id=?", (who["node_id"],)) if who.get("node_id") else None
        sn = app.sentinel
        by = decider(who, p.get("via"), (dev or {}).get("custom_name") or (dev or {}).get("display_name") or "")
        if not trust.allows(trust.who_of(conn), "owner_device"):  # 过了上面那道门却不是本人设备的，只剩本机运维登录：身份限制由 ad.check 按 identity 判
            by = {**by, "identity": "internal"}
        dismiss = p["decision"] == "dismiss"
        try:
            ad.check(app, row, q, by)
            text = "" if dismiss else ad.click_text(app, row, q)
        except ad.DecideError as e:
            raise RpcError(e.code, e.msg) from e
        sid = "main" if row.get("origin") in origins.MAIN_CARD_ORIGINS else (row.get("session_id") or "main")
        from ..hybrid.remote import RemoteError

        try:
            forwarded = await app.hybrid.forward_click(sid, {k: p[k] for k in ("approval_id", "decision", "option_id", "via", "scope", "lifetime", "body", "keep") if k in p}, conn)
        except RemoteError as e:
            raise RpcError(e.code, str(e)) from e
        if forwarded:
            # 会话在 Mac 那边跑、卡的等待者也在 Mac 上：点击交给持有者，和它自己的点击走同一条路（一张卡只在持有者那里决定一次）
            return {"approval": sn.view(ad.row_of(app, p["approval_id"])), "message_id": None, "delivery": "forwarded", "queued": True, "session_id": sid}
        # 谁在等这张卡：主回合的工具调用在等（turn）、手机 / 浏览器 / 工作流任务自己的协程在等（waiter_of 的另外三种）。
        # 这几类等待者在 ad.apply 落库时就被叫醒了（sentinel.decide 提交后推 approval.decided + _wake，等待者自己接着做），
        # 再照发一条「点击」用户消息只会多出用户气泡、多排一条排队项、多跑一轮模型（BUG-47b）。
        # 空闲卡（parked 定时任务的「待你批准」、rule 规则确认卡）没有在等的东西，仍要那条点击消息让主模型回一句。
        has_active_waiter = row["approval_id"] in sn._events and sn.waiter_of(row).get("kind") in ("turn", "phone", "browser", "workflow")
        # 点的那一下决定是确定的（选项、范围、正文都在点击里，不需要模型理解）：先在这里落库 + 推 approval.decided（和模型调工具、命令行同一个出口 ad.apply），
        # 再发那条点击消息让模型回一句话。不能等模型那一轮才决定——这段空档里端上的按钮会重新亮起来、能再点一次，模型那一轮没成卡就永远停在待批
        # 块2（C2-08）：决定和「点卡的那条用户消息入队」在同一个写事务里（同成同败）——决定落库后入队失败会把决定一起回滚，
        # 不会再出现「卡已经是已批准，聊天里却没有那条点击消息」的半截状态。事务边界只有这一个入口，sentinel.decide 接管传进去的 cx。
        with app.db.write() as cx:
            try:
                decided = ad.apply(app, row["approval_id"], q, by, cx=cx)
            except ad.DecideError as e:
                raise RpcError(e.code, e.msg) from e
            except ad.OptionNotOffered as e:  # 卡片在这中间被换过：决定落不到卡上就不收（卡仍待批）
                raise RpcError("bad_request", str(e)) from e
            except ad.NotPending as e:
                raise RpcError("not_pending", e.status) from e
            if dismiss:  # 「不用了」只收卡，不起回复
                return {"approval": sn.view(decided)}
            ack = None if has_active_waiter else user_input.take(app, sid, text, via=user_input.CLICK, ref=ad.ref_of(row, q, by))
        if ack is None:  # 有等待者：决定已落库、卡已推、等待者已被叫醒，这里不再发点击消息（没有用户气泡、不入队、不多跑一轮）
            return {"approval": sn.view(decided), "message_id": None, "delivery": "decided", "queued": False, "session_id": sid}
        return {"approval": sn.view(decided), "message_id": ack.get("message_id"), "delivery": ack.get("delivery"),
                "queued": ack.get("queued"), "session_id": sid}

    # ---------- 记住的选择（审批卡「以后都允许 / 以后都拒绝 / 明确任务规则」写下的 grant；settings-permissions 4.14） ----------
    async def grants_list(p: dict, conn) -> dict:
        """列还有效、用户在设置页该看到并能撤的：durable 长期规则，以及危险命令那几类「以后不用问」
        （它们是会话级 + 有寿命 / 次数的，见 policies/approvals.toml danger_grant_ttl_s / danger_grant_max_uses：
        不列出来用户就没法撤，也看不出它什么时候自己失效）。
        其余 session 级授权（此聊天内允许）随会话走，不列。
        source_approval 是记下这条选择的那张审批卡（CLI / 老数据手写的没有，为 null）。"""
        return {"grants": await bg.current().thread(read_grants, kind="control_read", name="grants.list")}

    def read_grants() -> list[dict]:
        # 规则、任务标题和来源审批卡都用同步读连接，整页一起在线程里组装。
        from ..guard import shell_warn
        from ..jobs.approval_card import DANGER_TOOL
        from ..tasking.sentinel import DANGER_SCOPE

        tz = app.tasks.tz  # S-TM-9：“今天”按唯一时区；按批准时的所在地算到那天 24 点（R3-29）
        out = []
        for g in (g for g in app.sentinel.active_rules()
                  if g["lifetime"] == "durable" or (g["tool"] == DANGER_TOOL and g["scope_kind"] == DANGER_SCOPE)):
            # scope_title：定时任务 / 点子的名字，设置页按审批卡的说法显示「对定时任务「X」始终允许」（cards-approval）
            title = None
            if g["scope_type"] == "schedule":
                title = (app.db.one("SELECT title FROM tasks WHERE job_id=?", (g["scope_id"],)) or {}).get("title")
            elif g["scope_type"] == "idea":
                title = (app.db.one("SELECT title FROM ideas WHERE idea_id=?", (g["scope_id"],)) or {}).get("title")
            # channel：按渠道 / 按收件人 / 按站点建立的授权记在 "channel:<渠道>" 名下（sentinel.grant_tool），拆出来给端上配文案；旧记录为 null
            src = None
            a = app.db.one("SELECT * FROM approvals WHERE approval_id=?", (g["source_approval"],)) if g.get("source_approval") else None
            if a:
                card = json.loads(a["card"]) if a.get("card") else {}
                src = {"approval_id": a["approval_id"], "session_id": a.get("session_id"), "message_id": a.get("message_id"),
                       "origin": a.get("origin") or "chat", "channel": card.get("channel") or "",
                       "recipient_display": card.get("recipient_display") or card.get("recipient") or "",
                       "decided_at": ms(a.get("decided_at"))}
            # 危险命令的类（T-041）：「这一类以后不用问」，所有设备生效；权限页「危险命令的类」每类一行
            danger = {"key": g["scope_value"], "label": shell_warn.label(g["scope_value"] or "", i18n.effective(app))} \
                if g["tool"] == DANGER_TOOL and g["scope_kind"] == DANGER_SCOPE else None
            out.append({"grant_id": g["grant_id"], "tool": g["tool"], "effect": g["effect"], "scope_kind": g["scope_kind"], "danger": danger,
                        "channel": g["tool"][8:] if g["tool"].startswith("channel:") else None,
                        "scope_value": grant_scope_value(g), "lifetime": g["lifetime"], "scope_type": g["scope_type"], "scope_title": title or "",
                        "created_at": ms(g["created_at"]), "expires_at": ms(g["expires_at"]) if g.get("expires_at") else None,
                        # 会话级授权用一次扣一次：设置页显示「已用 3 / 20 次」（危险命令那几类）
                        "uses": int(g.get("uses") or 0), "max_uses": int(g["max_uses"]) if g.get("max_uses") is not None else None,
                        "source_approval": src,
                        # 手机 App 里的发送 / 删除（§1.9④）：app 为 null 是「所有 App 里这类」
                        "phone": ({"app": (src or {}).get("recipient_display") if g["scope_kind"] == "recipient" else None,
                                   "risk": (g["scope_value"] or "").rsplit(":", 1)[-1] if g["scope_kind"] == "recipient" else g["scope_value"]}
                                  if g["tool"] == "channel:app" or (g["tool"] == "phone.task.tap" and g["scope_kind"] == "risk") else None),
                        # 危险命令的类（T-041）：权限页「危险命令的类」每类一行，label 是清单里的类名
                        "danger": ({"key": g["scope_value"], "label": shell_warn.label(g["scope_value"] or "", i18n.effective(app))}
                                   if g["tool"] == DANGER_TOOL and g["scope_kind"] == DANGER_SCOPE else None)})
        return out

    async def grants_revoke(p: dict, conn) -> dict:
        trust.require(trust.who_of(conn), "owner_device", msg="只有已登录的设备能撤销授权")
        need(p, "grant_id")
        if not app.sentinel.revoke(p["grant_id"]):
            raise RpcError("not_found", "这条选择已经不在了")
        return {}

    async def grants_task_list(p: dict, conn) -> dict:
        """设置 › 权限：还在做的事里「这件事里不再问」一类的临时授权（T-188）；撤销用 grants.revoke。"""
        from ..tasking import task_grants

        return {"grants": await bg.current().thread(task_grants.live, app, kind="control_read", name="grants.task.list")}



    async def permissions_index(p: dict, conn) -> dict:
        """设置 › 权限底部的「其他权限」：{groups:[{id, title_key, where, count?}]}，只读（M67；数据见 permission_index.py）。
        顺带带上 execution_mode（W02 / P16）：端上万一取不到 permissions.execution_mode.get（老 Core / 混合模式对端），
        从这里也能读到当前档位，不至于把三挡选择器画成死开关。"""
        from ..base import permission_index
        from ..conf import config as conf

        trust.require(trust.who_of(conn), "owner_device", msg="只有已登录的设备能看授权索引")
        index = await bg.current().thread(permission_index.index, app, kind="control_read", name="permissions.index")
        return {"groups": index["groups"], "execution_mode": conf.execution_mode(app.cfg),
                "modes": list(conf.EXECUTION_MODES)}

    async def permissions_list(p: dict, conn) -> dict:
        """设置 › 权限 首屏要的那几项（W02 双层权限的下层 + 上层总闸清单）：一次拿全，端上不用连拆三个请求。"""
        trust.require(trust.who_of(conn), "owner_device", msg="只有已登录的设备能看权限设置")
        return await bg.current().thread(_mode_view, app, kind="control_read", name="permissions.list")

    async def permissions_execution_mode_get(p: dict, conn) -> dict:
        """读 Agent 执行模式（read_only / workspace / full）。"""
        trust.require(trust.who_of(conn), "owner_device", msg="只有已登录的设备能看 Agent 执行模式")
        return await bg.current().thread(_mode_view, app, kind="control_read", name="permissions.execution_mode.get")

    async def permissions_execution_mode_set(p: dict, conn) -> dict:
        """改 Agent 执行模式：校验枚举 → 原子改写 config.toml 的那一行 → 就地改内存里的 cfg（立即生效，不用重启）→ 发 permissions.updated。
        只动下层（文件读写与命令的自主范围）；credpaths、对外发送 / 付款审批、C1 外泄闸、OS 能力开关在任何模式下照旧。"""
        from ..conf import config as conf

        trust.require(trust.who_of(conn), "owner_device", msg="只有已登录的设备能切换 Agent 执行模式")
        need(p, "execution_mode")
        mode = str(p["execution_mode"] or "").strip().lower()
        if mode not in conf.EXECUTION_MODES:
            raise RpcError("bad_request", f"execution_mode 只能是 {' / '.join(conf.EXECUTION_MODES)}")
        prev = conf.execution_mode(app.cfg)
        out = conf.set_execution_mode(app.cfg.data_dir, mode)
        if out.get("error"):
            raise RpcError("failed", f"切换没落盘（{out['error']}），执行模式没有改")
        app.cfg.execution_mode = mode  # 就地生效：工具与闸都现取 cfg.execution_mode，下一次调用就是新档
        who = trust.who_of(conn) or {}
        app.bus.emit(PERMISSIONS_UPDATED, {"execution_mode": mode, "previous": prev, "change": "execution_mode",
                                           "by_node_id": who.get("node_id"), "written": bool(out.get("written"))})
        view = _mode_view(app)
        # 回包写成字面量键（不 **view）：接口契约表是静态扫处理函数里看得见的键生成的，摊开写它才看得见
        return {"execution_mode": view["execution_mode"], "modes": view["modes"], "default": view["default"],
                "software_floor": view["software_floor"], "read_only_message": view["read_only_message"],
                "danger_grant_ttl_s": view["danger_grant_ttl_s"], "danger_grant_max_uses": view["danger_grant_max_uses"],
                "previous": prev}

    async def permissions_set_execution_mode(p: dict, conn) -> dict:
        """permissions.execution_mode.set 的同义入口（契约里两种写法都留，端上挑一个用；行为完全一样）。
        单独再写一遍落盘是为了回包也是字面量键：接口契约表靠静态扫，「转手把另一个处理函数的返回值交上去」扫不出来。"""
        from ..conf import config as conf

        trust.require(trust.who_of(conn), "owner_device", msg="只有已登录的设备能切换 Agent 执行模式")
        need(p, "execution_mode")
        mode = str(p["execution_mode"] or "").strip().lower()
        if mode not in conf.EXECUTION_MODES:
            raise RpcError("bad_request", f"execution_mode 只能是 {' / '.join(conf.EXECUTION_MODES)}")
        prev = conf.execution_mode(app.cfg)
        out = conf.set_execution_mode(app.cfg.data_dir, mode)
        if out.get("error"):
            raise RpcError("failed", f"切换没落盘（{out['error']}），执行模式没有改")
        app.cfg.execution_mode = mode
        who = trust.who_of(conn) or {}
        app.bus.emit(PERMISSIONS_UPDATED, {"execution_mode": mode, "previous": prev, "change": "execution_mode",
                                           "by_node_id": who.get("node_id"), "written": bool(out.get("written"))})
        view = _mode_view(app)
        return {"execution_mode": view["execution_mode"], "modes": view["modes"], "default": view["default"],
                "software_floor": view["software_floor"], "read_only_message": view["read_only_message"],
                "danger_grant_ttl_s": view["danger_grant_ttl_s"], "danger_grant_max_uses": view["danger_grant_max_uses"],
                "previous": prev}

    return [
        Route("approvals.list", approvals_list, owner="U25-entry-shell", kind="read"),
        Route("approval.decide", approval_decide, owner="U22-collab", kind="write"),
        Route("approvals.delete", approvals_delete, owner="U25-entry-shell", kind="write"),
        Route("grants.list", grants_list, owner="U25-entry-shell", kind="read"),
        Route("grants.revoke", grants_revoke, owner="U25-entry-shell", kind="write"),
        Route("grants.task.list", grants_task_list, owner="U25-entry-shell", kind="read"),
        Route("permissions.index", permissions_index, owner="U25-entry-shell", kind="read"),
        # 双层权限（W02 / P16）：读 / 写 Agent 执行模式，写成功发 permissions.updated
        Route("permissions.list", permissions_list, owner="U25-entry-shell", kind="read", auth_policy="owner_device"),
        Route("permissions.execution_mode.get", permissions_execution_mode_get, owner="U25-entry-shell", kind="read", auth_policy="owner_device"),
        # 只在三个枚举里收（unknown 键也拒）：端上发错档位时代码不许静默落到某个权限档上
        Route("permissions.execution_mode.set", permissions_execution_mode_set, owner="U25-entry-shell", kind="write",
              auth_policy="owner_device", params_schema=_MODE_SCHEMA),
        Route("permissions.set_execution_mode", permissions_set_execution_mode, owner="U25-entry-shell", kind="write",
              auth_policy="owner_device", params_schema=_MODE_SCHEMA),
    ]
