# 联系人工具 contacts.use（dev-contract S5）：一个工具，action = search / get / create / update / delete。
# 联系人在用户手机上：source=android 经设备节点命令 contacts.search / contacts.create / contacts.update / contacts.delete（S3 实现）。Mac 这一期不做。
# 读随便读；增删改会动手机通讯录（Android 自己可能再弹确认），不弹 Familiar 审批卡。
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .. import outward
from ..outward import INT, STR, action_enum
from ...base.tool_api import Tool
from ...base.toolresult import failed
from .. import S, ToolRegistry

if TYPE_CHECKING:
    from ...app import App
    from ...base.tool_api import ToolContext

NAME = "contacts.use"
ACTIONS = ("search", "get", "create", "update", "delete")
SOURCES = ("android",)
AUDIENCES = frozenset({"chat", "side", "worker"})
LIMIT = 20
LIMIT_MAX = 100
FIELDS = ("name", "organization", "note")

# 也接受纯字符串（handler 里统一成对象）；schema 不用 anyOf，有的模型接口不认
_PHONES = {"type": "array", "items": {"type": "object", "properties": {"number": STR, "label": STR}, "required": ["number"]}}
_EMAILS = {"type": "array", "items": {"type": "object", "properties": {"address": STR, "label": STR}, "required": ["address"]}}

PARAMS = S({
    "action": action_enum(ACTIONS),
    "source": {**action_enum(SOURCES), "description": "联系人在哪；目前只有 android（用户的手机，Android 和 iPhone 都是这个值），默认 android"},
    "device_id": {**STR, "description": "哪台手机（device.list 里的 node_id）；不填用最近活跃的在线 Android"},
    "query": {**STR, "description": "search：按姓名 / 电话 / 邮箱搜"},
    "limit": {**INT, "description": f"search：最多返回几条，默认 {LIMIT}，上限 {LIMIT_MAX}"},
    "id": {**STR, "description": "get / update / delete：联系人 id（来自 search 结果）"},
    "name": {**STR, "description": "create 必填；update 时改名"},
    "phones": {**_PHONES, "description": "电话 [{number, label}]，label 如 手机 / 工作"},
    "emails": {**_EMAILS, "description": "邮箱 [{address, label}]"},
    "organization": STR,
    "note": STR,
}, ["action"])

DESC = ("用户手机上的通讯录。search 按姓名 / 电话 / 邮箱搜，get 取一个联系人（id 来自 search）；"
        "create / update / delete 会改手机通讯录（Android 可能再让用户确认）。可以随便读；"
        "电话号码和邮箱只能用用户给的或查到的，不要编。")


def _items(v: Any, key: str) -> list[dict]:
    """电话 / 邮箱参数：字符串、字符串列表、{number|address, label} 列表 -> [{key, label?}]，丢掉空的"""
    if v in (None, ""):
        return []
    rows = v if isinstance(v, (list, tuple)) else [v]
    out = []
    for r in rows:
        if isinstance(r, dict):
            val = str(r.get(key) or r.get("value") or "").strip()
            label = str(r.get("label") or "").strip()
        else:
            val, label = str(r).strip(), ""
        if val:
            out.append({key: val, **({"label": label} if label else {})})
    return out


def _fields(a: dict) -> dict:
    """create / update 要发给手机的字段（只带用户给了的）"""
    out = {k: str(a[k]).strip() for k in FIELDS if a.get(k) is not None}
    if a.get("phones") is not None:
        out["phones"] = _items(a["phones"], "number")
    if a.get("emails") is not None:
        out["emails"] = _items(a["emails"], "address")
    return out


def _contacts(res: Any) -> list[dict]:
    """手机回的 {contacts:[...]} 或 [...] -> 列表"""
    if isinstance(res, dict):
        res = res.get("contacts")
    return [c for c in res if isinstance(c, dict)] if isinstance(res, list) else []


def _limit(v: Any) -> int:
    try:
        n = int(v) if v not in (None, "") else LIMIT
    except (TypeError, ValueError):
        n = LIMIT
    return max(1, min(n, LIMIT_MAX))


async def _call(app: "App", device_id: str | None, command: str, params: dict) -> tuple[dict | None, Any]:
    """返回 (错误结果, None) 或 (None, (device_id, result))"""
    r = await outward.android(app, device_id, command, params)
    if failed(r):
        return {"source": "android", **({"device_id": r["device_id"]} if r.get("device_id") else {}), "error": r.get("error") or "手机没回结果"}, None
    return None, (r["device_id"], r.get("result"))


async def _handler(app: "App", ctx: "ToolContext", a: dict) -> dict:
    action = str(a.get("action") or "")
    if action not in ACTIONS:
        return {"error": f"action 只能是 {' / '.join(ACTIONS)}"}
    source = str(a.get("source") or "android")
    if source not in SOURCES:
        return {"error": "联系人目前只能从手机读写（source=android）"}
    dev = str(a.get("device_id") or "").strip() or None
    cid = str(a.get("id") or "").strip()

    if action == "search":
        q = str(a.get("query") or "").strip()
        err, got = await _call(app, dev, "contacts.search", {"query": q, "limit": _limit(a.get("limit"))})
        if err:
            return err
        rows = _contacts(got[1])
        return {"source": "android", "device_id": got[0], "contacts": rows, "count": len(rows)}

    if action == "get":
        if not cid:
            return {"error": "get 要给 id（先 search）"}
        err, got = await _call(app, dev, "contacts.search", {"id": cid, "limit": 1})
        if err:
            return err
        rows = _contacts(got[1])
        hit = next((c for c in rows if str(c.get("id")) == cid), rows[0] if rows else None)
        if hit is None:
            return {"source": "android", "device_id": got[0], "error": "没有这个联系人", "status": "not_found"}
        return {"source": "android", "device_id": got[0], "contact": hit}

    if action == "create":
        f = _fields(a)
        if not f.get("name"):
            return {"error": "create 要给 name"}
        if not f.get("phones") and not f.get("emails"):
            return {"error": "create 至少要一个电话或邮箱（只用用户给的，不要编）"}
        f.setdefault("phones", [])
        f.setdefault("emails", [])
        params = f
        command = "contacts.create"
    elif action == "update":
        if not cid:
            return {"error": "update 要给 id（先 search）"}
        f = _fields(a)
        if "name" in f and not f["name"]:
            return {"error": "name 不能改成空的"}
        if not f:
            return {"error": "update 没有要改的字段（name / phones / emails / organization / note）"}
        params = {"id": cid, **f}
        command = "contacts.update"
    else:
        if not cid:
            return {"error": "delete 要给 id（先 search）"}
        params = {"id": cid}
        command = "contacts.delete"

    err, got = await _call(app, dev, command, params)
    if err:
        return err
    res = got[1]
    return {"source": "android", "device_id": got[0], **(res if isinstance(res, dict) else {"result": res})}


def register(reg: ToolRegistry) -> None:
    reg.register(Tool(NAME, DESC, PARAMS, _handler, approval="never", audiences=AUDIENCES))
