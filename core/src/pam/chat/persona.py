# 人设运行时（B:persona，docs/design/persona.md）：签名 emoji 冷却、常驻文件外部改动通知、identity.get / identity.updated、回复 emoji 兜底。
# 用法：p = Persona(app)；p.directives(sid, layout) -> 本轮指令行；p.self_wrote(sid, rel)；p.identity()；p.check_identity()；p.enforce(text)
# 参数只经 design.policy("persona") 现取；状态存 db.kv（persona_snap:<sid> 去注释后的文件文本、persona_snap_index 会话先后、identity_hash、
# persona_change_mention 夜间成长换了某项性格的档时留给下次对话提一句）。
# 陪伴层（companion/design.md §1.2、§1.5）：directives() 按 IDENTITY.md frontmatter 的旋钮选 persona_dials 一行（不给模型旋钮数值）、带一行你们认识的情况（acquaintance：只有事实，不分阶段）。
from __future__ import annotations

import difflib
import hashlib
import json
import re
from typing import TYPE_CHECKING

from ..base import design
from .. import prompts
from ..store.events import IDENTITY_UPDATED
from ..base.rpc_base import Route
from ..store.workspace import DIAL_KEYS, identity_body, identity_fields, strip_comments

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..store.workspace import Workspace
    from ..store.db import DB

USER_FACING = ("user_chat", "side_chat", "proactive_delivery")  # 冷却和改动通知只对这三类会话（P-EMO-2、P-NOTE-1）
DEFAULT_FILES = ["SOUL.md", "IDENTITY.md", "USER.md", "AGENTS.md", "TOOLS.md", "dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md"]


PUBLIC_FIELDS = ("name", "creature", "description", "vibe", "emoji", "tagline", "avatar")  # 与 proto/CONTRACT.md identity.get 一致


def public_fields(f: dict) -> dict:
    return {k: f.get(k) for k in PUBLIC_FIELDS}


def _h(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _pol():
    return design.policy("persona")


_SEG = re.compile(r"<!--\s*([\w.=]+)\s*-->\s*\n(.*?)(?=\n<!--\s*[\w.=]+\s*-->|\Z)", re.S)
CHANGE_WORDS = {  # 旋钮累计变化 → 给模型的白话（不带数字）
    "zh": {("warmth", 1): "更愿意表达关心", ("warmth", -1): "少说暖心话、多用行动", ("playfulness", 1): "更放得开、多开点玩笑",
           ("playfulness", -1): "更正经一点", ("directness", 1): "更直接", ("directness", -1): "更多先摆选择", ("verbosity", 1): "讲得更展开",
           ("verbosity", -1): "说得更简短", ("initiative", 1): "更主动一点", ("initiative", -1): "少打扰一点"},
    "en": {("warmth", 1): "showing a bit more care", ("warmth", -1): "caring through actions more than words", ("playfulness", 1): "joking a bit more",
           ("playfulness", -1): "being a bit more serious", ("directness", 1): "being more direct", ("directness", -1): "offering options first",
           ("verbosity", 1): "explaining more fully", ("verbosity", -1): "keeping replies shorter", ("initiative", 1): "reaching out a bit more",
           ("initiative", -1): "interrupting less"},
}


def segments(name: str) -> dict[str, str]:
    """把带 <!-- 标记 --> 分段的块读成 {标记: 正文}（persona_dials）。"""
    return {m.group(1): m.group(2).strip() for m in _SEG.finditer(prompts.load(name))}


def dial_range(key: str) -> tuple[float, float]:
    """旋钮范围（persona.toml dials.range）。"""
    lo, hi = (_pol().get(f"dials.range.{key}", [0.0, 1.5]) or [0.0, 1.5])[:2]
    return float(lo), float(hi)


TIERS = ("low", "mid", "high")


def tier_of(v: float) -> str:
    """旋钮值落在哪一档（dials.low_below / high_above）；每轮指令和夜间成长都只按档说话，不给模型数字。"""
    lo, hi = float(_pol().get("dials.low_below", 0.35)), float(_pol().get("dials.high_above", 0.65))
    return "low" if v < lo else "high" if v > hi else "mid"


def tier_value(key: str, tier: str) -> float | None:
    """把一项性格放进某一档：取这一档在该旋钮范围里的中点；这一档在范围之外（比如 directness 没有低档）返回 None。"""
    lo, hi = dial_range(key)
    a, b = float(_pol().get("dials.low_below", 0.35)), float(_pol().get("dials.high_above", 0.65))
    x, y = {"low": (lo, min(a, hi)), "mid": (max(a, lo), min(b, hi)), "high": (max(b, lo), hi)}[tier]
    v = round((x + y) / 2, 2)
    return v if x < y and tier_of(v) == tier else None


def resolve_dials(fields: dict) -> dict[str, float]:
    """IDENTITY 解析结果 -> 五个旋钮：frontmatter dials > preset 表 > dials.default（旧格式没有 frontmatter 时全用默认）。"""
    p = _pol()
    out = {k: float(v) for k, v in (p.get("dials.default", {}) or {}).items() if k in DIAL_KEYS and isinstance(v, (int, float))}
    for k in DIAL_KEYS:
        out.setdefault(k, 1.0 if k == "initiative" else 0.5)
    preset = fields.get("preset")
    if isinstance(preset, str) and preset in (p.get("preset.names", []) or []):
        out.update({k: float(v) for k, v in (p.get(f"preset.{preset}", {}) or {}).items() if k in DIAL_KEYS and isinstance(v, (int, float))})
    out.update(fields.get("dials") or {})
    return out


def user_call_name(user_md: str, lang: str = "zh") -> str:
    """P1 的 {{user_call_name}}：USER.md「称呼：」，没有就「名字：」，都没有用"用户"/"the user"（不自创昵称）。"""
    for k in ("称呼", "What to call them", "名字", "Name"):
        m = re.search(rf"^[ \t]*{re.escape(k)}[ \t]*[：:][ \t]*(\S.*)$", strip_comments(user_md or ""), re.M | re.I)
        if m and not re.match(r"^[（(\[【].*[）)\]】]$", m.group(1).strip()):
            return m.group(1).strip()
    return "the user" if lang == "en" else "用户"


def model_display(model: str) -> str:
    """内部模型 id -> 给用户说的模型名（P-WHO-5）：policy model_display.names 优先，否则去掉 -next 及之后的后缀。"""
    names = _pol().get("model_display.names", {})
    if isinstance(names, dict) and isinstance(names.get(model), str):
        return names[model]
    return re.sub(r"-next\b.*$", "", model or "")


_PUNCT = set("，。！？、；：,.!?;:)）」』】》…~～")


def _cjk(ch: str) -> bool:
    return bool(ch) and ("\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf")


def has_emoji(text: str, emoji: str) -> bool:
    """签名 emoji 在不在正文里：带不带 FE0F 变体选择符都算同一个（☀ 与 ☀️、❤ 与 ❤️）。"""
    base = (emoji or "").rstrip("\ufe0f")
    return bool(base) and base in (text or "")


def strip_emoji(text: str, emoji: str, keep_first: bool = False) -> str:
    """去掉签名 emoji（keep_first 时留第一个）。句中那个位置原来是停顿：中文补"，"，英文后接大写补". "，其余补空格；行首行尾、挨着标点直接去掉。"""
    base = emoji.rstrip("\ufe0f")
    pat = re.compile(r"[ \t]*" + re.escape(base) + "\ufe0f?" + r"[ \t]*")
    seen = {"n": 0}

    def rep(m: re.Match) -> str:
        seen["n"] += 1
        if keep_first and seen["n"] == 1:
            return m.group(0)
        prev = text[m.start() - 1] if m.start() > 0 else ""
        nxt = text[m.end()] if m.end() < len(text) else ""
        if prev in ("", "\n") or nxt in ("", "\n") or prev in _PUNCT or nxt in _PUNCT:
            return ""
        if _cjk(prev):
            return "，"
        return ". " if nxt.isupper() else " "

    return pat.sub(rep, text)


class EmojiHold:
    """流式时就扣下签名 emoji（F40：只在入库前去掉的话，用户会看到 ✨ 先出来再被删掉）。
    drop_all=True（冷却期内 / strip_all）：每个签名 emoji 都不推；否则（cooldown 非冷却 / strip_extra）推第一个、扣后面的。
    emoji 由几个码位组成、被切在两块之间时，先扣住半截（最多 emoji 长度 - 1 个字符）。删掉签名 emoji 后补标点由入库前的 enforce 做，
    改过的段 message_done 带全文替换。"""

    def __init__(self, emoji: str, drop_all: bool):
        self.base = emoji.rstrip("\ufe0f")
        self.drop_all = drop_all
        self.seen = 0
        self.pend = ""
        self.after = False  # 刚扣下一个，紧跟的 FE0F 也扣

    def feed(self, t: str) -> str:
        buf, out, b = self.pend + t, "", self.base
        self.pend = ""
        i = 0
        while i < len(buf):
            if self.after and buf[i] == "\ufe0f":
                i += 1
                continue
            self.after = False
            if buf.startswith(b, i):
                self.seen += 1
                if self.drop_all or self.seen > 1:
                    self.after = True
                else:
                    out += b
                i += len(b)
                continue
            if len(buf) - i < len(b) and b.startswith(buf[i:]):  # 尾部可能是半截 emoji
                self.pend = buf[i:]
                break
            out += buf[i]
            i += 1
        return out

    def flush(self) -> str:
        out, self.pend, self.after = self.pend, "", False
        return out


SNAP_KV = "persona_snap:"  # persona_snap:<会话号> = 本会话看到的常驻文件去注释文本


class Persona:
    def __init__(self, app: "App", db: "DB", ws: "Workspace", bus: "EventBus"):
        self.app = app
        self.db = db
        self.ws = ws
        self.bus = bus

    # ---------- identity ----------
    def identity(self) -> dict:
        """IDENTITY.md 解析结果（含 frontmatter 的 preset、dials，Core 内部用；未设为 None，名字缺省 mili）。"""
        return identity_fields(self.ws.read("IDENTITY.md"))

    def public_identity(self) -> dict:
        """给客户端的身份（identity.get、identity.updated）：只有 PUBLIC_FIELDS 七个，旋钮数字不出 Core（规格"不给数字"）。"""
        return public_fields(identity_fields(self.ws.read("IDENTITY.md")))

    def check_identity(self) -> bool:
        """IDENTITY.md 内容变了就发 identity.updated（谁写的都一样：pam.write / pam.edit、memory.files.put、外部直接改）。"""
        text = self.ws.read("IDENTITY.md")
        h = _h(text)
        old = self.db.kv_get("identity_hash")
        if old == h:
            return False
        self.db.kv_set("identity_hash", h)
        if old is None:  # 第一次只记基线（App.init 启动时就调一次，之后的第一次改名照常推送）
            return False
        self.bus.emit(IDENTITY_UPDATED, public_fields(identity_fields(text)))
        return True

    # ---------- 签名 emoji ----------
    def _recent_used(self, sid: str, emoji: str, n: int) -> bool:
        """最近 n 条助理回复里用过签名 emoji 没有。scope=visible（缺省）看用户能看到的全部会话，session 只看本会话。
        同一轮前面几步已入库的正文也算（系统提示一轮只拼一次，冷却指令管不到同一轮的后几步，F40 10-30 复现）。"""
        from .session_store import VISIBLE_KINDS

        if _pol().get("signature_emoji.cooldown_scope", "visible") == "session":
            rows = self.db.all("SELECT content FROM messages WHERE session_id=? AND role='assistant' AND content!='' AND compacted=0"
                                   " ORDER BY created_at DESC LIMIT ?", (sid, n))
        else:
            marks = ",".join("?" * len(VISIBLE_KINDS))
            rows = self.db.all("SELECT m.content FROM messages m JOIN sessions s ON s.session_id=m.session_id"
                                   f" WHERE (s.kind IN ({marks}) OR m.session_id=?) AND m.role='assistant' AND m.content!='' AND m.compacted=0"
                                   " ORDER BY m.created_at DESC LIMIT ?", (*VISIBLE_KINDS, sid, n))
        return any(has_emoji(r["content"] or "", emoji) for r in rows)

    def cooldown_active(self, sid: str, emoji: str | None) -> bool:
        n = _pol().get("signature_emoji.cooldown_replies", 6)
        if not emoji or n <= 0:
            return False
        return self._recent_used(sid, emoji, n)

    def enforce(self, text: str, sid: str | None = None) -> str:
        """回复入库前的兜底（P-EMO-2）。cooldown（缺省）：冷却期内去掉签名 emoji，否则只留第一个；
        strip_extra 只留第一个；strip_all 全部去掉；off 原样。去掉时按上下文补逗号或空格，不留双空格。"""
        mode = _pol().get("signature_emoji.enforce", "cooldown")
        emoji = self.identity()["emoji"]
        if mode == "off" or not emoji or not has_emoji(text or "", emoji):
            return text
        keep = mode in ("strip_extra", "cooldown")
        if mode == "cooldown" and sid:
            n = _pol().get("signature_emoji.cooldown_replies", 6)
            keep = not (n > 0 and self._recent_used(sid, emoji, n))
        elif mode not in ("strip_extra", "strip_all", "cooldown"):
            return text
        return strip_emoji(text, emoji, keep_first=keep)

    def stream_hold(self, sid: str) -> EmojiHold | None:
        """这一步流式用的签名 emoji 扣留器（与 enforce 同一套模式和冷却判断）；off、没有签名 emoji 时返回 None。"""
        mode = _pol().get("signature_emoji.enforce", "cooldown")
        emoji = self.identity()["emoji"]
        if not emoji or mode not in ("cooldown", "strip_extra", "strip_all"):
            return None
        drop = mode == "strip_all"
        if mode == "cooldown":
            n = _pol().get("signature_emoji.cooldown_replies", 6)
            drop = n > 0 and self._recent_used(sid, emoji, n)
        return EmojiHold(emoji, drop)

    # ---------- 常驻文件外部改动 ----------
    def _files(self) -> list[str]:
        files = _pol().get("change_notice.files", DEFAULT_FILES)
        return [f for f in files if isinstance(f, str)]

    def _read(self, rel: str) -> str:
        text = self.ws.read(rel)
        if rel == "IDENTITY.md":
            text = identity_body(text)  # 旋钮在 frontmatter，夜里微调不发改动通知、不给模型看数字
        return strip_comments(text)  # 注释（模板说明）不进 diff（P-FILE-5）

    def _load(self, sid: str) -> dict | None:
        raw = self.db.kv_get(SNAP_KV + sid)
        return json.loads(raw) if raw else None

    def _save(self, sid: str, snap: dict, unchanged: bool = False) -> None:
        """存本会话看到的去注释文本（算 diff 要原文，hash 不够）；只留最近 keep_sessions 个会话，其余删掉。
        unchanged：调用方刚读出来的就是库里这份（每轮 changes 比完发现没变）：不重写快照，索引里本会话已在最后也就什么都不写；
        否则快照和索引放同一个写事务。"""
        db = self.db
        have = json.loads(db.kv_get("persona_snap_index") or "[]")
        order = [s for s in have if s != sid] + [sid]
        keep = max(1, int(_pol().get("change_notice.keep_sessions", 50)))
        order_kept = order[-keep:]
        if unchanged and have == order_kept:
            return
        with db.write():
            if not unchanged:
                db.kv_set(SNAP_KV + sid, json.dumps(snap, ensure_ascii=False))
            for old in order[:-keep]:
                db.kv_del(SNAP_KV + old)
            db.kv_set("persona_snap_index", json.dumps(order_kept))

    def self_wrote(self, sid: str, rel: str) -> None:
        """本会话自己用 pam.write / pam.edit 写了常驻文件：更新本会话的基线，下一轮不给自己发通知（P-NOTE-2）。"""
        if rel == "IDENTITY.md":
            self.check_identity()
        if rel not in self._files():
            return
        snap = self._load(sid)
        if snap is None:
            return
        snap[rel] = self._read(rel)
        self._save(sid, snap)

    def changes(self, sid: str) -> list[str]:
        """和本会话上一轮看到的比，返回在对话之外被改过的文件的通知文本；会话第一轮只记基线（P-NOTE-2）。"""
        if not _pol().get("change_notice.enabled", True):
            return []
        cap = _pol().get("change_notice.max_diff_chars", 1200)
        cur = {f: self._read(f) for f in self._files()}
        old = self._load(sid)
        self._save(sid, cur, unchanged=old == cur)
        if old is None:
            return []
        out = []
        for f, text in cur.items():
            prev = old.get(f)
            if prev is None or _h(prev) == _h(text):
                continue
            diff = "\n".join(ln for ln in difflib.unified_diff(prev.splitlines(), text.splitlines(), lineterm="", n=0)
                             if not ln.startswith(("---", "+++", "@@")))
            if len(diff) > cap:
                diff = diff[:cap] + "\n…"
            out.append(prompts.render("blocks/turn_directives/persona_file_changed", file=f, diff=diff).strip())
        return out

    # ---------- 旋钮与认识的情况（陪伴层）----------
    def companion_on(self) -> bool:
        """陪伴层模块（modules/REGISTRY.toml companion）：关着时旋钮按默认、不拼旋钮/认识的情况/成长提一句。"""
        mods = getattr(self.app, "modules", None)
        return mods is None or mods.enabled("companion")

    def dials(self) -> dict[str, float]:
        """当前五个旋钮（钳到范围里）。"""
        if not self.companion_on():
            return resolve_dials({})  # 关陪伴层：用默认旋钮
        return {k: max(dial_range(k)[0], min(dial_range(k)[1], v)) for k, v in resolve_dials(self.identity()).items()}

    def dial_line(self) -> str:
        """P2：每个旋钮按档选一句，拼成一行；initiative 不进 prompt。verbosity 只说偏短还是偏详细，不给句数（中档不加话）。"""
        seg = segments("blocks/turn_directives/persona_dials")
        out = []
        for k, v in self.dials().items():
            tier = tier_of(v)
            if seg.get(f"{k}.{tier}"):
                out.append(seg[f"{k}.{tier}"])
        return "".join(out)

    def acquaintance_line(self) -> str:
        """P3：你们认识的情况（认识多久、聊过多少、他最近点的表情），说话的分寸由模型照这些事实拿；他还没说过话不拼。"""
        al = getattr(self.app, "alignment", None)
        facts = al.acquaintance_text() if al is not None else ""
        return prompts.render("blocks/turn_directives/acquaintance", facts=facts).strip() if facts else ""

    def mark_mention(self, changes: list[dict] | None = None, adds: list[dict] | None = None) -> None:
        """夜间成长后留给下次对话提一句的话（change_mention 读后清）：changes 换了档的旋钮 [{dial, from, to}]，adds 往 SOUL 补的行 [{text}]。
        上次留着没提的并在一起，同一项以这次为准。alignment 经这里写，不直接动这两个键。"""
        db = self.db
        if changes:
            try:
                prev = json.loads(db.kv_get("persona_change_mention") or "")
            except ValueError:
                prev = {}
            db.kv_set("persona_change_mention", json.dumps({**(prev if isinstance(prev, dict) else {}), **{c["dial"]: round(c["to"] - c["from"], 3) for c in changes}}))
        if adds:
            try:
                prev = json.loads(db.kv_get("persona_soul_mention") or "")
            except ValueError:
                prev = []
            db.kv_set("persona_soul_mention", json.dumps((prev if isinstance(prev, list) else []) + [a["text"] for a in adds], ensure_ascii=False))

    def change_mention(self, layout: str) -> str:
        """夜间成长后下一轮用户对话提一句（只用一次）：换了某项性格的档，或往 SOUL 补了行（P-EVO-5）。"""
        if layout not in ("user_chat", "side_chat"):
            return ""
        raw, soul = self.db.kv_get("persona_change_mention"), self.db.kv_get("persona_soul_mention")
        if not raw and not soul:
            return ""
        self.db.kv_set("persona_change_mention", None)
        self.db.kv_set("persona_soul_mention", None)
        from ..base import locale as i18n

        lang = i18n.effective(self.app)
        words = CHANGE_WORDS.get(lang, CHANGE_WORDS["zh"])
        bits: list[str] = []
        for blob, kind in ((raw, "dial"), (soul, "soul")):
            try:
                v = json.loads(blob) if blob else None
            except json.JSONDecodeError:
                continue
            if kind == "dial" and isinstance(v, dict):
                bits += [words[(k, 1 if d > 0 else -1)] for k, d in v.items() if isinstance(d, (int, float)) and d and (k, 1 if d > 0 else -1) in words]
            elif kind == "soul" and isinstance(v, list):
                bits += [("记下了一种说法：" if lang != "en" else "picked up a way of talking: ") + str(x) for x in v if str(x).strip()]
        if not bits:
            return ""
        return prompts.render("blocks/turn_directives/persona_change_mention", change=("; " if lang == "en" else "、").join(bits)).strip()

    def directives(self, sid: str, layout: str) -> list[str]:
        """本轮按条件追加的人设指令（已渲染的文本行）：外部改动通知、签名 emoji 冷却、性格旋钮、认识的情况、成长提一句。"""
        if layout not in USER_FACING:
            return []
        self.check_identity()
        lines = self.changes(sid)
        emoji = self.identity()["emoji"]
        if self.cooldown_active(sid, emoji):
            lines.append(prompts.render("blocks/turn_directives/signature_emoji_cooldown", emoji=emoji).strip())
        if not self.companion_on():  # 关陪伴层：回到普通助理人设（SOUL / IDENTITY 正文照常注入），数据不动
            return lines
        return lines + [x for x in (self.dial_line(), self.acquaintance_line(), self.change_mention(layout)) if x]


def routes(app) -> "list[Route]":

    async def identity_get(p: dict, conn) -> dict:
        """助理身份（IDENTITY.md 解析结果，B:persona）：顶栏名字、名字胶囊、通知标题、头像缺省用。"""
        return app.persona.public_identity()

    return [
        Route("identity.get", identity_get, owner="U25-entry-shell", kind="read"),
    ]


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("persona.check_identity", "U14-session-persona", "recover", "persona.check_identity", after=("workspace.init",))]
