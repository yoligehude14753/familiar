# presentation（逆向 F）：卡片创建器工具 -> presentations 表 + embed token `[[widget:<id>]]`；
# 回复正文里出现 token 时把卡片绑定到宿主消息并发 delta.presentation（option 卡即使没写 token 也兜底绑定，一条消息最多挂
# policies/tools.toml options.max_per_message 张，留本轮最早建的那组（同一轮第二组在工具层就报错）；浏览器任务卡、清单卡和文件卡一样，本轮建的没写 token 也挂上）。
# 用法：p = app.presentations.create("option", {...}, session_id)；app.presentations.bind(session_id, message_id, text)
# 图片选择卡 select_images(pid, [序号])、卡片状态 set_state(pid, {...}) 合并后推送（widget.state）。
from __future__ import annotations

import json
import logging
import re
from contextlib import nullcontext
from typing import TYPE_CHECKING, Sequence

from . import cards
from ..base import design, jsonx
from ..store import tables
from ..store.db import dumps, new_id, now
from ..store.events import DELTA_PRESENTATION

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..store.db import DB

log = logging.getLogger(__name__)
KINDS = cards.PRESENTATION_KINDS  # 登记表（cards.py）里存在 presentations 表的卡种
TOKEN = re.compile(r"\[\[(?:hatch_)?widget:([a-z]+_[0-9a-f]{12})\]\]")
_REF = re.compile(r"^\s*(?:\[\[)?\s*(?:(?:hatch_)?widget\s*:\s*)?([a-z]+_[0-9a-f]{12})\s*(?:\]\])?\s*$")


def card_id(ref) -> str:
    """模型给的卡片引用 → presentation_id：认 [[widget:wgt_…]]、widget:wgt_…、光写 wgt_…（带不带方括号、前后空白都行）；认不出返回空串。"""
    m = _REF.match(str(ref or ""))
    return m.group(1) if m else ""
ALWAYS_BIND = ("option",)  # 漏写 token 也要显示的卡（只认本轮建的，cards-widgets W01）
TURN_BIND = ("file", "letter", "generic_list", "browser_task", "image", "workflow_run", "html_widget", "image_picker", "module_switch", "forget")  # 回复结束时本轮建的这些卡漏写 token 也挂上（浏览器任务卡上有停止和接管；清单卡 F69）


def token(pid: str) -> str:
    return f"[[widget:{pid}]]"


def lazy_widget_card(card: dict) -> dict:
    """只裁剪当前连接的副本。历史和持久事件共用同一个卡片版本地址。"""
    if card.get("kind") != "html_widget" or not (pid := card.get("presentation_id")):
        return card
    data = card.get("data")
    html = data.get("html") if isinstance(data, dict) else None
    if not isinstance(html, str) or len(html) <= 16_384:
        return card
    preview = data.copy()
    del preview["html"]
    preview["widget_html_url"] = f"/v1/presentations/{pid}/html"
    return {**card, "data": preview}


def widget_page_start(messages: list[dict]) -> int:
    """旧阅读器只能显示完整的内联文档。保留最近一张，前面的按消息边界翻页。"""
    used = 0
    for index in range(len(messages) - 1, -1, -1):
        size = sum(len(html.encode("utf-8")) for card in messages[index]["presentations"]
                   if card["kind"] == "html_widget" and card["data"].get("annual_report") is True
                   and isinstance(html := card["data"].get("html"), str))
        if size and used and used + size > 128 * 1024:
            return index + 1
        used += size
    return 0


HOST_CHECK = "warn"  # 卡的宿主会话看不到时：warn = 记日志 + 计数（hidden_hosts），error = 直接拒绝。先 warn，计数清零后转 error（共性分析 R3-1）
hidden_hosts: dict[str, int] = {}  # 宿主种类 → 次数；测试和排查读它（进程内累计）


class HiddenHostError(ValueError):
    pass


PATCH_COLS = frozenset(tables.TABLES["presentations"].mirror_cols) - {"presentation_id"}  # patch / put / upsert_row 的列白名单（随登记表走）


class Presentations:
    def __init__(self, app: "App", db: "DB", bus: "EventBus"):
        self.app = app
        self.db = db
        self.bus = bus

    def create(self, kind: str, data: dict, session_id: str | None, *, message_id: str | None = None) -> dict:
        if kind not in KINDS:
            raise ValueError(f"presentation kind 必须是 {KINDS}")
        pid = new_id("wgt")
        if kind == "option":  # 每个选项一个稳定 id：<presentation_id>:<序号从 1 起>。选项只有文字和 id：没有「只收起」之类的标记（点了哪个就是他说了哪句，UNIFY-SPEC §1）
            data = {**data, "options": [{**{k: v for k, v in o.items() if k != "dismiss"}, "option_id": f"{pid}:{i}"} for i, o in enumerate(data.get("options") or [], 1)]}
        self.put({"presentation_id": pid, "kind": kind, "data": dumps(data), "session_id": session_id, "created_at": now(),
                  **({"message_id": message_id} if message_id else {})})
        return {"presentation_id": pid, "kind": kind, "embed_token": token(pid),
                "note": "把 embed_token 原样写进你的回复正文，卡片才会显示给用户。"}

    def create_attached(self, kind: str, data: dict, session_id: str, message_id: str) -> dict:
        """建卡并直接挂到一条已有的消息上（选项补充）：一次写事务落库，再发一条 delta.presentation。
        等价于 create + attach_ids，少两次写事务（挂卡那两次是 UPDATE 同一行）。返回挂卡事件（同 attach_ids 的一项）。"""
        made = self.create(kind, data, session_id, message_id=message_id)
        row = self.db.one("SELECT * FROM presentations WHERE presentation_id=?", (made["presentation_id"],))
        return self._attach_event(row, session_id, message_id)

    # ---------- 写接口：卡片行只从这里写（别的模块调这几个，不自己写 SQL） ----------
    def _w(self, c=None, db=None):
        """写事务：调用方已开着的（c）接着用，否则自己开一个（db 缺省主库，遗忘钩子传备份包副本）。"""
        return nullcontext(c) if c is not None else (db or self.db).write()

    def put(self, row: dict, *, c=None) -> None:
        """新建一张卡：row 里要有 presentation_id、kind、data（JSON 字符串）、session_id、created_at；其余列（message_id、state）可选。"""
        self._check_host(row)
        row = self._with_options(row)
        keys = [k for k in row if k in PATCH_COLS | {"presentation_id"}]
        with self._w(c) as cx:
            cx.execute(f"INSERT INTO presentations({','.join(keys)}) VALUES({','.join('?' for _ in keys)})", [row[k] for k in keys])

    def _check_host(self, row: dict) -> None:
        """卡行只从 put 写，宿主会话必须是用户看得到的（点通知 / 回复归属都靠它）；宿主是 task / subagent 会话就是 F20「消息不存在」那一类。
        调用方该用 session_store.visible_session(sid) 换成可见会话再建卡。"""
        from .session_store import HIDDEN_KINDS

        sid = row.get("session_id")
        if not sid:
            return
        try:
            r = self.db.one("SELECT kind FROM sessions WHERE session_id=?", (sid,))
        except Exception:  # noqa: BLE001  检查本身不能挡建卡
            return
        if not r or r["kind"] not in HIDDEN_KINDS:
            return
        hidden_hosts[r["kind"]] = hidden_hosts.get(r["kind"], 0) + 1
        msg = f"卡 {row.get('presentation_id')}（{row.get('kind')}）的宿主会话 {sid} 是 {r['kind']} 会话，用户看不到；该用 session_store.visible_session 换成可见会话"
        if HOST_CHECK == "error":
            raise HiddenHostError(msg)
        log.warning(msg)

    @staticmethod
    def _with_options(row: dict) -> dict:
        """契约：选项卡（等你选）必须带可点的选项或输入框。没有选项的补「继续 / 取消」并开自由输入（free_input），手机任务卡的按钮带结构化动作（answer / stop）。
        手机任务卡不开自由输入：它的按钮是把动作送进那个任务（answer / stop），自由回答照常走聊天，回来由主模型接着办。"""
        if row.get("kind") != "option":
            return row
        try:
            data = json.loads(row.get("data") or "{}")
        except ValueError:
            return row
        if not isinstance(data, dict) or any(isinstance(o, dict) and o.get("text") for o in data.get("options") or []):
            return row
        pid, phone = row.get("presentation_id") or "", isinstance(data.get("phone"), dict)
        acts = ("answer", "stop") if phone else (None, None)
        opts = [{"text": t, "option_id": f"{pid}:{i}", **({"action": a} if a else {})} for i, (t, a) in enumerate(zip(("继续", "取消"), acts), 1)]
        log.warning("选项卡 %s 没有选项，补了「继续 / 取消」和自由输入", pid)
        return {**row, "data": dumps({**data, "options": opts, **({} if phone else {"free_input": True})})}

    def patch(self, pid: str, *, c=None, db=None, **cols) -> int:
        """改卡的列（白名单 PATCH_COLS，白名单外抛错）；dict 值自动转成 JSON 文本。"""
        bad = set(cols) - PATCH_COLS
        if bad or not cols:
            raise ValueError(f"presentations 不能改这些列：{sorted(bad) or '（没有要改的列）'}")
        vals = [dumps(v) if isinstance(v, (dict, list)) else v for v in cols.values()]
        with self._w(c, db) as cx:
            return cx.execute(f"UPDATE presentations SET {', '.join(f'{k}=?' for k in cols)} WHERE presentation_id=?", (*vals, pid)).rowcount

    def drop(self, pids: list[str], *, session_id: str | None = None, unattached: bool = False, c=None, db=None) -> int:
        """删卡；unattached=True 只删还没挂到消息上的，session_id 给了只删这个会话的。"""
        n = 0
        with self._w(c, db) as cx:
            for pid in pids:
                sql, args = "DELETE FROM presentations WHERE presentation_id=?", [pid]
                if unattached:
                    sql += " AND message_id IS NULL"
                if session_id is not None:
                    sql += " AND session_id=?"
                    args.append(session_id)
                n += cx.execute(sql, args).rowcount or 0
        return n

    def upsert_row(self, row: dict, *, c=None) -> None:
        """桌面混合执行的镜像行：只收白名单里的列，未知列丢弃。"""
        keys = [k for k in row if k in PATCH_COLS | {"presentation_id"}]
        if not keys:
            return
        with self._w(c) as cx:
            have = {r[1] for r in cx.execute("PRAGMA table_info(presentations)")}
            keys = [k for k in keys if k in have]
            cx.execute(f"INSERT OR REPLACE INTO presentations({','.join(keys)}) VALUES({','.join('?' for _ in keys)})", [row[k] for k in keys])

    def get(self, pid: str) -> dict:
        r = self.db.one("SELECT * FROM presentations WHERE presentation_id=?", (pid,))
        if not r:
            raise KeyError(f"卡片不存在：{pid}")
        r["data"], r["state"] = jsonx.loads_obj(r["data"], {}), jsonx.loads_obj(r["state"], {})  # data / state 读坏按空对象（读不到 = 没有这个键）
        return r

    def bind(self, session_id: str, message_id: str, text: str, since: float | None = None, always: bool = True) -> list[dict]:
        """把正文里引用的卡片（以及本会话未绑定的 option 卡）挂到 message_id，逐个发 delta.presentation。
        since：回复结束时给本轮开始时间，本会话这一轮建的文件卡 / 简报卡没写 token 也挂上（模型常忘写 token，文件不能因此丢）。
        顺序：正文引用的 → 本轮文件卡 → option 卡（option 放最后）。always=False：不顺带挂 option 卡（一轮拆成几条时只挂到最后一条，B:reply-style）。
        option 兜底同样只认 since 之后建的；没给 since 只挂正文里写了 token 的。"""
        ids = list(dict.fromkeys(TOKEN.findall(text or "")))  # 按出现顺序、去重：同一条消息里多个 token 就按正文顺序挂
        rows = [self.db.one("SELECT * FROM presentations WHERE presentation_id=? AND message_id IS NULL", (i,)) for i in ids]
        rows = [r for r in rows if r]
        seen = {r["presentation_id"] for r in rows}
        self._drop_foreign_tokens(message_id, text, seen)
        if since is not None:
            q = ",".join("?" * len(TURN_BIND))
            rows += [r for r in self.db.all(f"SELECT * FROM presentations WHERE session_id=? AND message_id IS NULL AND kind IN ({q}) AND created_at>=?"
                                            " ORDER BY created_at, rowid", (session_id, *TURN_BIND, since)) if r["presentation_id"] not in seen]
            seen = {r["presentation_id"] for r in rows}
        q = ",".join("?" * len(ALWAYS_BIND))
        # option 兜底只挂本轮（created_at >= since）建的；没给 since（定时任务结果等 post_agent_message、中间回复）不兜底（cards-widgets W01/W03）
        rows += [] if not always or since is None else [r for r in self.db.all(
            f"SELECT * FROM presentations WHERE session_id=? AND message_id IS NULL AND kind IN ({q}) AND created_at>=? ORDER BY created_at, rowid",
            (session_id, *ALWAYS_BIND, since)) if r["presentation_id"] not in seen]
        rows = self._cap_options(session_id, rows)
        return [self._attach(r, session_id, message_id) for r in rows]

    def _drop_foreign_tokens(self, message_id: str, text: str, bindable: set[str]) -> None:
        """模型把更早消息里的 [[widget:…]] 抄进新回复（卡已挂在别的消息上，或根本不存在）：挂不过来，库里这条正文却留着那个 token，
        下一轮发给模型的历史会带着它（它以为这条消息有卡、还会接着抄）。这里把挂不上的 token 从这条消息的库内正文里去掉；
        卡本身和旧消息不动；本消息自己的卡、还没挂的卡不算。端上本来就不显示 token，所以用户看到的不变（docs/design/options.md §2.3）。"""
        stale = []
        for pid in dict.fromkeys(TOKEN.findall(text or "")):
            if pid in bindable:
                continue
            r = self.db.one("SELECT message_id FROM presentations WHERE presentation_id=?", (pid,))
            if r is None or (r["message_id"] and r["message_id"] != message_id):
                stale.append(pid)
        if not stale or not message_id:
            return
        row = self.db.one("SELECT content FROM messages WHERE message_id=?", (message_id,))
        if not row or not row["content"]:
            return
        body = TOKEN.sub(lambda m: "" if m.group(1) in stale else m.group(0), row["content"]).rstrip()
        if body != row["content"].rstrip():
            self.app.session_store.message_patch(message_id, content=body)

    def _cap_options(self, session_id: str, rows: list[dict]) -> list[dict]:
        """一条消息最多挂 max_per_message 张 option 卡：留最早建的（模型多半已经在正文里提到它），多出来的不挂、不删
        （工具层同一轮第二组已经报错，这里只是兜底；不挂的卡不会再被以后的回复挂上，因为兜底只认本轮建的）。"""
        cap = max(0, int(design.policy("tools").get("options.max_per_message", 1)))
        opts = [r for r in rows if r["kind"] == "option"]
        if len(opts) <= cap:
            return rows
        keep = {r["presentation_id"] for r in sorted(opts, key=lambda r: r["created_at"])[:cap]}
        return [r for r in rows if r["kind"] != "option" or r["presentation_id"] in keep]

    def rehost(self, from_session: str, to_session: str, message_id: str, kinds: tuple = ("file",)) -> list[dict]:
        """定时任务在隐藏会话里产出的文件卡，改挂到它发进主聊天的那条消息上。"""
        q = ",".join("?" * len(kinds))
        rows = self.db.all(f"SELECT * FROM presentations WHERE session_id=? AND kind IN ({q}) ORDER BY created_at, rowid", (from_session, *kinds))
        return [self._attach(r, to_session, message_id, move=True) for r in rows]

    def attach_ids(self, pids: list[str], session_id: str, message_id: str) -> list[dict]:
        """代码挂卡（投递回合的简报卡，cards-widgets W04）：还没挂的卡挂到 message_id 并改归 session_id，不依赖模型抄 token。"""
        out = []
        if pids:
            q = ",".join("?" * len(pids))
            loose = [r["presentation_id"] for r in self.db.all(f"SELECT presentation_id FROM presentations WHERE session_id IS NULL AND presentation_id IN ({q})", pids)]
            if loose:  # 正文里抄了 token 的已经挂上：只补归属会话；建卡时就带了会话的（选项补充）没有要补的，不开写事务
                with self.db.write() as c:
                    c.executemany("UPDATE presentations SET session_id=? WHERE presentation_id=?", [(session_id, x) for x in loose])
        for pid in pids:
            r = self.db.one("SELECT * FROM presentations WHERE presentation_id=? AND message_id IS NULL", (pid,))
            if r:
                out.append(self._attach(r, session_id, message_id, move=True))
        return out

    def _attach(self, r: dict, session_id: str, message_id: str, move: bool = False) -> dict:
        with self.db.write() as c:
            if move:
                c.execute("UPDATE presentations SET message_id=?, session_id=? WHERE presentation_id=?", (message_id, session_id, r["presentation_id"]))
            else:
                c.execute("UPDATE presentations SET message_id=? WHERE presentation_id=?", (message_id, r["presentation_id"]))
        return self._attach_event(r, session_id, message_id)

    def _attach_event(self, r: dict, session_id: str, message_id: str) -> dict:
        ev = {"session_id": session_id, "host_message_id": message_id, "presentation_id": r["presentation_id"],
              "attached_to": message_id,
              "kind": r["kind"], "data": jsonx.loads_obj(r["data"], {}), "state": jsonx.loads_obj(r["state"], {}), "inline": r["kind"] == "option",
              "update": False}
        self.bus.emit(DELTA_PRESENTATION, ev)
        return ev

    def discard(self, session_id: str, tokens: list[str]) -> None:
        """删掉预建但没挂上的卡（投递回合最后没发）。"""
        ids = [i for t in tokens for i in TOKEN.findall(t)]
        if ids:
            with self.db.write() as c:
                c.executemany("DELETE FROM presentations WHERE presentation_id=? AND message_id IS NULL AND session_id=?", [(i, session_id) for i in ids])

    def for_message(self, message_id: str) -> list[dict]:
        # attached_to：这张卡挂在哪条消息上（= message_id）。端上拿它确认「这段正文对应的就是这张卡」，不再靠 token 猜（card-split）
        return self.for_messages([message_id]).get(message_id, [])

    def for_messages(self, message_ids: Sequence[str]) -> dict[str, list[dict]]:
        """批量取挂在这些消息上的卡：按消息归组，组内顺序同 for_message（选项卡排最后，再按创建时间与 rowid）。"""
        ids = [str(mid) for mid in dict.fromkeys(message_ids) if mid]
        out: dict[str, list[dict]] = {mid: [] for mid in ids}
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            rows = self.db.all(
                f"SELECT * FROM presentations WHERE message_id IN ({','.join('?' * len(chunk))})"
                " ORDER BY kind='option', created_at, rowid",
                chunk,
            )
            for r in rows:
                out[r["message_id"]].append({
                    **r, "attached_to": r["message_id"], "data": jsonx.loads_obj(r["data"], {}), "state": jsonx.loads_obj(r["state"], {}),
                })
        return out

    def option_at(self, pid: str, index: int | None = None, option_id: str | None = None) -> tuple[str, int, dict]:
        """option 卡上的某一项：(按钮文字, 从 1 起的编号, 这一项的结构)。只读，不标选中（手机任务卡要等主模型把动作送进任务才标，见 mark_option）；已选过抛 AlreadySelected。"""
        if option_id and not pid:
            pid = option_id.rsplit(":", 1)[0]
        p = self.get(pid)
        if p["kind"] != "option":
            raise ValueError("只有 option 卡能选")
        if p["state"].get("selectedText"):
            raise AlreadySelected(f"这张选项卡已经选过：{p['state']['selectedText']}")
        opts = p["data"]["options"]
        if option_id:
            hits = [i for i, o in enumerate(opts, 1) if o.get("option_id", f"{pid}:{i}") == option_id]
            if not hits:
                raise KeyError(f"选项不存在：{option_id}")
            index = hits[0]
        if index is None or not 1 <= int(index) <= len(opts):
            raise ValueError(f"选项编号 1–{len(opts)}")
        index = int(index)
        return opts[index - 1]["text"], index, opts[index - 1]

    def mark_option(self, pid: str, index: int) -> str:
        """把 option 卡的这一项标成选中：状态持久化到 presentations.state，并发 delta.presentation（update=true）。只能选一次。"""
        text, index, opt = self.option_at(pid, index)
        p = self.get(pid)
        state = {"selectedText": text, "selectedIndex": index, "selectedOptionId": opt.get("option_id", f"{pid}:{index}"),
                 "selectedAt": int(now() * 1000)}
        with self.db.write() as c:
            c.execute("UPDATE presentations SET state=? WHERE presentation_id=?", (dumps(state), pid))
        self.bus.emit(DELTA_PRESENTATION, {"session_id": p["session_id"], "host_message_id": p["message_id"], "presentation_id": pid,
                                               "kind": "option", "data": p["data"], "state": state, "inline": True, "update": True})
        return text

    def select_text(self, pid: str, text: str) -> str:
        """自由输入回答（选项卡 data.free_input=true，没有可点的选项时 Core 兜底开的）：文字当他说的话发进会话，卡记成已答。
        状态与点选项同形，只把 selectedIndex 记成 0、selectedOptionId 记成空串（端上按 selectedText 判断已答，不用区分点没点按钮）。
        返回要代发的文字；这张卡不支持自由输入 / 已经答过都抛错。"""
        p = self.get(pid)
        if p["kind"] != "option" or p["data"].get("free_input") is not True:
            raise ValueError("这张卡没有自由输入")
        if p["state"].get("selectedText"):
            raise AlreadySelected(f"这张选项卡已经答过：{p['state']['selectedText']}")
        text = str(text or "").strip()
        if not text:
            raise ValueError("回话不能是空的")
        state = {"selectedText": text, "selectedIndex": 0, "selectedOptionId": "", "selectedAt": int(now() * 1000)}
        with self.db.write() as c:
            c.execute("UPDATE presentations SET state=? WHERE presentation_id=?", (dumps(state), pid))
        self.bus.emit(DELTA_PRESENTATION, {"session_id": p["session_id"], "host_message_id": p["message_id"], "presentation_id": pid,
                                          "kind": "option", "data": p["data"], "state": state, "inline": True, "update": True})
        return text

    def select_option(self, pid: str, index: int | None = None, option_id: str | None = None) -> str:
        """选中一键选项：状态持久化到 presentations.state，并发 delta.presentation（update=true）。只能选一次。"""
        if option_id and not pid:
            pid = option_id.rsplit(":", 1)[0]
        _, index, _ = self.option_at(pid, index, option_id)
        return self.mark_option(pid, index)

    def select_list(self, pid: str, index: int) -> str:
        """清单卡点一项（cards-widgets §5.3）：只有带 sendText 的项能点，每张清单只点一次；状态存 state，发 delta.presentation(update=true)。返回要代发的文字。"""
        p = self.get(pid)
        if p["kind"] != "generic_list":
            raise ValueError("只有清单卡能点选")
        if p["state"].get("selectedText"):
            raise AlreadySelected(f"这张清单已经点过：{p['state']['selectedText']}")
        items = p["data"].get("items") or []
        if not 1 <= int(index) <= len(items):
            raise ValueError(f"条目编号 1–{len(items)}")
        index = int(index)
        text = items[index - 1].get("sendText") or ""
        if not text:
            raise ValueError("这一项不能点")
        state = {"selectedIndex": index, "selectedText": text, "selectedAt": int(now() * 1000)}
        self._update_state(p, state)
        return text

    def select_images(self, pid: str, indices: list[int]) -> str:
        """图片选择卡点选（照 select_list）：indices 从 1 起；multiple=false 只能选一张，最多 max_select 张；每张卡只选一次。
        状态存 state（selectedIndexes、selectedArtifactIds），发 delta.presentation(update=true)。返回要作为用户消息发进会话的文字。"""
        p = self.get(pid)
        if p["kind"] != "image_picker":
            raise ValueError("只有图片选择卡能选图")
        if p["state"].get("selectedText"):
            raise AlreadySelected(f"这张图片选择卡已经选过：{p['state']['selectedText']}")
        imgs = p["data"].get("images") or []
        if not isinstance(indices, list) or not indices or any(type(i) is not int for i in indices):
            raise ValueError("indices 必须是非空整数数组（图片编号从 1 起）")
        idx = sorted(set(indices))
        if any(not 1 <= i <= len(imgs) for i in idx):
            raise ValueError(f"图片编号 1–{len(imgs)}")
        cap = int(p["data"].get("max_select") or len(imgs)) if p["data"].get("multiple") else 1
        if len(idx) > cap:
            raise ValueError(f"最多选 {cap} 张")
        names = [str(imgs[i - 1].get("label") or imgs[i - 1].get("name") or f"第 {i} 张") for i in idx]
        text = ("选了：" if len(idx) > 1 else "选这张：") + "、".join(names)
        state = {"selectedIndexes": idx, "selectedArtifactIds": [imgs[i - 1].get("artifact_id") for i in idx],
                 "selectedText": text, "selectedAt": int(now() * 1000)}
        self._update_state(p, state)
        return text

    def restore_state(self, pid: str, state: dict) -> None:
        """点选之后话没能发出去：把卡的 state 退回点选之前并推给各端（只在 chat_rpc 的点选入口用）。卡已经没了就算了。"""
        try:
            p = self.get(pid)
        except KeyError:
            return
        self._update_state(p, state)

    def set_state(self, pid: str, patch: dict) -> dict:
        """合并更新卡片状态并推给各端（widget.state）。选择类字段（selected*）由端上点选写，这里不让改。返回合并后的 state。"""
        p = self.get(pid)
        if p["kind"] in cards.ACTION_KINDS:
            raise ValueError("这张卡的状态由程序维护，不能改")
        bad = [k for k in patch if str(k).startswith("selected") or (p["kind"] == "file" and k in {"openedAt", "lastOpenedAt", "lastOpenFailedAt", "lastOpenOk"})]
        if bad:
            raise ValueError(f"{', '.join(bad)} 由用户点选写入，不能改")
        state = {**p["state"], **patch}
        self._update_state(p, state)
        return state

    def opened(self, pid: str, *, artifact_id: str | None, ok: bool | None) -> dict:
        """简报沿用原打开事件。文件只收对应产物的预览结果，失败不改上次成功时间。"""
        p = self.get(pid)
        state = dict(p["state"])
        t = int(now() * 1000)
        if p["kind"] == "file":
            if not isinstance(artifact_id, str) or not artifact_id or artifact_id != p["data"].get("artifact_id"):
                raise ValueError("artifact_id 与文件卡不匹配")
            if not isinstance(ok, bool):
                raise ValueError("文件预览结果 ok 必须是布尔值")
            state["lastOpenOk"] = ok
            if not ok:
                state["lastOpenFailedAt"] = t
        elif p["kind"] != "letter" or artifact_id is not None or ok is not None:
            raise ValueError("只有简报卡或匹配的文件卡能标记打开")
        if p["kind"] == "letter" or ok:
            state.update(openedAt=state.get("openedAt") or t, lastOpenedAt=t)
        self._update_state(p, state)
        return state

    def briefings(self, goal_id: str) -> list[dict]:
        """这个目标的简报（cards-widgets §7.4，对应 Muse briefings[]）：夜间学习建的 letter 卡，新的在前；
        last_opened_at = 最后一次在聊天里打开的时间（presentations.opened 写的 state.lastOpenedAt），没打开过为 None。"""
        rows = self.db.all("SELECT presentation_id, data, state, created_at FROM presentations WHERE kind='letter' AND "
                           f"{jsonx.sql_meta('data', '$.goal_id')}=?"
                           " ORDER BY created_at DESC, rowid DESC", (goal_id,))
        out = []
        for r in rows:
            d, st = jsonx.loads_obj(r["data"], {}), jsonx.loads_obj(r["state"], {})
            out.append({"presentation_id": r["presentation_id"], "artifact_id": d.get("artifact_id"), "title": d.get("title") or "",
                        "created_at": int(r["created_at"] * 1000), "last_opened_at": st.get("lastOpenedAt")})
        return out

    def _update_state(self, p: dict, state: dict) -> None:
        with self.db.write() as c:
            c.execute("UPDATE presentations SET state=? WHERE presentation_id=?", (dumps(state), p["presentation_id"]))
        self.push_state({**p, "state": state})

    def push_state(self, p: dict) -> None:
        """把卡片当前 state 推给各端（delta.presentation update=true）。已在别处选过（already_selected）时也推一次，
        端上按服务端 state 刷新卡片，不回滚成可选（CONTRACT already_selected）。"""
        state = p["state"]
        payload = {"session_id": p["session_id"], "host_message_id": p["message_id"], "presentation_id": p["presentation_id"],
                   "kind": p["kind"], "data": p["data"], "state": state, "inline": p["kind"] == "option", "update": True}
        if p["kind"] == "forget":
            # 遗忘卡的 data 里有话题名：在线端收完整更新，但 events 补推表只落 id / kind / state，
            # 不让已经忘掉的说法借这条状态事件写回持久事件日志；重连按 chat.history 的卡为准。
            self.bus.emit(DELTA_PRESENTATION, payload, stored_payload={k: v for k, v in payload.items() if k != "data"})
            return
        self.bus.emit(DELTA_PRESENTATION, payload)


    def refresh_idea(self, idea_id: str) -> None:
        """点子状态变了（开始执行 / 完成 / 失败 / 忽略）：聊天里已挂出的这张点子卡发 delta.presentation(update=true)，
        端上不用重拉 chat.history 就能从“就这么办”变成“查看进度”（cards-widgets §8.3）。点子没了就标过期。"""
        rows = self.db.all("SELECT * FROM presentations WHERE kind='idea' AND message_id IS NOT NULL"
                           f" AND {jsonx.sql_meta('data', '$.idea_id')}=?", (idea_id,))
        if not rows:
            return
        try:
            live = self.app.ideas.card(idea_id)
        except KeyError:
            live = {"status": "expired", "show_do_it_button": False}
        for r in rows:
            data = {**jsonx.loads_obj(r["data"], {}), **live}
            self.bus.emit(DELTA_PRESENTATION, {"session_id": r["session_id"], "host_message_id": r["message_id"], "presentation_id": r["presentation_id"],
                                                   "kind": "idea", "data": data, "state": jsonx.loads_obj(r["state"], {}), "inline": False, "update": True})

    # ---------- 引用一张卡（F27，cards-widgets §11；Muse reply_to_target = presentation{presentation_event_id}） ----------
    def quote_target(self, pid: str, sid: str | None = None) -> dict:
        """被引用的卡：已挂到某条可见消息上的 presentation；返回卡行（带 data）。不在 / 没挂 / 不在这个会话 → KeyError。"""
        r = self.db.one("SELECT * FROM presentations WHERE presentation_id=? AND message_id IS NOT NULL", (str(pid or ""),))
        if not r or (sid is not None and r["session_id"] != sid) or not self.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (r["message_id"],)):
            raise KeyError(f"没有这张卡：{pid}")
        return {**r, "data": jsonx.loads_obj(r["data"], {})}


def card_title(kind: str, data: dict) -> str:
    """引用条、引用摘要用的卡片标题（端上的引用条也是这个口径）。"""
    d = data or {}
    t = str(d.get("title") or d.get("name") or (d.get("browserTask") or {}).get("title") or "").strip()
    if not t and kind == "option":
        t = " / ".join(str(o.get("text") or "") for o in d.get("options") or [])
    if not t and kind == "local_map":
        t = "、".join(str(x.get("name") or "") for x in d.get("places") or [])
    if not t and kind == "generic_list":
        t = "、".join(str(x.get("title") or "") for x in (d.get("items") or [])[:3])
    if not t and kind == "external_link":
        t = str(d.get("domain") or "")
    if not t and kind == "proactive_card":
        items = d.get("items") or []
        if len(items) == 1:
            return str(items[0].get("seen") or "")
        if items:
            from ..initiative.proactive_exits import EXECUTE_ACTIONS

            waiting = 0
            completed = True
            for it in items:
                execute = (it.get("button") or {}).get("action") in EXECUTE_ACTIONS
                progress = it.get("progress")
                if it.get("status") == "new" and not progress and execute:
                    waiting += 1
                done = progress.get("state") in ("done", "closed") if progress else it.get("exit") == "done" and not execute
                completed &= it.get("status") in ("new", "acted") and done
            if 0 < waiting < len(items):
                return f"共 {len(items)} 条 · 待确认 {waiting}"
            label = "待确认" if waiting else "已完成" if completed else "主动发现"
            return f"{label} · {len(items)} 条"
    return t


KIND_ZH = {"option": "选项", "idea": "点子卡", "file": "文件", "letter": "简报", "generic_list": "清单", "external_link": "链接卡",
           "browser_task": "浏览器任务卡", "navigation": "卡片", "local_map": "地点卡", "image": "图片", "html_widget": "网页卡", "image_picker": "图片选择",
           "proactive_card": "主动卡", "forget": "遗忘卡"}


def card_excerpt(kind: str, data: dict) -> str:
    """给模型看的被引卡片摘要：类型 + 标题 + 关键内容，让它知道用户在说哪张卡（不是宿主消息整条）。"""
    d = data or {}
    bits = [KIND_ZH.get(kind, "卡片"), f"「{card_title(kind, d)}」" if card_title(kind, d) else ""]
    if kind == "letter" and d.get("points"):
        bits.append("要点：" + "；".join(str(x) for x in d["points"][:5]))
    elif kind == "generic_list":
        bits.append("条目：" + "；".join(str(x.get("title") or "") for x in (d.get("items") or [])[:8]))
    elif kind == "external_link":
        bits.append(str(d.get("url") or ""))
    elif kind == "local_map":
        bits.append("；".join(f"{x.get('name', '')} {x.get('address', '')}".strip() for x in d.get("places") or []))
    elif kind == "idea" and d.get("summary"):
        bits.append(str(d["summary"]))
    elif kind == "file":
        bits.append(str(d.get("name") or d.get("path") or ""))
    elif kind == "proactive_card":
        bits.append("；".join(f"看到了{x.get('seen') or ''}，{x.get('did') or ''}".strip() for x in (d.get("items") or [])[:8]))
    return " ".join(b for b in bits if b).strip()


def card_refs(kind: str, data: dict, lang: str = "zh") -> str:
    """主动产出卡背后的产物（artifact_id + 工作区路径）：卡是后台做的，主聊天的模型没见过这些 id；他在卡上说「再改一版」时，
    要能找回原产物和它所在的项目目录接着做。其余卡返回空。"""
    if kind != "proactive_card":
        return ""
    refs = []
    for it in (data or {}).get("items") or []:
        aid = str(it.get("artifact_id") or "")
        if not aid:
            continue
        path = str((it.get("file") or {}).get("path") or "")
        refs.append(f"「{it.get('title') or it.get('topic') or (it.get('file') or {}).get('title') or ''}」{aid}" + (f" {path}" if path else ""))
    if not refs:
        return ""
    return ("[Products behind this card: " if lang == "en" else "[这张卡背后的产物：") + "；".join(refs) + "]"


class AlreadySelected(Exception):
    """选项卡 / 清单卡已经选过（RPC code=already_selected）。"""


def render_card(kind: str, data: dict, pid: str = "") -> str:
    """CLI 文本卡片。"""
    bar = "─" * 40
    if kind == "option":
        lines = [f"[选项 {pid}]"] + [f"  ({i}) {o['text']}" for i, o in enumerate(data.get("options", []), 1)]
        lines.append(f"  选择：pam options pick {pid} <编号>")
        return "\n".join(lines)
    if kind == "idea":
        body = [f"┌ 点子 · {data.get('title', '')}", f"│ {data.get('summary', '')}"]
        if data.get("date_label"):
            body.append(f"│ {data['date_label']}")
        if data.get("idea_id"):
            body.append(f"│ 就这么办：pam ideas do {data['idea_id']}")
        return "\n".join(body) + "\n└" + bar
    if kind == "file":
        size = data.get("size") or 0
        info = [data.get("ext") or data.get("kind", ""), f"{size / 1024:.1f} KB" if size else (f"{data['chars']} 字" if data.get("chars") else "")]
        if data.get("pages"):
            info.append(f"{data['pages']} {UNIT_ZH.get(data.get('page_unit', 'pages'), '页')}")
        return (f"┌ 文件 · {data.get('title', '')}\n│ {data.get('name') or data.get('path', '')}  ({', '.join(x for x in info if x)})"
                f"\n│ 下载：{data.get('url', '')}\n└{bar}")
    if kind == "letter":
        head = f"{data.get('emoji', '')} {data.get('title', '')}".strip()
        return f"┌ 简报 · {head}\n│ {data.get('byline', '')}\n│ {data.get('body_preview', '')}\n│ 全文：{data.get('path', '')}\n└{bar}"
    if kind == "generic_list":
        lines = [f"┌ {data.get('title', '清单')}"]
        for it in data.get("items", []):
            lines.append(f"│ • {it.get('title', '')}" + (f"：{it['subtitle']}" if it.get("subtitle") else ""))
        return "\n".join(lines) + "\n└" + bar
    if kind == "image":  # chat-messages E21：一张或几张图（data.images[].url 是 /v1/artifacts/{id}/file）
        lines = [f"┌ 图片 · {data.get('caption') or len(data.get('images') or [])}"]
        lines += [f"│ {im.get('alt') or ''} {im.get('url', '')}".rstrip() for im in data.get("images") or []]
        return "\n".join(lines) + "\n└" + bar
    if kind == "local_map":
        lines = [f"┌ 地点 · {data.get('title', '')}"]
        for pl in data.get("places", []):
            lines.append(f"│ {pl.get('name', '')}：{pl.get('address', '')}" + (f"（{pl['note']}）" if pl.get("note") else ""))
        return "\n".join(lines) + "\n└" + bar
    if kind == "proactive_card":
        lines = []
        for it in data.get("items") or []:
            head = {"done": "做了", "one_step": "备好了", "suggest": "建议"}.get(it.get("exit"), "")
            lines += [f"│ 看到了：{it.get('seen', '')}" if it.get("seen") else "", f"│ {head + '：' if head else ''}{it.get('did', '')}",
                      f"│ [{(it.get('button') or {}).get('label', '')}]" + (f"  [{it['dismiss']['label']}]" if it.get("dismiss") else "") + f"  {it.get('item_id', '')}"]
        return "┌ 主动\n" + "\n".join(x for x in lines if x) + "\n└" + bar
    if kind == "external_link":
        return f"┌ 链接 · {data.get('title', '')}\n│ {data.get('url', '')}\n│ {data.get('description', '')}\n└{bar}"
    return f"[{kind}] {json.dumps(data, ensure_ascii=False)[:200]}"


UNIT_ZH = {"slides": "页", "pages": "页", "sheets": "个工作表", "rows": "行"}


_REPLY_TAG = re.compile(r"\[\[\s*reply\s*:[^\]\n]{0,64}\]\]\n?", re.I)  # B:react-core RC-QUOTE-8；[u……] 落库前已按本轮给过的标签剥掉，这里不再按形状剥


def strip_tokens(text: str) -> str:
    return _REPLY_TAG.sub("", TOKEN.sub("", text or "")).rstrip()


# 认不出的卡片标记（D28）：模型把 `[[widget:options]]` 这种占位写法写进正文时，TOKEN 认不出（它只认 `[a-z]+_[0-9a-f]{12}` 的 id）
# ⇒ 挂不上卡；端上按自己的正则也认不出 ⇒ 整段原样露给用户。回复入库前一律剥掉，剥一条留一条 warn。
_CARD_MARKER = re.compile(r"\[\[\s*(?:hatch_)?widget\s*[:：][^\[\]\n]{0,200}\]\]", re.I)


def strip_card_markers(text: str) -> str:
    """正文里认不出的 `[[widget:…]]` 标记整段剥掉（合法的 token 留着 —— 挂卡要靠它认领），每剥一条留一条 warn 日志。"""
    out = text or ""
    if not _CARD_MARKER.search(out):
        return text

    def _drop(m: re.Match) -> str:
        if TOKEN.fullmatch(m.group(0)):  # 合法 token：原样留着，bind 要按它把卡认领到这条正文上
            return m.group(0)
        log.warning("drop unparsable card marker %r", m.group(0))
        return ""

    return _CARD_MARKER.sub(_drop, out).rstrip()


_MD = [(re.compile(r"```[a-zA-Z0-9_-]*\n?"), ""), (re.compile(r"!\[([^\]]*)\]\([^)]*\)"), r"\1"), (re.compile(r"\[([^\]]+)\]\([^)]*\)"), r"\1"),
       (re.compile(r"^\s{0,3}#{1,6}\s+", re.M), ""), (re.compile(r"^\s{0,3}>\s?", re.M), ""), (re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+", re.M), ""),
       (re.compile(r"(\*\*|__)(.+?)\1"), r"\2"), (re.compile(r"(?<![\w*])[*_]([^*_\n]+)[*_](?![\w*])"), r"\1"), (re.compile(r"~~(.+?)~~"), r"\1"),
       (re.compile(r"`([^`]*)`"), r"\1"), (re.compile(r"^\s*(?:-{3,}|\*{3,})\s*$", re.M), "")]


def plain_preview(text: str, n: int = 140) -> str:
    """通知预览（A3 PU-38）：去掉卡片 token 和 markdown（粗体、标题、列表符号、引用、代码；链接只留文字），空白合并后截到 n 字。"""
    s = strip_tokens(text)
    for pat, rep in _MD:
        s = pat.sub(rep, s)
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


_ANY_TOKEN = re.compile(r"\[\[[^\[\]\n]{0,200}\]\]")
_INTERNAL_ID = re.compile(r"(?<![A-Za-z0-9_])[a-z]{2,12}_[0-9a-f]{8,}(?![A-Za-z0-9_])")
_EMPTY_PAREN = re.compile(r"[（(]\s*[，,;；:：]?\s*[)）]")
_SENTENCE_END = re.compile(r"(?<=[。！？!?])\s*")
# IANA 时区 id（模型照抄时间标签写出的「Asia/Shanghai」）：连同前面的顿号逗号一起去掉，通知里只留本地时间（N8）
_TZ_ID = re.compile(r"[，,、]?\s*(?<![A-Za-z])(?:Africa|America|Antarctica|Asia|Atlantic|Australia|Europe|Indian|Pacific|Etc)/[A-Za-z_]+(?:/[A-Za-z_]+)?")
_REMINDER_HEAD = re.compile(r"^\s*(?:提醒|Reminder)\s*[:：]\s*", re.I)


def notify_line(text: str, n: int = 80, first_sentence: bool = True) -> str:
    """系统通知正文（bot_message.notify_text，N4）：给用户看的一句话。在 plain_preview 之上再去掉任何 [[…]] 记号和内部 id（art_0123abcd…），
    取开头的句子（太短就连下一句）截到 n 字。first_sentence=False（聊天回复）不取句，整段截到 n 字。"""
    s = _TZ_ID.sub("", plain_preview(_ANY_TOKEN.sub("", text or ""), 2000))
    s = re.sub(r"\s+(?=[（），。！？；：、])|(?<=[（），。！？；：、])\s+", "", re.sub(r"\s+", " ", _EMPTY_PAREN.sub("", _INTERNAL_ID.sub("", s)))).strip()
    if not first_sentence:
        return s if len(s) <= n else s[: n - 1].rstrip() + "…"
    out = ""
    for part in _SENTENCE_END.split(s):
        out += part
        if len(out) >= 12:
            break
    out = out.strip() or s
    return out if len(out) <= n else out[: n - 1].rstrip() + "…"


def reply_notify_body(text: str) -> str:
    """聊天回复的通知正文成品（delta.message_done.notify_body）：整段到 300 字，端上通知里回复后追加的回答直接显示它。"""
    return notify_line(text, 300, first_sentence=False)


def notify_body(kind: str, notify_text: str, text: str) -> str:
    """系统通知正文的成品（bot_message.notify_body，M59）：端上直接显示，不再自己洗 Markdown / 内部 id、也不再自己挑用哪段。
    kind：reminder（到点提醒：提醒的事本身）/ reply（聊天回复：整段到 300 字）/ result（任务和主动结果：notify_text 只是正文开头一句时用整条消息，
    notify_text 是另写的摘要时用摘要）。notify_text 是 emit 时已经洗过的那句；text 是消息全文。清完是空的返回空串。"""
    if kind == "reminder":
        return reminder_line(notify_text or text)
    full = notify_line(text, 300, first_sentence=False)
    if kind == "reply":
        return notify_line(notify_text or text, 300, first_sentence=False)
    short = notify_line(notify_text, 100, first_sentence=False)
    if not short:
        return full
    head = short[:-1] if short.endswith("…") else short
    return full if full.startswith(head) else short


def notify_kind(source: str | None, notify_kind_: str | None) -> str:
    """bot_message 归哪一类通知：notify_kind=reminder 是到点提醒；source 是 task / proactive 的是结果；其余是聊天回复。"""
    if notify_kind_ == "reminder":
        return "reminder"
    return "result" if source in ("task", "proactive") else "reply"


def reminder_line(text: str, n: int = 100) -> str:
    """到点提醒的通知正文（notify_kind=reminder，N8）：提醒的事本身，整段不取句（关键字不被截掉），去掉开头的「提醒：」和时区 id。"""
    return _REMINDER_HEAD.sub("", notify_line(text, n, first_sentence=False)) or notify_line(text, n)
