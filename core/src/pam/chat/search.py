# 应用内搜索（A1:app-search，规格 pam-muse-ref/specs/app-search.md §4）：一个 search RPC 查聊天、旁聊、动态、点子、目标、产物、记忆，按组返回。
# 索引：messages/units/ideas/goals 用 FTS5 trigram 外部内容表（db.py 触发器同步），≥3 字的词走 MATCH，<3 字走 LIKE；记忆和记忆页读同一份数据（memory.page、人物页）。
# 用法：app.search.query("咖啡 周末", types=["chat"], limit=5, offset=0)；RPC 见 routes（proto/CONTRACT.md `search`）。
from __future__ import annotations

import asyncio
import re
import unicodedata
from typing import TYPE_CHECKING

import json

from ..works.artifacts import is_text, mime_of, read_text_capped, type_of
from .presentations import strip_tokens
from ..store.session_tags import untagged_sql
from ..base.rpc_base import Route
from ..base.timeconv import ms
from ..store.db import esc_like

if TYPE_CHECKING:
    from ..app import App
    from ..store.workspace import Workspace
    from ..conf.config import Config
    from ..store.db import DB

TYPES = ("chat", "side", "feed", "idea", "goal", "artifact", "memory")  # 返回顺序（S07）
DEFAULT_LIMIT, MAX_LIMIT = 5, 50
MAX_TERMS, MAX_TERM_LEN, MAX_QUERY = 8, 32, 100
SNIPPET_LEN, SNIPPET_BEFORE = 120, 12
ARTIFACT_READ = 64 * 1024
SESSION_KINDS = ("main", "side", "feed", "goal")  # 同 sessions.LIST_KINDS；idea/task/subagent 等不列的会话不搜
SEARCH_KIND = {"main": "main", "side": "side", "feed": "discuss", "goal": "side"}
FEED_EDITIONS = 3 * 5  # 同 feed.list（feed.show(days=3) 取最近 15 期）：页面上看不到的旧帖不搜，点了才落得到
INDEX_FLAG = "search_index_v1"
FTS_TABLES = ("messages_fts", "units_fts", "ideas_fts", "goals_fts")

_QUOTE = re.compile(r"\A(?:[ \t]*>[^\n]*\n)+\s*")  # 用户消息开头的引用块（同 sidechat._QUOTE），不参与匹配
_BREAK = re.compile(r"<message_break\s*/?>", re.I)
_INTERNAL_JOB_REF = re.compile(
    r"(?:\(\s*job[\s_-]*id\s*(?:[:：=]\s*)?(?:arbg(?:_[A-Za-z0-9]+){2,}|arbg\d{4}[0-9a-f]{12,}|job_[0-9a-f]{8,}|job[0-9a-f]{12,})\s*\)"
    r"|（\s*job[\s_-]*id\s*(?:[:：=]\s*)?(?:arbg(?:_[A-Za-z0-9]+){2,}|arbg\d{4}[0-9a-f]{12,}|job_[0-9a-f]{8,}|job[0-9a-f]{12,})\s*）)", re.I)


def strip_internal_refs(text: str) -> str:
    """只去掉括号内的定时/年报内部 job 引用；普通提到 job_id 的用户正文保留。"""
    return _INTERNAL_JOB_REF.sub("", text or "")


def body_of(role: str, content: str) -> str:
    """参与匹配和摘录的正文：去卡片/回复记号与分段记号；用户消息再去开头引用块。"""
    t = strip_internal_refs(_BREAK.sub("\n", strip_tokens(content)))
    if role == "user" and t.lstrip().startswith(">"):
        t = _QUOTE.sub("", t.lstrip() + "\n", count=1)
    return t.strip()


def norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").lower()


def terms_of(query: str) -> list[str]:
    out: list[str] = []
    for w in norm(query).split():
        w = w[:MAX_TERM_LEN]
        if w and w not in out:
            out.append(w)
    return out[:MAX_TERMS]


CODE = {"zh": "[代码]", "en": "[code]"}  # 摘录里代码块的占位，按 [locale] language（同 web t('[代码]')）


def clean(text: str, lang: str = "zh") -> str:
    """去 markdown 记号、压空白（同 web Chat.tsx quoteOf）。"""
    t = re.sub(r"```[\s\S]*?```", CODE.get(lang, CODE["zh"]), _BREAK.sub(" ", strip_tokens(text or "")))
    t = strip_internal_refs(t)  # 必须在下面去 `_` 之前识别 job_id / arbg_2026_...
    t = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"^\s*(?:[-*+]|\d+\.|>|#+)\s+", "", t, flags=re.M)
    t = re.sub(r"[*_`~]", "", t)
    return re.sub(r"\s+", " ", t).strip()


def _match_position(text: str, terms: list[str]) -> int:
    """NFKC 命中位置映回原文下标；兼容 ﬃ 这类一字扩成多字的字符。"""
    needles = [norm(x) for x in terms if x]
    normalized = norm(text)
    pos = min((p for p in (normalized.find(x) for x in needles) if p >= 0), default=-1)
    if pos < 0 or len(normalized) == len(text):
        return pos
    clusters: list[tuple[int, str]] = []
    for i, char in enumerate(text):
        if clusters and unicodedata.combining(char):
            start, prior = clusters[-1]
            clusters[-1] = (start, prior + char)
        else:
            clusters.append((i, char))
    expanded: list[str] = []
    raw_offsets: list[int] = []
    for start, cluster in clusters:
        part = norm(cluster)
        expanded.append(part)
        raw_offsets.extend([start] * len(part))
    return raw_offsets[pos] if "".join(expanded) == normalized and pos < len(raw_offsets) else -1


def snippet(text: str, terms: list[str], lang: str = "zh") -> str:
    t = clean(text, lang)
    pos = _match_position(t, terms)
    if pos < 0:
        return t if len(t) <= SNIPPET_LEN else t[:SNIPPET_LEN] + "…"
    start = max(0, pos - SNIPPET_BEFORE)
    end = start + SNIPPET_LEN
    return ("…" if start > 0 else "") + t[start:end] + ("…" if end < len(t) else "")


def hits_all(text: str, terms: list[str]) -> bool:
    low = norm(text)
    return all(x in low for x in terms)


def full_width(t: str) -> str:
    """半角 ASCII → 全角（索引存原文：正文写的全角字母数字，用半角词也要预筛得到，U-11）。"""
    return "".join(chr(ord(ch) + 0xFEE0) if "!" <= ch <= "~" else ch for ch in t)


def variants(t: str) -> list[str]:
    """预筛用的写法：原词 + 全角（小写/大写；trigram 会折叠全角大小写，LIKE 不会）。"""
    out = [t]
    for v in (full_width(t), full_width(t.upper())):
        if v not in out:
            out.append(v)
    return out


_esc_like = esc_like


class Search:
    def __init__(self, app: "App", db: "DB", cfg: "Config", ws: "Workspace"):
        self.app = app
        self.db = db
        self.cfg = cfg
        self.ws = ws
        self._art: dict[str, tuple[float, str]] = {}  # 文本产物正文缓存：path → (mtime, 前 64 KB)，每次按键不重读文件

    def _snip(self, text: str, terms: list[str]) -> dict:
        """先只记下原文：查完再给返回的那一页做摘录（命中多时不为翻不到的条目逐条清洗）。"""
        return {"_src": text, "_terms": terms}

    def _finish(self, items: list[dict]) -> list[dict]:
        lang = getattr(self.cfg, "language", "zh")
        for it in items:
            s = it.get("snippet")
            if isinstance(s, dict):
                it["snippet"] = snippet(s["_src"], s["_terms"], lang)
        return items

    def backfill(self) -> bool:
        """首次建索引：已有的消息/帖子/点子/目标回填进 FTS（只做一次，kv search_index_v1 标记）。之后由触发器同步。"""
        if self.db.kv_get(INDEX_FLAG):
            return False
        with self.db.write() as c:
            for t in FTS_TABLES:
                c.execute(f"INSERT INTO {t}({t}) VALUES('rebuild')")
            self.db.kv_set(INDEX_FLAG, "1")
        return True

    # ---- 通用：FTS 预筛（≥3 字 MATCH，<3 字 LIKE），Python 里按 NFKC 小写精确 AND ----
    @staticmethod
    def _cond(fts: str, cols: list[str], alias: str, terms: list[str]) -> tuple[str, list]:
        long_ = [x for x in terms if len(x) >= 3]
        short = [x for x in terms if len(x) < 3]
        sql, args = [], []
        q = lambda x: '"' + x.replace('"', '""') + '"'  # noqa: E731
        if long_:
            sql.append(f"{alias}.rowid IN (SELECT rowid FROM {fts} WHERE {fts} MATCH ?)")
            args.append(" AND ".join("(" + " OR ".join(q(v) for v in variants(x)[:2]) + ")" for x in long_))
        for x in short:
            vs = variants(x)
            sql.append("(" + " OR ".join(f"{alias}.{c} LIKE ? ESCAPE '\\'" for c in cols for _ in vs) + ")")
            args += [f"%{_esc_like(v)}%" for c in cols for v in vs]
        return " AND ".join(sql) or "1", args

    def query(self, query: str, types: list[str] | None = None, limit: int = DEFAULT_LIMIT, offset: int = 0) -> dict:
        q = (query or "")[:MAX_QUERY]
        terms = terms_of(q)
        if not terms:
            return {"query": "", "terms": [], "groups": []}
        self.backfill()
        want = [t for t in TYPES if t in (types or TYPES) and self.app.modules.search_ok(t)]  # 关着的功能模块的分组不返回
        groups = []
        for t in want:
            found = getattr(self, f"_{t}")(terms)
            if found:
                groups.append({"type": t, "total": len(found), "items": self._finish(found[offset:offset + limit])})
        return {"query": q.strip(), "terms": terms, "groups": groups}

    # ---- 各组：返回按组内顺序排好的全部命中（不截断：total 是真实条数，“显示更多”能一直翻到最早的） ----
    def _messages(self, terms: list[str], main: bool) -> list[dict]:
        main_id = self.app.session_store.main_session_id()
        cond, args = self._cond("messages_fts", ["content"], "m", terms)
        kinds = ",".join(f"'{k}'" for k in SESSION_KINDS)
        rows = self.db.all(
            f"SELECT m.message_id, m.session_id, m.role, m.content, m.meta, m.created_at, s.title, s.kind, s.archived FROM messages m "
            f"JOIN sessions s ON s.session_id=m.session_id WHERE m.role IN ('user','assistant') AND m.content<>'' "
            f"AND s.kind IN ({kinds}) AND {untagged_sql('s')} "  # 被忘掉的原话在遗忘时已按行删掉（DEC-59 改为写侧删除）
            f"AND s.session_id {'=' if main else '<>'} ? AND {cond} ORDER BY m.created_at DESC, m.rowid DESC",
            [main_id, *args])
        out = []
        for r in rows:
            if "hidden" in (r["meta"] or "") and json.loads(r["meta"]).get("hidden"):  # 同 chat.history 的判断
                continue
            body = body_of(r["role"], r["content"])
            if not hits_all(body, terms):
                continue
            out.append({"type": "chat" if main else "side", "id": r["message_id"], "title": "", "snippet": self._snip(body, terms),
                        "ts": ms(r["created_at"]), "session_id": r["session_id"], "session_title": r["title"] or "",
                        "session_kind": SEARCH_KIND.get(r["kind"], "side"), "role": r["role"], "archived": bool(r["archived"]), "match": "message"})
        return out

    def _chat(self, terms):
        return self._messages(terms, main=True)

    def _side(self, terms):
        main_id = self.app.session_store.main_session_id()
        kinds = ",".join(f"'{k}'" for k in SESSION_KINDS)
        titles = [{"type": "side", "id": r["session_id"], "title": r["title"], "snippet": "", "ts": ms(r["updated_at"]),
                   "session_id": r["session_id"], "session_title": r["title"], "session_kind": SEARCH_KIND.get(r["kind"], "side"),
                   "archived": bool(r["archived"]), "match": "title"}
                  for r in self.db.all(f"SELECT session_id, kind, title, archived, updated_at FROM sessions WHERE kind IN ({kinds}) "
                                       f"AND session_id<>? AND COALESCE(title,'')<>'' AND {untagged_sql('sessions')} ORDER BY updated_at DESC", (main_id,))
                  if hits_all(r["title"], terms) and self._has_visible(r["session_id"])]
        return titles + self._messages(terms, main=False)

    def _has_visible(self, sid: str) -> bool:
        """会话里有可见消息（同 sessions.list：没有可见消息的旁聊不列，标题命中也不出）。"""
        rows = self.db.all("SELECT meta FROM messages WHERE session_id=? AND role IN ('user','assistant') AND content<>''", (sid,))
        return any(not json.loads(r["meta"] or "{}").get("hidden") for r in rows)

    def _rows(self, table: str, fts: str, cols: list[str], extra: str, terms: list[str], order: str, select: str = "*", args0=()) -> list[dict]:
        cond, args = self._cond(fts, cols, "x", terms)
        rows = self.db.all(f"SELECT {select} FROM {table} x WHERE {extra} AND {cond} ORDER BY {order}", [*args0, *args])
        return [r for r in rows if hits_all(" ".join(str(r.get(c) or "") for c in cols), terms)]

    @staticmethod
    def _title_first(items: list[dict], terms: list[str]) -> list[dict]:
        return sorted(items, key=lambda it: not hits_all(it["title"], terms))  # sorted 稳定：组内仍按时间

    def _feed(self, terms):
        rows = self._rows("units", "units_fts", ["title", "body_md"],
                          f"x.deleted=0 AND x.edition_id IN (SELECT e.edition_id FROM editions e "
                          f"JOIN feed_prompts p ON p.prompt_id=e.prompt_id WHERE e.kind!='fill' "
                          f"ORDER BY e.generated_at DESC LIMIT {FEED_EDITIONS})",
                          terms, "x.created_at DESC")
        return self._title_first([{"type": "feed", "id": r["unit_id"], "title": r["title"], "snippet": self._snip(r["body_md"], terms),
                                   "ts": ms(r["created_at"])} for r in rows], terms)

    def _idea(self, terms):
        from ..store.db import now

        rows = self._rows("ideas", "ideas_fts", ["title", "summary", "rationale"], "x.status='active' AND x.expires_at>?", terms,
                          "x.created_at DESC", args0=(now(),))
        return self._title_first([{"type": "idea", "id": r["idea_id"], "title": r["title"],
                                   "snippet": self._snip(f"{r['summary']} {r['rationale']}", terms), "ts": ms(r["created_at"])} for r in rows], terms)

    def _goal(self, terms):
        rows = self._rows("goals", "goals_fts", ["title", "summary", "description"], "x.status IN ('active','completed')", terms,
                         "x.status<>'active', x.updated_at DESC",
                          select="x.*, (SELECT p.title FROM goals p WHERE p.goal_id=x.parent_id) AS parent_title")
        out = []
        for r in rows:
            it = {"type": "goal", "id": r["goal_id"], "title": r["title"], "snippet": self._snip(f"{r['summary']} {r['description']}", terms),
                  "ts": ms(r["updated_at"]), "status": r["status"]}
            if r.get("parent_title"):
                it["parent_title"] = r["parent_title"]
            out.append(it)
        return sorted(self._title_first(out, terms), key=lambda it: it["status"] != "active")  # 进行中在前，组内标题命中在前

    def _artifact(self, terms):
        from pathlib import Path

        out = []
        for a in self.db.all("SELECT * FROM artifacts WHERE deleted=0 ORDER BY created_at DESC"):
            body = ""
            if is_text(a["path"]):
                body = self._art_body(a["path"])
            if not hits_all(f"{a['title']} {body}", terms):
                continue
            in_body = any(x in norm(body) for x in terms)
            out.append({"type": "artifact", "id": a["artifact_id"], "title": a["title"], "snippet": self._snip(body, terms) if in_body else "",
                        "ts": ms(a["created_at"]), "kind": a["kind"], "ext": Path(a["path"]).suffix.lower().lstrip("."),
                        "art_type": type_of(a["kind"], self.ws.path(a["path"]), mime_of(a["path"]))})  # 同 artifacts.list 的 type
        return self._title_first(out, terms)

    def _art_body(self, rel: str) -> str:
        try:
            p = self.ws.path(rel)
            mt = p.stat().st_mtime
        except (OSError, ValueError):
            return ""
        hit = self._art.get(rel)
        if hit and hit[0] == mt:
            return hit[1]
        try:
            body, _ = read_text_capped(p, ARTIFACT_READ)
        except (OSError, ValueError):
            body = ""
        self._art[rel] = (mt, body)
        return body

    def _memory_claim_ids(self, terms: list[str]) -> set[str]:
        """记忆 claim 候选：优先 memory_fts（与 Memory.search 同一 v3 trigram/bigram 投影，直接复用 _fts_query）；
        pre-v3 老库（memory_fts 还没有 topic/bigrams 列）或索引里还没灌入 claim 行时，退回 memory_claims 的 SQL LIKE 粗筛。
        候选只是粗筛，最终按正文 + 原话的 hits_all 精确判。"""
        from ..mem.memory import _FTS_V3_COLS, FTS_ROLE_CLAIM, _fts_columns_db
        from ..mem.memory_files import HIDDEN_STATUS

        cols = _fts_columns_db(self.db)
        mem = getattr(self.app, "memory", None)
        if mem is not None and set(_FTS_V3_COLS) <= cols and self.db.one(
                "SELECT 1 AS x FROM memory_fts WHERE kind=? LIMIT 1", (FTS_ROLE_CLAIM,)) is not None:
            long_terms = [x for x in terms if len(x) >= 3]
            short = [x for x in terms if len(x) < 3]
            long_match = ""
            if long_terms:
                quoted = " OR ".join('"' + x.replace('"', '""') + '"' for x in long_terms)
                long_match = f"{{text topic}} : ({quoted})"
            rows = mem._fts_query(long_match or None, short, " AND kind='claim'", True, long_terms)
            return {ref for ref, r in rows.items() if r.get("kind") == FTS_ROLE_CLAIM}
        conds, args = [], []
        for x in terms:
            vs = variants(x)
            conds.append("(" + " OR ".join(["text LIKE ? ESCAPE '\\'"] * len(vs) + ["quote LIKE ? ESCAPE '\\'"] * len(vs)) + ")")
            args += [f"%{_esc_like(v)}%" for v in vs] * 2
        rows = self.db.all(f"SELECT claim_id FROM memory_claims WHERE status NOT IN ({','.join('?' * len(HIDDEN_STATUS))})"
                           f" AND text!='' AND {' AND '.join(conds)}", [*HIDDEN_STATUS, *args])
        return {r["claim_id"] for r in rows}

    def _has_memory_claims(self) -> bool:
        """有没有可见 claim（没有 claim 的老工作区才退回 MEMORY.md 按行）。"""
        from ..mem.memory_files import HIDDEN_STATUS

        return self.db.one(f"SELECT 1 AS x FROM memory_claims WHERE status NOT IN ({','.join('?' * len(HIDDEN_STATUS))})"
                           " AND text!='' LIMIT 1", HIDDEN_STATUS) is not None

    def _memory(self, terms):
        """和记忆页同一份数据（记忆页拿 q 预填后在这些里面过滤，点进去不会落空）：
        关于你（USER.md）→ 五节条目（memory.page 的 claims；没有 claims 的老工作区退回 MEMORY.md 按行）→ 人物/圈子（名字、摘要、页面正文）。
        claims 先经 memory_fts 粗筛出候选、只渲染候选（不再整表读 memory_claims 后在 Python 里全扫）；
        都去掉 # 标题行和注释再匹配，节标题不算命中。"""
        from ..mem.memory import REMEMBERED
        from ..mem.memory_files import page_items, snapshot

        out: list[dict] = []
        user = snapshot(self.app, "USER.md")
        prof = "\n".join(_lines(user["content"])) if user["updated_at"] else ""
        if prof and hits_all(prof, terms):
            out.append({"type": "memory", "id": "USER.md", "title": "", "snippet": self._snip(prof, terms), "ts": user["updated_at"], "source": "profile"})
        cand = self._memory_claim_ids(terms)
        claims = [it for items in page_items(self.app, short=False, claim_ids=cand).values() for it in items] if cand else []
        if claims:
            hits = [it for it in claims if hits_all(f"{it['text']}\n{it['quote']}" if it["quote"] else it["text"], terms)]
            st: dict[str, str] = {}
            ids = [it["claim_id"] for it in hits]
            for k in range(0, len(ids), 500):
                part = ids[k:k + 500]
                st.update({r["claim_id"]: r["status"] for r in self.db.all(
                    f"SELECT claim_id, status FROM memory_claims WHERE claim_id IN ({','.join('?' * len(part))})", part)})
            for it in hits:
                # 摘录用记忆页上给他看的那句（display：换过人称、去了内部记号，边界只露标签、工资体检的数字折着），不用写给模型的原文；边界不带原话
                shown = it["display"] or it["text"]
                body = shown if it["kind"] == "boundary" or hits_all(it["text"], terms) or not any(x in norm(it["quote"]) for x in terms) \
                    else f"{shown} · {it['quote']}"
                out.append({"type": "memory", "id": it["claim_id"], "title": "", "snippet": self._snip(body, terms), "ts": it["at"],
                            "source": "long_term" if st.get(it["claim_id"]) in REMEMBERED else "pending"})  # 核对过的都算长期记忆，不分在不在常用页
        elif not self._has_memory_claims():
            for n, ln in _numbered(self.ws_read("MEMORY.md")):
                if hits_all(ln, terms):
                    out.append({"type": "memory", "id": f"MEMORY.md#{n}", "title": "", "snippet": self._snip(ln, terms), "ts": None, "source": "long_term"})
        from ..base import yamlish

        rel = self.app.relationships
        for r in rel.roster() if self.app.modules.enabled("relationships") else []:  # 人物关系模块关着：不出人物页命中
            _, body = yamlish.split_frontmatter(rel.page_text(r["kind"], r["slug"]))
            text = "\n".join([r["display_name"], r["nickname"], r["first_name"], r["summary"], *_lines(body)])
            if not hits_all(text, terms):
                continue
            head = "\n".join([r["display_name"], r["nickname"], r["first_name"]])
            src = r["summary"] if hits_all(r["summary"], terms) or hits_all(head, terms) else "\n".join(_lines(body))
            out.append({"type": "memory", "id": f"{r['kind']}:{r['slug']}", "title": r["display_name"], "snippet": self._snip(src or r["display_name"], terms),
                        "ts": None, "source": r["kind"], "name": r["display_name"], "slug": r["slug"]})
        return out

    def ws_read(self, rel: str) -> str:
        try:
            return self.ws.read(rel)
        except (OSError, ValueError):
            return ""


def _lines(text: str) -> list[str]:
    """记忆文件里的内容行：去 HTML 注释、# 标题行、模板括号说明、分隔线（同记忆页 entries / profileBody）。"""
    return [ln for _, ln in _numbered(text)]


def _numbered(text: str) -> list[tuple[int, str]]:
    out, in_c = [], False
    for i, ln in enumerate((text or "").split("\n"), 1):
        s = ln.strip()
        if in_c:
            in_c = "-->" not in s
            continue
        if s.startswith("<!--"):
            in_c = "-->" not in s
            continue
        if not s or s.startswith("#") or re.fullmatch(r"[（(][^）)]*[）)]", s) or re.fullmatch(r"[-*_]{3,}", s):
            continue
        s = re.sub(r"^\[[a-z_]+\]\s*", "", re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", s), flags=re.I).strip()
        if s:
            out.append((i, s))
    return out


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError

    async def search(p, conn):
        q = p.get("query", "")
        if not isinstance(q, str):
            raise RpcError("bad_request", "query 必须是字符串")
        types = p.get("types")
        if types is not None and (not isinstance(types, list) or any(t not in TYPES for t in types)):
            raise RpcError("bad_request", "types 只能取 " + "/".join(TYPES))
        try:
            limit = max(1, min(MAX_LIMIT, int(p.get("limit") or DEFAULT_LIMIT)))
            offset = max(0, int(p.get("offset") or 0))
        except (TypeError, ValueError) as e:
            raise RpcError("bad_request", "limit/offset 必须是整数") from e
        # 查询要扫消息表、读文本产物前 64 KB、过一遍记忆和人物页，每次按键一遍：放线程里跑，不占着事件循环（心跳、回合、别的请求都靠它）
        return await asyncio.to_thread(app.search.query, q, types=types, limit=limit, offset=offset)

    return [Route("search", search, owner="U16-artifacts-office", kind="read", shrink="limit")]


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("search.backfill", "U14-session-persona", "recover", "search.backfill", after=("memory.reindex",))]
