# 「其他权限」索引（M67）：权限页底部列出其余几处能改「允许了什么」的设置页，聊天里的 permissions 工具也带同一份（elsewhere）。
# 数据在 pam/data/permission_index.toml（来源是权限登记表）；这里只读它、算 count、按模块开关过滤，不碰任何授权的写入。
# 只用 app 上的属性（auth / compute_share / modules），不 import 别的单元：这个文件在最底层，权限接口和模型工具都要用它。
from __future__ import annotations

import tomllib
from functools import lru_cache
from typing import Any
from . import respath

DATA = respath.pkg_file("data", "permission_index.toml")


@lru_cache(maxsize=1)
def groups_def() -> tuple[dict, ...]:
    return tuple(tomllib.loads(DATA.read_text(encoding="utf-8"))["group"])


# count 的算法：一次简单查询就能得到、且和被跳转页面里实际条数一致的才有（设备页列未移除的设备、分享页列全部分享）
COUNTS = {
    "devices": lambda app: len(app.auth.devices()),
    "shares": lambda app: len(app.compute_share.store.all()),
}


def index(app: Any) -> dict:
    """{groups: [{id, title_key, where, count?}]}：模块关着的功能那一组不出现；count 算不出来（没有算法或取数失败）就不带这个字段。"""
    out = []
    for g in groups_def():
        if g.get("module") and not app.modules.enabled(g["module"]):
            continue
        row = {"id": g["id"], "title_key": g["title_key"], "where": g["where"]}
        fn = COUNTS.get(g.get("count") or "")
        if fn is not None:
            try:
                row["count"] = int(fn(app))
            except Exception:  # noqa: BLE001  取数失败：这一行只是不带条数
                pass
        out.append(row)
    return {"groups": out}
