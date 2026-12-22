# 存储底座那几项的启动声明：底座层（U01～U04）不能 import 同层的 lifecycle，所以登记放在这里。
from __future__ import annotations

import weakref
from typing import TYPE_CHECKING

from ..store import db_maint, retention
from ..base import diskspace
from ..conf import familiar_env
from ..base.lifecycle import Service

if TYPE_CHECKING:
    from ..app import App
    from ..base.lifecycle import Ctx


def disk_watch(app: "App", ctx: "Ctx") -> None:
    ctx.jm.loop("disk_watch", lambda: diskspace.state(app, fresh=True), every_s=lambda: float(diskspace.pol("check_s", 60)), stop=ctx.stop, mode="wait", grace_s=5.0)


_SEEDED: "weakref.WeakSet[App]" = weakref.WeakSet()  # 已放过 / 迁过的 App：init 重跑（重置、导入之后）不再迁，不然恢复回来的旧 kv 地址又被迁走


def seed_familiar_env(app: "App", ctx: "Ctx") -> None:
    if app in _SEEDED:
        return
    d, db = app.cfg.data_dir, app.db
    # Migrate user settings before package defaults can mask them.
    familiar_env.migrate_legacy(d, db.kv_get, db.kv_set)  # 升级时把旧 kv / config.toml 里的地址口令迁一次进去
    familiar_env.seed(d)  # 数据目录里还没有 familiar.env：放一份（安装包带的默认配置，没有就是全注释的模板）；已有的不动
    familiar_env.migrate_packaged_join_token(d, db.kv_get, db.kv_set)
    _SEEDED.add(app)


def services() -> list[Service]:
    return [Service("familiar_env.seed", "U01-util", "recover", seed_familiar_env),
            Service("db.close", "U03-store", "recover", stop="db.close"),
            Service("gate.migrate", "U09-jobs", "recover", "job_manager.gate.migrate"),
            Service("workspace.init", "U03-store", "recover", "ws.init", stop="ws.close"),
            Service("db_maint.loop", "U03-store", "background", lambda app, ctx: db_maint.start(app, ctx.stop), kind="loop", needs_gateway=True),
            Service("retention.rotate_log", "U03-store", "background", lambda app, ctx: retention.rotate_log(retention.core_log(app)), needs_gateway=True),
            Service("diskspace.disk_watch", "U01-util", "background", disk_watch, kind="loop", needs_gateway=True)]
