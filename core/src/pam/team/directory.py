# 成员目录（Review §2.3 / FIX-05）：把「成员编号 → 显示名」从一次一次性查询变成进程内的一份 O(1) 表。
#
# 问题：账本（iterations.jsonl）里只记成员编号（`by: "mem_zs"`），`project.json::members[]` 里也只有编号 + 角色。
# 于是「谁记的这一版」「项目里都有谁」到端上就只剩一串 `mem_xxx`——用户看不懂，也不该让用户看懂。
# 名字的唯一真相是 `members.display_name`（team.store 属主），但这个真相有三件事要处理：
#   ① 每条响应都 join 一次 members 表 → 时间线 20 条就是 20 次查询；这里改成一棵树装进内存，命中不查库；
#   ② 改了名字要**立刻**生效（不是等 TTL、不是等重启）→ 订阅 `member.updated` 事件即时失效，同时写路径自己
#      显式调一次 invalidate（双保险：事件被功能开关挡掉时也不会留旧名）；
#   ③ 离线 / 库读不到时不能把界面打空 → 回退读 `project.json::members[].display_name` 快照（建/改项目时落的）。
#
# 离职口径：`status == "left"` 的成员显示 `"张三（已离开）"`——历史上他记的版本仍然署他的名，但要看得出这人走了。
# （`revoked` 是「邀请被撤销、人从没进来」，不是离职，不加这个后缀。）
#
# 用法：
#   d = directory_of(app)                       # 进程内单例（挂 app.group_directory），自动订阅 member.updated
#   d.display_name("mem_zs", snapshot="张三")     # "张三" / "张三（已离开）" / 快照 / ""（绝不给裸 mem_ 编号）
#   d.invalidate("mem_zs")                      # 改名后立刻失效那一条；invalidate() 清整份
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable, Mapping

if TYPE_CHECKING:
    from ..app import App

MEMBER_UPDATED = "member.updated"  # 事件名（modules/REGISTRY.toml 里 team 模块 owns.events 已登记）
LEFT_STATUSES = ("left",)          # 「已离开」：数据不删、署名保留，但显示上标出来（§7.8）
LEFT_SUFFIX = "（已离开）"
_ID_PREFIXES = ("mem_",)           # 成员编号前缀：它永远不是给人看的名字


@dataclass(frozen=True, slots=True)
class MemberProfile:
    """缓存里的一条：显示名 + 句柄 + 状态。`member_id` 放最后（默认空），前三项与 Review §2.3 的签名一致。"""

    display_name: str = ""
    handle: str = ""
    status: str = ""
    member_id: str = ""  # default-ok: 目录行的键；空串只在构造中间态出现（_profile_of 会填）

    @property
    def left(self) -> bool:
        return self.status in LEFT_STATUSES

    def label(self) -> str:
        """给人看的名字：离职的带后缀。名字为空时返回空串（由调用方决定退到快照还是留白）。"""
        name = self.display_name.strip()
        if not name:
            return ""
        return f"{name}{LEFT_SUFFIX}" if self.left else name


def _handle_of(member_id: str, row: Mapping[str, Any]) -> str:
    """成员的句柄：`members.meta_json.handle` 优先，否则就是编号本身（句柄不参与展示，只给需要稳定标识的端上用）。"""
    raw = row.get("meta_json")
    meta: Any = raw
    if isinstance(raw, str):
        try:
            meta = json.loads(raw) if raw else {}
        except ValueError:
            meta = {}
    handle = str((meta or {}).get("handle") or "").strip() if isinstance(meta, dict) else ""
    return handle or member_id


def _profile_of(row: Mapping[str, Any]) -> MemberProfile | None:
    mid = str(row.get("member_id") or "")
    if not mid:
        return None
    return MemberProfile(display_name=str(row.get("display_name") or ""), handle=_handle_of(mid, row),
                         status=str(row.get("status") or ""), member_id=mid)


_SELECT_ONE = "SELECT member_id, display_name, status, meta_json FROM members WHERE member_id=?"
_SELECT_ALL = "SELECT member_id, display_name, status, meta_json FROM members"


class MemberDirectory:
    """成员显示名的进程内目录。第一次用的时候一次查询建表，之后命中不查库（`reads` 是查询计数器，测试拿它证 O(1)）。

    没库（离线 / 单用户核还没建团队表 / 库只读）时退化成空表：所有查询走调用方给的 `project.json` 快照，
    不抛异常——访客页面宁可显示旧名字，也不能 500。
    """

    def __init__(self, db: Any = None, bus: Any = None):
        self.db = db
        self.bus = bus
        self._profiles: dict[str, MemberProfile] | None = None
        self._missing: set[str] = set()  # 查过、库里确实没有的编号（负缓存：同一个陌生编号不反复查库）
        self._bound = False
        self.reads = 0  # 打在库上的读次数（缓存命中不涨）

    # ---------------------------------------------------------------- 订阅

    def bind(self, app: "App | None" = None) -> "MemberDirectory":
        """挂到 App 上：拿走 db / bus，并订阅 `member.updated`（只订阅一次，重复 bind 不再叠观察者）。"""
        if app is not None:
            self.db = getattr(app, "db", self.db)
            self.bus = getattr(app, "bus", self.bus)
        if self._bound:
            return self
        bus = self.bus
        observe = getattr(bus, "observe", None)
        if callable(observe):
            observe(self._on_event)
        self._bound = True
        return self

    def _on_event(self, ev: dict) -> None:
        """`member.updated` → 立刻失效那一条（不带 member_id 的事件失效整份，宁多查一次不留旧名）。"""
        if not isinstance(ev, dict) or ev.get("event") != MEMBER_UPDATED:
            return
        payload = ev.get("payload")
        mid = str((payload or {}).get("member_id") or "") if isinstance(payload, dict) else ""
        self.invalidate(mid or None)

    # ---------------------------------------------------------------- 失效

    def invalidate(self, member_id: str | None = None) -> None:  # default-ok: 缺省=清整个缓存（更严）
        """`member_id=None`：整份丢掉，下次访问重建；给了编号：只重算那一条（一次查询）。

        还没建过表（`_profiles is None`）就什么都不用做——下次访问本来就会重新查一遍。
        """
        if self._profiles is None:
            return
        if member_id is None:
            self._profiles = None
            self._missing.clear()
            return
        mid = str(member_id)
        if not mid:
            self._profiles = None
            self._missing.clear()
            return
        prof = self._lookup(mid)
        if prof is None:
            self._profiles.pop(mid, None)
            self._missing.add(mid)
        else:
            self._profiles[mid] = prof
            self._missing.discard(mid)

    def _lookup(self, member_id: str) -> MemberProfile | None:
        """单条回查（一次查询）：改名后会走到这里，新成员的缓存未命中也会走到这里。"""
        if self.db is None:
            return None
        self.reads += 1
        try:
            row = self.db.one(_SELECT_ONE, (member_id,))
        except sqlite3.DatabaseError:  # 库不可读 / 表还没建：当作没有这个人，回退快照（InterfaceError 是调用方写错，照样抛）
            return None
        return _profile_of(row) if row else None

    # ---------------------------------------------------------------- 读

    def profiles(self) -> dict[str, MemberProfile]:
        """整份目录（只读视图；调用方别改它——要改只能走 invalidate / resign）。"""
        if self._profiles is None:
            self._profiles = self._load()
        return self._profiles

    def _load(self) -> dict[str, MemberProfile]:
        self.reads += 1
        if self.db is None:
            return {}
        try:
            rows = self.db.all(_SELECT_ALL)  # 一次查询建表（全团队，含已离开/挂起，历史署名要能显示）
        except sqlite3.DatabaseError:  # 表还没建 / 库不可读：空表 + 快照兜底，不把请求打崩
            return {}
        out: dict[str, MemberProfile] = {}
        for row in rows or ():
            prof = _profile_of(row)
            if prof is not None:
                out[prof.member_id] = prof
        return out

    def get(self, member_id: Any) -> MemberProfile | None:
        """按编号取一条。缓存命中 = 不查库；**新成员**（表建好之后才加进来的人）命中不了，只回查这一条并缓存。

        负缓存兜住陌生编号（历史账本里别的核的成员）：同一个编号只查一次。
        """
        mid = str(member_id or "")
        if not mid:
            return None
        table = self.profiles()
        if mid in table:
            return table[mid]
        if mid in self._missing:
            return None
        prof = self._lookup(mid)
        if prof is None:
            self._missing.add(mid)
        else:
            table[mid] = prof
        return prof

    def resign(self, member_id: str, *, display_name: str | None = None, status: str | None = None) -> None:
        """就地更新一条缓存（写路径已经知道新值时用，省掉 invalidate 的那一次回查）。"""
        mid = str(member_id or "")
        if not mid:
            return
        table = self.profiles()
        old = table.get(mid) or MemberProfile(member_id=mid)
        table[mid] = MemberProfile(display_name=old.display_name if display_name is None else str(display_name),
                                   handle=old.handle or mid,
                                   status=old.status if status is None else str(status), member_id=mid)

    # ---------------------------------------------------------------- 展示

    def display_name(self, member_id: Any, *, snapshot: Any = None) -> str:
        """这个成员该显示成什么（`hydrate` 的取值部分）：活名字优先 → 离线快照 → 空串。

        三条底线：① 离职加「（已离开）」；② 名字为空时退快照；③ **绝不**把 `mem_xxx` 当名字回出去
        （快照和库都没有名字就留空，端上按自己的降级画「某人」，而不是画一串编号）。
        """
        prof = self.get(member_id)
        if prof is not None:
            label = prof.label()
            if label:
                return label
            if prof.left:  # 名字空但人已离开：至少把状态说清
                return LEFT_SUFFIX.strip("（）")
        snap = str(snapshot or "").strip()
        if snap and not snap.startswith(_ID_PREFIXES):
            return snap
        return ""

    def handle(self, member_id: Any, *, snapshot: Any = None) -> str:
        prof = self.get(member_id)
        if prof is not None and prof.handle:
            return prof.handle
        return str(snapshot or "")

    def hydrate(self, member_id: Any, *, snapshot: Any = None) -> dict[str, str]:
        """给一条署名补上展示字段：`{"display_name": …, "handle": …}`（时间线 / 成员列表 / 项目成员都走这里）。"""
        return {"display_name": self.display_name(member_id, snapshot=snapshot),
                "handle": self.handle(member_id, snapshot=snapshot)}

    def hydrate_members(self, members: Iterable[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
        """把 `project.json::members[]` 那一排补齐显示名：每行的 `display_name` 既是离线快照也是兜底，

        活名字有就盖上去（成员改名后接口立刻是新名，而 `project.json` 里的快照保持旧名——历史不重写）。
        """
        out: list[dict[str, Any]] = []
        for row in members or ():
            if not isinstance(row, Mapping):
                continue
            item = dict(row)
            mid = str(item.get("member_id") or "")
            if mid:
                item["display_name"] = self.display_name(mid, snapshot=item.get("display_name"))
            out.append(item)
        return out


def directory_of(app: "App") -> MemberDirectory:
    """进程内单例（挂 `app.group_directory`）：全 Core 共用一份缓存与一个事件订阅。"""
    d = getattr(app, "group_directory", None)
    if not isinstance(d, MemberDirectory):
        d = MemberDirectory(getattr(app, "db", None), getattr(app, "bus", None)).bind(app)
        app.group_directory = d
    return d


__all__ = ["LEFT_STATUSES", "LEFT_SUFFIX", "MEMBER_UPDATED", "MemberDirectory", "MemberProfile", "directory_of"]
