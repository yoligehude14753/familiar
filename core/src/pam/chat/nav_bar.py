# 主栏（侧栏选项卡 / 手机底栏）放哪几个、什么顺序：存主机 kv nav.bar，所有设备共用，一台改了发 nav.bar.updated 其它设备跟着变。
# 没存过 = 默认三个（主聊天、动态、目标，D7 锁死这三项）；各端以前本机存的顺序不当来源。上限、开关语义由端上算：存的列表可以含关着的功能（关掉不丢位置），
# 端上只画开着的前 MAX 个；没放的不进导航，从设置首页的行或它自己的入口进。端上不认识的 id（新版加的页面）原样留着，旧端忽略。见 proto/CONTRACT.md「主栏」。
# 产物（artifacts）已移进设置、「日记」（diaries）已下线：老库里 kv 还留着这两项，读到就丢、set 也不收，一台改了别的设备一起消失。
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App

KV = "nav.bar"
UPDATED = "nav.bar.updated"
DEFAULT = ["chat", "feed", "goals"]
DROPPED = frozenset({"artifacts", "diaries"})
MAX = 5
_ID = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_MAX_IDS = 32


def _stored(app: "App") -> list[str] | None:
    try:
        v = json.loads(app.db.kv_get(KV) or "null")
    except ValueError:
        return None
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        return None
    return [x for x in v if x not in DROPPED]


def settings(app: "App") -> dict:
    s = _stored(app)
    return {"pinned": s if s is not None else list(DEFAULT), "default": list(DEFAULT), "max": MAX, "custom": s is not None}


def clean(value) -> list[str]:
    """校验并规整：字符串数组、每项是小写 id、去重、最多 32 项、丢掉已下线的产物/日记；聊天总在（没有就放最前）。不合格抛 ValueError。"""
    if not isinstance(value, list) or not all(isinstance(x, str) and _ID.match(x) for x in value) or len(value) > _MAX_IDS:
        raise ValueError("pinned 必须是页面 id 字符串数组（小写字母开头，最多 32 项）")
    out = [x for x in dict.fromkeys(value) if x not in DROPPED]
    return out if "chat" in out else ["chat", *out]


def update(app: "App", value) -> dict:
    """value = None 恢复默认（删掉 kv），否则存规整后的列表。发 nav.bar.updated，payload 同 settings。"""
    app.db.kv_set(KV, None if value is None else json.dumps(clean(value)))
    out = settings(app)
    app.bus.emit(UPDATED, out)
    return out


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError

    async def get(p, conn):
        return settings(app)

    async def upd(p, conn):
        p = p or {}
        if "pinned" not in p:
            raise RpcError("bad_request", "缺 pinned（数组，或 null 恢复默认）")
        try:
            return update(app, p["pinned"])
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None

    return [
        Route("nav.bar.get", get, owner="U01-util", kind="read"),
        Route("nav.bar.set", upd, owner="U01-util", kind="write")]
