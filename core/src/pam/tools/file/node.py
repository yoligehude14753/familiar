# file 工具在 Mac 节点上的读写：分段读回、文本上限、凭据路径拒绝、节点路径白名单（W02 / C4）。
from __future__ import annotations

import base64
import posixpath
import re
from typing import TYPE_CHECKING

from ...base import design
from ...guard import credpaths
from ...base import locale as i18n
from .._common import node_call

if TYPE_CHECKING:
    pass


NODE_READ_CHUNK = 1 << 20  # Mac fs.read 每段多大（Mac 端默认也是 1 MB、最多 4 MB）


NODE_TEXT_MAX = 8 << 20  # 文本最多拼这么多：file.read 超过只看前面这段，整份改写（file.edit / 追加）拒绝


NODE_BIN_MAX = 20 << 20  # 取回工作区的图片最大多少


# ---------- 节点路径白名单（C4：device_id 指向 Mac 时能读任意绝对路径）----------
# 以前只看 credpaths：device_id 指向 Mac 就能读那台机器上任何不是「凭证文件」的东西（~/Library/Mail、浏览器历史、
# 别人的项目源码、iCloud 里的文档……），而且一条卡都不出（file 的 approval 是 never）。
# 现在按「用户自己的常用目录」收窄：只在这几棵目录下才直接读；别的一律拒绝并指出怎么加，不做成审批卡
# （路径级授权事后在设备页看不出范围，白名单是更小、更好审的那个旋钮）。
# 完全权限（execution_mode = full）下这层白名单放开（P16：full 只放开 Agent 自己的文件范围），credpaths 照旧。
DEFAULT_NODE_ROOTS = ("~/Desktop", "~/Documents", "~/Downloads", "~/Pictures", "~/Movies", "~/Projects", "~/Developer")
_HOME_PREFIX = re.compile(r"^/(?:Users|home)/[^/]+/")


def node_roots(app) -> tuple[str, ...]:
    """policies/tools.toml [file] node_roots；配置写成空的也算没配（空的「白名单」会把节点读写整个关掉）。"""
    raw = design.policy("tools").get("file.node_roots", None)
    items = tuple(str(x) for x in raw) if isinstance(raw, (list, tuple)) else ()
    return items or DEFAULT_NODE_ROOTS


def _under(path: str, root: str) -> bool:
    """path 在 root 之下（含 root 自身）。root 写成 ~/X 时也认 /Users/<名>/X、/home/<名>/X：
    Core 与 Mac 节点常常不是同一台机器，本机 expanduser 出来的家目录不是那台机器的。"""
    p = posixpath.normpath(path)
    r = posixpath.normpath(root).rstrip("/")
    if not r.startswith("~/"):
        return p == r or p.startswith(r + "/")
    rel = _HOME_PREFIX.sub("~/", p) if p.startswith("/") else p
    return rel == r or rel.startswith(r + "/")


def node_path_refusal(app, path: str, *, write: bool = False) -> dict | None:
    """节点上的路径不在白名单里：拒绝，并说清怎么加（改 policies/tools.toml [file] node_roots）。"""
    if not path:
        return None
    p = str(path).strip()
    if not (p.startswith("/") or p.startswith("~/")):
        return {"error": f"{p} 不是绝对路径（或 ~ 开头）：读写这台设备上的文件要给完整路径"}
    roots = node_roots(app)
    if any(_under(p, r) for r in roots):
        return None
    what = "写" if write else "读"
    return {"error": f"{p} 不在这台设备允许{what}的目录里（{', '.join(roots)}）。要{what}别处的文件，把这棵目录加进 "
                     f"policies/tools.toml 的 [file] node_roots，再由你确认；需要看内容时也可以让那台设备自己用 exec.run 处理",
            "code": "node_path_denied", "path": p}


def mb_text(n: int) -> str:
    return f"{n / (1 << 20):.1f} MB"


async def node_read(app, nid: str, path: str, cap: int) -> tuple[dict | None, dict | None]:
    """分段读 Mac 上的文件（fs.read 的 offset / max_bytes / more），最多读 cap 字节，不整份读进 Mac 的内存、也不一帧发回。
    返回 {"text" 或 "base64", bytes, size, truncated}。老 Mac 客户端不认分段、一次给整份（回包没有 size），原样收下。"""
    texts: list[str] = []
    blobs: list[bytes] = []
    kind, off, size = None, 0, 0
    while True:
        res, err = await node_call(app, nid, "fs.read", {"path": path, "offset": off, "max_bytes": NODE_READ_CHUNK})
        if err:
            return None, err
        if "size" not in res:
            return res, None
        size = int(res.get("size") or 0)
        k = "text" if "text" in res else "base64"
        if kind is None:
            kind = k
        if kind == "text" and k == "base64":  # 前面像文本、后面不是：整份按二进制算
            kind, blobs, texts = "base64", [t.encode() for t in texts], []
        if kind == "text":
            texts.append(res["text"])
        else:
            blobs.append(base64.b64decode(res["base64"]) if k == "base64" else res["text"].encode())
        got = int(res.get("bytes") or 0)
        off += got
        if not res.get("more") or got <= 0:
            return {**({"text": "".join(texts)} if kind == "text" else {"base64": base64.b64encode(b"".join(blobs)).decode()}),
                    "bytes": off, "size": size, "truncated": False}, None
        if off >= cap:
            return {**({"text": "".join(texts)} if kind == "text" else {"base64": base64.b64encode(b"".join(blobs)).decode()}),
                    "bytes": off, "size": size, "truncated": True}, None


async def node_text(app, nid: str, path: str) -> tuple[str | None, dict | None]:
    """要整份文本（file.edit、追加写）：超过 NODE_TEXT_MAX 不拼半截回去改，直接说太大"""
    res, err = await node_read(app, nid, path, NODE_TEXT_MAX)
    if err:
        return None, err
    if "text" not in res:
        return None, {"error": f"{path} 不是文本文件（{res.get('size', res.get('bytes', '?'))} 字节）"}
    if res.get("truncated"):
        return None, {"error": f"{path} 有 {mb_text(res['size'])}，太大，不能整份读回来改；file.read 能看前 {mb_text(NODE_TEXT_MAX)}，要改就用 exec.run 在 Mac 上处理", "code": "too_big", "device_id": nid}
    return res["text"], None


def cred_refusal(app, path: str, nid: str | None) -> dict | None:
    """碰凭证文件的拒绝（原则 27、DEC-148）：工作区里的按实际路径和这台 Core 的 token / 密码文件比，Mac 上的按路径写法比（Mac 端还会再查一遍）。"""
    if not path:
        return None
    try:
        target = str(path) if nid else str(app.ws.path(path))
    except (ValueError, OSError):  # 越出工作区的写法交给原来的报错
        return None
    if credpaths.denied(target, extra=credpaths.app_extra(app)) or (not nid and credpaths.denied(str(path))):
        return {"error": credpaths.refusal(str(path), i18n.effective(app)), **({"device_id": nid} if nid else {})}
    return None
