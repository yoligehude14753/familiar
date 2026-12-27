# 磁盘快满（docs/design/disk-space.md，D35 §2.4）：线一律用 diskspace 的三档（policies/diskspace.toml），这里不另设阈值。
#   low 一档：停后台的大批写入（收图、历史回读、AI 工具会话；history.advice 回 yield、收图回 507），聊天照常；
#   critical 一档（D35 的快满线）：在主对话里说一句并按「卡在你身上」推一次；
#   上传写之前要「大小 + readonly 那一档的线（D35 的保底线）≤ 剩余」（diskspace.ensure），不够就不写、说清缺多少。
# 偏紧线 [system] min_disk_gb 仍归 procs.disk_low（不开新浏览器窗口、不起新 exec）。
# 用法：disk.low(app) 返回停大写入的原因（空串 = 照常）；disk.need(app, n, "upload") 不够抛 NoSpace；disk.storage(app) 给设置页的占用。
from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

from . import design, diskspace

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.disk")
GB = diskspace.GB
NOTIFY_AT = "critical"
KV_NOTIFIED = "disk.full_notified"
NOTIFY_TITLE = "Familiar 那台机器空间快满了"
NOTIFY_TEXT = "只剩 {free}。满了以后消息和记忆会存不下，点开看看哪些占地方。"
REFUSE = {"upload": "Familiar 那台机器空间不够，存不下这个文件"}


class NoSpace(diskspace.DiskLow):
    def __init__(self, what: str, message: str, need: int = 0, free: int = 0, path: str | Path = ""):
        super().__init__(need, free, path, message)
        self.what = what


def pol(key: str, default: float) -> float:
    try:
        return float(design.policy("storage").get(key, default))
    except (TypeError, ValueError):
        return default


def human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    if n < 1024 ** 3:
        return f"{n / 1024 / 1024:.1f} MB"
    return f"{n / 1024 ** 3:.1f} GB"


def human(n: float) -> str:
    return human_size(max(0, int(n)))


def low(app: "App", what: str = "bulk_ingest") -> str:
    """diskspace 说 what 该停：返回原因（空串 = 照常）；到了快满那一档推一次，回到那条线上 rearm_gb 以上解除。"""
    st = diskspace.state(app)
    try:
        _notice(app, st)
    except Exception:  # 说不出去不影响拦
        log.exception("disk full notice")
    return diskspace.blocked(app, what)


def need(app: "App", nbytes: int, what: str) -> None:
    """写 nbytes 之前查（what：upload）：大小 + 保底 > 剩余就抛 NoSpace。"""
    root = getattr(getattr(app, "cfg", None), "data_dir", None)
    if root is None:  # 测试替身没有配置：按空间充足
        return
    try:
        diskspace.ensure(root, nbytes)
    except diskspace.DiskLow as e:
        raise NoSpace(what, REFUSE[what].format(need=human(nbytes), free=human(e.free)), e.need, e.free, root) from None


def _notice(app: "App", st: dict) -> None:
    db = getattr(app, "db", None)
    left = st.get("free")
    if db is None or left is None:
        return
    on = db.kv_get(KV_NOTIFIED) == "1"
    line = diskspace.thresholds(st.get("profile")).get(NOTIFY_AT, 0)
    if left >= line + pol("rearm_gb", 1) * GB:
        if on:
            db.kv_set(KV_NOTIFIED, None)
        return
    if left >= line or on:
        return
    db.kv_set(KV_NOTIFIED, "1")  # 先记再说：发消息出错也不在每张图上重来
    agent = getattr(app, "agent", None)
    if agent is None:
        return
    sid = agent.app.session_store.main_session_id()
    text = f"{NOTIFY_TITLE}：{NOTIFY_TEXT.format(free=human(left))}"
    mid = agent.app.session_store.add_message(sid, "assistant", text, meta={"source": "system", "disk_full": True})
    agent.app.session_store.emit_bot_message(sid, mid, NOTIFY_TITLE, text, source="system", notify_title=NOTIFY_TITLE,
                           notify_text=NOTIFY_TEXT.format(free=human(left)), push_cls="blocked", push_key="disk:full")
    log.warning("disk almost full: %s left under %s", human(left), app.cfg.data_dir)


# ---------- 占用 ----------
def _size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    n = 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                n += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return n


def usage(app: "App") -> list[dict]:
    """Familiar 自己占的各块（同步，调用方放线程里）：聊天和记忆库（含 agent_sessions.db）、文件和附件、收进来的图、自动备份、导出。"""
    d = Path(app.cfg.data_dir)
    db = Path(app.cfg.db_path)
    adb = Path(getattr(getattr(app, "cfg", None), "agent_db_path", d / "agent_sessions.db"))
    dbs = sum(_size(Path(str(p) + s)) for p in (db, adb) for s in ("", "-wal", "-shm") if Path(str(p) + s).exists())
    diary = d / "diary.db"
    parts = [("db", "聊天和记忆", dbs + (_size(diary) if diary.exists() else 0)),
             ("workspace", "文件和附件", _size(app.ws.root) if getattr(app, "ws", None) is not None else 0),
             ("raw", "收进来的图片和原始数据", _size(d / "raw") if (d / "raw").exists() else 0),
             ("backups", "自动备份", _size(d / "backups") if (d / "backups").exists() else 0),
             ("exports", "导出", _size(d / "exports") if (d / "exports").exists() else 0)]
    return [{"key": k, "label": label, "bytes": n, "text": human(n)} for k, label, n in parts]


def storage(app: "App") -> dict:
    """设置页「存储」一行：Familiar 占用多少、这台机器还剩多少、到了 diskspace 的哪一档（ok / low / critical / readonly）；
    versions 给客户端核对两库的 schema 版本（pam / agent_sessions，外库不存在为 null）。"""
    from ..store.db import SCHEMA_VERSION
    from ..store.agent_sessions import AGENT_SCHEMA_VERSION

    parts = usage(app)
    st = diskspace.state(app, fresh=True)
    used, left = sum(p["bytes"] for p in parts), int(st["free"] or 0)
    agent_v = None
    adb = getattr(app, "agent_db", None)
    if adb is not None:
        try:
            r = adb.one("PRAGMA user_version")
            agent_v = int(r["user_version"]) if r else None
        except (sqlite3.DatabaseError, OSError, ValueError, TypeError, AttributeError):
            agent_v = None
    else:
        try:
            adb_path = Path(getattr(app.cfg, "agent_db_path", Path(app.cfg.data_dir) / "agent_sessions.db"))
            if adb_path.exists():
                c = sqlite3.connect(f"file:{adb_path}?mode=ro", uri=True)
                try:
                    agent_v = int(c.execute("PRAGMA user_version").fetchone()[0])
                finally:
                    c.close()
        except (sqlite3.DatabaseError, OSError, ValueError, TypeError, AttributeError):
            agent_v = None
    if agent_v is not None and agent_v > AGENT_SCHEMA_VERSION:
        agent_v = agent_v
    return {"used": used, "free": left, "level": st["level"], "parts": parts,
            "versions": {"pam": SCHEMA_VERSION, "agent_sessions": agent_v},
            "text": f"Familiar 占用 {human(used)}，这台机器还剩 {human(left)}"}
