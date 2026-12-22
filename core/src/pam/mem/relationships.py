# 人物关系页管线（逆向 H5，每小时）：window → evidence_branch（无新可见对话即结束）→ roster(code) → pages（唯一 writer，交结构化页面）
# → verify_pages（代码对账 + judge 两读 evidence_grounded / preservation；对账和审查的问题合进同一次修复）→ forget_filter(code)
# → apply_pages(code：盖 rank/updated、重渲 INDEX.md) → rank_branch（页面变了或满 every_days）→ rank → verify_rank(code：完整排列，不过带原因再问一次) → apply_ranks → gate。
# 页面在 memory/people/<slug>.md、memory/groups/<slug>.md；INDEX.md 头部每轮注入主聊天（agent.prompt.runtime_files）。只有本模块写这些页（tools.file.local._guard_write 挡住会话写入）。
# 人多的时候（按人计数、名单分页、同一个人合并 / 拆开、存量闲时重写）在 people_graph.py；定时那一次跑完顺带调它的 idle_step。
# 参数：policies/relationships.toml（docs/design/relationships.md）。用法：await app.relationships.run(trigger="manual")；app.relationships.roster()；app.relationships.forget(names=[...])
from __future__ import annotations

import sqlite3
import hashlib
import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import unquote
from typing import TYPE_CHECKING

from ..base import design, yamlish, locale as i18n
from ..store.session_tags import untagged_sql
from . import people_graph
from .. import prompts
from ..conf import switches
from ..store.db import now
from ..store.events import PEOPLE_UPDATED
from ..jobs.pipeline import NO_CHANGE, S, StepError, Workflow, obj
from ..store.workspace import GROUPS_DIR, GROUPS_INDEX, PEOPLE_DIR, PEOPLE_INDEX
from . import memory_commit as mc

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..store.workspace import Workspace
    from ..store.db import DB

log = logging.getLogger("pam.relationships")

SLUG = re.compile(r"^[a-z0-9][a-z0-9\-]{0,62}$")
PERSON_SECTIONS = [("facts", "Facts"), ("history", "History"), ("relationship", "The relationship"), ("in_common", "In common"),
                   ("open_threads", "Open threads"), ("strengthening", "Strengthening")]
GROUP_SECTIONS = [("purpose", "Purpose"), ("members", "Members"), ("dynamics", "Dynamics"), ("themes", "Themes"), ("open_threads", "Open threads")]
READ_TOOLS = ["file.read", "memory.search", "memory.get", "context.fetch"]
_MEMBER_LINK = re.compile(r"\(\.\./people/([^/)]+?)\.md\)")
_LAST_CONTACT = re.compile(r"^\s*[-*]?\s*(?:最近一次联系|Last contact)\s*[：:](.*)$", re.I | re.M)
_FULL_DATE = re.compile(r"(20\d\d)\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")
INDEX_TITLES = {"zh": ("# 人物索引（按亲近度）", "# 圈子索引（按亲近度）"), "en": ("# People (by closeness)", "# Groups (by closeness)")}
SESSION_KINDS = ["main", "side", "feed", "idea", "goal"]
# 代码对账的问题（交给修复的模型读，按实例语言）：[中文, English]
RECONCILE = {
    "slug": ["代码对账：slug 只能用小写字母、数字、连字符，换一个合规的 slug，display_name 不变",
             "Code check: a slug may only use lowercase letters, digits and hyphens. Pick a valid slug and keep display_name the same"],
    "merge": ["代码对账：{slug} 要并进 {tgt}，但这批没有交 {tgt} 更新后的整页。合并时把 {slug} 里有依据的内容并进 {tgt} 的整页一起交",
              "Code check: {slug} merges into {tgt}, but this batch has no updated full page for {tgt}. When merging, put the grounded content of {slug} into the full {tgt} page and submit it too"],
    "twin_group": ["代码对账：{slug} 已经是一个圈子的页，kind 和子目录对不上，确认类别或换 slug",
                   "Code check: {slug} is already a group page, so the kind doesn't match. Check the kind or pick another slug"],
    "twin_person": ["代码对账：{slug} 已经是一个人的页，kind 和子目录对不上，确认类别或换 slug",
                    "Code check: {slug} is already a person page, so the kind doesn't match. Check the kind or pick another slug"],
    "apart": ["代码对账：用户确认过 {slug} 和 {tgt} 不是同一个人，不要合并，两页各自照原样交",
              "Code check: the user confirmed {slug} and {tgt} are not the same person. Do not merge them; submit each page on its own"],
    "size": ["代码对账：这页 {size} 字节，超过 {max} 字节上限，压缩到上限以内，不丢有依据的未了事项和日期",
             "Code check: this page is {size} bytes, over the {max}-byte limit. Shrink it under the limit without dropping grounded open threads or dates"],
}

_SECT = {k: S for k, _ in PERSON_SECTIONS}
PERSON = obj({"slug": S, "display_name": S, "first_name": S, "last_name": S, "nickname": S, "summary": S, **_SECT,
              "evidence": {"type": "array", "items": S}, "merge_into": S}, ["slug", "display_name", "summary", "evidence"])
GROUP = obj({"slug": S, "display_name": S, "summary": S, **{k: S for k, _ in GROUP_SECTIONS}, "evidence": {"type": "array", "items": S}},
            ["slug", "display_name", "summary", "evidence"])
PAGES_SCHEMA = obj({"people": {"type": "array", "items": PERSON}, "groups": {"type": "array", "items": GROUP},
                    "maybe_same": {"type": "array", "items": obj({"a": S, "b": S, "why": S}, ["a", "b"])}}, [])
VERDICT = obj({"reading": {"type": "string", "enum": ["evidence_grounded", "preservation"]}, "verdict": {"type": "string", "enum": ["pass", "fail", "hold"]},
               "failing": {"type": "array", "items": obj({"slug": S, "reason": S})}}, ["reading", "verdict"])


class ReviewUnavailable(StepError):
    """审稿步骤交不出结果：这一批不写、水位不动（不是「审过没问题」，也不是整条管线出错）。"""


@dataclass
class _MergePlan:
    """本批每次内容版本有效写集里提出过的原始合并计划；修复可以丢掉源页，但合并依赖不能跟着丢。"""
    edges: tuple[tuple[str, str], ...]
    people: frozenset[str]
    groups: frozenset[str]
    members: frozenset[str]
    pages: frozenset[tuple[str, str]]
    start_snapshot: dict
    staged_groups: tuple[tuple[str, str], ...] = ()

    @property
    def identities(self) -> frozenset[str]:
        # 圈子成员只是被改链的关联范围；真正参与身份合并/目标资料写入的是人物闭包。
        return self.people


class _BatchPages(list):
    """带上本批合并计划的页面清单；审稿修复后把新版本的依赖挂回同一条管线。"""
    def __init__(self, items=(), *, merge_plan: _MergePlan | None = None):
        super().__init__(items)
        self.merge_plan = merge_plan


class _MergeRefused(Exception):
    """写前复核发现原合并计划被用户最新拒绝：提交段在写文件前回滚。"""


def pol(key: str, default):
    return design.policy("relationships").get(key, default)


def name_key(s: str) -> str:
    """比名字用的键：NFKC、小写、去空白（遗忘清单存原名，在禁用表 forget_block 里）。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or "")).lower()


def name_hash(s: str) -> str:
    """遗忘清单只存哈希（R-REL-19）：NFKC、小写、去空白后 sha256。"""
    n = re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or "")).lower()
    return hashlib.sha256(n.encode()).hexdigest() if n else ""


def render_page(kind: str, p: dict, rank: int, updated: str) -> str:
    sections = PERSON_SECTIONS if kind == "person" else GROUP_SECTIONS
    meta = {"display_name": p["display_name"]}
    if kind == "person":
        meta.update({k: p.get(k, "") for k in ("first_name", "last_name", "nickname") if p.get(k)})
    meta.update({"summary": cap_summary(p["summary"]), "rank": rank, "updated": updated})
    body = f"# {p['display_name']}\n\n" + "\n\n".join(f"## {title}\n{(p.get(key) or '').strip()}".rstrip() for key, title in sections) + "\n"
    return yamlish.with_frontmatter(meta, body)


SUMMARY_MAX = 200  # summary 上限（字）：列表和每轮注入只读它，超了按句收（G8-07）


def cap_summary(summary: str, n: int = SUMMARY_MAX) -> str:
    """summary 超过 n 字：在句号处收；一句都放不下就截断加「…」。"""
    s = re.sub(r"\s+", " ", summary or "").strip()
    if len(s) <= n:
        return s
    cut = max((m.end() for m in re.finditer(r"[。！？!?]", s[:n])), default=0)
    return s[:cut] if cut else s[: n - 1].rstrip() + "…"


def shown_name(meta: dict, stem: str) -> str:
    """列表上显示的名字：有 display_name 用它；没有时不拿文件名 slug（像 wang-xiaoming-2）当标题，改用摘要第一句（G8-02）。"""
    name = str(meta.get("display_name") or "").strip()
    if name:
        return name
    first = one_line(str(meta.get("summary") or ""), 20)
    return first or stem


def member_slugs(members: str) -> list[str]:
    """圈子页成员一节里链到人物页的 slug，按页里的顺序，不重复。"""
    out: list[str] = []
    for m in _MEMBER_LINK.finditer(members or ""):
        if m.group(1) not in out:
            out.append(m.group(1))
    return out


_ROW_LINK = re.compile(r"\[([^\]]+)\]\((?:[^)]*/)?people/([^/)]+?)\.md\)")
_ROW_TRIM = re.compile(r"^[\s—–\-:：，,]+|[\s—–\-:：，,]+\Z")


def member_rows(members: str) -> list[dict]:
    """圈子页成员一节拆成行（people.get 的 member_rows）：一行一个成员；[名字](../people/<slug>.md) 是链到人物页的，
    sub 是链接以外的说明（去掉首尾标点）；没有链接的行整行当名字、不带 slug；旧数据里的「（不记录）」占位行不出。解析的是 Core 自己写的页面格式。"""
    out: list[dict] = []
    for raw in (members or "").split("\n"):
        ln = re.sub(r"^[-*+]\s+", "", raw.strip()).strip()
        if not ln or re.match(r"^[（(]\s*不记录\s*[）)]\Z", ln):
            continue
        m = _ROW_LINK.search(ln)
        if m:
            out.append({"name": m.group(1), "slug": unquote(m.group(2)), "sub": _ROW_TRIM.sub("", ln.replace(m.group(0), "", 1))})
        else:
            out.append({"name": ln, "sub": ""})
    return out


def last_contact(facts: str) -> str:
    """人物页「最近一次联系：<日期>，<什么事>」那一行（rel_pages 定的固定写法）里写全了年月日的日期，YYYY-MM-DD；没有这一行或没写年份给空。"""
    best = ""
    for ln in _LAST_CONTACT.findall(facts or ""):
        for y, mo, d in _FULL_DATE.findall(ln):
            if 1 <= int(mo) <= 12 and 1 <= int(d) <= 31:
                best = max(best, f"{y}-{int(mo):02d}-{int(d):02d}")
    return best


def one_line(summary: str, n: int) -> str:
    """索引里的一行（每轮带给聊天的就是它）：摘要的第一句，超过 n 个字截断。"""
    s = re.sub(r"\s+", " ", summary or "").strip()
    m = re.match(r"^(.+?(?:[。！？!?]|\.(?=\s|$)))", s)
    first = (m.group(1) if m else s).strip()
    return first if len(first) <= n else first[: max(1, n - 1)].rstrip() + "…"


def parse_page(text: str) -> tuple[dict, dict]:
    meta, body = yamlish.split_frontmatter(text)
    secs, cur = {}, None
    for ln in body.splitlines():
        m = re.match(r"^## (.+)$", ln)
        if m:
            cur = m.group(1).strip()
            secs[cur] = []
        elif cur:
            secs[cur].append(ln)
    return meta, {k: "\n".join(v).strip() for k, v in secs.items()}


class Relationships:
    def __init__(self, app: "App", db: "DB", ws: "Workspace", bus: "EventBus"):
        self.app = app
        self.db = db
        self.ws = ws
        self.bus = bus
        self._window_full = False
        self.writes = 0  # 管线每写一次人物页加一；tools.exec.local.ExecGuard 据此判断执行期间有没有正常更新
        self.facts_ver = 0  # 按人的计数、「是不是同一个人」的记录每变一次加一（people_graph.view 的缓存据此失效）
        self._view: tuple | None = None
        people_graph.install(app)

    # ---------- 读 ----------
    def _dir(self, kind: str):
        return self.ws.root / (PEOPLE_DIR if kind == "person" else GROUPS_DIR)

    def roster(self, facts: bool = False) -> list[dict]:
        """名单，按 kind、rank 排。facts=True（people.index，界面按圈子分组、按最近来往排用）另带页上现成的事实，不调模型：
        人：groups = 他在哪些圈子里（圈子页成员行链到他的），last_at = 最近一次来往的日期（页上「最近一次联系」那一行；没写就是这页上次更新的日期）；
        圈子：members = 链到人物页的成员（按圈子页里的顺序），size = 成员行数（含还没有页的人），last_at = 成员里最近的一次（没有成员页就是这页上次更新的日期）。"""
        out, extra = [], {}
        for kind in ("person", "group"):
            d = self._dir(kind)
            for p in sorted(d.glob("*.md")) if d.exists() else []:
                if p.name == "INDEX.md":
                    continue
                meta, secs = parse_page(p.read_text(encoding="utf-8"))
                out.append({"kind": kind, "slug": p.stem, "display_name": shown_name(meta, p.stem), "nickname": str(meta.get("nickname") or ""),
                            "first_name": str(meta.get("first_name") or ""), "summary": str(meta.get("summary") or ""), "rank": int(meta.get("rank") or 999),
                            "updated": str(meta.get("updated") or "")})
                if facts:
                    extra[(kind, p.stem)] = secs
        out.sort(key=lambda r: (r["kind"], r["rank"], r["slug"]))
        if not facts:
            return out
        people = {r["slug"]: r for r in out if r["kind"] == "person"}
        for r in people.values():
            r["groups"] = []
            r["last_at"] = last_contact(extra[("person", r["slug"])].get("Facts", "")) or r["updated"][:10]
        for r in out:
            if r["kind"] != "group":
                continue
            text = extra[("group", r["slug"])].get("Members", "")
            r["members"] = [x for x in member_slugs(text) if x in people]
            r["size"] = max(len(r["members"]), sum(1 for ln in text.splitlines() if re.match(r"^\s*[-*]\s+\S", ln)))
            r["last_at"] = max([people[x]["last_at"] for x in r["members"]] or [r["updated"][:10]])
            for x in r["members"]:
                people[x]["groups"].append(r["slug"])
        return out

    def page_text(self, kind: str, slug: str) -> str:
        p = self._dir(kind) / f"{slug}.md"
        return p.read_text(encoding="utf-8") if slug and p.parent == self._dir(kind) and p.exists() else ""

    def get(self, kind: str, slug: str) -> dict | None:
        """people.get：一页的元数据和各节（节名是固定英文键，UI 自己翻译）。"""
        if kind not in ("person", "group") or "/" in slug or slug.startswith("."):
            raise ValueError("kind 必须是 person 或 group，slug 不能带路径")
        text = self.page_text(kind, slug)
        if not text:
            return None
        meta, secs = parse_page(text)
        keys = PERSON_SECTIONS if kind == "person" else GROUP_SECTIONS
        return {"kind": kind, "slug": slug, "meta": meta, "sections": {key: secs.get(title, "") for key, title in keys},
                "path": f"{PEOPLE_DIR if kind == 'person' else GROUPS_DIR}/{slug}.md",
                **({"merged": people_graph.merged_into(self, slug)} if kind == "person" else {"member_rows": member_rows(secs.get("Members", ""))})}  # person：并进这一页的那些页（可以拆开）；group：成员行

    def window(self) -> tuple[list[dict], float]:
        """水位之后的可见消息（R-REL-27）：按 created_at 升序；测试会话、后台交接的消息不算。"""
        since = float(self.db.kv_get("relationships.watermark") or 0)
        kinds = [k for k in pol("window.session_kinds", SESSION_KINDS) if isinstance(k, str)] or SESSION_KINDS
        limit = max(1, int(pol("window.max_messages", 200)))
        rows = self.db.all("SELECT m.message_id, m.role, m.content, m.created_at, m.meta FROM messages m JOIN sessions s ON s.session_id=m.session_id"
                           f" WHERE m.role IN ('user','assistant') AND m.content!='' AND m.created_at>? AND s.kind IN ({','.join('?' * len(kinds))})"
                           f" AND {untagged_sql()}"
                           " ORDER BY m.created_at LIMIT ?", (since, *kinds, limit))
        self._window_full = len(rows) >= limit
        out = [r for r in rows if not (m := json.loads(r["meta"] or "{}")).get("hidden")
               and not m.get("forked_from")]  # 分叉复制来的消息原会话已读过（sidechat S-14）
        # 水位只推进到这批里最后一条（含被过滤的），超出 limit 的留到下一次
        from ..guard.safety import without_external

        return [{**r, "content": without_external(r["content"])} for r in out], max([r["created_at"] for r in rows] + [since])


    def _forgotten(self) -> set[str]:
        """已忘的人和圈子：禁用表 forget_block 里的说法（存原名），按 name_key 比。人和圈子不再分开存。"""
        from . import forget_block

        return {name_key(t) for t in forget_block.view(self.db)["terms"]} - {""}

    def _save_forgotten(self, names: set[str], rest: list[dict]) -> None:
        """名字原文进禁用表（label 为空：只挡写入，不出现在记忆页「不再记的话题」）；名单上别人更长的名字（忘「李明」时的「李明华」）记进 exclude。
        已经在表里的说法不动（免得把用户那一行的话题名清掉）。"""
        from . import forget_block

        have = self._forgotten()
        fresh = sorted({n.strip() for n in names if n and n.strip() and name_key(n) not in have})
        if not fresh:
            return
        others = {n for o in rest for n in (o["display_name"], o["nickname"]) if n}
        exclude = sorted(n for n in others if any(name_key(t) in name_key(n) and name_key(t) != name_key(n) for t in fresh))
        with self.db.write() as c:
            forget_block.add(c, fresh, label="", exclude=exclude)

    @staticmethod
    def _min_len() -> int:
        return int(pol("forget.min_name_len", 2))

    @staticmethod
    def _name_keys(rows: list[dict]) -> set[str]:
        return {name_key(str(r.get(k) or "")) for r in rows for k in ("display_name", "nickname", "first_name")} - {""}

    def _block_names(self, r: dict, rest: list[dict]) -> set[str]:
        """一页进遗忘清单的名字（原文）：display_name 一定记，昵称够长（forget.min_name_len）才记，名（first_name）不记；
        名单上其他页还在用的名字不记，免得以后同名的另一个人被挡掉。"""
        mn = self._min_len()
        used = self._name_keys(rest)
        cand = {r["display_name"]} | ({r["nickname"]} if len(r["nickname"].strip()) >= mn else set())
        return {n for n in cand if name_key(n) and name_key(n) not in used}

    def forget(self, slugs: list[str] | None = None, names: list[str] | None = None, kind: str | None = None) -> dict:
        """用户要求忘掉某人或圈子：只删这次点名的页（slug 对上，或 display_name / 昵称和 names 完全一样），
        它的 slug 和名字原文进禁用表 forget_block（问题 4：已忘人名单并进禁用表）；圈子里链到它的成员行删掉，重渲索引。撤销走记忆页解除。"""
        roster = self.roster()
        ok = lambda r: kind is None or r["kind"] == kind  # noqa: E731
        sk = {name_key(x) for x in slugs or [] if x} - {""}
        nk = {name_key(x) for x in names or [] if x} - {""}
        targets = [r for r in roster if ok(r) and (name_key(r["slug"]) in sk or (nk and (name_key(r["display_name"]) in nk or name_key(r["nickname"]) in nk)))]
        rest = [r for r in roster if r not in targets]
        block = {x for x in slugs or [] if x} | {r["slug"] for r in targets}
        for r in targets:
            block |= self._block_names(r, rest)
        mn = self._min_len()
        if names and not targets:  # 还没有页的人：够长、名单上没人在用的名字记上，以后不建
            used = self._name_keys(rest)
            block |= {x for x in names if x and len(x.strip()) >= mn and name_key(x) not in used}
        self._save_forgotten(block, rest)
        cur = self._forgotten()
        # 整页删除 + 圈子页改链 + 索引：一段攒完按「删掉的页 + 落下的字节」记一版（段外读盘会把下一笔一并记走）。
        # 删掉的页在版本里是「这页不存在」，回退到这一版之前的那一版能整页拿回来。
        with mc.batch(self.app) as ver:
            for r in targets:
                mc.remove(self.app, self._dir(r["kind"]) / f"{r['slug']}.md", why=f"forget page {r['slug']}")
            gone = [r for r in targets if r["kind"] == "person"]  # 这个人的计数、合并和确认记录（含存着的并掉的那页）一起删
            people_graph.forget_rows(self.app, slugs=[r["slug"] for r in gone],
                                names=[n for r in gone for n in (r["display_name"], r["nickname"]) if name_key(n) in cur])
            alive = self._name_keys([r for r in rest if r["kind"] == "person"])
            scrubbed = 0
            for r in rest:
                if r["kind"] != "group":
                    continue
                p = self._dir("group") / f"{r['slug']}.md"
                old = p.read_text(encoding="utf-8")
                new = self._scrub_members(old, cur, alive)
                if new != old:
                    done = mc.save(self.app, p, new, why=f"forget scrub group {p.stem}", expect_hash=mc.text_hash(old))
                    if done.ok:
                        scrubbed += 1
            self.writes += 1
            self.render_indexes(commit=False)
            ver.record("relationships: forget")
        self.app.memory.reindex()
        self.bus.emit(PEOPLE_UPDATED, {"forgotten": len(targets)})
        return {"removed": len(targets), "groups_scrubbed": scrubbed}

    def _is_forgotten(self, p: dict, f: set[str]) -> bool:
        """这一页（已有的或这批暂存的）在不在遗忘清单里（f = _forgotten()）：slug；display_name；够长的昵称。名（first_name）不比。"""
        if name_key(p.get("slug", "")) in f or name_key(str(p.get("display_name") or "")) in f:
            return True
        nick = str(p.get("nickname") or "")
        return len(nick.strip()) >= self._min_len() and name_key(nick) in f

    @staticmethod
    def _member_name(line: str) -> str:
        m = re.match(r"^\s*[-*]\s*\[([^\]]+)\]", line)
        if m:
            return m.group(1)
        m = re.match(r"^\s*[-*]\s*([^：:（(，,]+)", line)
        return m.group(1).strip() if m else ""

    def _scrub_members(self, text: str, f: set[str], alive: set[str]) -> str:
        """删掉圈子里被遗忘者的成员行（memory-ui D2，不留占位）。有链接的只看链到的 slug；没链接的按名字，
        但名单上还有人叫这个名字（alive）就不删，那可能是另一个人。"""
        names = f - alive
        out = []
        for ln in text.splitlines():
            link = re.search(r"\(\.\./people/([a-z0-9\-]+)\.md\)", ln)
            nm = self._member_name(ln)
            if link and name_key(link.group(1)) in f:
                continue
            if not link and nm and name_key(nm) in names:
                continue
            out.append(ln)
        return "\n".join(out) + ("\n" if text.endswith("\n") else "")

    # ---------- 管线 ----------
    async def run(self, trigger: str = "manual", force: bool = False) -> dict:
        async with self.app.memory_guard.hold("relationships"):  # 和整理、复核、画像同一把锁（定时的、手动的、CLI 的都走这里）
            res = await self._run(trigger, force)
            if trigger != "manual":  # 定时那一次：顺带把计数往前数、把存量的页重写一小批（闲时才做，people_graph.idle_step）
                with switches.scope(people_graph.FEATURE):
                    res = {**res, "people_graph": await people_graph.idle_step(self)}
            return res

    async def _run(self, trigger: str, force: bool, only: list[tuple[str, str]] | None = None) -> dict:
        """only：存量重写的一小批（kind, slug）——不读新对话、不动水位、不排序，只把这几页连同程序查到的事实交给写手按现在的写法理一遍。"""
        app, tz = self.app, self.app.tasks.tz
        wf = Workflow(app, "relationships", trigger)
        since = float(self.db.kv_get("relationships.watermark") or 0)
        rows, new_wm = ([], since) if only is not None else self.window()
        roster = self.roster()
        body = "\n".join(ln for ln in self.ws.read("MEMORY.md").splitlines() if not ln.startswith("#"))  # 只算正文：五节空模板不算有记忆
        bootstrap = only is None and not roster and not self.db.kv_get("relationships.bootstrapped") and len(body.strip()) > 20
        new_user = any(r["role"] == "user" for r in rows)
        need_user = bool(pol("window.require_user_message", False))
        signal = new_user if need_user else bool(rows)
        wf.code("window", {"since": since, "messages": len(rows), "new_user_messages": new_user, "bootstrap": bootstrap})
        if not (signal or bootstrap or force or only):
            # 没有可见消息：推进水位（只跳过了隐藏消息）。require_user_message 打开时不跑也不推进，那段留给下一条用户消息；
            # 但这一批已经取满 max_messages 条还没有用户消息时照样推进，否则下次取到的还是这一批，管线永远停住
            if not need_user or self._window_full:
                self.db.kv_set("relationships.watermark", str(new_wm))
            return wf.end("no_new_signal", "没有新的可见对话")
        wf.code("evidence_branch", {"run": True})
        wf.code("relationship_roster", {"people": sum(r["kind"] == "person" for r in roster), "groups": sum(r["kind"] == "group" for r in roster)})
        mchars = int(pol("window.message_chars", 1000))
        en = i18n.effective(app) == "en"
        who = {"user": "user" if en else "用户", "assistant": "assistant" if en else "助理"}
        redo = ("(No new conversation this time. Tidy the pages attached below to the current way of writing: rewrite each summary, place people in groups by the facts the program found, keep everything grounded.)" if en
                else "（这次没有新对话：把下面附的这几页按现在的写法理一遍——summary 整段重写，按程序查到的事实归圈子，页上有依据的内容都保留。）")
        transcript = redo if only is not None else "\n".join(f"[msg:{r['message_id']} {who.get(r['role'], who['assistant'])} {datetime.fromtimestamp(r['created_at'], tz).strftime('%Y-%m-%d %H:%M')}] "
                               f"{r['content'][:mchars]}" for r in rows) or ("(No new conversation in this window. Fill in pages for people in memory who don't have one yet.)" if en
                                                    else "（这段时间没有新对话；按记忆补全还没有页的人）")
        memory = self.ws.read("MEMORY.md")
        alias = people_graph.aliases(app, self)
        touched = [r for r in roster if (r["kind"], r["slug"]) in only] if only is not None else self._touched(roster, transcript + "\n" + memory, alias)
        max_bytes = int(pol("pages.max_bytes", 8192))
        existing = "\n\n".join(f'<page kind="{r["kind"]}" slug="{r["slug"]}">\n{self.page_text(r["kind"], r["slug"])[:max_bytes]}\n</page>' for r in touched) or "（无）"
        # 名单：人不多时每行带摘要；多过 writer.roster_summary_max 行就只列名字（要看谁，写手自己读那一页），再多过 writer.roster_max 行只列排在前面的和这次碰到的
        full = len(roster) <= int(pol("writer.roster_summary_max", 40))
        cap = max(1, int(pol("writer.roster_max", 600)))
        listed = roster if len(roster) <= cap else [r for i, r in enumerate(roster) if r in touched or i < cap]
        bad_slug = (" (invalid slug: switch to a valid one when updating, e.g. a romanized name; keep display_name; code deletes the old file)" if en else
                    "（slug 不合规：更新时换成合规 slug，例如拼音，display_name 保持一致，旧文件由代码删掉）")
        aka = lambda r: "".join(f"（{x}）" for x in ([r["nickname"]] if r["nickname"] else []) + ([("also: " if en else "又叫：") + "、".join(alias[r["slug"]])]  # noqa: E731
                                                                                            if r["kind"] == "person" and alias.get(r["slug"]) else []))
        roster_txt = "\n".join(f"- [{r['kind']}] {r['slug']}：{r['display_name']}{aka(r)}" + (f" rank={r['rank']}：{r['summary']}" if full else "")
                               + (bad_slug if not SLUG.match(r["slug"]) else "") for r in listed) or "（还没有任何页）"
        if len(listed) < len(roster):
            roster_txt += f"\n（名单还有 {len(roster) - len(listed)} 页没列在这里，目录在 {PEOPLE_INDEX} 和 {GROUPS_INDEX}）"
        known = {r["slug"] for r in roster if r["kind"] == "person"}
        apart = sorted(sorted(x) for x in people_graph.apart(app) if x <= known)
        if apart:
            roster_txt += "\n" + ("The user confirmed these are different people (do not merge, do not ask again): " if en else "用户确认过不是同一个人的（不合并，也不再问）：") \
                          + "；".join(" ≠ ".join(x) for x in apart)
        facts = people_graph.facts_text(self, touched) or ("(nothing found)" if en else "（没有查到）")
        task = prompts.render("steps/rel_pages", user_label=who["user"], roster=roster_txt, existing=existing, transcript=transcript,
                              memory=memory[:int(pol("writer.memory_chars", 12000))], user=self.ws.read("USER.md")[:int(pol("writer.user_chars", 4000))],
                              max_updates=int(pol("pages.max_updates", 24)), max_bytes=max_bytes, facts=facts, no_record=self.app.forget.no_record())
        start_snapshot = self._merge_start_snapshot()
        out = await wf.model("pages", role="relationships_writer", llm_kind="relationships.write", schema=PAGES_SCHEMA, allow_no_change=True, tools=READ_TOOLS, max_tool_rounds=4, task=task)
        staged = [] if out.get("outcome") == NO_CHANGE else self._stage(out)
        merge_plan = self._merge_plan(staged, start_snapshot) if staged else None
        changed = []
        if staged:
            staged, probs, cut = self._reconcile(staged, roster)
            wf.code("verify_pages_code", {"staged": len(staged), "problems": probs, "over_budget": cut})
            try:
                staged = await self._judge(wf, _BatchPages(staged, merge_plan=merge_plan), probs, transcript, roster)
            except ReviewUnavailable as e:
                return {**wf.end("review_unavailable", f"审稿没交出结果，这一批不写，下次重来：{str(e)[:120]}"), "pages": []}
            merge_plan = getattr(staged, "merge_plan", merge_plan)
            staged = self._forget_filter(wf, staged)
            with mc.batch(self.app) as ver:  # 这一批写了 / 删了哪几页：段里攒着，收尾按字节记一版（段外读盘会并进下一批）
                changed = self._apply(staged, roster, merge_plan=merge_plan)
                if changed:
                    await ver.arecord(f"relationships: {len(changed)} pages")
            if changed is None:  # 整批拒写：不当成「这次没有变化」，水位不动、下次重来（页被改过或数据正被替换，都不是成功推进）
                wf.code("apply_pages", {"error": "refused"}, status="failed")
                return {**wf.end("user_changed", "写人物页的时候这几页被改过：这一批不写，下次重来"), "pages": []}
            if changed:
                await self.app.memory.areindex()
            wf.code("apply_pages", {"written": [f"{s['kind']}:{s['slug']}" for s in changed]})
        # Identity questions only come from a live user-message pass. Backfill
        # may refresh old pages, but it must not manufacture new questions.
        candidates = out.get("maybe_same") if isinstance(out.get("maybe_same"), list) else []
        asked = 0
        if only is None and new_user and candidates:
            recent_texts = [r["content"][:mchars] for r in rows if r["role"] == "user"]
            for m in candidates:
                if isinstance(m, dict) and people_graph.ask(self, str(m.get("a") or ""), str(m.get("b") or ""), str(m.get("why") or ""),
                                                           recent_texts=recent_texts):
                    asked = 1
                    break
        if asked:
            wf.code("maybe_same", {"asked": asked})
        if only is not None:  # 存量重写：水位、排序都不动
            await self._index_version()
            if changed or asked:
                app.bus.emit(PEOPLE_UPDATED, {"pages": [f"{s['kind']}:{s['slug']}" for s in changed]})
            pages = [f"{s['kind']}:{s['slug']}" for s in changed]
            settled = [f"{k}:{s}" for k, s in only] if out.get("outcome") == NO_CHANGE else pages
            return {**wf.end("updated" if changed else "no_change", f"写了 {len(changed)} 页"), "pages": pages, "backfill_done": settled}
        # 水位在审查和写入都走完之后才推进：中途出错（写盘失败、审查以外的异常）这段窗口下次重来；审查挡掉的页是正常结果，照样推进
        self.db.kv_set("relationships.watermark", str(new_wm))
        self.db.kv_set("relationships.bootstrapped", "1")
        last_rank = float(self.db.kv_get("relationships.ranked_at") or 0)
        due = bool(changed) or (now() - last_rank > float(pol("rank.every_days", 7)) * 86400 and bool(self.roster()))
        wf.code("rank_branch", {"due": due})
        if due:
            await self._rank(wf, changed)
        await self._index_version()
        if changed or asked:
            app.bus.emit(PEOPLE_UPDATED, {"pages": [f"{s['kind']}:{s['slug']}" for s in changed]})
        res = wf.end("updated" if changed else "no_change", f"写了 {len(changed)} 页")
        return {**res, "pages": [f"{s['kind']}:{s['slug']}" for s in changed]}

    def _touched(self, roster: list[dict], blob: str, alias: dict[str, list[str]] | None = None) -> list[dict]:
        """这次可能要更新的旧页：名字、昵称、名、并进来的那些页原来的名字出现在窗口或 MEMORY.md 里。太短的名字（如“妈”）不做子串匹配（R-REL-28）。"""
        mn = int(pol("writer.touched_min_name_len", 2))
        also = lambda r: (alias or {}).get(r["slug"], []) if r["kind"] == "person" else []  # noqa: E731
        return [r for r in roster if any(n and len(n) >= mn and n in blob for n in (r["display_name"], r["nickname"], r["first_name"], *also(r)))]

    def _merge_start_snapshot(self) -> dict:
        """写手启动前的决定与圈子快照：之后原始合并计划依赖到哪些页/成员链，以这批事实为准。"""
        same = tuple(dict(r) for r in self.db.all(
            "SELECT pair_id,kind,a,b,state,made_by,reason,page,extra,created_at,updated_at FROM people_same ORDER BY created_at, rowid"))
        d, groups = self._dir("group"), {}
        if d.exists():
            for p in sorted(d.glob("*.md")):
                if p.name != "INDEX.md":
                    groups[p.stem] = p.read_text(encoding="utf-8")
        return {"same": same, "groups": groups}

    def _merge_plan(self, staged: list[dict], start_snapshot: dict, *, prior: _MergePlan | None = None) -> _MergePlan | None:
        """从一个内容版本的有效写集提取完整合并依赖，并与此前版本的原始计划合并后重算闭包。
        初稿和每次修复结果都走这里：新提出的 merge_into 增补依赖，修复丢页也不会抹掉旧依赖；
        相关圈子/成员链和派生写入范围随完整人物闭包重新计算。"""
        links = re.compile(r"\(\.\./people/([^/)]+?)\.md\)")
        edges = list(prior.edges) if prior else []
        pages = set(prior.pages) if prior else set()
        staged_groups = dict(prior.staged_groups) if prior else {}
        for s in staged:
            kind, slug = str(s.get("kind") or ""), str(s.get("slug") or "").strip()
            if slug:
                pages.add((kind, slug))
            if kind == "group" and slug:
                staged_groups[slug] = str(s.get("members") or "")
            if kind == "person" and s.get("merge_into"):
                dst = str(s.get("merge_into") or "").strip()
                if slug and dst and slug != dst and (slug, dst) not in edges:
                    edges.append((slug, dst))
        if not edges:
            return None
        people = {slug for edge in edges for slug in edge}
        if prior:
            people |= set(prior.people)
        changed = True
        while changed:  # 以前并过又保留的别名链也属于同一个人物依赖组。
            changed = False
            for row in start_snapshot.get("same", ()):
                if row.get("state") != "merged" or row.get("kind") != "person":
                    continue
                a, b = str(row.get("a") or ""), str(row.get("b") or "")
                if a and b and (a in people or b in people) and {a, b} - people:
                    people |= {a, b}
                    changed = True
        groups: set[str] = set()
        members: set[str] = set()

        def add_group(slug: str, text: str) -> None:
            found = set(links.findall(text or ""))
            if slug and found & people:
                groups.add(slug)
                members.update(found)

        for slug, text in start_snapshot.get("groups", {}).items():
            add_group(slug, text)
        for slug, text in staged_groups.items():
            found = set(links.findall(text))
            if found & people or slug in groups:
                groups.add(slug)
                members.update(found)
        return _MergePlan(tuple(edges), frozenset(people), frozenset(groups), frozenset(members), frozenset(pages),
                          start_snapshot, tuple(staged_groups.items()))

    def _apart_pairs(self, cx=None) -> list[tuple[str, str]]:
        if cx is not None:
            rows = cx.execute("SELECT a,b FROM people_same WHERE state='apart'").fetchall()
            return [(str(r[0]), str(r[1])) for r in rows]
        return [(str(r["a"]), str(r["b"])) for r in self.db.all("SELECT a,b FROM people_same WHERE state='apart'")]

    def _merge_refused(self, plan: _MergePlan | None, cx=None) -> bool:
        """最新用户拒绝是否命中原始合并依赖组：按每个合并连通分量核对；独立合并之间互不连坐。"""
        if plan is None:
            return False
        edges = set(plan.edges)
        parent: dict[str, str] = {}

        def find(x: str) -> str:
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for a, b in edges:
            union(str(a), str(b))
        # 已合并别名必须取“此刻”的数据库（事务内用同一 cx）：写手等待/复稿期间用户可能把另一人并进目标，
        # 固定 start_snapshot 会漏掉 C→B，从而放行与 A≠C 冲突的 A→B。
        try:
            if cx is not None:
                merged_rows = cx.execute("SELECT a,b FROM people_same WHERE state='merged' AND kind='person'").fetchall()
                pairs_cur = [(str(r[0] or ""), str(r[1] or "")) for r in merged_rows]
            else:
                pairs_cur = [(str(r["a"] or ""), str(r["b"] or ""))
                             for r in self.db.all("SELECT a,b FROM people_same WHERE state='merged' AND kind='person'")]
        except (sqlite3.Error, KeyError, TypeError, ValueError, AttributeError):
            pairs_cur = []
        for a, b in pairs_cur:
            if a and b:
                union(a, b)
        for a, b in self._apart_pairs(cx):
            if (a, b) in edges or (b, a) in edges:
                return True
            if a in parent and b in parent and find(a) == find(b):
                return True
        return False

    def _direct_merge_refused(self, staged: list[dict], cx=None) -> bool:
        apart = {frozenset((a, b)) for a, b in self._apart_pairs(cx)}
        for s in staged:
            target = str(s.get("merge_into") or "")
            if s.get("kind") == "person" and target and frozenset((str(s.get("slug") or ""), target)) in apart:
                return True
        return False

    def _stage(self, out: dict) -> list[dict]:
        return [{"kind": "person", **p} for p in out.get("people") or []] + [{"kind": "group", **g} for g in out.get("groups") or []]

    def _reconcile(self, staged: list[dict], roster: list[dict], also: list[dict] | None = None) -> tuple[list[dict], dict[str, list[str]], list[str]]:
        """代码对账（H5 verify_pages 第一层，R-REL-21）：按 slug 返回问题，不直接丢页，交给和审查同一次修复。
        群成员链了不存在的 slug 时悄悄去掉链接；超过 max_updates 的按写手给的顺序截掉（R-REL-17），截掉的 slug 记进步骤记录。"""
        max_bytes, max_updates = int(pol("pages.max_bytes", 8192)), int(pol("pages.max_updates", 24))
        if len(staged) > max_updates:
            staged, extra = staged[:max_updates], staged[max_updates:]
        else:
            extra = []
        probs: dict[str, list[str]] = {}
        en, M = int(i18n.effective(self.app) == "en"), RECONCILE
        known = {r["slug"] for r in roster if r["kind"] == "person"} | {s["slug"] for s in staged if s["kind"] == "person"}
        other = {(r["kind"], r["slug"]) for r in roster}
        bad_old = {(r["kind"], r["display_name"]): r["slug"] for r in roster if not SLUG.match(r["slug"])}
        apart = people_graph.apart(self.app)
        for s in staged:
            slug = s.get("slug") or ""
            old = bad_old.get((s["kind"], s.get("display_name")))
            if old and old != slug and SLUG.match(slug):
                s["renamed_from"] = old  # 主聊天以前直接写的中文文件名页：换成合规 slug，_apply 删旧文件
            if not SLUG.match(slug):
                probs.setdefault(slug, []).append(M["slug"][en])
                continue
            tgt = s.get("merge_into")
            if tgt and s["kind"] == "person" and frozenset((slug, tgt)) in apart:
                probs.setdefault(slug, []).append(M["apart"][en].format(slug=slug, tgt=tgt))
            if tgt and not any(x is not s and x["kind"] == s["kind"] and x.get("slug") == tgt for x in staged + (also or [])):
                probs.setdefault(slug, []).append(M["merge"][en].format(slug=slug, tgt=tgt))
            twin = "group" if s["kind"] == "person" else "person"
            if (twin, slug) in other:
                probs.setdefault(slug, []).append(M["twin_" + twin][en].format(slug=slug))
            if s["kind"] == "group" and s.get("members"):
                s["members"] = re.sub(r"\]\(\.\./people/([a-z0-9\-]+)\.md\)", lambda m: m.group(0) if m.group(1) in known else "]", s["members"])
            size = len(render_page(s["kind"], s, 0, "x").encode())
            if size > max_bytes:
                probs.setdefault(slug, []).append(M["size"][en].format(size=size, max=max_bytes))
        return staged, probs, [s.get("slug") or "" for s in extra]

    def _packet(self, items: list[dict]) -> str:
        max_bytes = int(pol("pages.max_bytes", 8192))
        return "\n\n".join(f'<staged kind="{s["kind"]}" slug="{s.get("slug") or ""}">\n{json.dumps(s, ensure_ascii=False)}\n</staged>\n'
                           f'<previous>\n{self.page_text(s["kind"], s.get("slug") or "")[:max_bytes] or "（新页）"}\n</previous>' for s in items)

    async def _judge_once(self, wf: Workflow, items: list[dict], transcript: str, step: str) -> dict[str, list[str]]:
        v = await wf.model(step, role="relationships_judge", llm_kind="relationships.judge", kind="judge", schema=obj({"verdicts": {"type": "array", "items": VERDICT}}),
                           tools=READ_TOOLS, max_tool_rounds=2, task=prompts.render("steps/rel_judge", transcript=transcript, staged=self._packet(items),
                                                                                    user_label="user" if i18n.effective(self.app) == "en" else "用户"))
        bad: dict[str, list[str]] = {}
        got = {x["reading"] for x in v.get("verdicts", [])}
        for x in v.get("verdicts", []):
            if x["verdict"] != "pass":
                for f in x.get("failing") or []:
                    bad.setdefault(f.get("slug", ""), []).append(f"{x['reading']}: {f.get('reason', '')}")
                if not x.get("failing"):  # 整批 hold/fail 没点名：全部不过
                    for s in items:
                        bad.setdefault(s["slug"], []).append(f"{x['reading']}: {x['verdict']}")
        for missing in {"evidence_grounded", "preservation"} - got:  # 漏判也按不过处理（H5：omitted verdict holds）
            for s in items:
                bad.setdefault(s["slug"], []).append(f"{missing}: " + ("no verdict given" if i18n.effective(self.app) == "en" else "没有给出判定"))
        return bad

    async def _judge(self, wf: Workflow, staged: list[dict], code_probs: dict[str, list[str]], transcript: str, roster: list[dict]) -> list[dict]:
        """judge 只看对账干净的页；对账问题和审查理由合在一起交给唯一一次修复（R-REL-21/22），修复后再对账 + 复审，还不过就不写。"""
        merge_plan = getattr(staged, "merge_plan", None)
        clean = [s for s in staged if (s.get("slug") or "") not in code_probs]
        try:
            bad = await self._judge_once(wf, clean, transcript, "verify_pages") if clean else {}
        except StepError as e:  # 审稿没交出结果（结构化交付形状修复、换模型都用尽）：没人把关就不写，也不当成「审过没问题」；水位不动，下次重来
            wf.code("verify_pages_failed", {"error": str(e)[:300], "staged": len(clean)}, status="failed")
            raise ReviewUnavailable(str(e)) from None
        for k, v in code_probs.items():
            bad[k] = v + bad.get(k, [])
        if not bad:
            return _BatchPages(staged, merge_plan=merge_plan)
        fix = [s for s in staged if (s.get("slug") or "") in bad]
        try:
            rep = await wf.model("repair_pages", role="relationships_writer", llm_kind="relationships.write", kind="repair", schema=PAGES_SCHEMA, tools=READ_TOOLS, max_tool_rounds=2,
                                 task=prompts.render("steps/rel_repair", staged=self._packet(fix), max_bytes=int(pol("pages.max_bytes", 8192)),
                                                     reasons="\n".join(f"- {k or '（空 slug）'}：{'；'.join(v)}" for k, v in bad.items())))
            repaired = self._stage(rep)
        except StepError:
            repaired = []
        # 修好的页按 slug 对回去；slug 被修复改掉的，按 (kind, display_name) 对回去
        want = {(s["kind"], s.get("slug") or "") for s in fix} | {(s["kind"], "name:" + str(s.get("display_name"))) for s in fix}
        retry = [r for r in repaired if (r["kind"], r.get("slug") or "") in want or (r["kind"], "name:" + str(r.get("display_name"))) in want]
        targets = {(r["kind"], r.get("merge_into")) for r in retry if r.get("merge_into")}  # 合并修复时一起交的目标页也要
        retry += [r for r in repaired if r not in retry and (r["kind"], r.get("slug")) in targets]
        passed = [s for s in staged if (s.get("slug") or "") not in bad]
        # 修复稿是新的内容版本：它首次提出的合并关系、相关圈子和派生写入范围要立刻进入依赖闭包。
        # 即使随后对账把源页挡掉、只留下目标页，原合并计划仍然保住整批拒绝的边界。
        # 修复稿里所有提出合并的页（即使源页 slug 不在本次修复清单、随后会被过滤）都是新的原始合并计划；
        # 只看过滤后的 retry 会丢掉“只要求修 B、修复稿把 A 并进 B”的拒绝边界。
        merge_plan = self._merge_plan(passed + repaired, self._merge_start_snapshot(), prior=merge_plan)
        retry, probs2, _ = self._reconcile(retry, roster, also=passed)
        retry = [s for s in retry if (s.get("slug") or "") not in probs2]
        try:
            bad2 = await self._judge_once(wf, retry, transcript, "verify_pages_recheck") if retry else {}
        except StepError as e:  # 修过的页没能复审：不放行（原来的问题还在），其余页照常
            wf.code("verify_pages_recheck_failed", {"error": str(e)[:300], "pages": len(retry)}, status="failed")
            bad2 = {s["slug"]: ["recheck unavailable"] for s in retry}
        fixed = [s for s in retry if s["slug"] not in bad2]
        redo = {(s["kind"], s["slug"]) for s in fixed}
        keep = [s for s in passed if (s["kind"], s.get("slug")) not in redo] + fixed
        wf.code("verify_pages_result", {"kept": [s["slug"] for s in keep], "held_out": sorted(set(bad) - {s["slug"] for s in keep}),
                                        "still_invalid": sorted(probs2)})
        return _BatchPages(keep, merge_plan=merge_plan)

    def _forget_filter(self, wf: Workflow, staged: list[dict]) -> list[dict]:
        """apply 之前挡掉被遗忘的人和圈子（R-REL-19）；记录里只写哈希前缀，不写名字。"""
        f = self._forgotten()
        keep, dropped = [], []
        for s in staged:
            if self._is_forgotten(s, f):
                dropped.append(name_hash(s.get("slug") or "")[:8])
                continue
            keep.append(s)
        alive = self._name_keys([r for r in self.roster() if r["kind"] == "person" and not self._is_forgotten(r, f)] + [s for s in keep if s["kind"] == "person"])
        for s in keep:
            if s["kind"] == "group" and s.get("members"):
                s["members"] = self._scrub_members(s["members"], f, alive)
        if dropped:
            wf.code("forget_filter", {"dropped": dropped})
        return keep

    def _apply(self, staged: list[dict], roster: list[dict], *, merge_plan: _MergePlan | None = None) -> list[dict] | None:
        """写这一批页。返回写成的那些页；返回 None = 整批被拒（页被用户改过 / 数据正在整份替换），这一次什么都没写。"""
        # 写手等待/审稿/修复阶段用户都可能在另一端否认；按原始合并依赖组复核，源页被修复丢掉也不能局部放行。
        if self._merge_refused(merge_plan) or self._direct_merge_refused(staged):
            return None
        ranks = {(r["kind"], r["slug"]): r["rank"] for r in roster}
        nxt = {k: max([r["rank"] for r in roster if r["kind"] == k and r["rank"] < 999] + [0]) + 1 for k in ("person", "group")}
        stamp = datetime.now(self.app.tasks.tz).strftime("%Y-%m-%d")
        done, files, merges, merge_extras, staged_groups = [], [], [], [], {}
        for s in staged:
            if s.get("merge_into"):
                tgt = s["merge_into"]
                if any(x is not s and x["kind"] == s["kind"] and x.get("slug") == tgt and not x.get("merge_into") for x in staged):  # 目标页这批一起写了才删源页
                    old = self.page_text(s["kind"], s["slug"])
                    if old and s["kind"] == "person":  # 并掉的那页存下来（他可以拆开），圈子里链到它的改链到留下的那页
                        extra = {"groups": []}
                        merges.append((s["slug"], tgt, old, "model", extra, s["kind"]))
                        merge_extras.append((extra, (s["slug"], tgt)))
                    files.append(mc.FileIntent(mc.rel_of(self.app, self._dir(s["kind"]) / f"{s['slug']}.md"), remove=True,
                                               expect_hash=mc.text_hash(old)))
                    done.append({**s, "merged": tgt})
                continue
            rank = ranks.get((s["kind"], s["slug"]))
            if s.get("renamed_from"):
                rank = ranks.get((s["kind"], s["renamed_from"]), rank)
                was = s.pop("renamed_from")
                files.append(mc.FileIntent(mc.rel_of(self.app, self._dir(s["kind"]) / f"{was}.md"), remove=True,
                                           expect_hash=mc.text_hash(self.page_text(s["kind"], was))))
            if rank is None or rank >= 999:  # 新页先排在同类最后，等下次排序（R-REL-25）
                rank = nxt[s["kind"]]
                nxt[s["kind"]] += 1
            self._dir(s["kind"]).mkdir(parents=True, exist_ok=True)
            after = render_page(s["kind"], s, rank, stamp)
            if s["kind"] == "group":
                staged_groups[s["slug"]] = after
            else:
                files.append(mc.FileIntent(mc.rel_of(self.app, self._dir(s["kind"]) / f"{s['slug']}.md"), after=after,
                                           expect_hash=mc.text_hash(self.page_text(s["kind"], s["slug"])) if self.page_text(s["kind"], s["slug"]) else None))
            done.append(s)
        group_edits, groups_by = people_graph.plan_relinks(self, [pair for _, pair in merge_extras], staged_groups)
        for slug, old, after in group_edits:
            files.append(mc.FileIntent(mc.rel_of(self.app, self._dir("group") / f"{slug}.md"), after=after,
                                       expect_hash=mc.text_hash(old) if old else None))
        for extra, pair in merge_extras:
            extra["groups"] = groups_by.get(pair, [])
        # 一批页面的写入是一段：派生（并页记录）在同一个事务里，写完才算这批成了
        def derive(cx, sec):
            # 和文件写入同一事务、同一把提交门再核一次最新 apart；命中时抛出让整个提交在落盘前回滚。
            if self._merge_refused(merge_plan, cx) or self._direct_merge_refused(staged, cx):
                raise _MergeRefused()
            return [people_graph.record_merge(self.app, *m) for m in merges]

        try:
            res = mc.commit(self.app, mc.Change(why="relationships apply", files=files, derive=derive))
        except _MergeRefused:
            log.warning("人物页这一批没写：用户已拒绝原合并计划中的一对人物")
            return None
        if not res.ok:  # 这一批里有页被用户改过：整批不写，也不算这一次跑成了（水位不推、下一轮拿新内容重来）
            log.warning("人物页这一批没写：%s", res.outcome)
            return None
        self.writes += 1
        return done

    @staticmethod
    def _rank_problem(order: list, rs: list[dict], lang: str = "zh") -> str:
        want = [r["slug"] for r in rs]
        if sorted(order) == sorted(want):
            return ""
        missing = sorted(set(want) - set(order))
        extra = sorted(set(order) - set(want))
        dup = sorted({x for x in order if order.count(x) > 1})
        w = ("missing", "extra", "duplicated", "; ") if lang == "en" else ("缺了", "多了", "重复", "；")
        return w[3].join(x for x in (f"{w[0]} {', '.join(missing)}" if missing else "", f"{w[1]} {', '.join(extra)}" if extra else "",
                                     f"{w[2]} {', '.join(dup)}" if dup else "") if x)

    async def _rank(self, wf: Workflow, changed: list[dict]) -> None:
        """排序（R-REL-24）：每个列表恰好覆盖名单里每个 slug 一次；不过就带着缺了/多了哪些，用同一个提示再问一次，还不过保留旧序。"""
        roster = self.roster()
        cap, hot = max(2, int(pol("rank.max", 60))), {(c["kind"], c["slug"]) for c in changed}
        tail: dict[str, list[dict]] = {}

        def head(rs: list[dict], key: str) -> list[dict]:  # 人多时只排前面的和这次变了的；其余的接在后面，相对顺序不变
            pick = [r for i, r in enumerate(rs) if i < cap or (r["kind"], r["slug"]) in hot]
            tail[key] = [r for r in rs if r not in pick]
            return pick

        people = head([r for r in roster if r["kind"] == "person"], "people")
        groups = head([r for r in roster if r["kind"] == "group"], "groups")
        seen = people_graph.view(self)["people"] if people_graph.on() else {}

        def fact(r: dict) -> str:  # 程序数到的来往，排序时的事实依据
            v = seen.get(r["slug"]) if r["kind"] == "person" else None
            bits = [f"最近来往 {v['_seen']}" if v and v["_seen"] else "", f"来往 {v['_n']} 条" if v and v["_n"] else "", f"他提到 {v['_said']} 次" if v and v["_said"] else ""]
            return "（" + "，".join(b for b in bits if b) + "）" if any(bits) else ""

        if len(people) + len(groups) < 2:
            wf.code("rank", {"skipped": "少于两页"})
            self.db.kv_set("relationships.ranked_at", str(now()))
            return
        lst = lambda rs, key: ("\n".join(f"- {r['slug']}（现 rank {r['rank']}）{r['display_name']}{fact(r)}：{r['summary']}" for r in rs) or "（无）") + (  # noqa: E731
            f"\n（名单里还有 {len(tail[key])} 个没列出来，都排在这些后面，不用管）" if tail[key] else "")
        schema = obj({"people": {"type": "array", "items": S}, "groups": {"type": "array", "items": S}})
        en = i18n.effective(self.app) == "en"
        changed_txt = "\n".join(f"- {c['kind']}:{c['slug']}" for c in changed) or ("(No pages changed this time; this is the routine weekly ranking.)" if en
                                                                               else "（这次没有页面变化，是每周例行排序）")
        retry, out, pending = "", None, {"people": people, "groups": groups}
        applied: dict[str, list[str]] = {}
        for attempt in (0, 1):
            task = prompts.render("steps/rel_rank", people=lst(people, "people"), groups=lst(groups, "groups"), changed=changed_txt, retry=retry)
            try:
                out = await wf.model("rank" if attempt == 0 else "rank_repair", role="relationships_judge", llm_kind="relationships.judge", kind="ranker" if attempt == 0 else "repair",
                                     allow_no_change=True, schema=schema, task=task)
            except StepError:
                return
            self.db.kv_set("relationships.ranked_at", str(now()))
            if out.get("outcome") == NO_CHANGE:
                break
            reasons = []
            for key, rs in list(pending.items()):
                order = out.get(key) or []
                prob = self._rank_problem(order, rs, "en" if en else "zh")
                wf.code(f"verify_rank_{key}", {"ok": not prob, "attempt": attempt, "got": len(order), "want": len(rs)})
                if prob:
                    reasons.append(f"{key}{': ' if en else '：'}{prob}")
                    continue
                applied[key] = order
                del pending[key]
            if not reasons:
                break
            retry = ("Your last lists were incomplete. Fix the problems below this time (if they are still wrong, the old order is kept):\n"
                     if i18n.effective(self.app) == "en" else "上一次交的列表不完整，这次照下面的问题改好（还不对就保留旧序）：\n") + "\n".join(f"- {r}" for r in reasons)
        with mc.batch(self.app) as ver:  # 位次一次改很多页：一段攒完记一版，段外不读盘
            for key, order in applied.items():
                kind = "person" if key == "people" else "group"
                for i, slug in enumerate(order + [r["slug"] for r in tail[key]], 1):
                    p = self._dir(kind) / f"{slug}.md"
                    meta, body = yamlish.split_frontmatter(p.read_text(encoding="utf-8"))
                    if i > len(order) and meta.get("rank") == i:
                        continue  # 没参加这次排序的：位次没变就不重写
                    meta["rank"] = i
                    old_text = yamlish.with_frontmatter(meta, body)
                    mc.save(self.app, p, old_text, why=f"rank {slug}", expect_hash=mc.text_hash(p.read_text(encoding="utf-8")))
            self.writes += 1
            if applied:
                await ver.arecord("relationships: rank")
        wf.code("apply_ranks", applied)

    def render_indexes(self, commit: bool = True) -> None:
        """INDEX.md 标题按语言版本（R-REL-30）；每行“[名字](slug.md)（昵称）：一行摘要”（摘要的第一句，index.line_chars 以内；整段在那一页里），按 rank 排。"""
        self.writes += 1
        roster = self.roster()
        titles = INDEX_TITLES.get(i18n.effective(self.app), INDEX_TITLES["zh"])
        sep = ": " if i18n.effective(self.app) == "en" else "："
        n = max(8, int(pol("index.line_chars", 60)))
        idx: list[mc.FileIntent] = []
        for kind, rel, title in (("person", PEOPLE_INDEX, titles[0]), ("group", GROUPS_INDEX, titles[1])):
            rows = [r for r in roster if r["kind"] == kind]
            if not rows and not (self.ws.root / rel).exists():
                continue
            nick = (lambda n: f" ({n})") if sep == ": " else (lambda n: f"（{n}）")
            lines = [f"- [{r['display_name']}]({r['slug']}.md)" + (nick(r["nickname"]) if r["nickname"] and r["nickname"] != r["display_name"] else "")
                     + f"{sep}{one_line(r['summary'], n)}" for r in rows]
            idx.append(mc.FileIntent(rel, after=title + "\n\n" + "\n".join(lines) + "\n"))
        if commit:  # 单独调用：这两页自己一版（按字节记）
            with mc.batch(self.app) as ver:
                mc.commit(self.app, mc.Change(why="people indexes", files=idx))
                ver.record("relationships: index")
        else:  # 外面那一段（人物页一批 / 遗忘 / 并页）会把这几个字节一起记进它那一版
            mc.commit(self.app, mc.Change(why="people indexes", files=idx))

    async def _index_version(self) -> None:
        """只把两张索引页记一版（协程里的收尾用）。"""
        with mc.batch(self.app) as ver:
            self.render_indexes(commit=False)
            await ver.arecord("relationships: index")


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（没有表，管人物 / 圈子页）：scope.people 里点名的人物页整页删（名字哈希进遗忘清单，以后不会建回来），圈子里链到他的成员行删掉。
    删了几页留在 scope.result["people_removed"]。只在活库做。"""
    rs = getattr(app, "relationships", None)
    if scope.archive or rs is None or not scope.people:
        return {}
    out = rs.forget(slugs=list(scope.people), kind="person")
    scope.result["people_removed"] = out["removed"]
    return {}
