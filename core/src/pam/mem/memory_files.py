# 记忆页的 Core 接口（A3:memory-ui，规格 pam-muse-ref/specs/memory-ui.md §0-5）：memory.files.get/put 带 hash 与冲突检测、
# memory.forget 删一行；改了记忆文件发 memory.files.updated{name}。
# 用法：rpc.py 的 DOMAINS 调 routes(app) 登记；agent 写文件后 files_changed(app, rel)。删行后 app.forget.cascade 连带撤回 claims/日记（B:memory-design）。
# 记忆页条目（companion #12，G5）：memory.page 回画像 + 五节 claims（原话、日期）；memory.claims.update 改、memory.claims.mute 转边界、memory.forget{claim_id} 删。
from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime
from typing import TYPE_CHECKING

from ..chat import user_text
from ..store.db import now
from ..store.events import MEMORY_UPDATED
from .memory import KIND_SECTION as MEM_KIND_SECTION, NOTE_KINDS, display_brand, strip_markers
from .memory_guard import new_hits, secret_sweep
from . import memory_commit as mc
from . import memory_source
from .memory_source import ClaimRecord
from .memory_infer import record_correction
from ..base.rpc_base import Route, RpcError
from ..store import admission
from ..store.workspace import core_files

if TYPE_CHECKING:
    from ..app import App

FILES = ("SOUL", "MEMORY", "IDENTITY", "USER", "AGENTS", "TOOLS")  # AGENTS / TOOLS：设置页可看可改（B:persona §5.1）
FILES_UPDATED = "memory.files.updated"
# 密钥兜底（M-08）登记在这几个入口上的「只减不增」面：不写新正文，所以不拦（mem/memory_guard.py 的 SWEEP_SURFACES 里是 report）。
# 名字列在这里是给表驱动测试对表用的（tests/test_memory_secret_surfaces.py）：RPC 的 kind=write 入口漏登记一个就红。
REPORT_ONLY = ("memory.about.set", "memory.about.clear", "memory.topics.unblock", "memory.topics.undo", "memory.forget",
               "memory.retract", "memory.restore", "memory.claims.close", "memory.claims.confirm", "forget.card.decide")


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _rel(target: str) -> str:
    """name（SOUL/MEMORY/IDENTITY/USER，可带 .md）→ 工作区相对路径。"""
    t = str(target or "").strip()
    name = t.upper().removesuffix(".MD")
    if name not in FILES:
        raise ValueError("没有这个记忆文件")
    return f"{name}.md"


def persona_rel(app: "App", sid: str | None, name: str) -> str:
    """常驻人设文件按会话取工作区路径（多 Bot，collab.md §3.2）：非主 Bot 的会话 IDENTITY / SOUL / MEMORY 在 bots/<bot_id>/；
    主 Bot、普通会话、bots 模块关着时原样返回 name（主 Bot 行为不变）。"""
    bots = getattr(app, "bots", None)
    return bots.persona_rel(sid, name) if bots is not None else name


def snapshot(app: "App", rel: str) -> dict:
    """{content, hash, updated_at}：updated_at 是文件修改时间（毫秒）；文件不存在或还是默认模板时为 null。"""
    p = app.ws.path(rel)
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    tmpl = core_files(app.ws.lang).get(rel)
    fresh = not p.exists() or (tmpl is not None and text.strip() == tmpl.strip())
    return {"content": text, "hash": _hash(text), "updated_at": None if fresh else int(p.stat().st_mtime * 1000)}


def files_changed(app: "App", rel: str) -> None:
    """记忆文件被任何一方改过后调用：发 memory.files.updated{name}，记忆页据此重拉。"""
    if rel in {f"{n}.md" for n in FILES}:
        app.bus.emit(FILES_UPDATED, {"name": rel.removesuffix(".md")})


# ---------- 记忆页条目（G5）----------
# 五节（companion/design.md §3.4 MEMORY.md 固定五节）；kind 以 G1 为准，旧 kind 一并归类
SECTIONS = ("recent", "preference", "fact", "ongoing", "boundary")  # 与 memory.SECTIONS 五节同序
PAGE_BLOCKS = SECTIONS + ("portrait", "retracted", "changes", "unclaimed")  # memory.page 能点名的块
PAGE_LIMIT, PAGE_LIMIT_MAX = 50, 500  # 每节默认条数 / 上限
KIND_SECTION = {k: SECTIONS[i] for k, i in MEM_KIND_SECTION.items()}  # kind → 节以 G1（memory.KIND_SECTION）为准
# 记忆页不列（memory.ACTIVE 之外；撤回的单列在 retracted）。demoted 不在这里：它只是不在常用页（MEMORY.md / USER.md），
# 照样记得，和别的条目一样列出来、能搜、能改、能删；页上不区分一条在哪一层
HIDDEN_STATUS = ("forgotten", "superseded", "rejected", "dropped", "expired", "retracted")
BOUNDARY_HEAD = {"zh": "## 边界", "en": "## Boundaries"}  # 同 memory.SECTIONS[*][4]


def _ms(v) -> int | None:
    """claims 的时间列可能是 epoch 秒或 ISO 日期（G1 字段）；统一成毫秒，认不出返回 None。"""
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return int(v * 1000) if v < 1e11 else int(v)
    try:
        return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def claim_cols(app: "App") -> set[str]:
    return {r["name"] for r in app.db.all("PRAGMA table_info(memory_claims)")}


# 记忆页给他看的那句（MC2）：不露文件路径、接口名、命令行。路径只留文件名；带点和括号的接口名、像命令行的代码段换成一句人话
_PATH = re.compile(r"`?(?:~|\.{1,2})?/(?:[^\s/`，。；：、（）()「」“”]+/)+([^\s/`，。；：、（）()「」“”]+)`?")
_API = re.compile(r"`?\b[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+\(\s*\)`?")
_CODE = re.compile(r"`([^`\n]+)`")
_CMDLIKE = re.compile(r"^[a-z][\w.\-]*(?:\s+(?:-{1,2}[\w\-]+|[|&;<>].*|\S+=\S+))+|[|&;]{1,2}|\$\(")
PLAIN = {"zh": {"api": "系统接口", "cmd": "一条命令"}, "en": {"api": "a system API", "cmd": "a command"}}


def display_text(text: str, lang: str = "zh", *, stripped: bool = False) -> str:
    """claim / MEMORY.md 行 → 记忆页上显示的那句：去出处括号和内部 id，路径只留文件名，接口名、命令换成人话。
    stripped=True：调用方已经 strip_markers 过，跳过重复的记号清理。"""
    words = PLAIN.get(lang, PLAIN["zh"])
    s = (text or "") if stripped else strip_markers(text or "")
    s = _API.sub(words["api"], display_brand(s))
    s = _CODE.sub(lambda m: words["cmd"] if _CMDLIKE.search(m.group(1).strip()) else m.group(1), s)
    s = _PATH.sub(lambda m: m.group(1), s)
    if lang == "zh":  # 换进去的「一条命令」「系统接口」两边原来的空格
        s = re.sub(rf"\s*({words['cmd']}|{words['api']})\s*", r"\1", s)
    return user_text.clean(s) or s


def brief(s: str, lang: str = "zh", key: str = "display") -> str:
    """记忆页一行里给他看多长（policies/memory.toml page.<key>_chars，英文实例 page.<key>_chars_en；0 = 不收）：
    条目是写给模型的整句，常常上百字；超了在句子、分句、词的边界收短（user_text.fit），完整的那句由调用方放进 detail，点开才看。"""
    from .memory_portrait import pol

    en = lang == "en"
    n = int(pol(f"page.{key}_chars_en" if en else f"page.{key}_chars", 120 if en else 40))
    return user_text.fit(s, n, lang, 1) if n > 0 and s else s


# 金额、指标这类数字（不含年月日、钟点）：前后不挨着别的数字或字母，日期写法（2026-11-02、9 月、3 号、14:30）不折
_NUM = re.compile(r"(?<![\d.,A-Za-z:：])(?<!\d-)[¥￥$]?\d[\d,.]*(?![\d,.])(?!-\d)(?!\s*(?:年|月|日|号|点|时|:|：))")


def _fold_rules() -> tuple[list[str], str]:
    """折数字要用的策略读一次（page.fold_numbers_words / page.fold_mask）：批量渲染时别每行都 deepcopy 策略。"""
    from .memory import pol as mpol

    words = [w for w in mpol("page.fold_numbers_words", []) or [] if w]
    return words, str(mpol("page.fold_mask", "••"))


def _fold_with(text: str, words: list[str], mask: str) -> str | None:
    if not words or not text:
        return None
    low = text.lower()
    if not any(w.lower() in low for w in words):
        return None
    out = _NUM.sub(mask, text)
    return out if out != text else None


def fold_numbers(text: str) -> str | None:
    """工资、体检这类条目在记忆页上先不露数字（page.fold_numbers_words 命中且有数字）：返回折过的那句，不用折返回 None。"""
    words, mask = _fold_rules()
    return _fold_with(text, words, mask)


def _folded(text: str) -> str:
    return fold_numbers(text) or text


def page_portrait(app: "App") -> dict:
    """记忆页顶部的画像：同条目一样，工资、体检这类句子里的数字先折起来（存的画像和给模型的不变）。"""
    p = app.portrait.get()
    fold = lambda s: {**s, "text": fold_numbers(s["text"]) or s["text"]}  # noqa: E731
    out = {**p, "text": fold_numbers(p["text"]) or p["text"]}
    if "sentences" in p:
        out["sentences"] = [fold(s) for s in p["sentences"] or []]
    if "themes" in p:
        out["themes"] = [{**t, "sentences": [fold(s) for s in t["sentences"]]} for t in p["themes"] or []]
    return out


KV_LABELS = "memory.boundary_labels"  # {claim_id: 用户给边界起的短标签}


def boundary_labels(app: "App") -> dict[str, str]:
    import json

    try:
        v = json.loads(app.db.kv_get(KV_LABELS) or "{}")
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def set_boundary_label(app: "App", cid: str, label: str | None, old: str | None = None) -> None:
    """改 / 清一条边界的短标签；old 给了就是把旧条的标签挪到取代它的新条上。"""
    import json

    labels = boundary_labels(app)
    if old is not None:
        label = labels.pop(old, None)
        if label is None:
            return
    if label:
        labels[cid] = label
    else:
        labels.pop(cid, None)
    app.db.kv_set(KV_LABELS, json.dumps(labels, ensure_ascii=False))


def boundary_mask(app: "App", lang: str) -> str:
    from .memory import pol as mpol

    return (mpol("page.boundary_mask", {}) or {}).get(lang) or ("有一件事你不希望我主动提" if lang == "zh" else "Something you'd rather I didn't bring up")


def unmute(text: str) -> str:
    """去掉「别再提」加的前缀，剩下原来那句。"""
    from .memory import pol as mpol

    for pre in sorted((mpol("page.mute_prefix", {}) or {}).values(), key=len, reverse=True):
        if pre and text.startswith(pre):
            return text[len(pre):].strip()
    return text


def _chunks(xs: list, n: int = 500):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def _evidence_counts(app: "App", rv, ids: set[str] | None) -> dict[str, int]:
    """rv.evidence_counts() 的限定版：只数 ids 里的条目（避免搜索渲染候选时全表分组 memory_evidence）。"""
    if rv is None:
        return {}
    if ids is None:
        return rv.evidence_counts()
    out: dict[str, int] = {}
    for part in _chunks(sorted(ids)):
        marks = ",".join("?" * len(part))
        for r in app.db.all(f"SELECT claim_id, COUNT(*) AS n FROM memory_evidence WHERE stance='support'"
                            f" AND claim_id IN ({marks}) GROUP BY claim_id", part):
            out[r["claim_id"]] = r["n"]
    return out


def _pending_ids(app: "App", rv, ids: set[str] | None) -> set[str]:
    """rv.pending() 的限定版：只看 ids 里的条目（口径同 MemoryReview.pending，只是每次查询都带 claim_id IN）。"""
    if rv is None:
        return set()
    if ids is None:
        return rv.pending()
    from .memory import ACTIVE

    rows = []
    active = ",".join("?" * len(ACTIVE))
    for part in _chunks(sorted(ids)):
        rows += app.db.all(f"SELECT claim_id, source_ref FROM memory_claims WHERE claim_id IN ({','.join('?' * len(part))})"
                           f" AND status IN ({active}) AND source_ref LIKE 'obs:%'"
                           " AND COALESCE(explicit, 0)=0 AND COALESCE(confidence, 0)<1", (*part, *ACTIVE))
    if not rows:
        return set()
    want = sorted({r["claim_id"] for r in rows})
    evid: dict[str, set[str]] = {}
    for part in _chunks(want):
        for r in app.db.all(f"SELECT claim_id, source_ref FROM memory_evidence WHERE stance='support'"
                            f" AND claim_id IN ({','.join('?' * len(part))})", part):
            evid.setdefault(r["claim_id"], set()).add(r["source_ref"])
    chat = rv.chat_refs({r["source_ref"] for r in rows} | {x for v in evid.values() for x in v})
    return {r["claim_id"] for r in rows if r["source_ref"] in chat and evid.get(r["claim_id"], set()) - {r["source_ref"]} <= chat}


def page_items(app: "App", short: bool = True, claim_ids: set[str] | list[str] | None = None) -> dict[str, list[dict]]:  # default-ok: None = 全部可见 claim（既有调用不传；搜索时传候选编号）
    """五节条目：去掉已遗忘 / 被取代 / 已过期（valid_until 早于现在）/ 撤回的；新的在前。G1 的列缺失时降级：日期用 created_at，无到期日。
    每条带 source（出处：memory_source.source_view）和 unverified（依据只有模型自己的说法，旧数据才会有：界面标「未证实」）。
    两层：display 是一行里给他看的短句（brief），收短过的把完整那句放 detail；text（第三人称原文）、quote、source 留给 Familiar 和「修改」。
    short=False 给搜索用：display 不收短，边界和折数字照旧遮着。
    claim_ids 给了就只查这些候选条目（搜索先用 memory_fts 粗筛出的编号；空集合直接返回空五节），
    证据数 / 待印证 / 出处 / 显示文案都只对候选做。"""
    from .memory_source import SELF_KINDS, source_view

    out: dict[str, list[dict]] = {k: [] for k in SECTIONS}
    if claim_ids is not None:
        cand = list(dict.fromkeys(str(x) for x in claim_ids if x))
        if not cand:
            return out
    else:
        cand = None
    cols = claim_cols(app)
    pick = [c for c in ("first_seen", "reinforced_at", "valid_until", "source_message_id", "explicit", "run_id", "origin", "basis", "evidence",
                        "source_ref", "hypothesis", "confidence") if c in cols]
    sel = f"claim_id, kind, text, quote, status, created_at{''.join(', ' + c for c in pick)}"
    base = f"SELECT rowid AS _rid, {sel} FROM memory_claims WHERE status NOT IN ({','.join('?' * len(HIDDEN_STATUS))}) AND text!=''"
    if cand is None:
        rows = app.db.all(base, HIDDEN_STATUS)
    else:
        rows = []
        for part in _chunks(cand):
            rows += app.db.all(base + f" AND claim_id IN ({','.join('?' * len(part))})", (*HIDDEN_STATUS, *part))
        rows.sort(key=lambda r: r["_rid"])
    if not rows:
        return out
    t = now() * 1000
    kept = []
    for r in rows:
        until = _ms(r.get("valid_until"))
        if until is not None and until < t:
            continue
        kept.append((r, until))
    if not kept:
        return out
    rv = getattr(app, "memory_review", None)
    restrict = {r["claim_id"] for r, _ in kept} if cand is not None else None
    evid = _evidence_counts(app, rv, restrict)
    pend = _pending_ids(app, rv, restrict)
    lang = app.memory.lang()
    for r, until in kept:
        at = _ms(r.get("first_seen")) or _ms(r["created_at"])
        text = strip_markers(r["text"])
        # display：记忆页上给他看的那句（M24：条目是写给模型的第三人称「他偏好…」「助手为用户…」；MC2：路径、接口名、出处编号）；text 原样留给「修改」
        shown = display_text(text, lang, stripped=True)
        src = source_view(app, r)
        out[KIND_SECTION.get(r["kind"], "fact")].append({"claim_id": r["claim_id"], "kind": r["kind"], "text": text, "display": shown, "quote": r["quote"] or "",
                                                          "at": at, "reinforced_at": _ms(r.get("reinforced_at")), "valid_until": until, "source": src,
                                                          "unverified": src["kind"] == "model" and r["kind"] not in SELF_KINDS,
                                                          "hypothesis": bool(r.get("hypothesis")),  # 单一来源推出来的、还没被印证或确认：界面给「确认」
                                                          "pending": r["claim_id"] in pend,  # 只在聊天截图里看到、还没有别的来源印证：界面标「待印证」
                                                          # 把握程度和印证它的材料份数（docs/design/portrait.md §C.1）；聊天里说的没有材料证据，算 1
                                                          "confidence": r.get("confidence"), "evidence": max(1, evid.get(r["claim_id"], 0)),
                                                          "origin": r.get("origin") if r.get("origin") not in (None, "chat", "user_said") else None})
    labels, mask = boundary_labels(app), boundary_mask(app, lang)
    for it in out["boundary"]:  # 边界不露细节：display 换成标签或通用的一句，原文放 detail，点开才看
        it["detail"], it["label"] = unmute(it["display"]), labels.get(it["claim_id"]) or ""
        it["display"] = it["label"] or mask
    from .memory_portrait import pol as ppol

    en = lang == "en"
    display_chars = int(ppol("page.display_chars_en" if en else "page.display_chars", 120 if en else 40))
    fold_words, fold_mask = _fold_rules()
    for sec, v in out.items():  # 工资、体检这类：数字折起来，原文放 detail，点开才看
        for it in v if sec != "boundary" else []:
            if folded := _fold_with(it["display"], fold_words, fold_mask):
                it["detail"], it["display"] = it["display"], folded
            if short:
                cur = it["display"]
                cut = user_text.fit(cur, display_chars, lang, 1) if display_chars > 0 and cur else cur
                if cut != cur:
                    it.setdefault("detail", cur)  # 折过数字的 detail 已经是原文，不换
                    it["display"] = cut
    for v in out.values():
        v.sort(key=lambda x: -(x["reinforced_at"] or x["at"] or 0))
    return out


def masked_claims(app: "App") -> set[str]:
    """不能在记忆页露原文的条目：边界本身，和被「别再提」转成边界的旧条（最近变化、撤回列表里也不露）。"""
    rows = app.db.all("SELECT claim_id, supersedes_claim_id FROM memory_claims WHERE kind='boundary'") if "supersedes_claim_id" in claim_cols(app) \
        else app.db.all("SELECT claim_id, NULL AS supersedes_claim_id FROM memory_claims WHERE kind='boundary'")
    return {r["claim_id"] for r in rows} | {r["supersedes_claim_id"] for r in rows if r["supersedes_claim_id"]}


def page_groups(items: list[dict]) -> list[dict]:
    """一节里同一个材料来源的条目（屏幕记录一天好几条这类）达到 page.group_min 条收成一组：[{key, from, count, latest, at, claims}]，
    latest 是最新那条给人看的句子，claims 按新到旧。记忆页先显示组，点开才看到每一条；不到门槛的不分组。"""
    from .memory_portrait import pol

    by: dict[str, list[dict]] = {}
    for it in items:
        if it.get("origin"):
            by.setdefault(it["origin"], []).append(it)
    n = max(2, int(pol("page.group_min", 3)))
    return [{"key": o, "from": (rows[0].get("source") or {}).get("from") or "", "count": len(rows), "latest": rows[0].get("display") or rows[0]["text"],
             "at": rows[0].get("reinforced_at") or rows[0].get("at"), "claims": [r["claim_id"] for r in rows]} for o, rows in by.items() if len(rows) >= n]


def retracted_items(app: "App", days: int = 30, limit: int = 50) -> list[dict]:
    """最近 days 天撤回的（MC1，可恢复）：新的在前。旧库没有撤回列时为空。"""
    if "retracted_at" not in claim_cols(app):
        return []
    rows = app.db.all("SELECT claim_id, kind, text, retracted_at, retract_reason FROM memory_claims WHERE status='retracted' AND text!='' AND retracted_at>=?"
                      " ORDER BY retracted_at DESC LIMIT ?", (now() - days * 86400, limit))
    lang = app.memory.lang()
    hide, mask = masked_claims(app), boundary_mask(app, lang)
    return [{"claim_id": r["claim_id"], "kind": r["kind"], "display": mask if r["claim_id"] in hide else _folded(display_text(r["text"], lang)),
             "at": _ms(r["retracted_at"]), "reason": r["retract_reason"] or ""} for r in rows]


def _entry_key(text: str) -> str:
    text = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", text.strip())
    text = re.sub(r"^\[[a-z_]+\]\s*", "", text, flags=re.I)
    text = unicodedata.normalize("NFKC", text.strip()).lower()
    return re.sub(r"\s*\((?:到|until)\s+\d{4}-\d{2}-\d{2}\)\s*$", "", text, flags=re.I).strip()


def unclaimed_lines(app: "App", snap: dict | None = None) -> dict:
    """只补列未被任何 claim 收录的完整原文；隐藏状态也参与匹配，不能借文件行复活。
    hash 绑定行号对应的文件版本，客户端两次请求版本不一致时不混用行号。
    """
    snap = snap or snapshot(app, "MEMORY.md")
    known = {_entry_key(r["text"]) for r in app.db.all("SELECT text FROM memory_claims WHERE text!=''")}
    rows = snap["content"].splitlines()
    lines = [(i, text) for i, text in enumerate(rows, 1) if _entry_key(text) not in known]
    lang = app.memory.lang()
    fence, inside = set(), False  # 边界一节里的行同样不露原文
    for i, ln in enumerate(rows, 1):
        if ln.startswith("#"):
            inside = bool(re.match(r"^#{2,3}\s*(边界|Boundaries?)\s*$", ln.strip(), re.I))
        elif inside:
            fence.add(i)
    mask = boundary_mask(app, lang)
    # display：这些行给他看的那句（MC2，同 claims 的 display）；行号仍按原文，删的时候端上传原文
    display = {str(i): mask if i in fence else _folded(display_text(text.strip().lstrip("-*+ ").strip(), lang)) for i, text in lines
               if text.strip() and not text.lstrip().startswith(("#", "<!--"))}
    return {"hash": snap["hash"], "lines": [i for i, _ in lines], "display": display}



# ---------- memory.list：记忆页要显示的结构化内容（端上不再自己拆 markdown） ----------
# 下面是解析 Core 自己写的 USER.md / MEMORY.md 的固定格式（# 标题、列表符号、<!-- 注释 -->、括号模板说明），属于协议解析，不是理解自然语言。
_COMMENT = re.compile(r"<!--[\s\S]*?-->")
_EMPTY_LABEL = re.compile(r"^(?:[-*+]\s+)?[^#:：\s][^:：]{0,24}[:：]\s*\Z")  # 模板里没填的「标签：」行
_AVATAR = re.compile(r"^(?:[-*+]\s+)?(?:头像|avatar)\s*[:：]", re.I)  # 头像行（网址，设置账号卡已显示成图）
_LIST_START = re.compile(r"^(?:[-*+]\s|\d+[.)]\s)")
_H2 = re.compile(r"^#{2,}\s")
_RULE = re.compile(r"^[-*_]{3,}\Z")
_NOTE = re.compile(r"^[（(][^）)]*[）)]\Z")


def _template_note(s: str) -> bool:
    return bool(_NOTE.match(s.strip()))


def profile_body(text: str) -> str:
    """「关于你」正文：去第一行 # 标题、注释、括号说明、空的「标签：」行、头像行，再去掉下面没内容的小标题；什么都不剩 → 空。"""
    lines = re.sub(r"^\s*#\s[^\n]*\n?", "", _COMMENT.sub("", text), count=1).split("\n")

    def nxt(i: int) -> str:
        return next((x.strip() for x in lines[i + 1:] if x.strip()), "")

    kept = []
    interests = False
    for i, ln in enumerate(lines):
        s = ln.strip()
        if _template_note(s) or _AVATAR.match(s):
            continue
        if _EMPTY_LABEL.match(s) and not _LIST_START.match(nxt(i)):  # 后面跟着列表的「标签：」是引子，保留
            continue
        if re.match(r"^#+\s", s):
            interests = s.lstrip("#").strip() in ("他在意的事", "你在意的事")
            if interests:
                ln = ln.replace("他在意的事", "你在意的事")
        elif interests:  # 只处理模板小节内的同名标签，保留列表符号和正文原话
            label = re.match(r"^(\s*(?:(?:[-*+]|\d+[.)])\s+)?)[他你]在意的事\s*[:：]\s*(.*)$", ln)
            if label:
                if not label[2]:
                    continue
                ln = label[1] + label[2]
        kept.append(ln)
    out: list[str] = []  # 倒着走：小标题下面直到下一个同级或更高标题都没有正文就丢掉
    has = False
    for ln in reversed(kept):
        s = ln.strip()
        if _H2.match(s):
            if not has:
                continue
            has = False
        elif s:
            has = True
        out.insert(0, ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def _clean_entry(s: str) -> str:
    s = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", s.strip())
    return re.sub(r"^\[[a-z_]+\]\s*", "", s, flags=re.I).strip()


def file_entries(text: str) -> list[dict]:
    """长期记忆条目：MEMORY.md 每个非空、非标题、非注释、非模板说明的行（行号从 1 起，按 \\n 分行）；## 小节名当标签。"""
    out, section, in_comment = [], "", False
    for i, ln in enumerate(text.split("\n")):
        s = ln.strip()
        if in_comment:
            if "-->" in s:
                in_comment = False
            continue
        if s.startswith("<!--"):
            if "-->" not in s:
                in_comment = True
            continue
        if _H2.match(s):
            section = re.sub(r"^#+\s*", "", s)
            continue
        if not s or s.startswith("#") or _template_note(s) or _RULE.match(s):
            continue
        t = _clean_entry(s)
        if t:
            out.append({"line": i + 1, "raw": s, "text": t, "section": section})
    return out


def memory_list(app: "App") -> dict:
    """记忆页的结构化内容：profile = 「关于你」正文与是否为空；entries = MEMORY.md 的条目，orphan 表示没被任何 claim 收录（页上列在「其他」里的），
    orphan 条目的 text 已是给他看的那句（不露路径、接口名，边界一节只给通用的一句）；hash 是这版 MEMORY.md 的哈希，删一行时当 base_hash。"""
    snap = snapshot(app, "MEMORY.md")
    un = unclaimed_lines(app, snap)
    orphan, shown = set(un["lines"]), un["display"]
    entries = []
    for e in file_entries(snap["content"]):
        o = e["line"] in orphan
        entries.append({**e, "text": shown.get(str(e["line"])) or display_brand(e["text"]), "orphan": o})
    body = display_brand(profile_body(snapshot(app, "USER.md")["content"]))
    ay = app.about_you.get()  # AI 每天写的那段，和用户手写的 profile 分开：{text, updated_at, auto, sentences}
    return {"hash": snap["hash"], "profile": {"text": body, "empty": not body}, "about": ay, "entries": entries}


def _lines_like(app: "App", text: str, *, target: str | None = None, strict: bool = False) -> list[tuple[str, int]]:
    """MEMORY.md / USER.md 里和这条 claim 字面重合度 ≥ forget.claim_overlap 的条目行 (rel, 行号 1 起)。
    USER.md 第一个 ## 之前的「标签：值」行（称呼、名字、时区…）是他亲口定的或进门时填的：只有说的就是这一项的条目
    （target=user、值整段出现在条目里）才算对得上，不按重合度——短短一行「称呼：xx」会被任何提到 xx 的长句包住。
    strict（后台复核）：标签行一律不碰，重合度按两边里长的那边算。"""
    from .forget import _LABEL, pol
    from ..base.textsim import overlap
    from .memory import comment_lines

    thr = pol("forget.claim_overlap", 0.5)
    key = _entry_key(text)
    hits = []
    for rel in ("MEMORY.md", "USER.md"):
        lines = app.ws.read(rel).splitlines()
        notes = comment_lines(lines)
        first_sec = next((i for i, ln in enumerate(lines, 1) if ln.startswith("## ")), len(lines) + 1)
        for i, ln in enumerate(lines, 1):
            s = ln.strip()
            if not s or s.startswith(("#", "<!--")) or i in notes:
                continue
            lab = _LABEL.match(s) if rel == "USER.md" and i < first_sec else None
            if lab:
                val = _entry_key(s[len(lab.group(1)):])
                if not strict and val and target == "user" and val in key:
                    hits.append((rel, i))
                continue
            body = s.lstrip("-*+ ")
            if (overlap_both(text, body) if strict else overlap(text, body)) >= thr:
                hits.append((rel, i))
    return hits


def overlap_both(a: str, b: str) -> float:
    """两边都算的重合度：共有的三字组占较长那边的比例（一句短话被长句包住不算对上）。"""
    from ..feeds.ideas import trigrams

    x, y = trigrams(a), trigrams(b)
    return len(x & y) / max(len(x), len(y)) if x and y else 0.0


_SECTION_KIND = ("state", "preference", "fact", "event", "boundary")  # MEMORY.md 五节 → 用户自己写进去的行算哪一类


def _file_entries(app: "App", rel: str, text: str) -> list[tuple[str, str]]:
    """文件里的条目行 [(正文, kind)]：跳过标题、注释、空行；USER.md 第一个 ## 之前的标签行（称呼、名字…）不算——改它们走 naming。"""
    from .memory import comment_lines, section_names

    lines = text.splitlines()
    notes = comment_lines(lines)
    names = section_names(app.memory.lang())
    out, kind, seen_sec = [], "fact", False
    for i, ln in enumerate(lines, 1):
        s = ln.strip()
        if ln.startswith("## "):
            seen_sec = True
            h = ln[3:].strip()
            kind = _SECTION_KIND[names.index(h)] if rel == "MEMORY.md" and h in names else "fact"
            continue
        if not s or s.startswith(("#", "<!--")) or i in notes or (rel == "USER.md" and not seen_sec):
            continue
        out.append((s.lstrip("-*+ ").strip(), kind))
    return [(t, k) for t, k in out if t]


def sync_file_edit(app: "App", rel: str, old: str, new: str) -> dict:
    """记忆页「编辑整份」保存后（G-D13-10）：条目跟着文件走，页上和模型看到的是同一份。按行对比：
    删掉的行 → 对得上它、新文件里又找不到的条目删掉（同「忘掉这条」，算用户纠正）；
    改过的行 → 对得上旧行的条目被新条取代；新写的、改过的行都算用户的（user_said、明说，模型不能取代）。"""
    import difflib

    from ..base.textsim import overlap
    from .forget import pol

    thr = pol("forget.claim_overlap", 0.5)
    a, b = _file_entries(app, rel, old), _file_entries(app, rel, new)
    target = "user" if rel == "USER.md" else "memory"
    rows = [r for r in app.db.all("SELECT * FROM memory_claims WHERE target=? AND text!=''", (target,)) if r["status"] not in HIDDEN_STATUS]
    still = lambda t: any(overlap(t, x) >= thr for x, _ in b)  # noqa: E731
    like = lambda line: [r for r in rows if overlap(r["text"], line) >= thr]  # noqa: E731
    deleted, edited, added = [], [], []
    sm = difflib.SequenceMatcher(a=[t for t, _ in a], b=[t for t, _ in b], autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        olds, news = a[i1:i2], b[j1:j2]
        pairs = list(zip(olds, news)) if op == "replace" else []
        edited += pairs
        deleted += olds[len(pairs):]
        added += news[len(pairs):]
    cols = claim_cols(app)
    out = {"forgotten": 0, "edited": 0, "added": 0}

    def insert(cx, text: str, kind: str, sup: str | None = None) -> str:
        """整份保存里新加 / 改过的一行：走统一的 ClaimRecord（块 3）——来源是这份文件本身、依据是他亲手写的、
        证据指向文件与时间，不再是一条来源 / 原话 / 依据 / 轮次全空的 claim（C3-08）。"""
        rec = ClaimRecord.from_page_line(text, kind, rel, status="kept")
        vals = rec.values(cols)
        if sup:
            vals["supersedes_claim_id"] = sup
        memory_source.add_claim(app.db, vals, cx)
        return rec.claim_id

    known = lambda t: any(_entry_key(r["text"]) == _entry_key(t) for r in rows)  # noqa: E731
    with app.db.write() as cx:
        for line, _ in deleted:
            for r in like(line):
                if still(r["text"]):
                    continue
                record_correction(cx, r, "forget")
                app.memory_review.forget(cx, r["claim_id"])
                memory_source.transition(app.db, r["claim_id"], "forgotten", c=cx, via="memory_file.forget")
                cx.execute("UPDATE memory_claims SET text='', quote='', topic=NULL WHERE claim_id=?", (r["claim_id"],))
                out["forgotten"] += 1
        for (was, _), (line, kind) in edited:
            hit = [r for r in like(was) if _entry_key(r["text"]) != _entry_key(line)]
            cid = insert(cx, line, hit[0]["kind"] if hit else kind, hit[0]["claim_id"] if hit else None)
            for r in hit:
                record_correction(cx, r, "edit")
                memory_source.transition(app.db, r["claim_id"], "superseded", c=cx, via="memory_file.edit")
                app.memory_review.change(cx, r, "superseded", line, other=cid)
            out["edited"] += 1
        for line, kind in added:
            if not known(line):
                insert(cx, line, kind)
                out["added"] += 1
            else:  # 他亲手把一条只在条目库里的写回了文件：这条现在在常用页里了
                same = [r for r in rows if _entry_key(r["text"]) == _entry_key(line)]
                if len(same) == 1 and same[0]["status"] == "demoted":  # 唯一命中、而且确实是只在条目库里那条：升格（A17-003）
                    memory_source.transition(app.db, same[0]["claim_id"], "kept", c=cx, via="memory_file.rewrite")
    return out


def put_guard(current: str, incoming: str) -> None:
    """整份保存的守卫（M-08 登记表里的 memory.files.put）：只拦这次新加进来的行，命中就整份不写。
    文件里原来就有一行（升级前写下的）不挡他保存——否则这份文件以后谁都存不下去。"""
    if new_hits(current, incoming, surface="memory.files.put"):
        raise RpcError("secret_rejected", "这里不存密码、验证码、密钥、证件号、卡号这类内容：新加的那行先去掉再保存")


def clean_text(p: dict) -> str:
    """改条目的文字：空、超长 → bad_request；疑似密码 / 验证码 / 密钥 / 证件号 / 卡号 → secret_rejected。
    判定走登记表里的 memory.claims.update（mem/memory_guard.py），和整份保存、别再提读同一份口径。"""
    text = str(p.get("text") or "").strip().replace("\n", " ")
    if not text:
        raise ValueError("text 不能为空")
    if len(text) > 500:
        raise ValueError("text 太长（最多 500 字）")
    if secret_sweep((text,), surface="memory.claims.update", dry_run=False)["hit"]:  # 单独的错误码：客户端按它显示本地文案（中英），不吞成“没能保存”
        raise RpcError("secret_rejected", "这里不存密码、验证码、密钥、证件号、卡号这类内容")
    return text


def label_guard(label: str, cap: int) -> str:
    """边界短标签的守卫（memory.claims.label）：太长 → bad_request，像密钥 / 验证码 → secret_rejected。"""
    label = str(label or "").strip().replace("\n", " ")
    if len(label) > cap:
        raise ValueError("标签太长")
    if label and secret_sweep((label,), surface="memory.claims.label", dry_run=False)["hit"]:
        raise RpcError("secret_rejected", "这里不存密码、验证码、密钥、证件号、卡号这类内容")
    return label


def mute_guard(text: str) -> None:
    """「别再提」写进边界那一行的文字（memory.claims.mute）再过一遍：文字来自 claim，进来时已经过判定，这里防的是拼接。"""
    if secret_sweep((text,), surface="memory.claims.mute", dry_run=False)["hit"]:
        raise RpcError("secret_rejected", "这里不存密码、验证码、密钥、证件号、卡号这类内容")


def claim_of(app: "App", cid: str) -> dict:
    r = app.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (cid,))
    if not r or r["status"] in HIDDEN_STATUS or not r["text"]:
        raise RpcError("not_found", "这条记忆已经不在了")
    return r


def changed_files(app: "App", rels: set[str], n: int = 1) -> None:
    for rel in sorted(rels):
        files_changed(app, rel)
    app.memory.reindex()
    app.bus.emit(MEMORY_UPDATED, {"page": n})


def _remove_lines(rel: str, nums: dict[int, str]) -> "mc.FileIntent":
    """「删掉这几行」的文件意图：段内再按原行号核一遍原文（行号被别人的改动挪过就整笔拒绝，不按旧行号删新内容）。
    命中的行整行删掉，「标签：值」行连标签一起删——标签里可能就写着要忘的那个词（G05-F4，同 forget._scrub_file）。"""
    def edit(latest: str) -> str:
        lines = latest.splitlines()
        if any(i > len(lines) or lines[i - 1] != ln for i, ln in nums.items()):
            raise mc.Refused("snapshot_changed", rel)
        return "\n".join([ln for i, ln in enumerate(lines, 1) if i not in nums]).rstrip() + "\n"

    return mc.FileIntent(rel, transform=edit)


def forget_claim(app: "App", cid: str, correction: bool = True) -> dict:
    """删一条记忆页条目（memory.forget 带 claim_id 与整批撤销导入 / 整源删除共用的普通函数）。"""
    r = claim_of(app, cid)
    with app.db.write() as cx:
        if correction:  # 删了一条推断：同 origin 同主题以后只当推测、置信度封顶（C0 §4.3 纠正回写）；整源删除（sources.forget）不算纠正
            record_correction(cx, r, "forget")
        app.memory_review.forget(cx, cid)  # 它的证据和变化记录一起删
    hits = _lines_like(app, r["text"], target=r.get("target"))
    by: dict[str, set[int]] = {}
    for rel, i in hits:
        by.setdefault(rel, set()).add(i)
    with mc.batch(app) as ver:  # 条目行 + 连带撤掉的那几行：一段攒完按字节记一版（cascade 自己那段另记一版）
        for rel, nums in by.items():
            app.forget._scrub_file(rel, nums)[0]
        c = app.forget.cascade("MEMORY.md", r["text"])  # 重合的 claim（含本条与取代链）撤回、日记同句删、来源消息进围栏
        if not c["claims"]:  # 文字太短没够上重合度：至少撤回本条
            with app.db.write() as cx:  # 状态走迁移机（forgotten 是终点），正文与主题在同一个事务里清
                memory_source.transition(app.db, cid, "forgotten", c=cx, via="memory_page.forget")
                cx.execute("UPDATE memory_claims SET text='', quote='', topic=NULL WHERE claim_id=?", (cid,))
        ver.record("client: forget claim")
    set_boundary_label(app, cid, None)
    n = 1 + len(hits) + c["diary_lines"]
    changed_files(app, set(by), n)
    return {"forgotten": n}


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError, need

    def cascade_forget(rel: str, text: str) -> dict:
        return app.forget.cascade(rel, text)

    async def files_get(p, conn):
        need(p, "name")
        return snapshot(app, _rel(p["name"]))

    async def memory_list_(p, conn):
        from . import memory_ops

        r = await memory_ops.run(app, lambda _p, _c: memory_list(app), {}, conn)  # 读也走记忆操作线程：和写入串行，读到的是一致的一版
        return {"hash": r["hash"], "profile": r["profile"], "about": r["about"], "entries": r["entries"]}

    async def about_set(p, conn):
        from . import memory_ops

        need(p, "auto")
        g = await memory_ops.run(app, lambda _p, _c: app.about_you.set_auto(bool(p["auto"])), {}, conn)
        return {"text": g["text"], "updated_at": g["updated_at"], "auto": g["auto"], "sentences": g["sentences"]}

    async def about_clear(p, conn):
        from . import memory_ops

        g = await memory_ops.run(app, lambda _p, _c: app.about_you.clear(), {}, conn)
        return {"text": g["text"], "updated_at": g["updated_at"], "auto": g["auto"], "sentences": g["sentences"]}

    async def files_put_(p, conn):
        """用户保存一份记忆文件：进入本次工作时的代跟着它走——在记忆操作线程里排队期间库可能被整份换掉，
        最终提交段里重新核对，旧代（换之前算的内容）不许落到新数据上。"""
        entry_epoch = admission.token(admission.MEMORY)
        return await memory_ops.run(app, files_put, p, conn, entry_epoch)

    def files_put(p, conn, entry_epoch: int | None = None):
        need(p, "name")
        rel = _rel(p["name"])
        if not isinstance(p.get("content"), str):
            raise ValueError("content 必须是字符串")
        cur = snapshot(app, rel)
        if p.get("base_hash") and p["base_hash"] != cur["hash"]:
            raise RpcError("conflict", "这份内容刚刚被改过了")
        if cur["content"] == p["content"]:
            return {k: v for k, v in cur.items() if k != "content"}
        # M-08：记忆页整份保存以前是唯一没过密钥兜底的写入面（判定与放行口径见 put_guard）
        put_guard(cur["content"], p["content"])

        def derive(cx, section):
            # 条目跟着文件走：旧内容是段内读到的这一份（不是锁外快照），文件和 claim 派生同在一个事务里
            if rel in ("MEMORY.md", "USER.md"):
                old = section.read(rel)
                if old != p["content"]:
                    sync_file_edit(app, rel, old, p["content"])

        # base_hash 的校验和写在同一段里：段外那次比较只用来给出同样的 conflict 文案，算数的是段内的 CAS。
        # 明确的强制覆盖（不带 base_hash）照旧接受，不受当前内容限制。
        # epoch=entry_epoch：进段时核这一笔是按哪一代记忆文件算的。数据操作换过这块资源之后，旧代的意图不落新数据（段内判，段外不算数）。
        res = mc.commit(app, mc.Change(why=f"files.put {rel}", derive=derive, msg=f"client: edit {rel}",
                                       files=[mc.FileIntent(rel, after=p["content"], expect_hash=cur["hash"] if p.get("base_hash") else None)],
                                       epoch=entry_epoch))
        if not res.ok:
            if res.outcome == "replaced":
                why = "数据刚被整份换过，这份保存是按换之前的内容算的：重新打开再保存" if res.detail.get("stale_epoch") \
                    else "正在换数据，这一份还没保存：换完之后再存一次"
                raise RpcError("busy" if not res.detail.get("stale_epoch") else "conflict", why)
            raise RpcError("conflict", "这份内容刚刚被改过了")
        mc.record(app, res, f"client: edit {rel}")  # 这一版段内已按落下的字节交出去，这里只等它记完
        if rel in ("MEMORY.md", "USER.md"):
            app.portrait.clear()  # 画像与「关于你」的 AI 段（clear 内部调 about_you.drop_text）作废等重写；他手写的 USER.md 不动
        app.memory.reindex()
        if rel == "IDENTITY.md":
            app.persona.check_identity()
        files_changed(app, rel)
        return {k: v for k, v in snapshot(app, rel).items() if k != "content"}

    def forget(p, conn):
        """删一行：line 是 1 起的行号，text 是界面上看到的那行原文。base_hash 对得上按行号删；
        对不上（agent 刚改过）而 text 在文件里恰好出现一次，就删那一行；否则 conflict。
        带 claim_id（记忆页条目，G5）时改为删这条 claim：MEMORY.md / USER.md 里对应的行一并删，再走同样的连带撤回。"""
        if p.get("claim_id"):
            return forget_claim(app, str(p["claim_id"]), correction=p.get("correction", True) is not False)
        need(p, "file", "line")
        rel = _rel(p["file"])
        if rel not in ("MEMORY.md", "USER.md"):
            raise ValueError("只能删长期记忆或画像里的条目")
        cur = snapshot(app, rel)
        lines = cur["content"].split("\n")
        # 比对时两边都去掉行首列表符号：界面传的可能已去掉行首 "- "
        norm = lambda s: str(s or "").strip().lstrip("-*+ ").strip()  # noqa: E731
        want = norm(p.get("text"))
        idx = int(p["line"]) - 1
        ok = 0 <= idx < len(lines) and (not want or norm(lines[idx]) == want)
        if not ok or (p.get("base_hash") and p["base_hash"] != cur["hash"]):
            hits = [i for i, ln in enumerate(lines) if want and norm(ln) == want]
            if len(hits) != 1:
                raise RpcError("conflict", "这条记忆刚刚被改过了")
            idx = hits[0]
        if lines[idx].lstrip().startswith("#"):
            raise ValueError("这一行不是记忆条目")
        # 删哪一行在提交段里按最新内容再认一次（行号被后台整理挪过就按原文重新定位，仍找不到才算 conflict），
        # 不再拿锁外读到的整份旧内容覆盖回去。
        idx0, want0 = idx, want

        def drop(latest: str) -> str:
            ls = latest.split("\n")
            at = idx0 if 0 <= idx0 < len(ls) and (not want0 or norm(ls[idx0]) == want0) else None
            if at is None:
                found = [j for j, ln in enumerate(ls) if want0 and norm(ln) == want0]
                if len(found) != 1:
                    raise mc.Refused("conflict", "这条记忆刚刚被改过了")
                at = found[0]
            if ls[at].lstrip().startswith("#"):
                raise mc.Refused("bad_line", "这一行不是记忆条目")
            from .forget import _LABEL

            box["old"] = ls[at]
            lab = _LABEL.match(ls[at].strip()) if rel == "USER.md" else None
            if lab:  # USER.md 的“标签：值”行只清值、保留标签（M-PIPE-10，同 forget._scrub_file）
                ls[at] = lab.group(1)
            else:
                ls.pop(at)
            box["removed"] = ls  # 记下改成的样子（cascade 用的是被去掉的那一行原文）
            return "\n".join(ls)

        box: dict[str, object] = {}
        res = mc.commit(app, mc.Change(why=f"forget line {rel}", msg=f"client: forget {rel}:{idx + 1}",
                                       files=[mc.FileIntent(rel, transform=drop)]))
        if not res.ok:
            if res.outcome == "bad_line":
                raise ValueError("这一行不是记忆条目")
            raise RpcError("conflict", "这条记忆刚刚被改过了")
        mc.record(app, res, f"client: forget {rel}:{idx + 1}")
        if rel == "MEMORY.md":
            app.memory.reindex_files({rel})
        else:  # USER.md 不在 reindex_files 支持的文件里
            app.memory.reindex()
        c = cascade_forget(rel, str(box.get("old") or lines[idx]))  # 连带撤回 claim、删日记同句、来源消息进遗忘围栏（B:memory-design M-FGT-10）
        app.portrait.clear()  # 画像可能改写了被删条目，不能按字面匹配判断是否相关
        files_changed(app, rel)
        app.bus.emit(MEMORY_UPDATED, {"forgotten": 1 + c["claims"] + c["diary_lines"]})
        return {k: v for k, v in snapshot(app, rel).items() if k != "content"}

    # ---------- 记忆页条目（G5）----------
    def claim(cid: str) -> dict:
        return claim_of(app, cid)

    def changed(rels: set[str], n: int = 1) -> None:
        changed_files(app, rels, n)

    def supersede(old: dict, kind: str, text: str, status: str = "kept") -> str:
        """新建一条取代旧条的 claim（保留原话、来源、首次时间、到期日），旧条标 superseded。用户在记忆页亲手改的算明说（explicit=1、confidence=1）。
        status：文件里已经原地改好 = kept；没改到文件 = accepted，下次整理并进 MEMORY.md / USER.md（G1 OPEN 状态）。"""
        cols = claim_cols(app)
        # 依据链整条继承（source / quote / source_message_id / source_ref / observed_at / basis / evidence / turn_ref，C3-09）：
        # 以前手抄了一份列表，basis / evidence / turn_ref 不在里面，他改过的记忆从此失去「工具确认过」与截图出处
        rec = ClaimRecord.from_claim(old, text=text, kind=kind, status=status)
        new = rec.claim_id
        with app.db.write() as c:
            memory_source.add_claim(app.db, rec.values(cols), c)
            if old.get("status") == "stuck":  # M-07：他在记忆页改了一条「待整理」= 解开了（新条是 accepted，下一轮整理重并）；旧条上留下原因
                memory_source.transition(app.db, old["claim_id"], "superseded", c=c, via="memory_page.edit.stuck", last_error="unstuck:edited")
            else:
                memory_source.transition(app.db, old["claim_id"], "superseded", c=c, via="memory_page.edit")
        set_boundary_label(app, new, None, old=old["claim_id"])
        return new

    def page(p, conn):
        """记忆页，按需取：sections 点名要哪些块（五节 recent/preference/fact/ongoing/boundary，加 portrait / retracted / changes / unclaimed），
        不传时只回画像 + 第一节。每节 limit 条（默认 PAGE_LIMIT）+ next_cursor / total；cursor 只在点名单独一节时用（上一页的 next_cursor）。
        同来源分组（groups）按这一页内的条目算。count 始终是全部节的总条数，totals 是每节的总条数。"""
        names = p.get("sections")
        if names is None:
            names = ["portrait", SECTIONS[0]]
        if not isinstance(names, list) or not all(isinstance(n, str) and n in PAGE_BLOCKS for n in names):
            raise RpcError("bad_request", "sections 取 " + " / ".join(PAGE_BLOCKS))
        limit, cursor = p.get("limit", PAGE_LIMIT), p.get("cursor")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= PAGE_LIMIT_MAX:
            raise RpcError("bad_request", f"limit 取 1–{PAGE_LIMIT_MAX}")
        if cursor is not None:
            if not (isinstance(cursor, str) and cursor.isdigit()):
                raise RpcError("bad_request", "cursor 用上一页返回的 next_cursor")
            if len([n for n in names if n in SECTIONS]) != 1:
                raise RpcError("bad_request", "cursor 一次只翻一节")
        items = page_items(app)
        out: dict = {"count": sum(len(v) for v in items.values()), "totals": {k: len(v) for k, v in items.items()}}  # totals：每节总条数（没点名的节也有，端上据此决定显示哪几节）
        if "portrait" in names:
            out["portrait"] = page_portrait(app)
        secs = []
        for k in SECTIONS:
            if k not in names:
                continue
            v, start = items[k], int(cursor or 0)
            rows = v[start:start + limit]
            secs.append({"key": k, "items": rows, "groups": page_groups(rows), "total": len(v), "next_cursor": str(start + limit) if start + limit < len(v) else None})
        out["sections"] = secs
        if "unclaimed" in names:
            out["unclaimed"] = unclaimed_lines(app)
        if "retracted" in names:
            out["retracted"] = retracted_items(app)
        if "changes" in names:
            out["changes"] = app.memory_review.changes_view()
        return out

    def retract(p, conn):
        """撤回（MC1）：scope=claim 只撤这一条；scope=source 连带撤回和它同一轮派生的记忆（他自己的原话除外）。正文保留，memory.restore 可恢复。"""
        from .memory_source import derived, retract as do_retract, turn_input

        need(p, "claim_id")
        r = claim(str(p["claim_id"]))
        ids = [r["claim_id"]]
        if p.get("scope") == "source":
            turn = r.get("turn_ref")
            if not turn and r.get("source_message_id"):
                inp = turn_input(app, r["source_message_id"])
                turn = inp["message_id"] if inp else None
            ids += derived(app, turn) if turn else []
        n = do_retract(app, ids, str(p.get("reason") or "memory_page"))
        return {"retracted": n}

    def claims_close(p, conn):
        """不用记着了：这件事了结了。正文留着、能在「已撤回」里恢复，不进遗忘围栏（memory_source.close）。边界不在这里关。"""
        from .memory_source import close as do_close

        need(p, "claim_id")
        r = claim(str(p["claim_id"]))
        if r["kind"] == "boundary":
            raise RpcError("bad_request", "边界不能这样关")
        return {"closed": do_close(app, [r["claim_id"]])}

    def restore(p, conn):
        from .memory_source import restore as do_restore

        need(p, "claim_id")
        try:
            return do_restore(app, str(p["claim_id"]))
        except KeyError:
            raise RpcError("not_found", "这条记忆不在撤回列表里") from None

    def claims_update(p, conn):
        """改一条：新 claim 取代旧条；MEMORY.md / USER.md 里恰好一行对得上就原地换成新文字（多行或没有就不动文件，等下次整理）。"""
        need(p, "claim_id", "text")
        r, text = claim(str(p["claim_id"])), clean_text(p)
        if text == r["text"]:
            return {"claim_id": r["claim_id"]}
        hits = _lines_like(app, r["text"], target=r.get("target"))
        box: dict[str, str] = {}

        def do_supersede(status: str) -> None:
            box["new"] = supersede(r, r["kind"], text, status)
            with app.db.write() as cx:
                record_correction(cx, r, "edit")

        rels: set[str] = set()
        done = False
        if len(hits) == 1:  # 文件里恰好一行对得上：换成新文字（行还在不在、还是不是这一条，段内按最新内容核）
            rel, i = hits[0]

            def replace(latest: str) -> str:
                from ..base.textsim import overlap
                from .forget import pol

                ls = latest.split("\n")
                body = ls[i - 1].strip().lstrip("-*+ ").strip() if i - 1 < len(ls) else ""
                if not body or overlap(r["text"], body) < pol("forget.claim_overlap", 0.5):
                    raise mc.Refused("snapshot_changed", rel)  # 那一行已经被别人改了：不把旧说法盖回去
                m = re.match(r"^(\s*[-*+]\s+)", ls[i - 1])
                ls[i - 1] = (m.group(1) if m else "- ") + text
                return "\n".join(ls)

            res = mc.commit(app, mc.Change(why=f"claims.update {rel}", msg=f"client: edit memory {rel}:{i}",
                                           files=[mc.FileIntent(rel, transform=replace)], derive=lambda cx, s: do_supersede("kept")))
            done = res.ok
            if done:
                rels.add(rel)
                mc.record(app, res, f"client: edit memory {rel}:{i}")
        if not done:  # 没对上文件（或段内发现那行变了）：条目照改，文件留给下次整理并入
            do_supersede("accepted")
        app.portrait.clear()  # 旧文字可能还在画像里，作废重写；先清除再通知客户端重拉
        changed(rels)
        return {"claim_id": box["new"]}

    def claims_confirm(p, conn):
        """记忆页「对，是这样」：推断升级为用户确认（user_said、confidence=1、不再是推测）；可顺带改 kind（推测「在关注西藏旅行」→ 他确认是计划 = commitment）。
        原文和来源不变，取代旧条；文件里那行不动，下次整理照新条并入。"""
        need(p, "claim_id")
        r = claim(str(p["claim_id"]))
        kind = str(p.get("kind") or r["kind"])
        if kind not in NOTE_KINDS:
            raise ValueError(f"kind 只能是 {' / '.join(NOTE_KINDS)}")
        # 早退只在「这条本来就已经是他明说的长期记忆」上成立（A17-003）：来源分级是「他人 / 临时未证实」的那条，
        # 点了「对，是这样」本身就是要把它升格——早退的话它照旧 demoted + 短到期日，整理时也进不了 MEMORY.md
        if r.get("origin") == "user_said" and kind == r["kind"] and r.get("provenance") != "transient_third_party":
            return {"claim_id": r["claim_id"]}
        hits = _lines_like(app, r["text"], target=r.get("target"))
        new = supersede(r, kind, r["text"], "kept" if len(hits) == 1 and kind == r["kind"] else "accepted")
        changed(set())
        return {"claim_id": new}

    def claims_mute(p, conn):
        """别再提：转成 boundary claim（原文前加 page.mute_prefix），原节里对应的行删掉，边界一节加一行。已经是边界的不变。"""
        from .memory import pol as mpol

        need(p, "claim_id")
        r = claim(str(p["claim_id"]))
        if r["kind"] == "boundary":
            return {"claim_id": r["claim_id"]}
        lang = app.memory.lang()
        prefix = mpol("page.mute_prefix", {}).get(lang) or ("别主动提：" if lang == "zh" else "Don't bring up: ")
        text = prefix + r["text"]
        mute_guard(text)  # M-08：写进边界那一行的文字同样过一遍
        box: dict[str, str] = {}

        def derive(cx, section):
            box["new"] = supersede(r, "boundary", text)

        hits = _lines_like(app, r["text"], target=r.get("target"))
        by: dict[str, dict[int, str]] = {}
        for rel, i in hits:
            by.setdefault(rel, {})[i] = app.ws.read(rel).splitlines()[i - 1]
        files: list[mc.FileIntent] = []
        for rel, nums in by.items():
            files.append(_remove_lines(rel, nums))  # 别再提和遗忘同一条规则：整行删（G05-F4）

        def prepend_boundary(latest: str) -> str:
            md = latest or "# MEMORY\n"
            lines = md.rstrip("\n").split("\n")
            head = next((i for i, ln in enumerate(lines) if re.match(r"^#{2,3}\s*(边界|Boundaries?)\s*$", ln.strip(), re.I)), None)
            if head is None:
                lines += ["", BOUNDARY_HEAD.get(lang, BOUNDARY_HEAD["zh"]), f"- {text}"]
            else:
                end = next((i for i in range(head + 1, len(lines)) if lines[i].startswith("#")), len(lines))
                while end > head + 1 and not lines[end - 1].strip():
                    end -= 1
                lines.insert(end, f"- {text}")
            return "\n".join(lines) + "\n"

        if "MEMORY.md" in by:  # 同一份文件里先删旧行再加边界行：一次算完，不来回写两趟
            nums = by.pop("MEMORY.md")
            files = [f for f in files if f.rel != "MEMORY.md"]
            files.append(mc.FileIntent("MEMORY.md", transform=lambda latest: prepend_boundary(_remove_lines("MEMORY.md", nums).transform(latest))))
        else:
            files.append(mc.FileIntent("MEMORY.md", transform=prepend_boundary))
        res = mc.commit(app, mc.Change(why="claims.mute", files=files, derive=derive, msg="client: mute memory"))
        if not res.ok:
            raise RpcError("conflict", "这条记忆刚刚被改过了")
        mc.record(app, res, "client: mute memory")
        app.portrait.clear()
        changed(set(by) | {"MEMORY.md"})
        return {"claim_id": box["new"]}

    def claims_label(p, conn):
        """给一条边界起个只有自己看得懂的短标签（记忆页显示它，不显示原文）；label 为空恢复通用的那句。"""
        from .memory import pol as mpol

        need(p, "claim_id")
        r = claim(str(p["claim_id"]))
        if r["kind"] != "boundary":
            raise ValueError("只有边界能起标签")
        label = label_guard(p.get("label"), int(mpol("page.boundary_label_max", 20)))
        set_boundary_label(app, r["claim_id"], label or None)
        changed(set())
        return {"claim_id": r["claim_id"], "label": label}

    async def topics_list(p, conn):
        return app.forget.blocked()

    def topics_unblock(p, conn):
        """记忆页「不再记的话题」解除一行（label，T-097）；老调用按说法（terms）解除"""
        from ..base.rpc_base import RpcError

        if p.get("label"):
            try:
                return app.forget.unblock_topic(str(p["label"]))
            except KeyError:
                raise RpcError("not_found", "这个话题已经不在了") from None
        need(p, "terms")
        return app.forget.unblock([str(x) for x in p["terms"]])

    def topics_undo(p, conn):
        """「已解除「X」」后的「撤销」：只能放回刚解除（10 分钟内）的那一行，不能在这里新增"""
        from ..base.rpc_base import RpcError

        need(p, "label")
        try:
            return app.forget.undo_unblock(str(p["label"]))
        except KeyError:
            raise RpcError("not_found", "撤销不了：这一行解除得太久了") from None

    def card_decide(p, conn):
        """「忘掉 X」预览卡上的按钮（T-097）：decision = forget（忘掉）/ cancel（不忘了）/ retry（失败后重试）"""
        from ..tasking import forget_card
        from ..base.rpc_base import RpcError

        need(p, "presentation_id", "decision")
        node = (getattr(conn, "who", None) or {}).get("node_id") if conn is not None else None
        try:
            if p["decision"] == "retry":
                st = forget_card.retry(app, str(p["presentation_id"]), node)
            elif p["decision"] in ("forget", "cancel"):
                st = forget_card.decide(app, str(p["presentation_id"]), p["decision"], node)
            else:
                raise RpcError("bad_request", "decision 只能是 forget / cancel / retry")
        except KeyError:
            raise RpcError("not_found", "没有这张遗忘卡") from None
        except ValueError as e:
            if str(e) != "not_pending":
                raise
            cur = app.presentations.get(str(p["presentation_id"]))
            raise RpcError("not_pending", (cur["state"] or {}).get("status") or cur["data"].get("status") or "") from None
        if st.get("status") in ("forgotten", "residue"):
            changed({"MEMORY.md", "USER.md"}, 1)
        return {"presentation_id": p["presentation_id"], "state": st}

    from . import memory_ops

    def off(fn):
        """同步的那几个放进记忆操作线程（memory_ops.py）：连带清理、版本库提交、重建索引都不占事件循环。"""
        async def run(p, conn):
            return await memory_ops.run(app, fn, p, conn)
        return run

    return [
        Route("memory.list", memory_list_, owner="U10-memory", kind="read"),
        Route("memory.about.set", about_set, owner="U10-memory", kind="write"),
        Route("memory.about.clear", about_clear, owner="U10-memory", kind="write"),
        Route("memory.topics.blocked", topics_list, owner="U10-memory", kind="read"),
        Route("memory.topics.unblock", off(topics_unblock), owner="U10-memory", kind="write"),
            Route("memory.topics.undo", off(topics_undo), owner="U10-memory", kind="write"),
            Route("forget.card.decide", off(card_decide), owner="U10-memory", kind="write"),
            Route("memory.files.get", files_get, owner="U10-memory", kind="read"),
            Route("memory.files.put", files_put_, owner="U10-memory", kind="write"),
            Route("memory.forget", off(forget), owner="U10-memory", kind="write"),
            Route("memory.page", off(page), owner="U10-memory", kind="read", shrink="limit"),
            Route("memory.claims.update", off(claims_update), owner="U10-memory", kind="write"),
            Route("memory.claims.mute", off(claims_mute), owner="U10-memory", kind="write"),
            Route("memory.claims.confirm", off(claims_confirm), owner="U10-memory", kind="write"),
            Route("memory.claims.label", off(claims_label), owner="U10-memory", kind="write"),
            Route("memory.claims.close", off(claims_close), owner="U10-memory", kind="write"),
            Route("memory.retract", off(retract), owner="U10-memory", kind="write"),
            Route("memory.restore", off(restore), owner="U10-memory", kind="write")]
