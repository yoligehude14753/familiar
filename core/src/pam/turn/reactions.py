# 表情回应与引用回复（B:react-core，规格 pam-muse-ref/specs/agent-react-core.md，编号 RC-*）：存取 message_reactions、发 message.reaction、
# 校验与归一 emoji、短标签解析、引用摘录、用户表情回流成下一轮隐藏说明、口味信号；另有流式剥离 [[reply:…]] / [u……] 的过滤器。
# 参数一律 design.policy("reactions").get(键, 默认) 现取。Portions adapted from OpenClaw (MIT, Copyright (c) 2026 OpenClaw Foundation)：
# reaction levels（off/ack/minimal/extensive）、reaction notices（不唤醒、下一轮一行说明、无变化不排队）、[Replying to: …] 引用行的做法。
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import TYPE_CHECKING

from ..base import design
from .. import prompts
from ..store.db import now
from ..store.events import MESSAGE_REACTION

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..store.db import DB

log = logging.getLogger("pam.reactions")
SESSION_CLASS = {"main": "main", "side": "side", "feed": "side", "idea": "side", "goal": "side"}  # RC-POL-4：feed/idea/goal 会话按 side 算
_MODS = re.compile("[︎️\U0001F3FB-\U0001F3FF]")
_EMOJI_CP = ((0x203C, 0x203C), (0x2049, 0x2049), (0x2122, 0x2122), (0x2139, 0x2139), (0x2190, 0x2BFF), (0x3030, 0x3030), (0x303D, 0x303D), (0x3297, 0x3297), (0x3299, 0x3299), (0x1F000, 0x1FAFF))
LABEL_RE = re.compile(r"\[u([0-9a-f]{6})\]")  # 给模型看的用户消息短标签 [u3f9a2c]（RC-QUOTE-5）
REPLY_RE = re.compile(r"\[\[\s*reply\s*:\s*([^\]\n]{1,64}?)\s*\]\]", re.I)
_MD = re.compile(r"(\*\*|__|~~|`+|^#{1,6}\s+|^>\s?|^\s*[-*+]\s+|^\s*\d{1,3}[.)]\s+|!\[[^\]]*\]\([^)]*\)|\[([^\]]+)\]\([^)]*\))", re.M)
_TAGS = re.compile(r"\[\[[^\]\n]{0,80}\]\]")


def _ok(r: dict | None, sid: str | None = None) -> bool:
    """RC-DATA-3 合格判定（eligible 与批量 quotes 共用）。"""
    if not r:
        return False
    meta = json.loads(r["meta"] or "{}")
    return (r["role"] in ("user", "assistant") and bool((r["content"] or "").strip() or (r["role"] == "user" and meta.get("attachments")))
            and not meta.get("hidden") and (sid is None or r["session_id"] == sid))


def pol() -> design.Policy:
    return design.policy("reactions")


# 进对话的给模型看的文字（工具返回、隐藏说明、引用行）跟实例语言走，免得英文渠道被中文带偏（规格 §6.2 r5）；系统提示块仍按项目约定只写中文
_MSG = {
    "zh": {"unavailable": "这里不能点表情", "bad_emoji": "emoji 要填一个表情，只能用这些：{palette}", "not_allowed": "不能用 {emoji}，只能用这些：{palette}",
           "no_target": "没有可以点的用户消息", "bad_ref": "认不出这条消息：{ref}。用消息前面的 [u……] 标签，或者省略",
           "ambiguous": "标签 {ref} 对上了不止一条，改用完整 id 或省略", "no_label": "缺少消息标签", "already": "这条已经回过了",
           "ack_only": "这一档只在要做一阵的事开头点“收到”表情，这次用文字回就好",
           "you": "你", "self": "自己"},
    "en": {"unavailable": "Reactions aren't available here", "bad_emoji": "emoji must be a single emoji, one of: {palette}",
           "not_allowed": "Can't use {emoji}, only these: {palette}", "no_target": "There's no user message to react to",
           "bad_ref": "Can't find that message: {ref}. Use the [u……] label in front of the message, or leave it out",
           "ambiguous": "Label {ref} matches more than one message; use the full id or leave it out", "no_label": "Missing message label",
           "already": "Already reacted to this one", "ack_only": "At this level, only react with an acknowledgment emoji when starting a longer task. Reply in text this time",
           "you": "you", "self": "they"},
}


def lang_of(app) -> str:
    try:
        from ..base.locale import effective
        return "en" if effective(app) == "en" else "zh"
    except Exception:  # noqa: BLE001  测试里的假 app 没有 cfg
        return "zh"


def msg(app, key: str, **kw) -> str:
    return _MSG[lang_of(app)][key].format(**kw)


# ---------- emoji（RC-DATA-4） ----------
def emoji_key(e: str | None) -> str:
    """比较、去重、映射用的键：去掉 U+FE0E/FE0F 和肤色修饰符。"""
    return _MODS.sub("", e or "").strip()


# 落地动画色组（端上的 burstTone）：红粉 / 黄橙 / 蓝 / 其余 accent；按去掉变体选择符后的 emoji 比，不用正则
TONES = {"red": "❤😍💕💖💗💘💝🥰", "yellow": "👍😂🙏🔥🤣😄😆🎉", "blue": "😢😮😭😯😲💧"}
TONE_OF = {c: t for t, cs in TONES.items() for c in cs}


def tone(emoji: str | None) -> str:
    k = emoji_key(emoji)
    return TONE_OF.get(k[:1], "accent") if k else "accent"


def summary(reactions: list[dict]) -> dict:
    """一条消息的表情聚合（端上直接显示）：{user, assistant}：每人每条最多一个，没有就是 None；落地动画色组在 reactions[].tone（red / yellow / blue / accent）。"""
    by = {r["by"]: r["emoji"] for r in reactions or [] if r.get("emoji")}
    return {"user": by.get("user"), "assistant": by.get("assistant")}


def normalize(e: str | None) -> str:
    """校验并返回要存的原样 emoji（去首尾空白）；不合格抛 ValueError（只在日志和 RPC 里用，给模型的文字由调用方另写）。"""
    s = str(e or "").strip()
    n16 = len(s.encode("utf-16-le")) // 2
    if not s or n16 > 16 or any(c.isspace() for c in s) or any(c.isascii() and c.isalnum() for c in s):
        raise ValueError(f"不是一个表情：{e!r}")
    if not any(lo <= ord(c) <= hi for c in s for lo, hi in _EMOJI_CP):
        raise ValueError(f"不是一个表情：{e!r}")
    return s


def excerpt(text: str, n: int) -> str:
    """去 markdown 记号、[[…]] 标签和 embed token，压成一行，取前 n 字加“…”（RC-HIST-2）。"""
    s = _TAGS.sub("", text or "")  # [u……] 标签只在发给模型时临时加，库里没有，这里不剥（免得误删正文里长得像的内容）
    s = _MD.sub(lambda m: m.group(2) or "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[:n].rstrip() + "…"


def att_names(r: dict) -> str:
    """只发了附件的消息：引文用文件名代替正文。"""
    return "、".join(str(a.get("name") or "") for a in json.loads(r["meta"] or "{}").get("attachments") or [] if a.get("name"))


def is_card(ref: str | None) -> bool:
    """引用目标是一张卡（presentation_id，wgt_ 开头）而不是一条消息。"""
    return str(ref or "").startswith("wgt_")


def label(mid: str) -> str:
    return "u" + re.sub(r"[^0-9a-f]", "", mid.lower())[-6:]


class Reactions:
    def __init__(self, app: "App", db: "DB", bus: "EventBus"):
        self.app = app
        self.db = db
        self.bus = bus
        self._pending: dict[str, asyncio.Event] = {}
        self._owner: dict[str, str] = {}  # 等入库的分段 → 它属于哪一轮（turn_id）：回合收尾按轮放开，不靠收尾途中还没出错才走到的那一行

    # ---------- 合格的消息（RC-DATA-3） ----------
    def eligible(self, mid: str, sid: str | None = None) -> dict:
        """同一会话里已入库、role ∈ user/assistant、正文非空（只发了附件的用户消息也算）、不隐藏的消息；否则 KeyError（RPC 映射为 not_found）。"""
        r = self.db.one("SELECT message_id, session_id, role, content, meta, created_at FROM messages WHERE message_id=?", (str(mid or ""),))
        if not _ok(r, sid):
            raise KeyError(f"没有这条消息：{mid}")
        return r

    # ---------- 分条回复里还没入库的前几段（流式中已发 message_done） ----------
    def hold(self, mid: str, turn_id: str = "") -> None:
        """agent 遇到 <message_break/> 发了前一段的 message_done，但这一步写完才入库：先登记，期间来的点表情 / 引用等它入库。
        turn_id：这一段属于哪一轮；这一轮收尾时 release_turn 一次放开它名下还没入库的段（这一轮中途出错也不会留下永远等不到的登记）。"""
        self._pending.setdefault(mid, asyncio.Event())
        if turn_id:
            self._owner[mid] = turn_id

    def release(self, mid: str) -> None:
        self._owner.pop(mid, None)
        ev = self._pending.pop(mid, None)
        if ev:
            ev.set()

    def release_turn(self, turn_id: str) -> int:
        """这一轮名下还在等入库的分段全部放开（回合收尾必走的出口）；返回放开几段。"""
        mids = [m for m, t in self._owner.items() if t == turn_id]
        for m in mids:
            self.release(m)
        return len(mids)

    def is_held(self, mid: str) -> bool:
        return str(mid or "") in self._pending

    async def ready(self, mid: str, timeout: float = 60.0) -> None:
        """mid 是正在等入库的分段：等它入库（或这一轮结束）再往下走；不是就立刻返回。"""
        ev = self._pending.get(str(mid or ""))
        if ev:
            try:
                await asyncio.wait_for(ev.wait(), timeout)
            except asyncio.TimeoutError:
                pass

    def resolve(self, sid: str, ref: str, roles: tuple = ("user", "assistant")) -> dict:
        """完整 id 或短标签（u3f9a2c / 3f9a2c / [u3f9a2c]）→ 同会话里唯一的那条合格消息；对不上或不唯一抛 ValueError（RC-QUOTE-5、U10）。"""
        ref = str(ref or "").strip().strip("[]").strip()
        if not ref:
            raise ValueError(msg(self.app, "no_label"))
        try:
            r = self.eligible(ref, sid)
            if r["role"] in roles:
                return r
        except KeyError:
            pass
        m = re.fullmatch(r"u?([0-9a-f]{6})", ref.lower())
        if not m:
            raise ValueError(msg(self.app, "bad_ref", ref=ref))
        q = ",".join("?" * len(roles))
        rows = self.db.all(f"SELECT message_id FROM messages WHERE session_id=? AND role IN ({q}) AND message_id LIKE ?"
                           " AND (content!='' OR (role='user' AND meta LIKE '%\"attachments\"%')) AND (meta NOT LIKE '%\"hidden\": true%' AND meta NOT LIKE '%\"hidden\":true%')",
                           (sid, *roles, f"%{m.group(1)}"))
        rows = [x for x in rows if label(x["message_id"]) == "u" + m.group(1)]
        if len(rows) != 1:
            raise ValueError(msg(self.app, "bad_ref" if not rows else "ambiguous", ref=ref))
        return self.eligible(rows[0]["message_id"], sid)

    # ---------- 读写（RC-DATA-1/5、RC-EVT-1） ----------
    def for_messages(self, ids: list[str]) -> dict[str, list[dict]]:
        """批量取 {message_id: [{by, emoji, tone}]}（RC-HIST-1）；撤销的不列。tone 是这个表情的落地动画色组（red / yellow / blue / accent），端上不再自己判断表情。"""
        ids = [i for i in ids if i]
        out: dict[str, list[dict]] = {i: [] for i in ids}
        for k in range(0, len(ids), 500):
            chunk = ids[k:k + 500]
            for r in self.db.all(f"SELECT message_id, by, emoji FROM message_reactions WHERE emoji IS NOT NULL AND message_id IN ({','.join('?' * len(chunk))})"
                                 " ORDER BY CASE by WHEN 'user' THEN 0 ELSE 1 END", chunk):
                out[r["message_id"]].append({"by": r["by"], "emoji": r["emoji"], "tone": tone(r["emoji"])})
        return out

    def of(self, mid: str) -> list[dict]:
        return self.for_messages([mid])[mid]

    def set(self, mid: str, by: str, emoji: str | None, sid: str | None = None) -> bool:
        """改 by 那一方的槽：新替旧，None 撤销（不删行，下一轮还能说“撤回了”）。按 emoji_key 比较，没变化返回 False 且不发事件。"""
        if by not in ("user", "assistant"):
            raise ValueError("by 只能是 user / assistant")
        msg = self.eligible(mid, sid)
        if by == "assistant" and msg["role"] != "user":
            raise ValueError("只能给用户的消息点表情")
        e = normalize(emoji) if emoji is not None else None
        key = emoji_key(e) if e else None
        cur = self.db.one("SELECT emoji_key FROM message_reactions WHERE message_id=? AND by=?", (mid, by))
        if (cur["emoji_key"] if cur else None) == key:
            return False
        with self.db.write() as c:
            c.execute("INSERT INTO message_reactions(message_id,by,emoji,emoji_key,session_id,updated_at) VALUES(?,?,?,?,?,?)"
                      " ON CONFLICT(message_id,by) DO UPDATE SET emoji=excluded.emoji, emoji_key=excluded.emoji_key, updated_at=excluded.updated_at",
                      (mid, by, e, key, msg["session_id"], now()))
        self.bus.emit(MESSAGE_REACTION, {"session_id": msg["session_id"], "message_id": mid, "message_role": msg["role"], "by": by, "emoji": e,
                                             "reactions": self.of(mid), "reaction_summary": summary(self.of(mid))})
        return True

    def delete_session(self, sid: str) -> None:
        """RC-DATA-6：删会话时一起删它的表情（session.delete 在 sessions.py 里按表批量删，这里给单独删用）。"""
        with self.db.write() as c:
            c.execute("DELETE FROM message_reactions WHERE session_id=?", (sid,))

    # ---------- 引用（RC-HIST-2、RC-QUOTE-3） ----------
    def drop_for_message(self, mid: str, c=None) -> None:
        """删这条消息上的表情行（删卡 / 删消息时调）。c：已经在写事务里的连接。"""
        if c is not None:
            c.execute("DELETE FROM message_reactions WHERE message_id=?", (mid,))
            return
        with self.db.write() as cx:
            cx.execute("DELETE FROM message_reactions WHERE message_id=?", (mid,))

    def quote(self, target: str | None, n: int | None = None) -> dict | None:
        """chat.history / delta.message_done 的 reply_to；被引的那条不在或不合格时 missing。引文取库里原文，不受压缩影响。"""
        if not target:
            return None
        n = n or int(pol().get("quote.excerpt_chars", 200))
        if is_card(target):  # 引用的是一张卡（F27）：message_id 给宿主消息（端上跳转用），另带 presentation_id；摘录是卡片标题
            from ..chat.presentations import card_title
            try:
                c = self.app.presentations.quote_target(target)
            except KeyError:
                return {"message_id": None, "presentation_id": target, "role": None, "excerpt": "", "missing": True}
            return {"message_id": c["message_id"], "presentation_id": target, "kind": c["kind"], "role": "assistant",
                    "excerpt": excerpt(card_title(c["kind"], c["data"]), n)}
        r = self.db.one("SELECT message_id, session_id, role, content, meta, created_at FROM messages WHERE message_id=?", (target,))
        return self._quote_row(target, r, n)

    def _quote_row(self, target: str, r: dict | None, n: int) -> dict:
        """行已删：missing + deleted（端上写“消息已删除”）；行还在但不合格（隐藏、空正文）：只 missing（“原消息不可用”）。"""
        if not _ok(r):
            return {"message_id": target, "role": None, "excerpt": "", "missing": True, **({} if r else {"deleted": True})}
        return {"message_id": target, "role": r["role"], "excerpt": excerpt(r["content"] or att_names(r), n)}

    def quotes(self, targets: list[str | None]) -> dict[str, dict]:
        """chat.history 用：一次查询批量取 reply_to（RC-HIST-1/2）；卡片引用逐个走 quote()（少见）。"""
        n = int(pol().get("quote.excerpt_chars", 200))
        ids = list({t for t in targets if t and not is_card(t)})
        rows: dict[str, dict] = {}
        for k in range(0, len(ids), 500):
            chunk = ids[k:k + 500]
            for r in self.db.all(f"SELECT message_id, session_id, role, content, meta, created_at FROM messages WHERE message_id IN ({','.join('?' * len(chunk))})", chunk):
                rows[r["message_id"]] = r
        out = {t: self._quote_row(t, rows.get(t), n) for t in ids}
        for t in {t for t in targets if t and is_card(t)}:
            out[t] = self.quote(t)
        return out

    def quote_line(self, target: str) -> str:
        """发给模型的引用行（unit reactions.quote_line）；被引的那条不在就空。"""
        q = self.quote(target, int(pol().get("quote.model_excerpt_chars", 120)))
        if not q or q.get("missing"):
            return ""
        block = "blocks/session/quote_line" + ("_en" if lang_of(self.app) == "en" else "")
        if q.get("presentation_id"):  # 模型看到的是被引的那张卡（类型 + 标题 + 关键内容），不是宿主消息整条
            from ..chat.presentations import card_excerpt, card_refs
            c = self.app.presentations.quote_target(target)
            line = prompts.render(block, who=msg(self.app, "you"), excerpt=excerpt(card_excerpt(c["kind"], c["data"]),
                                                                                       int(pol().get("quote.model_excerpt_chars", 120)))).strip()
            refs = card_refs(c["kind"], c["data"], lang_of(self.app))
            return f"{line} {refs}" if refs else line
        return prompts.render(block, who=msg(self.app, "you" if q["role"] == "assistant" else "self"), excerpt=q["excerpt"]).strip()

    # ---------- 用户表情回流（RC-NOTE） ----------
    def notice_applies(self, sid: str) -> bool:
        p = pol()
        if not p.get("notice.enabled", True):
            return False
        s = self.db.one("SELECT kind FROM sessions WHERE session_id=?", (sid,))
        if not s or s["kind"] in (p.get("notice.skip_kinds", ["feed"]) or []):  # feed 讨论会话：口味摘要读它的用户消息时不滤隐藏行，说明会被当成用户原话
            return False
        return SESSION_CLASS.get(s["kind"]) in p.get("assistant.sessions", ["main", "side"])

    def pending_note(self, sid: str) -> str | None:
        """这段时间用户在助手消息上的表情变化（和上次告诉模型的 noted_key 不同的）写成一条说明，同时把 noted_key 更新成现在的值。"""
        return self.pending_note_with_ids(sid)[0]

    def pending_note_with_ids(self, sid: str, ack: list | None = None) -> tuple[str | None, list[str]]:
        """ack：给了就不当场标记「已告诉模型」，只往里记一个待办，由回合在第一次模型回复成功后执行（不然这一轮在模型回话前失败，这条说明永远不会再给）。
        同 pending_note，另返回说明里摘录了正文的助手消息 id（记进隐藏行 meta.reaction_of，messages.delete 删那条时连说明一起删）。"""
        if not self.notice_applies(sid):
            return None, []
        from ..chat.chat_clear import cut

        p = pol()
        rows = self.db.all("SELECT r.message_id, r.emoji, r.emoji_key, r.noted_key, r.noted_emoji, m.content FROM message_reactions r"
                           " JOIN messages m ON m.message_id=r.message_id WHERE r.session_id=? AND r.by='user' AND m.role='assistant'"
                           " AND m.created_at>? AND IFNULL(r.emoji_key,'')!=IFNULL(r.noted_key,'') ORDER BY r.updated_at DESC", (sid, cut(self.db, sid)))
        if not rows:
            return None, []
        n, mx = int(p.get("notice.excerpt_chars", 40)), max(1, int(p.get("notice.max_lines", 5)))
        en = lang_of(self.app) == "en"
        sfx = "_en" if en else ""
        dflt = ({"added": '- Your message "{excerpt}": the user reacted {emoji}', "removed": '- Your message "{excerpt}": the user removed {emoji}',
                 "more": "- {n} more"} if en else
                {"added": "- 你那条“{excerpt}”，用户点了 {emoji}", "removed": "- 你那条“{excerpt}”，用户撤回了 {emoji}", "more": "- 另有 {n} 条"})
        lines = []
        for r in rows:
            ex = excerpt(r["content"], n)
            if r["emoji_key"]:
                lines.append(p.get(f"notice.line_added{sfx}", dflt["added"]).format(excerpt=ex, emoji=r["emoji"]))
            else:
                lines.append(p.get(f"notice.line_removed{sfx}", dflt["removed"]).format(excerpt=ex, emoji=r["noted_emoji"] or ""))
        extra = len(lines) - mx
        lines = lines[:mx][::-1]  # 只留最新的几条，按时间正序
        quoted = [r["message_id"] for r in rows[:mx]]
        if extra > 0:
            lines.append(p.get(f"notice.line_more{sfx}", dflt["more"]).format(n=extra))
        sql = "UPDATE message_reactions SET noted_key=emoji_key, noted_emoji=emoji WHERE message_id=? AND by='user' AND IFNULL(emoji_key,'')=?"
        # 只标记「刚才给模型看的那一版」：这期间他又换了表情（emoji_key 变了）的不算已告诉
        marks = [(r["message_id"], r["emoji_key"] or "") for r in rows]

        def mark() -> None:
            with self.db.write() as c:
                c.executemany(sql, marks)
        if ack is None:
            mark()
        else:
            ack.append(mark)
        return prompts.render("blocks/session/reaction_notice" + sfx, lines="\n".join(lines)).strip(), quoted

    # ---------- 口味信号（RC-TASTE-1） ----------
    def taste_evidence(self, since: float | None = None, limit: int | None = None, include_side: bool = False) -> list[dict]:
        """用户在主聊天助手消息上点的、现在还在的表情，按时间倒序：[{emoji, excerpt, at, message_id}]。include_side=True 给夜间复盘用（含旁聊）。"""
        p = pol()
        since = since if since is not None else now() - float(p.get("taste.days", 14)) * 86400
        limit = limit or int(p.get("taste.limit", 30))
        kinds = ("main", "side", "feed", "idea", "goal") if include_side else ("main",)
        rows = self.db.all(f"SELECT r.message_id, r.emoji, r.updated_at, m.content FROM message_reactions r JOIN messages m ON m.message_id=r.message_id"
                           f" JOIN sessions s ON s.session_id=r.session_id WHERE r.by='user' AND r.emoji IS NOT NULL AND m.role='assistant'"
                           f" AND s.kind IN ({','.join('?' * len(kinds))}) AND r.updated_at>=? AND (m.meta NOT LIKE '%\"hidden\": true%' AND m.meta NOT LIKE '%\"hidden\":true%')"
                           " ORDER BY r.updated_at DESC LIMIT ?", (*kinds, since, limit))
        return [{"emoji": r["emoji"], "excerpt": excerpt(r["content"], int(p.get("notice.excerpt_chars", 40))), "at": r["updated_at"], "message_id": r["message_id"]}
                for r in rows]

    def last_user_reaction_at(self) -> float | None:
        r = self.db.one("SELECT MAX(updated_at) AS t FROM message_reactions WHERE by='user'")
        return r["t"] if r else None


# ---------- 模型输出里的引用标签（RC-QUOTE-6/8） ----------
HEAD_REPLY_RE = re.compile(r"\A\s*\[\[\s*reply\s*:\s*([^\]\n]{1,64}?)\s*\]\][ \t]*(?:\n|\Z)", re.I)


def strip_labels(text: str, labels: set[str] | None) -> str:
    """只剥这一轮真给过模型的 [u……] 标签（labels 里的）；正文里别的长得像的内容原样留着。labels=None 时一个都不剥。"""
    if not labels or "[u" not in text:
        return text
    return re.sub(r"\[u([0-9a-f]{6})\] ?", lambda m: "" if "u" + m.group(1) in labels else m.group(0), text)


def extract_reply(text: str, labels: set[str] | None = None) -> tuple[str, list[str]]:
    """去掉正文里所有 [[reply:…]] 和本轮给过模型的 [u……] 标签，返回 (干净正文, 引用)。
    只有段首单独一行的 [[reply:…]] 算引用（RC-QUOTE-6）；写在句中的照样剥掉，但不生成引用条。"""
    if not text or "[" not in text:
        return text, []
    head = HEAD_REPLY_RE.match(text)
    refs = [head.group(1).strip()] if head else []
    clean = strip_labels(REPLY_RE.sub("", text), labels)
    if refs or clean != text:
        clean = re.sub(r"^[ \t]*\n", "", clean)
        clean = re.sub(r"[ \t]+\n", "\n", clean)
        clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    return clean, refs


class ReplyTagFilter:
    """流式剥标签：疑似 [[reply: 或 [u + 6 位十六进制 + ] 的片段先扣住；确认不是就原样放行，确认是就吞掉（同 soul.SoulTagFilter 的做法）。"""

    def __init__(self, labels: set[str] | None = None) -> None:
        self.labels = labels or set()  # 只吞这一轮真给过模型的 [u……]；别的原样放行
        self.buf = ""
        self.eat = ""  # 刚吞掉一个标签：紧跟的一个换行（[[reply:…]] 后）或空格（[u……] 后）也吞掉

    def _maybe(self, s: str) -> bool:
        low = s.lower()
        if low.startswith("[["):  # [[reply:…]]
            head = "[[reply:"
            if len(low) < len(head):
                return head.startswith(low)
            if not low.startswith(head):
                return False
            rest = s[len(head):]
            if "\n" in rest or len(rest) > 66:
                return False
            j = rest.find("]")
            return j < 0 or rest[j:] == "]"  # 还差最后一个 ]
        m = re.fullmatch(r"\[(u[0-9a-f]{0,6})?", low)  # [u3f9a2c] 还没写完
        return bool(m) and bool(self.labels) and (not m.group(1) or any(x.startswith(m.group(1)) for x in self.labels))

    def feed(self, t: str) -> str:
        s, out = self.buf + t, []
        self.buf = ""
        if self.eat and s:
            if s[0] == self.eat:
                s = s[1:]
            self.eat = ""
        while s:
            i = s.find("[")
            if i < 0:
                out.append(s)
                break
            out.append(s[:i])
            s = s[i:]
            m = REPLY_RE.match(s)
            if not m:
                m = LABEL_RE.match(s)
                if m and "u" + m.group(1) not in self.labels:
                    m = None
            if m:
                s = s[m.end():]
                e = "\n" if m.re is REPLY_RE else " "
                if s.startswith(e):
                    s = s[1:]
                elif not s:
                    self.eat = e
                continue
            if self._maybe(s):
                self.buf = s
                break
            out.append(s[0])
            s = s[1:]
        return "".join(out)

    def flush(self) -> str:
        s, self.buf = self.buf, ""
        return s


# ---------- 模型工具 chat.react（RC-TOOL） ----------
PALETTE = ["👍", "❤️", "😂", "😮", "😢", "🙏", "🫶", "🎉", "🔥", "👀", "✍️", "✅"]
ACK = ["👀", "✍️"]


def react_available(app: "App", ctx) -> bool:
    """RC-TOOL-2：level=off、会话类型不在 assistant.sessions 时不下发。"""
    p = pol()
    if str(p.get("assistant.level", "normal")) == "off":
        return False
    try:
        kind = app.session_store.session(ctx.session_id)["kind"]
    except KeyError:
        return False
    return SESSION_CLASS.get(kind) in p.get("assistant.sessions", ["main", "side"])


async def chat_react(app: "App", ctx, a: dict) -> dict:
    p = pol()
    level = str(p.get("assistant.level", "normal"))
    if not react_available(app, ctx):
        return {"error": msg(app, "unavailable")}
    is_ack_k = {emoji_key(x) for x in p.get("assistant.ack_emoji", ACK)}
    palette = [str(x) for x in p.get("assistant.palette", PALETTE)]
    if level == "ack":
        palette = [x for x in palette if emoji_key(x) in is_ack_k] or [str(x) for x in p.get("assistant.ack_emoji", ACK)]
    try:
        e = normalize(a.get("emoji"))
    except ValueError:
        return {"error": msg(app, "bad_emoji", palette=" ".join(palette))}
    k = emoji_key(e)
    if k not in {emoji_key(x) for x in palette}:  # RC-TOOL-3（ack 档只剩“收到”表情）
        return {"error": msg(app, "not_allowed", emoji=e, palette=" ".join(palette))}
    ref = a.get("message_id") or ctx.turn.get("input_id")
    if not ref:
        return {"error": msg(app, "no_target")}
    try:
        m = app.reactions.resolve(ctx.session_id, ref, roles=("user",))  # RC-DATA-5：只能点用户消息
    except ValueError as ex:
        return {"error": str(ex)}
    mid = m["message_id"]
    done = ctx.turn.setdefault("reacted", set())
    if mid in done:  # RC-TOOL-4：同一轮只认第一次
        return {"status": "skipped", "reason": msg(app, "already")}
    # RC-TOOL-5：ack 表情点在本轮这条上、每轮第一次算“收到”。点不点、多久点一次、用哪个由模型定，程序不设间隔、不设同表情冷却。
    # 不要求同一步就开工（模型常先单独点 👀、下一步再调工具）；这一轮最后没调任何非 silent 工具的，回合结束时撤回（agent.run_turn finally）。
    receipt = k in is_ack_k and not ctx.turn.get("ack_used") and mid == ctx.turn.get("input_id")
    if level == "ack" and not receipt:
        return {"status": "skipped", "reason": msg(app, "ack_only")}
    app.reactions.set(mid, "assistant", e, ctx.session_id)  # RC-EVT-4：执行时立刻发 message.reaction
    done.add(mid)
    if receipt:
        ctx.turn["ack_used"] = True
        if not ctx.turn.get("worked"):
            ctx.turn["ack_pending"] = (mid, k)  # 这一轮之后真开工就留着，否则撤回
    if a.get("end_turn") is True or str(a.get("end_turn")).lower() == "true":
        ctx.turn["react_end_turn"] = True  # RC-TOOL-7
    return {"ok": True}  # RC-TOOL-10


def settle_ack(app: "App", ctx) -> None:
    """回合结束：点了“收到”表情却一直没调非 silent 工具（没真开工）的，撤回这个表情（RC-TOOL-5）。"""
    pend = ctx.turn.pop("ack_pending", None)
    if not pend or ctx.turn.get("worked"):
        return
    mid, k = pend
    try:
        cur = app.db.one("SELECT emoji_key FROM message_reactions WHERE message_id=? AND by='assistant'", (mid,))
        if cur and cur["emoji_key"] == k:
            app.reactions.set(mid, "assistant", None)
    except (KeyError, ValueError):
        pass
