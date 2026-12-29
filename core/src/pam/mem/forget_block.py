# 遗忘的「不再记的话题」清单：一张表 forget_block（用户确认过要忘掉的说法，建表在 store/db.py）。
# 只做两件事：遗忘执行时按它删现有数据（forget.execute），以及作为一句事实交给写记忆的那几步模型自己遵守（{{no_record}}）；不在写入处拦截。
# 用法：add(c, terms, label=…)；remove(c, terms)；view(src) 给记忆页；term_hit 是删存量时的匹配。src：写事务里的连接，或 app.db。
from __future__ import annotations

import functools
import json
import logging
import re
import sqlite3

from ..store.db import missing_table, now

log = logging.getLogger("pam.forget_block")

_COLS = ("term", "label", "exclude", "created_at")


def phrases(queries) -> list[str]:
    """每个说法是一个完整的匹配单位，只有不同说法之间才是「或」。"""
    return list(dict.fromkeys(q.strip().lower() for q in queries if isinstance(q, str) and q.strip()))


@functools.lru_cache(maxsize=4096)
def _term_re(t: str) -> "re.Pattern[str]":
    pre = r"(?<![a-z0-9])" if re.match(r"[a-z0-9]", t) else ""
    post = r"(?:'s|s|es)?(?![a-z0-9])" if re.search(r"[a-z0-9]$", t) else ""
    return re.compile(pre + re.escape(t) + post)


def term_hit(text: str, terms: list[str], exclude: tuple | list = ()) -> bool:
    """遗忘匹配：exclude 里的名字（别人的、更长的名字）先遮掉；字母数字开头 / 结尾的说法按词边界匹配
    （“ann” 不中 “annual”“joanne”，可带 's / s / es），中文仍按子串。
    说法逐个比：先看 t 是不是（小写后的）文字的子串——正则必含这一段字面，不含必不中——再用编译缓存过的正则确认词边界。"""
    low = (text or "").lower()
    for x in exclude:
        low = low.replace(x, "\0")
    for t in terms:
        if t and t in low and _term_re(t).search(low):
            return True
    return False


def term_spans(text: str, terms: list[str] | tuple[str, ...], exclude: tuple | list = ()) -> list[tuple[int, int]]:
    """完整原文里每条遗忘说法命中的字符区间（与 term_hit 同一词边界 / exclude 遮名口径）。
    供按句清洗时先把跨标点的组合说法定位到原文，再整段去掉它覆盖的句子；不会先拆句再逐片判。"""
    low = (text or "").lower()
    if not low:
        return []
    masked = [False] * len(low)
    for x in exclude:
        if not x:
            continue
        start = 0
        while (i := low.find(x, start)) >= 0:
            for j in range(i, i + len(x)):
                masked[j] = True
            start = i + 1
    out: list[tuple[int, int]] = []
    for t in terms:
        if not t or t not in low:
            continue
        for m in _term_re(t).finditer(low):
            if not any(masked[m.start():m.end()]):
                out.append((m.start(), m.end()))
    return sorted(set(out))


def _rows(src) -> list[dict]:
    sql = "SELECT term, label, exclude, created_at FROM forget_block ORDER BY rowid"
    if isinstance(src, sqlite3.Connection):
        return [dict(zip(_COLS, tuple(r))) for r in src.execute(sql).fetchall()]
    return src.all(sql)


def _tombstones(src) -> tuple[list[str], list[tuple[str, float]]]:
    """墓碑里的说法（块4）：读侧围栏跟着墓碑走——忘掉一次以后，哪怕重建索引又把行写了回来、或者旧备份把它带了回来，
    出口这一道也不放它过去。返回两份：（还在屏蔽的说法, [(解禁过的说法, 解禁时刻)]）——解禁过的只挡解禁之前记下的内容（A17-001）。
    墓碑表还没有（老库 / 换库中间态）时算空。"""
    sql = "SELECT term, released_at FROM forget_tombstones WHERE kind='term' AND term<>''"
    try:
        rows = src.execute(sql).fetchall() if isinstance(src, sqlite3.Connection) else src.all(sql)
    except sqlite3.Error as e:
        if missing_table(e):
            return [], []
        raise
    live: list[str] = []
    released: list[tuple[str, float]] = []
    for r in rows:
        term, at = (r[0], r[1]) if not isinstance(r, dict) else (r.get("term"), r.get("released_at"))
        if not isinstance(term, str) or len(term) < 2:
            continue
        if at is None:
            live.append(term)
        else:
            released.append((term, float(at)))
    return live, released


def _block_rules(src) -> tuple[list[str], tuple[str, ...]]:
    """禁用表本身（记忆页能看到、能解除的那一份）：说法 + 要遮掉的名字。"""
    rows = _rows(src)
    exclude: set[str] = set()
    for r in rows:
        try:
            exclude |= {str(x) for x in json.loads(r["exclude"] or "[]") if x}
        except ValueError:
            continue
    return [r["term"] for r in rows], tuple(sorted(exclude, key=len, reverse=True))


def _rules(src) -> tuple[list[str], tuple[str, ...]]:
    """遗忘要挡的说法 + 要遮掉的名字：禁用表（他说过别记 / 忘掉的说法的原文）+ 墓碑（已经删过一次的说法）。
    读侧（memory.search_many 的出口围栏、写记忆那几步的事实）都读这一份：墓碑是不可逆的删除记录，
    所以重建索引 / 恢复旧备份把内容带回来时，出口这一道仍然挡着（解除话题只管「以后可以再记」，不代表删掉的东西回来）。"""
    terms, exclude, _ = snapshot(src)  # 解禁过的墓碑不在这一份里：它们只挡解禁之前记下的内容，见 fence_hit
    return terms, exclude


def snapshot(src) -> tuple[list[str], tuple[str, ...], list[tuple[str, float]]]:
    """一次只读快照：始终屏蔽的禁用说法/未解禁墓碑、排除词、以及带解禁时刻的墓碑。
    给读侧围栏按同一份策略判多句用，避免每句重查数据库或二次吞错。"""
    terms, exclude = _block_rules(src)
    live, released = _tombstones(src)
    terms = terms + [t for t in live if t not in terms]
    return terms, exclude, released


def rules(src) -> tuple[list[str], tuple[str, ...]]:
    """读侧围栏用（memory.visible_claims / search 的出口围栏）：全部说法（只留 ≥2 字的，单字太容易误伤）+ 要遮掉的名字（别人的、更长的名字）。
    这一份不带时间：解禁过的墓碑说法不在里面——它们还挡着解禁之前记下的内容，那一层在 fence_hit 里按 created_at 判。"""
    terms, exclude = _rules(src)
    return [t for t in terms if len(t) >= 2], exclude


def fence_hit(src, text: str, at: float | None = None) -> bool:
    """读侧围栏的逐行判定（memory.fenced → 每轮注入的 4 路固定要点）：这一行内容该不该被挡。比 rules() 多一层时间（A17-001）：
    ① 禁用表里的说法、还在屏蔽的墓碑说法 → 挡任何内容（他说过别记的、删过一次还没解禁的）；
    ② 解禁过的墓碑说法 → 只挡解禁之前记下的内容（at <= released_at）：解除话题只是「以后可以再记」，
       旧备份 / 重建索引把那条带回来时它仍然是删过一次的东西；之后新记下的说法放行。
    at 不知道（老行没有 created_at）按「解禁之前」算，也就是照挡。"""
    terms, exclude, released = snapshot(src)
    if released:
        terms = terms + [t for t, when in released if at is None or at <= when]
    return term_hit(text, terms, exclude)


def add(c: sqlite3.Connection, terms, *, label: str, exclude=(), at: float | None = None) -> list[str]:
    """说法写进禁用表（c 是写事务连接）。同一个说法再说一次：归到这次的话题下。label 为空的行只拿来挡、不出现在记忆页（记忆页逐条删除写的整行文字）。"""
    new = phrases(terms)
    short = [t for t in new if len(t) < 2]
    if short:  # 写入即拒：单字挡不住任何东西（「我」「的」会把整句话都算命中），忘掉的边界也就不成立了
        raise ValueError(f"遗忘说法至少两个字：{short}")
    ex = json.dumps(sorted({str(x).strip().lower() for x in exclude or () if str(x or "").strip()}), ensure_ascii=False)
    t = now() if at is None else at
    for term in new:
        c.execute("INSERT INTO forget_block(term, label, exclude, created_at) VALUES(?,?,?,?)"
                  " ON CONFLICT(term) DO UPDATE SET label=excluded.label, exclude=excluded.exclude", (term, label or "", ex, t))
    return new


def remove(c: sqlite3.Connection, terms) -> None:
    drop = [str(t).strip().lower() for t in terms if str(t or "").strip()]
    for k in range(0, len(drop), 500):
        part = drop[k:k + 500]
        c.execute(f"DELETE FROM forget_block WHERE term IN ({','.join('?' * len(part))})", part)


def reapply(app) -> list[str]:
    """恢复备份 / 导入导出包之后：包里可能还带着已经忘掉的内容。禁用表在换库时已和包里的取并集（隐私表），
    这里按表里全部说法跑一遍现有的 Forget.execute（复用删除钩子，不另做机制）。备份包本身不再重写。返回跑过的说法。
    顺带把包里的记忆文件扫一遍密钥兜底（M-08 登记表里的 data.restore）：包里是别处（或升级前）写下的内容，本地写入面一道都没过；
    命中的值换成占位再落盘，说话的那部分留着。这一步不新增机制，只是同一个判定多一个读它的地方。"""
    terms, _ = _rules(app.db)
    forget = getattr(app, "forget", None)
    if terms and forget is not None:
        forget.execute(terms)
    if forget is not None and hasattr(forget, "tombstone_replay"):
        try:  # 按墓碑回放：包里带回来的已忘条目（编号精确）和说法（≥2 字）再清一遍，恢复旧备份不会让它们复活
            forget.tombstone_replay()
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 回放失败不挡恢复本身：墓碑还在，下一次遗忘 / 恢复会再回放
            log.exception("换库后按墓碑回放失败：墓碑留着，下次再回放")
    from .memory_guard import sweep_workspace

    try:
        swept = sweep_workspace(app, surface="data.restore")
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # best-effort: 换库收尾的兜底扫描不挡恢复，下次换库再扫
        log.warning("换库后的密钥兜底没扫完", exc_info=True)
        swept = {}
    if swept.get("scrubbed"):
        log.warning("换库恢复：记忆文件里有 %d 处命中密钥兜底，已换成占位（%d 个文件）", swept["scrubbed"], swept["files"])
    return terms


def union_topics(topics: list[dict]) -> list[dict]:
    """老格式 kv「不再记的话题」两份并成一份：同名的并成一条（说法取并集，日期留有的那个）。"""
    out: dict[str, dict] = {}
    for t in topics:
        cur = out.setdefault(t["label"], {"label": t["label"], "terms": [], "at": None})
        cur["terms"] = list(dict.fromkeys(cur["terms"] + [str(x) for x in t.get("terms") or [] if x]))
        cur["at"] = cur["at"] or t.get("at")
    return list(out.values())


def view(src) -> dict:
    """记忆页「不再记的话题」用：terms / exclude 是全部规则；topics 按话题一条（label、它下面的说法、at 毫秒，迁移来的老数据没有日期为 None）。"""
    rows = _rows(src)
    terms, exclude = _block_rules(src)  # 记忆页只管禁用表：墓碑不进这一份（解除话题之后不该再显示在这里）
    topics: dict[str, dict] = {}
    for r in rows:
        if not r["label"]:
            continue
        cur = topics.setdefault(r["label"], {"label": r["label"], "terms": [], "at": int(float(r["created_at"] or 0) * 1000) or None})
        cur["terms"].append(r["term"])
    return {"terms": terms, "exclude": list(exclude), "topics": list(topics.values())}
