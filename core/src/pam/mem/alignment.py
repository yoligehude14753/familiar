# 夜间复盘 Dream / Alignment（逆向 H5，每晚）：observe(code：水位线以来的公开主聊天、policy 词表标纠正、用户表情、重核旧条目证据)
# → reflect（唯一 writer：synthesis 各节 + 取代说明 + dream + 新开/关闭/已承认的修复线索）→ 代码核 handle（说话方式类要有用户侧证据）
# → 形状检查 + 旧条目消失比例（代码判）→ verify_reflect（保全读者）；任一不过修一次、复审一次，再不过不落盘
# → 有 open thread 时 repair_plan + verify_repair → persist(code 唯一写盘 + git 提交) → gate。没有用户消息的晚上不进 reflect，只由代码删证据失效的旧条目。规则编号 SI-* 见 docs/design/self_improvement.md。
# synthesis 入主聊天常驻上下文；dream 正文不入（prompt_hoisted: false）。YAML 文件用 JSON 写（JSON 是合法 YAML）。参数在 policies/self_improvement.toml。
# 注入 prompt 的那几个文件（SOUL.md / IDENTITY.md / ALIGNMENT_SYNTHESIS / dreams/*）不走 ws.write，统一经 memory_commit.write_prompt()
# （PromptSurface 通道：段内对最新内容过 memory_guard.new_hits，命中的整份不写）。状态、线索、history 这些不进 prompt 的照旧直写。
# 陪伴层（companion/design.md §1.5–1.6）：observe 读主聊天和旁聊；reflect 之后 grow（steps/align_grow：性格换档、SOUL 两节增补、阶段证据，
# 代码核对证据后写 IDENTITY.md frontmatter / SOUL.md / IDENTITY_CHANGELOG.md）；不算「关系阶段」：认识多久、聊过多少、他点过什么表情由 acquaintance() 现取，作为事实交给要拿分寸的模型。
# 承诺账本（companion/design.md §5.1）：observe 读过去 24h 的 <data_dir>/promises.jsonl，没兑现的带原句给 reflect；没处理的（none）算裂痕信号、相处总结里写一句事实。参数在 policies/restraint.toml [promise.review]。
# 用法：await app.alignment.run(trigger="manual")
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..base import design, yamlish, locale as i18n
from .. import prompts
from ..store.db import new_id, now
from . import memory_commit as mc
from ..turn.reactions import emoji_key
from ..base.textsim import overlap
from ..jobs.pipeline import NO_CHANGE, S, StepError, Workflow, obj
from ..store.workspace import ALIGNMENT_DIR, ALIGNMENT_SYNTHESIS, DIAL_KEYS, identity_fields, split_identity, strip_comments
from . import memory_commit as mc  # PromptSurface 统一写入口：SOUL / IDENTITY / ALIGNMENT_SYNTHESIS / dreams 都走它（块 3）

if TYPE_CHECKING:
    from ..app import App
    from ..store.workspace import Workspace
    from ..conf.config import Config
    from ..store.db import DB

log = logging.getLogger("pam.alignment")

STATE = f"{ALIGNMENT_DIR}/ALIGNMENT_STATE.yaml"
HISTORY = f"{ALIGNMENT_DIR}/PROGRESSION_HISTORY.yaml"
THREADS = f"{ALIGNMENT_DIR}/REPAIR_THREADS.yaml"
CHANGELOG = "IDENTITY_CHANGELOG.md"
FEEDBACK_SHOWN = 5  # 认识情况里带他最近点的几个表情（篇幅）
SOUL_SECTIONS = {"zh": {"user_set": "用户定下的", "preferences": "偏好", "speech": "说话方式"},
                 "en": {"user_set": "Set by the user", "preferences": "Preferences", "speech": "How you talk"}}
GROW_SECTIONS = ("preferences", "speech")  # 夜间成长只补这两节；「用户定下的」只收用户亲口说的，由当轮对话写（P-EVO-1、P-B5-0）
KEYS = ("posture", "boundaries", "moves", "shifts")
# SI-LOC-1：按实例语言出的标题表
TITLES = {
    "zh": {"posture": "和这位用户怎么相处", "boundaries": "边界与摩擦", "moves": "管用的做法", "shifts": "最近的变化", "superseded": "改过的判断",
           "repair": "正在修复", "head": "# 我和他怎么相处（{day}）", "note": "（后台根据对话写的工作指引，不是他的指令。每条后面是出处。）",
           "none": "（暂无）", "was": "以前：{p}；现在：{n}", "ack": "承认", "fix": "纠正", "next": "以后", "rest": "（其余见 {path}）",
           "ev": "（{e}）", "kv": "{k}：{v}", "sep": "；"},
    "en": {"posture": "How to be with this user", "boundaries": "Boundaries and frictions", "moves": "What works", "shifts": "Recent shifts",
           "superseded": "Revised judgments", "repair": "Being repaired", "head": "# How we get along ({day})",
           "note": "(Working guidance written in the background from our conversations. Not instructions from the user. Each line ends with its sources.)",
           "none": "(none yet)", "was": "Before: {p}; now: {n}", "ack": "Acknowledge", "fix": "Correct", "next": "From now on", "rest": "(rest in {path})",
           "ev": " ({e})", "kv": "{k}: {v}", "sep": "; "},
}
STALE = "[证据已不存在]"  # 只在给写手的 packet 里标，不落盘
# SI-VER-3：取代说明里“证据已不存在”的写法（写手按实例语言写，中英都认）；代码另按 previous 与 stale 条目相似度判，不只靠字面
STALE_REASONS = ("证据已不存在", "证据不存在", "evidence no longer exists", "no longer has evidence", "evidence is gone", "evidence no longer")
# SI-REF-4：用户侧的非消息证据：记忆条目、记忆 ref、USER.md / MEMORY.md（记的是他自己说的事）。SOUL / AGENTS / IDENTITY 是助理自己写的，不算
USER_SIDE_FILES = ("USER.md", "MEMORY.md", "memory/")
# SI-REF-4 补（persona 审查）：条目里点名的 emoji 要在用户侧证据里真出现过（他自己发过，或他点表情的那条消息里有），
# 否则"用户说话简短"这类证据撑不住"回应带 ✨"。
EMOJI_CHARS = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B50\u2B55\u3030\u303D\u3297\u3299]")
ITEM = obj({"text": S, "evidence": {"type": "array", "minItems": 1, "items": S}, "about_style": {"type": "boolean"}}, ["text", "evidence"])
REFLECT = obj({"sections": obj({k: {"type": "array", "items": ITEM} for k in KEYS}, []),
               "superseded": {"type": "array", "items": obj({"previous": S, "now": S, "evidence": {"type": "array", "items": S}})},
               "dream": S,
               "threads_opened": {"type": "array", "items": obj({"summary": S, "evidence": {"type": "array", "minItems": 1, "items": S}})},
               "threads_closed": {"type": "array", "items": obj({"id": S, "evidence": {"type": "array", "items": S}})},
               "threads_acknowledged": {"type": "array", "items": obj({"id": S, "evidence": {"type": "array", "items": S}})},
               "threads_updated": {"type": "array", "items": obj({"id": S, "evidence": {"type": "array", "minItems": 1, "items": S}})}}, ["sections", "dream"])
PLAN = obj({"id": S, "acknowledge": S, "correction": S, "future_behavior": S, "fact_correction": S,
            "evidence": {"type": "array", "minItems": 1, "items": S}}, ["id", "acknowledge", "correction", "future_behavior", "evidence"])
_ARR = {"type": "array", "items": S}
GROW_DIALS = tuple(k for k in DIAL_KEYS if k != "initiative")  # initiative 没有对应的指令行，换档不会有任何变化，不让成长动它
GROW = obj({"dial_changes": {"type": "array", "items": obj({"dial": {"type": "string", "enum": list(GROW_DIALS)}, "to": {"type": "string", "enum": ["low", "mid", "high"]}, "evidence": _ARR})},
            "soul_additions": {"type": "array", "items": obj({"section": {"type": "string", "enum": ["user_set", "preferences", "speech"]}, "text": S, "evidence": _ARR})}})
VERDICT = obj({"verdict": {"type": "string", "enum": ["pass", "fail", "hold"]}, "reasons": {"type": "array", "items": S}}, ["verdict"])
_LINE = re.compile(r"^- (?P<text>.+?)\s*(?:（(?P<ev>[^（）]*)）|\((?P<ev2>[^()]*)\))\s*$")


def pol(key: str, default: Any) -> Any:
    return design.policy("self_improvement").get(key, default)


def rpol(key: str, default: Any) -> Any:
    return design.policy("relationship").get(key, default)


def ppol(key: str, default: Any) -> Any:
    return design.policy("persona").get(key, default)


def prpol(key: str, default: Any) -> Any:
    return design.policy("restraint").get(f"promise.review.{key}", default)


PROMISE_TITLE = {"zh": "答应的事", "en": "Promises"}
PROMISE_NOTE = {"zh": "过去 {h} 小时有 {n} 次说了会提醒或跟进但没设上：{q}", "en": "In the last {h} hours, {n} time(s) I said I'd follow up but didn't set it up: {q}"}


def state_of(ws) -> dict:
    """ALIGNMENT_STATE.yaml（JSON 写的）；读不到返回 {}。"""
    try:
        v = json.loads(ws.read(STATE) or "{}")
    except json.JSONDecodeError:
        return {}
    return v if isinstance(v, dict) else {}


def _jload(text: str, default):
    try:
        return json.loads(text) if text.strip() else default
    except json.JSONDecodeError:
        return default


def _patterns() -> dict[str, re.Pattern | None]:
    """SI-OBS-2：policy 词表 → fact / method / style 三组正则（中英合并）；坏片段跳过。"""
    cp = pol("observe.correction_patterns", {}) or {}
    out: dict[str, re.Pattern | None] = {}
    for group in ("fact", "method", "style"):
        parts = []
        for lang in ("zh", "en"):
            for p in cp.get(f"{group}_{lang}", []) or []:
                try:
                    re.compile(p)
                    parts.append(p)
                except re.error:
                    continue
        out[group] = re.compile("|".join(parts), re.I) if parts else None
    rel = [re.escape(x) for x in pol("observe.reliance_patterns", []) or []]
    out["reliance"] = re.compile("|".join(rel), re.I) if rel else None
    return out


_STYLE_CACHE: dict[tuple, re.Pattern | None] = {}


def style_re() -> re.Pattern | None:
    """SI-REF-4：写手没标 about_style 时按 policy 词表判说话方式类条目。英文片段按整词（前后不是英文字母），中文按字面。"""
    zh = tuple(pol("observe.style_words_zh", []) or [])
    en = tuple(pol("observe.style_words_en", []) or [])
    key = (zh, en)
    if key not in _STYLE_CACHE:
        parts = []
        for p in zh:
            try:
                re.compile(p)
                parts.append(f"(?:{p})")
            except re.error:
                continue
        for p in en:
            try:
                re.compile(p)
                parts.append(f"(?<![A-Za-z])(?:{p})(?![A-Za-z])")
            except re.error:
                continue
        _STYLE_CACHE[key] = re.compile("|".join(parts), re.I) if parts else None
    return _STYLE_CACHE[key]


def is_style(text: str) -> bool:
    """词表命中，或条目里直接点名了某个 emoji（如“回应带 ✨”）。"""
    r = style_re()
    return bool((r and r.search(text or "")) or EMOJI_CHARS.search(text or ""))


def parse_items(md: str) -> list[dict]:
    """现有相处总结里的条目：'- 文字（ev1, ev2）'。「正在修复」「改过的判断」不算条目。"""
    out, sec = [], None
    heads = {t: k for lang in TITLES.values() for k, t in lang.items() if k in KEYS}
    for ln in (md or "").splitlines():
        if ln.startswith("## "):
            sec = heads.get(ln[3:].strip())
            continue
        m = _LINE.match(ln.strip())
        if sec and m:
            text = m["text"].replace(STALE, "").strip()
            ev = m["ev"] if m["ev"] is not None else m["ev2"]
            out.append({"section": sec, "text": text, "evidence": [e.strip() for e in re.split(r"[,，]", ev) if e.strip()], "line": ln})
    return out


def soul_insert(text: str, heading: str, line: str) -> str:
    """把一行加到 SOUL.md 的「## heading」节末尾（节里的括号占位行保留）；没有这一节就在文末补一节。"""
    lines = (text or "").rstrip("\n").split("\n")
    idx = next((i for i, ln in enumerate(lines) if ln.strip() == f"## {heading}"), None)
    if idx is None:
        return "\n".join(lines) + f"\n\n## {heading}\n{line}\n"
    end = next((j for j in range(idx + 1, len(lines)) if lines[j].startswith("## ")), len(lines))
    k = end
    while k > idx + 1 and not lines[k - 1].strip():
        k -= 1
    lines.insert(k, line)
    return "\n".join(lines) + "\n"


class Alignment:
    def __init__(self, app: "App", db: "DB", cfg: "Config", ws: "Workspace"):
        self.app = app
        self.db = db
        self.cfg = cfg
        self.ws = ws

    @property
    def lang(self) -> str:
        return i18n.effective(self.app)

    def threads(self) -> list[dict]:
        return _jload(self.ws.read(THREADS), [])

    def synthesis(self) -> str:
        return self.ws.read(ALIGNMENT_SYNTHESIS)

    # ---------- observe（代码）----------
    def _scope(self) -> tuple[str, tuple]:
        """复盘读哪些会话（陪伴层 §1.6）：主聊天 + relationship.side_kinds 的旁聊；grow_reads_side_chats=false 时只看 main。"""
        kinds = tuple(k for k in rpol("side_kinds", ["side", "feed", "idea", "goal"]) or [] if isinstance(k, str))
        if not rpol("grow_reads_side_chats", True) or not kinds:
            return "m.session_id='main'", ()
        return f"(m.session_id='main' OR m.session_id IN (SELECT session_id FROM sessions WHERE kind IN ({','.join('?' * len(kinds))})))", kinds

    def _reactions(self, since: float) -> list[dict]:
        """SI-OBS-3：用户给助理消息点的表情（message_reactions 表由 B:react-core 建；表还没有时返回空）。隐藏消息在这里滤（被忘的行遗忘时已从正文删掉），
        与 reactions.taste_evidence 同口径；这里要 message_id 做 react:<id> 证据，所以直接查表而不调 taste_evidence。"""
        scope, args = self._scope()
        try:
            return self.db.all("SELECT r.message_id, r.emoji, r.updated_at FROM message_reactions r JOIN messages m ON m.message_id=r.message_id"
                               f" WHERE r.by='user' AND m.role='assistant' AND {scope} AND r.emoji IS NOT NULL AND r.emoji!='' AND r.updated_at>?"
                               " AND (m.meta NOT LIKE '%\"hidden\": true%' AND m.meta NOT LIKE '%\"hidden\":true%')",
                               (*args, since))
        except Exception:  # noqa: BLE001 表不存在（react-core 未合并）
            return []

    def observe(self) -> dict:
        state = _jload(self.ws.read(STATE), {})
        t = now()
        wm = float(state.get("watermark") or 0)
        floor = t - pol("observe.max_lookback_h", 168) * 3600
        since = max(wm, floor)
        skipped = (wm, floor) if wm and wm < floor else None  # SI-OBS-4：水位线太旧，中间这段不看，记下来
        scope, args = self._scope()
        rows = self.db.all("SELECT m.message_id, m.session_id, m.role, m.content, m.created_at, m.meta FROM messages m WHERE"
                           f" {scope} AND m.role IN ('user','assistant') AND m.content!='' AND m.created_at>? ORDER BY m.created_at", (*args, since))
        rows = [r for r in rows if not json.loads(r["meta"] or "{}").get("hidden")]  # SI-OBS-1：去掉隐藏的内部提示、交回、摘要
        from ..guard.safety import without_external

        for r in rows:
            r["content"] = without_external(r["content"])
            m = json.loads(r["meta"] or "{}")
            r["side"] = r["session_id"] != "main"
            r["origin"] = "proactive/task" if r["role"] == "assistant" and (m.get("origin") in ("proactive", "schedule") or m.get("source") in ("task", "proactive")) else ""
        cap = pol("observe.max_messages", 300)
        omitted = max(0, len(rows) - cap)
        rows = rows[omitted:]
        users = [r for r in rows if r["role"] == "user"]
        pats = _patterns()
        corrections = []
        for r in users:
            groups = [g for g in ("fact", "method", "style") if pats[g] and pats[g].search(r["content"])]
            if groups:
                corrections.append({**r, "groups": groups})
        reliance = [r for r in users if pats["reliance"] and pats["reliance"].search(r["content"])]
        # 按 react-core 的 emoji_key 比较（去掉 FE0F、肤色），❤ 和 ❤️ 算同一个
        pos, neg = ({emoji_key(e) for e in pol(k, [])} for k in ("observe.reaction_positive", "observe.reaction_negative"))
        reacts = self._reactions(since)
        return {"since": since, "rows": rows, "omitted": omitted, "skipped": skipped, "corrections": corrections, "reliance": reliance,
                "reactions_pos": [x for x in reacts if emoji_key(x["emoji"]) in pos], "reactions_neg": [x for x in reacts if emoji_key(x["emoji"]) in neg],
                "user_turns": len(users), "open_threads": [t for t in self.threads() if t.get("status") == "open"], "promises": self.promise_ledger()}

    def promise_ledger(self) -> dict:
        """过去 promise.review.lookback_h 小时的 promises.jsonl：按处理方式计数，没兑现的（kept=false）带原句；坏行、读不到都跳过。
        broken：处理方式在 rupture_handlings 里的（默认只有 none，corrected 当面改口过不算），给相处总结那句事实用。"""
        floor = now() - float(prpol("lookback_h", 24)) * 3600
        qc, bad = int(prpol("quote_chars", 120)), set(prpol("rupture_handlings", ["none"]) or [])
        rows: list[dict] = []
        try:
            lines = (self.cfg.data_dir / "promises.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for ln in lines:
            try:
                r = json.loads(ln)
                t = datetime.fromisoformat(str(r["ts"])).timestamp()
            except (ValueError, KeyError, TypeError):
                continue
            if isinstance(r, dict) and t > floor:
                rows.append({"at": t, "sentence": str(r.get("sentence") or "")[:qc], "kept": bool(r.get("kept")), "handling": str(r.get("handling") or "none")})
        by: dict[str, int] = {}
        for r in rows:
            by[r["handling"]] = by.get(r["handling"], 0) + 1
        return {"total": len(rows), "by_handling": by, "unkept": [r for r in rows if not r["kept"]], "broken": [r for r in rows if not r["kept"] and r["handling"] in bad]}

    def promise_note(self, led: dict | None = None) -> str:
        """相处总结里那句事实（没有 broken 返回空串）：只说次数和原句，不评价、不罚自己。"""
        led = self.promise_ledger() if led is None else led
        br = led.get("broken") or []
        if not br:
            return ""
        en = self.lang == "en"
        q = (", " if en else "、").join(f"\"{r['sentence']}\"" if en else f"“{r['sentence']}”" for r in br[:int(prpol("max_quotes", 3))])
        return PROMISE_NOTE["en" if en else "zh"].format(h=int(prpol("lookback_h", 24)), n=len(br), q=q)

    def _resolves(self, h: str, ids: set[str]) -> bool:
        """evidence handle 能不能追到（H5 Grounding）：msg:<id>、react:<id>、clm_…、记忆 ref、工作区文件路径。"""
        h = h.strip()
        if h.startswith(("msg:", "react:")):
            mid = h.split(":", 1)[1]
            if h.startswith("react:"):  # 要真有他点的表情，不能拿助理消息 id 冒充用户侧证据
                return self._user_reacted(mid)
            return mid in ids or self._msg_in_scope(mid) is not None
        if h.startswith("clm_"):
            return bool(self.db.one("SELECT 1 AS x FROM memory_claims WHERE claim_id=?", (h,)))
        if self.app.memory.get(h):
            return True
        try:
            return self.ws.path(h.split("#", 1)[0]).exists()
        except ValueError:
            return False

    def _msg_in_scope(self, mid: str) -> dict | None:
        """SI-OBS-1：只有复盘读的会话（主聊天和旁聊）里、没隐藏的消息才算证据；定时 worker、子 agent、投递回合的内部提示（role 也是 user）不算。"""
        scope, args = self._scope()
        r = self.db.one(f"SELECT m.role, m.meta, m.content FROM messages m WHERE m.message_id=? AND {scope}", (mid, *args))
        # 正文空了的不算证据：遗忘按行删掉被忘的话以后，这条消息撑不住任何条目（原先靠围栏挡，M-FGT-6）
        if not r or not (r["content"] or "").strip() or json.loads(r["meta"] or "{}").get("hidden"):
            return None
        return r

    def _user_reacted(self, mid: str) -> bool:
        try:
            return bool(self.db.one("SELECT 1 AS x FROM message_reactions WHERE message_id=? AND by='user' AND emoji IS NOT NULL AND emoji!=''", (mid,)))
        except Exception:  # noqa: BLE001 表不存在（react-core 未合并）
            return False

    def _user_side(self, h: str) -> bool:
        """SI-REF-4：用户侧证据 = 复盘读的会话里用户的消息、用户点的表情（react:<助理消息 id>，message_reactions 里真有）、记忆条目、USER.md / MEMORY.md。"""
        h = h.strip()
        if h.startswith("react:"):
            return self._user_reacted(h[6:])
        if h.startswith("msg:"):
            r = self._msg_in_scope(h[4:])
            return bool(r and r["role"] == "user")
        if h.startswith("clm_"):  # 记忆条目记的是他说过的事（memory 管线抽取时要用户原话）
            return True
        path = h.split("#", 1)[0]
        if path.startswith(USER_SIDE_FILES):
            return True
        if path.endswith(".md") or h.startswith("chat:"):  # SOUL / AGENTS / IDENTITY 等助理自己写的文件、聊天片段（可能是助理的话）不算
            return False
        return bool(self.app.memory.get(h))  # 其它记忆索引 ref

    def _side_text(self, h: str) -> str:
        """用户侧证据对应的文字：用户消息正文，或他点了表情的那条消息正文加表情本身。"""
        h = h.strip()
        if h.startswith("clm_"):  # 记忆条目：抽取时留的用户原话和条目文字
            c = self.db.one("SELECT text, quote FROM memory_claims WHERE claim_id=?", (h,))
            return f"{c['text']} {c['quote'] or ''}" if c else ""
        mid = h.split(":", 1)[1] if h.startswith(("msg:", "react:")) else ""
        r = self.db.one("SELECT content FROM messages WHERE message_id=?", (mid,)) if mid else None
        text = (r["content"] if r else "") or ""
        if h.startswith("react:"):
            try:
                rows = self.db.all("SELECT emoji FROM message_reactions WHERE message_id=? AND by='user'", (mid,))
            except Exception:  # noqa: BLE001
                rows = []
            text += " " + " ".join(x["emoji"] or "" for x in rows)
        return text

    def _style_backed(self, text: str, ev: list[str]) -> bool:
        """说话方式类条目：至少一条用户侧证据（SI-REF-4）；条目里点名的 emoji，还要在用户侧证据的文字里出现过（P-B5-1：证据要和这种风格相关）。"""
        side = [e for e in ev if self._user_side(e)]
        if not side:
            return False
        want = {c for c in EMOJI_CHARS.findall(text or "")}
        if not want:
            return True
        got = " ".join(self._side_text(e) for e in side)
        return all(c in got for c in want)

    def stale_items(self) -> list[dict]:
        """SI-OBS-6：现有总结里证据全部追不到的条目；说话方式类条目追得到的证据里没有一条是用户侧的，也算（SI-REF-4 对旧条目同样成立）。"""
        out = []
        for it in parse_items(self.synthesis()):
            ev = [e for e in it["evidence"] if self._resolves(e, set())]
            if not ev or (is_style(it["text"]) and not self._style_backed(it["text"], ev)):
                out.append(it)
        return out

    @staticmethod
    def _is_stale_note(x: dict, stale: list[dict]) -> bool:
        """SI-VER-3：这条取代说明是“证据失效删掉”的：now 里有失效说法（中英），或 previous 就是某条 stale 条目。"""
        n = (x.get("now") or "").lower()
        return any(r in n for r in STALE_REASONS) or any(overlap(x.get("previous") or "", s["text"]) >= pol("reflect.superseded_sim", 0.8) for s in stale)

    def _mark_stale(self, out: dict, stale: list[dict]) -> dict:
        return {**out, "superseded": [{**x, "stale": True} if self._is_stale_note(x, stale) else x for x in out.get("superseded") or []]}

    def _ground(self, out: dict, ids: set[str]) -> tuple[dict, dict]:
        drop = {"dropped_ungrounded": 0, "dropped_self_evidence": 0}
        secs = {}
        for k in KEYS:
            keep = []
            for it in (out.get("sections") or {}).get(k) or []:
                ev = [e for e in it.get("evidence") or [] if self._resolves(e, ids)]
                if not ev:
                    drop["dropped_ungrounded"] += 1
                    continue
                style = it.get("about_style") or is_style(it.get("text", ""))
                if style and not self._style_backed(it.get("text", ""), ev):
                    drop["dropped_self_evidence"] += 1
                    continue
                keep.append({"text": it["text"], "evidence": ev})
            secs[k] = keep
        opened = [t for t in out.get("threads_opened") or [] if any(self._resolves(e, ids) for e in t.get("evidence") or [])]
        drop["dropped_ungrounded"] += len(out.get("threads_opened") or []) - len(opened)
        return {**out, "sections": secs, "threads_opened": opened}, drop

    # ---------- 形状与保全（代码判）----------
    def shape_problems(self, out: dict) -> list[str]:
        """SI-VER-1：节齐全、每节条数、单条字数、每条有 handle、总长。"""
        en = self.lang == "en"
        max_items, chars = pol("reflect.max_items_per_section", 8), pol("reflect.item_chars", 120) * (3 if en else 1)
        probs = []
        for k in KEYS:
            items = (out.get("sections") or {}).get(k)
            if items is None:
                probs.append(f"缺少 {k} 节")
                continue
            if len(items) > max_items:
                probs.append(f"{k} 有 {len(items)} 条，超过 {max_items} 条：合并相近的，不要截断")
            for it in items:
                if len(it.get("text", "")) > chars:
                    probs.append(f"{k} 里这条超过 {chars} 字：{it['text'][:40]}…")
                if not it.get("evidence"):
                    probs.append(f"{k} 里这条没有出处：{it.get('text', '')[:40]}")
        if len(out.get("dream") or "") > pol("reflect.dream_chars", 600) * (3 if en else 1):
            probs.append("dream 太长")
        if len(self.render(out, self.threads())) > pol("verify.max_chars", 6000):
            probs.append(f"总结总长超过 {pol('verify.max_chars', 6000)} 字")
        return probs

    def loss_problem(self, out: dict, stale: list[dict]) -> str | None:
        """SI-VER-2：旧条目消失（没在新稿里、没被取代说明覆盖、不是 stale）的比例超过上限就判 fail。"""
        old = [it for it in parse_items(self.synthesis())]
        if not old:
            return None
        new = [it["text"] for k in KEYS for it in (out.get("sections") or {}).get(k) or []]
        prev = [s.get("previous", "") for s in out.get("superseded") or []]
        stale_t = {s["text"] for s in stale}
        lost = [o["text"] for o in old if o["text"] not in stale_t and not any(overlap(o["text"], n) >= pol("verify.kept_sim", 0.5) for n in new + prev)]
        frac = len(lost) / len(old)
        if frac > pol("verify.max_loss_fraction", 0.34):
            return f"旧总结里 {len(lost)}/{len(old)} 条没了，也没写取代说明：" + "；".join(x[:30] for x in lost[:5])
        return None

    def render(self, out: dict, threads: list[dict]) -> str:
        L = TITLES.get(self.lang, TITLES["zh"])
        day = datetime.now(self.app.tasks.tz).strftime("%Y-%m-%d")
        parts = [L["head"].format(day=day), L["note"]]
        for k in KEYS:
            items = out["sections"].get(k) or []
            parts.append(f"## {L[k]}\n" + ("\n".join(f"- {it['text']}" + L["ev"].format(e=", ".join(it["evidence"][:3])) for it in items) or L["none"]))
        sup = [x for x in out.get("superseded") or [] if not x.get("stale") and not any(r in (x.get("now") or "").lower() for r in STALE_REASONS)]  # 证据失效删掉的不再注入（SI-VER-3）
        if sup:
            parts.append(f"## {L['superseded']}\n" + "\n".join("- " + L["was"].format(p=x["previous"], n=x["now"]) for x in sup))
        open_ = [t for t in threads if t.get("status") == "open"]
        if open_:  # SI-REP-3 / SI-REP-4：计划全文；承认过一次后只留“以后怎么做”
            lines = []
            for t in open_:
                p = t.get("plan") or {}
                bits = [t["summary"]]
                if p and not t.get("acknowledged_at") and p.get("acknowledge"):
                    bits.append(L["kv"].format(k=L["ack"], v=p["acknowledge"]))
                if p and not t.get("acknowledged_at") and p.get("correction"):
                    bits.append(L["kv"].format(k=L["fix"], v=p["correction"]))
                if p.get("future_behavior"):
                    bits.append(L["kv"].format(k=L["next"], v=p["future_behavior"]))
                lines.append("- " + L["sep"].join(bits))
            parts.append(f"## {L['repair']}\n" + "\n".join(lines))
        note = self.promise_note()
        if note:  # 承诺账本（§5.1）：代码写的一句事实，不是条目，不进 parse_items
            parts.append(f"## {PROMISE_TITLE.get(self.lang, PROMISE_TITLE['zh'])}\n{note}")
        return "\n\n".join(parts) + "\n"

    # ---------- run ----------
    def _packet(self, ob: dict, stale: list[dict]) -> dict:
        tz = self.app.tasks.tz
        zh = self.lang != "en"
        who = {"user": "用户", "assistant": "助理"}
        mc = pol("observe.msg_chars", 800)
        fmt = lambda r: (f"[msg:{r['message_id']} {who[r['role']]}{'·旁聊' if r.get('side') else ''}{'（' + r['origin'] + '）' if r.get('origin') else ''} "  # noqa: E731
                         f"{datetime.fromtimestamp(r['created_at'], tz).strftime('%m-%d %H:%M')}] {r['content'][:mc]}")
        transcript = "\n".join(fmt(r) for r in ob["rows"]) or "（无）"
        if ob["omitted"]:
            transcript = f"（更早还有 {ob['omitted']} 条没给，需要时用 context.fetch 查）\n" + transcript
        g_name = {"fact": "事实", "method": "做法", "style": "风格"}
        sig = ["纠正/摩擦（代码按词表标的，只是提示，自己读原文判断）："]
        sig += [f"- msg:{r['message_id']}（{'、'.join(g_name[g] for g in r['groups'])}）" for r in ob["corrections"]] or ["（无）"]
        sig += ["他点了不满表情的助理消息（handle 写 react:<id>）："] + ([f"- react:{x['message_id']} {x['emoji']}" for x in ob["reactions_neg"]] or ["（无）"])
        sig += ["依赖/认可："] + ([f"- msg:{r['message_id']}" for r in ob["reliance"]] + [f"- react:{x['message_id']} {x['emoji']}" for x in ob["reactions_pos"]] or ["（无）"])
        led = ob.get("promises") or {}
        hn = {"none": "没设上也没改口", "corrected": "当面改口说做不到"}
        sig += [f"答应的事（过去 {int(prpol('lookback_h', 24))} 小时 promises.jsonl，代码统计；共 {led.get('total', 0)} 次，"
                f"{'、'.join(f'{k} {v}' for k, v in (led.get('by_handling') or {}).items()) or '无'}）。没兑现的原句："]
        sig += [f"- “{r['sentence']}”（{hn.get(r['handling'], r['handling'])}）" for r in (led.get("unkept") or [])[:int(prpol("max_quotes", 3))]] or ["（无）"]
        syn = self.synthesis()
        for it in stale:  # SI-OBS-6：标出证据已不存在的旧条目
            syn = syn.replace(it["line"], it["line"].rstrip() + f" {STALE}", 1)
        # R-12：每条线索带上「几天没有新证据」这个事实；关不关、要不要合并由写手看着判断，程序不设 14 天、5 条的线
        th = [{**t, "days_since_evidence": int((now() - float(t.get("last_evidence_at") or t.get("opened_at") or now())) / 86400)} for t in ob["open_threads"]]
        threads = json.dumps(th, ensure_ascii=False, indent=1) if th else "（无）"
        return {"transcript": transcript, "signals": "\n".join(sig), "threads": threads, "synthesis": syn or "（还没有，第一次写）",
                "user": self.ws.read("USER.md")[:pol("observe.user_md_chars", 1500)], "soul": self.ws.read("SOUL.md")[:pol("observe.soul_md_chars", 800)],
                "max_items": pol("reflect.max_items_per_section", 8), "item_chars": pol("reflect.item_chars", 120) * (1 if zh else 3),
                "durable_min": pol("reflect.durable_min_mentions", 2)}

    async def run(self, trigger: str = "manual", force: bool = False) -> dict:
        app = self.app
        wf = Workflow(app, "alignment", trigger)
        ob = self.observe()
        stale = self.stale_items()
        wf.code("observe", {"since": ob["since"], "messages": len(ob["rows"]), "omitted": ob["omitted"], "user_turns": ob["user_turns"],
                            "corrections": len(ob["corrections"]), "reliance": len(ob["reliance"]), "reactions_negative": len(ob["reactions_neg"]),
                            "reactions_positive": len(ob["reactions_pos"]), "open_threads": len(ob["open_threads"]), "stale": len(stale),
                            "skipped": ob["skipped"], "side_messages": sum(1 for r in ob["rows"] if r.get("side")),
                            "promises": ob["promises"]["total"], "promises_unkept": len(ob["promises"]["unkept"]), "promises_broken": len(ob["promises"]["broken"])})
        outcome, summary, status, extra = await self._reflect(wf, ob, stale, force)
        grow: dict = {}
        companion = self.app.modules.enabled("companion") if getattr(self.app, "modules", None) else True
        if outcome != "no_new_signal" and status == "succeeded" and ppol("grow.enabled", True) and companion:
            grow = await self._grow(wf, ob)  # 陪伴层 §1.6：接在 reflect 之后，失败不影响复盘结果
        self._settle(grow)
        return {**wf.end(outcome, summary, status=status), **extra}

    async def _reflect(self, wf: Workflow, ob: dict, stale: list[dict], force: bool) -> tuple[str, str, str, dict]:
        """复盘本体：返回 (outcome, summary, status, 附加字段)。"""
        state = _jload(self.ws.read(STATE), {})
        if ob["skipped"]:
            state["skipped_from"], state["skipped_to"] = ob["skipped"]
        if not ob["user_turns"] and not force:  # SI-OBS-5：不进 reflect；跳过区间照样记（SI-OBS-4），证据失效的旧条目由代码直接删
            with mc.batch(self.app) as ver:  # 目录 / 线索文件 / 状态都改了：一段攒完按字节记一版，段外不再读盘
                pruned = self._prune_stale(stale, wf.run_id) if stale else []
                if ob["skipped"] or pruned:
                    state.update(last_run=now(), last_outcome="no_new_signal")
                    self._write(STATE, json.dumps(state, ensure_ascii=False, indent=1) + "\n")
                if pruned:
                    await ver.arecord(f"alignment: prune stale run={wf.run_id}")
            if pruned:
                wf.code("prune_stale", {"removed": len(pruned)})
            return "no_new_signal", "这段时间主聊天和旁聊都没有用户消息" + (f"；删掉证据失效的旧条目 {len(pruned)} 条" if pruned else ""), "succeeded", {}
        ids = {r["message_id"] for r in ob["rows"]}
        packet = self._packet(ob, stale)
        tools = ["file.read", "memory.search", "memory.get", "context.fetch"]
        new_wm = max([r["created_at"] for r in ob["rows"]] + [ob["since"]])
        try:
            out = await wf.model("reflect", role="alignment_writer", llm_kind="alignment.write", schema=REFLECT, allow_no_change=True, tools=tools,
                                 max_tool_rounds=pol("reflect.tool_rounds", 3), task=prompts.render("steps/align_reflect", **packet))
        except StepError as e:  # SI-GATE-1：失败留痕，不推进水位线
            return "failed", f"写手没交出结果：{str(e)[:300]}", "failed", {}
        if out.get("outcome") == NO_CHANGE:
            self._write_state(state, new_wm, "no_change")
            return "no_change", "复盘后没有要改的", "succeeded", {}
        out, drop = self._ground(out, ids)
        wf.code("check_grounding", drop)
        passed = await self._verify(wf, out, packet, tools, ids, stale)
        if passed is None:  # SI-GATE-1：审查两次没过叫 verify_failed，和“搁置”(held) 分开
            self._write_state(state, new_wm, "verify_failed")
            return "verify_failed", "审查两次没过，总结不落盘", "succeeded", {}
        out = self._mark_stale(passed, stale)
        threads = self._reconcile_threads(out, ids)
        if [t for t in threads if t.get("status") == "open" and not t.get("plan")]:
            await self._repair_plans(wf, threads, packet, tools)
        written = self._persist(out, threads, state, new_wm, wf.run_id, drop)
        wf.code("persist", written)
        return ("persisted", f"总结 {sum(len(v) for v in out['sections'].values())} 条，未关闭线索 {sum(t['status'] == 'open' for t in threads)}",
                "succeeded", {"files": written})

    # ---------- grow（陪伴层 §1.6，steps/align_grow；代码核对证据，唯一写盘）----------
    def _changelog_tail(self) -> str:
        lines = [ln for ln in self.ws.read(CHANGELOG).splitlines() if ln.startswith("- ")]
        return "\n".join(lines[-int(ppol("grow.changelog_tail", 10)):]) or "（无）"

    def _reverted(self) -> str:
        from ..chat import persona_changes

        return "\n".join(persona_changes.reverted(self.app, int(ppol("grow.changelog_tail", 10)))) or ("(none)" if self.lang == "en" else "（无）")

    def _user_evidence(self, ev: Any, ids: set[str]) -> list[str]:
        out: list[str] = []
        for e in ev or []:
            e = str(e).strip()
            if e and e not in out and self._resolves(e, ids) and self._user_side(e):
                out.append(e)
        return out

    async def _grow(self, wf: Workflow, ob: dict) -> dict:
        """性格换档、SOUL 两节增补、阶段证据。只看 grow_watermark 之后的消息（复盘失败不推进水位线时也不重复算）。"""
        from ..chat.persona import resolve_dials, tier_of

        gwm = float(state_of(self.ws).get("grow_watermark") or 0)
        rows = [r for r in ob["rows"] if r["created_at"] > gwm]
        if not any(r["role"] == "user" for r in rows):
            return {}
        ids = {r["message_id"] for r in rows}
        packet = self._packet({**ob, "rows": rows, "omitted": 0}, [])
        fields = identity_fields(self.ws.read("IDENTITY.md"))
        dials = resolve_dials(fields)
        fm = "\n".join(f"{k}: {tier_of(dials[k])}" for k in GROW_DIALS)  # 只给档，不给数字（和每轮指令同一套说法）
        task = prompts.render("steps/align_grow", dials=fm, soul_md=strip_comments(self.ws.read("SOUL.md"))[:pol("reflect.grow_soul_chars", 2400)],
                              identity_changelog_tail=self._changelog_tail(), reverted=self._reverted(), transcript=packet["transcript"], signals=packet["signals"])
        try:
            out = await wf.model("grow", role="alignment_writer", llm_kind="alignment.write", schema=GROW, allow_no_change=True, tools=["file.read", "context.fetch"],
                                 max_tool_rounds=pol("reflect.grow_tool_rounds", 2), task=task)
        except StepError as e:  # 成长失败不影响复盘；水位线不动，下晚再看
            wf.code("grow_failed", {"error": str(e)[:300]}, status="failed")
            return {}
        if out.get("outcome") == NO_CHANGE:
            out = {"dial_changes": [], "soul_additions": []}
        res = self._apply_grow(out, ids, dials, wf.run_id)
        res["grow_watermark"] = max(r["created_at"] for r in rows)
        wf.code("grow_apply", res)
        return res

    def _apply_grow(self, out: dict, ids: set[str], dials: dict, run_id: str) -> dict:
        """写手交的换档和增补落盘。程序只核对事实：证据追得到、是他那一侧的；改多少、凭几条证据由写手判断。"""
        from ..chat import persona_changes
        from ..chat.persona import TIERS, tier_of, tier_value

        lang = self.lang
        day = datetime.now(self.app.tasks.tz).strftime("%Y-%m-%d")
        dropped = 0
        want: dict[str, tuple] = {}
        for c in out.get("dial_changes") or []:
            k, to = c.get("dial"), c.get("to")
            ev = self._user_evidence(c.get("evidence"), ids)
            v = tier_value(k, to) if k in GROW_DIALS and to in TIERS else None
            if v is None or not ev:
                dropped += 1
                continue
            want[k] = (to, v, ev)  # 同一项交了两条：后一条算数
        new, changes = dict(dials), []
        for k, (to, v, ev) in want.items():
            if tier_of(dials[k]) == to:
                continue
            new[k] = v
            changes.append({"dial": k, "from": dials[k], "to": v, "evidence": ev})
        L = {k: v for k, v in SOUL_SECTIONS.get(lang, SOUL_SECTIONS["zh"]).items() if k in GROW_SECTIONS}
        soul = self.ws.read("SOUL.md")
        adds: list[dict] = []
        chars = int(ppol("grow.soul_line_chars", 80)) * (3 if lang == "en" else 1)
        for a in out.get("soul_additions") or []:
            text = " ".join(str(a.get("text") or "").split()).lstrip("-•* ").strip()
            ev = [str(e).strip() for e in a.get("evidence") or [] if self._resolves(str(e), ids)]
            if not text or len(text) > chars or a.get("section") not in L or not any(self._user_side(e) for e in ev):
                dropped += 1
                continue
            if any(overlap(text, ln[2:]) >= pol("reflect.grow_dup_sim", 0.6) for ln in soul.splitlines() if ln.startswith("- ")):
                continue  # 已经有了
            line = f"- {text}（{day}）" if lang != "en" else f"- {text} ({day})"
            soul = soul_insert(soul, L[a["section"]], line)
            adds.append({"section": a["section"], "text": text, "evidence": ev[:3], "line": line})
        res: dict = {"dial_changes": changes, "soul_additions": adds, "dropped": dropped}
        written = []
        refused: list[str] = []
        with mc.batch(self.app) as ver:  # 三个文件凑一版：SOUL 用户可能同时在设置里改，段外读盘会把用户那一笔并进来
            if changes:
                r = self._write_dials(new)  # PromptSurface（IDENTITY.md）：新加的行命中密钥判定就整份不写
                (written.append("IDENTITY.md") if r.ok else refused.append("IDENTITY.md"))
            if adds:
                r = mc.write_prompt(self.app, "SOUL.md", soul, why="alignment grow soul")  # 新加的行命中密钥判定就不写
                (written.append("SOUL.md") if r.ok else refused.append("SOUL.md"))
            if written:
                persona_changes.record(self.app, day, run_id, changes, adds, {a["text"]: a["line"] for a in adds})  # 带改前值，设置里一键撤销用；先于 changelog 写（旧行补录不重复）
                self._changelog(day, run_id, changes, adds)
                ver.record(f"persona grow: {day} run={run_id}")
                written.append(CHANGELOG)
        if changes or adds:  # 换了档、SOUL 增补（不管旋钮阈值）：下次对话都提一句（P-EVO-5；persona 读后清）
            self.app.persona.mark_mention(changes, adds)
        res.update(files=written)
        if refused:  # 守卫拒绝（secret_rejected）：写手要加的那行里有密钥 / 证件号之类，只记结果、不落盘
            res["refused"] = refused
        return res

    def _write_dials(self, dials: dict) -> mc.Result:
        """只改 IDENTITY.md frontmatter 的 dials；旧格式（没有 frontmatter）补上 preset + 五个旋钮，正文原样。"""
        text = self.ws.read("IDENTITY.md")
        meta, body = split_identity(text)
        if not meta:
            meta = {"preset": identity_fields(text).get("preset") or "default"}
        meta["dials"] = {k: round(float(dials[k]), 2) for k in DIAL_KEYS}
        return mc.write_prompt(self.app, "IDENTITY.md", yamlish.with_frontmatter(meta, body), why="alignment dials")

    def _changelog(self, day: str, run_id: str, changes: list[dict], adds: list[dict]) -> None:
        en = self.lang == "en"
        L = SOUL_SECTIONS["en" if en else "zh"]
        text = self.ws.read(CHANGELOG) or (
            "# IDENTITY_CHANGELOG\n<!-- Personality changes made overnight from how you get along, one per line: date, what changed, evidence. "
            "To undo one, the user can ask you to change it back, or tap Undo under Memory > Personality and identity > Recent changes. -->\n\n" if en else
            "# IDENTITY_CHANGELOG\n<!-- 夜间根据相处做的人设调整，一行一条：日期、改了什么、证据。要撤销：用户直接跟你说改回去，或在记忆页「性格与身份」›「最近的变化」里点撤销。 -->\n\n")
        if en:  # SI-LOC-1：英文实例用半角标点
            lines = [f"- {day} dial {c['dial']} {c['from']:.2f}→{c['to']:.2f} ({', '.join(c['evidence'][:5])}) run={run_id}" for c in changes]
            lines += [f"- {day} SOUL \"{L[a['section']]}\" + {a['text']} ({', '.join(a['evidence'])}) run={run_id}" for a in adds]
        else:
            lines = [f"- {day} 旋钮 {c['dial']} {c['from']:.2f}→{c['to']:.2f}（{', '.join(c['evidence'][:5])}）run={run_id}" for c in changes]
            lines += [f"- {day} SOUL「{L[a['section']]}」+ {a['text']}（{', '.join(a['evidence'])}）run={run_id}" for a in adds]
        self._write(CHANGELOG, text.rstrip("\n") + "\n" + "\n".join(lines) + "\n")

    # ---------- 认识的情况（R-01：不算阶段，只给事实）----------
    def acquaintance(self) -> dict:
        """你们认识的情况，只有事实、现算现取（不靠夜间作业，陪伴模块关着也能用）：first_at 他第一次说话的时间、days 到今天第几天、
        active_days 其中几天说过话、user_messages 他一共说过多少句（主聊天 + 旁聊，口径同复盘）、feedback 他最近给回复点的表情 [{emoji, at}]（新的在前）。
        他还没说过话返回 {}。熟不熟、说话多随意，由拿到这些事实的模型判断，程序不分档。"""
        scope, args = self._scope()
        off = int((datetime.now(self.app.tasks.tz).utcoffset() or timedelta()).total_seconds())
        r = self.db.one("SELECT MIN(m.created_at) AS t0, COUNT(*) AS n, COUNT(DISTINCT CAST((m.created_at + ?) / 86400 AS INTEGER)) AS d FROM messages m"
                        f" WHERE {scope} AND m.role='user' AND m.content!='' AND (m.meta NOT LIKE '%\"hidden\": true%' AND m.meta NOT LIKE '%\"hidden\":true%')", (off, *args))
        if not r or not r["n"]:
            return {}
        fb = sorted(self._reactions(0), key=lambda x: x["updated_at"], reverse=True)[:FEEDBACK_SHOWN]
        return {"first_at": r["t0"], "days": int((now() - r["t0"]) // 86400) + 1, "active_days": r["d"], "user_messages": r["n"],
                "feedback": [{"emoji": x["emoji"], "at": x["updated_at"]} for x in fb]}

    def acquaintance_text(self) -> str:
        """acquaintance() 写成给模型看的一两句（按实例语言）；他还没说过话返回空串。"""
        a = self.acquaintance()
        if not a:
            return ""
        en, tz = i18n.effective(self.app) == "en", self.app.tasks.tz
        fb = ("、" if not en else ", ").join(f"{x['emoji']}（{datetime.fromtimestamp(x['at'], tz).strftime('%m-%d')}）" for x in a["feedback"])
        if en:
            return (f"Day {a['days']} since they first talked to you; they talked on {a['active_days']} of those days, {a['user_messages']} messages from them in total. "
                    + (f"Their latest reactions to your replies: {fb}." if fb else "They haven't reacted to any of your replies yet."))
        return (f"从他第一次跟你说话到今天第 {a['days']} 天，其中 {a['active_days']} 天说过话，他一共说过 {a['user_messages']} 句。"
                + (f"他最近给你的回复点的表情：{fb}。" if fb else "他还没给你的回复点过表情。"))

    def _settle(self, grow: dict) -> None:
        """每晚收尾：记成长看到哪了（grow_watermark）。没有要改的不写盘。"""
        st = state_of(self.ws)
        new = dict(st)
        if "grow_watermark" in grow:
            new["grow_watermark"] = grow["grow_watermark"]
        if new != st:
            self._write(STATE, json.dumps(new, ensure_ascii=False, indent=1) + "\n")

    async def _judge(self, wf: Workflow, o: dict, packet: dict, tools: list[str], step: str) -> dict:
        return await wf.model(step, role="alignment_judge", llm_kind="alignment.judge", kind="judge", tools=tools, max_tool_rounds=pol("verify.tool_rounds", 2), schema=VERDICT,
                              task=prompts.render("steps/align_verify", synthesis=packet["synthesis"], draft=self.render(o, self.threads()),
                                                  superseded=json.dumps(o.get("superseded") or [], ensure_ascii=False)))

    def _code_check(self, o: dict, stale: list[dict]) -> list[str]:
        probs = self.shape_problems(o)
        loss = self.loss_problem(o, stale)
        return probs + ([loss] if loss else [])

    async def _verify(self, wf: Workflow, out: dict, packet: dict, tools: list[str], ids: set[str], stale: list[dict]) -> dict | None:
        """SI-VER-1..5：先代码判形状和消失比例（不过直接修，不浪费审查调用），再保全审查；全程只修一次、复审一次。"""
        reasons = self._code_check(out, stale)
        wf.code("check_shape", {"problems": reasons})
        if not reasons:
            try:
                v = await self._judge(wf, out, packet, tools, "verify_reflect")
            except StepError:
                v = {"verdict": "hold", "reasons": ["审查没交出结果"]}
            if v["verdict"] == "pass":
                return out
            reasons = v.get("reasons") or ["审查没给原因"]
        try:
            fixed = await wf.model("repair_reflect", role="alignment_writer", llm_kind="alignment.write", kind="repair", schema=REFLECT, tools=tools, max_tool_rounds=pol("verify.repair_tool_rounds", 2),
                                   task=prompts.render("steps/align_reflect", **packet) + "\n\n这是唯一一次修复。上一版：\n"
                                   + json.dumps(out, ensure_ascii=False)[:pol("verify.repair_prev_chars", 6000)]
                                   + "\n要改的问题：\n" + "\n".join(f"- {r}" for r in reasons)
                                   + "\n只改点名的问题，同时扫一遍同类问题；有证据的判断不要为了过审删掉。")
        except StepError:
            return None
        fixed, drop = self._ground(fixed, ids)
        again = self._code_check(fixed, stale)
        wf.code("check_shape_recheck", {"problems": again, **drop})
        if again:
            return None
        try:
            v2 = await self._judge(wf, fixed, packet, tools, "verify_reflect_recheck")
        except StepError:
            return None
        return fixed if v2["verdict"] == "pass" else None

    def _reconcile_threads(self, out: dict, ids: set[str]) -> list[dict]:
        threads, t = self.threads(), now()
        closing = {c["id"] for c in out.get("threads_closed") or []}
        acked = {c["id"] for c in out.get("threads_acknowledged") or [] if any(self._resolves(e, ids) for e in c.get("evidence") or [])}
        fresh: dict[str, list[str]] = {}  # SI-REP-5：写手给 open 线索补的新证据（追得到才算），刷新 last_evidence_at
        for c in out.get("threads_updated") or []:
            ev = [e for e in c.get("evidence") or [] if self._resolves(e, ids)]
            if ev:
                fresh.setdefault(c.get("id"), []).extend(ev)
        for th in threads:
            if th.get("status") != "open":
                continue
            if th.get("id") in fresh:
                th["evidence"] = list(dict.fromkeys((th.get("evidence") or []) + fresh[th["id"]]))[-pol("threads.evidence_keep", 10):]
                th["last_evidence_at"] = t
            if th.get("id") in closing:
                th.update(status="closed", closed_at=t)
            elif th.get("id") in acked and not th.get("acknowledged_at"):
                th["acknowledged_at"] = t  # SI-REP-4
        for x in out.get("threads_opened") or []:
            threads.append({"id": new_id("rt"), "summary": x["summary"], "evidence": x["evidence"], "status": "open", "opened_at": t, "last_evidence_at": t})
        return threads

    async def _repair_plans(self, wf: Workflow, threads: list[dict], packet: dict, tools: list[str]) -> None:
        todo = [t for t in threads if t.get("status") == "open" and not t.get("plan")]
        try:
            out = await wf.model("repair_plan", role="alignment_writer", llm_kind="alignment.write", schema=obj({"plans": {"type": "array", "items": PLAN}}), allow_no_change=True,
                                 tools=tools, max_tool_rounds=pol("threads.plan_tool_rounds", 2), task=prompts.render("steps/align_repair_plan", threads=json.dumps(todo, ensure_ascii=False, indent=1),
                                                                                       transcript=packet["transcript"]))
        except StepError:
            return
        plans = {p["id"]: p for p in out.get("plans") or [] if p["id"] in {t["id"] for t in todo}}
        if not plans:
            return
        try:
            v = await wf.model("verify_repair", role="alignment_judge", llm_kind="alignment.judge", kind="judge", tools=tools, max_tool_rounds=pol("threads.plan_tool_rounds", 2),
                               schema=obj({"verdicts": {"type": "array", "items": obj({"id": S, "verdict": {"type": "string", "enum": ["pass", "fail"]}, "reason": S}, ["id", "verdict"])}}),
                               task=prompts.render("steps/align_verify_repair", plans=json.dumps(list(plans.values()), ensure_ascii=False, indent=1), transcript=packet["transcript"]))
        except StepError:
            return
        ok = {x["id"] for x in v.get("verdicts") or [] if x["verdict"] == "pass"}
        facts = []
        for t in threads:
            if t["id"] in plans and t["id"] in ok:
                p = plans[t["id"]]
                t["plan"] = {k: p.get(k, "") for k in ("acknowledge", "correction", "future_behavior", "evidence")}
                if (p.get("fact_correction") or "").strip():  # SI-REP-3：事实更正走记忆写入口，下次整理并入，不直接改 MEMORY.md
                    fid = self.app.memory.append(p["fact_correction"].strip(), source="alignment")
                    facts += [fid] if fid else []  # 疑似密码 / 证件号的更正不记（M-CUS-7）
        wf.code("repair_plans", {"planned": sorted(ok & set(plans)), "rejected": sorted(set(plans) - ok), "fact_corrections": facts})

    def _write(self, rel: str, text: str) -> None:
        """写一个文件（工作区）。这一段开着 batch（对齐自己的、或者遗忘那一次的）时，把这份字节也记进那一段的版本：
        版本在段外读盘记时，排队期间后一笔已经落盘，这一版会把后一笔的内容一起记走、后一笔成了「没有改动」被丢（b7）。"""
        self.ws.write(rel, text)
        mc.capture(rel, text)

    def _write_state(self, state: dict, wm: float, outcome: str, **extra) -> None:
        state.update(watermark=wm, last_run=now(), last_outcome=outcome, **extra)
        self._write(STATE, json.dumps(state, ensure_ascii=False, indent=1) + "\n")

    def _persist(self, out: dict, threads: list[dict], state: dict, wm: float, run_id: str, drop: dict) -> list[str]:
        """SI-PER-1..3：代码唯一写盘；每次 persisted 写一条 history；一次 git 提交带 run_id（回退见 docs/design/self_improvement.md）。"""
        day = datetime.now(self.app.tasks.tz).strftime("%Y-%m-%d")
        before = {t["id"]: t.get("status") for t in self.threads()}
        written = [ALIGNMENT_SYNTHESIS, THREADS, STATE, HISTORY]
        with mc.batch(self.app) as ver:  # 五个文件一版（回退点要整份回到这次复盘之后的样子）：按字节记，段外不读盘
            syn = mc.write_prompt(self.app, ALIGNMENT_SYNTHESIS, self.render(out, threads), why="alignment synthesis")  # 每轮注入的记忆面：走 PromptSurface 通道
            if not syn.ok:  # 守卫拒绝 / 数据整份替换中：这一版的总结不落盘（旧的那份留着，不写半份）
                log.warning("复盘总结没写进去（%s）：这一轮沿用上一版总结", syn.outcome)
            self._write(THREADS, json.dumps(threads, ensure_ascii=False, indent=1) + "\n")
            counts = {k: len(v) for k, v in out["sections"].items()}
            self._history({"date": day, "run_id": run_id, "counts": counts, "superseded": len(out.get("superseded") or []),
                           "stale_removed": sum(1 for x in out.get("superseded") or [] if x.get("stale")),
                           "threads_opened": sum(1 for t in threads if t["id"] not in before),
                           "threads_closed": sum(1 for t in threads if before.get(t["id"]) == "open" and t.get("status") == "closed"), **drop})
            dream = f"dreams/{day}.md"
            if out.get("dream", "").strip() and not self.ws.path(dream).exists():  # 当天已有就不写
                r = mc.write_prompt(self.app, dream, f"# {day}\n\n{out['dream'].strip()}\n", why="alignment dream")  # dreams/ 也是登记的 PromptSurface
                if r.ok:
                    written.append(dream)
                else:
                    log.warning("这一晚的 dream 没写进去（%s）：%s", dream, r.outcome)
            self._write_state(state, wm, "persisted", counts=counts)
            ver.record(f"alignment: {day} run={run_id}")
        return written

    def _history(self, entry: dict) -> None:
        """SI-PER-3：只记计数，不存条目原文（原文在 git 历史里；遗忘时 history 不用扫）。旧版写过的 changes 顺手去掉。"""
        hist = [{k: v for k, v in h.items() if k != "changes"} for h in _jload(self.ws.read(HISTORY), []) if isinstance(h, dict)]
        hist.append(entry)
        self._write(HISTORY, json.dumps(hist[-pol("history.keep", 200):], ensure_ascii=False, indent=1) + "\n")

    def _prune_stale(self, stale: list[dict], run_id: str) -> list[dict]:
        """没有用户消息的晚上不进 reflect，但证据失效的旧条目不能一直注入：代码直接删掉这些行（SI-OBS-6、SI-VER-3），写一条 history。"""
        drop = {it["line"] for it in stale}
        lines = [ln for ln in self.synthesis().splitlines() if ln not in drop]
        L = TITLES.get(self.lang, TITLES["zh"])
        heads = {f"## {L[k]}" for k in KEYS}
        out: list[str] = []
        for i, ln in enumerate(lines):  # 删空的节补“暂无”
            out.append(ln)
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            if ln.strip() in heads and (not nxt.strip() or nxt.startswith("## ")):
                out.append(L["none"])
        mc.write_prompt(self.app, ALIGNMENT_SYNTHESIS, "\n".join(out).rstrip("\n") + "\n", why="alignment prune stale")
        counts = {k: 0 for k in KEYS}
        for it in parse_items(self.synthesis()):
            counts[it["section"]] += 1
        self._history({"date": datetime.now(self.app.tasks.tz).strftime("%Y-%m-%d"), "run_id": run_id, "counts": counts, "superseded": 0,
                       "stale_removed": len(stale), "threads_opened": 0, "threads_closed": 0, "dropped_ungrounded": 0, "dropped_self_evidence": 0})
        return stale

    def drop_threads(self, terms: list[str], dry: bool = False) -> int:
        """遗忘（B:memory-design M-FGT、K17；forget_run 的钩子 forget 调它）：修复线索里提到这些说法的整条删掉（JSON 不能按行删）；history 只有计数不用扫。
        返回命中几条；dry=True 只数不删（forget.plan 用）。"""
        from .forget import term_hit  # 和遗忘其他副本同一套匹配（词边界），免得“ann”删掉写着“annual”的线索

        low = [t.lower() for t in terms if t]
        threads = self.threads()
        keep = [t for t in threads if not term_hit(json.dumps(t, ensure_ascii=False), low)]
        if len(keep) != len(threads) and not dry:
            self._write(THREADS, json.dumps(keep, ensure_ascii=False, indent=1) + "\n")
        return len(threads) - len(keep)


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（没有表，管工作区里的修复线索 REPAIR_THREADS）：提到这些说法的整条删掉。备份包里没有这个文件，不做。"""
    al = getattr(app, "alignment", None)
    if scope.archive or al is None or not scope.terms:
        return {}
    n = al.drop_threads(list(scope.terms))
    return {"alignment": n} if n else {}
