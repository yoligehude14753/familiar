# 数据控制的归类（T-291，原则 28，G-D30-28 / N-D30-08）：全部在临时目录（app 夹具）、假模型，不碰 ~/.pam。
#   pam.db 的每张表、数据目录的每一项，都要在下面写明导出 / 恢复 / 重置时归哪一类；加了新表、新目录没归类，这里就失败——
#   先想清楚它是用户数据（导出带、恢复换、重置删）还是本机设置（不导出、恢复不覆盖、重置不删），再加进对应的集合。
#   另补：备份期间来的新消息、换到一半 Core 被杀时排着的消息，重启后接着送。
# 已有覆盖不重复写：换库后失败回退、被杀后启动回退（test_data_restore_reset_safety.py）；更新版本的包、Core 升级补表失败换回、大包恢复不了先说明（test_db_schema.py）。
import asyncio
import re
import sqlite3
import threading
import zipfile
from pathlib import Path

import pytest

import pam.datalife.data_controls as dc
from pam.store import tables as tb
from pam.app import App
from pam.runtime.freeze import QUEUE
from pam.entry.rpc import Rpc
from test_data_controls import req_while_busy, rpc
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）

pytestmark = pytest.mark.cfg(modules={"data_controls": True})

# ---- pam.db：每张表归一类（分类写在登记表 pam.tables 里：TABLES[t].data，逐张理由在 why；这里不再手抄表名清单）----
# user / source：用户数据，导出带上、恢复照包里的换、重置删（source 是读取进度：重置选「只读以后的」时留着，T-295）
# keep：本机设置，不导出、恢复不覆盖、重置不删（其中 host 是混合模式 Mac 本地核 ↔ 云端 Core 的同步、远程调用状态，归本机）
# login：登录态和本机才有意义的私有内容，不导出、恢复不覆盖、重置删（原则 28：session_conflicts 存的是聊天原文）
# privacy：隐私名单，导出带、恢复取并集、重置不删；share：共享算力，导出带、恢复看这台有没有、重置不删
# other：事件日志不导出、恢复和重置清空；kv 按前缀分（KV[p].data）；全文索引随主表重建
REG = tb.all_tables()
KEEP = dc.KEEP_TABLES
LOGIN = dc.LOGIN_TABLES
PRIVACY = set(dc.PRIVACY_TABLES)
SHARE = set(dc.SHARE_TABLES)
HOST = {t: REG[t].why for t in dc.HOST_TABLES}  # 逐张理由在登记表里
assert HOST and all(HOST.values()) and set(HOST) <= KEEP and all(REG[t].host for t in HOST)
assert set(dc.SOURCE_TABLES) <= set(tb.tables_where("source")) and set(dc.SOURCE_TABLES) == set(tb.tables_where("source"))


def tables(db: Path) -> set[str]:
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = c.execute("SELECT name, sql FROM sqlite_master WHERE type='table'").fetchall()
    finally:
        c.close()
    fts = {n for n, sql in rows if "VIRTUAL TABLE" in (sql or "").upper()}
    return {n for n, _ in rows if n not in fts and not any(n.startswith(f + "_") for f in fts)}


def test_every_table_is_classified(app):
    found = tables(app.cfg.db_path) - {"sqlite_sequence"}  # sqlite 自己的计数表随库走
    assert found - set(REG) == set(), f"新表没登记（登记进 core/src/pam/store/tables.py 的 TABLES，并写明导出 / 恢复 / 重置时怎么处理）：{sorted(found - set(REG))}"
    c = sqlite3.connect(app.cfg.db_path)
    try:
        users = set(dc._user_tables(c))
    finally:
        c.close()
    # 代码的实际做法和登记一致：_user_tables（导出、恢复、重置共用）= 用户数据 + 读取进度 + 隐私 + 共享 + 旧版登录表
    assert users == {t for t, r in REG.items() if r.data in ("user", "source", "privacy", "share", "login")} & found


def test_classes_behave_on_export_reset(app, tmp_path):
    """每类挑一张表实测：导出带不带、重置删不删。"""
    t = dc.now()
    app.session_store.main_session_id()
    with app.db.write() as c:
        c.execute("INSERT INTO goals(goal_id,title,created_at,updated_at) VALUES('gol_1','学吉他',?,?)", (t, t))
        c.execute("INSERT INTO devices(node_id,platform,display_name,created_at) VALUES('n1','web','网页',?)", (t,))
    out = tmp_path / "e.zip"
    dc.build_archive(app, out)
    p = tmp_path / "p.db"
    with zipfile.ZipFile(out) as z:
        p.write_bytes(z.read("pam.db"))
    c = sqlite3.connect(p)
    try:
        assert c.execute("SELECT count(*) FROM goals").fetchone()[0] == 1
        for k in KEEP | LOGIN | {"events"}:
            if c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (k,)).fetchone():
                assert c.execute(f'SELECT count(*) FROM "{k}"').fetchone()[0] == 0, k
    finally:
        c.close()
    keep_before = {k: app.db.one(f'SELECT count(*) AS n FROM "{k}"')["n"] for k in KEEP}
    priv_before = {k: app.db.one(f'SELECT count(*) AS n FROM "{k}"')["n"] for k in PRIVACY}
    dc.wipe(app)
    assert app.db.one("SELECT count(*) AS n FROM goals")["n"] == 0
    assert {k: app.db.one(f'SELECT count(*) AS n FROM "{k}"')["n"] for k in PRIVACY} == priv_before
    for k, n in keep_before.items():
        if k != "grants":  # 指向已删东西的授权会清掉（_drop_orphan_grants）
            assert app.db.one(f'SELECT count(*) AS n FROM "{k}"')["n"] == n, k


# ---- 数据目录：每一项归一类 ----
DIR_USER = set(dc.USER_DIRS) | set(dc.USER_FILES)  # 用户内容：不进导出包（raw/ 里仍被引用的原图除外），重置先挪进 reset-trash、做完删
DIR_WORKSPACE = {"workspace"}  # 工作区：导出（除 SKIP_WS、缓存目录），恢复换，重置清（connectors/、装上的 skills/ 留着）
DIR_DB = {"pam.db", "agent_sessions.db", "diary.db"}  # 加 -wal / -shm；导出快照、恢复换、重置清表
DIR_CLEARED = {"exports", "cache", "upload-sessions", "logs", "work"}  # 重置清空，不导出（work/out/ 是后台命令的输出文件）
DIR_MACHINE = {  # 本机的：不导出、恢复不动、重置不删
    "config.toml", "connectors.toml", "mcp_servers.toml", "keys", "secrets", "hybrid-keys", "connector_bin", "connector_cfg",
    "blocked_folders.json", "browser-install.status", "memory.lock", "design", "dist", "inspiration-cache", "inspiration-site",
    "mcp-catalog-cache.json",  # MCP 服务推荐清单的联网缓存（mcp_catalog.py）：公开清单，不含用户数据，不导出、恢复不动、重置不删
    "backups", dc.MARK, dc.TRASH, dc.TMP, QUEUE,
    "pam-core.log",  # 本机 Core 的运行日志（启动器写、retention.rotate_log 按大小轮转，storage 第 2 块）：不导出、恢复不动、重置不删
    "install.json",  # install_core.sh 记下的这台的安装参数（selfupdate「更新 Core」照它跑 --update）：不导出、恢复不动、重置不删
    "familiar.env",  # 这台的地址与口令配置（配置表 docs/config-table.md，familiar_env.py）：含登记口令，不导出、恢复不动、重置不删
}
DIR_WS_GIT = {"workspace.git"}  # 工作区版本库（在工作区旁边，workspace.Workspace.git_dir）：旧版本里有用户内容——不导出、恢复不动、重置删（data_controls.wipe）
DIR_ALL = DIR_USER | DIR_WORKSPACE | DIR_DB | DIR_CLEARED | DIR_MACHINE | DIR_WS_GIT
SRC = Path(dc.__file__).parent


def test_every_data_dir_entry_is_classified(app):
    names = {re.sub(r"-(wal|shm)$", "", p.name) for p in app.cfg.data_dir.iterdir()}
    assert names - DIR_ALL == set(), f"数据目录里有没归类的：{sorted(names - DIR_ALL)}"
    # 代码里写到数据目录下的名字（data_dir / "x"、_dir(app, "x")）也都要归类：新功能往数据目录放东西时这里先失败
    pat = re.compile(r"""data_dir\)?\s*/\s*["']([^"'/]+)|_dir\(app,\s*["']([^"']+)["']\)""")
    used = set()
    for f in SRC.rglob("*.py"):
        for m in pat.finditer(f.read_text(encoding="utf-8")):
            used.add(m.group(1) or m.group(2))
    assert used, "没扫到任何数据目录用法：正则过时了"
    assert used - DIR_ALL == set(), f"代码往数据目录写了没归类的：{sorted(used - DIR_ALL)}"


# ---- 备份期间来的新消息：排着，重置做完送进新的主聊天 ----

async def test_message_during_backup_waits_and_lands_after_reset(client, app, fake_llm, monkeypatch):  # noqa: F811
    tok, w = await rpc(client, app)
    w2, _ = await connect(client, tok)
    gate, entered = threading.Event(), threading.Event()
    real = dc.make_backup

    def slow(a, reason):
        entered.set()
        gate.wait(10)
        return real(a, reason)

    monkeypatch.setattr(dc, "make_backup", slow)
    fake_llm.push("收到。")
    reset = asyncio.ensure_future(req_while_busy(w, "data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app)}))
    for _ in range(200):
        if entered.is_set():
            break
        await asyncio.sleep(0.02)
    assert entered.is_set() and app.freeze.on()
    r = (await w2.req("chat.stream", {"text": "备份时发的", "client_message_id": "cm_during"}))["result"]
    assert r["queued"] is True
    assert (app.cfg.data_dir / QUEUE).exists()  # 另记一份：Core 中途被杀也接得上
    gate.set()
    assert "result" in await reset
    for _ in range(300):
        if app.db.one("SELECT 1 AS x FROM messages WHERE message_id='cm_during'"):
            break
        await asyncio.sleep(0.02)
    assert app.db.one("SELECT session_id FROM messages WHERE message_id='cm_during'")["session_id"] == app.session_store.main_session_id()
    assert not (app.cfg.data_dir / QUEUE).exists()


# ---- 换到一半 Core 被杀：重启后接着送排着的消息 ----

async def test_queued_messages_resume_after_restart(app, fake_llm):
    app.session_store.main_session_id()
    data_dir = app.cfg.data_dir
    await app.freeze.hold("reset").__aenter__()  # 冻结着、没放开就被杀
    app.freeze.queue_chat({"text": "被杀前排着的", "client_message_id": "cm_killed"}, None, None)
    await app.close()
    assert (data_dir / QUEUE).exists()
    a2 = App.open(data_dir, llm=fake_llm)
    try:
        fake_llm.push("好的。")
        assert await a2.freeze.resume(Rpc(a2, background=asyncio.ensure_future)) == 1
        for _ in range(300):
            if a2.db.one("SELECT 1 AS x FROM messages WHERE message_id='cm_killed'") and not a2.agent.busy(a2.session_store.main_session_id()):
                break
            await asyncio.sleep(0.02)
        assert a2.db.one("SELECT 1 AS x FROM messages WHERE message_id='cm_killed'")
        assert not (data_dir / QUEUE).exists()
        assert await a2.freeze.resume(Rpc(a2, background=asyncio.ensure_future)) == 0  # 不会送第二遍
    finally:
        await a2.close()


# ---- 混合模式的本机表：重置不删、导出不带；换数据不往配对的 Core 上送 ----

def test_host_tables_survive_reset_and_stay_out_of_export(app, tmp_path):
    from pam.hybrid.sessions import SessionLog

    sid = app.session_store.main_session_id()
    log = SessionLog(app)  # Mac 本地核那一侧：建触发器，本机持有的会话变更记进 session_log
    log.begin(sid, 3, dc.now() + 60)
    t = dc.now()
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('m1',?,'user','你好',?)", (sid, t))
        c.execute("INSERT INTO session_owner(session_id,owner,epoch,lease_until,uploaded_upto) VALUES(?,?,7,0,0)", (sid, "mac1"))
        c.execute("INSERT INTO session_conflicts(origin_core,session_id,lseq,epoch,tbl,op,row_json,ts) VALUES('mac1',?,1,6,'messages','upsert','{}',?)", (sid, t))
    logged = app.db.one("SELECT max(lseq) AS n FROM session_log")["n"]
    assert logged >= 1
    out = tmp_path / "e.zip"
    dc.build_archive(app, out)
    p = tmp_path / "p.db"
    with zipfile.ZipFile(out) as z:
        p.write_bytes(z.read("pam.db"))
    c = sqlite3.connect(p)
    try:
        for name in HOST.keys() | {"session_conflicts"}:
            if c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone():
                assert c.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0] == 0, name
    finally:
        c.close()
    dc.wipe(app)
    assert app.db.one("SELECT count(*) AS n FROM messages WHERE message_id='m1'")["n"] == 0
    # 待上送日志里是聊天原文：重置照删（审查改：原来留着，重置后消息删了日志里还有整行正文，推上去还会把重置前的内容写回云端）
    assert app.db.one("SELECT count(*) AS n FROM session_log WHERE lseq<=?", (logged,))["n"] == 0
    # 重置删的行没记进待上送日志（之后 App.init 补回主会话那一行照常记）
    assert app.db.one("SELECT count(*) AS n FROM session_log WHERE lseq>? AND op='delete'", (logged,))["n"] == 0
    assert app.db.one("SELECT epoch FROM session_owner WHERE session_id=?", (sid,))["epoch"] == 7
    assert app.db.one("SELECT applying FROM session_log_control WHERE id=1")["applying"] == 0
    assert app.db.one("SELECT count(*) AS n FROM session_conflicts")["n"] == 0  # 存的是聊天原文：照删
    app.init()  # init 再跑一次（重置 / 导入之后都会）：本机持有的会话租约不丢
    assert app.db.one("SELECT count(*) AS n FROM session_local_owner WHERE session_id=?", (sid,))["n"] == 1
    with app.db.write() as c:  # 重置后本机持有的会话照常记
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('m2',?,'user','又来了',?)", (sid, t))
    assert app.db.one("SELECT tbl FROM session_log ORDER BY lseq DESC LIMIT 1")["tbl"] == "messages"
    assert app.db.one("SELECT row_json FROM session_log ORDER BY lseq DESC LIMIT 1")["row_json"].find("又来了") > 0
