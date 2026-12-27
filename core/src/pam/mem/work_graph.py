# 事情属于哪件更大的事（docs/design/work-graph.md）：一个目录、一个目标 → 一条工作线 / 一个项目 → 更大的事。
# 两张表：work_nodes 一行是一件「上面的事」（不分种类，有几层由归属自己决定）；work_links 一行是「某样东西属于某件大事」，一样东西可以有几行（分支）。
#   parent_id 为空串的一行 = 看过了、没归（basis=model：模型拿不准）或他说它哪儿都不属于（basis=user）。改归属不删行，记 ended_at。
# 谁来归：程序给事实（这个目录在哪个已知目录里面、那个目录归在哪、用过哪些分支）；归到哪、叫什么由模型定——
#   history_loop._one_project 多问的一项（ask_dir，不多调模型）和 belong_step（存量和他自己建的目标：读会话那一段某一圈没有会话可读时，
#   顺手归一小批，一圈一次调用）。
#   程序只核它引的东西在不在（settle）：引的大事存在、名字的出处在这次输入里、同名的并成一件、不成环、不超最大层数。别的不判断。
#   他改过名的大事（made_by=user）、他定过归属的东西（basis=user）程序和模型都不再动。
# 读：snap(app) 一次读出全部（量级几十件大事、几百行归属），Snap.chains(kind, id) 给整条链（从大到小，主要的那条在前）；
#   接过来的目标（loop_cfg.origin）没有自己的归属行时跟着它的目录（goal_chains）。
# 总开关 work_graph（switches.FEATURES）：关了不问、不归、读出来是空（界面和消息回到没有这一层的样子），表里的数据不动。
#   归类这一步挂在「跟上你在做的事」读会话那一段里，所以 history 关着时也不归类（已经归好的照常读得出来）。
# 用法：install(app)（history_loop.install 里调）；work_graph.under(app, goal_id=…) -> {"under": [...]}；rename / move（RPC goals.group.*）；sweep(app)。
from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..base import design, jsonx, textnorm, locale as i18n
from .. import prompts
from ..conf import switches
from ..jobs import bg as jobs_bg
from ..model import model_gate
from ..store.db import dumps, missing_table, new_id, now
from ..base.shown_path import node_label

if TYPE_CHECKING:
    from ..app import App
    from ..tasking.loops import Round

log = logging.getLogger("pam.work_graph")
FEATURE = "work_graph"
PRESET, SEGMENT = "projects", "agent_sessions"  # 归类这一步挂在这个系统预设目标的这一段里，游标存在它的 cursor 里（键带 belong_ 前缀）
KINDS = ("node", "dir", "goal")  # 这一版会归的三样；会话、记住的条目经目录跟着走，以后再落行
NAME_MAX, WHAT_MAX = 40, 120
SCHEMA = [
    """CREATE TABLE IF NOT EXISTS work_nodes (
  node_id TEXT PRIMARY KEY, name TEXT NOT NULL, aliases TEXT NOT NULL DEFAULT '[]', what TEXT NOT NULL DEFAULT '', name_from TEXT NOT NULL DEFAULT '',
  made_by TEXT NOT NULL DEFAULT 'model', status TEXT NOT NULL DEFAULT 'active', merged_into TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS work_links (
  child_kind TEXT NOT NULL, child_id TEXT NOT NULL, parent_id TEXT NOT NULL DEFAULT '', basis TEXT NOT NULL DEFAULT 'model',
  evidence TEXT NOT NULL DEFAULT '{}', main INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, ended_at REAL,
  PRIMARY KEY(child_kind, child_id, parent_id))""",
    "CREATE INDEX IF NOT EXISTS ix_work_links_parent ON work_links(parent_id)",
]
_RANK = {"user": 0, "fact": 1, "model": 2}


def gpol(key: str, default: Any) -> Any:
    return design.policy("goals").get(f"graph.{key}", default)


def on() -> bool:
    return switches.on(FEATURE)


def _clean(s: Any, n: int) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


def dir_key(device: str, path: str) -> str:
    """目录的键：设备 + 路径，和 history_projects.project 同一个写法（Core 本机的不带设备）。"""
    return f"node:{device}:{path}" if device else path


def _split(key: str) -> tuple[str, str]:
    m = re.match(r"^node:([^:]+):(.*)$", key or "")
    return (m.group(1), m.group(2)) if m else ("", key or "")


# ---------- 读 ----------
class Snap:
    """某一刻的全部大事和归属（只含还在的大事、没结束的归属行）。"""

    def __init__(self, nodes: dict[str, dict], links: list[dict], merged: dict[str, str] | None = None):
        self.nodes, self.merged = nodes, merged or {}
        self.newest = max((float(n["created_at"] or 0) for n in nodes.values()), default=0.0)  # 最新的一件大事是什么时候有的
        self.up: dict[tuple[str, str], list[dict]] = {}
        self.down: dict[str, list[tuple[str, str]]] = {}
        homes = home_users(str(ln.get("child_id") or "") for ln in links if ln.get("child_kind") == "dir")
        for n in nodes.values():  # 名字就是某个用户名（按主目录起的名）的大事：标题链里不露出来（见 _pub / groups）
            n["_home"] = bool(homes) and str(n.get("name") or "").strip().lower() in homes
        for ln in sorted(links, key=lambda x: (-int(x["main"] or 0), _RANK.get(x["basis"], 9), x["created_at"])):
            self.up.setdefault((ln["child_kind"], ln["child_id"]), []).append(ln)
            if ln["parent_id"] in nodes:
                self.down.setdefault(ln["parent_id"], []).append((ln["child_kind"], ln["child_id"]))

    def resolve(self, node_id: str) -> str | None:
        """这个编号现在指哪件大事（并掉的跟到并进去的那件）；不在了返回 None。"""
        seen: set[str] = set()
        while node_id and node_id not in self.nodes and node_id in self.merged and node_id not in seen:
            seen.add(node_id)
            node_id = self.merged[node_id]
        return node_id if node_id in self.nodes else None

    def looked(self, kind: str, cid: str) -> bool:
        """这样东西有没有归属行（含「看过了、没归」的那一行）。"""
        return bool(self.up.get((kind, cid)))

    def decided(self, kind: str, cid: str) -> bool:
        """他自己定过这样东西归哪（含「哪儿都不属于」）。"""
        return any(ln["basis"] == "user" for ln in self.up.get((kind, cid), []))

    def stale(self, kind: str, cid: str) -> bool:
        """上次看的时候没归（模型拿不准），那之后又有了新的大事：可以再看一次。"""
        rows = self.up.get((kind, cid), [])
        return bool(rows) and all(ln["parent_id"] == "" and ln["basis"] == "model" for ln in rows) and rows[0]["created_at"] < self.newest

    def parents(self, kind: str, cid: str) -> list[str]:
        return [ln["parent_id"] for ln in self.up.get((kind, cid), []) if ln["parent_id"] in self.nodes]

    def path(self, node_id: str) -> list[dict]:
        """一件大事从最上面到它自己的那条链（往上只跟主要的那一条；有环或超过最大层数就停）。"""
        out, cur, cap = [], node_id, int(gpol("max_depth", 4))
        while cur in self.nodes and cur not in {n["node_id"] for n in out} and len(out) < cap:
            out.append(self.nodes[cur])
            ps = self.parents("node", cur)
            cur = ps[0] if ps else ""
        return out[::-1]

    def chains(self, kind: str, cid: str) -> list[list[dict]]:
        """这样东西属于的每一件大事各一条链（从大到小），主要的在前。没归过是空。"""
        return [self.path(p) for p in self.parents(kind, cid)]

    def above(self, node_id: str) -> set[str]:
        """一件大事上面所有的大事（每一条路都算，核「不成环」用）。"""
        out: set[str] = set()
        todo = list(self.parents("node", node_id))
        while todo:
            p = todo.pop()
            if p not in out:
                out.add(p)
                todo += self.parents("node", p)
        return out

    def height(self, node_id: str, seen: frozenset = frozenset()) -> int:
        """这件大事下面还有几层大事（自己算一层）。"""
        kids = [c for k, c in self.down.get(node_id, []) if k == "node" and c not in seen and c != node_id]
        return 1 + max((self.height(c, seen | {node_id}) for c in kids), default=0)

    def by_name(self, name: str) -> str | None:
        key = textnorm.key(name)
        if not key:
            return None
        for n in self.nodes.values():
            if textnorm.key(n["name"]) == key or key in {textnorm.key(a) for a in n["aliases"]}:
                return n["node_id"]
        return None


def snap(app: "App") -> Snap:
    try:
        rows = app.db.all("SELECT * FROM work_nodes")
        links = app.db.all("SELECT child_kind, child_id, parent_id, basis, main, created_at FROM work_links WHERE ended_at IS NULL")
    except sqlite3.OperationalError as e:
        if not missing_table(e):
            raise
        return Snap({}, [])
    nodes = {}
    for r in rows:
        if r["status"] == "active":
            try:
                al = [str(a) for a in json.loads(r["aliases"] or "[]")]
            except ValueError:
                al = []
            nodes[r["node_id"]] = {**r, "aliases": al}
    return Snap(nodes, links, {r["node_id"]: r["merged_into"] for r in rows if r["status"] == "merged" and r["merged_into"]})


def goal_chains(sn: Snap, g: dict) -> list[list[dict]]:
    """一个目标的链：它自己有归属行就按它（他说「哪儿都不属于」就是空）；接过来的目标没有自己的归属行时跟着它来的那个目录。"""
    gid = g["goal_id"]
    own = sn.chains("goal", gid)
    if own or sn.decided("goal", gid):
        return own
    try:
        cfg = json.loads(g.get("loop_cfg") or "{}") or {}
    except ValueError:
        cfg = {}
    if cfg.get("origin") and cfg.get("project"):
        return sn.chains("dir", dir_key(str(cfg.get("device") or ""), str(cfg["project"]).rstrip("/\\")))
    return []


_HOME_USER = re.compile(r"^(?:node:[^:]+:)?(?:/(?:Users|home)/|[A-Za-z]:[\\/]Users[\\/])([^/\\]+)", re.I)


def home_users(paths) -> set[str]:
    """这些目录路径里出现过的主目录用户名（小写）：/Users/名字/…、/home/名字/…、C:\\Users\\名字\\…。"""
    out: set[str] = set()
    for p in paths:
        m = _HOME_USER.match(p)
        if m:
            out.add(m.group(1).lower())
    return out


def _shown(chain: list[dict]) -> list[dict]:
    """给界面看的链：链上不止一层时去掉「名字就是本机用户名」的那一层（「yoligehude › Familiar」只露「Familiar」）；只有一层时保留。"""
    keep = [n for n in chain if not n.get("_home")]
    return keep if keep and len(chain) > 1 else chain


def _pub(chain: list[dict]) -> list[dict]:
    return [{"node_id": n["node_id"], "name": node_label(n["name"])} for n in _shown(chain)]  # 名字里带本机路径的（模型按目录起的名）只露项目名


def out_fields(chains: list[list[dict]]) -> dict:
    """接口里的两个字段：under 主要的那条链（从大到小，[{node_id, name}]）；under_also 还属于的别的链。没归过两个都不带。"""
    chains = [c for c in chains if c]
    if not chains:
        return {}
    return {"under": _pub(chains[0]), **({"under_also": [_pub(c) for c in chains[1:]]} if len(chains) > 1 else {})}


def under(app: "App", *, goal_id: str | None = None, goal: dict | None = None, sn: Snap | None = None) -> dict:
    """一个目标属于哪件更大的事：{"under": [...], "under_also": [[...]]}；没归过、总开关关着是 {}。消息顶上的标签、chat.history、goals.list 都用它。"""
    if not on():
        return {}
    g = goal or (app.db.one("SELECT goal_id, loop_cfg FROM goals WHERE goal_id=?", (goal_id,)) if goal_id else None)
    if not g:
        return {}
    return out_fields(goal_chains(sn or snap(app), g))


def groups(app: "App", sn: Snap | None = None) -> list[dict]:
    """现有的大事（目标页「挪到别处」的选项、分组的标题）：path 是从最上面到它自己的名字，mine = 名字是他定的。"""
    if not on():
        return []
    sn = sn or snap(app)
    rows = [{"node_id": n["node_id"], "name": node_label(n["name"]), "what": n["what"], "path": [node_label(x["name"]) for x in _shown(sn.path(n["node_id"]))],
             "mine": n["made_by"] == "user"} for n in sn.nodes.values()]
    return sorted(rows, key=lambda r: [textnorm.key(x) for x in r["path"]])


def _said(app: "App", name: str) -> tuple[int, float | None]:
    """他自己在对话里提到这个名字几次、最近一次什么时候（系统插的、后台回合的输入不算；口径同 loops._mentioned_at）。"""
    r = app.db.one(f"SELECT COUNT(*) AS n, MAX(created_at) AS t FROM messages WHERE role='user' AND COALESCE({jsonx.sql_meta('meta', '$.hidden')},0)=0"
                   f" AND COALESCE({jsonx.sql_meta('meta', '$.origin')},'chat') IN ('chat','todo') AND instr(content, ?) > 0", (name,))
    return int((r or {}).get("n") or 0), (r or {}).get("t")


def round_lines(app: "App", g: dict) -> str:
    """给写消息的那一步当输入（loop_round 的 {{under}}）：这个目标上面有哪几层、每层他认不认得。只摆事实：名字、一句话、名字谁定的、
    他在对话里提到这个名字几次和最近一次；从哪一层说起由那一步自己定。没归过返回空串。"""
    if not on():
        return ""
    chains = goal_chains(snap(app), g)
    if not chains:
        return ""
    fmt = lambda ts: datetime.fromtimestamp(ts, tz=app.tasks.tz).strftime("%Y-%m-%d %H:%M")  # noqa: E731

    def line(n: dict) -> str:
        cnt, at = _said(app, n["name"])
        said = f"他在对话里提到过这个名字 {cnt} 次，最近一次 {fmt(at)}" if cnt and at else "他在对话里没提过这个名字"
        return (f"- {n['name']}" + (f"：{n['what']}" if n["what"] else "") + "（"
                + ("名字是他定的" if n["made_by"] == "user" else "名字是 Familiar 归类时起的") + f"；{said}）")

    out = "\n".join(line(n) for n in chains[0])
    for extra in chains[1:]:
        out += "\n同时也属于：" + " › ".join(n["name"] for n in extra)
    return out


# ---------- 写 ----------
def _event(app: "App", goal_id: str | None = None) -> None:
    from ..store.events import GOAL_UPDATED

    app.bus.emit(GOAL_UPDATED, {"goal_id": goal_id, "change": "group"})


def add_node(app: "App", name: str, what: str = "", made_by: str = "model", name_from: str = "", sn: Snap | None = None) -> str | None:
    """新建一件大事；名字（或别的叫法）归一化后和现有的一样就用现有的那件。名字空的不建。"""
    name = _clean(node_label(name), NAME_MAX)  # 起名时带了本机路径就只留项目名
    if not name:
        return None
    hit = (sn or snap(app)).by_name(name)
    if hit:
        return hit
    nid, t = new_id("wn"), now()
    with app.db.write() as c:
        c.execute("INSERT INTO work_nodes(node_id,name,what,name_from,made_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                  (nid, name, _clean(what, WHAT_MAX), str(name_from or "")[:200], made_by, t, t))
    return nid


def link(app: "App", kind: str, cid: str, parents: list[str], basis: str = "model", evidence: dict | None = None, sn: Snap | None = None) -> bool:
    """定下一样东西属于哪几件大事（第一件是主要的；空表 = 看过了、没归 / 他说哪儿都不属于）。原来的归属行记结束，不删。
    他定过的（basis=user）只有他自己能改；大事挂到大事下面要不成环、不超过最大层数。没改成返回 False。"""
    if kind not in KINDS:
        raise ValueError(f"kind 取 {' / '.join(KINDS)}")
    sn = sn or snap(app)
    if basis != "user" and sn.decided(kind, cid):
        return False
    parents = list(dict.fromkeys(p for p in (sn.resolve(x) for x in parents) if p))
    if kind == "node":
        cap = int(gpol("max_depth", 4))
        parents = [p for p in parents if p != cid and cid not in sn.above(p) and len(sn.path(p)) + sn.height(cid) <= cap]
        if not parents:
            return False  # 给的上层都不合法：原来挂在哪还在哪
    t, ev = now(), dumps(evidence or {})
    with app.db.write() as c:
        c.execute("UPDATE work_links SET ended_at=? WHERE child_kind=? AND child_id=? AND ended_at IS NULL", (t, kind, cid))
        for i, p in enumerate(parents or [""]):
            c.execute("INSERT INTO work_links(child_kind,child_id,parent_id,basis,evidence,main,created_at,ended_at) VALUES(?,?,?,?,?,?,?,NULL)"
                      " ON CONFLICT(child_kind,child_id,parent_id) DO UPDATE SET basis=excluded.basis, evidence=excluded.evidence, main=excluded.main,"
                      " created_at=excluded.created_at, ended_at=NULL", (kind, cid, p, basis, ev, 1 if i == 0 else 0, t))
    return True


def merge(app: "App", src: str, dst: str, by: str = "model", sn: Snap | None = None) -> bool:
    """两件其实是同一件：src 并进 dst。src 下面的东西改挂到 dst，src 的名字记成 dst 的别的叫法，src 标 merged（不删）。
    他改过名的那件（made_by=user）只有他自己能并掉。"""
    sn = sn or snap(app)
    src, dst = sn.resolve(src) or "", sn.resolve(dst) or ""
    if not src or not dst or src == dst or (by != "user" and sn.nodes[src]["made_by"] == "user"):
        return False
    t = now()
    a, b = sn.nodes[src], sn.nodes[dst]
    names = list(dict.fromkeys(x for x in [*b["aliases"], a["name"], *a["aliases"]] if x and textnorm.key(x) != textnorm.key(b["name"])))[:12]
    inherit = [p for p in sn.parents("node", src) if p != dst and dst not in sn.above(p)] if not [p for p in sn.parents("node", dst) if p != src] else []
    ups = sn.above(dst) | {dst}
    with app.db.write() as c:
        c.execute("UPDATE work_links SET ended_at=? WHERE ended_at IS NULL AND child_kind='node' AND ((child_id=? AND parent_id=?) OR child_id=?)", (t, dst, src, src))
        for ln in c.execute("SELECT child_kind, child_id FROM work_links WHERE parent_id=? AND ended_at IS NULL", (src,)).fetchall():
            kind, cid = ln[0], ln[1]
            if kind == "node" and cid in ups:  # dst 本来在它下面：改挂过去就成环了，这一行只记结束
                c.execute("UPDATE work_links SET ended_at=? WHERE child_kind=? AND child_id=? AND parent_id=?", (t, kind, cid, src))
            elif c.execute("SELECT 1 FROM work_links WHERE child_kind=? AND child_id=? AND parent_id=?", (kind, cid, dst)).fetchone():
                c.execute("UPDATE work_links SET ended_at=NULL WHERE child_kind=? AND child_id=? AND parent_id=?", (kind, cid, dst))
                c.execute("UPDATE work_links SET ended_at=? WHERE child_kind=? AND child_id=? AND parent_id=?", (t, kind, cid, src))
            else:
                c.execute("UPDATE work_links SET parent_id=? WHERE child_kind=? AND child_id=? AND parent_id=?", (dst, kind, cid, src))
        c.execute("UPDATE work_nodes SET status='merged', merged_into=?, updated_at=? WHERE node_id=?", (dst, t, src))
        c.execute("UPDATE work_nodes SET aliases=?, updated_at=? WHERE node_id=?", (dumps(names), t, dst))
    if inherit:  # dst 原来不在任何大事下面：接着 src 原来挂的地方
        link(app, "node", dst, inherit, basis="model", evidence={"merged": src})
    return True


def rename(app: "App", node_id: str, name: str) -> dict:
    """他给一件大事改名：之后名字不再由 Familiar 动。新名字和另一件一样 = 这两件是同一件，并过去。返回 {node_id, merged}。"""
    sn = snap(app)
    nid = sn.resolve(node_id)
    name = _clean(name, NAME_MAX)
    if not nid:
        raise KeyError(node_id)
    if not name:
        raise ValueError("名字不能为空")
    other = sn.by_name(name)
    t = now()
    if other and other != nid:
        merge(app, nid, other, by="user", sn=sn)
        kept = snap(app).nodes[other]
        names = list(dict.fromkeys(x for x in [*kept["aliases"], kept["name"]] if x and textnorm.key(x) != textnorm.key(name)))[:12]
        with app.db.write() as c:  # 名字用他打的这个（撞上的可能是那一件的别的叫法）
            c.execute("UPDATE work_nodes SET name=?, aliases=?, made_by='user', updated_at=? WHERE node_id=?", (name, dumps(names), t, other))
        _event(app)
        return {"node_id": other, "merged": True}
    old = sn.nodes[nid]
    names = list(dict.fromkeys(x for x in [*old["aliases"], old["name"]] if x and textnorm.key(x) != textnorm.key(name)))[:12]
    with app.db.write() as c:
        c.execute("UPDATE work_nodes SET name=?, aliases=?, made_by='user', updated_at=? WHERE node_id=?", (name, dumps(names), t, nid))
    _event(app)
    return {"node_id": nid, "merged": False}


def move(app: "App", goal_id: str, node_id: str | None = None, name: str | None = None) -> dict:
    """他把一个目标挪到另一件大事下面（node_id 现有的，或 name 新起一件）；两样都没给 = 它哪儿都不属于。之后这个目标的归属不再由 Familiar 动。"""
    sn = snap(app)
    target = None
    if _clean(name, NAME_MAX):
        target = add_node(app, name or "", made_by="user", sn=sn)
    elif node_id:
        target = sn.resolve(node_id)
        if not target:
            raise KeyError(node_id)
    link(app, "goal", goal_id, [target] if target else [], basis="user")
    _event(app, goal_id)
    return {"node_id": target}


def sweep(app: "App") -> int:
    """收拾：目标删了、目录的现状记录没了（按设备删、遗忘）的归属行删掉；下面什么都不剩、名字不是他定的大事删掉（一层层往上）。返回删了几件大事。"""
    try:
        with app.db.write() as c:
            c.execute("DELETE FROM work_links WHERE child_kind='goal' AND child_id NOT IN (SELECT goal_id FROM goals)")
            c.execute("DELETE FROM work_links WHERE child_kind='dir' AND child_id NOT IN (SELECT project FROM history_projects)")
            c.execute("DELETE FROM work_links WHERE child_kind='node' AND child_id NOT IN (SELECT node_id FROM work_nodes)")
            n = 0
            while True:
                gone = c.execute("DELETE FROM work_nodes WHERE status='active' AND made_by<>'user' AND node_id NOT IN"
                                 " (SELECT parent_id FROM work_links WHERE ended_at IS NULL)").rowcount
                if not gone:
                    break
                n += gone
                c.execute("DELETE FROM work_links WHERE (child_kind='node' AND child_id NOT IN (SELECT node_id FROM work_nodes))"
                          " OR (parent_id<>'' AND parent_id NOT IN (SELECT node_id FROM work_nodes))")
            c.execute("DELETE FROM work_nodes WHERE status='merged' AND merged_into NOT IN (SELECT node_id FROM work_nodes)")
            return n
    except sqlite3.OperationalError as e:
        # 只有「表还没建」（没装 history_loop）算没东西要收拾；删不掉时往上抛，遗忘 / 按设备删报失败，不冒充「删了 0 件」
        if not missing_table(e):
            raise
        return 0


def forget_by(app: "App", hit) -> int:
    """遗忘（forget_run 的钩子 forget 调它）：名字、别的叫法、一句话、名字的出处里写到这件事的大事整件删掉，下面的东西变回没归过；归属行的依据里写到的那一行也删。
    遗忘在这之前已经删了写到这件事的目录现状，所以不管有没有删到大事都收拾一遍（sweep）。返回删了几件。"""
    try:
        ids = [r["node_id"] for r in app.db.all("SELECT node_id, name, aliases, what, name_from FROM work_nodes")
               if hit(f"{r['name']} {r['aliases']} {r['what']} {r['name_from']}")]
        rows = [r["rowid"] for r in app.db.all("SELECT rowid, evidence FROM work_links WHERE evidence NOT IN ('', '{}')") if hit(r["evidence"])]
    except Exception:  # noqa: BLE001
        return 0
    with app.db.write() as c:
        for i in range(0, len(rows), 500):
            c.executemany("DELETE FROM work_links WHERE rowid=?", [(x,) for x in rows[i:i + 500]])
        if ids:
            q = ",".join("?" * len(ids))
            c.execute(f"DELETE FROM work_links WHERE parent_id IN ({q}) OR (child_kind='node' AND child_id IN ({q}))", (*ids, *ids))
            c.execute(f"DELETE FROM work_nodes WHERE node_id IN ({q})", ids)
    sweep(app)
    return len(ids)


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（forget_run）：名字、别的叫法、一句话、名字的出处里写到这件事的大事整件删掉，下面的东西变回没归过；归属行的依据里写到的那一行也删。
    遗忘在这之前已经删了写到这件事的目录现状，所以不管有没有删到大事都收拾一遍（sweep）；删设备数据后也收拾一遍。备份包副本里只按行删（大事 + 依据里写到的归属行）。"""
    if scope.archive:
        d = scope.conn(app, cx)
        n = 0
        for table, cols in (("work_nodes", ("name", "aliases", "what", "name_from")), ("work_links", ("evidence",))):
            rows = scope.hit_rows(d, table, cols)
            for part in scope.chunks([r["_rid"] for r in rows]):
                with d.write() as c:
                    c.execute(f"DELETE FROM {table} WHERE rowid IN ({','.join('?' * len(part))})", part)
            n += len(rows) if table == "work_nodes" else 0
        return {"projects": n} if n else {}
    if not (scope.matching or scope.device):
        return {}
    n = forget_by(app, scope.hit if scope.matching else (lambda text: False))  # 这台设备的目录、目标的归属行跟着删；下面什么都不剩的分组一起删
    return {"projects": n} if n else {}


# ---------- 给模型的事实，核它的回答 ----------
def listing(sn: Snap) -> str:
    """现有的大事一行一件：编号、名字、在谁下面、一句话；名字是他定的标出来。"""
    rows = sorted(sn.nodes.values(), key=lambda n: n["created_at"])[: int(gpol("nodes_max", 80))]
    out = []
    for n in rows:
        ps = sn.parents("node", n["node_id"])
        out.append(f"- {n['node_id']}：{n['name']}" + (f"（在「{sn.nodes[ps[0]]['name']}」下面）" if ps else "")
                   + (f"，{n['what']}" if n["what"] else "") + ("（名字是他定的）" if n["made_by"] == "user" else ""))
    return "\n".join(out) or "（还没有）"


def dir_facts(app: "App", sn: Snap, keys: list[str]) -> dict[str, dict]:
    """查得到的事实：这个目录在哪些已知目录里面（最近的在前）、那些目录叫什么、归在哪；这个目录里用过哪些分支。"""
    try:
        known = app.db.all("SELECT project, name FROM history_projects")
    except Exception:  # noqa: BLE001
        known = []
    slash = lambda p: p.replace("\\", "/").rstrip("/")  # noqa: E731
    by_dev: dict[str, list[tuple[str, str, str]]] = {}
    for r in known:
        d, p = _split(r["project"])
        by_dev.setdefault(d, []).append((slash(p), r["project"], r["name"] or ""))
    want = {k: _split(k) for k in keys}
    branches: dict[str, list[str]] = {k: [] for k in keys}
    paths = sorted({p for _, p in want.values() if p})
    if paths:
        try:
            rows = (getattr(app, "agent_db", None) or app.db).all("SELECT path, agent, RTRIM(json_extract(state,'$.cwd'),'/\\') AS cwd, json_extract(state,'$.branch') AS b FROM agent_ingest_files"
                              f" WHERE json_extract(state,'$.branch') IS NOT NULL AND RTRIM(json_extract(state,'$.cwd'),'/\\') IN ({','.join('?' * len(paths))})"
                              " ORDER BY mtime DESC", paths)
        except Exception:  # noqa: BLE001  没装 agent_ingest
            rows = []
        ai = getattr(app, "agent_ingest", None)
        for r in rows:
            if ai is not None and hasattr(ai, "agent_on") and not ai.agent_on(str(r.get("agent") or "")):
                continue  # 关掉的工具不再进入模型事实
            k = dir_key(_split(r["path"])[0], r["cwd"])
            b = str(r["b"] or "").strip()
            if k in branches and b and b not in branches[k] and len(branches[k]) < int(gpol("branches_max", 5)):
                branches[k].append(b[:80])
    out = {}
    for k, (d, p) in want.items():
        me = slash(p)
        inside = sorted(((op, ok, nm) for op, ok, nm in by_dev.get(d, []) if op and ok != k and me.startswith(op + "/")), key=lambda x: -len(x[0]))[:3]
        out[k] = {"path": p, "branches": branches[k],
                  "inside": [{"path": op, "name": nm, "chain": [n["name"] for n in (sn.chains("dir", ok) or [[]])[0]]} for op, ok, nm in inside]}
    return out


def _facts_text(f: dict) -> str:
    lines = []
    if f["branches"]:
        lines.append("在这个目录里用过的分支：" + "、".join(f["branches"]))
    for x in f["inside"]:
        lines.append(f"它在这个目录里面：{x['path']}" + (f"（之前理出的名字「{x['name']}」）" if x["name"] else "")
                     + ("，那个目录已经归在：" + " › ".join(x["chain"]) if x["chain"] else "，那个目录还没归过"))
    return "\n".join(lines) or "（没有查到别的）"


def _find(labels: dict[str, Any], raw: Any) -> Any:
    """模型写的编号对回输入里的那一项（「会话 1」写成「会话1」「1」都认）。"""
    key = textnorm.key(raw)
    if not key:
        return None
    for lab, v in labels.items():
        if textnorm.key(lab) == key:
            return v
    digits = re.sub(r"\D", "", key)
    if digits and digits == key:
        hits = [v for lab, v in labels.items() if re.sub(r"\D", "", lab) == digits]
        return hits[0] if len(hits) == 1 else None
    return None


def settle(app: "App", items: dict[str, tuple[str, str]], out: dict, sources: dict[str, str] | None = None) -> dict:
    """核模型的回答并落下来。items：这次输入里的编号 -> (kind, id)；sources：新起的名字可以引的出处，编号 -> 出处（不给就是 items 那几项）。
    只核引的东西在不在：新起的大事要有名字、名字出处在这次输入里（同名并到现有的）；belongs_to 里认不出的丢掉；输入里的每一项这次都记下看过了。
    返回 {nodes 新起几件, linked 归了几样, left 没归几样, merged 并了几件}。"""
    src = sources or {lab: f"{k}:{c}" for lab, (k, c) in items.items()}
    sn = snap(app)
    before = set(sn.nodes)
    refs: dict[str, str] = {}
    fresh: list[tuple[str, dict]] = []
    for n in out.get("new") or []:
        if not isinstance(n, dict):
            continue
        origin = _find(src, n.get("name_from"))
        if not origin:
            continue  # 说不出名字是从这次输入的哪一项来的：不建
        nid = add_node(app, n.get("name") or "", n.get("what") or "", name_from=origin, sn=sn)
        if not nid:
            continue
        if n.get("ref"):
            refs[textnorm.key(n["ref"])] = nid
        if nid not in sn.nodes:
            fresh.append((nid, n))
            sn = snap(app)
    pick = lambda x: refs.get(textnorm.key(x)) or sn.resolve(str(x or "").strip())  # noqa: E731
    for nid, n in fresh:  # 新起的大事挂在哪件下面；现有的大事挂在哪不在这里改
        up = pick(n.get("under"))
        if up and link(app, "node", nid, [up], basis="model", evidence={"from": n.get("name_from")}, sn=sn):
            sn = snap(app)
    tally = {"nodes": len(set(sn.nodes) - before), "linked": 0, "left": 0, "merged": 0}
    seen: set[str] = set()
    for it in out.get("items") or []:
        if not isinstance(it, dict):
            continue
        hit = _find(items, it.get("item"))
        if not hit or hit in seen:
            continue
        seen.add(hit)
        to = it.get("belongs_to")
        parents = list(dict.fromkeys(p for p in (pick(x) for x in (to if isinstance(to, list) else [to])) if p))
        if sn.decided(*hit) or (not parents and sn.parents(*hit)):
            continue  # 他定过的不动；已经归着的，这次没给出新的去处也不动
        if link(app, hit[0], hit[1], parents, basis="model", sn=sn):
            tally["linked" if parents else "left"] += 1
    for hit in items.values():  # 回答里没提到的那几项：记下看过了、没归，闲时那一段不反复问同一样
        if hit not in seen and not sn.decided(*hit) and not sn.parents(*hit) and link(app, hit[0], hit[1], [], basis="model", sn=sn):
            tally["left"] += 1
    for pair in out.get("same") or []:
        if isinstance(pair, list) and len(pair) == 2:
            cur = snap(app)
            a, b = cur.resolve(str(pair[0] or "").strip()), cur.resolve(str(pair[1] or "").strip())
            if not a or not b or a == b:
                continue
            keep, gone = sorted((a, b), key=lambda x: (cur.nodes[x]["made_by"] != "user", cur.nodes[x]["created_at"]))
            tally["merged"] += bool(merge(app, gone, keep, sn=cur))
    return tally


# ---------- history_loop._one_project 多问的一项 ----------
DIR_LABEL = "这个项目"


@dataclass
class Ask:
    key: str  # 目录的键
    text: str  # 拼进 steps/history_sessions 的那一段
    sources: dict[str, str] = field(default_factory=dict)


def ask_dir(app: "App", device: str, path: str, ss: list[dict]) -> Ask | None:
    """理这个目录的会话时顺带问：它属于哪件更大的事。已经归过、他自己定过、不知道在哪个目录、总开关关着的不问。"""
    if not on() or not path:
        return None
    sn, key = snap(app), dir_key(device, path)
    if sn.parents("dir", key) or sn.decided("dir", key):
        return None
    facts = dir_facts(app, sn, [key])[key]
    sources = {DIR_LABEL: f"dir:{key}", **{f"会话 {i + 1}": f"session:{s.get('sid') or s.get('key') or i + 1}" for i, s in enumerate(ss)}}
    return Ask(key, prompts.render("steps/history_belong", nodes=listing(sn), facts=_facts_text(facts)), sources)


def settle_dir(app: "App", ask: Ask, belongs: Any) -> dict:
    b = belongs if isinstance(belongs, dict) else {}
    return settle(app, {DIR_LABEL: ("dir", ask.key)}, {"new": b.get("new"), "items": [{"item": DIR_LABEL, "belongs_to": b.get("to") or []}]}, ask.sources)


# ---------- 闲时归一小批：存量和他自己建的目标 ----------
def pending(app: "App", sn: Snap) -> list[dict]:
    """还没看过的：之前理过现状的目录（最近有动静的在前），然后是他自己开着的目标（接过来的目标跟着目录走，不单问；
    目标只在已经有大事、或这一批里有目录时才问——没有任何大事时光凭几个目标标题起不出项目；上次没归成的目标，之后有了新的大事再看一次）。"""
    out: list[dict] = []
    try:
        rows = app.db.all("SELECT project, name, goal, progress, tools, last_at FROM history_projects ORDER BY last_at DESC, project")
    except Exception:  # noqa: BLE001
        rows = []
    for r in rows:
        path = _split(r["project"])[1]
        if path and not path.startswith("?") and not sn.looked("dir", r["project"]):
            out.append({"kind": "dir", "id": r["project"], **r})
    if not sn.nodes and not out:
        return out  # 一件大事都还没有、也没有目录可归：他自己的目标没处可放，不为它们单开一次调用
    for g in app.goals.own("active"):  # 用户自己的目标（接来的跟着目录走，不单问）；子目标跟着它的父目标显示，不单问
        if g.get("parent_id"):
            continue
        if not sn.looked("goal", g["goal_id"]) or sn.stale("goal", g["goal_id"]):  # 目录没归成的由 _one_project 在它有新会话时再问，这里不重问
            out.append({"kind": "goal", "id": g["goal_id"], **g})
    return out


def _batch_text(app: "App", sn: Snap, batch: list[dict]) -> tuple[str, dict[str, tuple[str, str]]]:
    facts = dir_facts(app, sn, [x["id"] for x in batch if x["kind"] == "dir"])
    day = lambda ts: datetime.fromtimestamp(ts, tz=app.tasks.tz).strftime("%Y-%m-%d") if ts else "?"  # noqa: E731
    cut = lambda s, n=160: _clean(s, n)  # noqa: E731
    parts, items = [], {}
    for i, x in enumerate(batch, 1):
        items[str(i)] = (x["kind"], x["id"])
        if x["kind"] == "dir":
            f = facts[x["id"]]
            try:
                tools = "、".join(json.loads(x.get("tools") or "[]"))
            except ValueError:
                tools = ""
            parts.append(f"### {i}（一个工作目录）\n路径：{f['path']}\n之前理出的现状：名字「{cut(x.get('name'), 60)}」"
                         + (f"；目标：{cut(x.get('goal'))}" if x.get("goal") else "") + (f"；做到：{cut(x.get('progress'))}" if x.get("progress") else "")
                         + f"\n最后有动静：{day(float(x.get('last_at') or 0))}" + (f"；用过的工具：{tools}" if tools else "") + f"\n程序查到的：\n{_facts_text(f)}")
        else:
            parts.append(f"### {i}（他自己开的一个目标）\n标题：{cut(x.get('title'), 80)}" + (f"\n说明：{cut(x.get('summary'))}" if x.get("summary") else ""))
    return prompts.render("steps/work_belong", nodes=listing(sn), items="\n\n".join(parts)), items


async def belong_step(app: "App", rnd: "Round") -> str:
    """读会话那一段某一圈没有会话可读时调（history_loop.agent_sessions_segment）：取一小批还没看过的目录 / 目标，一次模型调用问它们各属于哪件更大的事。
    闲时才做（这一圈本身只在闲时跑、有会话要读时先读会话），调模型前再看一眼该不该让；一圈只调一次，两批之间至少隔 graph.gap_minutes
    （存量慢慢补，不赶）；没答成的不落任何东西，隔久一点再试。"""
    if not on():
        return ""
    cur = rnd.state.get("cursor") or {}
    if now() < float(cur.get("belong_next_at") or 0):
        rnd.wake(datetime.fromtimestamp(float(cur["belong_next_at"]), tz=app.tasks.tz).isoformat())  # 还没到下一批的时间：到点再来
        return ""

    def read_batch():
        sweep(app)
        sn = snap(app)
        todo = pending(app, sn)
        batch = todo[:max(1, int(gpol("batch", 12)))]
        return len(todo), len(batch), _batch_text(app, sn, batch) if batch else None

    total, count, prepared = await jobs_bg.current().thread(read_batch, kind="goal_read", name="work_graph.batch")
    if not prepared:
        return ""
    gap = max(0.0, float(gpol("gap_minutes", 10))) * 60
    task, items = prepared
    if not await rnd.pause_point():
        return ""
    out: Any = None
    try:
        with switches.scope(FEATURE), model_gate.level(model_gate.IDLE):  # 这次调用归 work_graph 这个总开关：半路关了就撤回
            out = await app.background.model_call(lambda: app.llm.chat_json([{"role": "user", "content": task}], role="tasks", kind="goal.grouping"), stop=rnd.stop)
    except asyncio.CancelledError:
        raise
    except switches.SwitchedOff:
        return ""
    except Exception:  # 这一批没答成：不往外抛，不让读会话那一段这一圈记成出错
        log.warning("work graph belong batch failed", exc_info=True)
    if not isinstance(out, dict):
        fails = int(cur.get("belong_fails") or 0) + 1
        wait = max(gap, 60.0) * 2 ** min(fails, 6)
        rnd.save(cursor={"belong_next_at": now() + wait, "belong_fails": fails})
        rnd.wake(f"{int(wait)}s")
        return ""
    got = settle(app, items, out)
    rest = total - count
    rnd.save(cursor={"belong_next_at": now() + gap if rest else 0, "belong_fails": 0, "belong_seen": int(cur.get("belong_seen") or 0) + count})
    if rest:
        rnd.wake(f"{int(max(gap, 1))}s")
    return i18n.t("loop.projects.belong.note", i18n.effective(app), n=count, linked=got["linked"], left=got["left"])


def install(app: "App") -> None:
    """建表（可重入；模块自己建的表，不动库版本）。"""
    app.db.ensure(SCHEMA)
