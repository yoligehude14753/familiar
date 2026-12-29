# 遗忘（B:memory-design M-FGT-1～11）：forget.plan 只读地找出所有副本、按日常类别报给模型；用户明确同意后 forget.confirm 执行。
# 执行：删匹配行（MEMORY/USER/日记/人物页/相处总结/dream）→ claim 链 forgotten 并清空文字 → 来源消息进遗忘围栏 → 压缩摘要换占位
#   → 把 plan 那次工具调用的 queries 抹掉 → reindex → memory.updated{forgotten}。记忆页逐条删除 memory.forget 删行后调 cascade 连带撤回。
# 用法：app.forget.plan(["阿杰"], sid)；app.forget.confirm(plan_id, sid)；app.forget.cascade("MEMORY.md", "- 喜欢美式咖啡")
from __future__ import annotations

import functools
import hashlib
import itertools
import json
import logging
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Iterator

from ..base import design, jsonx, locale as i18n
from . import forget_block, forget_run
from ..store import tables as tb
from ..store.db import dumps, new_id, now
from ..store.events import DELETE_EVENTS, MEMORY_UPDATED
from .forget_run import REDACTED_QUERY  # noqa: F401  旧调用方从这里取
from ..base.textsim import overlap
from ..store.workspace import write_atomic
from . import memory_commit as mc

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..store.workspace import Workspace
    from ..conf.config import Config
    from ..store.db import DB

# 类别的用户可见名（spec §5）；内部路径、表名、claim id 不回给模型
LABELS = {
    "memory": {"zh": "长期记忆", "en": "Long-term memory"},
    "profile": {"zh": "关于你的画像", "en": "Your profile"},
    "diary": {"zh": "记忆日记", "en": "Memory notes"},
    "people": {"zh": "你身边的人", "en": "People in your life"},
    "alignment": {"zh": "我对我们相处的总结", "en": "How we work together"},
    "summaries": {"zh": "早前对话的摘要", "en": "Summaries of earlier chats"},
    "chats": {"zh": "聊天记录里写到它的那几行", "en": "Lines in your chat history that mention it"},
    "persona": {"zh": "我的设定和笔记", "en": "My own setup and notes"},
    "promises": {"zh": "答应过你的事的记录", "en": "Record of things I promised you"},
    "todos": {"zh": "待办清单", "en": "To-do lists"},
    "followups": {"zh": "目标、提醒和点子", "en": "Goals, reminders and ideas"},
    "observations": {"zh": "原始材料", "en": "Source material"},
    "background": {"zh": "后台留下的记录（步骤、主动消息、手机任务、动态）", "en": "Background records (steps, proactive messages, phone tasks, feed)"},
    "skills": {"zh": "你的技能里记着的", "en": "What your skills noted down"},
    "projects": {"zh": "「跟上你在做的事」里理出的项目", "en": "Projects from “Keep up with what you're doing”"},
}
log = logging.getLogger("pam.forget")
SWEEP_LABEL = {"skills": "skills", "projects": "projects", "diary": "diary", "summaries": "summaries", "messages": "chats", "todos": "todos", "alignment": "alignment", "people": "people"}  # 其余层（变化记录、步骤、主动、事件、手机、目标每圈、动态）合成 background
# K17 artifact-inventory：常驻的设定文件也算副本（SOUL/IDENTITY/HEARTBEAT/AGENTS/TOOLS）；IDENTITY.md 的 frontmatter 不动（清单在 store/tables.FILE_SURFACES 的 persona 面）
LIMIT_HISTORY = {"zh": "工作区里的历史版本还留着旧内容", "en": "Older versions in the workspace history still contain it"}
# 照实说（companion §3.6）：聊天原话里写到它的行会删掉（聊天页也看不到了），整条消息不删；模型改写过的说法挡不住
CHAT_KEPT = {"zh": "聊天记录里写到它的那几行会删掉，聊天页也看不到了；换了说法提到的挡不住",
             "en": "Lines in your chat history that mention it are removed, including from the chat page; mentions in other words can't be caught"}
FOLLOWUP_NOTE = {"zh": "目标、提醒或点子里还用到它，要改得另外问用户（照审批规则）", "en": "Goals, reminders or ideas still use it; ask the user separately before changing them"}
REMOVED = {"zh": "（已按你的要求删去）", "en": "(Removed at your request)"}
PLAN_KV = "forget.plan:"
SNAP_KV = "forget.snap:"  # 计划那一次的命中快照（按说法哈希存一份，执行完就删）：用户同意删什么 === 实际删什么 === 核验什么


def _terms_key(terms: list[str]) -> str:
    return hashlib.sha256("\x1f".join(sorted({str(t).strip().lower() for t in terms if str(t or "").strip()})).encode("utf-8")).hexdigest()[:16]


def _snap_digest(snap: dict) -> str:
    """快照摘要（内容哈希）：点名的 id 和行号一起算，同一批命中同一个摘要；审计和计划里记的就是它（不含原文）。"""
    body = {k: v for k, v in snap.items() if not k.startswith("_") and k not in ("digest", "created_at", "inventory")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _stored(snap: dict) -> str:
    return dumps({k: v for k, v in snap.items() if not k.startswith("_")})


def _line_payload(f: "Forget", rel: str, nums: set[int]) -> dict:
    """补偿队列要记的：行号 + 这几行原文的摘要哈希（不存原文）。重试时先按哈希核对，对不上就不按旧行号删别人的新内容。"""
    lines = f.ws.read(rel).splitlines()
    want = [lines[i - 1] for i in sorted(nums) if 0 < i <= len(lines)]
    return {"lines": sorted(nums), "digest": hashlib.sha256("\n".join(want).encode("utf-8")).hexdigest()[:16]}
# 同意不由程序认字（UNIFY-SPEC 2026-11-16）：他回「好」「嗯，清吧」「等等先别」「只删日记那部分」是不是同意，由主模型对着本轮上下文判断，同意才调 forget.confirm；
# 程序只守来源（tools.source_error：触发这一轮的必须是他本人发的消息、这一轮没读过外来内容）和流程（计划在、没过期、不太宽、同一对话、计划之后他又发过话）。
_SPLIT = re.compile(r"[,，、;；|\n]+")
_CJK = re.compile(r"[\u3400-\u9fff]")
UNBLOCKED_KV = "forget.unblocked:"  # 记忆页刚解除的话题（撤销用）
UNDO_S = 600
# {"terms": [...], "exclude": [...], "topics": [{label, terms, at}]}：整主题遗忘后不再收、不再推断。他说过一次「忘掉 / 别记」是 topics 里的一条：
# label 是给他看、也交给写记忆的那几步判断用的话题；terms 是这一条下面的说法，只用来按字面挡写入（forget_block），不显示
BLOCK_KV = "forget.blocked_topics"
# 只存了说法、没记话题名的那些归成一条时用的名字：{0}、{1} 是头两个说法
ABOUT = {"zh": ("和{0}有关的事", "和{0}、{1}有关的事", "和{0}、{1}等有关的事"),
         "en": ("Things about {0}", "Things about {0} and {1}", "Things about {0}, {1} and more")}
# 写记忆的几步共用的标准里，接在「他说过别记、要求忘掉的不记」后面的那句事实（steps/memory_standard 的 {{no_record}}）；没有话题时不出
NO_RECORD = "他说过不要记的话题：{}。"
_KEEP_AT = object()
_LABEL = re.compile(r"^([^\s\-#<*][^：:\n]{0,24}[：:])")


def pol(key: str, default):
    return design.policy("memory").get(key, default)


from .forget_block import _term_re, term_hit  # noqa: E402,F401  匹配规则只在 forget_block 一处，旧调用方从这里取


# 观察一行拿去 term_hit 的文字（正文在冷表 b，原始引用 / 实体在热表 o），和 f"{text} {raw_ref or ''} {entities or ''}" 逐字相同（text、entities 不会是 NULL）
OBS_TEXT = "b.text || ' ' || COALESCE(o.raw_ref,'') || ' ' || COALESCE(o.entities,'')"
OBS_HOT_TEXT = "COALESCE(entities,'') || ' ' || COALESCE(event,'') || ' ' || COALESCE(raw_ref,'')"
_ODD_FOLD = ("\u0130", "\u212a")  # lower() 之后变出 ASCII 字母的非 ASCII 字母（İ、开尔文符号）：SQLite 的 lower() 不认，含它们的行一律留下


def maybe_hit_sql(terms: list[str], expr: str = OBS_TEXT) -> tuple[str, list]:
    """term_hit 的必要条件（小写后含某个说法）先在库里筛，筛出来的行照旧逐行 term_hit，结果不变：
    观察表整表搬进 Python 逐行正则，一次遗忘预览、执行各要十几秒，还一直占着库锁、和事件循环抢 GIL。
    说法里有非 ASCII 的大小写字母（SQLite lower() 不转）就不筛。返回 (" WHERE …" 或 "", 参数)。"""
    ts = [t for t in terms if t]
    if not ts or any(ord(c) > 127 and c.lower() != c.upper() for t in ts for c in t):
        return "", []
    conds = [f"instr(lower({expr}), ?) > 0"] * len(ts) + [f"instr({expr}, ?) > 0"] * len(_ODD_FOLD)
    return " WHERE (" + " OR ".join(conds) + ")", [*ts, *_ODD_FOLD]


def terms_where(terms: list[str], expr: str = OBS_TEXT) -> str:
    """maybe_hit_sql 的参数换成 SQL 字面量、去掉开头的 " WHERE "：给要把条件交到别的进程（forget_scan 子进程）的地方用。筛不了返回 ""。
    占位符先按「?」切开再拼：说法里带「?」也不会错位。"""
    if any("\x00" in t for t in terms):  # 字面量里的 NUL 会让 SQLite 截断语句（C12-12）：带 NUL 的说法不筛，交给逐行 term_hit
        return ""
    cond, args = maybe_hit_sql(terms, expr)
    if not cond:
        return ""
    parts = cond.split("?")
    cond = parts[0] + "".join("'" + str(a).replace("'", "''") + "'" + parts[i + 1] for i, a in enumerate(args))
    return cond[len(" WHERE "):]


OBS_BATCH = 1000


def _obs_select(cols: str) -> str:
    """obs_hits 的列名（不带表名）→ 热表 o / 冷表 b 上的列。"""
    return ", ".join(f"b.{c}" if c == "text" else f"o.{c}" for c in (x.strip() for x in cols.split(",")))


def _has_table(db, name: str) -> bool:
    try:
        return bool(db.one("SELECT 1 AS x FROM sqlite_master WHERE type='table' AND name=?", (name,)))
    except (AttributeError, TypeError, ValueError):
        return False


def _scan_page(path, table, cols, where, spec, limit):
    """子进程按行号顺序流式匹配。预览统计只回数字，取行号时多看一行判断是否有下一页。"""
    from . import heavy_workers

    hit = forget_run.make_hit(*spec)
    sql = heavy_workers._sql(table, cols, where, False) + " ORDER BY rowid"
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
        rows = conn.execute(sql)
        hits = (r[0] for r in rows if hit(" ".join(str(x or "") for x in r[1:])))
        if not limit:
            return sum(1 for _ in hits), []
        page = list(itertools.islice(hits, limit + 1))
        return len(page), page[:limit]


def _scan_table(app, db, table, cols, where, spec, limit):
    from . import heavy_workers

    workers = heavy_workers.scan_workers()
    if workers > 1 and heavy_workers.off_loop(app) is not None and not where:
        # scan_hits 会在 Core 已有的进程池分段。每个进程最多交回一页的一部分，
        # 任一进程可能到顶时仍用下方有序分页取全集，不能把截断的行号当成完整预览。
        cap = 16384 // workers
        args = (str(db.path), table, tuple(cols), where, (*spec, cap), workers)
        key = f"{table}:" + hashlib.sha1(json.dumps(args, ensure_ascii=False).encode()).hexdigest()[:12]
        ids = heavy_workers.heavy_sync(app, "forget_scan", key, heavy_workers.scan_hits, *args, label=f"遗忘扫描 {table}")
        if len(ids) < cap:
            return len(ids), ids[:limit]
    key = f"{table}:" + hashlib.sha1(json.dumps([cols, where, spec, limit], ensure_ascii=False).encode()).hexdigest()[:12]
    return heavy_workers.heavy_sync(app, "forget_scan", key, _scan_page, str(db.path), table, cols, where, spec,
                                    limit, label=f"遗忘扫描 {table}")


def _obs_rids(app, db, table, cols, where, spec):
    """主库和 agent 库共用分页。按最后一个命中行号续扫，不丢后面的材料。"""
    after = None
    while True:
        cond = where
        if after is not None:
            cond = (f"({where}) AND " if where else "") + f"rowid > {after}"
        # 即使全是 64 位行号，16,384 个的 pickle 也小于 256 KiB。
        scanned, page = _scan_table(app, db, table, cols, cond, spec, 16384)
        yield from page
        if len(page) == scanned:
            return
        after = page[-1]


def _obs_source_hits(db, obs_table: str, body_table: str, cols: str, terms: list[str], app=None, exclude: tuple | list = ()) -> Iterator[dict]:
    if not (_has_table(db, obs_table) and _has_table(db, body_table)):
        return
    sel = _obs_select(cols)
    join = f"{obs_table} o JOIN {body_table} b ON b.obs_id=o.id"
    from . import heavy_workers

    top = db.one(f'SELECT MAX(rowid) AS n FROM "{body_table}"') if app is not None and getattr(db, "path", None) else None
    if top and (top["n"] or 0) >= heavy_workers.SCAN_MIN_ROWS:
        spec = (list(terms), tuple(exclude), [], 0.0)
        seen: set[str] = set()
        for table, key, fields in ((body_table, "b.rowid", ("text",)),
                                   (obs_table, "o.rowid", ("entities", "event", "raw_ref"))):
            rids = _obs_rids(app, db, table, fields, "", spec)
            while part := list(itertools.islice(rids, 500)):
                for r in db.all(f"SELECT o.id AS _obs, {sel} FROM {join} WHERE {key} IN ({','.join('?' * len(part))})", part):
                    if r["_obs"] not in seen:
                        seen.add(r["_obs"])
                        yield {k: v for k, v in r.items() if k != "_obs"}
        return
    where, args = maybe_hit_sql(terms, "b.text || ' ' || " + OBS_HOT_TEXT)
    cond = " AND " + where[len(" WHERE "):] if where else ""
    span = db.one(f"SELECT MIN(rowid) AS lo, MAX(rowid) AS hi FROM {obs_table}") or {}
    if span.get("lo") is None:
        return
    for a in range(span["lo"], span["hi"] + 1, OBS_BATCH):
        yield from db.all(f"SELECT {sel} FROM {join} WHERE o.rowid >= ? AND o.rowid < ?{cond}", (a, a + OBS_BATCH, *args))
        time.sleep(0.004)  # 真让出一下：库锁不公平，sleep(0) 后本线程马上又拿到，事件循环里等锁的读排不上


def obs_hits(db, cols: str, terms: list[str], app=None, exclude: tuple | list = (), agent_db=None) -> Iterator[dict]:
    """观察里命中这些说法的行（调用方再逐行 term_hit 也无妨）。正文在冷表 observation_bodies，原始引用和实体在热表：各比各的，按观察 id 合起来取回。
    搜索两处：pam.db 的 observations / observation_bodies，以及 agent_sessions.db 的 agent_observations / agent_observation_bodies（T1 拆库后）。
    给了 app（遗忘计划、预览、整主题遗忘都在记忆线程里调）：比对交给重活入口 forget_scan 在子进程里做（大表分段并行，候选按 term_hit 复判），
    这里只按命中的行号取回——不再在本线程里分批读库、和事件循环抢库锁（实测一次计划卡事件循环 3 s）。表不大 / 没有重活入口时原样在本线程里分批读。"""
    if db is None and app is not None:
        db = getattr(app, "db", None)
    if db is not None:
        yield from _obs_source_hits(db, "observations", "observation_bodies", cols, terms, app, exclude)
    agent = agent_db if agent_db is not None else (getattr(app, "agent_db", None) if app is not None else None)
    if agent is not None and agent is not db:
        yield from _obs_source_hits(agent, "agent_observations", "agent_observation_bodies", cols, terms, app, exclude)
    elif db is not None:
        # T1 还没合入 / 测试把 agent 表放在主库：同名 agent 表也查（不存在就跳过）
        yield from _obs_source_hits(db, "agent_observations", "agent_observation_bodies", cols, terms, app, exclude)


def covered(line: str, by: str) -> float:
    """line 自己的字面有多少落在 by 里：只看被删的这一行，长条目里含着的短标签行（「关系：朋友」）不算它说的。"""
    from ..feeds.ideas import trigrams

    x = trigrams(line)
    return len(x & trigrams(by)) / len(x) if x else 0.0


class Forget:
    def recover_cards(self) -> int:
        """开机时调（jobs/boot 经 app.forget 触达，jobs 不直接 import tasking）：把上次停在「正在忘」的遗忘卡放回失败。"""
        from ..tasking import forget_card

        return forget_card.recover(self.app, self.db)

    def __init__(self, app: "App", db: "DB", cfg: "Config", ws: "Workspace", bus: "EventBus"):
        self.app = app
        self.db = db
        self.cfg = cfg
        self.ws = ws
        self.bus = bus
        self._last_replay: dict | None = None  # tombstone_replay 最近一次的状态（换库 / 恢复旧备份后「墓碑回放没有」）

    def lang(self) -> str:
        return i18n.effective(self.app)

    def label(self, cat: str) -> str:
        return LABELS[cat].get(self.lang(), LABELS[cat]["zh"])

    # ---------- 找副本（只读） ----------
    @staticmethod
    def _terms(queries: list[str]) -> list[str]:
        """手动整主题的关键词列表支持「求职 面试、简历」；单独的短语保留空格。聊天计划始终逐条保留原说法。"""
        out: list[str] = []
        for q in queries:
            if not isinstance(q, str):
                continue
            parts = _SPLIT.split(q)
            for part in parts:
                part = part.strip()
                out += [s.lower() for s in (part.split() if len(parts) > 1 and _CJK.search(part) else [part]) if len(s) >= 2]
        return list(dict.fromkeys(out))

    def _hit(self, text: str, terms: list[str]) -> bool:
        return term_hit(text, terms, getattr(self, "_exclude", ()))

    def _people_exclude(self, terms: list[str]) -> list[str]:
        """名单里其他人的名字里含着要忘的说法（忘“李明”时的“李明华”）：先把这些名字遮掉再匹配，免得连带删掉别人。"""
        rs = getattr(self.app, "relationships", None)
        out = set()
        for r in rs.roster() if rs else []:
            for n in (r["display_name"], r["nickname"], r["first_name"]):
                low = (n or "").strip().lower()
                if low and low not in terms and any(t in low for t in terms):
                    out.add(low)
        return sorted(out, key=len, reverse=True)

    def _files(self) -> list[tuple[str, str]]:
        """(类别, 相对路径)：清册（store/tables.py 的 FILE_SURFACES）展开出来的、可以原地删行的文件。
        以前这张清单硬写在这里，和 plan 的条数、核验的面各维护一份；现在三处都从同一个清册读。"""
        out: list[tuple[str, str]] = []
        for s in tb.file_surfaces():
            if s.forget_mode != "lines":
                continue
            root = self.ws.root if s.root == "ws" else self.cfg.data_dir
            for pat in s.paths:
                for p in sorted(Path(root).glob(pat)):
                    if not p.is_file():
                        continue
                    rel = p.relative_to(root).as_posix()
                    if p.name in s.exclude or rel in s.exclude:
                        continue
                    out.append((s.user_category, rel))
        return out

    def _derived(self, terms: list[str], gone: set[str]) -> tuple[list[str], list[str]]:
        """同一份观察、条目和结论链用于预览和执行，包括改写后只剩来源关联的副本。"""
        items = [r["item_id"] for r in self.db.all("SELECT item_id, text, source_ref FROM memory_items")
                 if self._hit(r["text"], terms) or any(x[4:] in gone for x in (r["source_ref"] or "").split(",") if x.startswith("obs:"))]
        dead_items = set(items)
        claims = []
        for r in self.db.all("SELECT claim_id, text, quote, source_ref, evidence FROM memory_claims WHERE status!='forgotten' OR text!=''"):
            src = {x[4:] for x in (r["source_ref"] or "").split(",") if x.startswith("obs:")}
            try:
                ev = json.loads(r["evidence"] or "[]") or []
            except ValueError:
                ev = []
            ev_items = {e.get("item") for e in ev if isinstance(e, dict)}
            if self._hit(f"{r['text']} {r['quote'] or ''}", terms) or src & gone or ev_items & dead_items:
                claims.append(r["claim_id"])
        return items, sorted(self._claim_chain(set(claims)))

    def _message_candidates(self, terms: list[str]) -> Iterator[dict]:
        """三个字段各自判词边界和遮名，再按消息合并。大库不把所有聊天正文一次搬进记忆线程。"""
        from . import heavy_workers

        sql = "SELECT message_id, role, name, reply_to, content, tool_calls, meta FROM messages"
        top = self.db.one("SELECT MAX(rowid) AS n FROM messages")
        if not getattr(self.db, "path", None) or (top["n"] or 0) < heavy_workers.SCAN_MIN_ROWS:
            yield from self.db.all(sql)
            return
        spec = (terms, tuple(self._exclude), [], 0.0)
        ids = {rid for col in ("content", "tool_calls", "meta")
               for rid in _obs_rids(self.app, self.db, "messages", (col,), "", spec)}
        for part in forget_run.chunks(sorted(ids)):
            yield from self.db.all(f"{sql} WHERE rowid IN ({','.join('?' * len(part))}) ORDER BY rowid", part)

    def _matches(self, terms: list[str], *, planning: bool = False) -> dict:
        self._exclude = sorted(set(self._people_exclude(terms)) | set(getattr(self, "_extra_exclude", ())), key=len, reverse=True)
        lines: list[dict] = []
        for cat, rel in self._files():
            rows = self.ws.read(rel).splitlines()
            skip = self._frontmatter(rows)
            for i, ln in enumerate(rows, 1):
                # 人物 / 圈子页 frontmatter 里的 summary 也要查：它会被重渲进 INDEX.md，每轮注入主聊天
                fm_ok = cat == "people" and i <= skip and ln.startswith("summary:")
                if (i <= skip and not fm_ok) or ln.startswith("#") or not ln.strip() or not self._hit(ln, terms):
                    continue
                lines.append({"cat": cat, "file": rel, "line": i})
        # 观察的热列和正文各自匹配，同 ingest.forget；一个观察只算一次。
        hits = (r["id"] for r in obs_hits(self.db, "id, text, entities, event, raw_ref", terms, self.app, self._exclude)
                if self._hit(r["text"], terms) or self._hit(forget_run.row_text(r, ("entities", "event", "raw_ref")), terms))
        obs = list(itertools.islice(hits, pol("forget.max_lines", 12) + 1) if planning else hits)
        items, claims = self._derived(terms, set(obs))
        summaries, msgs, tool_msgs = [], [], []
        # 消息按 ID 点名一次。工具结果、参数和推理里的回显也要清理和核验，不另算一条原话。
        echoed, duplicate_fields = set(), 0
        for r in self._message_candidates(terms):
            body = self._hit(r["content"], terms)
            fields = self._hit(r["tool_calls"], terms) + self._hit(r["meta"], terms)
            if not body and not fields:
                continue
            mid = r["message_id"]
            duplicate_fields += body + fields - 1
            if body and '"compaction": true' in (r["meta"] or ""):
                summaries.append(mid)
            elif body and r["role"] != "tool":
                msgs.append(mid)
            else:
                tool_msgs.append(mid)
                if (r["role"] == "tool" and r["name"] in ("memory.search", "memory.note", "forget.plan")
                        or r["role"] == "assistant" and r["reply_to"]):
                    echoed.add(mid)
        goals = [r["goal_id"] for r in self.db.all("SELECT goal_id, title, summary, description FROM goals")
                 if self._hit(f"{r['title']} {r['summary']} {r['description']}", terms)]
        tasks = [r["job_id"] for r in self.db.all("SELECT job_id, title, prompt FROM tasks") if self._hit(f"{r['title']} {r['prompt']}", terms)]
        ideas = [r["idea_id"] for r in self.db.all("SELECT idea_id, title, summary, rationale, action FROM ideas")
                 if self._hit(f"{r['title']} {r['summary']} {r['rationale']} {r['action']}", terms)]
        from .memory_portrait import REL as portrait_path

        # 与 drop_lines 一样按原文匹配，不能用记忆页换过品牌名的展示文本。
        portrait = self._hit(self.ws.read(portrait_path), terms) if getattr(self.app, "portrait", None) else False
        promises = [i for i, ln in enumerate(self._promise_lines()) if self._hit(ln, terms)]
        todos = [(r["session_id"], i) for r in self.db.all("SELECT session_id, items FROM todos")
                 for i, it in enumerate(json.loads(r["items"] or "[]")) if self._hit(it.get("text", ""), terms)]
        # 会话标题 / 摘要也是他的东西被召回的一张脸（聊天列表、侧栏）：清册里 sessions 是 hook，plan 的数也要算上
        sessions = [r["session_id"] for r in self.db.all("SELECT session_id, title, summary FROM sessions")
                    if self._hit(f"{r['title'] or ''} {r['summary'] or ''}", terms)]
        return {"lines": lines, "claims": claims, "items": items, "summaries": summaries, "messages": msgs, "tool_msgs": tool_msgs, "goals": goals,
                "tasks": tasks, "ideas": ideas, "portrait": portrait, "promises": promises, "todos": todos, "sessions": sessions,
                "observations": obs, "_echoed": echoed, "_duplicate_fields": duplicate_fields}

    # ---------- 命中快照（plan / confirm / verified_clean 的同一份） ----------
    def snapshot(self, terms: list[str], *, planning: bool = False,
                 request_id: str | None = None) -> dict:  # default-ok: 非聊天快照没有请求消息，任何原话都不排除
        """一次扫描出来的「这件事现在在哪儿」：plan 报的条数、confirm 删的行、最后核验的面都读它。
        plan 时算一份存进计划里（用户同意删什么 === 实际删什么），执行时没有计划才现算一份。"""
        m = self._matches(terms, planning=planning)
        if request_id in m["messages"]:
            m["_echoed"].add(request_id)
        if planning and not self.too_broad(m):
            m["other_counts"] = self._other_counts(terms, m)
        snap = {"terms": list(terms), "lines": [{"cat": x["cat"], "file": x["file"], "line": x["line"]} for x in m["lines"]],
                "claims": list(m["claims"]), "items": list(m["items"]), "summaries": list(m["summaries"]),
                "messages": list(m["messages"]), "tool_msgs": list(m["tool_msgs"]), "sessions": list(m["sessions"]),
                "goals": list(m["goals"]), "tasks": list(m["tasks"]), "ideas": list(m["ideas"]),
                "todos": [[sid, i] for sid, i in m["todos"]], "promises": list(m["promises"]), "portrait": bool(m["portrait"]),
                "observations": list(m.get("observations") or []),
                "other_counts": m.get("other_counts", {}),
                "inventory": tb.inventory_digest(), "created_at": now()}
        if planning:
            files: dict[str, set[int]] = {}
            for x in m["lines"]:
                files.setdefault(x["file"], set()).add(x["line"])
            snap["file_digests"] = {rel: _line_payload(self, rel, nums)["digest"] for rel, nums in files.items()}
        snap["terms_key"] = _terms_key(terms)
        snap["digest"] = _snap_digest(snap)
        snap["_m"] = m
        return snap

    @staticmethod
    def _view(snap: dict) -> dict:
        """存回来的快照（JSON 里没有扫描结果对象）→ 执行代码要的形状。"""
        return {**{k: snap.get(k) or [] for k in ("lines", "claims", "items", "summaries", "messages", "tool_msgs", "sessions",
                                                  "goals", "tasks", "ideas", "promises", "observations")},
                "portrait": bool(snap.get("portrait")), "todos": [tuple(x) for x in snap.get("todos") or []],
                "other_counts": snap.get("other_counts", {})}

    def snapshot_of(self, terms: list[str]) -> dict:
        """计划那一次的命中快照：同一批说法有存着还没用过的那份就用它（用户同意删什么 === 实际删什么 === 核验什么）。"""
        raw = self.db.kv_get(SNAP_KV + _terms_key(terms))
        if raw:
            try:
                snap = json.loads(raw)
            except ValueError:
                snap = None
            if snap and snap.get("terms") == list(terms):
                return snap
        return self.snapshot(terms)

    @staticmethod
    def _frontmatter(rows: list[str]) -> int:
        """开头 --- … --- 的行数（IDENTITY.md 的旋钮），这些行不搜、不删。"""
        if not rows or rows[0].strip() != "---":
            return 0
        return next((i + 1 for i in range(1, len(rows)) if rows[i].strip() == "---"), 0)

    def _promise_path(self):
        return self.cfg.data_dir / "promises.jsonl"

    def _promise_lines(self) -> list[str]:
        p = self._promise_path()
        return p.read_text(encoding="utf-8").splitlines() if p.exists() else []

    def _message_log_counts(self, scope, d, name, cols, cond, large) -> tuple[int, int]:
        """返回命中行数和其中已有来源消息的副本数。大表沿用行号分页，避免一次回传全部命中。"""
        extra = ("type",) if name == "events" else ("turn_ref",)
        if large:
            ids = _obs_rids(self.app, self.db, name, cols, cond, scope.spec_fn())
            fields = "type, payload" if name == "events" else "turn_ref"
            rows = (r for part in itertools.batched(ids, 500)
                    for r in d.all(f"SELECT {fields} FROM {name} WHERE rowid IN ({','.join('?' * len(part))})", part))
        else:
            rows = scope.hit_rows(d, name, cols, extra=extra)
        n = copies = 0
        for r in rows:
            n += 1
            if name == "events":
                if r["type"] not in DELETE_EVENTS:
                    continue
                mid = jsonx.loads_obj(r["payload"], {}).get("message_id")
            else:
                mid = r["turn_ref"]
            if isinstance(mid, str) and mid in scope.fence:
                copies += 1
        return n, copies

    def _other_counts(self, terms: list[str], m: dict) -> dict[str, int]:
        """按执行清册统计其余表。大表只回传条数，按来源连带清理的记录与文字命中取并集。"""
        from . import heavy_workers

        chain = set(m["claims"])
        fence = set(m["messages"]) | set(m["tool_msgs"]) | self._sources(chain)
        scope = forget_run.make_scope(self.app, terms, chain=chain, fence=fence)
        d = scope.conn(self.app)
        counts: dict[str, int] = {}
        covered_tables = {"messages", "sessions", "compactions", "todos", "memory_claims", "memory_items", "memory_fts",
                          "observations", "observation_bodies", "agent_observations", "agent_observation_bodies"}
        for name, t in tb.all_tables().items():
            if name in covered_tables or t.on_hit in ("none", "keep") or not d.has(name):
                continue
            cols = tuple(c for c in t.text_cols if c in d.cols(name))
            if not cols and name != "memory_evidence":
                continue
            db = d._db_for_table(name)
            top = db.one(f'SELECT MAX(rowid) AS n FROM "{name}"')
            large = (top["n"] or 0) >= heavy_workers.SCAN_MIN_ROWS and getattr(db, "path", None)
            cond = "" if large else forget_run.prefilter(scope, cols)
            links = {}
            if t.message_col and fence:
                links[t.message_col] = fence
            if name in ("memory_changes", "memory_corrections", "memory_evidence") and chain:
                links["claim_id"] = chain
                if name == "memory_changes":
                    links["other_claim_id"] = chain
            if name in ("events", "memory_recall_log") and fence:
                # 推送按 message_id、召回日志按输入消息 turn_ref 关联。原始行数仍进快照，新增命中必须重新确认。
                n, copies = self._message_log_counts(scope, d, name, cols, cond, large)
                m["_background_copies"] = m.get("_background_copies", 0) + copies
            elif name == "proactive_triggers":
                keys = tuple(c for c in ("title", "detail", "refs", "claim_hints", "payload") if c in d.cols(name))
                obs_refs = {f"obs:{oid}" for oid in m["observations"]}
                claim_refs = {f"claim:{cid}" for cid in chain}
                n = 0
                for r in d.scan(", ".join(("kind", "origin", *keys)), name):
                    if scope.hit(scope.row_text(r, keys)) or any(mid in (r.get("refs") or "") for mid in fence):
                        refs = jsonx.loads_obj(r.get("refs"), [])
                        # _collect_claims 可能在预览后才生成这份投影。只认全部来源都在本计划里的记录。
                        if (r["kind"] == "background" and r["origin"] == "claims" and refs
                                and all(isinstance(ref, str) and ref in claim_refs for ref in refs)):
                            m["_claim_copies"] = m.get("_claim_copies", 0) + 1
                            continue
                        n += 1
                        if any(ref in obs_refs for ref in refs if isinstance(ref, str)):
                            m["_background_copies"] = m.get("_background_copies", 0) + 1
            elif name == "memory_evidence":
                n = sum(r["claim_id"] in chain or (r["source_ref"] or "").split(":", 1)[-1] in fence
                        for r in d.scan("claim_id, source_ref", name))
            elif not links and large:
                n, _ = _scan_table(self.app, db, name, cols, cond, scope.spec_fn(), 0)
            else:
                sel = ", ".join(dict.fromkeys((*cols, *links)))
                rows = d.scan_where(sel, name, cond) if cond and not links else d.scan(sel, name)
                n = 0
                for r in rows:
                    linked = any(r[k] in ids for k, ids in links.items())
                    if linked or scope.hit(scope.row_text(r, cols)):
                        n += 1
                    if linked and name == "hybrid_inputs":
                        m["_background_copies"] = m.get("_background_copies", 0) + 1
            if n:
                cat = tb.category(name)
                counts[cat] = counts.get(cat, 0) + n
        store = getattr(getattr(self.app, "diary", None), "store", None)
        if store is not None:
            from .diary import OWNER

            cursor = None
            while True:
                entries, cursor, more, _ = store.list(OWNER, limit=90, cursor=cursor)
                n = sum(scope.hit(x.title) or scope.hit(x.diary) for x in entries)
                if n:
                    counts["diary"] = counts.get("diary", 0) + n
                if not more:
                    break
        al = getattr(self.app, "alignment", None)  # 修复线索（REPAIR_THREADS）里的匹配条（B:self-improvement）
        n_al = al.drop_threads(terms, dry=True) if al else 0
        if n_al:
            counts["alignment"] = counts.get("alignment", 0) + n_al
        from ..tools.skills.skills import skill_hits

        skills = [h["title"] or h["name"] for h in skill_hits(self.app, scope.hit)]
        if skills:
            counts["skills"] = len(skills)
            m["_skills"] = skills
        return counts

    def _counts(self, m: dict) -> dict[str, int]:
        """按类别计数；长期记忆 = MEMORY.md 匹配行 + 记下的条目 + 待整理的条目，有内容才出现（不会报“0 条”）。
        类别词一律来自清册（tables.FILE_SURFACES / FACE），和实际删的、核验的是同一个词。"""
        counts = dict(m.get("other_counts") or {})
        for x in m["lines"]:
            counts[x["cat"]] = counts.get(x["cat"], 0) + 1
        for key, cat in (("claims", "memory"), ("items", "memory"),
                         ("sessions", "chats"), ("summaries", "summaries"), ("promises", "promises"), ("todos", "todos"),
                         ("observations", "observations"), ("background", "background")):
            if m.get(key):
                counts[cat] = counts.get(cat, 0) + len(m[key])
        if m.get("portrait"):
            counts["profile"] = counts.get("profile", 0) + 1
        ids = set(m["messages"]) | set(m["tool_msgs"])
        counts["chats"] = counts.get("chats", 0) + len(ids - m.get("_echoed", set()))
        counts["background"] = counts.get("background", 0) - m.get("_background_copies", 0)
        return {k: n for k, n in counts.items() if n}

    def plan(self, queries: list[str], sid: str | None, *,
             request_id: str | None = None) -> dict:  # default-ok: 只有聊天工具传入已核实的触发消息，其他调用要统计所有消息
        """M-FGT-2：只读。内部定位只存在服务端的 plan 里，返回给模型的只有类别和条数。"""
        terms = [t for t in forget_block.phrases(queries) if len(t) >= 2]
        if not terms:
            return {"error": "queries 至少给一个两字以上的说法"}
        snap = self.snapshot(terms, planning=True, request_id=request_id)
        m = snap["_m"]
        counts = self._counts(m)
        skills = m.get("_skills", [])
        cats = [{"category": self.label(c), "count": n, **({"names": skills} if c == "skills" else {})} for c, n in counts.items()]
        follow = len(m["goals"]) + len(m["tasks"]) + len(m["ideas"])
        pid = new_id("fgp")
        plan_rec = {"terms": terms, "sid": sid, "created_at": now(), "snapshot": {k: v for k, v in snap.items() if not k.startswith("_")},
                    "digest": snap["digest"], "request_id": request_id, "counts": counts,
                    "inventory": snap["inventory"]}
        if self.too_broad(m):
            # 超限只保存拒绝凭据。没有可执行快照，也不把截断的候选行数当作完整预览。
            self.db.kv_set(PLAN_KV + pid, dumps({"sid": sid, "created_at": plan_rec["created_at"], "too_broad": True}))
            return {"plan_id": pid, "too_broad": True, "categories": [],
                    "note": "这几个说法太宽，会连带删掉不相干的内容。换成更具体、只指那件事的说法重新调 forget.plan。"}
        self.db.kv_set(PLAN_KV + pid, dumps(plan_rec))
        self.db.kv_set(SNAP_KV + snap["terms_key"], _stored(snap))
        nothing = not counts and not follow
        return {"plan_id": pid, "categories": cats, "found": not nothing,
                "followups": [{"category": self.label("followups"), "count": follow, "note": FOLLOWUP_NOTE[self.lang()]}] if follow else [],
                "irreversible": True, "limits": [LIMIT_HISTORY[self.lang()], CHAT_KEPT[self.lang()]],
                "note": "按 categories 用日常的话告诉用户会清掉哪几类、清不掉什么，问一句要不要清；用户明确同意后才调 forget.confirm。不要复述那件事。"}

    # ---------- 混合：Mac 按云端的遗忘记录清本机副本 ----------
    # 云端是遗忘的执行方；Mac 上的派生副本（待上送日志、发给云端的调用参数与结果、输入队列……）由 Mac 自己按同一条记录再清一遍。
    # 禁用表（forget_block）里写入时刻更晚的说法由 Mac 带着游标来取（hybrid 的 forget.pull），清完才推进游标；钩子幂等，没清完的下次重做。
    def mirror_pull(self, after: float, limit: int = 50) -> list[dict]:
        """云端：给 Mac 禁用表里 created_at 更晚的说法，同一时刻写进表的归成一条：{at, terms, fence: []}（fence 留空，保持旧格式）。
        迁移来的老说法 created_at 为 0，不再下发（旧版已按遗忘记录下发过）。"""
        groups: dict[float, list[str]] = {}
        for r in self.db.all("SELECT term, created_at FROM forget_block WHERE created_at > ? ORDER BY created_at, rowid", (float(after),)):
            at = float(r["created_at"])
            if at not in groups and len(groups) >= limit:
                break
            groups.setdefault(at, []).append(r["term"])
        return [{"at": at, "terms": terms, "fence": []} for at, terms in groups.items()]

    async def mirror_apply(self, entries: list[dict]) -> list[float]:
        """Mac：按记录清本机副本（放进记忆操作线程，和别的遗忘排同一条队）。返回清完的几条的 at（按顺序，遇到没清完的就停）。"""
        from . import memory_ops

        return await memory_ops.run(self.app, self._mirror_apply_now, entries)

    def _mirror_apply_now(self, entries: list[dict]) -> list[float]:
        done: list[float] = []
        for e in entries:
            terms = [t for t in e.get("terms") or [] if isinstance(t, str) and t]
            fence = tuple(x for x in e.get("fence") or [] if isinstance(x, str))
            if terms:
                failed = forget_run.failed(forget_run.run(self.app, forget_run.make_scope(self.app, terms, fence=fence)))
                if failed:
                    log.warning("本机遗忘有 %d 处没清完，下次重做：%s", len(failed), "; ".join(failed))
                    break
            done.append(float(e["at"]))
        return done

    def too_broad(self, m: dict) -> bool:
        """原文（含文件、聊天、记忆和材料）合计受限；后台派生记录另按同一上限检查。"""
        counts = self._counts(m)
        copies = counts.get("background", 0)
        if max(sum(counts.values()) - copies, copies) > pol("forget.max_lines", 12):
            return True
        protect = set(pol("forget.protect_rule_files", ["AGENTS.md", "TOOLS.md"]))
        return any(x["file"] in protect for x in m["lines"])

    def _check_scope(self, plan: dict) -> dict | None:
        """确认不能扩张到预览以外。预览卡及它自己的推送也会被清理，但不是用户要忘掉的旧记录。"""
        terms, approved = plan["terms"], plan.get("snapshot")
        if not approved or "other_counts" not in approved:
            return {"reason": "stale_plan", "error": "请重新预览要忘掉的内容，再确认。"}
        current = self.snapshot(terms, planning=True, request_id=plan.get("request_id"))
        m = current["_m"]
        copies = {}
        if card := plan.get("card"):
            row = self.db.one("SELECT data, state, message_id FROM presentations WHERE presentation_id=?", (card,))
            fence = set(m["messages"]) | set(m["tool_msgs"]) | self._sources(set(m["claims"]))
            if row and (row["message_id"] in fence or self._hit(f"{row['data']} {row['state']}", terms)):
                copies["chats"] = 1
            # 仅排除本卡宿主和确认本计划那一步的推理回显。新正文、工具参数和检索结果仍改变范围。
            echoes = (m["_echoed"] & set(current["tool_msgs"])) - set(approved["tool_msgs"])
            if row and echoes:
                pid = jsonx.loads_obj(row["data"], {}).get("plan_id")
                for r in self.db.all("SELECT message_id, reply_to, tool_calls FROM messages WHERE session_id=?"
                                     " AND role='assistant' AND created_at>=?", (plan["sid"], plan["created_at"])):
                    mid = r["message_id"]
                    if mid not in echoes or self._hit(r["tool_calls"], terms):
                        continue
                    if mid == row["message_id"] and r["reply_to"] == plan.get("request_id") and not r["tool_calls"]:
                        current["tool_msgs"].remove(mid)
                        continue
                    calls = jsonx.loads_obj(r["tool_calls"], [])
                    if len(calls) == 1 and isinstance(calls[0], dict):
                        fn = jsonx.loads_obj(calls[0].get("function"), {})
                        args = jsonx.loads_obj(fn.get("arguments"), {})
                        name = fn.get("name")
                        if pid and args.get("plan_id") == pid and (name in ("forget.confirm", "forget__confirm")
                                                                  or name == "forget" and args.get("action") == "confirm"):
                            current["tool_msgs"].remove(mid)
            events = self.db.all("SELECT payload FROM events WHERE session_id=? AND type='delta.presentation' AND ts>=?",
                                 (plan["sid"], plan["created_at"]))
            copies["background"] = sum(jsonx.loads_obj(r["payload"], {}).get("presentation_id") == card and self._hit(r["payload"], terms) for r in events)
        for cat, n in copies.items():
            other = current["other_counts"]
            if n and cat in other:
                other[cat] -= n
                if not other[cat]:
                    del other[cat]
        if self.too_broad(m) or self._counts(m) != plan.get("counts") or _snap_digest(current) != approved["digest"]:
            return {"reason": "scope_changed", "error": "要忘掉的内容已变化，请重新预览后再确认。"}
        approved["_preview_copies"] = copies
        approved["_message_copies"] = {"chats": len(m["_echoed"]) + m["_duplicate_fields"],
                                       "background": m.get("_background_copies", 0) + m.get("_claim_copies", 0)}
        return None

    def confirm(self, plan_id: str, sid: str | None) -> dict:
        """M-FGT-5：plan 存在、没过期，且在 plan 之后用户又发过一条消息，才执行。那句话是不是同意由模型判断（forget.confirm 只在他同意时才调）。"""
        err = self.check(plan_id, sid)
        if err:
            return err
        p = json.loads(self.db.kv_get(PLAN_KV + plan_id))
        if err := self._check_scope(p):
            return err
        # 先写禁用表、提交，再删现有数据：和摄取并发时，摄取要么先提交（随后删得到），要么在自己的事务里查表看到（解除走 memory.topics.unblock）
        self.block(p["terms"], label=p.get("topic"))
        out = self.execute(p["terms"], session_id=p.get("sid") or sid, since=p["created_at"], snap=p.get("snapshot"))
        self.db.kv_set(PLAN_KV + plan_id, None)
        out["blocked"] = True
        out["note"] = out["note"] + (" 最后加一句「以后也不再记关于这件事的了」。" if self.lang() != "en" else " End with one line saying you won't note this topic again.")
        return out

    def check(self, plan_id: str, sid: str | None) -> dict | None:
        """confirm 前的判断（计划在、没过期、不太宽、同一对话、plan 之后他又发过话）：不行返回 {error}，行返回 None"""
        raw = self.db.kv_get(PLAN_KV + (plan_id or ""))
        if not raw:
            return {"reason": "stale_plan", "error": "没有这份遗忘计划：先调 forget.plan"}
        p = json.loads(raw)
        if now() - p["created_at"] > pol("forget.plan_ttl_min", 30) * 60:
            self.db.kv_set(PLAN_KV + plan_id, None)
            return {"reason": "stale_plan", "error": "这份计划已过期：重新调 forget.plan，再问一次用户"}
        if p.get("too_broad"):
            return {"reason": "too_broad", "error": "这份计划的说法太宽，不能执行：换更具体的说法重新调 forget.plan"}
        if p.get("sid") and p["sid"] != sid:
            return {"error": "这份遗忘计划属于另一个对话，请回到原对话确认"}
        psid = p.get("sid") or sid
        if psid:
            last = self.db.one("SELECT content FROM messages WHERE session_id=? AND role='user' AND created_at>?"
                               f" AND COALESCE({jsonx.sql_meta('meta', '$.hidden')},0) IN (0,'false')"
                               f" AND COALESCE({jsonx.sql_meta('meta', '$.origin')},'chat') IN ('chat','voice') AND {jsonx.sql_meta('meta', '$.comm')} IS NULL"
                               " ORDER BY created_at DESC, rowid DESC LIMIT 1", (psid, p["created_at"]))
            if not last:
                return {"reason": "needs_confirmation", "error": "还没有用户明确同意：先把计划告诉用户、等他回复同意再调"}
        return None

    # ---------- 执行 ----------
    def execute(self, terms: list[str], session_id: str | None = None, since: float | None = None, claim_ids: list[str] | None = None,
                snap: dict | None = None) -> dict:
        """按说法删现有数据（恢复备份后 forget_block.reapply 也调它）。备份包不重写：恢复时再按墓碑和禁用表删一遍。
        整段在数据面生命周期锁里（和备份 / 恢复 / 换库互斥），顺序是：
          先写墓碑 + 同步删索引（一个 DB 事务）→ 清 Markdown 文件（失败入持久补偿队列，不当成功）→ 各属主钩子清库里的行 → 按同一份命中快照核验。

        这一路要删好几处（几个文件的行、claim 行、画像、答应的事的记录、人物页索引）：外面再攒成一段（mc.batch），收尾按段里实际落下的
        字节与删除名单记一版 `memory: forget`，不在段外让版本线程读盘——读发生在排队之后，下一笔可能已经落盘，
        这一版的说明就和内容对不上了（b7 的同源问题，多文件合并提交也一样中）。嵌套的属主（人物页 / 画像 / 撤回）各开一段、各记一版。
        段在锁外层：版本是在数据面锁放开之后才交出去的（记版本不用占着生命周期锁）。"""
        with mc.batch(self.app) as ver:
            with forget_run.DATA_LIFECYCLE.hold("forget"):
                return self._execute(terms, session_id, since, claim_ids, ver, snap)

    def _execute(self, terms: list[str], session_id: str | None, since: float | None, claim_ids: list[str] | None,
                 ver: mc.Batch, snap: dict | None = None) -> dict:
        if isinstance(snap, str):  # 计划里存过一份（JSON）：照它执行，不重新扫
            try:
                snap = json.loads(snap)
            except ValueError:
                snap = None
        snap = snap if isinstance(snap, dict) and snap.get("terms") else self.snapshot_of(terms)
        m = snap.get("_m") or self._view(snap)
        forget_run.ready(self.db)
        cleared: dict[str, int] = {}
        residues: list[str] = []
        self._last_errors = []
        self._last_scope = None
        # 人物页：名字对得上的整页走 relationships.forget（名字哈希进它的遗忘清单，以后不会建回来）
        rs = getattr(self.app, "relationships", None)
        # 只认名字、昵称、slug 和说法完全一样的页（子串会把“李明华”“Joanne”也算进来）；遗忘清单由 relationships 按那页自己的名字记
        people = [r["slug"] for r in (rs.roster() if rs else []) if r["kind"] == "person"
                  and any((x or "").strip().lower() in terms for x in (r["slug"], r["display_name"], r["nickname"], r["first_name"]))]
        ids = set(claim_ids or []) | set(snap.get("claims") or [])
        chain = self._claim_chain(ids)
        # 1) 墓碑 + 索引：加锁后第一个事务就落盘。墓碑落了以后，重建索引 / 恢复旧备份都按它回放，删掉的东西回不来
        audit_id = self._seal(terms, chain, snap, session_id=session_id)
        # 2) 文件：写不进去是失败，不是「0 条」——标记进补偿队列，核验时算残留
        by_file: dict[str, list[dict]] = {}
        lines = self._matches(terms)["lines"] if people else m["lines"]
        for x in lines:
            by_file.setdefault(x["file"], []).append(x)
        for rel, xs in by_file.items():
            nums = {x["line"] for x in xs}
            n, ok = self._scrub_file(rel, nums, expect=snap.get("file_digests", {}).get(rel))
            if ok and n:
                cat = xs[0]["cat"]
                cleared[cat] = cleared.get(cat, 0) + n
            elif not ok:
                forget_run.compensate(self.db, "file", rel, _line_payload(self, rel, nums), claim_id=audit_id,
                                      error="write_refused")
                residues.append(rel)
        claim_files = self._scrub_claim_lines(chain)
        fence = set(m["messages"]) | set(m["tool_msgs"]) | self._sources(chain)
        # 3) 数据库里的副本各归各的属主钩子清（清册 tables.py）；这里只点名范围、汇总数。条目按快照点名的删，围栏记下这次的来源消息
        obs_keys = tuple(snap.get("observations") or [])
        # 按匹配的消息清工具参数。传整段会话会把历史上无关的遗忘计划也改掉。
        scope = forget_run.make_scope(self.app, terms, chain=chain, fence=fence, people=tuple(people),
                                      keys={"memory_items": tuple(snap.get("items") or []), "observations": obs_keys,
                                            "agent_observations": obs_keys, "observation_bodies": obs_keys,
                                            "agent_observation_bodies": obs_keys},
                                      exclude=tuple(self._exclude))
        self._last_scope = scope
        from .studying import TOPICS_KV

        invalidate_topics = chain and self.db.kv_get(TOPICS_KV)
        self._run(cleared, scope)
        # 撤回结论时 studying 会失效整份主题缓存，这一次失效不代表额外删了一条用户记录。
        if invalidate_topics and self._last_tables.get("pam.mem.studying:forget"):
            cleared["background"] -= 1
            if not cleared["background"]:
                del cleared["background"]
        for cat, n in snap.get("_preview_copies", {}).items():
            table = "presentations" if cat == "chats" else "events"
            if n and self._last_tables.get(table, 0) >= n:
                cleared[cat] -= n
                if not cleared[cat]:
                    del cleared[cat]
        # 消息钩子按字段报告写入次数，日志和推送按物理行报告。只扣除本次复查已定位的副本。
        for cat, n in snap.get("_message_copies", {}).items():
            if n and cleared.get(cat, 0) >= n:
                cleared[cat] -= n
                if not cleared[cat]:
                    del cleared[cat]
        self._last_labels = scope.result.get("labels", 0)
        mem = cleared.pop("memory", 0) + scope.result.get("claims", 0) + scope.result.get("items", 0)
        if mem:
            cleared["memory"] = mem
        if m["portrait"]:  # 「我了解的你」画像：只删写到它的行
            try:
                if self.app.portrait.drop_lines(lambda ln: self._hit(ln, terms)):
                    cleared["profile"] = cleared.get("profile", 0) + 1
            except OSError:
                forget_run.compensate(self.db, "portrait", "portrait.md", {}, claim_id=audit_id, error="write_refused")
                residues.append("portrait")
        if m["promises"]:
            drop = set(m["promises"])
            keep = [ln for i, ln in enumerate(self._promise_lines()) if i not in drop]
            text = "".join(ln + "\n" for ln in keep)
            try:
                write_atomic(self._promise_path(), text)
                if mc.inside(self.app, self._promise_path()):  # 承诺记录在数据目录下、不在工作区里时不进版本（它本来也不在版本库里）
                    ver.put(mc.rel_of(self.app, self._promise_path()), text)  # 直接写的这一份也按字节进这一版
                cleared["promises"] = len(drop)
            except OSError:  # 写不进去不是「删了」：进补偿队列，核验时算残留
                forget_run.compensate(self.db, "promises", "promises.jsonl", {"rows": sorted(drop)}, claim_id=audit_id, error="write_refused")
                residues.append("promises")
        if rs and any(rel.startswith(("memory/people/", "memory/groups/")) for rel in by_file):
            rs.render_indexes(commit=False)  # 别的页 summary 里的提及删了，INDEX.md 跟着重渲
        ver.record("memory: forget")  # 这一版按段里落下的字节与删除名单记（不是段外读盘）
        self.app.memory.reindex()
        forget_run.replay(self.app)  # 重建把还在活着的源里的行写回索引：按墓碑再清掉（fts5 虚表不能建触发器）
        forget_run.drain(self.app, forget=self)  # 上一次没清成的文件，趁这次一起补
        if claim_files:
            from .memory_files import files_changed

            for rel in sorted(claim_files):
                files_changed(self.app, rel)
        # 升级前快照按各属主钩子的报告在 _run 里清；文件行 / 画像 / 承诺 / claim 行是这一层删的，
        # 没进 forget_run.run 的报告层数，所以只要这一层真的删过东西，核验前也要把快照清掉。
        run_deleted = bool(self._last_tables) or forget_run.deletions_occurred(scope=scope)
        if not run_deleted and forget_run.deletions_occurred(scope=scope, cleared=cleared, files_deleted=bool(claim_files)):
            for err in forget_run.drop_upgrade_copies(self.app):
                self._last_errors.append(err)
        self.bus.emit(MEMORY_UPDATED, {"forgotten": sum(cleared.values())})
        remaining = [LIMIT_HISTORY[self.lang()], CHAT_KEPT[self.lang()]]
        if m["goals"] or m["tasks"] or m["ideas"]:
            remaining.append(FOLLOWUP_NOTE[self.lang()])
        errors = list(self._last_errors or [])
        clean, residues = self._verify(snap, terms, audit_id, residues)
        if errors:
            clean = False
            residues = sorted(set(residues) | {f"error:{e}" for e in errors})
        forget_run.audit(self.db, "forget", "all", sum(cleared.values()), digest=snap.get("digest") or "", detail={k: v for k, v in cleared.items()},
                         session_id=session_id)
        self.db.kv_set(SNAP_KV + (snap.get("terms_key") or _terms_key(terms)), None)  # 这份快照用过了：下次重新算
        if not cleared:  # 什么都没删到：不能说“忘掉了”，也不能说“核对过没有残留”
            return {"cleared": [], "deleted": 0, "remaining": remaining, "verified_clean": False, "residue": residues, "errors": errors,
                    "note": "这次一条都没删掉（deleted=0）：照实告诉用户没找到能删的内容，问他具体指哪件事、换个说法再试；不要说已经忘掉或已核对。"}
        return {"cleared": [{"category": self.label(c), "count": n} for c, n in cleared.items()], "deleted": sum(cleared.values()), "remaining": remaining,
                "verified_clean": clean, "residue": residues, "errors": errors,
                "note": "按 cleared 说清掉了哪几类、各几条（以这里的数为准）、按 remaining 说还剩什么；verified_clean 为 true 才说“忘掉了”。不要复述那件事。"}

    # ---------- 墓碑 / 核验 ----------
    def _seal(self, terms: list[str], chain: set[str], snap: dict, *, session_id: str | None = None) -> str:
        """加锁后的第一个事务：写墓碑（说法 ≥2 字 + 结论编号）并同步删索引，再记一条只追加的审计。
        返回 audit_id（补偿队列的行挂在它下面，核验时按它查）。"""
        with self.db.write() as c:
            forget_run.tombstone(c, terms, chain, category=tb.category("memory_claims"), session_id=session_id)
            n_fts = forget_run._replay_in(self.db, c)
        log.info("遗忘墓碑：%d 条结论、%d 个说法；索引先清 %d 行", len(chain), len(terms), n_fts)
        return forget_run.audit(self.db, "forget_seal", "memory", len(chain) + len(terms), digest=snap.get("digest") or "",
                                detail={"claims": len(chain), "terms": len(terms), "fts": n_fts}, session_id=session_id)

    def _verify(self, snap: dict, terms: list[str], audit_id: str, residues: list[str]) -> tuple[bool, list[str]]:
        """按同一份命中快照核验（M-FGT-8）：复用 forget_run.verify_scope 复扫全部用户可见表（含 agent_sessions.db）、
        快照点名的编号、文件面 / INDEX.md、memory_fts、补偿队列、升级 / 迁移快照；任何表 / 钩子报错也进残留并否定 clean。"""
        bad = list(residues)
        scope = getattr(self, "_last_scope", None) or forget_run.make_scope(self.app, terms, exclude=tuple(getattr(self, "_exclude", ())))
        bad += forget_run.verify_scope(self.app, scope, snap=snap, audit_id=audit_id)
        bad += [f"error:{e}" for e in (getattr(self, "_last_errors", None) or [])]
        return not bad, sorted(set(bad))

    def retry_compensation(self, job: dict) -> bool:
        """补偿队列的一条：按记下的行号再清一次。返回是否清掉了（文件改了 / 行号对不上就留着下次再试）。"""
        kind, target = job["kind"], job["target"]
        payload = json.loads(job["payload"] or "{}") or {}
        if kind == "file":
            nums = {int(x) for x in payload.get("lines") or []}
            n, ok = self._scrub_file(target, nums, expect=payload.get("digest"))
            if ok and n:
                self.ws.commit("memory: forget compensation").result()
            return ok and n > 0
        if kind == "promises":
            drop = {int(x) for x in payload.get("rows") or []}
            keep = [ln for i, ln in enumerate(self._promise_lines()) if i not in drop]
            write_atomic(self._promise_path(), "".join(ln + "\n" for ln in keep))
            return True
        if kind == "portrait":
            return bool(self.app.portrait.drop_lines(lambda ln: self._hit(ln, list(self._blocked_terms()))))
        return True

    def _blocked_terms(self) -> list[str]:
        from . import forget_block

        return forget_block.rules(self.db)[0]

    def tombstone_replay(self) -> dict:
        """恢复旧备份 / 换库之后按墓碑回放（forget_block.reapply 调）：说法按 execute 再删一遍，结论编号直接置遗忘。
        备份包里带回来的旧内容靠这一步挡住——包里可能没有墓碑，本机的墓碑是隐私表、换库时和包里的取并集，所以还在。

        读墓碑要**原始 sqlite3 连接**（口径同 forget_run.replay 里 _replay_in 的 c；DB 包装只有 one/all），所以这里开一段
        db.write() 拿 c，不把 self.db 传下去（V7：传 DB 包装 → AttributeError → 回放整段没跑、已删内容复活）。
        返回值带 replayed：哪一步没跑成（failed / error）都写在里面，上层据此能报「墓碑没回放」；不假装跑成了。"""
        forget_run.ready(self.db)
        with self.db.write() as c:  # 只读这几行，事务很短：换库收尾这条路上这点代价换的是口径统一
            terms = forget_run.tombstone_terms(c)
            claims = forget_run.tombstone_claims(c)
        out: dict = {"terms": len(terms), "claims": len(claims), "failed": []}
        if claims:
            scope = forget_run.make_scope(self.app, (), chain=frozenset(claims))
            reports = self._replay_step("claims", out, lambda: forget_run.run(self.app, scope))
            if reports is not None:
                failed_claims = forget_run.failed(reports)
                if failed_claims:
                    out["failed"].append("claims")
                    log.warning("墓碑回放：claims 有 %d 处没清完：%s", len(failed_claims), "; ".join(failed_claims))
                out["claims_settled"] = scope.result.get("claims", 0)
        if terms:
            got = self._replay_step("terms", out, lambda: self.execute(terms))
            if got is not None:
                out["deleted"] = got.get("deleted", 0)
                terms_bad = bool(got.get("errors") or got.get("residue")
                                 or (got.get("verified_clean") is not True and got.get("deleted", 0) > 0))
                if terms_bad:
                    out["failed"].append("terms")
                    log.warning("墓碑回放：terms 这一步没清干净（errors=%s residue=%s）", got.get("errors"), got.get("residue"))
        fts = self._replay_step("fts", out, lambda: forget_run.replay(self.app))
        if fts is not None:
            out["fts"] = fts
        out["replayed"] = not out["failed"]
        if not out["replayed"]:
            out["note"] = "墓碑没回放：包里带回来的已删内容可能还在"
            log.error("墓碑没回放（失败：%s）：包里带回来的已删内容可能还在，已删内容可能复活", ", ".join(out["failed"]))
        self._last_replay = out  # 最近一次回放的状态：调用点漏看返回值时，也能从这里查「墓碑到底回放没有」
        return out

    def _replay_step(self, name: str, out: dict, fn):
        """墓碑回放的一步。可恢复的错（库忙 / 磁盘满 / 数据对不上）记下这一步接着往下跑；
        AttributeError / TypeError 这类编程错误带 traceback 按 error 打出来——两种都记进 out["failed"]，
        绝不当成跑成了（以前的是一个 except 全接、打成一条 ERROR 就完事，用户侧无感）。
        不回抛的理由：换库这条路失败会整笔退回，用户搬不了家；墓碑还在，下一次遗忘 / 恢复会再回放一次。
        所以选择「让恢复继续 + 把「墓碑没回放」变成可见状态返回（out["replayed"] / failed / note）」，
        而不是让一次代码错误把搬库整件事掀掉。"""
        try:
            return fn()
        except forget_run.RECOVERABLE as e:  # 这一次没跑成：下次回放再试，不挡恢复
            log.warning("墓碑回放：%s 这一步没跑成（可恢复，下次回放再试）：%s: %s", name, type(e).__name__, e, exc_info=True)
        except (AttributeError, TypeError) as e:  # 编程错误（典型：把 DB 包装当 sqlite3 连接传进来）：带 traceback 按 error 报，不许静默
            log.error("墓碑回放：%s 这一步撞上编程错误 %s（墓碑没回放，已删内容可能被带回来）：%s", name, type(e).__name__, e, exc_info=True)
        out["failed"].append(name)
        return None

    def _run(self, cleared: dict[str, int], scope) -> dict:
        """记忆文件之外的副本：登记表里各属主的钩子（forget_run.run），按用户看得懂的类别计进 cleared。"""
        reports = forget_run.run(self.app, scope)
        layers = forget_run.layers(reports)
        self._last_sweep = layers
        self._last_tables = forget_run.by_table(reports)
        self._last_errors = list(forget_run.failed(reports))
        for k, n in layers.items():  # 层名现在就是清册里的类别词（旧的层名照样认）
            cat = SWEEP_LABEL.get(k, k if k in LABELS else "background")
            cleared[cat] = cleared.get(cat, 0) + n
        if scope.result.get("people_removed"):
            cleared["people"] = cleared.get("people", 0) + scope.result["people_removed"]
        failed = forget_run.failed(reports)
        if failed:
            log.warning("遗忘有 %d 处没清完，可以重跑：%s", len(failed), "; ".join(failed))
        return layers

    def _scrub_file(self, rel: str, nums: set[int], expect: str | None = None) -> tuple[int, bool]:
        """删掉这几行：在短提交段里按最新内容核一遍原文再删（行号被别的写者挪过就整笔跳过，不按旧行号删别人的新内容）。
        命中的行整行删掉，「标签：值」行连标签一起删（G05-F4）。
        返回 (删了几行, 是否清成)：写被拒 / 内容已经变了都算没清成（False），调用方必须记进补偿队列，
        不能把它当成「0 条」假装成功——这正是以前文件 scrub 失败静默返回 0、而 DB 墓碑已经提交的那条路。"""
        lines = self.ws.read(rel).splitlines()
        want = {i: lines[i - 1] for i in nums if 0 < i <= len(lines)}
        if expect:  # 补偿队列重试：先按摘要核对这几行还是当初那几行
            now_digest = hashlib.sha256("\n".join(want[i] for i in sorted(want)).encode("utf-8")).hexdigest()[:16]
            if now_digest != expect:
                return 0, False
        if not want:
            return 0, True
        box = {"n": 0}

        def scrub(latest: str) -> str:
            ls = latest.splitlines()
            if any(i > len(ls) or ls[i - 1] != ln for i, ln in want.items()):
                raise mc.Refused("snapshot_changed", rel)
            out, n = [], 0
            for i, ln in enumerate(ls, 1):
                if i not in want:
                    out.append(ln)
                    continue
                n += 1  # 命中的整行删掉，「标签：值」行连标签一起删：标签里可能就写着要忘的那个词（G05-F4）
            box["n"] = n
            return "\n".join(out).rstrip() + "\n"

        res = mc.commit(self.app, mc.Change(why=f"forget scrub {rel}", files=[mc.FileIntent(rel, transform=scrub)]))
        if not res.ok:
            log.warning("遗忘清理 %s：这一版没写成（%s），记进补偿队列重试，不算清干净", rel, res.outcome)
            return 0, False
        return box["n"], True

    def scrub_people(self, texts: list[str]) -> int:
        """整源删除后（ingest.forget_source）：人物 / 圈子页里和删掉的结论字面重合的行删掉（frontmatter 只看 summary），INDEX.md 重渲。
        跨好几页 + 索引：一段攒完按字节记一版（mc.batch），不在段外读盘。"""
        thr = pol("forget.claim_overlap", 0.5)
        texts = [t.strip() for t in texts if len((t or "").strip()) >= 4]
        n = 0
        with mc.batch(self.app) as ver:
            for cat, rel in self._files() if texts else []:
                if cat != "people":
                    continue
                rows = self.ws.read(rel).splitlines()
                skip = self._frontmatter(rows)
                nums = {i for i, ln in enumerate(rows, 1) if ln.strip() and not ln.startswith("#") and (i > skip or ln.startswith("summary:"))
                        and len(ln.strip()) >= 6 and any(covered(ln, t) >= thr for t in texts)}
                n += self._scrub_file(rel, nums)[0] if nums else 0
            if n:
                rs = getattr(self.app, "relationships", None)
                if rs:
                    rs.render_indexes(commit=False)
                ver.record("memory: forget source in people pages")
        return n

    def _scrub_claim_lines(self, claim_ids: set[str]) -> set[str]:
        """Remove only file entries that exactly represent claims about to be forgotten."""
        if not claim_ids:
            return set()
        from .memory_files import _entry_key

        rows = self.db.all(
            f"SELECT text FROM memory_claims WHERE claim_id IN ({','.join('?' * len(claim_ids))}) AND text!=''",
            tuple(claim_ids),
        )
        keys = {_entry_key(r["text"]) for r in rows}
        touched = set()
        for rel in ("MEMORY.md", "USER.md"):
            nums = {
                i for i, line in enumerate(self.ws.read(rel).splitlines(), 1)
                if line.strip() and not line.lstrip().startswith(("#", "<!--")) and _entry_key(line) in keys
            }
            if nums:
                done, ok = self._scrub_file(rel, nums)
                if ok:
                    touched.add(rel)
                else:  # 没写成：入补偿队列，核验会算残留（不假装清掉了）
                    forget_run.compensate(self.db, "file", rel, _line_payload(self, rel, nums), error="write_refused")
        return touched

    def _claim_chain(self, ids: set[str]) -> set[str]:
        out, todo = set(), list(ids)
        while todo:
            cid = todo.pop()
            if not cid or cid in out:
                continue
            out.add(cid)
            r = self.db.one("SELECT supersedes_claim_id FROM memory_claims WHERE claim_id=?", (cid,))
            if r and r["supersedes_claim_id"]:
                todo.append(r["supersedes_claim_id"])
            todo += [x["claim_id"] for x in self.db.all("SELECT claim_id FROM memory_claims WHERE supersedes_claim_id=?", (cid,))]
        return out

    def _sources(self, chain: set[str]) -> set[str]:
        if not chain:
            return set()
        rows = self.db.all(f"SELECT source_message_id FROM memory_claims WHERE claim_id IN ({','.join('?' * len(chain))})", tuple(chain))
        return {r["source_message_id"] for r in rows if r["source_message_id"]}

    # ---------- 整主题遗忘（用户要求「和 X 有关的全部删掉、以后别再推断」） ----------
    def topic(self, queries: list[str], exclude: list[str] | None = None, block: bool = True, session_id: str | None = None,
              since: float | None = None, label: str | None = None) -> dict:
        """除 execute 覆盖的记忆文件、条目、摘要、聊天围栏外，再删：命中的原始观察（浏览、短信、通知、文件、读屏……）和原始仓文件、
        从这些观察摘出的条目、由这些条目 / 观察推出的 claim（整条链）、后台流水（workflow_steps 输出、触发、补推事件）里的原文。
        exclude：含这些说法的地方不算命中（「腾讯招聘」页脚之类）。block=True 时把说法记进屏蔽表：以后采集到同主题的材料不入库、不摘要；
        这一次记成「不再记的话题」里的一条，label 是给他看的话题（没给就用头两个说法拼一句）。"""
        # 卡片传入的是已经预览过的说法，不能再按关键词拆一遍。
        terms = list(queries) if since is not None else self._terms(queries)
        if not terms:
            return {"error": "queries 至少给一个两字以上的说法"}
        self._extra_exclude = [str(x).strip().lower() for x in exclude or [] if str(x).strip()]
        try:
            return self._topic(terms, block, session_id, since, label)
        finally:
            self._extra_exclude = []

    def _topic(self, terms: list[str], block: bool, session_id: str | None, since: float | None = None, label: str | None = None) -> dict:
        """整主题遗忘的执行体：和备份 / 恢复 / 换库同一把数据面生命周期锁，整段串行（execute 里的嵌套只是加一层计数）。"""
        with forget_run.DATA_LIFECYCLE.hold("forget"):
            return self._topic_locked(terms, block, session_id, since, label)

    def _topic_locked(self, terms: list[str], block: bool, session_id: str | None, since: float | None = None, label: str | None = None) -> dict:
        if since is not None:
            # 卡片接口传入计划的创建时间和会话；不能误用另一个同词计划的快照。
            plan = next((p for _, raw in self.db.kv_scan(PLAN_KV) if (p := json.loads(raw)).get("created_at") == since
                         and p.get("sid") == session_id and p.get("terms") == terms), None)
            if not plan:
                return {"reason": "stale_plan", "error": "没有这份遗忘计划，请重新预览。"}
            if err := self._check_scope(plan):
                return err
            snap = plan["snapshot"]
        else:
            snap = self.snapshot(terms)
        if block:
            self.block(terms, self._extra_exclude, label=label)
        res = self.execute(terms, session_id=session_id, since=since, snap=snap)
        scope = self._last_scope
        tbl = getattr(self, "_last_tables", {}) or {}

        def _of(*names: str) -> int:  # 按表点名（钩子的报告名是钩子路径）：层名只是汇总用的
            return sum(tbl.get(n, 0) for n in names)

        layers = {"observations": self._last_sweep.get("observations", 0), "raw_files": scope.result.get("raw_files", 0),
                  "derived_items": scope.result.get("items", 0), "claims": scope.result.get("claims", 0),
                  "workflow_steps": _of("workflow_steps", "workflow_runs"),
                  "triggers": _of("proactive_triggers", "proactive_work", "proactive_log", "proactive_plans",
                                  "pam.initiative.proactive_triggers:forget", "pam.initiative.proactive_exits:forget"),
                  "events": _of("events"), "claim_labels": getattr(self, "_last_labels", 0)}
        # layers 是同一次清理的明细，不能再次加到 deleted 上。
        return {**res, "layers": layers, "blocked": self.blocked()["terms"] if block else []}

    def _migrate_kv(self) -> None:
        """老版本把屏蔽的说法存在 kv forget.blocked_topics：搬进禁用表 forget_block 后删掉这个键。启动时做一次；
        之后备份恢复、导入带回来的老 kv 在下一次用到时再搬。没归到话题下的说法照原规则归成条（遗忘记录里查得到是哪一次的按那一次）。"""
        raw = self.db.kv_get(BLOCK_KV)
        if not raw:
            return
        try:
            d = json.loads(raw) or {}
        except ValueError:
            d = {}
        terms = [str(t).lower() for t in d.get("terms") or [] if t]
        live = set(terms)
        topics = [{**t, "terms": [x for x in t.get("terms") or [] if x in live]} for t in d.get("topics") or [] if isinstance(t, dict) and t.get("label")]
        covered = {x for t in topics for x in t["terms"]}
        loose = [t for t in terms if t not in covered]
        if loose:
            topics.append({"label": self._about(loose), "terms": loose, "at": None})
        exclude = [x for x in d.get("exclude") or [] if x]
        with self.db.write() as c:
            have = {r[0] for r in c.execute("SELECT term FROM forget_block").fetchall()}
            for t in topics:
                fresh = [x for x in t["terms"] if x not in have and len(x) >= 2]  # 老数据里的单字没法挡（forget_block.add 会拒）
                forget_block.add(c, fresh, label=t["label"], exclude=exclude, at=float(t["at"]) / 1000 if t.get("at") else 0.0)
                have |= set(fresh)
        self.db.kv_set(BLOCK_KV, None)  # 表里已有的说法再搬一次会跳过：中途停了重跑也不会重复

    def blocked(self) -> dict:
        """禁用表（forget_block）：terms / exclude 是按字面挡材料用的；topics 是记忆页「不再记的话题」一行一条（label 话题、terms 这一条下面的说法、at 哪天说的 ms）。"""
        self._migrate_kv()
        return forget_block.view(self.db)

    def _about(self, terms: list[str]) -> str:
        return ABOUT.get(self.lang(), ABOUT["zh"])[min(len(terms), 3) - 1].format(*terms[:2])

    def no_record(self) -> str:
        """他说过不要记的话题，一句话交给写记忆的那几步（steps/memory_standard 的 {{no_record}}）：属不属于这些话题由那一步判断。"""
        labels = [t["label"] for t in self.blocked()["topics"]]
        return NO_RECORD.format("；".join(labels)) if labels else ""

    def block(self, terms: list[str], exclude: list[str] | None = None, label: str | None = None, at=_KEEP_AT) -> dict:
        """说法写进禁用表，这一次说的记成一条话题：label 是他要忘掉的那类事（没给就用头两个说法拼一句）；at（毫秒）不给就是现在。
        遗忘要先调它、提交以后再删现有数据：之后开始的写入在自己的事务里查表必然看到（见 forget_block 文件头）。"""
        self._migrate_kv()
        new = [t for t in forget_block.phrases(terms) if len(t) >= 2]
        if new:
            at_s = None if at is _KEEP_AT else (float(at) / 1000 if at else 0.0)
            with self.db.write() as c:
                forget_block.add(c, new, label=(label or "").strip() or self._about(new), exclude=exclude or (), at=at_s)
        cur = forget_block.view(self.db)
        return {"terms": cur["terms"], "exclude": cur["exclude"]}

    def unblock(self, terms: list[str]) -> dict:
        """解除这些说法：不再按字面挡（记忆页「不再记的话题」的两条路都走这里：整行话题、按说法解除）。
        同一个写事务里给它们的墓碑写上解禁时刻（A17-001）：解禁只代表「以后可以再记」——解禁之前记下的内容仍按墓碑挡
        （mem/forget_block.py 的 fence_hit），按编号点名的墓碑不受影响，删掉的那几条永远不回来。"""
        self._migrate_kv()
        with self.db.write() as c:
            forget_block.remove(c, terms)
            forget_run.release(c, terms)
        cur = forget_block.view(self.db)
        return {"terms": cur["terms"], "exclude": cur["exclude"]}

    def unblock_topic(self, label: str) -> dict:
        """解除一行话题：它的说法都不再屏蔽（墓碑同时写上解禁时刻，见 unblock）。解除的那行记在 UNBLOCKED_KV，undo_unblock 能在 UNDO_S 内放回。"""
        cur = self.blocked()
        hit = next((t for t in cur["topics"] if t["label"] == label), None)
        if not hit:
            raise KeyError(label)
        out = self.unblock(hit["terms"])
        self.db.kv_set(UNBLOCKED_KV + label, dumps({**hit, "exclude": cur["exclude"], "removed_at": now()}))
        return {"terms": out["terms"], "topics": self.blocked()["topics"], "removed": hit}

    def undo_unblock(self, label: str) -> dict:
        """记忆页「已解除「X」」后的「撤销」：只能放回刚解除的那一行（不能借此新增话题，C31）。
        墓碑的解禁时刻也一起撤掉（A17-001）：回到「还在屏蔽」，解禁之前／之后的内容都挡。"""
        raw = self.db.kv_get(UNBLOCKED_KV + label)
        if not raw:
            raise KeyError(label)
        t = json.loads(raw)
        self.db.kv_set(UNBLOCKED_KV + label, None)
        if now() - float(t.get("removed_at") or 0) > UNDO_S:
            raise KeyError(label)
        with self.db.write() as c:
            forget_run.unrelease(c, t["terms"])  # 先撤回解禁再放回禁用表：中途断掉也只会更严，不会漏出一段
        self.block(t["terms"], t.get("exclude") or [], label=label, at=t.get("at"))
        return {"topics": self.blocked()["topics"]}

    # ---------- 记忆页逐条删除（M-FGT-10）：删行本身由 memory_files.forget 做，这里只管连带撤回 ----------
    def cascade(self, rel: str, line_text: str) -> dict:
        """记忆页删掉 rel 里的一行后调用（M-FGT-10）：
        1) 主聊天、旁聊里说到这件事的消息（任一句与该行字面重合度 ≥ forget.chat_overlap）：写到它的行删掉，检索、预取、整理都读不到；
        2) 与该行或这些消息重合的 claim（含 supersedes 链），以及来源消息落在围栏里的 claim 撤回——reconcile 改写过的行和 claim 文字对不上时靠这一条；
        3) 日记里含这些 claim 原文或该行文字的行删掉。返回 {claims, diary_lines, messages}。"""
        target = (line_text or "").strip().lstrip("-*+ ").strip()
        lab = _LABEL.match(target) if rel == "USER.md" else None
        if lab:
            target = target[len(lab.group(1)):].strip()
        if not target:
            return {"claims": 0, "diary_lines": 0, "messages": 0}
        thr = pol("forget.claim_overlap", 0.5)
        msgs = self._chat_like(target, pol("forget.chat_overlap", 0.5))
        claims = self.db.all("SELECT claim_id, text, quote, source_message_id FROM memory_claims WHERE status!='forgotten'")
        pre_c = forget_run.make_prefilter([], (), [target], thr)
        hit = [r for r in claims if (r["source_message_id"] and r["source_message_id"] in msgs)
               or (r["text"] and (pre_c is None or pre_c(r["text"])) and overlap(r["text"], target) >= thr)
               or (r["quote"] and (pre_c is None or pre_c(r["quote"])) and overlap(r["quote"], target) >= thr)]
        chain = self._claim_chain({r["claim_id"] for r in hit})
        d = self.ws.root / "memory"
        removed_diary = 0
        touched_diary: set[str] = set()
        claim_files: set[str] = set()
        with mc.batch(self.app) as ver:  # 条目行 + 日记好几天的行：一段攒完记一版，段外不再读盘
            claim_files = self._scrub_claim_lines(chain)
            # 整页保存会同时生成同文的 claim。只合并重复的比对文本，编号和来源仍取完整链。
            texts = list(dict.fromkeys([r["text"] for r in hit if r["text"]] + [target]))
            for p in sorted(d.glob("????-??-??.md")) if d.exists() else []:
                rd = f"memory/{p.name}"
                nums = {i for i, ln in enumerate(self.ws.read(rd).splitlines(), 1)
                        if ln.startswith("- ") and any(t in ln or overlap(ln[2:], t) >= thr for t in texts)}
                if nums:
                    n_rm = self._scrub_file(rd, nums)[0]
                    if n_rm:
                        removed_diary += n_rm
                        touched_diary.add(rd)
            self._scrub_chat_lines(msgs, target, pol("forget.chat_overlap", 0.5))
            fence = self._sources(chain) | msgs
            scope = forget_run.make_scope(self.app, (), texts=texts, chain=chain, fence=fence, fence_reason="memory_page")  # 没有说法，按这一行和撤回的条目原文比；条目置遗忘、围栏也由钩子写
            swept = self._run({}, scope)
            if (removed_diary or claim_files) and not (swept or forget_run.deletions_occurred(scope=scope)):
                forget_run.drop_upgrade_copies(self.app)
            if chain or removed_diary or fence or swept:
                ver.record("memory: forget")
        if chain or removed_diary or fence or swept:
            # memory.py:forget 钩子已在 _run 中同步清掉 memory_fts 里所有命中行、死 claim 与死 item；
            # 无钩子报错时只需增量重算被改动 Markdown 文件的分块（毫秒级），不必全表重扫 9 万条索引。
            if getattr(self, "_last_errors", None):
                self.app.memory.reindex()
            else:
                touched_md = set(claim_files) | touched_diary | ({rel} if rel == "MEMORY.md" else set())
                if touched_md:
                    self.app.memory.reindex_files(touched_md)
            if claim_files:
                from .memory_files import files_changed

                for source in sorted(claim_files):
                    files_changed(self.app, source)
        return {"claims": len(chain), "diary_lines": removed_diary, "messages": len(msgs)}

    def _scrub_chat_lines(self, mids: set[str], target: str, thr: float) -> None:
        """记忆页删行的聊天原话（拍板问题 1 选 (a)）：这些消息里写到这件事的行删掉，同 _chat_like 的判断，按行不按句。"""
        low = target.lower()
        for mid in sorted(mids):
            r = self.db.one("SELECT content FROM messages WHERE message_id=?", (mid,))
            if not r:
                continue
            lines = (r["content"] or "").split("\n")
            keep = [ln for ln in lines if not ((len(low) >= 2 and low in ln.lower()) or (ln.strip() and overlap(ln, target) >= thr))]
            if len(keep) != len(lines):
                self.app.session_store.message_patch(mid, content="\n".join(keep))

    def _chat_like(self, target: str, thr: float) -> set[str]:
        """主聊天、旁聊里有一句与 target 字面重合度 ≥ thr 的消息（扫描范围同 memory.search_chat 的 retrieval.chat_scan）。"""
        from .memory import pol as mpol

        rows = self.db.all("SELECT m.message_id, m.content FROM messages m JOIN sessions s ON s.session_id=m.session_id"
                           " WHERE s.kind IN ('main','side') AND m.role IN ('user','assistant') AND m.content!=''"
                           " ORDER BY m.created_at DESC LIMIT ?", (mpol("retrieval.chat_scan", 2000),))
        out, low = set(), target.lower()
        for r in rows:
            if len(low) >= 2 and low in r["content"].lower():  # 很短的条目（不够三字）按原文出现算
                out.add(r["message_id"])
                continue
            parts = [x for x in re.split(r"(?<=[。！？.!?；;\n])", r["content"]) if x.strip()]
            if any(overlap(x, target) >= thr for x in parts):
                out.add(r["message_id"])
        return out

    def placeholder(self) -> str:
        return REMOVED[self.lang()]


# ---------- 工具（只给主聊天、旁聊；投递回合不处理遗忘） ----------
# 预览要整表比一遍条目、消息、目标，确认要做整套连带清理（几张大表逐行比、等版本库提交、重建索引）：
# 都放进记忆操作线程（memory_ops），和记忆页的删 / 撤回排同一条队，不占事件循环。
def logical_sid(ctx) -> str | None:
    """遗忘计划绑的会话：用户和他的消息所在的逻辑会话。混合下云端工具跑在每次调用各自的影子会话里（rc:…），
    触发这一轮的消息在父会话——计划、确认、执行都按父会话，不按影子会话（否则 plan 和 confirm 落在两个影子会话，confirm 必被拒）。"""
    return ctx.turn.get("source_session") or ctx.session_id


async def _plan(app: "App", ctx, a):
    from . import memory_ops
    from ..tools import source_error

    if err := source_error(app, ctx, "forget.plan", "制定遗忘计划"):
        return {"error": err}
    from ..base.tool_api import as_list

    queries = as_list(a.get("queries"))
    if not all(isinstance(q, str) for q in queries):
        return {"error": "queries 必须是字符串数组"}
    return await memory_ops.run(app, _plan_now, app, logical_sid(ctx), queries, str(a.get("topic") or ""), ctx.turn.get("input_id"))


def _plan_now(app: "App", sid: str | None, queries: list, topic: str, request_id: str | None) -> dict:
    from ..tasking import forget_card

    return forget_card.attach(app, sid, app.forget.plan(queries, sid, request_id=request_id), queries, topic)


async def _confirm(app: "App", ctx, a):
    from . import memory_ops
    from ..tools import source_error

    if err := source_error(app, ctx, "forget.confirm", "执行遗忘"):  # 触发这一轮的必须是他本人发的消息、这一轮没读过外来内容；他说的是不是同意由模型判断
        return {"error": err}
    return await memory_ops.run(app, _confirm_now, app, logical_sid(ctx), a.get("plan_id") or "")


def _confirm_now(app: "App", sid: str | None, plan_id: str) -> dict:
    from ..tasking import forget_card

    fg = app.forget
    pid = forget_card.card_of(app, plan_id)
    if not pid:
        return fg.confirm(plan_id, sid)
    err = fg.check(plan_id, sid)  # 有预览卡的：执行和卡上点「忘掉」同一条路
    if err:
        return err
    out: dict = {}
    try:
        st = forget_card.decide(app, pid, "forget", via="chat", report=out)
    except ValueError as e:
        if str(e) != "not_pending":
            raise
        return {"error": "这张遗忘卡已经处理过了（卡上点过「忘掉」或「不忘了」）：照卡上的结果说，不要再调"}
    if st.get("reason"):
        return {**st, "verified_clean": False}
    keep = ("cleared", "deleted", "remaining")
    return {**{k: out[k] for k in keep if k in out}, "status": st["status"], "verified_clean": st["status"] == "forgotten",
            "note": {"forgotten": "已经清掉并核对干净，以后同主题也不再记；卡上已写结果。可以说忘掉了，不要复述那件事。",
                     "residue": "清掉了一部分，核对还有地方提到它，卡上已写；不能说已经忘掉。",
                     "expired": "这份计划已过期，卡上已写：请他重新说一次。",
                     "failed": "没忘成，卡上可以重试；照实告诉他。"}.get(st["status"], "")}
