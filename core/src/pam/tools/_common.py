# 各工具包共用的小件：工作区相对路径、设备显示名、节点路由（选 Mac 节点、调节点命令）、链接去重、device_id 参数说明。（X35 拆分，纯搬家）
from __future__ import annotations

import functools
import os
import re
from typing import TYPE_CHECKING

from ..mesh.nodes import NodeError, ask_switch, away, ranked, find as nodes_find

if TYPE_CHECKING:
    from ..app import App


DEV = {"type": "string", "description": "Mac 节点的 node_id（device.list 看）。不给：本轮执行环境定在他的电脑上、或本轮已在那台 Mac 上跑过时落在那台 Mac，否则是工作区"
                                        "（结果里的 device_id 写明落点）；要工作区写 workspace"}


def visible_session(app: "App", sid: str) -> str:
    """子 agent 会话往上找到用户看得到的会话（卡要挂在那里的回复上）。"""
    return app.session_store.visible_session(sid)


@functools.lru_cache(maxsize=8)
def case_insensitive(root: str) -> bool:
    """工作区所在卷是否不分大小写（macOS / Windows 默认）：把根目录最后一段换大小写，看还是不是同一个目录。"""
    head, name = os.path.split(root.rstrip(os.sep))
    swapped = os.path.join(head, name.swapcase())
    if swapped == root.rstrip(os.sep):
        return False  # 名字里没有字母，判断不了：按区分大小写算（只影响折叠，不影响别的）
    try:
        return os.path.samefile(root, swapped)
    except OSError:
        return False


def ws_rel(app: "App", path: str, fold: tuple[str, ...] = ()) -> str:
    """工作区内的相对路径，唯一形式（04 根因 B，G04-F4）：写保护、外部内容标记都比它，不各自去 ./、比大小写。
    不分大小写的卷上 memory.md 和 MEMORY.md 是同一个文件：已存在的每一段按磁盘上的真实写法返回；
    还不存在的，若与 fold 里的标准写法只差大小写就用标准写法（调用方传 PROTECTED 这类名单）。区分大小写的卷上原样返回。"""
    root = app.ws.root.resolve()
    rel = app.ws.path(path).relative_to(root)
    if not rel.parts or not case_insensitive(str(root)):
        return str(rel)
    cur, out = str(root), []
    for i, part in enumerate(rel.parts):
        real = part
        try:
            names = os.listdir(cur)
        except OSError:
            names = []
        if part not in names:
            low = part.lower()
            real = next((n for n in names if n.lower() == low), part)
        out.append(real)
        cur = os.path.join(cur, real)
        if real not in names:  # 这一段磁盘上还没有：后面的段也不会有
            out.extend(rel.parts[i + 1:])
            break
    joined = "/".join(out)
    return next((f for f in fold if f.lower() == joined.lower()), joined)


def url_domain(url: str) -> str:
    m = re.match(r"^https?://(?:www\.)?([^/:?#]+)", url or "")
    return m.group(1) if m else url


def url_seen(app, ctx, url: str) -> bool:
    """链接卡 / 清单外链 / 简报来源的网址必须在本会话（含子 agent）的工具结果或用户消息里原样出现过（cards-widgets W17）。"""
    u = url.strip().rstrip("/")
    if not u:
        return False
    sids = [ctx.session_id, visible_session(app, ctx.session_id)]
    sids += [r["session_id"] for r in app.db.all("SELECT session_id FROM sessions WHERE parent_id IN (?,?)", tuple(sids[:2]))]
    q = ",".join("?" * len(sids))
    # instr 只做粗筛；命中的行再按整条 URL 边界核对（后面不能还接着 URL 字符：a.com/x 不能靠 a.com/x-evil 过关）
    pat = re.compile(re.escape(u) + r"/?(?![\w~%@:/?#&=+-]|\.\w)")
    rows = app.db.all(f"SELECT content FROM messages WHERE session_id IN ({q}) AND role IN ('tool','user') AND instr(content, ?)>0", (*sids, u))
    return any(pat.search(r["content"] or "") for r in rows)


def device_names(app) -> dict[str, str]:
    """node_id → 用户在设备页改过的名字（没改过的用端上报名）。"""
    return {d["node_id"]: d["name"] for d in app.auth.devices()}


def device_label(app, n: dict, names: dict[str, str] | None = None) -> str:
    """给模型 / 用户看的设备称呼：「名字」(node_id)，让它回话时能说清是哪台。"""
    names = device_names(app) if names is None else names
    name = names.get(n["node_id"]) or n.get("display_name") or ""
    return f"「{name}」({n['node_id']})" if name and name != n["node_id"] else n["node_id"]


def mac_node(app, a) -> tuple[str | None, str | None]:
    """device_id 不给 -> (None, None) 走工作区；给了就必须是在线的 macOS 节点 -> (node_id, None)，否则 (None, 错误)。
    模型没写 device_id 时该落在哪台设备由选路层在调用前补好（venue.aim，Agent.exec_tool），这里只按参数里写的走。"""
    nid = str(a.get("device_id") or "").strip()
    if not nid:
        return None, None
    n = nodes_find(app.nodes.list(), nid)  # 写的是设备名（「工作 MacBook」）也认
    if n is None:
        return None, f"没有设备 {nid}（device.list 看）"
    nid = n["node_id"]
    if n.get("platform") != "macos":
        return None, f"{nid} 不是 Mac，文件和命令只能走 Mac 节点；不给 device_id 就是工作区"
    if not n.get("online"):
        note = app.nodes.offline_note(nid) if hasattr(app.nodes, "offline_note") else ""
        alt = next((x for x in ranked(app.nodes.list()) if x.get("online") and x.get("platform") == "macos" and x["node_id"] != nid), None)
        if alt:  # DEC-33：点名的 Mac 不在线，不自己换到另一台
            return None, ask_switch(device_label(app, n), device_label(app, alt), "device_id", alt["node_id"], bool(n.get("silent"))) + (f"（{note}）" if note else "")
        return None, f"{nid} 现在{away(app, nid)}"
    return nid, None


async def node_call(app, nid: str, command: str, params: dict) -> tuple[dict | None, dict | None]:
    """invoke 一次节点命令 -> (result, None) 或 (None, {"error": ...})。"""
    try:
        r = await app.nodes.invoke(nid, command, params)
    except KeyError:
        return None, {"error": f"这台 Mac 没有 {command} 命令（客户端版本太旧或没开这项权限）"}
    except NodeError as e:  # 不在线 / 发送失败 = 没发出去；超时、连接断开 = 结果未知
        return None, {**e.as_result(app), "device_id": nid}
    except Exception as e:  # noqa: BLE001
        return None, {"error": str(e)}
    if not r.get("ok"):
        err = r.get("error")
        return None, {"error": (err.get("message") if isinstance(err, dict) else err) or f"{command} 失败", **({"code": err.get("code")} if isinstance(err, dict) else {})}
    return r.get("result") or {}, None
