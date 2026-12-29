# 记忆（逆向 C4/E5）：MEMORY.md 分块 + 日记 memory/YYYY-MM-DD.md + 记忆条目进 SQLite FTS5(trigram) 索引。
# - 对话中：agent 用 pam.memory_note 写 claims 表（pending；用户明说“记住”时 accepted），立刻能被检索和预取命中；不直接改 MEMORY.md / USER.md。
#   压缩前 flush() 把要点追加进当天日记（append-only）。
# - 每小时 consolidate()（MEMORY.md / USER.md 唯一写手）：到期与衰减 → 取新对话窗口 → 抽带出处的 claims（只补漏记的）→ 核查新抽的和 pending 笔记
#   → 相似 ≥ dedup.similarity 的强化旧条 → 追加日记 → 对 MEMORY.md 编号快照提行级编辑 → 代码校验 → 四视角审查 → 落盘。
#   核对过的进了 claims 表就算记住、水位就推进（docs/design/memory.md「三层」）；并进 MEMORY.md / USER.md 是另一步：
#   snapshot_changed / edits_rejected / edits_invalid 时这批 claim 标 retry、下轮优先，retry_max 次重试用完之后不再占着重试——
#   非写不可的（明说、边界、纠正、偏好）转 stuck（“待整理”），其余留在 claims 表里（demoted：不在这两份文件里，照样查得到）。
#   stuck 不是终点（M-07）：他重说、在记忆页改、放久了（pipeline.stuck_retry_hours）都从这里解回待并入，last_error 记下原因。
# 用法：mem.search_many(["咖啡", "coffee"])；await mem.consolidate(trigger="scheduled")
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import time
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from ..guard import credentials
from ..base import clock, design, diskspace, jsonx, locale as i18n, schedule as sch
from ..base.outcome import best_effort
from .. import prompts
from ..store.session_tags import untagged_sql
from ..conf import switches
from . import memory_infer as infer
from ..store.db import dumps, esc_like, new_id, now, write_off_loop
from ..store.events import MEMORY_UPDATED
from .memory_guard import busy_ahead, secret_sweep
from . import memory_commit as mc
from . import memory_source  # 状态迁移机（memory_claims.status 的唯一入口）；memory_source 不在模块层 import 本文件，不成环
from . import memory_provenance as provenance  # 来源分级（CORE-ARCH-3）：写侧定态、读侧拼标签；不反向 import 本文件
from .forget_block import rules as fence_rules, term_hit  # 读侧围栏：禁用表（他说过别记 / 忘掉的说法）+ 要遮掉的名字
from .forget_block import fence_hit  # 逐行围栏（带墓碑解禁时间窗）：每轮注入的 4 路固定要点用它，见 fenced()
from ..jobs.pipeline import NO_CHANGE, S, StepError, Workflow, obj

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..store.workspace import Workspace
    from ..conf.config import Config
    from ..store.db import DB

log = logging.getLogger("pam.memory")
LINE_REF = re.compile(r"^(?P<path>[^#]+\.md)#L(?P<first>\d+)(?:-L?(?P<last>\d+))?$")
_LEGACY_BRAND_NAMES = tuple(json.loads((Path(__file__).resolve().parents[1] / "data" / "pre_rename_identity.json").read_text(encoding="utf-8"))["product_names"])
_LEGACY_BRAND_LOWER = tuple(n.lower() for n in _LEGACY_BRAND_NAMES)
_BRAND_WORD = re.compile(r"(?<![\w./@+\\`$=-])(?:" + "|".join(re.escape(n) for n in _LEGACY_BRAND_NAMES) + r")(?![\w/@+\\`=(-]|\.\w|://|[ \t]+--?\w)", re.ASCII | re.I)


def display_brand(text: str) -> str:
    """只改展示副本中的独立旧名。中文可紧邻品牌，路径、域名和技术标识原样保留。"""
    if not text:
        return text
    low = text.lower()
    return _BRAND_WORD.sub("Familiar", text) if any(n in low for n in _LEGACY_BRAND_LOWER) else text


def _plain_read(kind: str, text: str | None, path: str | None = None) -> dict | None:
    return {"kind": kind, "text": display_brand(text), "path": path, "first_line": None, "last_line": None} if text else None


def _on_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


_REINDEX_LATER: contextvars.ContextVar[list | None] = contextvars.ContextVar("pam_reindex_later", default=None)  # reindex_batch 里：[要不要做, 这段还没完]

_CJK = re.compile(r"[㐀-鿿豈-﫿]+")
_WORD = re.compile(r"[A-Za-z0-9_\-\.]+")
_MIXED = re.compile(r"[A-Za-z0-9㐀-鿿豈-﫿]+")
# 数字 + 量词（query_terms）：中文按字切，「8月」的「月」是单字 run 会被丢掉，裸数字「8」也不到 2 字——两边都不剩。
# 「分」同时是分钟和分数，跟着数字走不区分。
_NUM_UNIT = re.compile(r"(?<!\d)(\d+(?:\.\d{1,2})?)\s*(月|日|号|元|块|天|小时|年|分)")
DIARY_DAYS = 30  # 回退默认值；生效值读 policies/memory.toml retention.diary_index_days
MEMORY_BUDGET = 12000  # 回退默认值；生效值读 retention.memory_md_bytes（逆向 E5"守字节预算"，具体值未取证）
# 陪伴层 kind（design §3.1）+ 老库照旧认的 state_change / action
CLAIM_KINDS = ["fact", "preference", "event", "state", "commitment", "boundary", "person", "correction", "state_change", "action"]
NOTE_KINDS = [k for k in CLAIM_KINDS if k != "state_change"]  # 抽取和 pam.memory_note 可用的九类；state_change 只是旧数据
OPEN = ("pending", "accepted", "queued", "retry")  # 还没并进 MEMORY.md / USER.md 的：retry 排最前
UNMERGED = OPEN + ("stuck",)  # 进检索索引（“刚记下”“待整理”）
# 核对过、算记住了的（分层记忆，docs/design/memory.md「三层」）：kept 在常用页（MEMORY.md / USER.md）里有对得上的行；
# demoted 不在常用页，只在条目库里。两种都查得到、都上记忆页；一条在哪种状态是内部的事，不给用户看。
REMEMBERED = ("kept", "demoted")
INDEXED = UNMERGED + REMEMBERED  # 以条目的样子进检索索引的：记住的都进。已并入常用页的那些文件分块里也有，出结果时去重（search）
REINDEX_PENDING_KV = "memory.reindex_pending"  # 遗忘之后索引还没按新的源重建完：值是遗忘留下的编号；重建成功才按编号清，启动时有标记就重建（M41 把重建挪到后台之后，重启不会自己重放）
IN_FILE = UNMERGED + ("kept",)  # 还能被「移出常用页」的：没并入的和已并入的
# memory_items 的处置态（块 3）：以前只有一个 consolidated 布尔，整理一轮之后整批置 1——被 judge 丢掉、被密钥兜底拦下、
# 没带原话跳过的条目一条 claim 都没落地，也被标成「已整理」，而窗口只读 consolidated=0，那些事实从此静默消失（C3-06）。
# 现在每个条目有一个明确的处置态，窗口只取 pending；consolidated 作为派生列跟着同步（pending=0，其余=1），
# 检索索引 / 摄入进度 / 设备删除这些按 consolidated 读的地方口径不变。
ITEM_STATES = ("pending", "extracted", "dropped_judge", "blocked_secret", "skipped_no_quote")
_ITEM_STATE_RANK = {"skipped_no_quote": 1, "dropped_judge": 2, "blocked_secret": 3, "extracted": 4}  # 一个条目出了多条 claim：按最"进"的那条记
_ITEM_STATE_COLUMN = {"memory_items": {"consolidation_state": "TEXT NOT NULL DEFAULT 'pending'"}}
ACTIVE = UNMERGED + REMEMBERED  # 有效记忆（不含 superseded / forgotten / dropped / expired / retracted）
# 检索面（memory_fts.kind 列）存的是「角色」不是 claim 的语义 kind（fact / event / state …）：角色决定一条命中怎么处理
# （走 claim_line、按日记降权、当成文件分块去重、能不能被 memory.get 读回），语义 kind 只管写文件、分组、explain。
# 修复前 rebuild_index 写 coalesce(kind,'claim')（语义 kind）、index_rows / sync_index 写 'claim'（角色）：同一个库两套口径并存，
# 于是 search 里所有 `kind == "claim"` 的判断（日期 / 来源标记、status 与墓碑过滤、_covered_chunks 去重、同分时条目优先）对基线数据全部落空。
FTS_ROLE_CLAIM, FTS_ROLE_ITEM = "claim", "item"  # 其余角色：file（MEMORY.md 分块）、diary（日记分块）、person / group（人物 / 群组页）
# 分块（不是一条事实，是一段正文）：正文长、命中词天然多，检索时最容易把名额吃满——主档里给它们设一个名额上限
# （retrieval.chunk_slots），让条目（claim）与观察条目（item）先占。按 kind 判，不看长度。
CHUNK_KINDS = frozenset({"file", "diary", "person", "group"})
# 旧说法（被取代 / 过期）：不是现状，但仍然有用——「以前是这么说的」是判断变了的依据。检索面留一档、降权、结果里带 status。
# 不进 INDEXED：那是写侧语义（哪些算记下了），改它会动到整理 / 预取 / 记忆页的口径。
OLD_STATUSES = ("superseded", "expired")
TIER_NAMES = {0: "bm25", 1: "like", 2: "item", 3: "old"}  # 检索档位名（search 结果里的 tier）
# ---------- 检索排序（10L recall fix：召回与名次）----------
# 四档候选算同一个分再排：score = 档位权重 × 检索词覆盖（池内 IDF）× topic 加权 × salience 权重 × 时间衰减。
# 档位权重：走真相关度的 BM25 档最重；LIKE 档是子串命中，比 BM25 弱一档；观察条目是二手证据，0.6；
# 旧说法（superseded / expired）不是现状，0.3。这三个数是产品口径，不是调参：改之前先想清楚「谁该压谁」。
# 以前的名次由「档位 → 命中词个数 → 入库 rowid」决定：同一个词的 2 字 / 3 字滑窗靠字数刷分，
# 「的行」「那个」这类高频残片和「成都」一样值钱；LIKE 档候选按 rowid DESC 取，名次实际上跟着入库顺序走。
TIER_WEIGHTS = {0: 1.0, 1: 0.9, 2: 0.6, 3: 0.3}
SALIENCE_WEIGHTS = {1: 0.8, 2: 1.0, 3: 1.2}  # memory_claims.salience 1 / 2 / 3（观察条目没有这一列，按 2 算）
TOPIC_BOOST = 0.6  # 命中词也出现在 claims.topic 里：分数 ×(1 + 0.6)。topic 是正文之外的语义入口（「那个酒店」→「酒店预订」）
POOL_LIMIT = 200  # 每档候选上限：只用来定候选窗口，名次由分数决定
CHAR_COVER_WEIGHT = 0.5  # 覆盖分里字符覆盖占的比重，其余给 IDF 加权的检索词覆盖（见 Memory._coverage）
# MEMORY.md 固定五节（design §3.3、P7）；边界一节每轮必注入
SECTIONS = {"zh": ["近况", "偏好", "长期事实", "进行中", "边界"], "en": ["Recent", "Preferences", "Long-term facts", "In progress", "Boundaries"]}
KIND_SECTION = {"state": 0, "state_change": 0, "preference": 1, "fact": 2, "person": 2, "correction": 2, "action": 2, "event": 3, "commitment": 3, "boundary": 4}
_UNTIL = re.compile(r"[（(]\s*(?:到|until)\s*(\d{4}-\d{2}-\d{2})\s*[）)]")
TARGETS = ["memory", "user"]  # user = 名字、称呼、代词、时区、长期在意的事 → USER.md（M-PIPE-3/10）
# 抽取那一步给的一句话说的是谁（CORE-ARCH-3）：只用来定来源分级（mem/memory_provenance.classify），不落库、不进记忆页
ABOUT = ("self", "other", "unsure")
_SUBJ = re.compile(r"^\s*(用户|他|她|本人|对方|the user|user|they|he|she)\s*(说|表示|提到|要求)?[：:，, ]*", re.I)


_ASCII_TERM = re.compile(r"^[a-z0-9_\-\.]+$")


def _term_units(terms: list[str]) -> tuple[list[str], list[str]]:
    """打分用的最小单位：中文按字（去重），英文 / 数字按词。给字符覆盖用——中文没有分词器也不能靠滑窗残片。"""
    chars: list[str] = []
    words: list[str] = []
    for t in terms:
        if _ASCII_TERM.match(t):
            words.append(t)
        else:
            chars.extend(c for c in t if "\u3400" <= c <= "\u9fff")
    return sorted(set(chars)), list(dict.fromkeys(words))


def _day0(now: datetime) -> datetime:
    """本地时区当天 00:00。"""
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _week0(now: datetime) -> datetime:
    """本周一 00:00（周一是 0）。"""
    d = _day0(now)
    return d - timedelta(days=d.weekday())


def _month0(now: datetime) -> datetime:
    return _day0(now).replace(day=1)


# 查询里的时间说法 → 窗口（左闭右开）。长的说法排在前面：先认「上上周」，再认「上周」。
_WINDOW_RULES: tuple[tuple[str, str], ...] = (
    ("上上个星期", "week-2"), ("上上周", "week-2"),
    ("上个星期", "week-1"), ("上周", "week-1"),
    ("这个星期", "week0"), ("这星期", "week0"), ("本周", "week0"), ("这周", "week0"),
    ("上个月", "month-1"), ("上月", "month-1"),
    ("这个月", "month0"), ("本月", "month0"),
    ("这几天", "last7"), ("最近几天", "last7"), ("这两天", "last7"),
    ("今天", "day0"), ("今日", "day0"),
    ("昨天", "day-1"), ("昨日", "day-1"),
    ("前天", "day-2"),
)
_CN_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_RECENT_N = re.compile(r"(?:最近|近|过去|这)\s*([0-9]{1,2}|[一两二三四五六七八九十]{1,2})\s*天")
_AGO_N = re.compile(r"([0-9]{1,2}|[一两二三四五六七八九十]{1,2})\s*天前")


def _num(s: str, cap: int = 365) -> int:
    """中文数字（一 … 十 / 十一 … 二十九）或阿拉伯数字，落到 [1, cap]。"""
    if s.isdigit():
        return max(1, min(cap, int(s)))
    if len(s) == 1:
        return _CN_NUM.get(s, 1)
    return max(1, min(cap, _CN_NUM.get(s[0], 1) * 10 + _CN_NUM.get(s[1], 0)))


def parse_time_window(query: str, now: datetime) -> tuple[str | None, tuple[float, float] | None]:
    """查询里的时间说法折成 [since, until) 的 epoch 秒；返回 (命中的那段文字, 窗口)。
    只折能落到日历上的说法：认不出来就返回 (None, None)，不猜（调用方还可以显式给 since / until）。
    以前没有窗口参数，「上周」「昨天」这类只有时间没有内容的查询切不出检索词，search 直接返回空。"""
    for word, how in _WINDOW_RULES:
        if word not in query:
            continue
        d = _day0(now)
        if how.startswith("day"):
            n = int(how[3:] or 0)
            return word, ((d - timedelta(days=-n)).timestamp(), (d - timedelta(days=-n) + timedelta(days=1)).timestamp())
        if how.startswith("week"):
            base = _week0(now)
            w = int(how[4:] or 0)  # week0 / week-1 / week-2
            start = base + timedelta(days=7 * w)
            return word, (start.timestamp(), (start + timedelta(days=7)).timestamp())
        if how.startswith("month"):
            base = _month0(now)
            if how == "month-1":
                start = (base - timedelta(days=1)).replace(day=1)
                return word, (start.timestamp(), base.timestamp())
            return word, (base.timestamp(), (_month0(base + timedelta(days=32))).timestamp())
        if how == "last7":
            return word, ((d - timedelta(days=6)).timestamp(), (d + timedelta(days=1)).timestamp())
    if m := _RECENT_N.search(query):
        n = _num(m.group(1))
        d = _day0(now)
        return m.group(0), ((d - timedelta(days=n - 1)).timestamp(), (d + timedelta(days=1)).timestamp())
    if m := _AGO_N.search(query):
        n = _num(m.group(1))
        start = _day0(now) - timedelta(days=n)
        return m.group(0), (start.timestamp(), (start + timedelta(days=1)).timestamp())
    return None, None


def _epoch(v: float | str | datetime, now: datetime) -> float:
    """since / until 的入参：epoch 秒、'YYYY-MM-DD'（本地时区当天 00:00）或 datetime。"""
    if isinstance(v, datetime):
        return v.timestamp()
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).strip()
    try:
        return float(t)
    except ValueError:
        pass
    return datetime.strptime(t[:10], "%Y-%m-%d").replace(tzinfo=now.tzinfo).timestamp()


def _in_window(ts: float | None, lo: float | None, hi: float | None) -> bool:
    """有窗口时，没有日期的行（MEMORY.md / 人物页分块）不算落在窗口里。"""
    if lo is None and hi is None:
        return True
    if ts is None:
        return False
    return (lo is None or ts >= lo) and (hi is None or ts < hi)


def _salience_weight(v: Any) -> float:
    try:
        return SALIENCE_WEIGHTS.get(int(v), 1.0)
    except (TypeError, ValueError):
        return 1.0


def _gone(before: list[dict], after: list[dict]) -> list[dict]:
    """before 里、after 里没有的那些（同一批 dict 对象按 id 比）：drop_secrets 这类「整条丢掉」的过滤用它找回被丢的是哪几条。"""
    keep = {id(x) for x in after}
    return [x for x in before if id(x) not in keep]


def ensure_item_state(db) -> None:
    """memory_items.consolidation_state 这一列（块 3）：属主模块补列走 DB.ensure（store/db.py 里登记的「补列唯一入口」），幂等。
    最终这一列应该写进 store/db.py 的建表语句（块 1 的文件，见 status/B3.json 的 blocked），这里保证老库与尚未合入 DDL 的库先能用；
    补列的同时按老的 consolidated 回填一次（已整理的老条目不能因为新列默认 pending 又被整理一遍）。"""
    if getattr(db, "_item_state_ready", False):
        return
    have = {r["name"] for r in db.all("PRAGMA table_info(memory_items)")}
    if "consolidation_state" not in have:
        db.ensure("", _ITEM_STATE_COLUMN)
        with db.write() as c:  # 老数据：已整理的记成 extracted（它当时确实抽取过），没整理的还是 pending
            c.execute("UPDATE memory_items SET consolidation_state='extracted' WHERE consolidated=1")
    db._item_state_ready = True


def sensitivity_of(text: str, given: str | None) -> str:
    """写手没标 sensitive、但正文明显是健康 / 用药 / 感情 / 财务这类（policies/memory.toml custody.sensitive_words）：按 sensitive 存。
    真模型验收："最近在服用抗抑郁药物"没标敏感，进了记忆页画像。"""
    if given == "sensitive":
        return "sensitive"
    words = pol("custody.sensitive_words", [])
    return "sensitive" if any(re.search(str(w), text or "", re.I) for w in words) else "normal"


# 核查清单的行格式是「[kind] 正文（mN：原话）」；judge 改写 text 时会把这两段抄回来（巡检 444977：记忆页近况露出 [state_change]、（m2：…））
_LEAD_KIND = re.compile(r"^\s*\[(?:" + "|".join(CLAIM_KINDS) + r")\]\s*", re.I)
_TAIL_REF = re.compile(r"\s*[（(](?:[mn]\d+|聊天里记下)[：:][^（）()]*[）)]\s*$")


_REF_HEAD = re.compile(r"\s*(?:[mn]\d+(?=[\s：:、,，;；)）])|聊天里记下[：:]|新记忆[：:])")
_OPEN, _CLOSE = "（(", "）)"


def drop_refs(text: str) -> str:
    """去掉正文里任何位置的出处括号：（m3：原话；m18：…）、（m14、m16）、（m1）、（聊天里记下：…）。括号里可以再套括号（引的原话自带「（现在是 37 GB）」）。
    写手把核查清单的「（mN：原话）」整段抄进 MEMORY.md 行（MC2：记忆页露出 m3、m18）。不是出处的括号不动。"""
    s, out, i = text or "", [], 0
    while i < len(s):
        ch = s[i]
        if ch in _OPEN and _REF_HEAD.match(s, i + 1):
            depth, j = 1, i + 1
            while j < len(s) and depth:
                depth += (s[j] in _OPEN) - (s[j] in _CLOSE)
                j += 1
            if depth == 0:
                while out and out[-1] == " ":
                    out.pop()
                i = j
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def strip_markers(text: str) -> str:
    """去掉 claim 正文里的内部标记：开头的 [kind]、任何位置的出处括号（m2：原话）/（n1：…）/（m14、m16）/（聊天里记下：…）。正文本身的括号不动。"""
    t = _LEAD_KIND.sub("", text or "")
    t2 = _TAIL_REF.sub("", drop_refs(t))
    return (t2 if t2.strip() else t).strip()


def _bare(t: str) -> str:
    """比相似度前去掉主语和句末标点（"用户不吃香菜。"和"他不吃香菜"是同一条；真模型验收发现没合并）。"""
    return _SUBJ.sub("", (t or "").strip()).rstrip("。.！!；; ")


_NUM = re.compile(r"\d[\d,，.]*")


def _numbers(t: str) -> tuple[str, ...]:
    """正文里的数字（千分位 / 前导零归一后按大小排序）：08:00、12-10、¥5,800、681、G1063 这些是事实本体的一部分，
    措辞一样、数字不一样就是两件事。"""
    out = []
    for m in _NUM.findall(t or ""):
        s = m.strip(",，.").replace(",", "").replace("，", "")
        out.append(s.lstrip("0") or "0")
    return tuple(sorted(out))


def _same_numbers(a: str, b: str) -> bool:
    """两条的数字集合是不是一样（"08:00 的门诊" 和 "09:00 的门诊" 不是同一条）。

    字符二元组余弦分不开只差一个数字的两句（实测 0.90，过了 dedup.similarity），而「同一件事又被提到」那条路
    只强化旧条、不写新正文——新数字就这么丢了，回读到的还是旧的。数字变了就按新条走（明说「记住」时照原来的
    口径取代旧条，其余与现有近重复同路并存、由整理定）。"""
    return _numbers(a) == _numbers(b)


MEMORY_ONLY_KINDS = ("preference", "event", "state", "commitment", "boundary", "correction")  # 这些有固定小节在 MEMORY.md（companion §3.3）；USER.md 只放身份类
# 日记里代码写的小标题（M-I18N-2）：会被用户在记忆页看到，按实例语言出
DIARY_HEADERS = {
    "noted": {"zh": "记一笔", "en": "Noted"},
    "flush": {"zh": "压缩前记下", "en": "Before compaction"},
    "upkeep": {"zh": "记忆整理", "en": "Memory upkeep"},
    "demoted": {"zh": "从长期记忆移出", "en": "Moved out of long-term memory"},
    "demoted_user": {"zh": "从画像移出", "en": "Moved out of your profile"},
    "correction": {"zh": "更正", "en": "Correction"},
    "expired": {"zh": "近况到期移出", "en": "Expired from recent"},
}
BASIS_LABEL = {"user": "他的原话", "tool": "工具真实输出", "external": "外部数据", "model": "Familiar 自己答应的"}  # 给核查看的依据（memory_source）
BASIS_TAG = {"user": "他说", "tool": "工具", "external": "材料", "model": "推断"}  # 读侧来源标签（claim_line 行首）：给模型的协议，中英文实例同一个


def _basis_tag(c: dict) -> str:
    """一条记忆的依据类别（memory_source.BASIS）对应的行首标签：新行看 basis；basis 空的老行只认他明说记下的（user_said）
    和摄取的（origin 不是 chat / user_said，如 image:…、file:…），其余（chat 抽的）不加——不猜胜过说错。"""
    basis = c.get("basis") or ("user" if c.get("origin") == "user_said" else ("external" if not infer.is_intent(c.get("origin")) else ""))
    return BASIS_TAG.get(basis, "")
CORRECTION_LINE = {"zh": "- 更正：{text}（取代：{old}）", "en": "- Correction: {text} (replaces: {old})"}
# 给 reconcile / review 看的括号提示，按实例语言出（英文实例的 MEMORY.md 不混中文）；“敏感”只给 writer 看，提示里要求不写进文件
MARKS = {
    "zh": {"until": "（到 {}）", "until_tpl": "（到 YYYY-MM-DD）", "overdue": "（{} 天前已过）", "overdue_tpl": "（N 天前已过）",
           "owed_familiar": "（Familiar 答应的）", "owed_user": "（他说要做的）", "sensitive": "（敏感）", "lang": "中文",
           "facts_head": "各行的情况（给你判断用，不写进文件）：", "ago": "{} 天没提到", "ago0": "今天提到过", "said": "他说的", "seen": "从材料看到的",
           "owned": "他明说要记或改过", "sep": "；"},
    "en": {"until": " (until {})", "until_tpl": "(until YYYY-MM-DD)", "overdue": " (passed {} days ago)", "overdue_tpl": "(passed N days ago)",
           "owed_familiar": " (Familiar promised)", "owed_user": " (he said he'd do it)", "sensitive": " (sensitive)", "lang": "English",
           "facts_head": "About each line (for your judgement; do not write this into the file):", "ago": "not mentioned for {} days", "ago0": "mentioned today",
           "said": "he said it", "seen": "seen in his materials", "owned": "he asked to keep it or edited it", "sep": "; "},
}


RECALL_MUTE = r"(?:跟|和)你说(?!过|的|那|这)|remember\s+to\b"  # 回退默认值；生效值读 policies/memory.toml recall.mute


def memory_recall_hit(query: str, triggers: list[str], mute: str | None = None) -> bool:
    """用户这句提到了过去 / 要推荐（companion §3.4 触发词，policies/memory.toml recall.triggers / recall.recommend_triggers）。
    mute（recall.mute）先抹掉现在时、祈使句的说法——「我跟你说个事」「remember to 买牛奶」不是提到过去；英文触发词按词边界
    （earlier 不中 nearer），中文按子串。"""
    low = (query or "").lower()
    mute = pol("recall.mute", RECALL_MUTE) if mute is None else mute
    try:
        low = re.sub(mute, " ", low, flags=re.I) if mute else low  # 抹掉处留空格，免得两边粘成新词（re 自带编译缓存，不必预编译）
    except re.error:  # 覆盖文件里写坏了：按原句匹配，不让一句坏正则弄坏整轮
        log.warning("memory.toml recall.mute 不是合法正则，按空处理：%r", mute)
    return any(t.strip() and (re.search(rf"\b{re.escape(t.strip().lower())}\b", low) if t.strip().isascii() else t.strip().lower() in low)
               for t in triggers)


def pol(key: str, default):
    """memory 领域参数（policies/memory.toml），用到时现取。"""
    return design.policy("memory").get(key, default)


# ---------- 禁存兜底（M-CUS-7）：密码、验证码、密钥、卡号不进日记和 claims ----------
_KEY_PREFIX = re.compile(r"(?:\bsk-[A-Za-z0-9_\-]{8,}|\bghp_[A-Za-z0-9]{10,}|\bgithub_pat_[A-Za-z0-9_]{10,}|\bAKIA[0-9A-Z]{12,}|\bxox[abposr]-[A-Za-z0-9\-]{8,}|-----BEGIN [A-Z ]*PRIVATE KEY)")
_OTP = re.compile(r"(?:验证码|校验码|动态码|密码|口令|\b(?:passcode|password|passwd|pin|otp|code)\b)\s*(?:是|为|:|：|is|=)?\s*\d{4,8}(?!\d)", re.I)
_DIGITS = re.compile(r"(?<!\d)(?:\d[ \-]?){12,18}\d(?!\d)")
# 证件号（M-CUS-2）：18 位身份证（过校验位）；“身份证 / 护照 / 驾照 / 社保 / 证件号 / passport / ID number / SSN”后面跟着的 6 位以上字母数字串
_CN_ID = re.compile(r"(?<![0-9A-Za-z])\d{17}[\dXx](?![0-9A-Za-z])")
_ID_NEAR = re.compile(r"(?:身份证|护照|驾照|驾驶证|社保|医保卡|证件|港澳通行证|台胞证|\b(?:passport|driver'?s? licen[cs]e|id (?:card|number|no)|ssn|social security)\b)"
                      r"[^0-9A-Za-z\n]{0,8}(?=[A-Za-z0-9\-]*\d)[A-Za-z0-9][A-Za-z0-9\-]{5,}", re.I)
_SSN = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
# 密码（K3）：“密码 / 口令 / 密钥 / password / pwd / pin”后面的值，含字母也算（“wifi 密码是 abc12345”）；值要带数字或符号，免得“密码管理器”误伤
_PW_KEY = r"(?:密码|口令|密钥|暗号|\b(?:password|passwd|passcode|pwd|pin|secret|api key)\b)"
_PASSWORD = re.compile(_PW_KEY + r"\s*(?:(?:是|为|改成|设成|:|：|=|\bis\b|\bwas\b)\s*[\"'“‘「（(]?[A-Za-z0-9!@#$%^&*_\-+=.]{4,}"
                       r"|[\"'“‘「（(]?(?=\S*[\d!@#$%^&*_\-+=.])[A-Za-z0-9!@#$%^&*_\-+=.]{4,})", re.I)  # 括号包着的值也算（真模型验收："密码（382915）"）
# M-08：刚才这几条漏掉的三类（兜底是「认得出来的样子」清单，清单少一样就整类漏进来）
#   Stripe 的 live key：sk_live_ / rk_live_（SECRET_PATTERNS 里要求 16 位以上，这里放宽到 8 位：短样本、被截断的粘贴也拦得住）
_STRIPE = re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{8,}")
#   JWT 三段式：header 是 base64url 的 {"alg"...}，一定以 eyJ 开头，后接 .payload.signature（各段 4 位以上就算，不要求像真 key 那么长）
_JWT = re.compile(r"\beyJ[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{4,}")
#   19 位连续数字（银联 / Visa 的 19 位卡号、对公账号）：四位一组写法的同样算；纳秒时间戳不算（_epoch_nanos）
_ACCT19 = re.compile(r"(?<!\d)\d{19}(?!\d)")
_ACCT19_GROUPED = re.compile(r"(?<!\d)\d{4}[ \-]\d{4}[ \-]\d{4}[ \-]\d{4}[ \-]\d{3}(?!\d)")
_EPOCH_FROM, _EPOCH_TO = 1577836800, 2051222400  # 2020-01-01 ~ 2035-01-01（秒）：纳秒时间戳的前 10 位落在这里


def luhn_ok(num: str) -> bool:
    ds = [int(c) for c in num if c.isdigit()]
    if not 13 <= len(ds) <= 19:
        return False
    total = 0
    for i, d in enumerate(reversed(ds)):
        if i % 2:
            d *= 2
            d -= 9 if d > 9 else 0
        total += d
    return total % 10 == 0


def cn_id_ok(num: str) -> bool:
    """18 位身份证校验位（GB 11643）。"""
    w = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
    total = sum(int(c) * k for c, k in zip(num[:17], w))
    return "10X98765432"[total % 11] == num[17].upper()


def _epoch_nanos(num: str) -> bool:
    """19 位纯数字里像纳秒时间戳的（1 打头、前 10 位是 2020–2035 之间的秒）：不是账号，别当卡号拦下来。"""
    return num.startswith("1") and _EPOCH_FROM <= int(num[:10]) <= _EPOCH_TO


# 命中种类（dry_run 清单里给用户看的那个词；只写种类，不写值）
SECRET_KINDS = {"key": "密钥", "stripe": "Stripe 密钥", "jwt": "JWT", "otp": "验证码", "password": "密码",
                "credential": "凭据", "id": "证件号", "ssn": "SSN", "cn_id": "身份证号", "card": "卡号", "account": "19 位账号"}


def secret_hits(text: str) -> list[dict]:
    """一处一处标出来：[{kind, start, end}]，按位置排、重复的去掉。规则口径只有这一处（looks_secret 与 dry_run 清单都读它）：
    key        常见密钥前缀（sk- / ghp_ / github_pat_ / AKIA / xox / 私钥头，_KEY_PREFIX）
    stripe     Stripe live key（sk_live_ / rk_live_）
    jwt        JWT 三段式
    otp        紧挨“验证码 / 校验码 / code”的 4–8 位串
    password   “密码 / 口令 / password …”后面的值
    credential guard.credentials 的共享规则（SECRET_PATTERNS 家族：AKIA / Google / Slack / GitLab / 连接串 / Bearer / 私钥…）
    id / ssn / cn_id / card / account  证件号、SSN、过校验位的 18 位身份证、过 Luhn 的 13–19 位卡号、19 位账号
    start / end 是这一处在原文里的位置（dry_run 只拿它给脱敏样例，原文不落盘）；“说法 + 值”那一种没有单一位点，start/end 给 None。"""
    t = text or ""
    out: list[dict] = []

    def mark(kind: str, a: int | None, b: int | None) -> None:
        out.append({"kind": kind, "start": a, "end": b})

    for kind, rx in (("key", _KEY_PREFIX), ("stripe", _STRIPE), ("jwt", _JWT), ("otp", _OTP),
                     ("password", _PASSWORD), ("id", _ID_NEAR), ("ssn", _SSN), ("account", _ACCT19_GROUPED)):
        for m in rx.finditer(t):
            mark(kind, m.start(), m.end())
    for m in _ACCT19.finditer(t):
        if not _epoch_nanos(m.group(0)):
            mark("account", m.start(), m.end())
    for a, b in credentials.secret_spans(t):
        mark("credential", a, b)
    if credentials.found(t):  # 说法 + 值（“密码是 482913”）：位置由 credentials 内部判，这里只要“有”
        mark("credential", None, None)
    for m in _CN_ID.finditer(t):
        if cn_id_ok(m.group(0)):
            mark("cn_id", m.start(), m.end())
    for m in _DIGITS.finditer(t):
        if luhn_ok(m.group(0)):
            mark("card", m.start(), m.end())
    named = {(h["start"], h["end"]) for h in out if h["kind"] != "credential"}  # 同一处既有具体种类、又被共享规则认成凭据：留具体那个（清单上一种一行）
    out.sort(key=lambda h: (h["start"] is None, h["start"] or 0))
    seen, uniq = set(), []
    for h in out:
        if h["kind"] == "credential" and (h["start"], h["end"]) in named:
            continue
        key = (h["kind"], h["start"], h["end"])
        if key not in seen:
            seen.add(key)
            uniq.append(h)
    return uniq


def looks_secret(text: str) -> bool:
    """疑似密钥前缀、紧挨“验证码 / 密码 / code”的 4–8 位串、密码后面的值、证件号（身份证校验位 / 证件字样后的串 / SSN）、过 Luhn 的 13–19 位数字（卡号）、
    Stripe live key、JWT、19 位账号。判定只有 secret_hits 一处，别处（记忆页、日记、观察、dry_run 清单）都读它。"""
    return bool(secret_hits(text))


# ---------- note 的判定口径（agent-execution-contract §2.4）----------
# 记没记住只有一件事：stored。status 在记住时是这条 claim 的内部状态（accepted / pending / reinforced，
# 历史话说「status=pending 就是记下」照旧读得到）；skipped 是明确没记，rejected 是判定不成立。
# 旧实现把「没记」写成 {"ok": True, "status": "skipped"}，全站成败只由 toolresult.failed() 判 → skipped 被判成功，
# 系统提示又只教「返回成功才说记住了」→ 模型照说，用户以为记下了。现在 skipped 带 stored=False（ok 仍 True：没记不是失败），
# rejected 带 error（算失败），reason_code 给稳定的理由码，模型照着说没记 + 原因，不用自己猜。
STORED, SKIPPED, REJECTED = "stored", "skipped", "rejected"


def _not_stored_hint(zh: bool) -> str:
    """没记住的那句回话口径：skipped 不是失败，但也不是记下了——照实说没记。"""
    return "这条没记：照实说没记，不要说我记住了" if zh else "Not stored: say so plainly, do not say it is remembered"


def note_result(note_status: str, code: str, *, reason: str = "", claim_id: str | None = None, claim_status: str | None = None,
                error: str = "", hint: str = "", status_label: str = "", warnings: list[dict] | None = None, **extra) -> dict:
    """memory.note 的返回只从这里出（判定只在这一处，别处不再各写一份成败口径；tools/memory 也用它）：
    stored=True 才算记住，可以对用户说“记住了”；skipped = 明确没记（ok 仍 True，failed() 不认它，但绝不能当已存）；
    rejected = 判定不成立（ok False + error，算失败）。claim 内部状态只在记住时给 claim_status，
    同时留在旧的 status 键上，历史会话 / 旧提示词里「status=pending 就是记下了」照旧读得到。
    status_label 是历史取值（只有 no_evidence 的 status="unsourced" 在用），给了就顶掉 status，别处不要用。"""
    stored = note_status == STORED
    out: dict = {"ok": note_status != REJECTED, "stored": stored, "note_status": note_status,
                 "status": status_label or ((claim_status or note_status) if stored else note_status), "reason_code": code}
    if stored and claim_id:
        out["claim_id"] = claim_id
    if stored and claim_status:
        out["claim_status"] = claim_status
    if reason:
        out["reason"] = reason
    if hint:
        out["hint"] = hint
    if error:
        out["error"] = error
    if warnings:
        out["warnings"] = warnings
    return {**out, **extra}


def _claim_ref(raw: str | None) -> str:
    """claim 编号的写法归一：[clm_x] / [[clm_x]] / mem:clm_x / claim:clm_x / clm_x → clm_x。
    每轮注入的记忆行是「- [{claim_id}] …」，模型照抄就带方括号——旧实现只在 close 剥方括号，get / explain 不剥，
    真实存在的条目被判「没找到」，模型只好自己拼一个 ref（G3 里「构造了不存在的 memory ref」的来路）。"""
    s = re.sub(r"[\[\]【】\s]", "", str(raw or ""))
    return re.sub(r"^(?:mem|memory|claim)[:：]", "", s, flags=re.I)


def _resolve_claim_ref(db, raw: str | None) -> tuple[str, dict | None]:
    """supersedes 给的旧条编号：归一后还在有效状态里才算数。给了但认不出 / 库里没有 → ("", warning)。
    旧实现静默吞掉认不出的编号：模型以为纠正完成，实际是两条互相矛盾的记忆并存、都进检索。"""
    s = _claim_ref(raw)
    if not s:
        return "", None
    if s.startswith("clm_") and db.one(f"SELECT 1 AS x FROM memory_claims WHERE claim_id=? AND status IN ({','.join('?' * len(ACTIVE))})",
                                       (s, *ACTIVE)):
        return s, None
    return "", {"code": "ref_not_found", "ref": str(raw or "").strip(),
                "hint": "supersedes 填检索 / 预取结果里旧条方括号里的 clm_ 编号；这条新记忆照存了，但没取代旧的，要用旧编号再试就 search 一次"}


@functools.lru_cache(maxsize=256)
def _rx(p: str) -> re.Pattern | None:
    try:
        return re.compile(p, re.I)
    except re.error:
        return None


def looks_test(*texts: str) -> bool:
    """测试 / 冒烟 / 让助手回复指定文本 / 无意义串（policies/memory.toml custody.test_patterns）：不进记忆，巡检也不拿来当话题搜。
    线上 0.3.9.1：冒烟对话被记成「他最近在读《冒烟测试 450226》」，巡检拿去 web_search 了四次。"""
    # 产品路径默认不丢用户真实内容（B24 E-02）：词表只在开发开关打开时生效（环境变量 PAM_DEV_TEST_FILTER=1，或 policies/memory.toml custody.test_guard = true）
    if os.environ.get("PAM_DEV_TEST_FILTER") != "1" and not pol("custody.test_guard", False):
        return False
    rxs = [r for r in map(_rx, pol("custody.test_patterns", [])) if r]
    return any(r.search(t) for t in texts if t for r in rxs)


# ---------- 相处总结的注入副本（M-INJ-4/5）----------
_EVIDENCE_TAIL = re.compile(r"\s*[（(]\s*(?:(?:msg:|react:|chat:|clm_|mem_|memory/|MEMORY\.md|USER\.md|SOUL\.md|dreams/|[\w./\-]+\.md)[^（）()]*)[）)]\s*$")
# 丢节先后（M-INJ-5 / SI-INJ-1）：每档中英两个节名（英文实例的节名见 alignment.TITLES["en"]）
SECTION_ORDER = [("和这位用户怎么相处", "How to be with this user"), ("边界与摩擦", "Boundaries and frictions"), ("正在修复", "Being repaired"),
                 ("管用的做法", "What works"), ("最近的变化", "Recent shifts"), ("改过的判断", "Revised judgments")]
_SOURCES_NOTE = ("每条后面是出处。", "，每条后面是出处", " Each line ends with its sources.", "Each line ends with its sources.")


_REST = {"zh": "（其余见文件）", "en": "(the rest is in the file)"}


def alignment_for_prompt(text: str, max_chars: int, lang: str = "zh") -> str:
    """注入副本：每条末尾的 evidence 括号去掉（文件本身不改，evidence 留给审查和遗忘）；超过上限按节序整节往后丢，末尾一句“其余见文件”。"""
    lines = []
    for ln in text.splitlines():
        if ln.startswith("- "):
            ln = _EVIDENCE_TAIL.sub("", ln).rstrip()
        elif ln.startswith(("（", "(")) and ("出处" in ln or "sources" in ln):  # 出处已经去掉，说明行里那句也去掉
            for x in _SOURCES_NOTE:
                ln = ln.replace(x, "")
        lines.append(display_brand(ln))
    head, secs, cur = [], [], None
    for ln in lines:
        if ln.startswith("## "):
            cur = [ln]
            secs.append(cur)
        elif cur is None:
            head.append(ln)
        else:
            cur.append(ln)
    rank = lambda sec: next((i for i, ts in enumerate(SECTION_ORDER) if sec[0][3:].strip().startswith(ts)), len(SECTION_ORDER))  # noqa: E731
    secs.sort(key=rank)
    out = "\n".join(head).strip()
    dropped = False
    for sec in secs:
        block = "\n".join(sec).strip()
        if len(out) + 2 + len(block) > max_chars:
            dropped = True
            break
        out += "\n\n" + block
    if dropped:
        out += "\n\n" + _REST.get(lang, _REST["zh"])  # 截断提示按实例语言
    return out.strip()


def chunk_markdown(text: str, max_chars: int = 800) -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    for line in text.splitlines():
        if line.startswith("#") and cur:
            parts.append("\n".join(cur).strip())
            cur = []
        cur.append(line)
        if sum(len(x) for x in cur) > max_chars:
            parts.append("\n".join(cur).strip())
            cur = []
    if cur:
        parts.append("\n".join(cur).strip())
    return [p for p in parts if p and not re.fullmatch(r"#+[^\n]*", p)]


def _tombstoned_claims(db, ids: list[str]) -> set[str]:
    """这些 claim 里被墓碑点过名的（块 4 的 forget_tombstones kind='claim'）：换库 / 恢复旧备份把行带回来、状态还是有效的时候，
    光看 status 挡不住，按编号再挡一道。墓碑表还没有（老库 / 换库中间态）算空。"""
    ids = [x for x in dict.fromkeys(ids or ()) if x]
    if not ids:
        return set()
    try:
        return {r["claim_id"] for r in db.all(f"SELECT claim_id FROM forget_tombstones WHERE kind='claim' AND claim_id IN ({','.join('?' * len(ids))})", tuple(ids))}
    except sqlite3.OperationalError as exc:
        if "no such table: forget_tombstones" in str(exc):
            return set()
        raise


def _read_ws(root: Path, rel: str) -> str:
    """同 Workspace.read：解码、统一换行；文件不在是空串。"""
    from ..base.textread import decode

    p = root / rel
    return decode(p.read_bytes()).replace("\r\n", "\n").replace("\r", "\n") if p.exists() else ""


_FTS_V3_COLS = ("topic", "bigrams")


def norm_text(s: str) -> str:
    """检索词 / bigram 投影的规范化：NFKC → lower → 去掉空白、非单词字符和下划线。"""
    return re.sub(r"[\s\W_]+", "", unicodedata.normalize("NFKC", s or "").lower())


def bigram_tokens(s: str) -> str:
    """规范化 bigram 列：相邻字符的 bigram 各包成 4 字符 token（~xy~），排序去重、空格拼起来。
    FTS5 的 trigram 分词器切不出 2 字查询；把 bigram 撑成 4 字符后，同一个 trigram 索引可以按整 token 短语命中 2 字词。"""
    t = norm_text(s)
    if len(t) < 2:
        return ""
    return " ".join(sorted({f"~{t[i]}{t[i + 1]}~" for i in range(len(t) - 1)}))


def _fts_row_key(ref: str, kind: str, text: str, topic: str, grams: str) -> tuple:
    return (ref, kind, text or "", topic or "", grams or "")


def _fts_projection(ref: str, kind: str, text: str, topic: str = "") -> tuple[str, str, str, str, str]:
    """一条索引行的统一五元组 (ref, kind, text, topic, bigrams)。topic 只对 claim 有；bigrams 投影 text + topic。"""
    topic = provenance.normalize_claim_fields(None, topic)[1] or ""
    return (ref, kind, text or "", topic, bigram_tokens(f"{text or ''} {topic}".strip()))


def _fts_columns_db(db) -> set[str]:
    try:
        return {r["name"] for r in db.all("PRAGMA table_info(memory_fts)")}
    except (sqlite3.DatabaseError, AttributeError, TypeError):
        return set()


def _fts_columns_conn(c: sqlite3.Connection) -> set[str]:
    try:
        return {r[1] for r in c.execute("PRAGMA table_info(memory_fts)").fetchall()}
    except sqlite3.DatabaseError:
        return set()


def index_rows(root: Path, diary_rels: list[str] | tuple[str, ...], read: Callable[..., list[tuple]]) -> list[tuple[str, str, str, str, str]]:
    """检索索引里应该有的全部行 (ref, kind, text, topic, bigrams)：MEMORY.md、近期日记、人物 / 群组页分块，
    所有可检索 claims（INDEXED + 旧说法 superseded/expired），以及保留的 memory_items（整理过的 / 待整理的都进）。
    只吃路径和读库函数，不依赖 app，所以子进程里也能算；单一口径（角色 kind，不写语义 claim kind）。"""
    rows: list[tuple[str, str, str, str, str]] = [_fts_projection(f"MEMORY.md#{i}", "file", ch)
                                                  for i, ch in enumerate(chunk_markdown(_read_ws(root, "MEMORY.md")))]
    for rel in diary_rels:
        rows += [_fts_projection(f"{rel}#{i}", "diary", ch) for i, ch in enumerate(chunk_markdown(_read_ws(root, rel), 600))]
    for sub in ("memory/people", "memory/groups"):  # 人物/群组关系页也可检索（逆向 H5）
        d = root / sub
        for pth in sorted(d.glob("*.md")) if d.exists() else []:
            if pth.name != "INDEX.md":
                rel = f"{sub}/{pth.name}"
                rows += [_fts_projection(f"{rel}#{i}", "person" if "people" in sub else "group", ch)
                         for i, ch in enumerate(chunk_markdown(pth.read_text(encoding="utf-8"), 800))]
    # 结论进检索：记住的、刚记下的、待整理的，加上旧说法（被取代 / 过期）。索引里只放正文和 topic，日期和标记出结果时现拼（claim_line）。
    # kind 列写角色（FTS_ROLE_CLAIM / FTS_ROLE_ITEM / "file" / "diary" / "person" / "group"），不写语义 kind：
    # 语义 kind 在 memory_claims.kind 里，出结果时按角色回查补成 claim_kind（rebuild_index 与本函数同一口径）。
    statuses = INDEXED + OLD_STATUSES
    rows += [_fts_projection(cid, FTS_ROLE_CLAIM, text, topic) for cid, text, topic in read(  # 只读这三列：整行几万条太重
        f"SELECT claim_id, text, topic FROM memory_claims WHERE status IN ({','.join('?' * len(statuses))})",
        statuses) if text]
    # 观察条目：保留的都进同一个索引（包括已整理 / extracted / skipped_no_quote），只排除密钥兜底和 judge 丢掉的。
    try:
        items = read("SELECT item_id, text FROM memory_items WHERE consolidation_state NOT IN ('blocked_secret','dropped_judge')"
                     " AND text IS NOT NULL AND text <> ''")
    except sqlite3.OperationalError:  # 还没补 consolidation_state 的老库 / 隔离夹具：保守地当全部保留
        items = read("SELECT item_id, text FROM memory_items WHERE text IS NOT NULL AND text <> ''")
    rows += [_fts_projection(iid, FTS_ROLE_ITEM, text) for iid, text in items if text]
    return rows


def _insert_fts_rows(c: sqlite3.Connection, rows: list[tuple], v3: bool) -> None:
    """按实际表结构批量写入。三列表只存正文，五列表同时存主题和二元词。"""
    if v3:
        c.executemany("INSERT INTO memory_fts(ref, kind, text, topic, bigrams) VALUES(?,?,?,?,?)", rows)
    else:
        c.executemany("INSERT INTO memory_fts(ref, kind, text) VALUES(?,?,?)", (r[:3] for r in rows))


def rebuild_index(c: sqlite3.Connection) -> int:
    """按产品口径把 memory_fts 整表重建（先清空再灌），返回索引里的行数。
    给「不是通过本模块的写路径、但把 memory_claims / memory_items 灌进来了」的调用方用：表是独立内容的 fts5（没有触发器），
    光有行不会让它可检索，检索侧（search / 预取）就永远查不到——现在只有评测沙箱的 test.world_seed 走这条路，
    它在自己的写事务里调（同一个事务，索引和正文一起生效或一起回滚）。
    口径与 index_rows 一致：所有可检索 claims（含旧说法）+ 保留的 memory_items（整理过的也进）；空正文不进索引。
    kind 列写角色（'claim' / 'item'）。"""
    v3 = set(_FTS_V3_COLS) <= _fts_columns_conn(c)
    statuses = INDEXED + OLD_STATUSES
    rows: list[tuple[str, str, str, str, str]] = []
    for cid, text, topic in c.execute(
            f"SELECT claim_id, text, topic FROM memory_claims WHERE status IN ({','.join('?' * len(statuses))})"
            " AND text IS NOT NULL AND text <> ''", statuses):
        rows.append(_fts_projection(cid, FTS_ROLE_CLAIM, text, topic))
    try:
        items = c.execute("SELECT item_id, text FROM memory_items WHERE consolidation_state NOT IN ('blocked_secret','dropped_judge')"
                          " AND text IS NOT NULL AND text <> ''").fetchall()
    except sqlite3.OperationalError:
        items = c.execute("SELECT item_id, text FROM memory_items WHERE text IS NOT NULL AND text <> ''").fetchall()
    rows += [_fts_projection(iid, FTS_ROLE_ITEM, text) for iid, text in items if text]
    # 只重建库里来的 claim / item；MEMORY.md、日记、人物 / 群组页的分块由 index_rows 管，
    # 这里没有 workspace 可读，不能把它们一起清空（否则 test.world_seed / 评测复位后这些内容搜不到）。
    chunk_kinds = tuple(sorted(CHUNK_KINDS))
    c.execute(f"DELETE FROM memory_fts WHERE kind NOT IN ({','.join('?' * len(chunk_kinds))})", chunk_kinds)
    if rows:
        _insert_fts_rows(c, rows, v3)
    return len(rows)


def sync_index(rows: list[tuple], read: Callable[..., list[tuple]], write: Callable[[], Any], chunk: int, pause: float = 0.0) -> int:
    """把 memory_fts 对到 rows 上：只删改了的、补缺的（全量重建要把几万行 trigram 索引整个重写）。
    直接复用 index_rows 算好的 (ref, kind, text, topic, bigrams)，只为缺列的输入补算。
    先读出要动的行，再每 chunk 行一个短写事务提交——持写锁的一段不超过一块；中途被杀只是少对了一部分，
    下一次再对会补齐（幂等）。块与块之间让 pause 秒：不让一下的话刚提交完马上又拿到写锁，别处等锁的写（SQLite 的等锁是隔一会儿再试）一直抢不到。
    返回索引里的目标行数。"""
    def blocks(xs: list):
        for i in range(0, len(xs), chunk):
            if i and pause:
                time.sleep(pause)
            yield xs[i:i + chunk]

    cols = {row[1] for row in read("PRAGMA table_info(memory_fts)")}
    v3 = set(_FTS_V3_COLS) <= cols
    desired: dict[tuple, tuple] = {}
    for r in rows:
        if len(r) < 5:
            projected = _fts_projection(*r[:3])
        else:
            projected = tuple(r[:5]) if r[4] else _fts_projection(*r[:4])
        key = _fts_row_key(*projected) if v3 else _fts_row_key(*projected[:3], "", "")
        desired.setdefault(key, projected)
    if v3:
        existing = read("SELECT rowid, ref, kind, text, topic, bigrams FROM memory_fts")
    else:
        existing = read("SELECT rowid, ref, kind, text FROM memory_fts")
    seen: set[tuple] = set()
    stale: list[tuple] = []
    for e in existing:
        key = _fts_row_key(*e[1:6]) if v3 else _fts_row_key(e[1], e[2], e[3], "", "")
        if key in desired and key not in seen:
            seen.add(key)
        else:
            stale.append(tuple(e))
    # 删除 / 补齐都分块提交；每块用 rowid + 全部身份列做前态核对，重建复用 rowid 时不误删新行。
    if v3:
        del_sql = "DELETE FROM memory_fts WHERE rowid=? AND ref IS ? AND kind IS ? AND text IS ? AND topic IS ? AND bigrams IS ?"
    else:
        del_sql = "DELETE FROM memory_fts WHERE rowid=? AND ref IS ? AND kind IS ? AND text IS ?"
    for part in blocks(stale):
        with write() as c:
            if v3:
                c.executemany(del_sql, [(e[0], e[1], e[2], e[3], e[4], e[5]) for e in part])
            else:
                c.executemany(del_sql, [(e[0], e[1], e[2], e[3]) for e in part])
    missing = [rr for k, rr in desired.items() if k not in seen]

    def live(c, part: list[tuple]) -> list[tuple]:
        """写锁内按编号重新核对源行（与拿到 rows 的快照之间可能发生遗忘 / 删除 / 整理）：源没了或正文变了的行不写回。"""
        claims: dict[str, tuple] = {}
        claim_ids = [r[0] for r in part if r[1] == FTS_ROLE_CLAIM]
        if claim_ids:
            marks = ",".join("?" * len(claim_ids))
            statuses = INDEXED + OLD_STATUSES
            try:
                rows = c.execute(f"SELECT claim_id, text, topic FROM memory_claims WHERE claim_id IN ({marks})"
                                 f" AND status IN ({','.join('?' * len(statuses))})", (*claim_ids, *statuses)).fetchall()
                claims = {row[0]: (row[1], row[2] or "") for row in rows}
            except sqlite3.OperationalError:
                rows = c.execute(f"SELECT claim_id, text FROM memory_claims WHERE claim_id IN ({marks})"
                                 f" AND status IN ({','.join('?' * len(statuses))})", (*claim_ids, *statuses)).fetchall()
                claims = {row[0]: (row[1], "") for row in rows}
        items: dict[str, tuple] = {}
        item_ids = [r[0] for r in part if r[1] == FTS_ROLE_ITEM]
        if item_ids:
            marks = ",".join("?" * len(item_ids))
            try:
                rows = c.execute(f"SELECT item_id, text, consolidation_state FROM memory_items WHERE item_id IN ({marks})",
                                 item_ids).fetchall()
                items = {row[0]: (row[1], row[2]) for row in rows if row[2] not in ("blocked_secret", "dropped_judge")}
            except sqlite3.OperationalError:
                rows = c.execute(f"SELECT item_id, text FROM memory_items WHERE item_id IN ({marks})",
                                 item_ids).fetchall()
                items = {row[0]: (row[1], "pending") for row in rows if row[1]}
        out = []
        for r in part:
            if r[1] == FTS_ROLE_CLAIM:
                cur = claims.get(r[0])
                if not cur or cur[0] != r[2] or (v3 and (provenance.normalize_claim_fields(None, cur[1])[1] or "") != (r[3] or "")):
                    continue
            elif r[1] == FTS_ROLE_ITEM:
                cur = items.get(r[0])
                if not cur or cur[0] != r[2]:
                    continue
            out.append(r)
        return out

    for part in blocks(missing):
        with write() as c:
            part = live(c, part)
            if not part:
                continue
            _insert_fts_rows(c, part, v3)
    return len(desired)


def query_terms(q: str) -> list[str]:
    """把查询拆成检索词：英文 / 数字词（≥2 字）；数字 + 量词（8月 / 15号 / 30元）合成一个词；中文按 2 字与 3 字滑窗；
    连续的 ASCII + 中文混合串（C盘 / 3楼 / a咖）也保留成一个词，让 2 字混合查询走 bigrams。
    单字的中文 run（「月」「钱」「的」这种夹在空格里的一个汉字）丢掉：它进 LIKE 档就是 `%月%`，一动几千行全是噪声，
    而且单字本身给不出能用的命中——两字及以上的 run 才有意义（2 字词走 LIKE 档，结果里 tier="like"）。
    「8月」这种会同时切成裸数字「8」（1 字，丢掉）和裸单字 run「月」（丢掉），不补的话整个说法就没了：量词前面带数字时
    合成一个检索词，不带数字的裸单字 run 照旧丢。"""
    q = unicodedata.normalize("NFKC", q or "")
    terms: list[str] = []
    for w in _WORD.findall(q):
        if len(w) >= 2:
            terms.append(w.lower())
    for num, unit in _NUM_UNIT.findall(q):
        terms.append(f"{num}{unit}".lower())
    for run in _CJK.findall(q):
        if len(run) < 2:
            continue
        if len(run) <= 3:
            terms.append(run)
        else:
            terms += [run[i : i + 3] for i in range(len(run) - 2)]
            terms += [run[i : i + 2] for i in range(len(run) - 1)]
    for run in _MIXED.findall(q):
        if len(run) < 2:
            continue
        has_ascii = any(c.isascii() and c.isalnum() for c in run)
        has_cjk = any(not c.isascii() for c in run)
        if has_ascii and has_cjk:
            terms.append(run.lower())
    seen, out = set(), []
    for t in terms:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out[:40]


def _independent_terms(terms: list[str]) -> list[str]:
    """补充档里同一个数量的裸数字、单位与合成词只算一次，不能单靠「15」和「15号」过双词门槛。"""
    parts = set()
    for term in terms:
        if match := _NUM_UNIT.fullmatch(term):
            parts.update(match.groups())
    return [t for t in dict.fromkeys(terms) if t not in parts]


def bigrams(text: str) -> dict[str, int]:
    t = re.sub(r"[\s\W_]+", "", (text or "").lower())
    out: dict[str, int] = {}
    for i in range(max(1, len(t) - 1)):
        g = t[i : i + 2]
        if g:
            out[g] = out.get(g, 0) + 1
    return out


@functools.lru_cache(maxsize=16384)
def bigram_vec(text: str) -> tuple[dict[str, int], float]:
    """text_similarity 的一侧：二元组计数和模长（记住算过的；返回的计数表不要改）。"""
    x = bigrams(text)
    return x, sum(v * v for v in x.values()) ** 0.5


def vec_similarity(a: tuple[dict[str, int], float], b: tuple[dict[str, int], float]) -> float:
    (x, nx), (y, ny) = a, b
    if not nx or not ny:
        return 0.0
    if len(x) > len(y):
        x, y = y, x
    return sum(v * y.get(k, 0) for k, v in x.items()) / (nx * ny)


def text_similarity(a: str, b: str) -> float:
    """字符二元组余弦（0–1）：没配 embedding 模型时的同条判定；措辞几乎一样才过 0.88。"""
    return vec_similarity(bigram_vec(a), bigram_vec(b))


def cosine(a: list[float], b: list[float]) -> float:
    na, nb = sum(x * x for x in a) ** 0.5, sum(x * x for x in b) ** 0.5
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


def section_names(lang: str) -> list[str]:
    """五节标题：policy layout.sections.<lang> 可改（必须五个，顺序对应 KIND_SECTION）；改名后旧标题的节不会自动迁移。"""
    custom = pol(f"layout.sections.{lang}", None)
    if isinstance(custom, list) and len(custom) == 5 and all(isinstance(x, str) and x.strip() for x in custom):
        return [x.strip() for x in custom]
    return SECTIONS.get(lang, SECTIONS["zh"])


def ensure_sections(text: str, lang: str) -> str:
    """MEMORY.md 补齐五节标题（缺哪节按顺序补在末尾，已有内容不动）。"""
    lines = (text or "# MEMORY\n").rstrip().splitlines() or ["# MEMORY"]
    have = {ln[3:].strip() for ln in lines if ln.startswith("## ")}
    miss = [n for n in section_names(lang) if n not in have]
    if not miss:
        return "\n".join(lines) + "\n"
    for n in miss:
        lines += ["", f"## {n}"]
    return "\n".join(lines) + "\n"


def section_body(text: str, name: str) -> list[str]:
    """取记忆摘要中要展示的条目行（到下一个 ## 为止）。"""
    out, inside = [], False
    for ln in (text or "").splitlines():
        if ln.startswith("## "):
            inside = ln[3:].strip() == name
            continue
        if inside and ln.strip():
            out.append(display_brand(ln))
    return out


def numbered(text: str) -> tuple[list[str], str]:
    lines = text.splitlines()
    return lines, "\n".join(f"{i:>3}| {ln}" for i, ln in enumerate(lines, 1))


def text_hash(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:12]


_LABEL = re.compile(r"^[^\s\-#<*][^：:\n]{0,24}[：:]")


def comment_lines(lines: list[str]) -> set[int]:
    """<!-- --> 注释占的行号（1 起）。"""
    out, inside = set(), False
    for i, ln in enumerate(lines, 1):
        if inside or "<!--" in ln:
            out.add(i)
            tail = ln.split("<!--")[-1] if "<!--" in ln else ln
            inside = "-->" not in tail
    return out


OVER_BUDGET = "改完超过"


def check_edits(lines: list[str], edits: list[dict], budget: int, title: str = "# MEMORY", profile: bool = False,
                sections: list[str] | None = None) -> tuple[list[dict], list[str]]:
    """快照中每行只能替换或删除一次。行后的插入位置可容纳多条独立审核的编辑。budget=0 不查预算。
    profile=True（USER.md，M-PIPE-10）：不能改 #/## 标题和注释；“标签：值”行只能改值、不能删；增删行只能在第一个 ## 小节之后。
    sections（MEMORY.md 五节）：这几节的标题不能改、不能删，也不能新增别的 ## 小节。"""
    n, used, ok, probs = len(lines), set(), [], []
    fixed = {f"## {x}" for x in sections or []}
    comments = comment_lines(lines) if profile else set()
    first_sec = next((i for i, ln in enumerate(lines, 1) if ln.startswith("## ")), n + 1)
    for i, e in enumerate(edits):
        op, ln = e.get("op"), e.get("line")
        if op not in ("replace", "insert_after", "delete") or not isinstance(ln, int):
            probs.append(f"edit {i}: op/line 无效")
            continue
        lo = 0 if op == "insert_after" else 1
        if not lo <= ln <= n:
            probs.append(f"edit {i}: 行号 {ln} 越界（1–{n}）")
            continue
        if op == "replace" and (e.get("text") or "").splitlines() == [lines[ln - 1]]:
            continue  # 原文回写没有变化，不进审核、移出日记或修改计数
        if op != "insert_after" and ln in used:
            probs.append(f"edit {i}: 第 {ln} 行重复修改")
            continue
        if op in ("replace", "delete") and lines[ln - 1].startswith(title) and title not in (e.get("text") or ""):
            probs.append(f"edit {i}: 不能去掉 {title} 标题")
            continue
        if op != "delete" and not (e.get("text") or "").strip():
            probs.append(f"edit {i}: text 为空")
            continue
        if fixed:
            cur = lines[ln - 1].strip() if ln else ""
            new_heads = [x.strip() for x in (e.get("text") or "").splitlines() if x.startswith("## ")]
            if op in ("replace", "delete") and cur in fixed and cur not in new_heads:
                probs.append(f"edit {i}: 第 {ln} 行是固定小节“{cur[3:]}”的标题，不能改")
                continue
            if any(h not in fixed or (h != cur) for h in new_heads):
                probs.append(f"edit {i}: 不能新增小节，只用这五节：{'、'.join(x[3:] for x in sorted(fixed, key=lambda h: (sections or []).index(h[3:])))}")
                continue
        if profile:
            cur = lines[ln - 1] if ln else ""
            lab = _LABEL.match(cur) if op != "insert_after" else None
            if op != "insert_after" and (cur.startswith("#") or ln in comments):
                probs.append(f"edit {i}: 第 {ln} 行是标题或注释，不能改")
                continue
            if op == "delete" and lab and ln < first_sec:
                probs.append(f"edit {i}: 第 {ln} 行是标签行，只能改值，不能删")
                continue
            if op == "replace" and lab and not (e.get("text") or "").startswith(lab.group(0)):
                probs.append(f"edit {i}: 第 {ln} 行只能改“{lab.group(0)}”后面的值")
                continue
            if op == "replace" and lab and ln < first_sec and cur[lab.end():].strip() and not (e.get("text") or "")[lab.end():].strip():
                probs.append(f"edit {i}: 第 {ln} 行“{lab.group(0)}”已经有值，整理只能换成新的值，不能清空")
                continue
            if op != "replace" and ln < first_sec and not lab:
                probs.append(f"edit {i}: 增删行只能在“## ”小节下面")
                continue
            if op == "insert_after" and any(x.startswith("#") or "<!--" in x for x in (e.get("text") or "").splitlines()):
                probs.append(f"edit {i}: 不能新增标题或注释")
                continue
        if op != "insert_after":
            used.add(ln)
        ok.append({**e, "index": i})
    if budget and len(apply_edits(lines, ok).encode()) > budget:
        probs.append(f"{OVER_BUDGET} {budget} 字节预算：先把最旧的几行同一件事合成一行、压短，或删掉最旧最不重要的长期事实，再并新条目")
        return [], probs
    return ok, probs


def line_bigrams(t: str) -> set[str]:
    """line_overlap 的一侧（去掉主语、只留字母数字后的二元组）。一条要和很多行比时先算好。"""
    t = "".join(ch for ch in _bare(t) if ch.isalnum())
    return {t[i:i + 2] for i in range(len(t) - 1)}


def set_overlap(x: set[str], y: set[str]) -> float:
    return len(x & y) / max(1, min(len(x), len(y))) if x and y else 0.0


def line_overlap(a: str, b: str) -> float:
    """条目和文件行的字符二元组包含度（去掉主语后比）：换了说法（"住在杭州，上月从上海搬来" / "从上海搬到杭州居住"）也认得出。"""
    return set_overlap(line_bigrams(a), line_bigrams(b))


def apply_edits(lines: list[str], edits: list[dict]) -> str:
    """原行和行后空隙分别寻址，按快照顺序输出。同一空隙按计划顺序插入。"""
    changes: dict[int, list[str]] = {}
    after: dict[int, list[str]] = {}
    for e in edits:
        i = e["line"]
        if e["op"] == "insert_after":
            after.setdefault(i, []).extend(e["text"].splitlines())
        else:
            changes[i] = [] if e["op"] == "delete" else e["text"].splitlines()
    out = after.get(0, [])
    for i, line in enumerate(lines, 1):
        out.extend(changes.get(i, [line]))
        out.extend(after.get(i, ()))
    return "\n".join(out).rstrip() + "\n"


class Memory:
    def __init__(self, app: "App", db: "DB", cfg: "Config", ws: "Workspace", bus: "EventBus"):
        self._ri_lock = asyncio.Lock()  # 全量重建和单文件更新按顺序写索引
        self._ri_seq = 0
        self._ri_done = 0
        self.app = app
        self.db = db
        self.cfg = cfg
        self.ws = ws
        self.bus = bus

    # ---------- 记忆三张表的薄写接口（别的单元写这几张表都走这里；实现在 memory_source）----------
    def claim_add(self, vals: dict, c=None) -> None:

        memory_source.add_claim(self.db, vals, c=c)

    def claim_set(self, claim_id: str, c=None, *, not_status: tuple[str, ...] = (), **cols) -> int:

        return memory_source.set_claim(self.db, claim_id, c, not_status=not_status, **cols)

    def claims_status(self, claim_ids: list[str], status: str, c=None) -> None:

        memory_source.set_status_many(self.db, claim_ids, status, c=c)

    def item_put(self, vals: dict, c=None) -> None:

        memory_source.put_item(self.db, vals, c=c)

    def evidence_drop(self, claim_id: str, origin: str, c=None) -> int:

        return memory_source.drop_evidence(self.db, claim_id, origin, c=c)

    @property
    def tz(self):
        return self.app.tasks.tz  # 唯一时区（S-TM-9）：日记日期、7 天内安排和定时任务同一个

    def today(self) -> str:
        return datetime.now(self.tz).strftime("%Y-%m-%d")

    def lang(self) -> str:
        return i18n.effective(self.app)

    def header(self, key: str) -> str:
        """日记小标题：policy layout.diary_headers.<key>.<lang> 可改，不写用 DIARY_HEADERS。"""
        lang = self.lang()
        return str(pol(f"layout.diary_headers.{key}.{lang}", "") or DIARY_HEADERS[key].get(lang, DIARY_HEADERS[key]["zh"]))

    def marks(self) -> dict:
        return MARKS.get(self.lang(), MARKS["zh"])

    # ---------- 召回预算（num_audit1：snippet / top_k 按生效窗口同比例收放，不写死固定值） ----------
    def context_window_tokens(self) -> int | None:
        """主聊天模型的生效窗口（token）：档位、引擎自报、学到的上限三者取小；没有配置（隔离夹具）返回 None。"""
        if self.cfg is None:
            return None
        try:
            from ..model import model_profile

            model = self.cfg.model_for("chat")
            llm = getattr(self.app, "llm", None)
            learned_lookup = getattr(llm, "learned_ctx", None)
            learned = learned_lookup(model) if callable(learned_lookup) else None
            return model_profile.context_window(self.cfg, model, learned)
        except (AttributeError, TypeError, ValueError, KeyError, RuntimeError, ImportError):
            return None

    @staticmethod
    def recall_budget_tokens(window: int) -> int:
        """记忆单次召回的 token 预算：min(4000, max(256, floor(W * 0.03)))。"""
        return min(4000, max(256, int(window * 0.03)))

    def recall_limits(self, *, top_k: int | None = None, snippet_chars: int | None = None) -> tuple[int, int]:
        """memory.search 工具的 (top_k, snippet_chars)：默认值按 256K 档位标定，小窗口按召回预算比例收，
        大窗口不超过配置值；显式传入的 top_k 只缩放片段长度，不把模型/测试指定的条数改掉。"""
        explicit_k = top_k is not None
        base_k = int(top_k if explicit_k else pol("retrieval.tool_top_k", self.cfg.memory_top_k if self.cfg is not None else 10))
        base_chars = int(snippet_chars if snippet_chars is not None else pol("retrieval.snippet_chars", 500))
        if base_k <= 0:
            return 0, max(1, base_chars)
        window = self.context_window_tokens()
        if not window:
            return base_k, max(1, base_chars)
        scale = self.recall_budget_tokens(window) / 4000.0  # 4000 = 256K 档位的满预算
        if scale >= 1.0:
            return base_k, max(1, base_chars)
        k = base_k if explicit_k else max(3 if base_k >= 3 else 1, int(round(base_k * scale)))
        chars = max(120, int(round(base_chars * scale)))
        return max(1, min(base_k, k)), max(1, min(base_chars, chars))

    # ---------- 索引与检索 ----------
    def diary_files(self, days: int | None = None) -> list[str]:
        days = pol("retention.diary_index_days", DIARY_DAYS) if days is None else days
        d = self.ws.root / "memory"
        if not d.exists():
            return []
        frozen = clock.frozen_now(self.tz)
        moment = frozen or datetime.now(self.tz)
        cutoff = (moment - timedelta(days=days)).strftime("%Y-%m-%d")
        return sorted(f"memory/{p.name}" for p in d.glob("????-??-??.md")
                      if p.stem >= cutoff and (not frozen or p.stem <= moment.date().isoformat()))

    async def areindex_files(self, rels) -> int:
        """等已经读了旧正文的全量重建写完，再按文件当前内容更新索引。"""
        async with self._ri_lock:
            return await write_off_loop(self.reindex_files, rels)

    async def _index_notes(self, *ids: str | None) -> None:
        """只同步这一笔改过的结论。等全量重建结束后在写事务里重读，不能用等待前的旧正文。"""
        if (later := _REINDEX_LATER.get()) is not None and later[1]:
            later[0] = True
            return
        refs = tuple(dict.fromkeys(cid for cid in ids if cid))
        marks = ",".join("?" * len(refs))

        def sync() -> None:
            with self.db.write() as c:
                v3 = set(_FTS_V3_COLS) <= _fts_columns_conn(c)
                desired = {cid: _fts_projection(cid, FTS_ROLE_CLAIM, text, topic)
                           for cid, text, topic, status in c.execute(
                               f"SELECT claim_id, text, topic, status FROM memory_claims WHERE claim_id IN ({marks})", refs)
                           if text and status in INDEXED + OLD_STATUSES}
                cols = "ref, kind, text, topic, bigrams" if v3 else "ref, kind, text"
                stale = []
                for rid, *row in c.execute(f"SELECT rowid, {cols} FROM memory_fts WHERE ref IN ({marks}) AND kind=? ORDER BY rowid",
                                           (*refs, FTS_ROLE_CLAIM)):
                    # 未变的行保留原 rowid（短词检索按它排序），重复或已撤回的投影清掉。
                    current = _fts_row_key(*row) if v3 else tuple(row)
                    if current == desired.get(row[0], ())[:len(row)]:
                        del desired[row[0]]
                    else:
                        stale.append((rid,))
                c.executemany("DELETE FROM memory_fts WHERE rowid=?", stale)
                _insert_fts_rows(c, list(desired.values()), v3)

        async with self._ri_lock:
            await write_off_loop(sync)

    def reindex_files(self, rels) -> int:
        """只同步指定工作区文件（MEMORY.md / 日记 / 人物 / 群组页）对应的 memory_fts 分块：
        删掉这些文件的旧分块并按当前正文补写新分块，不动其余几万条 memory_items / memory_claims 索引，毫秒级完成。"""
        wanted: list[tuple[str, str, int]] = []
        seen: set[str] = set()
        for rel in rels or ():
            r = str(rel or "").strip().replace("\\", "/")
            if not r or r in seen:
                continue
            seen.add(r)
            if r == "MEMORY.md":
                wanted.append((r, "file", 800))
            elif r.startswith("memory/people/") and r.count("/") == 2 and r.endswith(".md") and not r.endswith("/INDEX.md"):
                wanted.append((r, "person", 800))
            elif r.startswith("memory/groups/") and r.count("/") == 2 and r.endswith(".md") and not r.endswith("/INDEX.md"):
                wanted.append((r, "group", 800))
            elif re.fullmatch(r"memory/\d{4}-\d{2}-\d{2}\.md", r):
                wanted.append((r, "diary", 600))
        if not wanted:
            return 0
        cols = _fts_columns_db(self.db)
        if not cols:
            return 0
        v3 = set(_FTS_V3_COLS) <= cols
        inserted = 0
        diaries = set(self.diary_files()) if any(kind == "diary" for _, kind, _ in wanted) else set()
        with self.db.write() as c:
            for rel, kind, max_chars in wanted:
                prefix = f"{rel}#"
                c.execute("DELETE FROM memory_fts WHERE instr(ref, ?)=1", (prefix,))
                if kind == "diary" and rel not in diaries:
                    continue
                text = _read_ws(self.ws.root, rel)
                if not text:
                    continue
                rows = [_fts_projection(f"{rel}#{i}", kind, ch) for i, ch in enumerate(chunk_markdown(text, max_chars))]
                _insert_fts_rows(c, rows, v3)
                inserted += len(rows)
        return inserted

    def reindex(self) -> int:
        """重建检索索引（同步，约 19 个调用点在原线程里调）：整个重建经重活入口（memory_reindex）在子进程里做，本线程等结果、事件循环不被占。
        只删改了的、补缺的，分块提交（每块一个短写事务）。没有在跑的事件循环（脚本、测试）或本身在事件循环线程里：原样在本线程里做（循环线程里不停顿）。"""
        if (later := _REINDEX_LATER.get()) is not None and later[1]:  # 段里起的任务拿着同一份上下文：段完了它们再调就当场做
            later[0] = True
            return 0
        from .heavy_workers import off_loop

        loop = off_loop(self.app)
        if loop is not None:
            return asyncio.run_coroutine_threadsafe(self._reindex_heavy(), loop).result()
        pending = self.db.kv_get(REINDEX_PENDING_KV)  # 这一遍之前留下的遗忘标记：这一遍做完才算数；做的过程中又来了新的遗忘（编号变了）就留着它
        n = self._reindex_here(pause=not _on_loop())
        self._reindex_settled(pending)
        return n

    async def areindex(self) -> int:
        """事件循环里的协程调这个（不是 reindex()：那个在循环线程里只能原地做）：在子进程里重建，等它做完。reindex_batch 段里只记一笔。"""
        if (later := _REINDEX_LATER.get()) is not None and later[1]:
            later[0] = True
            return 0
        return await self._reindex_heavy()

    def _reindex_settled(self, pending: str | None) -> None:
        """重建成功返回了才清遗忘标记（按编号条件清）；抛错 / 进程在中途退出：标记还在，下次启动的 App.init 重建接着做。
        memory_fts 开了 secure-delete，这一遍删掉的旧行词项当场清掉，不再记整表重建的账。"""
        if pending:
            self.db.kv_del_if(REINDEX_PENDING_KV, pending)

    def _reindex_here(self, pause: bool) -> int:
        from .heavy_workers import REINDEX_CHUNK, REINDEX_PAUSE_S

        def read(sql: str, args: tuple | list = ()) -> list[tuple]:
            return [tuple(r.values()) for r in self.db.all(sql, args)]

        return sync_index(index_rows(self.ws.root, self.diary_files(), read), read, self.db.write, REINDEX_CHUNK, REINDEX_PAUSE_S if pause else 0.0)

    async def _reindex_heavy(self) -> int:
        """子进程里重建（重活 memory_reindex，同一时刻只有一个）。同 (kind, key) 在跑时执行器会让后来的人等同一个结果，但那一个可能在后来人写入之前就读过了：
        所以自己排队（锁），轮到时才提交；轮到时若有一次在自己登记之后才开始的已经做完，就不用再做。"""
        from .heavy_workers import reindex_fts, submit

        self._ri_seq += 1
        mine = self._ri_seq
        async with self._ri_lock:
            if self._ri_done >= mine:
                return 0
            started = self._ri_seq
            pending = self.db.kv_get(REINDEX_PENDING_KV)  # 提交前读：子进程在这之后才读源，遗忘留的标记这一遍一定覆盖到；之后又来的遗忘编号变了，留着
            n = await submit(self.app, "memory_reindex", "fts", reindex_fts, str(self.db.path), str(self.ws.root), tuple(self.diary_files()), label="重建检索索引")
            self._ri_done = started
            self._reindex_settled(pending)  # 子进程抛错走不到这里：标记还在，重启后启动时的重建接着做
            return n

    def mark_reindex_pending(self) -> str:
        """遗忘开始前先留一笔持久标记：之后不管重建在哪个线程 / 进程里、有没有跑完、进程有没有重启，下一次 reindex（启动时那一次）都会补上。"""
        tok = f"{now():.6f}-{new_id('rp')}"
        self.db.kv_set(REINDEX_PENDING_KV, tok)
        return tok

    @contextlib.asynccontextmanager
    async def reindex_batch(self):
        """这一段里（含它起的同步调用）的 reindex 只记一笔，段尾在重活子进程里做一次。整理一轮里每写一笔日记、每并完一批都要 reindex，
        线上一轮在事件循环里重建四五次、每次 0.5–3 s。段里起的任务算在段里；别的任务（聊天里记一条、记忆页操作）不受影响，照旧当场重建。"""
        if (outer := _REINDEX_LATER.get()) is not None and outer[1]:
            yield
            return
        later = [False, True]
        tok = _REINDEX_LATER.set(later)
        try:
            yield
        finally:
            _REINDEX_LATER.reset(tok)
            later[1] = False
            if later[0]:  # 段尾做一次
                await self._reindex_heavy()

    def _fts_query(self, long_match: str | None, short_terms: list[str], kind_sql: str, v3: bool,
                   long_terms: list[str] | None = None) -> dict[str, dict]:
        """在一个 memory_fts 投影上取候选：≥3 字词走 trigram MATCH（v3 连 topic 列一起查），v3 再补 bigrams 命中
        （标点 / 全角 / 空白差异下 raw trigram 会漏，normalized bigrams 按各词的全部 bigram AND 取候选，打分时再按规范化正文核对），
        2 字词 v3 走 bigrams 列、pre-v3 老库退回在索引表里 text LIKE（只扫索引行，不再扫 memory_items / memory_claims 全表）。"""
        rows: dict[str, dict] = {}

        def bigram_match(terms: list[str]) -> str:
            exprs: list[str] = []
            for t in terms:
                toks = bigram_tokens(t).split()
                if not toks:
                    continue
                exprs.append(f'"{toks[0]}"' if len(toks) == 1 else "(" + " AND ".join(f'"{tok}"' for tok in toks) + ")")
            return "bigrams : (" + " OR ".join(exprs) + ")" if exprs else ""

        def add_match(match: str, bm25_order: bool) -> None:
            if bm25_order:
                sql = (f"SELECT ref, kind, text, bm25(memory_fts) AS bm25_score FROM memory_fts "
                       f"WHERE memory_fts MATCH ?{kind_sql} ORDER BY bm25_score LIMIT ?")
            else:
                sql = f"SELECT ref, kind, text FROM memory_fts WHERE memory_fts MATCH ?{kind_sql} ORDER BY rowid DESC LIMIT ?"
            for r in self.db.all(sql, (match, POOL_LIMIT)):
                rows.setdefault(r["ref"], r)

        if long_match:
            add_match(long_match, True)
        if v3:
            match = bigram_match([*(long_terms or []), *short_terms])
            if match:
                add_match(match, False)
        elif short_terms:
            cond = " OR ".join("text LIKE ? ESCAPE '\\'" for _ in short_terms)
            sql = f"SELECT ref, kind, text FROM memory_fts WHERE ({cond}){kind_sql} ORDER BY rowid DESC LIMIT ?"
            for r in self.db.all(sql, (*[f"%{esc_like(t)}%" for t in short_terms], POOL_LIMIT)):
                rows.setdefault(r["ref"], r)
        return rows

    def _claim_topic_candidates(self, terms: list[str]) -> dict[str, dict]:
        """仅三列 FTS 需要从 memory_claims 查主题，五列 FTS 直接匹配 text 和 topic。"""
        words = [t.lower() for t in dict.fromkeys(terms) if len(t) >= 2][:8]
        if not words:
            return {}
        cond = " OR ".join("lower(coalesce(topic,'')) LIKE ? ESCAPE '\\'" for _ in words)
        rows = self.db.all(
            f"SELECT claim_id, text FROM memory_claims WHERE status IN ({','.join('?' * len(INDEXED))}) AND ({cond}) LIMIT ?",
            (*INDEXED, *[f"%{esc_like(w)}%" for w in words], POOL_LIMIT))
        return {r["claim_id"]: {"ref": r["claim_id"], "kind": FTS_ROLE_CLAIM, "text": r["text"]} for r in rows if r["text"]}

    def search(self, query: str, top_k: int = 8, *, since: float | str | None = None,
               until: float | str | None = None, trace: dict | None = None) -> list[dict]:
        """记忆检索：单一 memory_fts 投影出候选，再按统一分数排——
            score = 档位权重 × 检索词覆盖（池内 IDF）× topic 加权 × salience 权重 × 时间衰减（见 TIER_WEIGHTS 的注释）

        同一个索引同时收：文件/日记/人物页分块、所有可检索 claim（INDEXED + 旧说法）、保留的 memory_items；
        ≥3 字检索词用 trigram MATCH（同时查 text 与 topic），2 字中文/短词用 bigrams 列（v3；pre-v3 老库退回索引表内 LIKE）。
        档位：0 bm25 / 1 like（短词）/ 2 item（观察条目，要求命中 ≥2 个检索词，占 retrieval.item_slots）/
              3 old（superseded/expired 的旧说法，权重 0.3，占 retrieval.old_slots，结果带 status，被取代的带 replaced_by）。
        topic 也在同一个索引里：正文里没有那个词、topic 里有，同样进候选并按 TOPIC_BOOST 加权。
        时间：created_at 算 0.5^(age / 半衰期) 衰减；since / until 给窗口（epoch 秒或 'YYYY-MM-DD'），
        查询里带「上周 / 昨天 / 最近三天」也自动折成窗口；只有时间没有内容词的查询按窗口列（_window_only）。
        每条结果带 tier（"bm25" / "like" / "item" / "old"）和 score，claim 结果还带 status 与 claim_kind（语义 kind）。
        trace 仅记录检索词、候选编号和分数、过滤前及最终编号、窗口，默认不收集。"""
        now = clock.now_local(self.tz)
        half = pol("retrieval.diary_half_life_days", 30)  # 日期衰减半衰期：沿用既有配置键，改名要动 config-table 与用户配置
        word, win = parse_time_window(query, now)
        if word:  # 时间词不进检索词：它说的是什么时候，不是说什么
            query = query.replace(word, " ")
        lo = _epoch(since, now) if since is not None else (win[0] if win else None)
        hi = _epoch(until, now) if until is not None else (win[1] if win else None)
        terms = query_terms(query)
        if trace is not None:
            trace.update(terms=terms, pool=[], final=[], pre_post=[], window=[lo, hi], window_word=word)
        if top_k <= 0:
            return []
        if not terms:
            return self._window_only(lo, hi, top_k, trace=trace)
        v3 = set(_FTS_V3_COLS) <= _fts_columns_db(self.db)
        long_terms = [t for t in terms if len(t) >= 3]
        short = [t for t in terms if len(t) < 3]
        long_match = ""
        if long_terms:
            quoted = " OR ".join('"' + t.replace('"', '""') + '"' for t in long_terms)
            long_match = f"{{text topic}} : ({quoted})" if v3 else f"text : ({quoted})"
        long_raw = self._fts_query(long_match, [], " AND kind<>'item'", v3, long_terms) if long_match else {}
        short_raw = self._fts_query(None, short, " AND kind<>'item'", v3) if short else {}
        topic_raw = {} if v3 else self._claim_topic_candidates(terms)
        claim_refs = [r["ref"] for r in (*long_raw.values(), *short_raw.values(), *topic_raw.values()) if r["kind"] == FTS_ROLE_CLAIM]
        claims = self._claims_by_id(claim_refs)
        old_candidates: dict[str, dict] = {}

        def split(rows: dict[str, dict]) -> dict[str, dict]:
            out: dict[str, dict] = {}
            for ref, r in rows.items():
                if r["kind"] == FTS_ROLE_CLAIM:
                    src = claims.get(ref) or {}
                    if not src or src.get("text") != r["text"]:
                        continue
                    if src.get("status") in OLD_STATUSES:
                        old_candidates.setdefault(ref, r)
                        continue
                    if src.get("status") not in INDEXED:
                        continue
                elif r["kind"] not in CHUNK_KINDS:
                    continue
                out.setdefault(ref, r)
            return out

        long_rows = split(long_raw)
        short_rows = split({k: v for k, v in short_raw.items() if k not in long_rows})
        topic_rows: dict[str, dict] = {}
        for ref, r in topic_raw.items():
            src = claims.get(ref) or {}
            if src.get("status") not in INDEXED or src.get("text") != r["text"]:
                continue
            if ref not in long_rows and ref not in short_rows:
                topic_rows[ref] = r
        # 记忆索引可能正在重建。只接受源行仍存在、文字仍相同的命中，避免旧索引在删除、重写后复活。
        blocked, exclude = fence_rules(self.db)
        pool: list[dict] = []
        for tier, rows in ((0, long_rows), (1, short_rows), (0, topic_rows)):
            for r in rows.values():
                rec = self._scorable(r, claims, {}, tier)
                if rec is not None:
                    pool.append(rec)
        by_ref: dict[str, dict] = {}
        for rec in pool:  # 同一条在长词 / 短词 / topic 都命中时只留一份，取更靠前的档位
            prev = by_ref.get(rec["ref"])
            if prev is None or rec["tier"] < prev["tier"]:
                by_ref[rec["ref"]] = rec
        pool = list(by_ref.values())
        low_terms = list(dict.fromkeys(n for t in terms if (n := norm_text(t))))
        kept: list[dict] = []
        for c in pool:
            c["time"] = self._row_time(c["kind"], c["ref"], c["src"])
            if not _in_window(c["time"], lo, hi):
                continue
            topic = norm_text(c["src"].get("topic") or "") if c["kind"] == FTS_ROLE_CLAIM else ""
            c["topic_hit"] = bool(topic) and any(t in topic for t in low_terms)
            c["probe"] = norm_text(c["text"]) + " " + topic  # 覆盖算在规范化「正文 + topic」上：topic 命中就是命中
            if term_hit(c["text"], blocked, exclude):
                continue
            kept.append(c)
        covs = self._coverage(kept, low_terms)
        for c, cv in zip(kept, covs):
            c["hits"] = sum(1 for t in low_terms if t in c["probe"])
            c["cov"] = round(cv, 4)
            c["score"] = (TIER_WEIGHTS[c["tier"]] * cv * _salience_weight(c["src"].get("salience") if c["kind"] == FTS_ROLE_CLAIM else None)
                          * self._row_decay(c, now, half) * (1 + TOPIC_BOOST if c["topic_hit"] else 1.0))
        scored = [c for c in kept if c["hits"] > 0 and c["cov"] > 0]
        scored.sort(key=lambda x: (x["score"], x["kind"] == FTS_ROLE_CLAIM), reverse=True)
        covered = self._covered_chunks(scored, low_terms)
        cap = max(1, top_k // 2)  # top_k=1 时只有主档为空才用补充档
        # 主档至少保留一半名额，补充档按实际可用候选分配；两项设为 0 时只填空位。
        budget = max(0, top_k // 2)
        item_cap = min(cap, max(0, int(pol("retrieval.item_slots", 2))), budget, max(0, top_k - 1))
        old_cap = min(cap, max(0, int(pol("retrieval.old_slots", 2))), max(0, budget - item_cap), max(0, top_k - item_cap - 1))
        primary: list[dict] = []
        # 主档先为具体事实留位置。没有足够事实时，按原排序补回其余分块，日记的不同日期仍保留。
        cs = int(pol("retrieval.chunk_slots", 0))
        chunk_cap = max(1, top_k // 3) if cs == 0 else (top_k if cs < 0 else cs)
        chunks = 0
        overflow: list[dict] = []
        for c in scored:
            if c["ref"] in covered:
                continue
            rec = {"ref": c["ref"], "kind": c["kind"], "text": c["text"], "hits": c["hits"], "cov": c["cov"],
                   "tier": TIER_NAMES[c["tier"]], "score": c["score"]}
            if c["kind"] in CHUNK_KINDS:
                if chunks >= chunk_cap:
                    overflow.append(rec)
                    continue
                chunks += 1
            primary.append(rec)
        # 补充档（观察条目 / 旧说法）同样从 memory_fts 取候选：只有真要用到才查，不再扫 memory_items 全表。
        supp_items: list[dict] = []
        supp_old: list[dict] = []
        indep = _independent_terms(low_terms)
        if (item_cap or old_cap or len(primary) + len(overflow) < top_k) and len(indep) >= 2:
            seen = {c["ref"] for c in scored}
            item_raw = self._fts_query(long_match or None, short, " AND kind='item'", v3, long_terms)
            items_by = self._items_by_id(list(item_raw.keys()))
            item_rows = []
            for ref, r in item_raw.items():
                src = items_by.get(ref) or {}
                if not src or src.get("text") != r["text"] or src.get("consolidation_state") in ("blocked_secret", "dropped_judge"):
                    continue
                low = norm_text(src["text"])
                hits = sum(t in low for t in indep)
                if hits >= 2 and not term_hit(src["text"], blocked, exclude):
                    item_rows.append({"ref": ref, "kind": FTS_ROLE_ITEM, "text": src["text"], "hits": hits,
                                      "created_at": src.get("created_at"), "probe": low})
            item_rows.sort(key=lambda r: r["hits"], reverse=True)
            old_raw = dict(old_candidates)
            if old_cap:
                for ref, r in self._fts_query(long_match or None, short, " AND kind='claim'", v3, long_terms).items():
                    old_raw.setdefault(ref, r)
            old_claims = self._claims_by_id(list(old_raw.keys()))
            old_rows = []
            for ref, r in old_raw.items():
                src = old_claims.get(ref) or {}
                if src.get("status") not in OLD_STATUSES or src.get("text") != r["text"]:
                    continue
                low = norm_text(src["text"]) + " " + norm_text(src.get("topic") or "")
                hits = sum(t in low for t in indep)
                if hits >= 2:
                    old_rows.append({"ref": ref, "kind": FTS_ROLE_CLAIM, "text": src["text"], "hits": hits,
                                     "status": src.get("status"), "salience": src.get("salience"),
                                     "created_at": src.get("created_at"), "probe": low})
            old_rows.sort(key=lambda r: r["hits"], reverse=True)
            supp_items = self._scored_supplements([r for r in item_rows if r["ref"] not in seen], 2, low_terms, lo, hi, now, half)
            supp_old = self._scored_supplements([r for r in old_rows if r["ref"] not in seen], 3, low_terms, lo, hi, now, half)
        # 补充档共享最多一半名额。去重后用剩余主档补空位，避免空槽和重复观察。
        keep = top_k - min(item_cap, len(supp_items)) - min(old_cap, len(supp_old))
        primary.extend(overflow)
        out = primary[:keep]
        available = min(cap, top_k - len(out))
        n_old = min(old_cap, len(supp_old), available)
        taken_items = []
        for rec in supp_items:
            if len(taken_items) >= available - n_old:
                break
            if not self._item_duplicate(rec, out + taken_items):
                taken_items.append(rec)
        n_old = min(len(supp_old), available - len(taken_items))
        keep = top_k - len(taken_items) - n_old
        out = primary[:keep] + taken_items + supp_old[:n_old]
        if trace is not None:
            trace["pool"] = [{k: x[k] for k in ("ref", "kind", "tier", "hits", "score")}
                             for x in primary + supp_items + supp_old]
            trace["pre_post"] = [h["ref"] for h in out]
        # 排序后再次按编号核对当前源行。并发删除、更新、遗忘时不能从旧索引或旧候选返回正文。
        claims = self._claims_by_id([h["ref"] for h in out if h["kind"] == FTS_ROLE_CLAIM])
        items = self._items_by_id([h["ref"] for h in out if h["kind"] == FTS_ROLE_ITEM])
        replaced = self._replaced_by([cid for cid, c in claims.items() if c["status"] in OLD_STATUSES])
        result = []
        blocked, exclude = fence_rules(self.db)
        for h in out:
            ref = h["ref"]
            if h["kind"] == FTS_ROLE_CLAIM:
                c = claims.get(ref)
                if not c or c["text"] != h["text"] or (c["status"] in OLD_STATUSES) != (h["tier"] == "old"):
                    continue
                h.update(text=self.claim_line(c), status=c["status"], claim_kind=c["kind"])
                if replaced.get(ref):
                    h["replaced_by"] = replaced[ref]
            elif h["kind"] == FTS_ROLE_ITEM and (ref not in items or items[ref]["text"] != h["text"]):
                continue
            if not term_hit(h["text"], blocked, exclude):
                if h["kind"] != FTS_ROLE_CLAIM:  # claim 已由 claim_line 渲染；其余先按原文核对来源与遗忘规则。
                    h["text"] = display_brand(h["text"])
                result.append(h)
        if trace is not None:
            trace["final"] = [h["ref"] for h in result]
        return result

    def visible_claims(self, rows: list[dict]) -> list[dict]:
        """过滤刚从 memory_claims 取出的原始行，搜索、按号读、解释来源共用同一可见范围。"""
        if not rows:
            return []
        gone = _tombstoned_claims(self.db, [r["claim_id"] for r in rows])
        blocked, exclude = fence_rules(self.db)
        return [r for r in rows if r["claim_id"] not in gone and r.get("status") in INDEXED + OLD_STATUSES
                and r.get("text") and not any(term_hit(r.get(k) or "", blocked, exclude) for k in ("text", "quote", "source"))]

    def fenced(self, row: dict) -> bool:
        """读侧围栏：这一条 claim 能不能进每轮注入（turn_prompt.memory_hits 的 4 路固定要点，A17-001）。True = 不进。
        三档口径（判定本身在 forget_block.fence_hit / _tombstoned_claims，这里不另写一套）：
        ① 禁用表里的说法、还在屏蔽的墓碑说法挡住任何内容——他说过别记的、删过一次还没解禁的，库里留着也不给模型看；
        ② 解禁过的墓碑说法只挡解禁之前记下的内容（比 row 的 created_at 与解禁时刻）：解除话题只是「以后可以再记」，
           旧备份 / 重建索引把那时那条带回来时它仍然是删过一次的东西；
        ③ 墓碑点过名的 claim_id 始终排除——解除话题不会让已经删掉的那几条回来。
        记忆页与某一条的读取走 visible_claims 那一份（不带时间窗），这里只多挡「解禁时间窗」和「按编号点名的墓碑」。"""
        return (row.get("claim_id") or "") in _tombstoned_claims(self.db, [row.get("claim_id")]) or \
            fence_hit(self.db, row.get("text") or "", row.get("created_at"))

    def _window_only(self, lo: float | None, hi: float | None, top_k: int, *, trace: dict | None = None) -> list[dict]:
        """只有时间、没有内容词的查询（「上周」「昨天」）：把窗口里的条目按 salience × 时间衰减列出来。
        这条路上没有检索词，所以不走分数里的覆盖与档位权重；条目优先于观察条目（同分时）。"""
        if lo is None and hi is None:
            return []
        cond, args = [], []
        if lo is not None:
            cond.append("created_at >= ?")
            args.append(lo)
        if hi is not None:
            cond.append("created_at < ?")
            args.append(hi)
        where = " AND ".join(cond)
        now = clock.now_local(self.tz)
        half = pol("retrieval.diary_half_life_days", 30)
        claims = self.visible_claims(self.db.all(
            f"SELECT * FROM memory_claims WHERE status IN ({','.join('?' * len(INDEXED))}) AND {where}"
            " ORDER BY created_at DESC LIMIT ?", (*INDEXED, *args, max(16, top_k * 8))))
        items = self._item_rows(
            "SELECT item_id, text, created_at FROM memory_items WHERE consolidation_state NOT IN ('blocked_secret','dropped_judge')"
            f" AND {where} ORDER BY created_at DESC LIMIT ?", (*args, max(16, top_k * 8)))
        blocked, exclude = fence_rules(self.db)
        out = []
        for c in claims:
            if term_hit(c["text"], blocked, exclude):
                continue
            out.append({"ref": c["claim_id"], "kind": FTS_ROLE_CLAIM, "text": self.claim_line(c), "hits": 0, "cov": 0.0,
                        "tier": TIER_NAMES[0], "status": c["status"], "claim_kind": c["kind"],
                        "score": _salience_weight(c.get("salience")) * self._decay_at(c.get("created_at"), now, half)})
        seen = {h["ref"] for h in out}
        for it in items:
            if it["item_id"] in seen or term_hit(it["text"], blocked, exclude):
                continue
            out.append({"ref": it["item_id"], "kind": FTS_ROLE_ITEM, "text": display_brand(it["text"]), "hits": 0, "cov": 0.0,
                        "tier": TIER_NAMES[2],
                        "score": TIER_WEIGHTS[2] * self._decay_at(it.get("created_at"), now, half)})
        out.sort(key=lambda h: (h["score"], h["kind"] == FTS_ROLE_CLAIM), reverse=True)
        out = out[:top_k]
        if trace is not None:
            trace["window_only"] = True
            trace["final"] = [h["ref"] for h in out]
        return out

    @staticmethod
    def _scorable(r: dict, claims: dict, items: dict, tier: int) -> dict | None:
        """一条候选能不能算：源行还在、文字没变、角色认得。判定口径与修复前逐条 if 完全一致，只是抽出来给三处共用。"""
        kind = r["kind"]
        src: dict = {}
        if kind == FTS_ROLE_CLAIM:
            src = claims.get(r["ref"]) or {}
            if not src or src.get("status") not in INDEXED + OLD_STATUSES or src.get("text") != r["text"]:
                return None
            if (src.get("status") in OLD_STATUSES) != (tier == 3):
                return None
        elif kind == FTS_ROLE_ITEM:
            src = items.get(r["ref"]) or {}
            if not src or src.get("consolidation_state") in ("blocked_secret", "dropped_judge") or src.get("text") != r["text"]:
                return None
        elif kind not in CHUNK_KINDS:
            return None  # 老索引里的语义 kind 无法判断其来源，等待正常重建
        return {"ref": r["ref"], "kind": kind, "text": r["text"], "tier": tier, "src": src}

    def _scored_supplements(self, rows: list[dict], tier: int, low_terms: list[str], lo, hi, now, half) -> list[dict]:
        """补充档（观察条目 / 旧说法）也走同一个分：档位权重 × 覆盖 × salience × 衰减。按分排，不按命中词数排。"""
        rows = [r for r in rows if _in_window(r.get("created_at"), lo, hi)]
        if not rows:
            return []
        covs = self._coverage([{"probe": r["probe"] if "probe" in r else norm_text(r["text"])} for r in rows], low_terms)
        out = []
        for r, cv in zip(rows, covs):
            out.append({"ref": r["ref"], "kind": r["kind"], "text": r["text"], "hits": r["hits"], "cov": round(cv, 4),
                        "tier": TIER_NAMES[tier],
                        "score": (TIER_WEIGHTS[tier] * cv * _salience_weight(r.get("salience") if tier == 3 else None)
                                  * self._decay_at(r.get("created_at"), now, half))})
        return sorted(out, key=lambda x: x["score"], reverse=True)

    def _row_time(self, kind: str, ref: str, src: dict) -> float | None:
        """这条命中说的是什么时候的事：条目 / 观察看 created_at，日记分块看文件名里的日期，MEMORY.md / 人物页没有日期（None）。"""
        if kind in (FTS_ROLE_CLAIM, FTS_ROLE_ITEM):
            ts = src.get("created_at")
            return float(ts) if ts else None
        if kind != "diary":
            return None
        m = re.search(r"(\d{4}-\d{2}-\d{2})", ref)
        if not m:
            return None
        try:
            return datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=self.tz).timestamp()
        except ValueError:
            return None

    @staticmethod
    def _row_decay(c: dict, now: datetime, half: float) -> float:
        """这条命中该不该按时间变淡：并进常用页的条目（REMEMBERED = kept / demoted）是长期事实，不随时间衰减——
        「房租 5800、房东周敏」两年后还是这样，衰减它只会让新写进 MEMORY.md 的那一行反过来把它压下去。
        刚记下 / 待整理的条目（UNMERGED）、观察条目、日记都带时效，按 0.5^(天数/半衰期) 衰减。
        MEMORY.md / 人物页 / 群组页没有日期，衰减恒为 1。"""
        if Memory._no_decay(c):
            return 1.0
        return Memory._decay_at(c.get("time"), now, half)

    @staticmethod
    def _no_decay(c: dict) -> bool:
        return c["kind"] == FTS_ROLE_CLAIM and c["src"].get("status") in REMEMBERED

    @staticmethod
    def _decay_at(ts: float | None, now: datetime, half: float) -> float:
        """时间衰减：0.5^(天数 / 半衰期)，天数按整天向下取整（跨时区 / 跨半天不该有 0.98 这种抖动）；
        没有日期的（MEMORY.md、人物页）不衰减，half=0 关闭衰减。"""
        if not ts or not half:
            return 1.0
        days = math.floor(max(0.0, (now.timestamp() - ts) / 86400.0))
        return 0.5 ** (days / float(half))

    @staticmethod
    def _coverage(rows: list[dict], low_terms: list[str]) -> list[float]:
        """检索词覆盖 = 0.5 × 字符覆盖 + 0.5 × 检索词覆盖（池内 IDF 加权）。
        - 字符覆盖：查询里的汉字（去重）与英文 / 数字词，各在正文（+ topic）里出现了几个。中文没有分词器也能用，
          而且不吃滑窗残片的亏——「成都的行程」会切出 2 字与 3 字两套互相重叠的窗，按它们算命中词数会让
          「的行」这种残片和「成都」一样值钱，这正是修复前「命中词数」排序的病根。
        - 检索词覆盖：IDF 用候选池内的文档频率 log1p(N/(1+df))，奖励「查得准」——字符覆盖分不出轻重，
          它分得出：「那个酒店」的池里，正文真有「酒店」的比只散着「那」「个」的分高。
        两半各 0.5：实测 0.3–0.7 之间 P@5 稳在 0.45–0.48，取中间值（见 docs/design/recall-fix.md 的对照表）。
        池内统计不额外查库：候选就几百条，重排一次是微秒级。"""
        if not rows:
            return []
        probes = [r["probe"] for r in rows]
        chars, words = _term_units(low_terms)
        denom = len(chars) + len(words)
        n = len(probes)
        w = {t: math.log1p(n / (1 + sum(1 for p in probes if t in p))) for t in low_terms}
        tot = sum(w.values()) or 1.0
        out = []
        for p in probes:
            char_cov = (sum(1 for c in chars if c in p) + sum(1 for x in words if x in p)) / denom if denom else 0.0
            term_cov = sum(w[t] for t in low_terms if t in p) / tot
            out.append(CHAR_COVER_WEIGHT * char_cov + (1 - CHAR_COVER_WEIGHT) * term_cov)
        return out

    def _claims_by_id(self, ids: list[str]) -> dict[str, dict]:
        if not ids:
            return {}
        rows = self.db.all(f"SELECT * FROM memory_claims WHERE claim_id IN ({','.join('?' * len(ids))})", ids)
        return {r["claim_id"]: r for r in self.visible_claims(rows)}

    def _items_by_id(self, ids: list[str]) -> dict[str, dict]:
        if not ids:
            return {}
        rows = self._item_rows(f"SELECT item_id, text, consolidated, consolidation_state, created_at FROM memory_items"
                               f" WHERE item_id IN ({','.join('?' * len(ids))})"
                               " AND consolidation_state NOT IN ('blocked_secret','dropped_judge')", tuple(ids))
        return {r["item_id"]: r for r in rows}

    def _replaced_by(self, claim_ids: list[str]) -> dict[str, list[str]]:
        """这些旧说法各自被哪条接手：新条目的 supersedes_claim_id 指向旧的那条（与 memory.explain 的 replaced_by 同一口径）。"""
        claim_ids = [x for x in dict.fromkeys(claim_ids or ()) if x]
        if not claim_ids:
            return {}
        out: dict[str, list[str]] = {}
        rows = self.db.all("SELECT claim_id, supersedes_claim_id, status, text, source, quote FROM memory_claims WHERE supersedes_claim_id IN "
                           f"({','.join('?' * len(claim_ids))})", claim_ids)
        for r in self.visible_claims(rows):
            out.setdefault(r["supersedes_claim_id"], []).append(r["claim_id"])
        return out

    def _item_duplicate(self, r: dict, out: list[dict]) -> bool:
        """这条观察是不是和已经在结果里的某条（条目或其他观察）说的是同一件事：字符二元组余弦 ≥ retrieval.item_dup_similarity。
        整理过的观察在 claims 里有一份措辞更紧的对应条目，两边都出就是同一件事刷两遍（条目带日期与来源，优先留条目）。"""
        thr = pol("retrieval.item_dup_similarity", 0.85)
        vec = bigram_vec(r.get("text") or "")
        return any(x["kind"] in (FTS_ROLE_CLAIM, FTS_ROLE_ITEM)
                   and vec_similarity(vec, bigram_vec(x.get("text") or "")) >= thr for x in out)

    @staticmethod
    def _covered_chunks(scored: list[dict], terms: list[str]) -> set[str]:
        """同一件事不在结果里出现两次：MEMORY.md 分块里命中的行，每一行都有命中的条目对得上（pipeline.merged_overlap，和判「并没并进去」同一个口径），
        这个分块就不出——条目带日期、更细。分块里有条目对不上的命中行（他亲手写进文件的）照常出。"""
        chunks = [r for r in scored if r["kind"] == "file"]
        claims = [line_bigrams(r["text"]) for r in scored if r["kind"] == "claim"]
        if not chunks or not claims:
            return set()
        thr, low = pol("pipeline.merged_overlap", 0.3), [t.lower() for t in terms]
        out = set()
        for r in chunks:
            hit = [ln.strip().lstrip("-*+ ") for ln in r["text"].splitlines()
                   if not ln.lstrip().startswith(("#", "<!--")) and any(t in norm_text(ln) for t in low)]
            if hit and all(any(set_overlap(g, lb) >= thr for g in claims) for lb in map(line_bigrams, hit)):
                out.add(r["ref"])
        return out

    def search_many(self, queries: list[str], top_k: int = 8) -> list[dict]:
        """多个查询同档合并。聊天片段填空位，结果已满时最多保留 chat_reserve 条。"""
        if top_k <= 0:
            return []
        tiers = {name: -rank for rank, name in TIER_NAMES.items()}

        def rank(h: dict) -> tuple:
            return (tiers[h["tier"]], h["score"], h["kind"] == "claim")

        best: dict[str, dict] = {}
        for q in queries:
            for h in self.search(q, top_k=top_k):
                if h["ref"] not in best or rank(h) > rank(best[h["ref"]]):
                    best[h["ref"]] = h
        ordered = sorted(best.values(), key=rank, reverse=True)
        chat = []
        if pol("retrieval.chat_excerpts", True):
            chat = self.search_chat(queries, min(top_k, int(pol("retrieval.chat_top_k", 3))))
        reserve = min(len(chat), max(0, int(pol("retrieval.chat_reserve", 1))), max(0, top_k - 1))
        # 每次改写各自保留的补充档合并后仍共享一半名额。
        out = []
        extra = 0
        for h in ordered:
            if h["tier"] in ("old", "item"):
                if extra >= max(1, top_k // 2):
                    continue
                extra += 1
            out.append(h)
            if len(out) >= top_k - reserve:
                break
        blocked, exclude = fence_rules(self.db)
        return [h for h in out + chat[:top_k - len(out)] if not term_hit(h["text"], blocked, exclude)]

    def search_chat(self, queries: list[str], top_k: int) -> list[dict]:
        """主聊天和个人旁聊里匹配的消息片段（含已压缩，不含隐藏消息），ref = chat:<message_id>。不是全部消息。"""
        terms = list(dict.fromkeys(t for q in queries for t in query_terms(q)))
        if not terms or top_k <= 0:
            return []
        rows = self.db.all("SELECT m.message_id, m.role, m.content, m.created_at FROM messages m JOIN sessions s ON s.session_id=m.session_id"
                           " WHERE s.kind IN ('main','side') AND m.role IN ('user','assistant') AND m.content!=''"
                           f" AND {jsonx.sql_meta_num('m.meta', '$.hidden')}=0"
                           f" AND {untagged_sql()}"
                           " ORDER BY m.created_at DESC LIMIT ?", (pol("retrieval.chat_scan", 2000),))
        scored = []
        for r in rows:
            low = r["content"].lower()
            hits = sum(1 for t in terms if t.lower() in low)
            if hits:
                scored.append((hits, r["created_at"], r))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        out = []
        blocked, exclude = fence_rules(self.db)
        for h, _, r in scored:
            if term_hit(r["content"], blocked, exclude):
                continue
            when = datetime.fromtimestamp(r["created_at"], self.tz).strftime("%Y-%m-%d %H:%M")
            out.append({"ref": f"chat:{r['message_id']}", "kind": "chat", "text": f"[{when} {r['role']}] {display_brand(r['content'])}", "hits": h})
            if len(out) >= top_k:
                break
        return out

    def chat_context(self, message_id: str) -> str | None:
        """chat:<id> 的前后各 2 条（同一会话）。"""
        m = self.db.one("SELECT m.session_id, m.created_at FROM messages m JOIN sessions s ON s.session_id=m.session_id"
                        " WHERE m.message_id=? AND s.kind IN ('main','side') AND m.role IN ('user','assistant') AND m.content!=''"
                        f" AND {jsonx.sql_meta_num('m.meta', '$.hidden')}=0"
                        f" AND {untagged_sql()}", (message_id,))
        if not m:
            return None
        q = ("SELECT message_id, role, content, created_at FROM messages WHERE session_id=? AND role IN ('user','assistant') AND content!=''"
             f" AND {jsonx.sql_meta_num('meta', '$.hidden')}=0 AND created_at{{op}}? ORDER BY created_at {{order}} LIMIT ?")
        before = self.db.all(q.format(op="<", order="DESC"), (m["session_id"], m["created_at"], 2))
        after = self.db.all(q.format(op=">=", order="ASC"), (m["session_id"], m["created_at"], 3))
        rows = list(reversed(before)) + after
        tz = self.tz
        return "\n".join(f"[{datetime.fromtimestamp(r['created_at'], tz).strftime('%Y-%m-%d %H:%M')} {r['role']}] {r['content'][:1500]}" for r in rows)

    def read(self, ref: str) -> dict | None:
        """按引用读取可见原文。条目始终回查源表，禁止从过期索引复活已删除内容。"""
        ref = ref.strip()
        blocked, exclude = fence_rules(self.db)
        if ref.startswith("chat:"):
            text = self.chat_context(ref[5:])
            return None if term_hit(text or "", blocked, exclude) else _plain_read("chat", text)
        indexed = self.db.one("SELECT kind, text FROM memory_fts WHERE ref=?", (ref,))
        if indexed and indexed["kind"] in CHUNK_KINDS:
            if term_hit(indexed["text"], blocked, exclude):
                return None
            return _plain_read("chunk", indexed["text"], path=ref.rsplit("#", 1)[0])
        line_ref = LINE_REF.match(ref)
        path = line_ref["path"] if line_ref else ref
        if path.endswith(".md"):
            try:
                text = self.ws.read(path)
            except ValueError:
                return None
            if not text:
                return None
            if blocked:
                # 保留行号与分页边界，命中已遗忘内容的行不返回正文。
                text = "".join(("\n" if line.endswith("\n") else "") if term_hit(line, blocked, exclude) else line
                               for line in text.splitlines(keepends=True))
                if not text.strip():
                    return None
            first_line = int(line_ref["first"]) if line_ref else None
            last_line = int(line_ref["last"] or line_ref["first"]) if line_ref else None
            return {"kind": "file", "text": display_brand(text), "path": path, "first_line": first_line, "last_line": last_line}
        claim = self.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (ref,))
        if claim:
            if not self.visible_claims([claim]):
                return None
            if indexed and indexed["kind"] == FTS_ROLE_CLAIM:
                return _plain_read("claim", self.claim_line(claim))
            text = f"{claim['text']}（出处 {claim['source']}：{claim['quote']}）"
            if claim["status"] in OLD_STATUSES:
                if self.lang() == "en":
                    text += " (superseded, no longer current)" if claim["status"] == "superseded" else " (expired, no longer current)"
                else:
                    reason = "已被更新的说法取代" if claim["status"] == "superseded" else "已过期"
                    text += f"（旧说法：{reason}，不是现状）"
            return _plain_read("claim", text)
        item = self._items_by_id([ref]).get(ref)
        if not item or term_hit(item["text"], blocked, exclude):
            return None
        return _plain_read("item", item["text"])

    def get(self, ref: str) -> str | None:
        """出处对应的原文；行区间给带行号、前后各多两行的片段。"""
        found = self.read(ref)
        if not found:
            return None
        if found["first_line"] is None:
            return found["text"]
        lines = found["text"].splitlines()
        first_line, last_line = found["first_line"], found["last_line"]
        if not lines or first_line < 1 or first_line > len(lines):
            return None
        low, high = max(1, first_line - 2), min(len(lines), last_line + 2)
        return "\n".join(f"{number}| {lines[number - 1]}" for number in range(low, high + 1))

    # ---------- claims：笔记、去重、到期 ----------
    def open_claims(self, statuses: tuple = OPEN, target: str | None = None) -> list[dict]:
        """还没并进文件的 claim，retry 排最前（下轮优先），其余按时间。"""
        q = f"SELECT * FROM memory_claims WHERE status IN ({','.join('?' * len(statuses))})" + (" AND target=?" if target else "")
        rows = self.db.all(q + " ORDER BY (status='retry') DESC, created_at", (*statuses, *([target] if target else [])))
        return rows

    def claim_line(self, c: dict) -> str:
        """检索 / 预取里一条 claim 的样子：来源标签 + 正文 + 到期日 + 记下日期（之后又被提到、又被材料印证过的带上最近那天）+ 来源分级 + 没整理完的标记 + 还只是推断的标记。
        索引里只放正文，这一行在出结果时现拼；来源分级来自 provenance（mem/memory_provenance，CORE-ARCH-3：他亲口说 / 手机读到 / 他人临时未证实），
        日期和「推断」是给模型掂量新旧、把握用的事实。带来源分级时不再加旧的依据标签（一行只给一个来源）。"""
        zh = self.lang() != "en"
        fmt = lambda ts: datetime.fromtimestamp(ts, self.tz).strftime("%Y-%m-%d")  # noqa: E731
        seen = None if infer.is_intent(c.get("origin")) else c.get("observed_at")  # 材料来的：日期用材料上那件事的日期，不用读到它的那天
        day, st = fmt(seen or c.get("first_seen") or c["created_at"]), c.get("status")
        prov_tag = provenance.tag(c, provenance.day_of(c, self.tz), "zh" if zh else "en")
        tag = "" if prov_tag else _basis_tag(c)
        bits = [x for x in (f"[{tag}]" if tag else "", display_brand(c["text"])) if x]
        if c.get("valid_until"):
            bits.append(("（到 {}）" if zh else "(until {})").format(fmt(c["valid_until"])))
        if st in UNMERGED:
            bits.append(("（{} 刚记下）" if zh else "(noted {})").format(day) if st != "stuck" else ("（待整理）" if zh else "(awaiting upkeep)"))
        elif st in REMEMBERED:
            last = fmt(c["reinforced_at"]) if c.get("reinforced_at") else day
            if not infer.is_intent(c.get("origin")):  # 材料来的：「最近一次」是最近一份印证它的材料上的日期；reinforced_at 是整理那天，回填的旧材料会把两年前的事写成「最近一次昨天」
                ev = self.db.one("SELECT MAX(observed_at) AS t FROM memory_evidence WHERE claim_id=? AND stance='support'", (c.get("claim_id"),))
                last = fmt(max(ev["t"] or 0, seen or 0)) if (ev and ev["t"]) or seen else day
            bits.append(("（{} 记下，最近一次 {}）" if zh else "(noted {}, last seen {})").format(day, last) if last > day
                        else ("（{} 记下）" if zh else "(noted {})").format(day))
        elif st in OLD_STATUSES:  # 旧说法（检索面的第 4 档）：日期照给，状态标出来——模型据此改口，不把旧的当现状
            bits.append((("（{} 记下，已被更新的说法取代）" if st == "superseded" else "（{} 记下，已过期）") if zh else
                         ("(noted {}, superseded by a newer note)" if st == "superseded" else "(noted {}, expired)")).format(day))
        if prov_tag:  # 放在日期之后、推断之前：行尾的「（推断）」仍是最后一段（测试与提示词都按它认）
            bits.append(prov_tag)
        if c.get("hypothesis") and not c.get("explicit"):
            bits.append("（推断）" if zh else "(inferred)")
        return "".join(bits) if zh else " ".join(bits)

    # ---------- 注入留痕：这段记忆凭什么进过那次 prompt ----------
    def log_recall(self, rows: list[dict], *, session_id: str = "", turn_ref: str | None = None, query: str = "") -> None:
        """这一轮真进 prompt 的几条记忆记一笔（at / session_id / turn_ref / query / ref / claim_id / score / rank / injected），一行批量 INSERT，不存记忆正文。
        score 是检索分（相关命中）；rank 是这一轮注入块里的行序。四类固定槽位直给、没经过检索的，score 记 1.0 ——
        「这条到底有没有按 query 检索过」看 rank 和 query 一起读，别把 1.0 当相关度。
        行里没有的 session_id / turn_ref / query 用参数补（两种调用都收）；表可能还没建（老库、老 db.py 的 DDL 没有这条）：先问一句，
        没有就跳过，不抛异常——留痕不该挡住本轮对话。"""
        if not rows or not self.db.one("SELECT 1 AS x FROM sqlite_master WHERE type='table' AND name='memory_recall_log'"):
            return
        t = now()
        try:
            with self.db.write() as c:  # id 是主键（store/db.py 的 DDL）：自己发号，不留 NULL
                c.executemany("INSERT INTO memory_recall_log(id, at, session_id, turn_ref, query, ref, claim_id, score, rank, injected) VALUES(?,?,?,?,?,?,?,?,?,?)",
                              [(new_id("mrl"), r.get("at") or t, r.get("session_id") or session_id, r.get("turn_ref") or turn_ref or "",
                                r.get("query") or query, r.get("ref") or r.get("claim_id") or "", r.get("claim_id"),
                                1.0 if r.get("score") is None else r.get("score"), r.get("rank"), 1) for r in rows])
        except sqlite3.Error:  # best-effort: 注入留痕落不下也不挡这一轮对话——老库的 DDL 没有 rank 列（还没补列）、库还没就绪都只记一行警告，留痕是旁路
            log.warning("注入留痕没写进库（老库缺列？）", exc_info=True)

    def parse_until(self, v) -> float | None:
        if v in (None, ""):
            return None
        if isinstance(v, (int, float)):
            return float(v)
        try:
            d = datetime.strptime(str(v).strip()[:10], "%Y-%m-%d")
        except ValueError:
            return None
        return d.replace(hour=23, minute=59, tzinfo=self.tz).timestamp()

    async def _embed(self, texts: list[str]) -> list[list[float]] | None:
        """dedup.embed_model 配了才走 OpenAI 那一套 /embeddings；没配或失败返回 None，退回字符相似度。
        走模型门（kind=memory.embed）：占那个后端的名额、按档排队、后台档让用户当面的话——以前直接 post，不进门、门里看不见这些请求。
        kind 配置：model 非空 = 用它（空 = policies/memory.toml 的 dedup.embed_model）；params.timeout_s 非空 = 每次请求最多等多久（空 = 共享连接池的读超时）；
        retry.max 非空 = 整轮来源都没成时再试几次（空 = 不重试，同以前）。"""
        from ..model import kind_call
        from ..model.llm import LLMError
        from ..model.llm_kinds import kind_cfg

        cfg = kind_cfg(self.app, "memory.embed")
        model = cfg.model or pol("dedup.embed_model", "")
        if not model or not texts:
            return None
        llm = self.app.llm

        async def sweep() -> list[list[float]]:
            for prov in self.cfg.providers_for(model):
                async def post(prov=prov):
                    return await llm.embeddings(prov, model, texts)

                # 过门：role 取登记的（memory_writer，后台档）；调用在用户回合里（记忆工具）时 turn_context.PRIORITY 已设，档位跟着回合
                r = await kind_call.with_timeout(cfg, llm.gate.run(prov, post, role=cfg.role or "memory_writer", preemptible=lambda: False))
                if r.status_code < 300:
                    return [d["embedding"] for d in r.json()["data"]]
            raise LLMError("embedding 没有来源成功")

        try:
            return await kind_call.attempts(cfg, sweep, timed=False)  # 超时已经包在每次请求上
        except Exception:  # noqa: BLE001  embedding 不可用不挡整理
            return None

    def _nearest_scan(self, text: str, kinds: tuple | None, top_n: int) -> tuple[list[dict], list[float], list[int]] | None:
        """nearest 的同步部分：全表查有效 claim + 逐条字面相似度（大表上这两步最重，必须放在工作线程）。"""
        rows = [r for r in self.db.all(f"SELECT * FROM memory_claims WHERE status IN ({','.join('?' * len(ACTIVE))}) ORDER BY COALESCE(reinforced_at, created_at) DESC",
                                       (*ACTIVE,))
                if r["text"] and (not kinds or r["kind"] in kinds)]
        if not rows:
            return None
        bare = _bare(text)
        sims = [text_similarity(bare, _bare(r["text"])) for r in rows]
        top = sorted(range(len(rows)), key=lambda k: sims[k], reverse=True)[:top_n]
        return rows, sims, top

    async def nearest(self, text: str, target: str | None = None, kinds: tuple | None = None) -> tuple[dict | None, float]:
        """有效 claim 里和 text 最像的一条与相似度（design §3.2：≥ dedup.similarity 视为同一条）。
        两条修好（C3-05）：①**跨 target**：同一件事写进 MEMORY.md 与 USER.md 不该各记一份，target 不再参与过滤（只为调用方签名保留）；
        ②**不再硬截断**：原来 LIMIT dedup.scan(300) 只跟最近 300 条比，第 301 条以前的同一条记忆看不见——现在对全部有效记忆求最大值：
        先用字面三字组（O(n)，几万条也是毫秒级；嵌入要整批一次，几万条会打爆模型），再把字面前 dedup.embed_top 条用嵌入精算一遍取较大者。"""
        top_n = max(1, int(pol("dedup.embed_top", 64)))
        scanned = await write_off_loop(self._nearest_scan, text, kinds, top_n)
        if scanned is None:
            return None, 0.0
        rows, sims, top = scanned
        vecs = await self._embed([text] + [rows[k]["text"] for k in top])
        if vecs:  # 嵌入只精算字面前的那几条（其余仍按字面算过分，全部有效记忆都参与了比较）
            for j, k in enumerate(top):
                sims[k] = max(sims[k], cosine(vecs[0], vecs[j + 1]))
        i = max(range(len(rows)), key=lambda k: sims[k])
        return rows[i], sims[i]

    @staticmethod
    def said(c: dict) -> bool:
        """他自己说的（聊天里说的、明说要记的、在记忆页确认或改过的），不是从材料里看出来的。"""
        return bool(infer.is_intent(c.get("origin")) or c.get("explicit"))

    @classmethod
    def single_source(cls, c: dict) -> bool:
        """只从一份材料看出来、还没被印证的：记住（进条目库、查得到），但先不进常用页。
        另一份材料印证了、他在聊天里说到、或他在记忆页确认，才排进归并（_resurface / 记忆页确认生成的新条）。"""
        return bool(c.get("hypothesis")) and not cls.said(c)

    def _hold_single_source(self) -> int:
        """升级前已经排着队等并入的、只有一份材料的条目：不再交给写手，留在条目库里。可重入。
        老版本留下的「待整理」（stuck）不在这里动。"""
        rows = [c for c in self.db.all("SELECT claim_id, origin, explicit, hypothesis FROM memory_claims WHERE status IN ('queued','retry') AND hypothesis=1")
                if self.single_source(c)]
        if rows:
            from .memory_source import transition_many

            with self.db.write() as cx:  # 状态走迁移机（queued/retry → demoted）
                transition_many(self.db, [c["claim_id"] for c in rows], "demoted", c=cx, frm=("queued", "retry"), via="hold_single_source", last_error=None)
        return len(rows)

    def _resurface(self, cx, claim_id: str) -> None:
        """一条不在常用页的，他在聊天里又说起、或被另一份材料印证了：重新排进归并，放不放进常用页由整理那一步定。别的状态不动。"""
        from .memory_source import transition

        transition(self.db, claim_id, "queued", c=cx, frm=("demoted",), via="resurface", retries=0, last_error=None)

    def reinforce(self, claim_id: str, cx=None, *, topic: str | None = None) -> None:
        """同一件事又被提到：刷新 reinforced_at，salience 最多到 3；给了 topic 就一并规范后落库。"""
        topic = provenance.normalize_claim_fields(None, topic)[1]
        if topic is not None:
            sql = "UPDATE memory_claims SET reinforced_at=?, salience=MIN(3, salience+1), topic=? WHERE claim_id=?"
            args = (now(), topic, claim_id)
        else:
            sql = "UPDATE memory_claims SET reinforced_at=?, salience=MIN(3, salience+1) WHERE claim_id=?"
            args = (now(), claim_id)
        if cx is not None:
            cx.execute(sql, args)
        else:
            with self.db.write() as c:
                c.execute(sql, args)

    async def note(self, text: str, kind: str = "fact", quote: str = "", valid_until=None, explicit: bool = False, target: str = "memory",
                   owed_by: str | None = None, sensitivity: str = "normal", source_message_id: str | None = None, supersedes: str | None = None,
                   basis: str | None = None, evidence: list[dict] | None = None, turn_ref: str | None = None,
                   about: str | None = None, topic: str | None = None) -> dict:
        """主聊天记一笔（pam.memory_note，design §3.2）：同步写 claims 表，立刻进检索；MEMORY.md / USER.md 由整理管线并入。
        explicit（用户明说“记住”）：accepted、confidence=1，整理时不再核查；否则 pending，整理时和新抽的一起核查。
        明说「记住」撞上的那条旧条如果还不是他亲口说的（材料推断 / 只在条目库的 demoted），写一条新的取代它
        （与记忆页「对，是这样」同一条路）——只强化旧条的话他明明说了记住，这条照旧进不了长期记忆。
        「同一件事又被提到」只吞措辞不同、数字一致的重述：数字变了（08:00 → 09:00、¥64 → ¥322）就是另一件事，
        按新条写、不并进旧条（否则新数字丢掉，回读还是旧的）。
        basis / evidence / turn_ref：依据（memory_source.judge_note 判，工具入口传进来；直接调用的内部写入不带）。
        about / topic：和抽取整理同一套规范化（memory_provenance.normalize_claim_fields）；about 参与来源分级，topic 落库并进检索。
        返回一律走 note_result：记没记住只看 stored；skipped 是明确没记（不是失败），rejected 是判定不成立（算失败）。"""

        text, quote = strip_markers(text or ""), (quote or "").strip()
        zh = self.lang() != "en"
        try:
            about, topic = provenance.normalize_claim_fields(about, topic, strict_about=True)
        except ValueError:
            return note_result(REJECTED, "bad_about", reason="about 不认识" if zh else "unknown about",
                               error=f"about 只能是 {' / '.join(provenance.ABOUT_VALUES)}")
        if not text:
            return note_result(REJECTED, "empty_text", reason="空文本，没有可记的事" if zh else "Nothing to record: the text is empty",
                                error="text 为空" if zh else "text is empty")
        if why := diskspace.blocked(self.app, "record"):  # 只读一档：聊天照常，不记新东西
            return note_result(SKIPPED, "disk_low", reason=why, hint=_not_stored_hint(zh))
        if kind not in NOTE_KINDS:  # 工具 enum 里的九类；state_change 只是旧数据，note 不再收（和 enum、NOTE_KINDS 同一份口径）
            return note_result(REJECTED, "bad_kind", reason="kind 不认识" if zh else "unknown kind",
                                error=f"kind 只能是 {' / '.join(NOTE_KINDS)}")
        if pol("pipeline.secret_guard", True) and secret_sweep((f"{text} {quote}",), surface="memory.note", dry_run=False)["hit"]:
            return note_result(REJECTED, "secret", reason="像密码、验证码、密钥或卡号" if zh else "looks like a password, code, key or card number",
                                error="像是密码、验证码、密钥或卡号：这类不记" if zh else "Looks like a password, verification code, key or card number: not recorded")
        source_message = self.db.one(
            f"SELECT m.content, {untagged_sql()} AS untagged FROM messages m LEFT JOIN sessions s ON s.session_id=m.session_id"
            " WHERE m.message_id=?", (source_message_id,)) if source_message_id else None
        if source_message and not source_message["untagged"]:  # 冒烟 / 探针 / 调试会话整轮都不进记忆（sessions.context.origin_kind）
            return note_result(SKIPPED, "test_session", reason="测试 / 冒烟对话：不进长期记忆" if zh else "Test / smoke conversation: not kept in long-term memory",
                                hint=_not_stored_hint(zh))
        if looks_test(text, quote, source_message["content"] if source_message else ""):
            return note_result(SKIPPED, "test_content", reason="测试 / 冒烟内容：不进长期记忆" if zh else "Test / smoke content: not kept in long-term memory",
                                hint=_not_stored_hint(zh))
        target = target if target in TARGETS and kind not in MEMORY_ONLY_KINDS else "memory"
        if kind == "commitment" and owed_by not in ("familiar", "user"):
            owed_by = "user"
        until = self.parse_until(valid_until)  # 到期日是写的那一步给的；没给就不过期，程序不替它定天数
        same, sim = await self.nearest(text, target)
        thr = pol("dedup.similarity", 0.88)
        unstuck = None
        if same and sim >= thr and kind != "correction" and same.get("status") == "stuck":
            # M-07：他又说起这件事了。先把「待整理」解回待并入再往下走——以前只刷 reinforced_at，
            # 这条永远停在 stuck（记忆页一直显示“待整理”，也不会再被并进文件）。下面不管走强化还是取代，都不会再卡住。
            with self.db.write() as cx:
                self.unstick(same["claim_id"], "said_again", cx)
            unstuck = same["claim_id"]
            same = {**same, "status": "pending"}
        if same and sim >= thr and kind != "correction" and not supersedes and explicit \
                and not (infer.is_intent(same.get("origin")) and same.get("explicit")):
            # 明说「记住」撞上一条还不是他亲口说的旧条（材料看出来的推断、写手没写进常用页留在条目库的 demoted）：
            # 只强化的话 explicit 还是 0、短到期日照旧压着——他说了记住，这条照样进不了长期记忆，几天后过期，下次问就「没记」。
            # 按记忆页「对，是这样」（memory_files.claims_confirm）同一条路走：写一条新的取代它，标他亲口说。
            supersedes = same["claim_id"]
        elif same and sim >= thr and kind != "correction" and not supersedes and explicit and _bare(text) != _bare(same["text"]):
            supersedes = same["claim_id"]  # 明说“记住”的新说法：取代旧条，不只强化（“记住改成 Y”向量上和 X 很像，强化会吞掉 Y）
        elif same and sim >= thr and not infer.is_intent(same.get("origin")) and not supersedes:
            supersedes = same["claim_id"]  # 材料推测被他在聊天里说实了：新条取代推测（C0 §4.3 升级只能来自用户表述）
        if same and sim >= thr and kind != "correction" and not supersedes and _same_numbers(text, same["text"]):
            with self.db.write() as cx:
                self.reinforce(same["claim_id"], cx, topic=topic)
                self._resurface(cx, same["claim_id"])
                if explicit and same["status"] == "pending":
                    # 迁移机 + 前态 CAS：await nearest() 期间他在记忆页撤回 / 忘掉的，这里改不回来（C3-03：原来没有前置条件）
                    memory_source.transition(self.db, same["claim_id"], "accepted", c=cx, frm=("pending",), via="note.reinforce",
                                             confidence=1, explicit=1)
            await self._index_notes(same["claim_id"])
            return note_result(STORED, "reinforced", claim_id=same["claim_id"], claim_status="reinforced")
        # 纠正：模型从检索 / 预取结果里拿到旧条的 id 就直接取代它（“杭州那趟取消了”和“下周三飞杭州”字面不像）；没给或给错再按相似度找
        named, ref_warn = _resolve_claim_ref(self.db, supersedes)
        sup = named or (same["claim_id"] if kind == "correction" and same and sim >= pol("dedup.correction_similarity", 0.5) else None)
        cid, t = new_id("clm"), now()
        status = "accepted" if explicit else "pending"
        # 来源分级（CORE-ARCH-3）：明说记住的是他亲口说；只有模型自己的说法 / 别人的情况是临时线索——落成 demoted + 短到期日，
        # 不并进 MEMORY.md / USER.md（写侧不做内容拦截，入口 memory.note 也照常返回 stored）
        origin_kind = "user_said" if explicit else "chat"
        claim_prov = provenance.classify(basis=basis, origin=origin_kind, explicit=explicit, hypothesis=0, about=about)
        status, until = provenance.settle(claim_prov, status, until, now_ts=t)
        with self.db.write() as cx:
            written = memory_source.add_claim(self.db, {
                "claim_id": cid, "kind": kind, "text": text,
                "source": f"{source_message_id or 'chat'} {datetime.fromtimestamp(t, self.tz).strftime('%m-%d %H:%M')}", "quote": quote,
                "status": status, "created_at": t, "target": target, "source_message_id": source_message_id, "owed_by": owed_by,
                "valid_until": until, "confidence": 1.0 if explicit else pol("note.confidence", 0.8),
                "sensitivity": sensitivity_of(f"{text} {quote}", sensitivity), "first_seen": t, "reinforced_at": t,
                "explicit": 1 if explicit else 0, "supersedes_claim_id": sup, "basis": basis, "evidence": dumps(evidence) if evidence else None,
                "turn_ref": turn_ref, "origin": origin_kind, "source_ref": source_message_id, "observed_at": t, "provenance": claim_prov,
                "about": about, "topic": topic}, cx)
            if written and sup:
                memory_source.transition(self.db, sup, "superseded", c=cx, via="note.supersede")
        if not written:  # 用户忘掉过的说法：不记
            return note_result(REJECTED, "forgotten_topic", reason="他说过这件事不用再记" if zh else "He asked not to keep this",
                                hint="这条没记：照实说没记，不要说我记住了" if zh else "Not stored: say so plainly, do not say it is remembered")
        await self._index_notes(cid, sup, unstuck)
        self.bus.emit(MEMORY_UPDATED, {"noted": cid, "status": status})
        return note_result(STORED, "written", claim_id=cid, claim_status=status, warnings=[ref_warn] if ref_warn else None)

    def boundaries(self) -> list[str]:
        """全部边界：MEMORY.md「边界」一节 + 还没并进文件的 boundary claim（design §3.3：每轮必注入）。"""
        name = section_names(self.lang())[4]
        lines = [ln.strip() for ln in section_body(self.ws.read("MEMORY.md"), name)]
        lines += [f"- {display_brand(c['text'])}" for c in self.open_claims(UNMERGED) if c["kind"] == "boundary"]
        return list(dict.fromkeys(lines))

    def upcoming(self, days: int | None = None, query: str = "") -> list[dict]:
        """7 天内的 event / commitment（到期日在今后 days 天内，或 days 天内记下的）；敏感的不主动给。
        query 给了、auto_hits.recall_by_query 也开着：本轮原话在索引里命中的那几条按相关度排在前面，
        其余照旧按 COALESCE(valid_until, created_at)。一条都没命中、query 空或灰关 = 纯时间序，和改之前逐字节一样。
        相关度要能看见比 upcoming_max 更宽的窗口（那条安排可能排在第 6 条之后才被命中），所以先按时间取一池再排、最后才截。"""
        days = pol("prefetch.upcoming_days", 7) if days is None else days
        t = now()
        n = int(pol("prefetch.upcoming_max", 5))
        sql = (f"SELECT * FROM memory_claims WHERE status IN ({','.join('?' * len(ACTIVE))}) AND kind IN ('event','commitment')"
               " AND sensitivity!='sensitive' AND (valid_until IS NULL OR valid_until>=?) AND (valid_until<=? OR created_at>=?)"
               " ORDER BY COALESCE(valid_until, created_at) LIMIT ?")
        args = (*ACTIVE, t, t + days * 86400, t - days * 86400)
        if not (query or "").strip() or not pol("auto_hits.recall_by_query", True):
            return self.db.all(sql, (*args, n))
        pool = self.db.all(sql, (*args, max(n * 8, 40)))
        rank = {h["claim_id"]: h["rank"] for h in self.query_hits(query, top_k=max(n * 4, 20))}
        if not rank:  # 这条 query 在索引里什么都命中：退回时间序（原行为）
            return pool[:n]
        pool.sort(key=lambda c: rank.get(c["claim_id"], len(rank) + 1))  # 稳定排序：命中的按名次在前，没命中的保持时间序
        return pool[:n]

    def query_hits(self, query: str, top_k: int = 3) -> list[dict]:
        """本轮原话在记忆索引里的相关命中（claim 档，名字已经排好）：memory_hits 的「和这轮说的有关」与 upcoming 的相关度优先共用这一处。
        打分不另写一套：整条走 search（档位、覆盖、topic、时效、遗忘围栏都在里面），只留 claim 档、按它的名次取前 top_k 条。
        返回 [{claim_id, score, rank, text}]，text 是 claim_line 拼好的那一行（来源分级、日期都在）；旧说法（被取代 / 过期）不算「有关」。
        检索出错只当作没有命中：预取和留痕都不该被一次检索失败挡住。"""
        q = (query or "").strip()
        if not q or top_k <= 0:
            return []
        hits: list[dict] = []
        with best_effort("按本轮原话检索出错时这一轮不带相关项：预取照时间序走、留痕少 rank 一列，都不挡本轮注入", log):
            hits = self.search(q, top_k=max(top_k * 3, 12))
        out: list[dict] = []
        seen: set[str] = set()
        for h in hits:
            if h.get("kind") != FTS_ROLE_CLAIM or h.get("tier") == "old" or h["ref"] in seen:
                continue
            seen.add(h["ref"])
            out.append({"claim_id": h["ref"], "score": h.get("score"), "rank": len(out) + 1, "text": h.get("text", "")})
            if len(out) >= top_k:
                break
        return out

    def pending_review(self) -> list[dict]:
        """“待整理”：retry_max 次重试用完还没并进文件的 claim（记忆页可见，用户可改、可删）。
        last_error 是它进来时的失败原因；他改过 / 重说过 / 放久了被解回待并入的，值会变成 unstuck:<原因>（这条就不再出现在这里）。"""
        return self.db.all("SELECT claim_id, kind, text, quote, retries, last_error, created_at FROM memory_claims WHERE status='stuck' ORDER BY created_at")

    # ---------- 写 ----------
    def append(self, text: str, source: str = "agent") -> str:
        """记一条待整理条目（CLI / 迁移入口）：入库并追加到当天日记，下次整理时并入 MEMORY.md。疑似密码、证件号、卡号不记，返回空串。"""
        text = text.strip()
        if not text or diskspace.blocked(self.app, "record") or (pol("pipeline.secret_guard", True) and secret_sweep((text,), surface="memory.append", dry_run=False)["hit"]):  # M-CUS-7：日记是用户可见文件，写之前同样拦；拦下返回空串
            return ""

        item_id = new_id("mem")
        if not memory_source.put_item(self.db, {"item_id": item_id, "text": text, "source": source, "created_at": now()}):
            return ""  # 用户忘掉过的说法：不记
        self.append_diary([f"- {text}"], self.header("noted"))  # 来源只留在 memory_items.source：日记是用户可见文件，不写内部标签
        return item_id

    def safe_diary_lines(self, lines: list[str]) -> list[str]:
        """日记是用户直接读的文件：命中的行在这里挡掉（M-08 登记表里的 memory.consolidate.diary）。
        整理 / flush / 到期移出都从这一处写日记，所以挡在这里就都挡到了；挡下的行只记一条日志，原文不进日志。"""
        kept = []
        for ln in lines:
            if secret_sweep((ln,), surface="memory.consolidate.diary", dry_run=False)["hit"]:
                log.warning("记忆日记：有一行命中密钥兜底，不写进去（原文不记进日志）")
                continue
            kept.append(ln)
        return kept

    def diary_intent(self, lines: list[str], header: str) -> tuple[str, mc.FileIntent]:
        """当天日记追加一节的文件意图：后像在短提交段里针对最新内容算（两笔同时追加不会互相盖掉）。
        行先过一遍 safe_diary_lines（写日记的每条路都从这里出去）。"""
        lines = self.safe_diary_lines(lines)
        rel, day, stamp = f"memory/{self.today()}.md", self.today(), datetime.now(self.tz).strftime("%H:%M")
        body = "\n".join(lines)

        def add(cur: str) -> str:
            return (cur or f"# {day}\n").rstrip() + f"\n\n## {stamp} {header}\n{body}\n"

        return rel, mc.FileIntent(rel, transform=add)

    def append_diary(self, lines: list[str], header: str, *, reindex: bool = True) -> str:
        """追加当天日记的一节：改本身在短提交段里做（不再先在锁外读、再由调用方整份写），
        这一版在段内按落下的字节交出去（同一天连着追加几节，每节各是一版），重建索引在段外。
        整节都被密钥兜底挡下时不写空节（行由 diary_intent 里的 safe_diary_lines 挡）。
        reindex=False 给 async 调用方（flush）用：写完后由调用方 await areindex()，不在事件循环线程里同步重建。"""
        if not self.safe_diary_lines(lines):
            return f"memory/{self.today()}.md"
        rel, intent = self.diary_intent(lines, header)
        res = mc.commit(self.app, mc.Change(why=f"diary {header}", files=[intent], msg=f"memory: diary {header}"))
        if res.ok and res.outcome == "applied":
            mc.record(self.app, res, f"memory: diary {header}")
            if reindex:
                self.reindex()
        return rel

    # ---------- 压缩前 flush（逆向 C4） ----------
    async def flush(self, transcript: str) -> int:
        """压缩前把要点追加进当天日记（M-FL-1～5）：给 flush 看当天已记的、代码再去一次重、禁存兜底；失败不挡压缩。"""
        cp = design.policy("context")
        if not cp.get("flush.enabled", True):
            return 0
        from ..model.context_budget import budget_for
        from ..model.segments import run_segments, split_by_budget
        from ..model.tokens import estimate_text_budget

        wf = Workflow(self.app, "memory_flush", trigger="compaction")
        today_rel = f"memory/{self.today()}.md"
        today_txt = self.ws.read(today_rel) if cp.get("flush.include_today_diary", True) else ""
        # MEMORY.md 和当天日记全文给模型；对话按行装箱，放不下 flush 模型 input_max 时分段各跑一次（用户 11-25 定：不截断）
        memory_md = self.ws.read("MEMORY.md")
        today_diary = today_txt.strip() or "（无）"
        writer_rules = infer.writer_rules(self.app)

        def render_task(transcript_part: str) -> str:
            return prompts.render("steps/memory_flush", **writer_rules, day=self.today(), memory=memory_md,
                                  today_diary=today_diary, transcript=transcript_part)

        model = self.cfg.model_for("flush")
        llm = getattr(self.app, "llm", None)
        learned_lookup = getattr(llm, "learned_ctx", None)
        learned = learned_lookup(model) if callable(learned_lookup) else None
        input_max = budget_for(self.cfg, model, learned).input_max
        transcript_budget = input_max - estimate_text_budget(render_task(""))
        if transcript_budget <= 0:
            log.warning("flush：MEMORY.md + 当天日记 + 提示词已超过 input_max %d token，对话不再分段", input_max)
        segments = split_by_budget(transcript.splitlines(keepends=True), transcript_budget) or [[transcript]]
        schema = obj({"entries": {"type": "array", "items": obj({"kind": {"type": "string", "enum": CLAIM_KINDS}, "text": S, "supersedes": S}, ["kind", "text"])}})

        async def flush_segment(segment_lines: list[str], segment_index: int) -> list[dict]:
            out = await wf.model("flush", role="flush", llm_kind="memory.flush", allow_no_change=True, schema=schema,
                                 task=render_task("".join(segment_lines)))
            if out.get("outcome") == NO_CHANGE:
                return []
            return [e for e in out.get("entries", []) if (e.get("text") or "").strip()]

        async def merge_segment_entries(per_segment_entries: list[list[dict]]) -> list[dict]:
            return [entry for segment_entries in per_segment_entries for entry in segment_entries]

        try:
            entries = await run_segments(segments, flush_segment, merge_segment_entries) or []
        except Exception as e:  # noqa: BLE001  flush 失败不挡压缩
            wf.end("failed", str(e)[:300], status="failed")
            return 0
        if len(segments) > 1:
            wf.code("segments", {"segments": len(segments), "entries": len(entries)})
        entries, secrets = self.drop_secrets(entries)
        tests = len(entries)
        entries = [e for e in entries if not looks_test(e["text"])]
        fresh = self.not_in_diary(entries, today_txt)
        wf.code("dedupe", {"entries": len(entries), "fresh": len(fresh), "secret_dropped": secrets, "test_dropped": tests - len(entries)})
        if fresh:
            wf.code("append_diary", self.append_diary([self.diary_line(e) for e in fresh], self.header("flush"), reindex=False))
            await self.areindex()
        wf.end("flushed" if fresh else NO_CHANGE, f"{len(fresh)} 条")
        return len(fresh)

    def not_in_diary(self, entries: list[dict], diary: str | None = None) -> list[dict]:
        """当天日记里已经有的（压缩前记下的、整理记下的）不再写一遍：原文包含或字面相似度 ≥ dedup.diary_similarity。"""
        diary = self.ws.read(f"memory/{self.today()}.md") if diary is None else diary
        flat = re.sub(r"\s+", "", diary or "")
        have = [bigram_vec(ln.strip()[2:]) for ln in (diary or "").splitlines() if ln.strip().startswith("- ")]
        thr = pol("dedup.diary_similarity", 0.8)
        out = []
        for e in entries:
            t = (e.get("text") or "").strip()
            if not t or re.sub(r"\s+", "", t) in flat:
                continue
            v = bigram_vec(t)
            if any(vec_similarity(v, h) >= thr for h in have):
                continue
            out.append(e)
            have.append(v)
        return out

    def diary_line(self, e: dict) -> str:
        """日记条目：不带 [kind] 前缀（kind 只留在 claims 表，M-I18N-2）；写明取代了哪条的写成“更正”（给的是 clm_ id 时换成那条的文字）。"""
        text, old = e["text"].strip(), (e.get("supersedes_text") or e.get("supersedes") or "").strip()
        if old.startswith("clm_"):
            r = self.db.one("SELECT text FROM memory_claims WHERE claim_id=?", (old,))
            old = (r["text"] if r else "").strip()
        if old:
            return CORRECTION_LINE.get(self.lang(), CORRECTION_LINE["zh"]).format(text=text, old=old)
        return f"- {text}"

    @staticmethod
    def _align_verdicts(verdicts: list[dict], cited: list[dict]) -> tuple[dict[int, dict], int]:
        """核查结果按编号对回条目；带了出处的以出处为准。模型把编号写串时，改写的 text 会落到别的条目上（正文说 A、出处是 B），
        所以出处和编号对不上：出处只对得上一条就挪过去，对不上就不用这条结论。笔记（编号 ≥ len(cited)）没有出处，照编号。"""
        by_src: dict[str, list[int]] = {}
        for i, c in enumerate(cited):
            by_src.setdefault(str(c.get("source") or "").strip(), []).append(i)
        out, bad = {}, 0
        for v in verdicts:
            i, src = v.get("index"), str(v.get("source") or "").strip()
            if not src or not isinstance(i, int) or i >= len(cited):
                out.setdefault(i, v)
                continue
            if 0 <= i and str(cited[i].get("source") or "").strip() == src:
                out[i] = v
                continue
            bad += 1
            hit = by_src.get(src) or []
            if len(hit) == 1 and hit[0] not in out:
                out[hit[0]] = {**v, "index": hit[0]}
        return out, bad

    def drop_secrets(self, items: list[dict]) -> tuple[list[dict], int]:
        """M-CUS-7：命中疑似密钥 / 验证码 / 卡号的条目整条丢掉，只记计数不记内容。
        判定走 SWEEP_SURFACES 登记的 memory.consolidate.claims 那一格（mem/memory_guard.py），不再各自写一份口径。"""
        if not pol("pipeline.secret_guard", True):
            return items, 0
        keep = [x for x in items if not secret_sweep((" ".join(str(x.get(k) or "") for k in ("text", "quote")),),
                                                     surface="memory.consolidate.claims", dry_run=False)["hit"]]
        return keep, len(items) - len(keep)

    # ---------- 每小时整理（逆向 E5） ----------
    @staticmethod
    def drop_test_turns(rows: list[dict]) -> list[dict]:
        """测试 / 冒烟的用户消息连同紧跟它的助手回复（"设好了：16:09 提醒你…"这类回执本身不带测试字样）都不给整理看。"""
        out, skipping = [], False
        for r in rows:
            if r["role"] == "user":
                skipping = looks_test(r["content"])
            if not skipping:
                out.append(r)
        return out

    # 记忆整理按 token 装一轮时的估算余量：系统包装与输出 schema 不在渲染出的任务提示词里；每行转录的「[m12 user 11-25 09:30] 」前缀
    DIGEST_PROMPT_OVERHEAD_TOKENS = 4000
    TRANSCRIPT_LINE_PREFIX_TOKENS = 16

    def window(self) -> tuple[list[dict], list[dict], float]:
        ensure_item_state(self.db)
        since = float(self.db.kv_get("memory.watermark") or 0)
        kinds = pol("pipeline.session_kinds", ["main", "side", "feed", "idea", "goal"])
        rows = self.db.all(
            "SELECT m.message_id, m.role, m.content, m.created_at, m.meta FROM messages m JOIN sessions s ON s.session_id=m.session_id"
            f" WHERE m.role IN ('user','assistant') AND m.content!='' AND m.created_at>? AND s.kind IN ({','.join('?' * len(kinds))})"
            f" AND {untagged_sql()}"
            f" AND {jsonx.sql_meta_num('m.meta', '$.hidden')}=0 AND m.meta NOT LIKE '%\"forked_from\"%'"
            " AND m.meta NOT LIKE '%\"outcome_unknown\"%'"  # 那一轮有结果未知的设备命令：助手对结果的说法不当事实（M15）
            " ORDER BY m.created_at LIMIT ?", (since, *kinds, int(pol("pipeline.window_messages", 2000))))  # 条数只是安全阀，一轮装多少按 token（_fit_transcript_budget）
        items = self._item_rows("SELECT item_id, text, source, created_at, source_ref, observed_at, kind FROM memory_items"
                                " WHERE consolidation_state='pending' ORDER BY created_at, rowid LIMIT ?",
                                (int(pol("pipeline.window_items", 40)),))  # 一次导入很多行时分几次整理并入（抽取一次最多 max_claims 条）；只取还没处置过的
        kept_ids = {r["message_id"] for r in self.drop_test_turns(rows)}
        from ..guard.safety import without_external

        rows = [{**r, "content": without_external(r["content"])} for r in rows]
        rows = self._fit_transcript_budget(rows, kept_ids, items)
        self._window_max = max([r["created_at"] for r in rows] + [since])  # 水位推进到这轮装下的最后一条（含被过滤掉的）
        rows = [r for r in rows if r["message_id"] in kept_ids]
        return rows, items, since

    @staticmethod
    def _item_states(items: list[dict], disp: dict[str, str]) -> list[tuple[str, int, str]]:
        """本轮每个条目的 (处置态, consolidated 派生位, item_id)：pending=0、其余=1（「已处置」），与老读点口径一致。
        没被任何阶段标记的（模型没从它抽出东西）= skipped_no_quote：没原话可用，不重试、不静默消失，处置态能查。"""
        out = []
        for it in items:
            st = disp.get(it["item_id"], "skipped_no_quote")
            out.append((st if st in ITEM_STATES else "skipped_no_quote", 0 if st == "pending" else 1, it["item_id"]))
        return out

    def _write_item_states(self, cx, items: list[dict], disp: dict[str, str]) -> None:
        if items:
            cx.executemany("UPDATE memory_items SET consolidation_state=?, consolidated=? WHERE item_id=?", self._item_states(items, disp))

    def _item_rows(self, sql: str, args: tuple) -> list[dict]:
        """读「还没处置」的条目。换库 / 恢复旧备份把这块资源整份换掉以后，新库可能还没有 consolidation_state 这一列：
        补上列再来一次（只在真的缺列时走这条路，不吞别的库错）。"""
        try:
            return self.db.all(sql, args)
        except sqlite3.OperationalError:
            self.db._item_state_ready = False
            ensure_item_state(self.db)
            return self.db.all(sql, args)

    def _recent_claim_rows(self) -> list[dict]:
        return self.db.all(f"SELECT claim_id, kind, text, status, origin, explicit, topic FROM memory_claims WHERE status IN ({','.join('?' * len(ACTIVE))})"
                           " ORDER BY COALESCE(reinforced_at, created_at) DESC LIMIT ?", (*ACTIVE, pol("retention.recent_claims", 30)))

    def _transcript_token_budget(self, items: list[dict]) -> int:
        """这一轮对话原文能用的 token：memory_writer 模型 input_max 减去抽取提示词的固定部分（规则、USER.md 全文、MEMORY.md 目录、近期条目、
        用户记下的条目）和结构化输出 / 系统包装的余量。固定部分把预算吃光时仍至少留 input_max 的 1/4，保证一轮能推进。"""
        from ..model.context_budget import budget_for
        from ..model.tokens import estimate_text_budget

        model = self.cfg.model_for("memory_writer")
        llm = getattr(self.app, "llm", None)
        learned_lookup = getattr(llm, "learned_ctx", None)
        learned = learned_lookup(model) if callable(learned_lookup) else None
        input_max = budget_for(self.cfg, model, learned).input_max
        recent_txt = "\n".join(f"- {r['claim_id']} [{r['kind']}{'/' + r['topic'] if r.get('topic') else ''}] {r['text']}" for r in self._recent_claim_rows()) or "（无）"
        fixed_prompt = prompts.render("steps/memory_extract", **infer.writer_rules(self.app), memory_outline=self.outline(), today=self.today(),
                                      event_after_days=pol("validity.event_after_days", 3), state_days=pol("validity.state_days", 14),
                                      user=self.ws.read("USER.md"), transcript="", recent_claims=recent_txt)
        fixed_tokens = estimate_text_budget(fixed_prompt) + self.DIGEST_PROMPT_OVERHEAD_TOKENS
        fixed_tokens += sum(estimate_text_budget(it["text"]) + self.TRANSCRIPT_LINE_PREFIX_TOKENS for it in items if infer.is_intent(infer.item_origin(it)))
        available = input_max - fixed_tokens
        if available < input_max // 4:
            log.warning("记忆整理固定部分约 %d token，占满了 input_max %d：对话原文按 %d token 装", fixed_tokens, input_max, input_max // 4)
            available = input_max // 4
        return available

    def _fit_transcript_budget(self, rows: list[dict], kept_ids: set, items: list[dict]) -> list[dict]:
        """按 token 装满一轮（用户 11-25 定：不截断，放不下就留给下一轮）：按时间顺序累加会进转录的消息，装不下的那条及之后的留给下一轮；
        被测试过滤掉的不占预算但照样推水位。只有一轮里第一条就超过整轮预算时，按 segments 的切分规则只截这一条并记日志。"""
        if not rows:
            return rows
        from ..model.segments import split_by_budget
        from ..model.tokens import estimate_text_budget

        budget = self._transcript_token_budget(items)
        fitted, used, taken = [], 0, 0
        for r in rows:
            if r["message_id"] not in kept_ids:
                fitted.append(r)
                continue
            cost = estimate_text_budget(r["content"]) + self.TRANSCRIPT_LINE_PREFIX_TOKENS
            if used + cost > budget:
                if taken:
                    break  # 留给下一轮
                content_budget = max(1, budget - self.TRANSCRIPT_LINE_PREFIX_TOKENS)
                head = split_by_budget([r["content"]], content_budget)[0][0]
                log.warning("记忆整理：消息 %s 有 %d 字，约 %d token，超过一轮预算 %d token，只取前 %d 字", r["message_id"], len(r["content"]),
                            cost, budget, len(head))
                fitted.append({**r, "content": head})
                break
            fitted.append(r)
            used += cost
            taken += 1
        return fitted

    def upkeep(self) -> dict:
        """不调模型的日常维护（design §3.3），每次整理先做：补齐五节；过期的近况行删掉、state claim 标 expired。
        不按「多少天没提」挪行：哪些行过时了由写手看着每行的情况定（_line_facts）。
        行删掉、到期 claim 转 expired、它们进日记，三样在同一个短提交段里：正文没变但 claim 有效性变了，也要让索引收敛（记欠账）。"""
        lang, t = self.lang(), now()
        today = datetime.now(self.tz).strftime("%Y-%m-%d")
        rv = getattr(self.app, "memory_review", None)
        cur = self.ws.read("MEMORY.md")
        h = mc.text_hash(cur)
        md = ensure_sections(cur, lang)
        lines = md.rstrip().splitlines()
        recent = f"## {section_names(lang)[0]}"
        sec, expired, drop = "", [], set()
        for i, ln in enumerate(lines):
            if ln.startswith("## "):
                sec = ln.strip()
                continue
            m = _UNTIL.search(ln)
            if sec == recent and m and m.group(1) < today:
                expired.append(ln)
                drop.add(i)
        if drop:
            md = "\n".join(ln for i, ln in enumerate(lines) if i not in drop).rstrip() + "\n"
        done: dict[str, int] = {"claims": 0}

        def derive(cx, section) -> None:
            if rv is not None:  # 材料结论到期没有新证据：留一条变化记录（有新证据的在印证时已经顺延，memory_review.support）
                rv.note_expired(cx, [dict(r) for r in cx.execute(
                    "SELECT claim_id, text, origin, explicit, confidence FROM memory_claims WHERE kind IN ('state','state_change') AND valid_until IS NOT NULL"
                    f" AND valid_until<? AND status IN ({','.join('?' * len(ACTIVE))})", (t, *ACTIVE)).fetchall()])
            due = [r["claim_id"] for r in cx.execute(  # 前态 / 类别 / 到期日先在这里定，状态本身由迁移机写
                "SELECT claim_id FROM memory_claims WHERE kind IN ('state','state_change') AND valid_until IS NOT NULL AND valid_until<?"
                f" AND status IN ({','.join('?' * len(ACTIVE))})", (t, *ACTIVE)).fetchall()]
            done["claims"] = memory_source.transition_many(self.db, due, "expired", c=cx, frm=ACTIVE, via="upkeep.expire")

        files: list[mc.FileIntent] = []
        if expired:
            files.append(self.diary_intent([f"- {ln.strip().lstrip('- ').strip()}" for ln in expired], self.header("expired"))[1])
        if md != cur:  # 删了过期的行，或补齐了缺的节
            files.append(mc.FileIntent("MEMORY.md", after=md, expect_hash=h))
        res = mc.commit(self.app, mc.Change(why="upkeep", files=files, derive=derive, msg="memory: upkeep"))
        if res.ok and res.outcome == "applied":
            if files:
                mc.record(self.app, res, "memory: upkeep")
            if files or done["claims"]:  # 正文没动、只是 claim 过期时同样要重建：旧索引不能继续返回它
                self.reindex()
        return {"expired_claims": done["claims"], "expired_lines": len(expired)}

    def outline(self) -> str:
        """MEMORY.md 节标题索引（每节几行），抽取时代替全文。"""
        md, out, cur, n = self.ws.read("MEMORY.md"), [], None, 0
        for ln in md.splitlines():
            if ln.startswith("## "):
                if cur:
                    out.append(f"- {cur}（{n} 行）")
                cur, n = ln[3:].strip(), 0
            elif cur and ln.strip():
                n += 1
        if cur:
            out.append(f"- {cur}（{n} 行）")
        return "\n".join(out) or "（空）"

    def _fail(self, claims: list[dict], outcome: str) -> int:
        """这批没并进常用页：retries+1，标 retry（下轮优先）。pipeline.retry_max 是允许的重试次数（不含第一次并）：
        第 retry_max 次失败仍排下一轮，第 retry_max+1 次才收口——非写不可的（明说、边界、纠正、偏好）转 stuck（“待整理”，记忆页看得到；
        他重说、在记忆页改、放久了都会解回待并入，见 unstick）；其余的留在条目库里（demoted：不在常用页，照样查得到）。返回仍是 retry 的条数。
        边界：修复前是 r < retry_max，retry_max = 3 只给 2 次重试（少一轮）。现在的次数由 tests/test_memory_stuck_reflow.py 逐个断言。"""
        mx, left = pol("pipeline.retry_max", 3), 0
        with self.db.write() as cx:
            for c in claims:
                r = (c.get("retries") or 0) + 1
                st = "retry" if r <= mx else ("stuck" if self._must_write(c) else "demoted")
                changed = memory_source.transition(self.db, c["claim_id"], st, c=cx, frm=OPEN, via="fail", retries=r, last_error=outcome)
                if st == "retry":
                    left += changed
        return left

    # ---------- 「待整理」的回流（M-07）：stuck 不是终点 ----------
    UNSTUCK_REASONS = ("said_again", "edited", "timed_out")  # 他又说了一遍 / 他在记忆页改过 / 放太久了

    def unstick(self, claim_id: str, reason: str, cx=None) -> bool:
        """把一条「待整理」解回待并入，重试次数清零，last_error 写下解开的原因（unstuck:said_again 之类）。
        回到哪个状态看这条是谁的：他明说的 / 他说过的回 pending（整理时再核一次核不掉，核完当轮就并）；
        材料看来的（不是他说、也不明说）回 queued——这类回 pending 会再核一次，核不过就 dropped，等于把已经记住的条悄悄丢掉。
        返回是否真解开了（不是 stuck 的返回 False，重说一条正常的条不走这里）。"""
        reason = reason if reason in self.UNSTUCK_REASONS else "timed_out"

        def run(conn) -> bool:
            row = conn.execute("SELECT COALESCE(explicit,0) AS ex, origin FROM memory_claims WHERE claim_id=? AND status='stuck'", (claim_id,)).fetchone()
            if row is None:
                return False
            mine = (row["ex"] if hasattr(row, "keys") else row[0]) or (row["origin"] if hasattr(row, "keys") else row[1]) == "user_said"
            to = "pending" if mine else "queued"
            return bool(memory_source.transition(self.db, claim_id, to, c=conn, frm=("stuck",), via="unstick",
                                                 retries=0, last_error=f"unstuck:{reason}"))

        if cx is not None:
            return run(cx)
        with self.db.write() as c:
            return run(c)

    def unstick_stale(self, hours: float | None = None) -> list[str]:
        """在「待整理」里放太久的（pipeline.stuck_retry_hours，默认 24 小时，按最近一次提到的时间算）：解回待并入再并一轮。
        没解开的继续留在待整理（记忆页能改、能删），不会永远卡着——这是 stuck 的第三条回流。返回解开的那些 id。"""
        hours = float(pol("pipeline.stuck_retry_hours", 24)) if hours is None else float(hours)
        if hours <= 0:
            return []
        rows = self.db.all("SELECT claim_id FROM memory_claims WHERE status='stuck' AND COALESCE(reinforced_at, created_at)<=?", (now() - hours * 3600,))
        return [r["claim_id"] for r in rows if self.unstick(r["claim_id"], "timed_out")]

    def overdue_due(self, overdue: list[dict] | None = None) -> bool:
        """今天还没让 writer 看过、而 MEMORY.md 里有日期已过的行或已过期的 event / commitment。"""
        if self.db.kv_get("memory.overdue_day") == self.today():
            return False
        overdue = self.overdue_claims() if overdue is None else overdue
        return bool(overdue) or self.mark_overdue(self.ws.read("MEMORY.md").splitlines(), [])[1] > 0

    def expire(self, claims: list[dict]) -> None:
        """writer 看过“已过”标记、这次整理成功后：event / commitment claim 转 expired，不再当有效记忆检索（MEMORY.md 里改成过去时的那行照常可检索）。"""
        if claims:
            ids = [c["claim_id"] for c in claims if c.get("kind") in ("event", "commitment")]
            with self.db.write() as cx:
                memory_source.transition_many(self.db, ids, "expired", c=cx, frm=ACTIVE, via="expire")

    def _place_boundaries(self, claims: list[dict]) -> None:
        """边界类 claim 被写手写进了别的小节（真模型验收："不要主动提起他的前任"进了「进行中」）：挪回「边界」，一处改动单独提交。"""
        names = section_names(self.lang())
        bnd = names[KIND_SECTION["boundary"]]
        texts = [_bare(c["text"]) for c in claims if c.get("kind") == "boundary"]
        if not texts:
            return
        md = self.ws.read("MEMORY.md") or ""
        out, moved, cur = [], [], None
        for ln in md.splitlines():
            if ln.startswith("## "):
                cur = ln[3:].strip()
            elif cur and cur != bnd and ln.strip() and any(text_similarity(_bare(ln.strip().lstrip("-*+ ")), t) >= 0.6 for t in texts):
                moved.append(ln if ln.lstrip().startswith(("-", "*")) else f"- {ln.strip()}")
                continue
            out.append(ln)
        if not moved:
            return
        res, inside = [], False
        for ln in out:
            if inside and ln.startswith("## "):
                res += moved
                moved, inside = [], False
            res.append(ln)
            if ln.startswith("## ") and ln[3:].strip() == bnd:
                inside = True
        res += moved
        # 后像按快照算，段内核快照 hash：用户在模型跑的时候改过就整笔作废，不拿旧副本盖
        done = mc.commit(self.app, mc.Change(why="place boundaries", msg="memory: boundaries back to their section",
                                            files=[mc.FileIntent("MEMORY.md", after=re.sub(r"\n{3,}", "\n\n", "\n".join(res)).rstrip() + "\n",
                                                                 expect_hash=mc.text_hash(md))]))
        if done.ok and done.outcome == "applied":
            mc.record(self.app, done, "memory: boundaries back to their section")

    def _explicit_missing(self, claims: list[dict], rel: str) -> list[dict]:
        """修订后文件里找不到相近行的 claim（字符二元组包含度 < pipeline.merged_overlap，去掉主语后比）：不算并入，下轮重试。
        明说"记住"的、边界、纠正、偏好一定要进文件；近况、事件这些写手可以按时效挑着写，照 pipeline.check_all_merged（默认不查）。
        真模型验收："搬到杭州"（纠正）、"别提前任"（边界）标了已并入却没写进去。
        已过期的、文件里本来就有同义行的（overlap 判同）不算缺。"""
        lines = self._entry_lines(rel)
        live = lambda c: not c.get("valid_until") or c["valid_until"] >= now()  # noqa: E731
        return [c for c in claims if self._must_write(c) and live(c) and not self._in_lines(c["text"], lines)]

    @staticmethod
    def _must_write(c: dict) -> bool:
        return bool(c.get("explicit") or c.get("kind") in ("boundary", "correction", "preference") or pol("pipeline.check_all_merged", False))

    def _entry_lines(self, rel: str) -> list[str]:
        return [ln.strip().lstrip("-*+ ") for ln in (self.ws.read(rel) or "").splitlines() if ln.strip() and not ln.lstrip().startswith(("#", "<!--"))]

    @staticmethod
    def _in_lines(text: str, lines: list[str]) -> bool:
        thr = pol("pipeline.merged_overlap", 0.3)
        return any(line_overlap(text, ln) >= thr for ln in lines)

    def _not_written(self, claims: list[dict], rel: str) -> list[dict]:
        """写手按时效挑着没写进文件的（不是非写不可的那几类）：文件里找不到相近行。它们记住了，只是不在常用页（_demote）。"""
        lines = self._entry_lines(rel)
        return [c for c in claims if not self._must_write(c) and not self._in_lines(c["text"], lines)]

    def _demote(self, claims: list[dict], reason: str) -> None:
        """没写进 / 被挤出 MEMORY.md、USER.md 的条目转 demoted：不在常用页了，但还记得——留在条目库里，照样进检索、上记忆页。
        在哪一层是内部的事，不记「最近的变化」。"""
        if not claims:
            return
        with self.db.write() as cx:
            memory_source.transition_many(self.db, [c["claim_id"] for c in claims], "demoted", c=cx, frm=IN_FILE, via="demote", last_error=reason)

    def _squeezed(self, rel: str, removed: list[str]) -> None:
        """写手这次删掉 / 改掉的行原来对应的已并入条目，改完后文件里再也找不到相近行的：转 demoted（不在常用页了，条目库里还记得）。"""
        removed = [ln.strip().lstrip("-*+ ") for ln in removed if ln.strip()]
        if not removed:
            return
        target = "user" if rel == "USER.md" else "memory"
        rows = self.db.all("SELECT * FROM memory_claims WHERE status='kept' AND target=? AND text!=''", (target,))
        lines = self._entry_lines(rel)
        thr = pol("pipeline.merged_overlap", 0.3)
        gone = [c for c in rows if any(line_overlap(c["text"], ln) >= thr for ln in removed) and not self._in_lines(c["text"], lines)]
        self._demote(gone, "squeezed_out")

    def _make_room(self, lines: list[str], edits: list[dict], budget: int, rel: str, move: bool = True) -> tuple[list[dict], dict]:
        """改完超预算、写手修过一次还超（G-D13-16）：不整批放弃。先把最旧的条目行挪出文件（按对得上的已并入条目最近一次被提起的时间，
        最早的先挪；对不上条目的行排在它们后面，从上往下），挪出的行由 _reconcile 记进日记、对应条目转 demoted；
        边界和偏好两节、标题、注释、USER.md 小节前的标签行、这次已经在改的行、用户亲口说 / 亲手写的不动。还不够就从后往前丢这次新插的行（那几条下轮重试或移出）。
        move=False（这一批是从材料看出来的）：不挪已有的行，只丢这次新插的。"""
        from .forget import _LABEL

        size = lambda es: len(apply_edits(lines, es).encode())  # noqa: E731
        profile = rel == "USER.md"
        notes = comment_lines(lines)
        first_sec = next((i for i, ln in enumerate(lines, 1) if ln.startswith("## ")), len(lines) + 1)
        fixed = {f"## {section_names(self.lang())[KIND_SECTION[k]]}" for k in ("boundary", "preference")}  # 边界和偏好两节是每轮都带的，程序不挪
        busy = {e["line"] for e in edits}
        rows = self.db.all("SELECT claim_id, text, origin, explicit, COALESCE(reinforced_at, merged_at, first_seen, created_at) AS at FROM memory_claims"
                           " WHERE status='kept' AND target=? AND text!=''", ("user" if profile else "memory",))
        grams = [(r, line_bigrams(r["text"])) for r in rows]
        cands, sec = [], ""
        for i, ln in enumerate(lines, 1):
            if ln.startswith("## "):
                sec = ln.strip()
                continue
            s = ln.strip()
            if (not s or s.startswith(("#", "<!--")) or i in notes or i in busy or (not profile and sec in fixed)
                    or (profile and (i < first_sec or _LABEL.match(s)))):
                continue
            lb = line_bigrams(s.lstrip("-*+ "))
            best, score = max(((r, set_overlap(g, lb)) for r, g in grams), key=lambda x: x[1], default=(None, 0.0))
            if best is not None and score >= pol("pipeline.merged_overlap", 0.3):
                if best["origin"] == "user_said" or best["explicit"]:
                    continue
                cands.append(((0, best["at"] or 0, i), i))
            else:
                cands.append(((1, 0, i), i))
        out, moved, dropped = list(edits), 0, 0
        for _, i in sorted(cands) if move else ():
            if size(out) <= budget:
                break
            out.append({"op": "delete", "line": i, "index": -1})
            moved += 1
        while size(out) > budget and any(e["op"] == "insert_after" for e in out):
            out.remove([e for e in out if e["op"] == "insert_after"][-1])
            dropped += 1
        if size(out) > budget:
            return [], {"moved_out": 0, "dropped_inserts": dropped}
        return out, {"moved_out": moved, "dropped_inserts": dropped}

    def _drop_superseded_lines(self, claims: list[dict], rel: str) -> int:
        """新条取代旧条（纠正、明说改成、推测被说实）并进文件后：旧条那一行由代码删掉，不靠写手提示词。
        只删和旧说法更像、和新说法不那么像的条目行；新条自己没写进文件的不动；USER.md 小节前的标签行不碰（改值走称呼那条路）。"""
        old = {c["claim_id"]: c for c in claims if c.get("supersedes_claim_id")}
        if not old:
            return 0
        prev = {r["claim_id"]: r["text"] for r in self.db.all(
            f"SELECT claim_id, text FROM memory_claims WHERE claim_id IN ({','.join('?' * len(old))})", tuple(c["supersedes_claim_id"] for c in old.values()))}
        raw = self.ws.read(rel) or ""
        lines = raw.splitlines()
        first_sec = next((i for i, ln in enumerate(lines) if ln.startswith("## ")), len(lines))
        body = {i: ln.strip().lstrip("-*+ ") for i, ln in enumerate(lines)
                if ln.strip() and not ln.lstrip().startswith(("#", "<!--")) and not (rel == "USER.md" and i < first_sec)}
        thr, hi = pol("pipeline.merged_overlap", 0.3), pol("pipeline.superseded_overlap", 0.5)
        drop: set[int] = set()
        for c in old.values():
            was = prev.get(c["supersedes_claim_id"]) or ""
            if not was or not body:
                continue
            best = max(body, key=lambda i: line_overlap(c["text"], body[i]))
            if line_overlap(c["text"], body[best]) < thr:
                continue
            drop |= {i for i, t in body.items() if i != best and line_overlap(was, t) >= hi and line_overlap(was, t) > line_overlap(c["text"], t)
                     and text_similarity(_bare(was), _bare(t)) >= pol("decay.line_similarity", 0.6)}  # 长句里只含着旧说法几个字的不算
        if not drop:
            return 0
        diary_rel, diary = self.diary_intent([f"- {lines[i].strip().lstrip('- ').strip()}" for i in sorted(drop)],
                                             self.header("demoted_user" if rel == "USER.md" else "demoted"))
        done = mc.commit(self.app, mc.Change(why=f"drop superseded in {rel}", msg=f"memory: drop superseded lines in {rel}",
                                            files=[diary, mc.FileIntent(rel, after="\n".join(ln for i, ln in enumerate(lines) if i not in drop).rstrip() + "\n",
                                                                        expect_hash=mc.text_hash(raw))]))
        if done.ok and done.outcome == "applied":  # 日记和被删的行同在一笔：崩在中间也不会多记一次日记
            mc.record(self.app, done, f"memory: drop superseded lines in {rel}")
            self.reindex()
        return len(drop) if done.ok else 0

    def _user_owned(self, claim_id: str) -> bool:
        """origin=user_said 或用户明说 / 在记忆页改过的：模型不能取代、不能丢，只能用户删（C0 §4.3）。"""
        r = self.db.one("SELECT origin, explicit FROM memory_claims WHERE claim_id=?", (claim_id,))
        return bool(r and (r["origin"] == "user_said" or r["explicit"]))

    def _topic_rivals(self, c: dict) -> list[dict]:
        """同主题（topic 归一后相同）、字面不是同一条的有效 claim，且这两条至少一边是推断：交给 memory_infer.resolve_conflict。"""
        tk = infer.topic_key(c.get("topic"))
        if not tk:
            return []
        rows = self.db.all(f"SELECT claim_id, text, origin, explicit, confidence, topic FROM memory_claims WHERE status IN ({','.join('?' * len(ACTIVE))})"
                           " AND target=? AND topic IS NOT NULL ORDER BY created_at DESC LIMIT ?", (*ACTIVE, c["target"], pol("dedup.scan", 300)))
        mine = infer.is_intent(c["origin"])
        return [r for r in rows if infer.topic_key(r["topic"]) == tk and r["claim_id"] != c.get("supersedes")
                and not (mine and infer.is_intent(r["origin"]))]

    def _topic_rivals_map(self, fresh: list[dict]) -> dict[int, list[dict]]:
        return {id(c): self._topic_rivals(c) for c in fresh}

    @staticmethod
    def _cap_low_signal(cited: list[dict]) -> tuple[list[dict], int]:
        """高频低信息来源（inference.low_signal_origins）一轮每个来源最多留 pipeline.low_signal_max_claims 条：salience 高的先留，其余按原顺序。返回 (留下的, 丢了几条)。"""
        cap = max(0, int(pol("pipeline.low_signal_max_claims", 2)))
        ranked = sorted(((i, c) for i, c in enumerate(cited) if infer.low_signal(c.get("origin"))), key=lambda x: (-int(x[1].get("salience") or 2), x[0]))
        seen: dict[str, int] = {}
        drop = set()
        for i, c in ranked:
            seen[c["origin"]] = seen.get(c["origin"], 0) + 1
            if seen[c["origin"]] > cap:
                drop.add(i)
        return [c for i, c in enumerate(cited) if i not in drop], len(drop)

    def _merged(self, claims: list[dict]) -> None:
        with self.db.write() as cx:
            # 前态限制在 OPEN：这期间被他删掉、忘掉、撤回的不会被改回来（迁移机 + 前态 CAS）
            memory_source.transition_many(self.db, [c["claim_id"] for c in claims], "kept", c=cx, frm=OPEN, via="merged",
                                          merged_at=now(), last_error=None)

    async def consolidate(self, trigger: str = "manual") -> dict:
        """整理到清空（C0 §3）：一轮窗口有上限（pipeline.window_messages / window_items / max_claims），还有积压就接着下一轮，
        最多 pipeline.max_rounds 轮；一轮没推进就停。
        整理是闲时的活（没人在等，SCHED-IDLE 第 6 档）：开工前和每两轮之间问一次有没有人在等的事（memory_guard.busy_ahead），有就停，
        剩下的留给下次，模型调用按后台档排。只有他自己点的那次（manual）算交办：只让他正在说的那一轮。
        摘要后、安静时刻顺带起的那次借整点任务的运行记录跑，传进来的也是 manual——它们是 Familiar 自己起的（background.owner），按闲时的活算。"""
        if trigger == "manual" and self.app.background.owner():
            trigger = "chained"
        if trigger != "manual" and not switches.on("memory"):  # 总开关 features.memory：整点、导入后、安静时刻顺带的整理都不做（CLI 手动的照做）
            return {"skipped": "features.memory = false"}
        asked = trigger == "manual"
        if not asked and (why := busy_ahead(self.app)):
            return {"outcome": "busy", "skipped": why, "rounds": 0}
        res: dict = {}
        rounds, mx = 0, max(1, int(pol("pipeline.max_rounds", 20)))
        async with self.app.memory_guard.hold("memory"):  # 和复核、画像、关系整理、CLI 整理同一把锁
            while True:
                mark = await write_off_loop(self._backlog)
                async with self.reindex_batch():
                    res = await self._consolidate(trigger)
                rounds += 1
                left = await write_off_loop(self._backlog)
                if rounds >= mx or not left[2] or left == mark or not await self._yield_to_foreground(asked):
                    break
        return {**res, "rounds": rounds}

    def _backlog(self) -> tuple:
        """(水位, 没整理的条目数, 还有没有积压)：水位之后还有窗口读得到的消息，或还有没并入的条目。"""
        wm = float(self.db.kv_get("memory.watermark") or 0)
        kinds = pol("pipeline.session_kinds", ["main", "side", "feed", "idea", "goal"])
        msgs = self.db.one("SELECT 1 AS x FROM messages m JOIN sessions s ON s.session_id=m.session_id WHERE m.role IN ('user','assistant') AND m.content!=''"
                           f" AND m.created_at>? AND s.kind IN ({','.join('?' * len(kinds))})"
                           f" AND {jsonx.sql_meta_num('m.meta', '$.hidden')}=0 AND m.meta NOT LIKE '%\"forked_from\"%' LIMIT 1", (wm, *kinds))
        items = self._item_rows("SELECT count(*) AS n FROM memory_items WHERE consolidation_state='pending'", ())[0]["n"]
        return wm, items, bool(msgs or items)

    def _foreground_busy(self) -> bool:
        """用户前台正在回合里：主聊天或旁聊有一轮在跑。"""
        return self.app.background.user_busy()  # 判断在 pam.background（后台的活过的同一个闸）

    async def _yield_to_foreground(self, asked: bool = True) -> bool:
        """两轮之间：先停 pipeline.round_pause_s 秒。闲时的那些次有人在等的事就返回 False，不在原地等；
        他点的那次（asked）前台忙就最多再等 pipeline.yield_max_s 秒，还忙返回 False。剩下的留给下次整理。"""
        await asyncio.sleep(float(pol("pipeline.round_pause_s", 1)))
        if self.app.background.paused():
            return False  # 后台总暂停：剩下的轮次不接着整理，恢复后下次整理从水位接着做
        if not asked:
            return busy_ahead(self.app) is None
        return await self.app.background.wait_clear(max_wait=float(pol("pipeline.yield_max_s", 300)), poll=1.0)

    async def _consolidate(self, trigger: str = "manual") -> dict:
        from . import memory_ops

        app = self.app
        wf = Workflow(app, "memory", trigger)
        up = await memory_ops.run(self.app, self.upkeep)
        if any(up.values()):
            wf.code("upkeep", up)
        # 事件循环里写正文的提交不等就返回（Workspace.settle 把这一版交给后台的记版本线程），先等它记完再往下：
        # 排着的这一版轮到它时才读盘，排到这一轮 reconcile 写之后才跑就会把 reconcile 写的内容记成「memory: upkeep」，
        # reconcile 那版于是成了空提交（git diff --cached 为空，Workspace._commit 直接返回 None），历史里查不到这一轮改了什么。
        # 不能按 up 的计数判断「排没排」：补齐五节时两个计数都是 0，但正文确实变了、也确实排了一版
        # （C3 回归 test_memory_consolidate_claims_and_line_edits：upkeep 补四节、计数全 0，这一版被排到后面才跑）。
        await self.ws.aflush()
        rows, items, since = await write_off_loop(self.window)
        tz = self.tz
        refs: dict[str, dict] = {}
        lines, materials = [], []
        from ..ingest import file_origin

        for i, r in enumerate(rows, 1):
            refs[f"m{i}"] = {**r, "origin": "chat", "source_ref": r["message_id"], "observed_at": r["created_at"]}
            lines.append(f"[m{i} {r['role']} {datetime.fromtimestamp(r['created_at'], tz).strftime('%m-%d %H:%M')}] {r['content']}")
        for j, it in enumerate(items, 1):
            origin, seen_at = infer.item_origin(it), it.get("observed_at") or it["created_at"]  # 历史材料按事实发生时间算时效，不按导入日
            refs[f"n{j}"] = {"content": it["text"], "role": "user", "created_at": seen_at, "origin": origin, "source_ref": it.get("source_ref") or it["item_id"],
                             "observed_at": seen_at, "item_id": it["item_id"], "source": it.get("source")}
            if not infer.is_intent(origin):
                src_line = file_origin.for_refs(self.db, it.get("source_ref"), tz, en=self.lang() == "en")  # 材料是个文件：文件创建时间（距今）、来源、文件名，相对时间词按它算
                materials.append((infer.low_signal(origin), f"[n{j} {origin} {datetime.fromtimestamp(seen_at, tz).strftime('%Y-%m-%d')}] {infer.clean_material(it['text'], self.lang())}"
                                  + (f"\n  ↳ {src_line}" if src_line else "")))
                continue
            lines.append(f"[n{j} 用户记下 {datetime.fromtimestamp(it['created_at'], tz).strftime('%m-%d %H:%M')}] {it['text']}")
        item_of = {k: v["item_id"] for k, v in refs.items() if k.startswith("n")}  # 抽取引用（n1/n2…）→ 条目 id
        disp: dict[str, str] = {}  # 条目处置台账：本轮每条 item 落到哪个处置态（写 claims 的同一个事务里落库）

        def mark(c: dict, state: str) -> None:
            """给这条 claim 对应的条目记处置态（没对应条目的 claim——聊天里抽出来的——不记）。一个条目多条 claim 时取最"进"的那条。"""
            iid = c.get("_item")
            if iid and _ITEM_STATE_RANK[state] > _ITEM_STATE_RANK.get(disp.get(iid, "skipped_no_quote"), 0):
                disp[iid] = state

        guide = [file_origin.guide(self.lang() == "en")] if any("\n  ↳ " in m for _, m in materials) else []
        materials = [m for _, m in sorted(materials, key=lambda x: x[0])] + guide  # 高频低信息来源（屏幕记录）排最后，别挤掉通话、短信、位置、截图
        notes = await write_off_loop(self.open_claims, ("pending",))  # 主聊天记下、待核查的笔记
        held = await write_off_loop(self._hold_single_source)
        released = await write_off_loop(self.unstick_stale)  # M-07：「待整理」放太久的解回待并入（第三条回流），这一轮就重新排进下面这批
        queued = await write_off_loop(self.open_claims, ("accepted", "queued", "retry"))  # 已核过（或用户明说）、待并入文件；retry 在最前
        tests = [c for c in notes + queued if looks_test(c["text"], c.get("quote") or "")]  # 升级前已经记下的测试内容也不并入文件
        if tests:
            with self.db.write() as cx:
                memory_source.transition_many(self.db, [c["claim_id"] for c in tests], "dropped", c=cx, frm=ACTIVE, via="consolidate.test_content",
                                              last_error="test_content")
            notes, queued = [c for c in notes if c not in tests], [c for c in queued if c not in tests]
        wf.code("window_summary", {"since": since, "messages": len(rows), "items": len(items), "notes": len(notes), "queued": len(queued), "test_dropped": len(tests),
                                   **({"single_source_held": held} if held else {}), **({"stuck_released": len(released)} if released else {})})
        new_wm = max(getattr(self, "_window_max", since), since)
        if not rows and not items and not notes and not queued and not await write_off_loop(self.overdue_due):  # C0 §3：没有新消息 / 新条目才不调模型
            self.db.kv_set("memory.watermark", str(new_wm))
            return wf.end("no_new_signal", "没有新的消息或待整理条目")
        transcript = "\n".join(lines) or "（无新对话）"
        # extract：只补主聊天漏记的（design §3.2）；看近期 claims + MEMORY.md 节标题，不看全文
        about_schema = {"type": "string", "enum": list(ABOUT)}  # 这句话说的是谁（分类来源用，memory_provenance.classify；不落库）
        claim_schema = obj({"kind": {"type": "string", "enum": NOTE_KINDS}, "target": {"type": "string", "enum": TARGETS}, "text": S, "source": S, "quote": S,
                            "supersedes": S, "owed_by": {"type": "string", "enum": ["familiar", "user"]}, "valid_until": S, "topic": S, "about": about_schema,
                            "salience": {"type": "integer", "minimum": 1, "maximum": 3}, "sensitivity": {"type": "string", "enum": ["normal", "sensitive"]}},
                           ["kind", "text", "source", "quote"])
        recent = await write_off_loop(self._recent_claim_rows)
        valid_ids = {r["claim_id"]: r["text"] for r in recent}
        recent_origin = {r["claim_id"]: r.get("origin") for r in recent if r.get("origin") and r.get("origin") != "user_said" and not r.get("explicit")}
        claims, reinforce_ids = [], []
        recent_txt = "\n".join(f"- {r['claim_id']} [{r['kind']}{'/' + r['topic'] if r.get('topic') else ''}] {r['text']}" for r in recent) or "（无）"
        # 材料那步多给来源：同一来源的旧条可以被合并后的新条取代（同一件事不按天各记一条）
        recent_mat_txt = "\n".join(f"- {r['claim_id']} [{r['kind']}]" + (f"（{recent_origin[r['claim_id']]}）" if r["claim_id"] in recent_origin else "")
                                   + f" {r['text']}" for r in recent) or "（无）"
        claims_out = {"type": "array", "items": claim_schema, "maxItems": pol("pipeline.max_claims", 30)}
        if lines:
            ex = await wf.model("extract", role="memory_writer", llm_kind="memory.digest", allow_no_change=True,
                                schema=obj({"claims": claims_out, "reinforce": {"type": "array", "items": S}}, ["claims"]),
                                task=prompts.render("steps/memory_extract", **infer.writer_rules(self.app), memory_outline=self.outline(), today=self.today(),
                                                    event_after_days=pol("validity.event_after_days", 3), state_days=pol("validity.state_days", 14),
                                                    user=self.ws.read("USER.md"), transcript=transcript,
                                                    recent_claims=recent_txt))
            if ex.get("outcome") != NO_CHANGE:
                claims = [{**c, "_from": "chat"} for c in ex.get("claims", [])]
                reinforce_ids = [x for x in ex.get("reinforce", []) if x in valid_ids]
        if materials:  # 非聊天来源的摘要行（文件、浏览器、设备、其他 agent）：单独一步，只出观察与推测（C0 §4.3 材料≠意图）
            mat_schema = obj({"kind": {"type": "string", "enum": list(infer.material_kinds())}, "text": S, "source": S, "quote": S, "topic": S, "valid_until": S, "supersedes": S,
                              "salience": {"type": "integer", "minimum": 1, "maximum": 3}, "sensitivity": {"type": "string", "enum": ["normal", "sensitive"]},
                              "about": about_schema,
                              "confidence": {"type": "number", "minimum": 0, "maximum": 1}}, ["kind", "text", "source", "quote", "topic"])
            ex = await wf.model("extract_import", role="memory_writer", llm_kind="memory.digest", allow_no_change=True,
                                schema=obj({"claims": {**claims_out, "items": mat_schema, "maxItems": pol("pipeline.max_material_claims", 12)}}, ["claims"]),
                                task=prompts.render("steps/memory_extract_import", **infer.writer_rules(self.app), memory_outline=self.outline(), today=self.today(),
                                                    recent_claims=recent_mat_txt,
                                                    event_after_days=pol("validity.event_after_days", 3), state_days=pol("validity.state_days", 14),
                                                    materials="\n".join(materials), max_claims=pol("pipeline.max_material_claims", 12)))
            if ex.get("outcome") != NO_CHANGE:
                claims += [{**c, "_from": "material"} for c in ex.get("claims", [])]
        # 代码先核出处：source 存在、quote 出现在原文；quote_required_kinds 必须带原话（M-PIPE-4）；
        # 再核依据（memory_source.judge_extracted，MC1）：来源是助手的话、或正文在说 Familiar 的结果时，要那一轮工具的真实输出撑得起，否则不记；
        # 材料来的（摄取的观察摘要行）依据 = 外部数据（那条观察），算有依据
        from .memory_source import judge_extracted

        # origin 按引用的那条原文定（不信模型自报）；聊天那步引了材料、材料那步引了聊天的都丢
        need_quote = set(pol("pipeline.quote_required_kinds", ["preference", "boundary"]))
        cited, gated, unsourced, blocked = [], 0, 0, 0  # 被忘的说法不在这里挡：写入口 memory_source.add_claim 查禁用表
        for c in claims:
            c["text"] = strip_markers(c.get("text", ""))
            key = str(c.get("source") or "").strip()
            c["_item"] = item_of.get(key)  # 这条抽取来自哪个条目（没有 = 来自聊天转录 m*）
            src = refs.get(key)
            q = re.sub(r"\s+", "", c.get("quote", ""))
            if not src or (q and q not in re.sub(r"\s+", "", src["content"])) or (not q and c["kind"] in need_quote):
                continue
            if looks_test(c["text"], c.get("quote", ""), src["content"]):
                continue
            origin = src["origin"]
            if (c.pop("_from") == "material") == infer.is_intent(origin):
                continue
            if infer.gate(c, origin):
                gated += 1
                continue
            if not infer.is_intent(origin) and self.app.memory_review.blocked({**c, "source_ref": src["source_ref"]}):  # 用户删过从这份材料推出来的同主题结论
                blocked += 1
                continue
            prov = judge_extracted(self.app, c, src, item=key.startswith("n"))
            if prov is None:
                unsourced += 1
                continue
            c["_prov"] = prov
            c["origin"], c["source_ref"], c["observed_at"] = origin, src["source_ref"], src["observed_at"]
            c["confidence"] = infer.base_confidence(origin, proposed=c.get("confidence"))
            c["hypothesis"] = 0 if infer.is_intent(origin) else 1
            if not infer.is_intent(origin):  # 材料只能取代同一来源、不是他自己说的旧条（同一件事的合并），别的一律不取代
                sup = str(c.get("supersedes") or "").strip()
                c["supersedes"] = sup if sup and recent_origin.get(sup) == origin else None
            cited.append(infer.apply_cap(c, origin, self.db, lambda a, b: text_similarity(_bare(a), _bare(b))))
        cited, low = self._cap_low_signal(cited)
        before_secret = list(cited)
        cited, secrets = self.drop_secrets(cited)
        for c in _gone(before_secret, cited):  # 被密钥兜底拦下的：处置态写 blocked_secret，不再当 pending 重试
            mark(c, "blocked_secret")
        wf.code("check_citations", {"claims": len(claims), "cited": len(cited), "intent_from_material": gated, "unsourced": unsourced, "secret_dropped": secrets,
                                     **({"deleted_before": blocked} if blocked else {}), **({"low_signal_capped": low} if low else {})})
        kept: list[dict] = []
        verified_notes: list[dict] = []
        if cited or notes:
            seen_ids = {r["message_id"] for r in rows}
            extra = [self.db.one("SELECT role, content, created_at FROM messages WHERE message_id=?", (n["source_message_id"],))
                     for n in notes if n.get("source_message_id") and n["source_message_id"] not in seen_ids]
            from ..guard.safety import without_external

            extra = [{**x, "content": without_external(x["content"])} for x in extra if x]
            ctx_txt = "\n".join([*lines, *materials, *(f"[{x['role']} {datetime.fromtimestamp(x['created_at'], tz).strftime('%m-%d %H:%M')}] {x['content']}"
                                            for x in extra if x)]) or transcript
            listing = [f"{i}. [{c['kind']}] {c['text']}（{c['source']}：{c.get('quote', '')}；依据：{BASIS_LABEL.get(c['_prov']['basis'], '')}）" for i, c in enumerate(cited)]
            listing += [f"{len(cited) + j}. [{n['kind']}] {n['text']}（聊天里记下：{n.get('quote') or '无原话'}）" for j, n in enumerate(notes)]
            ver = await wf.model("verify_claims", role="memory_judge", llm_kind="memory.judge", kind="judge",
                                 schema=obj({"verdicts": {"type": "array", "items": obj({"index": {"type": "integer"}, "verdict": {"type": "string", "enum": ["keep", "drop"]},
                                                                                       "source": S, "reason": S, "text": S}, ["index", "verdict"])}}),
                                 task=prompts.render("steps/memory_verify", transcript=ctx_txt, claims="\n".join(listing)))
            verdict, misaligned = self._align_verdicts(ver.get("verdicts", []), cited)
            if misaligned:
                log.warning("memory verify: %d verdict(s) pointed at the wrong claim, ignored or realigned by source", misaligned)
            for i, c in enumerate(cited):
                v = verdict.get(i)
                if v and v["verdict"] == "keep":
                    kept.append({**c, "text": strip_markers(v.get("text") or c["text"]) or c["text"].strip()})
                else:
                    mark(c, "dropped_judge")
            before_secret = list(kept)
            kept, more = self.drop_secrets(kept)  # judge 改写的 text 再过一遍
            secrets += more
            for c in _gone(before_secret, kept):
                mark(c, "blocked_secret")
            dropped = []
            for j, n in enumerate(notes):
                v = verdict.get(len(cited) + j)
                keep = (v and v["verdict"] == "keep") or n.get("origin") == "user_said" or n.get("explicit")  # 用户明说的模型不能丢，只能用户删
                (verified_notes if keep else dropped).append(n)
            with self.db.write() as cx:
                memory_source.transition_many(self.db, [n["claim_id"] for n in verified_notes], "queued", c=cx, frm=("pending",), via="consolidate.verify")
                memory_source.transition_many(self.db, [n["claim_id"] for n in dropped], "dropped", c=cx, frm=("pending",), via="consolidate.verify")
        # apply_claims（代码）：相似的强化旧条，其余进 claims 表 + 追加日记。他说的排进归并（queued）；只有一份材料的留在条目库（demoted），不排
        fresh, reinforced, bumped, stale = [], list(reinforce_ids), {}, 0  # bumped：{被印证的旧条 id: (旧条, 这次印证它的新抽出条)}
        reinforced_topics: dict[str, str] = {}
        respoken = list(reinforce_ids)  # 他在聊天里又说起的旧条：不在常用页的重新排进归并（_resurface）
        sup_text = dict(valid_ids)
        thr = pol("dedup.similarity", 0.88)
        for c in kept:
            c["target"] = c.get("target") if c.get("target") in TARGETS and c.get("kind") not in MEMORY_ONLY_KINDS else "memory"
            sup = (c.get("supersedes") or "").strip()
            # 用户明说 / 确认过的不让模型取代；只有他在聊天里亲口更正（correction 带原话）才行
            by_user = c["kind"] == "correction" and infer.is_intent(c["origin"]) and bool(c.get("quote"))
            c["supersedes"] = sup if sup in valid_ids and (by_user or not self._user_owned(sup)) else None
            if not c["supersedes"] and c["kind"] != "correction":
                same, sim = await self.nearest(c["text"], c["target"])
                if same and sim >= thr:
                    if infer.is_intent(c["origin"]) and not infer.is_intent(same.get("origin")):  # 他自己说了：聊天表述取代材料推测
                        c["supersedes"], sup_text[same["claim_id"]] = same["claim_id"], same["text"]
                        fresh.append(c)
                        continue
                    reinforced.append(same["claim_id"])
                    topic = provenance.normalize_claim_fields(None, c.get("topic"))[1]
                    if topic:
                        reinforced_topics.setdefault(same["claim_id"], topic)
                    mark(c, "extracted")  # 同一件事已经是一条 claim 了：这个条目算落地
                    if infer.is_intent(c["origin"]):
                        respoken.append(same["claim_id"])
                    other = (same.get("origin") or "chat") != c["origin"] or (not infer.is_intent(c["origin"]) and same.get("source_ref") != c["source_ref"])
                    if other:  # 另一个来源（另一类来源，或同类里的另一份材料）也这么说：多源一致（记一份证据，加把握，够条件升为确定：memory_review.support）
                        bumped.setdefault(same["claim_id"], (same, []))[1].append(c)
                    continue
            fresh.append(c)
        rivals = await write_off_loop(self._topic_rivals_map, fresh)

        with self.db.write() as cx:
            for cid in dict.fromkeys(reinforced):
                self.reinforce(cid, cx, topic=reinforced_topics.get(cid))
            for cid in dict.fromkeys(respoken):
                self._resurface(cx, cid)
            for same, by in bumped.values():
                for c in by:
                    self.app.memory_review.support(cx, same, c["source_ref"], c["origin"], c["observed_at"])
            for c in list(fresh):
                src = refs[c["source"].strip()]
                when = datetime.fromtimestamp(src["observed_at"], tz).strftime("%m-%d %H:%M" if infer.is_intent(c["origin"]) else "%Y-%m-%d")
                sup = c["supersedes"]
                c["supersedes_text"] = sup_text.get(sup, "") if sup else ""
                owed = c.get("owed_by") if c["kind"] == "commitment" else None
                if c["kind"] == "commitment" and owed not in ("familiar", "user"):
                    owed = "user"
                until = self.parse_until(c.get("valid_until"))  # 没给就不过期
                if not infer.is_intent(c["origin"]) and c["kind"] in ("state", "event") and until and until < now():  # 历史材料里早已过去的近况 / 事件：不当现在的记忆
                    fresh.remove(c)
                    mark(c, "dropped_judge")
                    stale += 1
                    continue
                status = "queued"
                c["claim_id"], c["owed_by"] = new_id("clm"), owed
                for o in rivals[id(c)]:  # 同主题、至少一边是推断（C0 §4.3 冲突）
                    act = infer.resolve_conflict(c, o)
                    if act == "coexist":
                        c["hypothesis"] = 1
                        cx.execute("UPDATE memory_claims SET hypothesis=1 WHERE claim_id=?", (o["claim_id"],))
                    elif act == "supersede_old":  # 不悄悄覆盖：留一条变化记录（原来记的是什么、被哪句取代）
                        memory_source.transition(self.db, o["claim_id"], "superseded", c=cx, via="consolidate.rival")
                        self.app.memory_review.change(cx, o, "superseded", c["text"], other=c["claim_id"])
                    elif act == "supersede_new":
                        status = "superseded"
                if status == "superseded":  # 同主题冲突里被旧条压住（supersede_new）：这条不写，处置态如实记
                    fresh.remove(c)
                    mark(c, "dropped_judge")
                if not infer.is_intent(c["origin"]) and self.app.memory_review.chat_shot(c["source_ref"], cx):  # 只在聊天截图里看到：把握压低、先当推断
                    cap = float(design.policy("memory").get("review.chat_shot_confidence", 0.3))
                    c["confidence"], c["hypothesis"] = min(float(c.get("confidence") or cap), cap), 1
                if status == "queued" and self.single_source(c):  # 只有一份材料：记住，先不排进归并
                    status = "demoted"
                # 来源分级（CORE-ARCH-3）：他亲口说 / 手机读到 / 他人临时未证实。他人地址、一次性信息、单纯推断的那一态
                # 不进长期记忆——落 demoted + 短到期日（条目留着当线索），MEMORY.md / USER.md 由下面的 batch 选不到它
                about, topic = provenance.normalize_claim_fields(c.get("about"), c.get("topic"), strict_about=True)
                claim_prov = provenance.classify(basis=(c.get("_prov") or {}).get("basis"), origin=c["origin"], explicit=0,
                                                 hypothesis=c.get("hypothesis"), about=about, observed_at=c.get("observed_at"))
                status, until = provenance.settle(claim_prov, status, until)
                prov = c.get("_prov") or {}
                if not memory_source.add_claim(self.db, {
                        "claim_id": c["claim_id"], "kind": c["kind"], "text": c["text"], "source": f"{src.get('message_id') or src['source_ref']} {when}",
                        "quote": c.get("quote", ""), "status": status, "run_id": wf.run_id, "created_at": now(), "supersedes_claim_id": sup,
                        "target": c["target"], "source_message_id": src.get("message_id"), "owed_by": owed, "valid_until": until,
                        "salience": int(c.get("salience") or 2), "sensitivity": sensitivity_of(f"{c['text']} {c.get('quote', '')}", c.get("sensitivity")),
                        "first_seen": now(), "reinforced_at": now(), "origin": c["origin"], "source_ref": c["source_ref"], "observed_at": c["observed_at"],
                        "hypothesis": int(c.get("hypothesis") or 0), "about": about, "topic": topic, "confidence": c["confidence"],
                        "basis": prov.get("basis"), "evidence": dumps(prov["evidence"]) if prov.get("evidence") else None,
                        "turn_ref": prov.get("turn_ref"), "provenance": claim_prov}, cx):
                    if c in fresh:  # 用户忘掉过的说法 / 密钥兜底拦下：这条不写，也不进日记
                        fresh.remove(c)
                        mark(c, "blocked_secret")
                    continue
                mark(c, "extracted")  # 写成了：这个条目一条 claim 落地
                if status != "superseded":
                    self.app.memory_review.first(cx, c)
                if sup:
                    memory_source.transition(self.db, sup, "superseded", c=cx, via="consolidate.supersede")
            # 条目处置态 + 水位和 claims 在同一个事务里（C3-06 / C3-07）：要么一起落，要么一起不落。
            # 修复前这里是整批 consolidated=1（被 judge / 密钥丢掉的也标成已整理），水位事务外另写一次（崩溃后重放会重复记）。
            self._write_item_states(cx, items, disp)
            self.db.kv_set_tx(cx, "memory.watermark", str(new_wm))
        # 核对过的已经在条目库里，算记住了：水位随 claims 一起推进了。并不并得进常用页是后面的事，那一步失败只留下待并入的条目（下轮先并）
        diary = [c for c in fresh] + [{"text": n["text"], "quote": n.get("quote"), "supersedes": n.get("supersedes_claim_id")}
                                      for n in verified_notes + [q for q in queued if q["status"] == "accepted" and not q.get("retries")]]
        diary = self.not_in_diary(diary)  # 压缩前已经记进今天日记的同一件事不再写第二遍
        if diary:
            self.append_diary([self.diary_line(c) + (f"（“{c['quote']}”）" if c.get("quote") else "") for c in diary], self.header("upkeep"))
        wf.code("apply_claims", {"kept": len(fresh), "reinforced": len(set(reinforced)), "multi_source": len(bumped), "stale": stale,
                                 "notes": len(verified_notes), "secret_dropped": secrets})
        batch = await write_off_loop(self.open_claims, ("accepted", "queued", "retry"))  # retry 在最前
        overdue = await write_off_loop(self.overdue_claims)
        # M-PIPE-13：MEMORY.md 里有日期已过的行（“进行中”的事件、承诺），没有新记忆也每天让 writer 过一次
        due_pass = not batch and await write_off_loop(self.overdue_due, overdue)
        if not batch and not due_pass:
            await self.areindex()
            return wf.end("no_claims", f"抽出 {len(claims)} 条，核实后 0 条新增，强化 {len(set(reinforced))} 条")
        # 这一段要写正文（下面 _reconcile 的提交段署名「memory: reconcile」）：先把前面几段排着的版本记完——upkeep、日记
        # 都是排队后在后台读盘提交的，排到这次写之后才跑就会把这次写下的内容记进它们那一版，这一版又成了空提交。
        # 位置放在取快照之前（而不是快照之后、写回之前）：快照到写回之间不留 await，能不能写只由提交段里的 CAS 判（docs/design/memory.md）。
        await self.ws.aflush()
        if due_pass:
            self.db.kv_set("memory.overdue_day", self.today())
            r = await self._reconcile(wf, [], "MEMORY.md")
            if r["outcome"] in ("applied", "no_edits"):
                self.expire(overdue)
            await self.areindex()
            return wf.end(r["outcome"], f"过期行整理：MEMORY.md {r['applied']} 处修改")
        mem = [c for c in batch if c["target"] == "memory"]
        usr = [c for c in batch if c["target"] == "user"]
        left = 0
        failed_steps = 0
        per = {"MEMORY.md": {"outcome": "no_edits", "applied": 0}, "USER.md": {"outcome": "no_edits", "applied": 0}}
        size = max(1, int(pol("pipeline.reconcile_batch", 12)))
        for whole, rel in ((mem, "MEMORY.md"), (usr, "USER.md")):
            # 分批并（G-D13-16）：一次只给写手 reconcile_batch 条，retry 和最旧的在前；一批没并成只影响这一批，后面的照常并。
            # 他说的和从材料看出来的分开成批、他说的先并：页面满了，程序只为他说的腾地方，材料来的不挤别的行（一次涌进大批材料不冲常用页）
            parts = ([c for c in whole if self.said(c)], [c for c in whole if not self.said(c)])
            groups = [(g[i:i + size], g is parts[0]) for g in parts for i in range(0, len(g), size)]
            for k, (group, room) in enumerate(groups):
                if not room and self._foreground_busy():  # 材料来的批是闲时的活：他正在聊就停，剩下的还排着，下次整理接着并
                    left += sum(len(g) for g, _ in groups[k:])
                    break
                # 每批都要自己排空：上一批并完之后 _place_boundaries / _drop_superseded_lines 又各排了一版（改的也是 MEMORY.md），
                # 只在进这一段时排一次不够——它们排到这一批写之后才跑，这一批的 commit 就又是空提交（同上面那句注释）。
                await self.ws.aflush()
                try:
                    r = await self._reconcile(wf, group, rel, room=room)
                except StepError:
                    # 写手或复核步骤未完成，本批未提交。和编辑校验失败共用同一次重试计数。
                    failed_steps += 1
                    r = {"outcome": "reconcile_step_failed", "applied": 0}
                agg = per[rel]
                agg["applied"] += r["applied"]
                if agg["outcome"] != "applied":
                    agg["outcome"] = r["outcome"]
                if r["outcome"] == "user_changed":  # 不算这批失败，不加重试次数；用户改过记忆，这一轮后面的批也不写
                    left += sum(len(g) for g, _ in groups[k:])
                    break
                if r["outcome"] in ("applied", "no_edits"):
                    if rel == "MEMORY.md":
                        self._place_boundaries(group)
                    missed = self._explicit_missing(group, rel)  # 用户明说"记住"的却没写进文件：不算并入，下轮重试（单写手不能静默丢）
                    if missed:
                        left += self._fail(missed, "explicit_not_written")
                        group = [c for c in group if c not in missed]
                    skipped = self._not_written(group, rel)  # 写手按时效没写进去的：不标已记住
                    group = [c for c in group if c not in skipped]
                    self._merged(group)
                    self._demote(skipped, "not_written")
                    self._drop_superseded_lines(group, rel)
                    if rel == "MEMORY.md":
                        self.db.kv_set("memory.overdue_day", self.today())
                        self.expire(overdue + [c for c in group if c["kind"] in ("event", "commitment") and c.get("valid_until") and c["valid_until"] < now()])
                else:
                    left += self._fail(group, r["outcome"])
        m, u = per["MEMORY.md"], per["USER.md"]
        result = dict(m)
        if usr:
            result = {"outcome": m["outcome"] if m["outcome"] == "applied" else u["outcome"], "applied": m["applied"], "user_applied": u["applied"]}
        if failed_steps:
            result["outcome"] = "reconcile_step_failed"
        await self.areindex()
        app.bus.emit(MEMORY_UPDATED, {"run_id": wf.run_id, "claims": len(batch), **result})
        return wf.end(result["outcome"], f"处理 {len(batch)} 条，MEMORY.md {result['applied']} 处修改，USER.md {result.get('user_applied', 0)} 处修改"
                      + (f"，{failed_steps} 批整理步骤失败" if failed_steps else "") + (f"，{left} 条下轮重试" if left else ""),
                      status="failed" if failed_steps else "succeeded")

    def reconcile_line(self, c: dict) -> str:
        """给 reconcile 看的一条：kind、到期日（已过的写“N 天前已过”）、承诺归属、敏感。括号提示按实例语言出。"""
        mk = self.marks()
        bits = [f"- [{c['kind']}] {c['text']}"]
        if c.get("valid_until"):
            days = self.days_past(c["valid_until"])
            bits.append(mk["overdue"].format(days) if days > 0 else mk["until"].format(datetime.fromtimestamp(c["valid_until"], self.tz).strftime("%Y-%m-%d")))
        if c.get("owed_by"):
            bits.append(mk["owed_familiar"] if c["owed_by"] == "familiar" else mk["owed_user"])
        if c.get("sensitivity") == "sensitive":
            bits.append(mk["sensitive"])
        return "".join(bits)

    def days_past(self, ts: float) -> int:
        """到期日已经过去几天（按本地日期算；今天到期 = 0，还没到 = 负数）。"""
        return (datetime.now(self.tz).date() - datetime.fromtimestamp(ts, self.tz).date()).days

    def overdue_claims(self) -> list[dict]:
        """已并进文件、到期日已过的 event / commitment（M-PIPE-13）：还 kept，等 writer 改成过去时或移出“进行中”。"""
        return self.db.all("SELECT claim_id, kind, text, valid_until FROM memory_claims WHERE status='kept' AND kind IN ('event','commitment')"
                           " AND target='memory' AND valid_until IS NOT NULL AND valid_until<?", (now(),))

    def mark_overdue(self, lines: list[str], overdue: list[dict]) -> tuple[str, int]:
        """编号快照，日期已过的行后面标“（N 天前已过）”：行末“到 YYYY-MM-DD”已过的，或对得上一条已过期 event / commitment 的。返回 (快照, 标了几行)。"""
        mk, today = self.marks(), datetime.now(self.tz).date()
        thr = pol("decay.line_similarity", 0.6)
        out, n = [], 0
        for i, ln in enumerate(lines, 1):
            days = 0
            m = _UNTIL.search(ln)
            if m:
                days = (today - datetime.strptime(m.group(1), "%Y-%m-%d").date()).days
            elif ln.strip().startswith("- ") and overdue:
                best = max(overdue, key=lambda c: text_similarity(c["text"], ln.strip()[2:]))
                if text_similarity(best["text"], ln.strip()[2:]) >= thr:
                    days = self.days_past(best["valid_until"])
            if days > 0:
                n += 1
            out.append(f"{i:>3}| {ln}" + (mk["overdue"].format(days) if days > 0 else ""))
        return "\n".join(out), n

    def _line_facts(self, lines: list[str]) -> str:
        """给写手看的每行情况（事实，不是规则）：对得上已并入条目的行，多久没提到、是他说的还是从材料看到的、他明说要记或改过没有。
        哪些行过时了、该不该挪出常用页由写手定；这里不按天数替它决定。对不上条目的行（他亲手写的）不列。"""
        rows = self.db.all("SELECT text, origin, explicit, COALESCE(reinforced_at, merged_at, first_seen, created_at) AS at FROM memory_claims"
                           " WHERE status='kept' AND target='memory' AND text!=''")
        if not rows:
            return ""
        mk, thr, today = self.marks(), pol("pipeline.merged_overlap", 0.3), datetime.now(self.tz).date()
        grams = [(r, line_bigrams(r["text"])) for r in rows]
        out = []
        for i, ln in enumerate(lines, 1):
            s = ln.strip()
            if not s.startswith(("- ", "* ", "+ ")):
                continue
            lb = line_bigrams(s.lstrip("-*+ "))
            best, score = max(((r, set_overlap(g, lb)) for r, g in grams), key=lambda x: x[1])
            if score < thr:
                continue
            days = (today - datetime.fromtimestamp(best["at"] or now(), self.tz).date()).days
            bits = [mk["ago"].format(days) if days > 0 else mk["ago0"], mk["said"] if infer.is_intent(best["origin"]) else mk["seen"]]
            if best["origin"] == "user_said" or best["explicit"]:
                bits.append(mk["owned"])
            out.append(f"{i:>3}: {mk['sep'].join(bits)}")
        return "\n".join([mk["facts_head"], *out]) if out else ""

    async def _reconcile(self, wf: Workflow, kept: list[dict], rel: str, room: bool = True) -> dict:
        """MEMORY.md 或 USER.md 的行级整理（逆向 E5 reconciliation_context 钉的是 MEMORY.md 或 USER.md）：
        编号快照 + hash → writer 提有界编辑 → 代码校验 → 不合规时带问题清单修一次（M-PIPE-8）→ 四视角审 → 必要时保全复核 → hash 未变才写。"""
        profile = rel == "USER.md"
        p = "user_" if profile else ""
        title = "# USER" if profile else "# MEMORY"
        budget = pol("retention.user_md_bytes", 3000) if profile else pol("retention.memory_md_bytes", MEMORY_BUDGET)
        step = "steps/memory_reconcile_user" if profile else "steps/memory_reconcile"
        snap = self.ws.read(rel) or f"{title}\n"
        secs = None if profile else section_names(self.lang())
        lines, _ = numbered(snap)
        num, n_overdue = self.mark_overdue(lines, [] if profile else self.overdue_claims())
        if not profile and (facts := self._line_facts(lines)):
            num = f"{num}\n\n{facts}"
        h = mc.text_hash(snap)  # 提交段核对用的是这个 sha256（memory.text_hash 是给人看的短号，不能混用）
        claims_txt = "\n".join(self.reconcile_line(c) for c in kept) or ("（无）" if self.lang() != "en" else "(none)")
        mk = self.marks()
        vars_ = dict(budget=budget, memory_md_bytes=budget, section_titles="、".join(f"## {x}" for x in secs or []), hash=h, numbered=num, claims=claims_txt,
                     today=self.today(), until_mark=mk["until_tpl"], overdue_mark=mk["overdue_tpl"], decay_days=pol("decay.days", 60), lang_name=mk["lang"])
        wf.code(f"{p}reconciliation_context", {"hash": h, "lines": len(lines), "overdue_lines": n_overdue})
        edit_schema = obj({"op": {"type": "string", "enum": ["replace", "insert_after", "delete"]}, "line": {"type": "integer"}, "text": S}, ["op", "line"])
        schema = obj({"edits": {"type": "array", "items": edit_schema, "maxItems": pol("pipeline.max_edits", 20)}})
        rec = await wf.model(f"{p}reconcile", role="memory_writer", llm_kind="memory.consolidate", allow_no_change=True, schema=schema,
                             task=prompts.render(step, **vars_, repair=""))
        if rec.get("outcome") == NO_CHANGE or not rec.get("edits"):
            return {"outcome": "no_edits", "applied": 0}
        raw = rec["edits"]
        edits, probs = check_edits(lines, raw, budget, title, profile, secs)
        wf.code(f"{p}verify_reconciliation", {"valid": len(edits), "problems": probs})
        for _ in range(max(0, pol("pipeline.repair_rounds", 1))):
            if not probs:
                break
            plan = "\n".join(f"{i}. {e.get('op')} line {e.get('line')}: {e.get('text', '')}" for i, e in enumerate(raw))
            fix = prompts.render("steps/memory_reconcile_repair", plan=plan, problems="\n".join(f"- {x}" for x in probs))
            rr = await wf.model(f"{p}repair", role="memory_writer", llm_kind="memory.consolidate", allow_no_change=True, schema=schema,
                                task=prompts.render(step, **vars_, repair=fix))
            if rr.get("outcome") == NO_CHANGE or not rr.get("edits"):
                break
            raw = rr["edits"]
            edits, probs = check_edits(lines, raw, budget, title, profile, secs)
            wf.code(f"{p}verify_repair", {"valid": len(edits), "problems": probs})
        if not edits and any(x.startswith(OVER_BUDGET) for x in probs):  # 修过还超预算：不整批放弃，合规的编辑先留着，审完再腾地方（_make_room）
            edits, _ = check_edits(lines, raw, 0, title, profile, secs)
        if not edits:
            return {"outcome": "edits_invalid" if probs else "no_edits", "applied": 0}
        review_schema = obj({"reviews": {"type": "array", "items": obj({"index": {"type": "integer"}, "approve": {"type": "boolean"}, "reason": S}, ["index", "approve"])}})
        show = "\n".join(f"{e['index']}. {e['op']} line {e['line']}: {e.get('text', '')}" for e in edits)
        rv = await wf.model(f"{p}review", role="memory_judge", llm_kind="memory.judge", kind="judge", schema=review_schema,
                            task=prompts.render("steps/memory_review", file=rel, numbered=num, claims=claims_txt, edits=show, today=vars_["today"], overdue_mark=vars_["overdue_mark"]))
        ok = {r["index"] for r in rv.get("reviews", []) if r.get("approve")}
        edits = [e for e in edits if e["index"] in ok]
        changes = sum(1 for e in edits if e["op"] in ("replace", "delete"))
        if edits and changes >= max(1, (len(lines) - changes) * pol("pipeline.preservation_ratio", 1.0)):
            # 改动≥保留：再做一次保全复核（逆向 E5）
            pv = await wf.model(f"{p}preservation_review", role="memory_judge", llm_kind="memory.judge", kind="judge", schema=review_schema,
                                task=prompts.render("steps/memory_review", file=rel, numbered=num, claims=claims_txt, today=vars_["today"], overdue_mark=vars_["overdue_mark"],
                                                    edits="（这次只从 preservation 视角审）\n" + "\n".join(f"{e['index']}. {e['op']} line {e['line']}: {e.get('text', '')}" for e in edits)))
            ok2 = {r["index"] for r in pv.get("reviews", []) if r.get("approve")}
            edits = [e for e in edits if e["index"] in ok2]
        if not edits:
            return {"outcome": "edits_rejected", "applied": 0}
        if len(apply_edits(lines, edits).encode()) > budget:
            edits, made = self._make_room(lines, edits, budget, rel, move=room)
            wf.code(f"{p}make_room", {"budget": budget, **made})
            if not edits:  # 材料来的这一批放不下：不算失败、不重试，这几条留在条目库里
                return {"outcome": "edits_invalid" if room else "no_edits", "applied": 0}
        demoted = [lines[e["line"] - 1] for e in edits if e["op"] in ("replace", "delete") and lines[e["line"] - 1].strip()]
        if profile:  # 标签行改值不算移出；只把被删掉的“在意的事”行先进日记
            demoted = [lines[e["line"] - 1] for e in edits if e["op"] == "delete" and lines[e["line"] - 1].strip()]
        new_md = apply_edits(lines, edits)
        files: list[mc.FileIntent] = []
        if demoted:  # 日记和被删的行同在一笔：崩在中间也不会多记一次日记
            files.append(self.diary_intent([f"- {ln.strip().lstrip('- ').strip()}" for ln in demoted],
                                           self.header("demoted_user" if profile else "demoted"))[1])
        # 快照 hash 就是这个快照的版本号：核 hash、核要并的条目前态，和写在同一段里做完（段内没有 await，用户保存插不进来）。
        # 不成立就整笔作废、一个字节不落——不再「先 await 记版本、再按旧快照整份覆写」。
        files.append(mc.FileIntent(rel, after=new_md, expect_hash=h))
        done = await mc.acommit(self.app, mc.Change(why=f"reconcile {rel}", files=files,
                                                    claims={c["claim_id"]: OPEN for c in kept},
                                                    msg=f"memory: reconcile {rel} {len(edits)} edits"))
        # 要并的条目这期间被删 / 忘 / 撤回了 = 用户改过记忆：对外仍叫 user_changed（_consolidate 据此不记重试、这一轮后面的批也不写）
        outcome = "user_changed" if done.outcome == "claim_changed" else done.outcome
        if not done.ok:
            wf.code(f"{p}apply", {"error": outcome}, status="failed")
            return {"outcome": outcome, "applied": 0}
        if done.outcome == "applied":
            await mc.arecord(self.app, done, f"memory: reconcile {rel} {len(edits)} edits")
        self._squeezed(rel, demoted)
        await self.areindex()
        wf.code(f"{p}apply", {"applied": len(edits), "demoted": len(demoted), "bytes": len(new_md.encode())})
        return {"outcome": "applied", "applied": len(edits)}


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（forget_run，全文索引 memory_fts 的属主）：索引里存的是整段原文（条目、结论、文件分块），不能等 reindex 才消失——
    reindex 可能还没跑、在后台没跑完、进程重启后没重放，这段时间里搜得到、库文件里也读得到。所以遗忘当下就在这里把：
    ① 文字命中的行（任何种类，含文件分块）、② 源已经没了的条目 / 结论行（条目被删、结论遗忘后正文清空 / 不再进索引；和 reindex 的判断一致）、
    ③ 忘掉的人物页的分块 删掉；memory_fts 开了 secure-delete，删行当下词项就从索引段里清掉，不再记整表重建的账。reindex 之后会按新的源把还该有的补回来。
    不计入遗忘结果的层数（索引是副本，不是用户看得见的一类数据）。备份包副本上同样清，并整理索引（副本里不能留旧段）。"""
    d = scope.conn(app, cx)
    if not d.has("memory_fts"):
        return {}
    v3 = set(_FTS_V3_COLS) <= d.cols("memory_fts")
    cols = "ref, kind, text, topic" if v3 else "ref, kind, text"
    rows: dict[int, tuple] = {}

    def collect(r: dict) -> None:
        if v3:
            rows[r["_rid"]] = (r["_rid"], r["ref"], r["kind"], r["text"], r.get("topic"))
        else:
            rows[r["_rid"]] = (r["_rid"], r["ref"], r["kind"], r["text"])

    if scope.matching:
        fts_cols = ("text", "topic") if v3 else ("text",)
        for r in scope.hit_rows(d, "memory_fts", fts_cols, extra=("ref", "kind")):
            collect(r)

    def include(where: str, args: tuple = ()) -> None:
        for r in d.all(f"SELECT rowid AS _rid, {cols} FROM memory_fts WHERE {where}", args):
            collect(r)

    for slug in scope.people:
        include("instr(ref, ?)=1", (f"memory/people/{slug}.md#",))
    if d.has("memory_items") and d.has("memory_claims"):
        item_cols = d.cols("memory_items")
        if "consolidation_state" in item_cols:
            live_items = ("SELECT item_id FROM memory_items WHERE consolidation_state NOT IN ('blocked_secret','dropped_judge')"
                          " AND COALESCE(text,'')<>''")
        else:
            live_items = "SELECT item_id FROM memory_items WHERE COALESCE(text,'')<>''"
        statuses = INDEXED + OLD_STATUSES
        marks = ",".join("?" * len(statuses))
        include(f"kind='item' AND ref NOT IN ({live_items})")
        include(f"kind='claim' AND ref NOT IN (SELECT claim_id FROM memory_claims WHERE status IN ({marks}) AND COALESCE(text,'')<>'')", statuses)
    if not rows:
        return {}
    deleted = 0
    del_sql = ("DELETE FROM memory_fts WHERE rowid=? AND ref IS ? AND kind IS ? AND text IS ? AND topic IS ?" if v3
               else "DELETE FROM memory_fts WHERE rowid=? AND ref IS ? AND kind IS ? AND text IS ?")
    for part in scope.chunks(rows.values()):
        with d.write() as c:
            # 扫描和清理之间可能发生重建。即使 rowid 被复用，也不能误删新条目。
            deleted += c.executemany(del_sql, part).rowcount
    if cx is not None:
        with d.write() as c:
            c.execute("INSERT INTO memory_fts(memory_fts) VALUES('optimize')")
    scope.result["index_rows"] = deleted
    return {}


def services() -> list:
    from . import memory_ops
    from ..base.lifecycle import Service

    return [Service("memory.commit_recover", "U10-memory", "recover", lambda app, ctx: mc.recover(app), after=("workspace.init",)),
            Service("memory.reindex", "U10-memory", "recover", "memory.reindex", after=("memory.commit_recover",)),
            Service("memory.ops_close", "U10-memory", "recover", stop=lambda app, ctx: memory_ops.close(app), after=("db.close",), stop_timeout_s=6.0)]
