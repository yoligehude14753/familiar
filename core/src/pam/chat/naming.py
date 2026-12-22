# 称呼（首次引导「怎么称呼你 / 怎么称呼我」，proto/CONTRACT.md naming.get / naming.set）：用户的称呼写 USER.md「称呼：」，助理的名字写 IDENTITY.md「名字：」，
# 两份都是常驻文件，每轮注入系统提示（who_you_are 的 {{identity_name}}、{{user_call_name}}）。只问一次：db.kv naming_asked 记下答过或跳过，跨设备共用；
# 之后在设置里改。随机候选按语言给一组，客户端本地轮换。同一屏还带「第一分钟」的三个问题和设备信息（intro.py）。
# 共享算力的署名（compute_share.share_frame）没填时回落到这里的称呼（sharer_name），只带昵称。
# 用法：state(app, lang, hint) / apply(app, user_name, assistant_name) / sharer_name(app)
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..mem.memory_files import files_changed
from ..mem import memory_commit as mc
from .persona import user_call_name
from ..store.workspace import DEFAULT_NAME, identity_fields, split_identity, strip_comments
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App

KV_ASKED = "naming_asked"
MAX_LEN = 20
USER_LABELS = ("称呼", "What to call them")
NAME_LABELS = ("名字", "Name")
SUGGEST = {
    "zh": {"user": ["老板", "船长", "大侠", "同学", "队长", "搭档", "主理人", "阿宝", "小主", "朋友"],
           "assistant": [DEFAULT_NAME, "团子", "布丁", "栗子", "小满", "糯米", "年糕", "柚子", "南瓜", "可可", "米粒"]},
    "en": {"user": ["Captain", "Boss", "Chief", "Partner", "Ace", "Skipper", "Maestro", "Friend", "Champ", "Buddy"],
           "assistant": [DEFAULT_NAME, "Pip", "Mochi", "Nova", "Clover", "Maple", "Juniper", "Sprout", "Biscuit", "Wren", "Olive", "Echo"]},
}
_BAD = re.compile(r"[\x00-\x1f\x7f<>]|-->|<!--")


def clean(v: object) -> str:
    """一行昵称：去首尾空白和控制字符、尖括号，最长 20 字；不是字符串时报错。"""
    if not isinstance(v, str):
        raise ValueError("名字必须是字符串")
    s = _BAD.sub("", v).strip()
    if len(s) > MAX_LEN:
        raise ValueError(f"名字最多 {MAX_LEN} 个字")
    return s


def _lang(lang: str | None) -> str:
    return "en" if (lang or "").lower().startswith("en") else "zh"


def _user_value(md: str) -> str:
    """USER.md「称呼：」，没有就「名字：」；都没有返回空串（不回落「用户」）。"""
    name = user_call_name(md, "zh")
    return "" if name == "用户" else name


def sharer_name(app: "App") -> str:
    """共享算力署名的回落：用户的称呼，没设置时空串（接收方显示「一位朋友」）。"""
    return _user_value(app.ws.read("USER.md"))


def _set_line(text: str, labels: tuple[str, ...], value: str, label: str, after: str) -> str:
    """把第一行「<labels 之一>：…」改成值；没有这一行就插在 after 标题（和紧跟的注释）下面，再没有就加在开头。
    注释里的同名标签不算（模板说明写在 <!-- --> 里）。"""
    pat = re.compile(rf"^([ \t]*(?:[-*][ \t]*)?\**(?:{'|'.join(map(re.escape, labels))})\**[ \t]*[：:])[ \t]*(.*)$", re.M | re.I)
    spans = [(m.start(), m.end()) for m in re.finditer(r"<!--.*?-->", text, re.S)]
    for m in pat.finditer(text):
        if any(a <= m.start() < b for a, b in spans):
            continue
        sep = "" if m.group(1).endswith("：") else " "
        return text[:m.start()] + m.group(1) + (sep + value if value else "") + text[m.end():]
    line = f"{label}: {value}" if label.isascii() else f"{label}：{value}"
    h = re.search(rf"^#[ \t]*{after}[ \t]*\n(?:[ \t]*<!--.*?-->[ \t]*\n)?", text, re.M | re.S)
    if h:
        return text[:h.end()] + line + "\n" + text[h.end():]
    return line + "\n" + text


def user_name(app: "App") -> str:
    return _user_value(app.ws.read("USER.md"))


def assistant_name(app: "App") -> str:
    return identity_fields(app.ws.read("IDENTITY.md"))["name"] or DEFAULT_NAME


def asked(app: "App") -> bool:
    """问过了：答过 / 跳过（kv），或升级前已经在聊天里告诉过称呼（USER.md 有称呼）。"""
    return app.db.kv_get(KV_ASKED) == "1" or bool(user_name(app))


def state(app: "App", lang: str | None = None, hint: str | None = None) -> dict:
    lg = _lang(lang or app.ws.lang)
    try:
        h = clean(hint or "")
    except ValueError:
        h = ""
    from . import intro

    return {"asked": asked(app), "user_name": user_name(app), "assistant_name": assistant_name(app),
            "defaults": {"user": h, "assistant": DEFAULT_NAME}, "suggestions": SUGGEST[lg], "questions": intro.questions(app, lg),
            "entry": intro.entry(app, lg)}


def _write_user(app: "App", value: str) -> bool:
    cur = app.ws.read("USER.md")
    if _set_line(cur, USER_LABELS, value, "What to call them" if "What to call them" in strip_comments(cur) or (not cur and app.ws.lang == "en") else "称呼", "USER") == cur:
        return False
    # 改称呼是「针对最新内容算变换」：行怎么改在短提交段里按最新 USER.md 定，不拿锁外读到的旧副本整份写回
    def edit(latest: str) -> str:
        en = "What to call them" in strip_comments(latest) or (not latest and app.ws.lang == "en")
        return _set_line(latest, USER_LABELS, value, "What to call them" if en else "称呼", "USER")

    res = mc.commit(app, mc.Change(why="naming user", msg="client: naming user", files=[mc.FileIntent("USER.md", transform=edit)]))
    if not res.ok:
        return False
    mc.record(app, res, "client: naming user")
    portrait = getattr(app, "portrait", None)
    if portrait is not None:
        portrait.clear()
    return True


def _write_identity(app: "App", value: str) -> bool:
    cur = app.ws.read("IDENTITY.md")

    def edit(latest: str) -> str:
        body = split_identity(latest)[1]
        head = latest[: len(latest) - len(body)]
        en = bool(re.search(r"^[ \t]*Name[ \t]*:", strip_comments(body), re.M)) or (not latest and app.ws.lang == "en")
        return head + _set_line(body, NAME_LABELS, value or DEFAULT_NAME, "Name" if en else "名字", "IDENTITY")

    if edit(cur) == cur:
        return False
    res = mc.commit(app, mc.Change(why="naming assistant", msg="client: naming assistant", files=[mc.FileIntent("IDENTITY.md", transform=edit)]))
    if not res.ok:
        return False
    mc.record(app, res, "client: naming assistant")
    app.persona.check_identity()
    return True


def apply(app: "App", user: str | None = None, assistant: str | None = None) -> dict:
    """写名字并记下问过。None = 不改；user 空串 = 清掉称呼（模型叫「你」）；assistant 空串 = 回到默认名。"""
    changed = []
    if user is not None and _write_user(app, clean(user)):
        changed.append("USER.md")
    if assistant is not None and _write_identity(app, clean(assistant)):
        changed.append("IDENTITY.md")
    app.db.kv_set(KV_ASKED, "1")
    if changed:
        app.memory.reindex()
        for rel in changed:
            files_changed(app, rel)
    if "USER.md" in changed:
        _resync_shares(app)
    return {"changed": changed}


def _resync_shares(app: "App") -> None:
    """没单独署名的分享，署名跟着称呼变：重发 share.put 给中继（没连上时暂存，重连 sync 补上）。"""
    cs = getattr(app, "compute_share", None)
    if cs is None or not cs.on():
        return
    for s in cs.store.all():
        if s["status"] == "active" and not s.get("display_name"):
            cs.link.push({"t": "share.put", "share": cs.share_frame(s)})


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError

    async def get(p, conn):
        return state(app, p.get("lang"), p.get("hint"))

    async def set_(p, conn):
        from . import intro

        try:  # 第一分钟那一屏的三个问题和设备信息也走这里（intro.py）；整份先校验，有一项不对就什么都不写
            for k in ("user_name", "assistant_name"):
                if p.get(k) is not None:
                    clean(p[k])
            ans, device = intro.check(p.get("answers"), p.get("device"))
            picked = intro.check_picks(p.get("picks"))
            more = intro.apply(app, ans, device)
            intro.save_picks(app, picked)
            res = apply(app, p.get("user_name"), p.get("assistant_name"))
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None
        res["changed"] = list(dict.fromkeys(res["changed"] + more["changed"]))
        return {**state(app, p.get("lang"), p.get("hint")), **res}

    return [
        Route("naming.get", get, owner="U01-util", kind="read"),
        Route("naming.set", set_, owner="U01-util", kind="write")]
