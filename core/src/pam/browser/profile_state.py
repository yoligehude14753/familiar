# 浏览器档案（profiles/<name>.json，Playwright storage_state）的写回：同一档案可能同时开着几个窗口，关窗 / 交还时不能拿自己的整份覆盖——
# 先开的窗口后关，会把别的窗口刚登好的号冲掉。按三方合并写：base = 这个窗口上次读 / 写档案时的样子，cur = 窗口现在的样子，disk = 档案现在的样子。
# 窗口新加或改过的 cookie / localStorage 项写进 disk；窗口里删掉的（退出登录）只在 disk 里还是 base 那个值时才删；窗口没动过的项一律留 disk 的。
# 用法：state = load(path)；... save(path, base, cur) 返回写进去的整份。
from __future__ import annotations

import json
import os
from pathlib import Path

EMPTY: dict = {"cookies": [], "origins": []}


def load(path: Path | None) -> dict:
    """读档案；没有或坏了当空档案。"""
    if path is None or not path.is_file():
        return {"cookies": [], "origins": []}
    try:
        st = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"cookies": [], "origins": []}
    if not isinstance(st, dict):
        return {"cookies": [], "origins": []}
    return {**st, "cookies": list(st.get("cookies") or []), "origins": list(st.get("origins") or [])}


def _cookie_key(c: dict) -> tuple:
    return (c.get("name"), (c.get("domain") or "").lstrip("."), c.get("path") or "/")


def _merge_map(disk: dict, base: dict, cur: dict) -> dict:
    out = dict(disk)
    for k, v in cur.items():
        if base.get(k) != v:
            out[k] = v
    for k, v in base.items():
        if k not in cur and out.get(k) == v:
            out.pop(k, None)
    return out


def _origins(st: dict) -> dict[str, dict]:
    return {o["origin"]: o for o in st.get("origins") or [] if isinstance(o, dict) and o.get("origin")}


def _local(o: dict | None) -> dict:
    return {i.get("name"): i.get("value") for i in (o or {}).get("localStorage") or [] if isinstance(i, dict)}


def merge(disk: dict, base: dict, cur: dict) -> dict:
    cookies = _merge_map({_cookie_key(c): c for c in disk.get("cookies") or []},
                         {_cookie_key(c): c for c in base.get("cookies") or []},
                         {_cookie_key(c): c for c in cur.get("cookies") or []})
    d_o, b_o, c_o = _origins(disk), _origins(base), _origins(cur)
    origins = []
    for origin in dict.fromkeys([*d_o, *c_o, *b_o]):
        items = _merge_map(_local(d_o.get(origin)), _local(b_o.get(origin)), _local(c_o.get(origin)))
        # localStorage 以外的字段（新版 Playwright 的 indexedDB 等）：窗口有就用窗口的，否则留档案里的
        rest = {k: v for k, v in (c_o.get(origin) or d_o.get(origin) or {}).items() if k not in ("origin", "localStorage")}
        if items or rest:
            origins.append({"origin": origin, "localStorage": [{"name": k, "value": v} for k, v in items.items()], **rest})
    return {**disk, "cookies": list(cookies.values()), "origins": origins}


def save(path: Path, base: dict | None, cur: dict) -> dict:
    """把窗口的变化合并进档案，原子替换（先写临时文件再改名）。中间没有 await：同一进程里几个窗口同时关也不会交错。"""
    merged = merge(load(path), base or EMPTY, cur)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # 里面是全部登录 cookie / localStorage：只给本用户读，一开始就是 0600
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(merged, ensure_ascii=False))
    os.replace(tmp, path)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    return merged
