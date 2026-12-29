# 人多的时候（docs/design/relationships.md「人多的时候」）：按人计数、名单分页、同一个人合并 / 拆开、存量闲时重写。页还是 relationships.py 管，这里只放它周围的事。
# 两张表（模块自己建，不动库版本）：
#   people_seen 一行 = 一个名字在一类来源里出现了几次、最近一次什么时候（kind：call 通话 / sms 短信 / contact 通讯录 / chat 聊天消息（place = 群名，私聊是空串）
#     / other 别的来源 / said 他自己在对话里提到）。名字存归一化后的（key()），从 observations.entities 和 messages 一批批数出来，游标在 kv。
#     是从别的表算出来的：按设备 / 按来源删数据后整表重数（recount）。
#   people_same 一行 = 两页是不是同一个人：ask 写手拿不准、等他确认（记忆页上问，不推送）/ merged a 并进了 b（page 存 a 并掉前的整页，拆开时放回去）
#     / apart 他说不是同一个人（之后不合并、不再问）。
# 谁来定：程序给事实（每个人从哪些来源来、出现在哪些群里、和哪些项目一起被提到），归到哪个圈子、是不是同一个人由写手那一步定（不新增调用）；
#   排序只看事实：最近一次来往 → 来往条数 → 他提到的次数 → 亲近度 → 名字。
# 总开关 people_graph：关了不计数、不给写手事实、不记「是不是同一个人」、不做存量重写；读出来没有计数（按页上的日期排）。他自己点的合并 / 拆开不受开关管。
# 用法：install(app)；page(rs, "home")；merge_pages(rs, src, dst)；split_pages(rs, pair_id)；await idle_step(rs)（relationships.run 定时跑完顺带调）。
from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import unicodedata
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..base import design, jsonx
from ..conf import switches
from ..store.db import dumps, missing_table, new_id, now
from ..store.events import PEOPLE_UPDATED
from . import memory_commit as mc

if TYPE_CHECKING:
    from ..app import App
    from .relationships import Relationships

log = logging.getLogger("pam.people_graph")
FEATURE = "people_graph"
SCHEMA = [
    """CREATE TABLE IF NOT EXISTS people_seen (
  name TEXT NOT NULL, kind TEXT NOT NULL, place TEXT NOT NULL DEFAULT '', n INTEGER NOT NULL DEFAULT 0, last_at REAL,
  PRIMARY KEY(name, kind, place))""",
    """CREATE TABLE IF NOT EXISTS people_same (
  pair_id TEXT PRIMARY KEY, kind TEXT NOT NULL DEFAULT 'person', a TEXT NOT NULL, b TEXT NOT NULL, state TEXT NOT NULL, made_by TEXT NOT NULL DEFAULT 'model',
  reason TEXT NOT NULL DEFAULT '', page TEXT NOT NULL DEFAULT '', extra TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL, updated_at REAL NOT NULL)""",
]
KV_OBS, KV_MSG, KV_REDO = "people_graph.obs_rowid", "people_graph.msg_rowid", "people_graph.redo"
KV_OBS_AGENT = "people_graph.agent_obs_rowid"
CONTACT_KINDS = ("call", "sms", "chat", "other")  # 算「来往」的几类；通讯录里有、他自己提到另算
_VISIBLE = (f"role='user' AND COALESCE({jsonx.sql_meta('meta', '$.hidden')},0)=0 AND COALESCE({jsonx.sql_meta('meta', '$.origin')},'chat') IN ('chat','todo')")


def pol(key: str, default: Any) -> Any:
    return design.policy("relationships").get(key, default)


def on() -> bool:
    return switches.on(FEATURE)


def key(name: Any) -> str:
    """名字归一化：NFKC、小写、去空白。people_seen 按它存，页上的名字按它对。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(name or ""))).lower()


def install(app: "App") -> None:
    app.db.ensure(SCHEMA)


def _bump(app: "App") -> None:
    rs = getattr(app, "relationships", None)
    if rs is not None:
        rs.facts_ver += 1


# ---------- 按人计数 ----------
def count_obs(app: "App", limit: int) -> int:
    """从上次数到的地方接着读一批观察（pam.db 的 observations + agent_sessions.db 的 agent_observations），
    把里面出现的人名记进 people_seen。返回读了几行（少于 limit = 读到头了）。"""
    mn = int(pol("writer.touched_min_name_len", 2))
    agg: dict[tuple[str, str, str], list[float]] = {}
    total = 0
    cursors = [(app.db, "observations", KV_OBS)]
    adb = getattr(app, "agent_db", None)
    if adb is not None:
        cursors.append((adb, "agent_observations", KV_OBS_AGENT))
    updates: list[tuple[str, str]] = []
    for dbx, table, kv_key in cursors:
        rem = limit - total
        if rem <= 0:
            break
        if table == "agent_observations":
            cur = int(app.db.kv_get(KV_OBS_AGENT) or 0)
        else:
            cur = int(app.db.kv_get(KV_OBS) or 0)
        try:
            rows = dbx.all(f"SELECT rowid AS rid, kind, observed_at, entities FROM {table} WHERE rowid>? ORDER BY rowid LIMIT ?", (cur, rem))
        except sqlite3.OperationalError as e:
            if not missing_table(e):
                raise
            continue
        if not rows:
            continue
        total += len(rows)
        updates.append((kv_key, str(rows[-1]["rid"])))
        for r in rows:
            if '"person"' not in (r["entities"] or ""):
                continue
            try:
                ents = [e for e in json.loads(r["entities"]) if isinstance(e, dict)]
            except ValueError:
                continue
            chat = next((str(e.get("value") or "") for e in ents if e.get("type") == "chat"), "")
            kind = r["kind"] if r["kind"] in ("call", "sms", "contact") else ("chat" if chat else "other")
            for p in {key(e.get("value")) for e in ents if e.get("type") == "person"}:
                if len(p) < mn:
                    continue
                place = re.sub(r"\s+", " ", chat).strip()[:60] if kind == "chat" and key(chat) != p else ""
                a = agg.setdefault((p, kind, place), [0, 0.0])
                a[0] += 1
                a[1] = max(a[1], float(r["observed_at"] or 0))
    if not total:
        return 0
    with app.db.write() as c:
        if agg:
            c.executemany("INSERT INTO people_seen(name,kind,place,n,last_at) VALUES(?,?,?,?,?) ON CONFLICT(name,kind,place) DO UPDATE SET n=n+excluded.n,"
                          " last_at=MAX(COALESCE(last_at,0), excluded.last_at)", [(p, k, pl, int(v[0]), v[1]) for (p, k, pl), v in agg.items()])
        for kv_key, val in updates:
            app.db.kv_set_tx(c, kv_key, val)
    if agg:
        _bump(app)
    return total


def count_said(app: "App", names: dict[str, set[str]], limit: int) -> int:
    """他自己在对话里提到名单上的人几次（口径同 work_graph._said：系统插的、后台回合的输入不算）。名单上新出现的名字先把以前的补数一次
    （一次最多 count.new_names 个），再从上次数到的消息接着往后数一批。返回读了几条消息。"""
    cur = int(app.db.kv_get(KV_MSG) or 0)
    have = {r["name"] for r in app.db.all("SELECT name FROM people_seen WHERE kind='said'")}
    fresh = [k for k in sorted(names) if k not in have][: max(1, int(pol("count.new_names", 40)))]
    base = []
    for k in fresh:
        raws = sorted(names[k])[:4]
        r = app.db.one(f"SELECT COUNT(*) AS n, MAX(created_at) AS t FROM messages WHERE rowid<=? AND {_VISIBLE} AND ("
                       + " OR ".join("instr(content, ?)>0" for _ in raws) + ")", (cur, *raws)) if cur else None
        base.append((k, int((r or {}).get("n") or 0), (r or {}).get("t")))
    counted = have | set(fresh)
    rows = app.db.all(f"SELECT rowid AS rid, content, created_at FROM messages WHERE rowid>? AND {_VISIBLE} ORDER BY rowid LIMIT ?", (cur, limit))
    agg: dict[str, list[float]] = {}
    for r in rows:
        text = r["content"] or ""
        for k in counted:
            if k in names and any(raw in text for raw in names[k]):
                a = agg.setdefault(k, [0, 0.0])
                a[0] += 1
                a[1] = max(a[1], float(r["created_at"] or 0))
    top = rows[-1]["rid"] if len(rows) >= limit else int((app.db.one("SELECT MAX(rowid) AS m FROM messages") or {}).get("m") or cur)
    with app.db.write() as c:
        c.executemany("INSERT OR IGNORE INTO people_seen(name,kind,place,n,last_at) VALUES(?,'said','',?,?)", base)
        c.executemany("UPDATE people_seen SET n=n+?, last_at=MAX(COALESCE(last_at,0), ?) WHERE name=? AND kind='said' AND place=''",
                      [(int(v[0]), v[1], k) for k, v in agg.items()])
        app.db.kv_set(KV_MSG, str(top))
    if base or agg:
        _bump(app)
    return len(rows)


def recount(app: "App") -> None:
    """按设备 / 按来源删了数据之后：计数是从那些数据算出来的，整表清掉从头再数（闲时一批批补回来）。"""
    try:
        with app.db.write() as c:
            c.execute("DELETE FROM people_seen")
            app.db.kv_del(KV_OBS)
            app.db.kv_del(KV_OBS_AGENT)
            app.db.kv_del(KV_MSG)
    except sqlite3.OperationalError as e:
        # 只有「表还没建」算没东西要清；清不掉时往上抛，删数据那一步报失败，计数不会继续按已删的数据显示
        if not missing_table(e):
            raise
        return
    _bump(app)


def _names(r: dict, alias: dict[str, list[str]]) -> list[str]:
    mn = int(pol("writer.touched_min_name_len", 2))
    out = [r["display_name"], r["nickname"], *alias.get(r["slug"], [])]
    return list(dict.fromkeys(n for n in out if n and len(n.strip()) >= mn and n != r["slug"]))


def stats(app: "App", people: list[dict], alias: dict[str, list[str]]) -> dict[str, dict]:
    """名单上每个人的计数：{slug: {call, sms, chat, other, said, contact, n 来往条数, at 最近一次来往（时间戳）, places [(群名, 条数)]}}。开关关着、表没建是空。"""
    if not on() or not people:
        return {}
    keys = {r["slug"]: {key(n) for n in _names(r, alias)} - {""} for r in people}
    allk = sorted(set().union(*keys.values()))
    seen: dict[str, list[dict]] = {}
    try:
        for i in range(0, len(allk), 400):
            part = allk[i:i + 400]
            for row in app.db.all(f"SELECT name, kind, place, n, last_at FROM people_seen WHERE name IN ({','.join('?' * len(part))})", part):
                seen.setdefault(row["name"], []).append(row)
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for slug, ks in keys.items():
        st: dict[str, Any] = {"call": 0, "sms": 0, "chat": 0, "other": 0, "said": 0, "contact": False, "n": 0, "at": 0.0, "places": {}}
        for row in (x for k in ks for x in seen.get(k, [])):
            if row["kind"] == "contact":
                st["contact"] = True
            elif row["kind"] == "said":
                st["said"] += row["n"]
            elif row["kind"] in CONTACT_KINDS:
                st[row["kind"]] += row["n"]
                if row["place"]:  # 群里的消息只当「在哪些群里出现」的事实，不算两个人之间的来往
                    st["places"][row["place"]] = st["places"].get(row["place"], 0) + row["n"]
                else:
                    st["n"] += row["n"]
                    st["at"] = max(st["at"], float(row["last_at"] or 0))
        st["places"] = sorted(st["places"].items(), key=lambda x: (-x[1], x[0]))
        out[slug] = st
    return out


def _projects(app: "App", raws: list[str]) -> list[str]:
    """他提到这个人的那些话里，同时提到了哪些项目（work_graph 的大事名字），提得多的在前。"""
    from . import work_graph

    if not raws or not work_graph.on():
        return []
    nodes = work_graph.snap(app).nodes
    if not nodes:
        return []
    raws = raws[:4]
    rows = app.db.all(f"SELECT content FROM messages WHERE {_VISIBLE} AND (" + " OR ".join("instr(content, ?)>0" for _ in raws)
                      + ") ORDER BY created_at DESC LIMIT ?", (*raws, int(pol("facts.project_messages", 200))))
    cnt = {}
    for n in nodes.values():
        names = [x for x in [n["name"], *n["aliases"]] if x]
        hits = sum(1 for r in rows if any(x in (r["content"] or "") for x in names))
        if hits:
            cnt[n["name"]] = hits
    return [k for k, _ in sorted(cnt.items(), key=lambda x: (-x[1], x[0]))][: int(pol("facts.max_items", 6))]


def facts_text(rs: "Relationships", rows: list[dict]) -> str:
    """给写手的事实（steps/rel_pages 的 {{facts}}）：这次附了整页的每个人，从哪些来源来、出现在哪些群里、他提到几次、和哪些项目一起被提到。
    只摆查到的数，不下结论；什么都没查到的人不出一行。"""
    app = rs.app
    people = [r for r in rows if r["kind"] == "person"]
    if not on() or not people:
        return ""
    alias = aliases(app, rs)
    st = stats(app, people, alias)
    day = lambda ts: datetime.fromtimestamp(ts, tz=app.tasks.tz).strftime("%Y-%m-%d")  # noqa: E731
    cap = int(pol("facts.max_items", 6))
    out = []
    for r in people:
        s = st.get(r["slug"]) or {}
        parts = ["通讯录里有"] if s.get("contact") else []
        parts += [f"{label} {s[k]} {unit}" for k, label, unit in (("call", "通话", "次"), ("sms", "短信", "条"), ("other", "别的来源里出现", "次")) if s.get(k)]
        direct = s.get("chat", 0) - sum(n for _, n in s.get("places", []))
        if direct > 0:
            parts.append(f"私聊消息 {direct} 条")
        if s.get("at"):
            parts.append(f"最近一次来往 {day(s['at'])}")
        if s.get("places"):
            parts.append("出现在这些群聊里：" + "、".join(f"{p}（{n} 条）" for p, n in s["places"][:cap]))
        if s.get("said"):
            parts.append(f"用户在对话里提到 {s['said']} 次")
        pr = _projects(app, _names(r, alias))
        if pr:
            parts.append("用户提到他的时候一起提到的项目：" + "、".join(pr))
        if parts:
            out.append(f"- {r['slug']}：" + "；".join(parts))
    return "\n".join(out)


# ---------- 是不是同一个人 ----------
def _pairs(app: "App") -> list[dict]:
    try:
        return app.db.all("SELECT * FROM people_same ORDER BY created_at")
    except Exception:  # noqa: BLE001
        return []


def aliases(app: "App", rs: "Relationships") -> dict[str, list[str]]:
    """并进来的那些页原来的名字：{留下的 slug: [名字…]}（并了几层的跟到最后留下的那页）。并掉的 slug 后来又有了自己的页就不算。"""
    from .relationships import parse_page

    rows = [r for r in _pairs(app) if r["state"] == "merged" and r["kind"] == "person" and not rs.page_text("person", r["a"])]
    to = {r["a"]: r["b"] for r in rows}
    out: dict[str, list[str]] = {}
    for r in rows:
        dst, seen = r["b"], {r["a"]}
        while dst in to and dst not in seen:
            seen.add(dst)
            dst = to[dst]
        meta, _ = parse_page(r["page"] or "")
        for n in (str(meta.get("display_name") or ""), str(meta.get("nickname") or "")):
            if n and n not in out.setdefault(dst, []):
                out[dst].append(n)
    return out


def apart(app: "App") -> set[frozenset]:
    """他说过不是同一个人的几对（不合并、不再问）。"""
    return {frozenset((r["a"], r["b"])) for r in _pairs(app) if r["state"] == "apart"}


_GENERIC_NAME_KEYS = frozenset(key(x) for x in (
    "宝贝", "亲爱的", "老公", "老婆", "爸爸", "妈妈", "爸", "妈", "哥", "姐", "弟", "妹",
    "哥哥", "姐姐", "弟弟", "妹妹", "叔叔", "阿姨", "舅舅", "爷爷", "奶奶", "姥爷", "姥姥",
    "那个客户", "客户", "那个谁", "老板", "同事", "朋友", "同学", "室友", "老师", "领导", "教练", "同桌", "同伴", "师傅",
    "teacher", "coach", "manager", "colleague", "coworker", "classmate", "roommate", "customer", "client",
    "baby", "babe", "dear", "honey", "mom", "mum", "dad", "sis", "bro", "friend", "boss", "buddy", "dude",
))


def _identity_names(rs: "Relationships", slug: str, alias_by: dict[str, list[str]]) -> set[str]:
    """只取人物页明确记载的完整姓名、昵称或已合并名，不能把共现和来源当身份线索。"""
    from .relationships import parse_page

    text = rs.page_text("person", slug)
    if not text:
        return set()
    meta, _ = parse_page(text)
    names = [meta.get("display_name"), meta.get("nickname"), *alias_by.get(slug, [])]
    first, last = str(meta.get("first_name") or "").strip(), str(meta.get("last_name") or "").strip()
    if first and last:
        names.append(f"{first} {last}")
    out = set()
    for value in names:
        normalized = key(value)
        if not normalized or normalized in _GENERIC_NAME_KEYS:
            continue
        if len(normalized) < 2 or re.fullmatch(r"[老小][一-鿿]|[一-鿿](?:总|老师|经理|主任|先生|女士|师傅|医生|教授|同学)", normalized):
            continue
        # Two-letter Latin handles are usually initials (for example “LL”),
        # so they are not strong enough to establish a shared identity label.
        if normalized.isascii():
            letters = re.sub(r"[^a-z]", "", normalized)
            if len(letters) <= 2:
                continue
        out.add(normalized)
    return out


def _name_in_text(name: str, text: str) -> bool:
    """名字是否按语义出现在文字里：英文用词界（大小写不敏感、允许所有格、名内空白可变），中文保持去空白后的子串语义。"""
    if not name or not text:
        return False
    if name.isascii():
        pattern = r"(?<![a-z0-9])" + r"\s*".join(map(re.escape, name)) + r"(?![a-z0-9])"
        return re.search(pattern, text, re.I) is not None
    return name in key(text)


def _why_names_overlap(rs: "Relationships", a: str, b: str, why: str, alias_by: dict[str, list[str]],
                       recent_texts: list[str] | None = None) -> bool:
    left, right = _identity_names(rs, a, alias_by), _identity_names(rs, b, alias_by)
    # 理由同样按姓名语义匹配：Ann 不能因为 annual 里有 ann 就被当成同名依据。
    if not any(_name_in_text(name, why) for name in left & right):
        return False
    if recent_texts is None:  # 读取已有问题、回答时只复核人物页，不依赖后来移动的对话水位。
        return True
    # 只有用户新提到这两页之一时才问。英文按单词边界匹配，避免 Ann 命中 annual。
    return any(_name_in_text(name, text or "") for name in left | right for text in recent_texts)


def _eligible_ask_rows(rs: "Relationships", rows: list[dict], alias_by: dict[str, list[str]]) -> list[dict]:
    """历史 ask 也按当前资格过滤，过期的弱猜测不展示、不占唯一待确认位。"""
    if not on():
        return []
    rejected = {frozenset((r["a"], r["b"])) for r in rows if r["state"] == "apart"}
    pending: dict[frozenset, tuple[tuple[float, float], dict]] = {}
    for row in rows:
        if row["state"] != "ask" or row["kind"] != "person" or frozenset((row["a"], row["b"])) in rejected:
            continue
        why = re.sub(r"\s+", " ", str(row.get("reason") or "")).strip()
        if why and _why_names_overlap(rs, row["a"], row["b"], why, alias_by):
            pair = frozenset((row["a"], row["b"]))
            stamp = (float(row.get("created_at") or 0), float(row.get("updated_at") or 0))
            item = {**row, "reason": why}
            prev = pending.get(pair)
            # 同一对人物保留最新一条有效证据；旧弱行留在表里审计，但不占展示位。
            if prev is None or stamp >= prev[0]:
                pending[pair] = (stamp, item)
    return [item for _, item in pending.values()]


def ask(rs: "Relationships", a: str, b: str, why: str = "", *, recent_texts: list[str] | None = None) -> bool:
    """只为两页明确共享完整姓名 / 昵称的候选提问；全局最多一条待确认，弱猜测不落库。"""
    if not on() or not a or not b or a == b:
        return False
    reason = re.sub(r"\s+", " ", str(why or "")).strip()[:200]
    alias_by = aliases(rs.app, rs)
    if not reason or not _why_names_overlap(rs, a, b, reason, alias_by, recent_texts):
        return False
    rows = _pairs(rs.app)
    pair = frozenset((a, b))
    if any(r["state"] == "apart" and frozenset((r["a"], r["b"])) == pair for r in rows):
        return False
    if _eligible_ask_rows(rs, rows, alias_by):
        return False
    t = now()
    with rs.app.db.write() as c:
        c.execute("INSERT INTO people_same(pair_id,kind,a,b,state,made_by,reason,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                  (new_id("ps"), "person", a, b, "ask", "model", reason, t, t))
    _bump(rs.app)
    return True


def record_merge(app: "App", a: str, b: str, page: str, by: str, extra: dict | None = None, kind: str = "person") -> None:
    """a 并进了 b：存下 a 并掉前的整页（拆开时放回去）；这一对之前的问题行、带着 a 的别的问题行一起收掉。"""
    t = now()
    with app.db.write() as c:
        if by == "user" and c.execute("SELECT 1 FROM people_same WHERE state='ask' AND a IN (?,?) AND b IN (?,?)", (a, b, a, b)).fetchone():
            # 回答过唯一可见的问题，先前积压的猜测到此作废，不替用户填答案。
            c.execute("DELETE FROM people_same WHERE kind='person' AND state='ask'")
        else:
            c.execute("DELETE FROM people_same WHERE state='ask' AND (a IN (?, ?) AND b IN (?, ?) OR a=? OR b=?)", (a, b, a, b, a, a))
        c.execute("DELETE FROM people_same WHERE state='merged' AND kind=? AND a=?", (kind, a))  # 同一个 slug 以前并过又建回来的旧记录
        c.execute("INSERT INTO people_same(pair_id,kind,a,b,state,made_by,page,extra,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (new_id("ps"), kind, a, b, "merged", by, page, dumps(extra or {}), t, t))
    _bump(app)


def _relink_member_text(old: str, src: str, dst: str) -> tuple[str, bool]:
    """把一份圈子页里的 src 成员链改到 dst；已有 dst 成员行时去掉重复的 src 行。"""
    source, target = f"(../people/{src}.md)", f"(../people/{dst}.md)"
    if source not in old:
        return old, False
    lines, has = [], target in old
    for ln in old.splitlines():
        if source in ln:
            if has:
                continue
            ln, has = ln.replace(source, target), True
        lines.append(ln)
    new = "\n".join(lines) + ("\n" if old.endswith("\n") else "")
    return new, new != old


def plan_relinks(rs: "Relationships", pairs: list[tuple[str, str]],
                 staged: dict[str, str] | None = None) -> tuple[list[tuple[str, str, str]], dict[tuple[str, str], list[str]]]:
    """只算圈子改链后像，不写盘：返回 [(圈子 slug, 旧盘文本, 新文本)] 和每个合并对影响到的圈子列表。
    staged 是这批写手要提交的圈子整页，改链会作用在其后像上，全部文件意图进同一个提交段。"""
    d = rs._dir("group")
    existing: dict[str, str] = {}
    if d.exists():
        for p in sorted(d.glob("*.md")):
            if p.name != "INDEX.md":
                existing[p.stem] = p.read_text(encoding="utf-8")
    texts = {**existing, **(staged or {})}
    unique_pairs = [p for p in dict.fromkeys(pairs) if p[0] and p[1] and p[0] != p[1]]
    by_pair: dict[tuple[str, str], list[str]] = {pair: [] for pair in unique_pairs}
    edits: list[tuple[str, str, str]] = []
    for slug in sorted(texts):
        old = texts[slug]
        cur = old
        for src, dst in unique_pairs:
            new, changed = _relink_member_text(cur, src, dst)
            if changed:
                cur = new
                if slug not in by_pair[(src, dst)]:
                    by_pair[(src, dst)].append(slug)
        old_disk = existing.get(slug, "")
        if cur != old_disk:
            edits.append((slug, old_disk, cur))
    return edits, by_pair


def _done(rs: "Relationships", msg: str, payload: dict, ver: "mc.Batch") -> None:
    """收尾：索引和这一笔改过 / 删掉的页凑一版（传进来的 ver 是调用方开的那一段：按段里落下的字节记，段外不读盘）。"""
    rs.writes += 1
    rs.render_indexes(commit=False)
    ver.record(msg)
    rs.app.memory.reindex()
    _bump(rs.app)
    rs.app.bus.emit(PEOPLE_UPDATED, payload)


def merge_pages(rs: "Relationships", src: str, dst: str) -> dict:
    """他说这两页是同一个人：src 并进 dst，不调模型。dst 每一节后面接上 src 那一节里 dst 没有的行（接了哪些行记下来，拆开时拿掉）；
    dst 没有昵称、两页名字不一样时 src 的名字记成昵称；圈子里链到 src 的改链到 dst；src 整页存进 people_same 再删。dst 排进存量重写，闲时由写手整段理一遍。"""
    from .relationships import PERSON_SECTIONS, parse_page, render_page

    ta, tb = rs.page_text("person", src), rs.page_text("person", dst)
    if not ta or not tb or src == dst:
        raise KeyError(src if not ta else dst)
    (ma, sa), (mb, sb) = parse_page(ta), parse_page(tb)
    page: dict[str, Any] = {k: str(mb.get(k) or "") for k in ("display_name", "first_name", "last_name", "nickname", "summary")}
    page["display_name"] = page["display_name"] or dst
    added: dict[str, list[str]] = {}
    for k, title in PERSON_SECTIONS:
        mine = sb.get(title, "").splitlines()
        have = {x.strip() for x in mine}
        more = [ln for ln in sa.get(title, "").splitlines() if ln.strip() and ln.strip() not in have]
        if more:
            added[title] = more
        page[k] = "\n".join(mine + more)
    other = str(ma.get("display_name") or "")
    nick = bool(other and not page["nickname"] and key(other) != key(page["display_name"]))
    if nick:
        page["nickname"] = other
    stamp = datetime.now(rs.app.tasks.tz).strftime("%Y-%m-%d")
    rels = [mc.rel_of(rs.app, rs._dir("person") / f"{dst}.md"), mc.rel_of(rs.app, rs._dir("person") / f"{src}.md")]
    group_edits, groups_by = plan_relinks(rs, [(src, dst)])
    groups = groups_by.get((src, dst), [])
    group_files = [mc.FileIntent(mc.rel_of(rs.app, rs._dir("group") / f"{slug}.md"), after=after, expect_hash=mc.text_hash(old))
                   for slug, old, after in group_edits]
    with mc.batch(rs.app) as ver:  # 圈子页改链 + 并页（留下那页新内容、被并那页整页删掉）+ 索引：一段一版
        done = mc.commit(rs.app, mc.Change(why=f"merge {src}->{dst}", derive=lambda cx, sec: record_merge(rs.app, src, dst, ta, "user", {"added": added, "groups": groups, "nick": nick}),
                                           files=[mc.FileIntent(rels[0], after=render_page("person", page, min(int(ma.get("rank") or 999), int(mb.get("rank") or 999)), stamp),
                                                                expect_hash=mc.text_hash(tb)),
                                                  mc.FileIntent(rels[1], remove=True, expect_hash=mc.text_hash(ta)), *group_files]))
        if not done.ok:  # 人物页在合并途中被改过：不拿旧副本覆盖，也不记并页（记录写不了就拆不开）
            from ..base.rpc_base import RpcError

            log.warning("并页 %s -> %s 没做：%s", src, dst, done.outcome)
            raise RpcError("conflict", "这两页刚刚被改过，请再试一次")
        redo_add(rs.app, [("person", dst)])
        _done(rs, "relationships: merge", {"merged": 1}, ver)
    return {"slug": dst}


def split_pages(rs: "Relationships", pair_id: str) -> dict:
    """拆开：并掉的那页按并之前的样子放回去，这一对记成「不是同一个人」（之后不合并、不再问）。他自己点的合并，接到留下那页上的行拿掉；
    写手合并的分不出哪些话是谁的，留下那页不动，排进存量重写。原来在哪些圈子里就加回哪些圈子。"""
    from .relationships import PERSON_SECTIONS, SLUG, parse_page, render_page

    row = rs.app.db.one("SELECT * FROM people_same WHERE pair_id=? AND state='merged'", (pair_id,))
    if not row or not row["page"]:
        raise KeyError(pair_id)
    a, b = row["a"], row["b"]
    try:
        extra = json.loads(row["extra"] or "{}") or {}
    except ValueError:
        extra = {}
    slug, i = a, 2
    while rs.page_text("person", slug) or not SLUG.match(slug):  # 这个 slug 后来又有了页：换一个
        slug, i = f"{a[:58] if SLUG.match(a) else 'person'}-{i}", i + 1
    rs._dir("person").mkdir(parents=True, exist_ok=True)
    back = mc.save(rs.app, rs._dir("person") / f"{slug}.md", row["page"], why=f"split back {slug}")
    with mc.batch(rs.app) as ver:  # 还原那页 + 拿掉接过去的行 + 圈子加回 + 索引：一段一版（被还原的那页是新增，没有可删的路径）
        if not back.ok:  # 原来那页一个字都没写回去：不拆、也不清合并记录（清掉就等于两个人的页都没了），下次拿新内容重来
            from ..base.rpc_base import RpcError

            log.warning("拆开 %s 没做：原页写不下去（%s）", slug, back.outcome)
            raise RpcError("conflict", "人物页刚刚被改过，请再试一次")
        ma, _ = parse_page(row["page"])
        tb = rs.page_text("person", b)
        if tb and (extra.get("added") or extra.get("nick")):
            mb, sb = parse_page(tb)
            page: dict[str, Any] = {k: str(mb.get(k) or "") for k in ("display_name", "first_name", "last_name", "nickname", "summary")}
            for k, title in PERSON_SECTIONS:
                drop = {x.strip() for x in (extra.get("added") or {}).get(title, [])}
                page[k] = "\n".join(ln for ln in sb.get(title, "").splitlines() if ln.strip() not in drop)
            if extra.get("nick") and key(page["nickname"]) == key(ma.get("display_name")):
                page["nickname"] = ""
            mc.save(rs.app, rs._dir("person") / f"{b}.md", render_page("person", page, int(mb.get("rank") or 999), str(mb.get("updated") or "")),
                    why=f"split restore {b}", expect_hash=mc.text_hash(tb))
        name = str(ma.get("display_name") or slug)
        for g in extra.get("groups") or []:
            p = rs._dir("group") / f"{g}.md"
            if not p.exists() or f"(../people/{slug}.md)" in (old := p.read_text(encoding="utf-8")):
                continue
            lines, at = old.splitlines(), None
            for n, ln in enumerate(lines):
                if f"(../people/{b}.md)" in ln:
                    at = n
            if at is not None:
                lines.insert(at + 1, f"- [{name}](../people/{slug}.md)")
                mc.save(rs.app, p, "\n".join(lines) + "\n", why=f"split group {p.stem}", expect_hash=mc.text_hash(old))
        t = now()
        with rs.app.db.write() as c:
            c.execute("UPDATE people_same SET state='apart', made_by='user', a=?, page='', extra='{}', updated_at=? WHERE pair_id=?", (slug, t, pair_id))
        redo_add(rs.app, [("person", slug), ("person", b)])
        _done(rs, "relationships: split", {"split": 1}, ver)
        return {"slug": slug}


def answer(rs: "Relationships", pair_id: str, same: bool) -> dict:
    """他答了「是不是同一个人」：是 → 排在后面的那页并进排在前面的那页；不是 → 记下来，之后不合并、不再问。
    合并要先有身份依据（没有理由的弱猜测不许并）；拒绝任何时候都收得掉——他点了「不是」，这一条就得消失并通知其它端。"""
    row = rs.app.db.one("SELECT * FROM people_same WHERE pair_id=? AND state='ask'", (pair_id,))
    if not row:
        raise KeyError(pair_id)
    if not same:
        with rs.app.db.write() as c:
            if not c.execute("UPDATE people_same SET state='apart', made_by='user', updated_at=? WHERE pair_id=? AND state='ask'", (now(), pair_id)).rowcount:
                raise KeyError(pair_id)
            c.execute("DELETE FROM people_same WHERE kind='person' AND state='ask'")
        _bump(rs.app)
        # 跨端同步：这一对已经问过并答了不是，其它端立刻把那张卡拿掉（payload 照 people.updated 的既有写法带 pages）
        rs.app.bus.emit(PEOPLE_UPDATED, {"same": "apart", "pair_id": pair_id,
                                         "pages": [f"person:{row['a']}", f"person:{row['b']}"]})
        return {"slug": ""}
    if (frozenset((row["a"], row["b"])) in apart(rs.app) or not row.get("reason")
            or not _why_names_overlap(rs, row["a"], row["b"], row["reason"], aliases(rs.app, rs))):
        raise KeyError(pair_id)
    rank = {r["slug"]: r["rank"] for r in rs.roster() if r["kind"] == "person"}
    keep, gone = sorted((row["a"], row["b"]), key=lambda s: (rank.get(s, 999), s != row["b"]))
    return merge_pages(rs, gone, keep)


def forget_rows(app: "App", hit=None, slugs: list[str] | None = None, names: list[str] | None = None) -> int:
    """遗忘：带着这个人的计数行、合并 / 确认记录（含存着的整页）删掉。hit 是「这段文字写没写到这件事」；slugs / names 是忘掉某一页时点名的。"""
    n = 0
    ks = {key(x) for x in names or []} - {""}
    sl = set(slugs or [])
    try:
        seen = [r["rowid"] for r in app.db.all("SELECT rowid, name, place FROM people_seen")
                if r["name"] in ks or (hit is not None and hit(f"{r['name']} {r['place']}"))]
        same = [r["pair_id"] for r in app.db.all("SELECT pair_id, a, b, reason, page FROM people_same")
                if r["a"] in sl or r["b"] in sl or (hit is not None and hit(f"{r['reason']} {r['page']}"))]
    except Exception:  # noqa: BLE001
        return 0
    with app.db.write() as c:
        for i in range(0, len(seen), 500):
            n += c.executemany("DELETE FROM people_seen WHERE rowid=?", [(x,) for x in seen[i:i + 500]]).rowcount
        n += c.executemany("DELETE FROM people_same WHERE pair_id=?", [(x,) for x in same]).rowcount
    if n:
        _bump(app)
    return n


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（forget_run）：按人的计数（名字、群名）、合并和确认记录（含存着的并掉的那页）里写到这件事的行删掉；忘掉某页时点名的 slug / 名字也算。
    删了观察后按人的计数从剩下的重数，由 ingest.forget 调 recount。"""
    d = scope.conn(app, cx)
    n = 0
    if scope.archive:
        for table, cols in (("people_seen", ("name", "place")), ("people_same", ("reason", "page"))):
            rows = scope.hit_rows(d, table, cols)
            for part in scope.chunks([r["_rid"] for r in rows]):
                with d.write() as c:
                    c.execute(f"DELETE FROM {table} WHERE rowid IN ({','.join('?' * len(part))})", part)
            n += len(rows)
        return {"people": n} if n else {}
    if scope.matching or scope.people or scope.names:
        n = forget_rows(app, scope.hit if scope.matching else None, slugs=list(scope.people), names=list(scope.names))
    return {"people": n} if n else {}


# ---------- 名单：排好序、一页页给 ----------
def _name(rs: "Relationships", r: dict) -> str:
    """给界面的名字：页上没写 display_name 时（roster 回退成了 slug）用昵称 → 名 → 页面 # 标题，都没有给空（界面显示「未命名」）。"""
    from ..base import yamlish
    from .relationships import parse_page

    if r["display_name"] != r["slug"]:
        return r["display_name"]
    text = rs.page_text(r["kind"], r["slug"]) or ""
    meta, _ = parse_page(text)
    h1 = next((ln[2:].strip() for ln in yamlish.split_frontmatter(text)[1].splitlines() if ln.startswith("# ")), "")
    return str(meta.get("display_name") or r["nickname"] or r["first_name"] or h1)


def view(rs: "Relationships") -> dict:
    """整份名单带上计数、排好序（两次页面写入之间、计数没变时读缓存）：{people {slug: 行}, circles [(圈子行, [成员行])], loose [不在圈子里的人], alias}。
    排序：最近一次来往（页上「最近一次联系」和数到的最近一条，取晚的）→ 来往条数 → 他提到的次数 → 亲近度 → 名字。圈子取成员里最近的、条数加起来。"""
    stamp = (rs.writes, rs.facts_ver, on(), *(int(d.stat().st_mtime_ns) if (d := rs._dir(k)).exists() else 0 for k in ("person", "group")))
    if rs._view and rs._view[0] == stamp:
        return rs._view[1]
    app = rs.app
    rows = [{**r, "display_name": _name(rs, r)} for r in rs.roster(facts=True)]
    people = {r["slug"]: r for r in rows if r["kind"] == "person"}
    alias = aliases(app, rs)
    st = stats(app, list(people.values()), alias)
    for r in people.values():
        s = st.get(r["slug"]) or {}
        seen_day = datetime.fromtimestamp(s["at"], tz=app.tasks.tz).strftime("%Y-%m-%d") if s.get("at") else ""
        r["_seen"] = max(r["last_at"] if r["last_at"] != r["updated"][:10] else "", seen_day)  # 查得到的最近一次来往（页上写的、数到的）；只有页面更新日期的不算
        r["last_at"], r["_n"], r["_said"] = max(r["last_at"], seen_day), int(s.get("n") or 0), int(s.get("said") or 0)
        r["_text"] = "\n".join([r["display_name"], r["nickname"], r["first_name"], r["summary"], *alias.get(r["slug"], [])]).lower()
    order = lambda rs_: sorted(sorted(rs_, key=lambda r: (r["rank"], r["display_name"], r["slug"])),  # noqa: E731
                               key=lambda r: (r["last_at"], r["_n"], r["_said"]), reverse=True)
    circles, inside = [], set()
    for g in (r for r in rows if r["kind"] == "group"):
        ms = order([people[x] for x in g["members"]])
        inside |= {m["slug"] for m in ms}
        g["last_at"] = max([m["last_at"] for m in ms] or [g["updated"][:10]])
        g["_n"], g["_said"] = sum(m["_n"] for m in ms), sum(m["_said"] for m in ms)
        g["_text"] = "\n".join([g["display_name"], g["summary"]]).lower()
        circles.append((g, ms))
    by = {g["slug"]: i for i, g in enumerate(order([g for g, _ in circles]))}
    circles.sort(key=lambda c: by[c[0]["slug"]])
    data = {"people": people, "circles": circles, "loose": order([r for r in people.values() if r["slug"] not in inside]), "alias": alias}
    rs._view = (stamp, data)
    return data


def _pub(r: dict) -> dict:
    return {k: r[k] for k in ("kind", "slug", "display_name", "nickname", "first_name", "summary", "last_at")}


def page(rs: "Relationships", part: str = "home", slug: str = "", q: str = "", offset: int = 0, limit: int | None = None) -> dict:
    """people.page：名单一页页给，几百个人也不一次取回。part：
    home 第一屏 {circles {rows, total}, loose {rows, total}, folded 默认状态下有没有东西收着（有才出搜索框）, ask [等他确认是不是同一个人的几对], step}；
    circles / loose 接着往后取 {rows, total}；members 一个圈子（slug）的人 {rows, total}；find 搜到的人和圈子平铺 {rows, total}（记忆页顶上的搜索用）。
    q 非空只留命中的（名字、昵称、并进来的名字、描述）：圈子自己命中带上它所有的人，否则只带命中的人。"""
    v = view(rs)
    k = str(q or "").strip().lower()
    hit = lambda r: not k or k in r["_text"]  # noqa: E731
    mh, ch, ph = (max(1, int(pol(f"page.{x}", d))) for x, d in (("members_head", 3), ("circles_head", 5), ("people_head", 6)))
    step = max(1, int(pol("page.step", 20)))
    offset = max(0, int(offset or 0))
    limit = max(1, min(int(limit or step), int(pol("page.max", 50))))
    circles = [(g, ms if hit(g) else [m for m in ms if hit(m)]) for g, ms in v["circles"]]
    circles = [(g, ms) for g, ms in circles if not k or hit(g) or ms]
    loose = [r for r in v["loose"] if hit(r)]
    crow = lambda g, ms: {**_pub(g), "size": max(g["size"], len(ms)), "members": {"rows": [_pub(m) for m in ms[:mh]], "total": len(ms)}}  # noqa: E731
    if part == "home":
        folded = len(v["circles"]) > ch or len(v["loose"]) > ph or any(len(ms) > mh for _, ms in v["circles"])
        # 最多一条：两端都按「最多一条」画，多余的直接不返回（契约 §2）。
        # id 与 pair_id 同值：新端用 id，老端还用 pair_id 交给 people.same。
        asks = [
            {"id": r["pair_id"], "pair_id": r["pair_id"], "why": r["reason"],
             "a": _pub(v["people"][r["a"]]), "b": _pub(v["people"][r["b"]])}
            for r in _eligible_ask_rows(rs, _pairs(rs.app), aliases(rs.app, rs))
            if r["a"] in v["people"] and r["b"] in v["people"]
        ][:1]
        return {"circles": {"rows": [crow(g, ms) for g, ms in circles[:ch]], "total": len(circles)},
                "loose": {"rows": [_pub(r) for r in loose[:ph]], "total": len(loose)}, "folded": folded, "ask": asks, "step": step}
    if part == "circles":
        return {"rows": [crow(g, ms) for g, ms in circles[offset:offset + limit]], "total": len(circles)}
    if part == "loose":
        return {"rows": [_pub(r) for r in loose[offset:offset + limit]], "total": len(loose)}
    if part == "members":
        ms = next((ms for g, ms in circles if g["slug"] == slug), [])
        return {"rows": [_pub(m) for m in ms[offset:offset + limit]], "total": len(ms)}
    if part == "find":
        flat = [r for r in v["people"].values() if hit(r)] if k else []
        flat = sorted(flat, key=lambda r: (r["rank"], r["slug"])) + ([g for g, _ in v["circles"] if hit(g)] if k else [])
        return {"rows": [_pub(r) for r in flat[offset:offset + limit]], "total": len(flat)}
    raise ValueError("part 取 home / circles / loose / members / find")


def merged_into(rs: "Relationships", slug: str) -> list[dict]:
    """并进这一页的那些页（详情页上列出来，可以拆开）：[{pair_id, display_name}]。"""
    from .relationships import parse_page

    out = []
    for r in _pairs(rs.app):
        if r["state"] == "merged" and r["kind"] == "person" and r["b"] == slug and r["page"] and not rs.page_text("person", r["a"]):
            out.append({"pair_id": r["pair_id"], "display_name": str(parse_page(r["page"])[0].get("display_name") or "")})
    return out


# ---------- 存量：闲时一小批一小批重写 ----------
def redo_list(app: "App") -> list[list[str]] | None:
    raw = app.db.kv_get(KV_REDO)
    if raw is None:
        return None
    try:
        return [x for x in json.loads(raw) if isinstance(x, list) and len(x) == 2]
    except ValueError:
        return []


def redo_add(app: "App", items: list[tuple[str, str]]) -> None:
    cur = redo_list(app)
    if cur is None:
        return  # 存量还没排过队：第一次排的时候所有页都会进去
    app.db.kv_set(KV_REDO, dumps(cur + [[k, s] for k, s in items if [k, s] not in cur]))


async def idle_step(rs: "Relationships") -> dict:
    """relationships.run 定时那一次跑完顺带调（同一把记忆锁里）：先把计数往前数几批（不调模型），再把存量的页重写一小批（写手 + 审查，和平时同一条管线）。
    闲时才做：每一批开工前问一次有没有人在等的事（memory_guard.busy_ahead），有就停、留到下一个钟点；一个钟点最多 backfill.batches_per_run 批。"""
    from .memory_guard import busy_ahead

    app = rs.app
    out = {"counted": 0, "rewritten": 0}
    if not on():
        return out
    batch = max(1, int(pol("count.batch", 2000)))
    for _ in range(max(1, int(pol("count.batches_per_run", 10)))):
        if busy_ahead(app):
            return out
        n = count_obs(app, batch)
        out["counted"] += n
        await asyncio.sleep(0)
        if n < batch:
            break
    v = view(rs)
    names = {}
    for r in v["people"].values():
        for raw in _names(r, v["alias"]):
            names.setdefault(key(raw), set()).add(raw)
    out["counted"] += count_said(app, names, batch)
    todo = redo_list(app)
    if todo is None:  # 第一次：现有的页全部排进去，人在前、圈子在后（圈子要链到人）
        todo = [[r["kind"], r["slug"]] for k in ("person", "group") for r in rs.roster() if r["kind"] == k]
        app.db.kv_set(KV_REDO, dumps(todo))
    size = max(1, int(pol("backfill.batch", 6)))
    for _ in range(max(0, int(pol("backfill.batches_per_run", 1)))):
        todo = [x for x in (redo_list(app) or []) if rs.page_text(x[0], x[1])]
        if not todo or busy_ahead(app) or not on():
            break
        part = todo[:size]
        try:
            res = await rs._run("backfill", False, only=[(k, s) for k, s in part])
        except asyncio.CancelledError:
            raise
        except Exception:  # 这一批没做成：队列不动，下一个钟点再试
            log.warning("people backfill batch failed", exc_info=True)
            break
        if res.get("outcome") == "user_changed":
            break
        done = set(res.get("backfill_done") or [])
        pending = [x for x in part if f"{x[0]}:{x[1]}" not in done and rs.page_text(x[0], x[1])]
        # 审查未通过、超出本批写页上限的留到下一圈，不把「尝试过」当成「已经改写」；放队尾，让别的页先走。
        app.db.kv_set(KV_REDO, dumps([x for x in (redo_list(app) or []) if x not in part] + pending))
        out["rewritten"] += len(res.get("pages") or [])
    return out
