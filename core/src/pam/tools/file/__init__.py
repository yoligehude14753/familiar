# file 工具：读写文件（工作区，或 device_id 指向的 Mac 节点）。（X35 拆分，纯搬家）
# W02 / P16：这里落地下层「Agent 执行模式」——read_only 拒绝写动作，full 放开节点路径白名单并落审计；
# 上层总闸（credpaths 凭证隔离）在任何模式下都先跑，且不受 execution_mode 影响。
from __future__ import annotations

import base64
from functools import partial
import re
from pathlib import Path
from typing import TYPE_CHECKING

from ...tasking import bg_guard
from ...base import textread
from ...base.tool_api import Action, action_tool
from ...conf import config as perms
from .. import ToolRegistry
from .._common import DEV, mac_node, node_call
from .._schema import INT, STR, WRITERS
from .local import edit_local, is_image, look_image, read_local, write_local
from .node import NODE_BIN_MAX, NODE_TEXT_MAX, cred_refusal, mb_text, node_path_refusal, node_read, node_text

if TYPE_CHECKING:
    pass


def _mode_gate(app, action: str) -> dict | None:
    """下层权限：read_only 档拒绝所有写动作（file.write / file.edit），给三端同一句话让用户去切档。
    读到 read_only 档不拦（只读本来就是它允许的）；workspace / full 不在这里拦。"""
    mode = perms.execution_mode(app.cfg)
    if mode == "read_only" and action in ("write", "edit"):
        return {"error": perms.READ_ONLY_REFUSAL, "code": "read_only_mode", "execution_mode": mode}
    return None


def _node_path_gate(app, path, *, write: bool, nid: str | None) -> dict | None:
    """节点路径白名单（C4）：workspace 档只放行 policies/tools.toml [file] node_roots 下的绝对路径；
    full 档放开（P16：完全权限免节点路径逐条确认），但每一次都落一行审计。"""
    if not nid or not path:
        return None
    if perms.execution_mode(app.cfg) == "full":
        perms.audit_mode(app, "file.node", "write" if write else "read", detail=f"device={nid} path={path}")
        return None
    return node_path_refusal(app, str(path), write=write)


async def file_read(app, ctx, a, *, reads=None):
    nid, err = mac_node(app, a)
    if err:
        return {"error": err}
    path = str(a.get("path") or a.get("file_path") or "")
    if (no := cred_refusal(app, path, nid)):  # 上层总闸：凭证文件任何模式都不给读
        return no
    if no := _node_path_gate(app, path, write=False, nid=nid):
        return no
    if not nid:
        return await read_local(app, ctx, a, reads)
    if not a.get("path") and not a.get("file_path"):
        return {"error": "缺少参数 path"}
    path = a.get("path") or a.get("file_path")
    if is_image(path):  # 设备上的图片 / 截图：取回工作区再看（照 nanoMuse device_get：文件拷进工作区，图片交给模型看）
        res, e = await node_read(app, nid, path, NODE_BIN_MAX)
        if e:
            return e
        if res.get("truncated"):
            return {"error": f"{path} 有 {mb_text(res['size'])}，超过 {mb_text(NODE_BIN_MAX)}，不取回来看", "device_id": nid}
        if not res.get("base64"):
            return {"error": f"{path} 不是图片文件", "device_id": nid}
        rel = f"from-devices/{re.sub(r'[^A-Za-z0-9._-]', '_', nid)}/{Path(path).name}"
        dest = app.ws.path(rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(base64.b64decode(res["base64"]))
        return await look_image(app, ctx, rel, a, {"device_id": nid, "device_path": path})
    res, e = await node_read(app, nid, path, NODE_TEXT_MAX)
    if e:
        return e
    if "text" not in res:
        return {"error": f"{path} 不是文本文件（{res.get('size', res.get('bytes', '?'))} 字节）", "device_id": nid}
    out = {"device_id": nid, "path": path, **textread.read_lines(res["text"], a.get("offset") or 1, a.get("limit") or textread.LINE_LIMIT)}
    if res.get("truncated"):
        out["truncated"] = f"文件有 {mb_text(res['size'])}，只读了前 {mb_text(res['bytes'])}（{len(res['text'].splitlines())} 行）；后面的用 exec.run 在 Mac 上用 tail / grep 看"
    return out


async def file_write(app, ctx, a, *, reads=None):
    nid, err = mac_node(app, a)
    if err:
        return {"error": err}
    if no := _mode_gate(app, "write"):
        return no
    if (no := cred_refusal(app, str(a.get("path") or ""), nid)):
        return no
    if no := _node_path_gate(app, a.get("path"), write=True, nid=nid):
        return no
    if perms.execution_mode(app.cfg) == "full":
        perms.audit_mode(app, "file.write", "write", detail=f"{'device=' + nid if nid else 'workspace'} path={a.get('path')}")
    if not nid:
        return await write_local(app, ctx, a, reads)
    held = await bg_guard.new_on_mac(app, ctx, nid, a["path"], lambda n, c, p: node_call(app, n, c, p))
    if held:
        return {"status": "held", "device_id": nid, "path": a["path"], "note": held}
    mode, text = a.get("mode") or "overwrite", a["content"]
    if mode == "append":  # 节点 fs.write 只会覆盖：先读再拼
        cur, e = await node_text(app, nid, a["path"])
        if e and ("不是文本" in e["error"] or e.get("code") == "too_big"):  # 读不回整份就不能拼：按空文件追加会把原文件冲掉
            return e
        text = ((cur or "").rstrip() + "\n" if (cur or "").strip() else "") + text
    _, e = await node_call(app, nid, "fs.write", {"path": a["path"], "content": text})
    return e or {"device_id": nid, "path": a["path"], "mode": mode, "chars": len(a["content"])}


async def file_edit(app, ctx, a, *, reads=None):
    nid, err = mac_node(app, a)
    if err:
        return {"error": err}
    if no := _mode_gate(app, "edit"):
        return no
    if (no := cred_refusal(app, str(a.get("path") or ""), nid)):
        return no
    if no := _node_path_gate(app, a.get("path"), write=True, nid=nid):
        return no
    if perms.execution_mode(app.cfg) == "full":
        perms.audit_mode(app, "file.edit", "edit", detail=f"{'device=' + nid if nid else 'workspace'} path={a.get('path')}")
    if not nid:
        return await edit_local(app, ctx, a, reads)
    cur, e = await node_text(app, nid, a["path"])
    if e:
        return e
    old, new = a["old_string"], a["new_string"]
    n = cur.count(old) if old else 0
    if n == 0:
        return {"error": "old_string 没找到；先 file.read 看原文再改"}
    if n > 1 and not a.get("replace_all"):
        return {"error": f"old_string 出现 {n} 次；给更长的上下文或 replace_all=true"}
    _, e = await node_call(app, nid, "fs.write", {"path": a["path"], "content": cur.replace(old, new) if a.get("replace_all") else cur.replace(old, new, 1)})
    return e or {"device_id": nid, "path": a["path"], "replaced": n if a.get("replace_all") else 1}


def register(reg: ToolRegistry, *, reads) -> None:
    T = reg.register
    W = WRITERS
    # T1 file
    T(action_tool("file", "读写文件。默认是工作区（相对路径）；device_id 指向在线的 Mac 时读写那台 Mac 上的文件（绝对路径，或 ~ 开头表示那台 Mac 当前用户的主目录；别猜用户名）。"
                  "那台 Mac 上只有 policies/tools.toml [file] node_roots 里的目录能直接读写；用户把 Agent 执行模式设成「仅可查看」时写动作会被拒绝，照实说，不要换个路径再试。", {
        "read": Action(partial(file_read, reads=reads), {"path": STR, "offset": INT, "limit": INT, "question": {"type": "string", "description": "path 是图片时：想从图里知道什么（不给就让它说图里有什么）"}}, ["path"],
                       "读文件，可选 offset/limit 行号，按 next_offset 续读；单条结果超过 50KB（policy 可覆盖）会报错，需减小 limit；path 是图片（png / jpg / gif / webp，含 Mac 上的截图）时交给能看图的模型，结果里的 seen 是它看到的内容；"
                       "Mac 上的图先存进工作区 from-devices/，结果里的 path 可直接交给 widget.result 的 paths"),
        "write": Action(partial(file_write, reads=reads), {"path": STR, "content": STR, "mode": {"type": "string", "enum": ["overwrite", "append"]}}, ["path", "content"],
                        "写文件。mode=overwrite（默认）或 append；整份覆盖已有文件前先 read；日记 memory/YYYY-MM-DD.md 只能 append", audiences=W),
        "edit": Action(partial(file_edit, reads=reads), {"path": STR, "old_string": STR, "new_string": STR, "replace_all": {"type": "boolean"}}, ["path", "old_string", "new_string"],
                       "精确替换一段文字（old_string 必须唯一，否则 replace_all=true）", audiences=W),
    }, resident=True, common={"device_id": DEV}, read_only=("read",), ask_first=("write", "edit"), approval="never"))
