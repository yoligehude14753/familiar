# 数据控制（设置 > 数据控制，F55；照 Muse Data controls：下载你的数据 / 重置）+ 报告问题（照 Muse Report an issue，只存在 Core 上）。
# 用法：routes(app) 注册 data.export / data.import / data.reset / reports.create、data.backups.list/delete（自动备份）、data.imports.*（别家 AI 记忆搬家，见 ingest/imports.py）；
# export_path(app, id) 给 GET /v1/exports/{id}（导出包和自动备份）。
# 导出包 = zip：manifest.json（format/version）+ pam.db（删掉登录、设备、授权、owner.* 后的快照，密钥遮盖：_Scrub）+ diary.db（同样遮盖） + workspace/（不含 .git、connectors、skills，也不含 EXPORT_SKIP_DIRS 里的缓存 / 依赖目录）。
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import time
import zipfile
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from ..base import oscompat, locale as i18n
from ..base.outcome import best_effort
from ..phone import phone_tasks
from ..identity import trust
from ..store import admission
from ..store.workspace import DEFAULT_NAME
from ..jobs import bg  # 长非 DB 任务走登记线程（各自执行资源，不占 db_write 名额）
from ..store import tables as _tb
from ..identity.auth import NATIVE_VERIFY
from ..compute_share.link import HOST_KEY, host_id_of, host_key_file
from . import data_operations
from .data_confirm import ConfirmError, confirms
from ..store.db import SCHEMA_VERSION, missing_table, new_id, now
from ..store.agent_sessions import AGENT_SCHEMA_VERSION, AGENT_DB_NAME, AGENT_TABLE_NAMES
from ..store.events import DATA_REPLACED
from ..hybrid.sessions import set_applying
from ..base.rpc_base import Field, Route, Schema

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.data_controls")
FORMAT, VERSION = "familiar-export", 1
# manifest.memory 的数：claims 与它的事实链（证据 / 变化 / 纠正 / 条目 / 遗忘禁用表）；memory_fts 是派生索引，导入后重建，不进清单
MEM_TABLES = ("memory_claims", "memory_changes", "memory_evidence", "memory_corrections", "memory_items", "forget_block")
CLAIM_STATUSES = ("kept", "queued", "retry", "pending", "accepted", "stuck", "demoted", "superseded", "dropped", "rejected", "forgotten", "expired", "retracted")
# 导出 / 导入 / 重置时每张表、每个键归哪一类：分类写在登记表里（tables.py 的 TABLES[t].data / KV[p].data，逐张理由在 why 里），
# 这里只是按登记表算出来的同名集合，行为和原来的字面量一致。新表新键没登记过不了 core/tests/test_table_owners.py。
# 混合模式里这台和配对的另一台 Core 之间的同步、远程调用进度：归本机，换了数据也要接着认（会话写权的 epoch 只能往上走、推过来的行和远程调用按 id 去重不重做、
# 本机待上送的日志和开关行不能丢）
HOST_TABLES = {t for t, r in _tb.all_tables().items() if r.host}
# 这台机器自己的设置：不导出、导入不覆盖、重置不删（登录令牌、设备、节点、记住的授权、混合模式令牌、iPhone 推送令牌、登录事件与口令限速计数，加上 HOST_TABLES）
KEEP_TABLES = set(_tb.tables_where("keep"))
# 归本机设置、跟着换机走的（D35「重置时留什么」）：导出带上、恢复照包里的换，重置不删。功能开关、读图选择、共享算力中继
SETTING_KV = _tb.kv_where("setting")
# 隐私名单（C3、R3-07）：导出带上、重置不删，恢复时和包里的取并集。禁用表 forget_block（「不再记的话题」和已忘的人名）
PRIVACY_KV = _tb.kv_where("privacy")
PRIVACY_TABLES = _tb.tables_where("privacy")
# 共享算力的分享和成员：重置不删；恢复时这台已有分享就留这台的，没有才按 shares 参数搬或不搬（DEC-103）。搬的话连分享身份密钥一起，朋友不用重新拿口令
SHARE_TABLES = _tb.tables_where("share")
SHARE_KEY = "keys/" + HOST_KEY  # 搬来的分享身份装在这里（包里是 share/share_ed25519.key，只在有分享时带）；接收方身份 keys/share_ed25519.key 不动，朋友分享给这台的照常能用
LEFT_KV = _tb.kv_key("share.left_behind")  # 恢复时没搬的分享 [{share_id, label, code_hint, created_at}]，分享页列「这些分享留在旧电脑上」
PKG_SHARE_KEY = "share/share_ed25519.key"
# 登录态（原则 27：凭证不外带）：不导出、导入不覆盖本机的，重置照删（原则 28）。云浏览器各网站的登录另在 browser/profiles/（不在工作区，不进包）
# 混合模式里迟到、被隔离的会话写入（session_conflicts）同理：只对这台和它配对的 Core 有意义、不导出，但存的是聊天原文，重置照删
LOGIN_TABLES = set(_tb.tables_where("login"))
RAW_MAX = 1024 * 1024 * 1024  # 导出包里带的原始仓文件（截图、照片原件等，仍被观察引用的）总大小上限（自定）；超了从最旧的起不带，导出页说明
# models.sources：封着本机 key，不导出、导入不覆盖（R24.3）；relay.：本机核自助中继登记（self_relay.py，令牌在 secrets/relay.token，中继一个 host_id 只能登记一次）
KEEP_KV = _tb.kv_where("keep")
DROP_KV = _tb.kv_where("drop")  # 指向本机会话 / 本机备份文件的指针（forget.archive_：备份重写队列）：不导出、导入不带进来
SKIP_WS = {".git", "connectors", "skills"}  # 工作区里装好的能力（连接器、技能）和版本库：不导出、导入不覆盖、重置不删
# 只在导出时排除的缓存 / 依赖目录：任意层级同名目录整棵跳过（工具装包、跑脚本留下的，不是用户数据；冒烟 342 MB 包里 .local/.cache/.npm 占九成）
EXPORT_SKIP_DIRS = {
    ".local": "pip --user / pipx 装的包",
    ".cache": "各类工具缓存",
    ".npm": "npm 缓存",
    ".pnpm-store": "pnpm 缓存",
    ".yarn": "yarn 缓存",
    "node_modules": "npm 依赖",
    "__pycache__": "Python 字节码",
    ".venv": "Python 虚拟环境",
    "venv": "Python 虚拟环境",
    ".tox": "tox 环境",
    ".pytest_cache": "pytest 缓存",
    ".mypy_cache": "mypy 缓存",
    ".ruff_cache": "ruff 缓存",
}
EXPORT_SKIP_FILES = re.compile(r"\.py[co]$|^\.DS_Store$")
SECRET_NAME = re.compile(r"(\.token|\.env|\.key|\.pem)$|^\.env", re.I)
TEXT_MAX = 5 * 1024 * 1024  # 小于这个的文本文件整份过密钥规则；更大的按行分段过
UNZIP_MAX = 8 * 1024 * 1024 * 1024  # 导入包解开后的总大小上限（自定）
BACKUPS_KEPT = 2  # 自动备份保留最近几份（资源审计 B6：每份都是整份，5 份一年后上百 GB）
TMP = "data-op-tmp"  # 导出快照、导入解包的临时目录：放数据目录里（和库同一块盘、空间闸量的就是它；系统 /tmp 可能是内存盘），启动时清掉残留
SPACE_MARGIN = 512 * 1024 * 1024  # 空间闸在估算之外再留的余量（自定）
BACKUP_TTL_S = 30 * 86400  # 重置时没勾「同时删除所有自动备份」：已有的和重置前那份 30 天后自动删（DEC-131）
LEARNED_TRASH = "skills.learned"  # 重置挪走的学到的技能在 TRASH 里的位置：失败回退时放回工作区 skills/
# 已连着的来源的读取进度（G-C3-05）：重置时选「只读以后的」就留着，不从头再读。手机 / 电脑上的数据源、其他 AI 工具的会话文件
SOURCE_TABLES = _tb.tables_where("source")
SOURCE_KV = _tb.kv_where("source")
_ID = re.compile(r"^(exp|bak)_[0-9a-f]{12}$")
# 导出 / 导入 / 下载备份 / 恢复 / 重置同一时间只跑一个：锁由数据操作对象（data_operations.py）持有，活到真实执行结束，不随请求退出而放开。
_lock = data_operations.LOCK
# 数据目录里工作区以外、也算用户内容的（原则 28；account-data.md「重置删用户数据」）：重置时先挪进 TRASH，整个重置做完才删，
# 中途失败或被杀时挪回原处（回退点）。logs/ 另算：日志文件可能正被写着，就地清空。
USER_DIRS = ("raw", "browser", "wf_runs", "replica", "agent-hooks", "app_knowledge", "reports")
USER_FILES = ("promises.jsonl",)
TRASH = "reset-trash"
# 换库操作的持久记录（data_operations.py 读写）：带 format/version、阶段（prepared/applying/committed/rolled_back）和恢复材料引用。
# 旧版本留下的同名文件没有 format，证明不了方向：启动时只呈现待决，不自动回退、不清理（repair-data-operations · unit 3）。
MARK = data_operations.RECORD
ROLLBACK_KV = _tb.kv_key("data.rollback")  # 最近一次自动回退：{op, backup_id, at, why}，备份列表据此标出那一份
RESTORED_KV = _tb.kv_key("data.restored")  # 最近一次恢复后会自动跑 / 先暂停的事，完成页列出


class Unsupported(Exception):
    """导入包不是 Familiar 导出包，或版本对不上。"""


class BackupBad(Exception):
    """刚做完的自动备份读不回来（压缩包损坏、里面的库打不开或没通过自检）：换库 / 删数据之前拦下，什么都还没动。"""


class NoSpace(Exception):
    """磁盘剩余空间不够这次导出 / 备份 / 恢复（资源审计 A4）：写之前先拦下，不写到一半把盘写满。"""


def _gb(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GB"


def ensure_space(path: Path, need: int, what: str) -> None:
    """path 所在盘剩余 < need + SPACE_MARGIN 就抛 NoSpace（「要 X，只剩 Y」）。量不出来（路径不存在等）不拦。"""
    try:
        free = shutil.disk_usage(path).free
    except OSError:
        return
    if free < need + SPACE_MARGIN:
        raise NoSpace(f"磁盘空间不够{what}：大约要 {_gb(need + SPACE_MARGIN)}，只剩 {_gb(free)}。清出空间后再试")


def _size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def _tree_size(root: Path, skip: set[str] = set()) -> int:
    n = 0
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in skip]
        for f in files:
            try:
                n += os.lstat(os.path.join(d, f)).st_size
            except OSError:
                pass
    return n


def archive_need(app: "App") -> int:
    """打一个导出包 / 自动备份峰值要的空间：库快照（pam.db + agent_sessions.db）+ VACUUM 再一份 + 日记 + 工作区 + 原图（受 RAW_MAX）。往大了估。"""
    db = _size(app.cfg.db_path) + _size(Path(str(app.cfg.db_path) + "-wal"))
    adb_path = Path(app.cfg.data_dir / AGENT_DB_NAME)
    adb = _size(adb_path) + _size(Path(str(adb_path) + "-wal"))
    return 2 * db + 2 * adb + 2 * _size(app.cfg.data_dir / "diary.db") + _tree_size(app.ws.root, set(EXPORT_SKIP_DIRS) | SKIP_WS) \
        + min(RAW_MAX, _tree_size(app.cfg.data_dir / "raw"))


def _tmp_root(app: "App") -> Path:
    d = app.cfg.data_dir / TMP
    d.mkdir(parents=True, exist_ok=True)
    return d


def clean_partials(app: "App") -> None:
    """启动时：上次导出 / 备份 / 升级副本写到一半被杀或盘满留下的 .part 和临时目录删掉；
    导出按「正常完成只留最新一份」的语义补一次清理（发布后、清旧前被杀，只会多留几个完整包）。"""
    oscompat.rmtree(app.cfg.data_dir / TMP, ignore_errors=True)
    for name in ("exports", "backups"):
        d = app.cfg.data_dir / name
        if d.is_dir():
            for p in d.glob("*.part"):
                p.unlink(missing_ok=True)
    sweep_exports(app)


# ---------- 导出 ----------

def _user_tables(c: sqlite3.Connection) -> list[str]:
    """要导出 / 导入 / 重置的表：去掉 KEEP_TABLES、FTS 虚表和影子表、sqlite 内部表。events 另算（导入 / 重置时清空，不导出）。"""
    rows = c.execute("SELECT name, sql FROM sqlite_master WHERE type='table'").fetchall()
    fts = {r[0] for r in rows if "VIRTUAL TABLE" in (r[1] or "").upper()}
    out = []
    for name, _ in rows:
        if name in KEEP_TABLES or name in fts or name.startswith("sqlite_") or name in ("events", "kv", "memory_recall_log"):
            continue
        if any(name.startswith(f + "_") for f in fts):
            continue
        out.append(name)
    return sorted(out)


def _count(db: Path, table: str, where: str = "") -> int:
    """只读打开 db 数 table 的行；没有这张表回 0。"""
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            return 0
        return c.execute(f'SELECT count(*) FROM "{table}" {where}').fetchone()[0]
    finally:
        c.close()


def _mem_manifest(c: sqlite3.Connection) -> dict:
    """每张记忆表行数 + 内容 sha256、claims 按 status 计数（缺的补 0）：导出包凭它自证完整。"""
    def h(t: str) -> str:  # 主键序逐行规范化再 hash：导入侧同一算法复算，比的是「行没少、没被改」
        order = ", ".join(str(i) for i in range(1, min(2, len(c.execute(f'PRAGMA table_info("{t}")').fetchall())) + 1))  # 单列表不能 ORDER BY 2
        rows = (json.dumps([v.hex() if isinstance(v, bytes) else v for v in r], ensure_ascii=False) for r in c.execute(f'SELECT * FROM "{t}" ORDER BY {order}'))
        return hashlib.sha256("\n".join(rows).encode()).hexdigest()
    have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    tabs = {t: {"rows": c.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0], "sha256": h(t)} for t in MEM_TABLES if t in have}
    n = dict.fromkeys(CLAIM_STATUSES, 0) | (dict(c.execute("SELECT status, count(*) FROM memory_claims GROUP BY status")) if "memory_claims" in have else {})
    return {"tables": tabs, "claims_by_status": n}


def _fts_tables(c: sqlite3.Connection) -> list[str]:
    return [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND upper(sql) LIKE '%VIRTUAL TABLE%USING FTS5%'")]


def _kv_kept(key: str) -> bool:
    return key.startswith(KEEP_KV)


# JSON 里的 "client_secret": "…"：credentials.SECRET_PATTERNS 的 KEY=值 规则要求名字后直接跟 = / :，带引号的键名认不出（G-D30-07）。
# 键名不认光秃秃的 "key"（自己库里的结构化数据常用它存普通值）
_JSON_SECRET = re.compile(r'(?i)("(?:[A-Za-z0-9][A-Za-z0-9_.-]*?(?:key|token|secret|password|passwd|pwd))"|"(?:secret|token|password|passwd|pwd)")(\s*:\s*")([^"\\\s]{8,})(")')
# 文本列先用 LIKE 粗筛再逐行跑密钥规则：大库里绝大多数行一条都不命中
_HINTS = ("key", "token", "secret", "passw", "pwd", "private", "bearer", "sk-", "akia", "aiza", "ghp_", "gho_", "ghu_", "ghs_", "ghr_",
          "github_pat", "xox", "xapp-", "tvly-", "hf_", "eyj", "://", "glpat")


class _Scrub:
    """导出前遮密钥：已知值（本机配置里的 key）+ 按格式认得出的（safety.Redactor 的 SECRET_PATTERNS）+ JSON 键名规则，都换成遮盖词。
    formats=False（自动备份）：只遮已知值。备份也是换库失败时的回退点，按格式认的会误伤聊天原文，回退后就找不回来了。"""

    def __init__(self, app: "App", formats: bool = True):
        self.values, self.mask, self._r, self._lang, self.formats = app.redactor.values(), _mask(app), app.redactor, app.cfg.language, formats

    def __call__(self, text: str) -> str:
        for v in self.values:
            if v in text:
                text = text.replace(v, self.mask)
        if not self.formats:
            return text
        text = self._r.mask_text(text, self._lang)
        return _JSON_SECRET.sub(lambda m: m.group(0) if m.group(3).startswith("SECRET_") else m.group(1) + m.group(2) + self.mask + m.group(4), text)


def _redact_db(c: sqlite3.Connection, scrub: _Scrub, tables: list[str]) -> None:
    for t in tables:
        cols = [r[1] for r in c.execute(f'PRAGMA table_info("{t}")') if (r[2] or "").upper() in ("TEXT", "")]
        for col in cols:
            for v in scrub.values:  # 已知值不一定带提示词：整列替换
                c.execute(f'UPDATE "{t}" SET "{col}"=replace("{col}", ?, ?) WHERE instr("{col}", ?) > 0', (v, scrub.mask, v))
            if not scrub.formats:
                continue
            where = " OR ".join(f'lower("{col}") LIKE ?' for _ in _HINTS)
            try:
                rows = c.execute(f'SELECT rowid, "{col}" FROM "{t}" WHERE typeof("{col}")=\'text\' AND ({where})', [f"%{h}%" for h in _HINTS]).fetchall()
            except sqlite3.OperationalError:  # WITHOUT ROWID 表
                continue
            for rid, v in rows:
                out = scrub(v)
                if out != v:
                    c.execute(f'UPDATE "{t}" SET "{col}"=? WHERE rowid=?', (out, rid))


def _snapshot_db(src: Path, dst: Path, scrub: _Scrub, box: dict | None = None) -> dict:
    """pam.db 快照：另开只读连接走 sqlite backup（WAL 下不挡主连接），再删掉本机设置、事件、FTS 内容，遮盖密钥值。返回各项计数。"""
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)
    finally:
        s.close()
    try:
        for t in KEEP_TABLES | LOGIN_TABLES | {"events"}:
            if d.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone():
                d.execute(f'DELETE FROM "{t}"')
        if d.execute("SELECT 1 FROM sqlite_master WHERE name='phone_runs'").fetchone():
            phone_tasks.clear_tokens(d)
        d.execute("DELETE FROM kv WHERE " + " OR ".join("key LIKE ?" for _ in KEEP_KV + DROP_KV), [p + "%" for p in KEEP_KV + DROP_KV])
        _redact_db(d, scrub, _user_tables(d) + ["kv"])  # 先遮盖（触发器同步索引），再清索引
        for f in _fts_tables(d):  # 搜索索引导入后重建，不带进包里（也就不会带出没遮盖的原文）
            d.execute(f'INSERT INTO "{f}"("{f}") VALUES(\'delete-all\')' if _external(d, f) else f'DELETE FROM "{f}"')
        d.commit()
        if box is not None:  # 遮盖、清索引都做完再算：hash 对的就是包里那一份
            box["memory"] = _mem_manifest(d)
        counts = {k: d.execute(f"SELECT count(*) FROM {t}{w}").fetchone()[0] for k, t, w in (
            ("chats", "sessions", ""), ("messages", "messages", ""), ("goals", "goals", ""), ("tasks", "tasks", " WHERE is_heartbeat=0"),
            ("ideas", "ideas", ""), ("artifacts", "artifacts", " WHERE deleted=0"))}
        d.execute("VACUUM")
    finally:
        d.close()
    return counts


def _snapshot_agent_db(src: Path, dst: Path, scrub: _Scrub) -> dict:
    """agent_sessions.db 快照：sqlite backup → 遮盖密钥值 → VACUUM。返回行数。"""
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)
    finally:
        s.close()
    try:
        _redact_db(d, scrub, _user_tables(d) + ["kv"])
        d.commit()
        counts = {t: d.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
                  for t in AGENT_TABLE_NAMES if d.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()}
        d.execute("VACUUM")
    finally:
        d.close()
    return counts


def _external(c: sqlite3.Connection, fts: str) -> bool:
    sql = (c.execute("SELECT sql FROM sqlite_master WHERE name=?", (fts,)).fetchone() or [""])[0] or ""
    return "content=" in sql.replace(" ", "").lower() and "content=''" not in sql.replace(" ", "").lower()


def _ws_files(root: Path):
    """导出要打包的工作区文件：(目录 fd, 文件名, 相对路径)。跳过 SKIP_WS（顶层）、EXPORT_SKIP_DIRS（任意层，整棵不进）、软链、密钥名和缓存文件。
    oscompat.walk_files 逐级钉住目录（POSIX 用 fd）、不跟软链：walk 之后把中间目录换成软链也带不出工作区外的文件。"""
    if not root.is_dir():  # 新装还没建工作区：walk_files 会抛 FileNotFoundError（os.walk 是静默不出）
        return
    for dfd, d, dirs, files in oscompat.walk_files(root):
        top = os.path.samefile(d, root)
        dirs[:] = sorted(n for n in dirs if n not in EXPORT_SKIP_DIRS and not (top and n in SKIP_WS))
        rel_dir = Path(d).relative_to(root)
        for n in sorted(files):
            if SECRET_NAME.search(n) or EXPORT_SKIP_FILES.search(n):
                continue
            yield dfd, n, (rel_dir / n).as_posix()


# 出处：nanoMuse nanomuse/server/data_export.py `_read_file` / `_write_entry`（GPL-3.0-or-later，commit f86708a）；
# 改为流式写入（工作区里是用户自己的文件，不设单文件上限），硬链接 / 非普通文件跳过并记进 manifest
def _open_ws_file(dfd, name: str) -> tuple[int, os.stat_result] | None:
    """不跟软链打开 dfd 下的 name，只认普通文件且只有一个链接（工作区可被 agent 写：硬链到 secrets/ 的文件不带出）；否则 None。"""
    try:
        fd = oscompat.open_in(dfd, name)
    except OSError:
        return None
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        os.close(fd)
        return None
    return fd, st


def _zip_info(name: str, st: os.stat_result) -> zipfile.ZipInfo:
    """zip 的时间从 1980 年起：更早的（1970 时间戳、某些同步盘产物）钳到下限，不让整次导出 ValueError；保留权限位。"""
    when = min(max(time.localtime(st.st_mtime)[:6], (1980, 1, 1, 0, 0, 0)), (2107, 12, 31, 23, 59, 58))
    info = zipfile.ZipInfo(name, when)
    info.external_attr = (st.st_mode & 0xFFFF) << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    return info


def _write_entry(z: zipfile.ZipFile, info: zipfile.ZipInfo, f, st: os.stat_result, scrub: _Scrub) -> None:
    """UTF-8 文本过一遍 scrub 再写入（TEXT_MAX 以上的按行分段过）；不是 UTF-8 文本的（图片、压缩包等）原样流式拷贝。"""
    if st.st_size <= TEXT_MAX:
        data = f.read(TEXT_MAX + 1)
        try:
            data = scrub(data.decode("utf-8")).encode("utf-8")
        except UnicodeDecodeError:
            pass
        z.writestr(info, data)
        return
    with z.open(info, "w", force_zip64=True) as w:
        _stream_scrub(f, w, scrub)


def _stream_scrub(f, w, scrub: _Scrub, chunk: int = 1 << 20) -> None:
    """大文件：开头是 UTF-8 文本就按整行分段 scrub（私钥块不从中间切开，单段最多攒到 TEXT_MAX）；中途遇到解不开的字节或一开始就不是文本，余下原样拷贝。"""
    import codecs

    head = f.read(chunk)
    dec = codecs.getincrementaldecoder("utf-8")()
    try:
        if b"\0" in head:
            raise UnicodeDecodeError("utf-8", head, 0, 1, "binary")
        buf = dec.decode(head)
    except UnicodeDecodeError:
        w.write(head)
        shutil.copyfileobj(f, w, chunk)
        return
    while True:
        data = f.read(chunk)
        if data:
            try:
                buf += dec.decode(data)
            except UnicodeDecodeError:
                w.write(scrub(buf).encode("utf-8") + data)
                shutil.copyfileobj(f, w, chunk)
                return
        cut = len(buf) if not data else buf.rfind("\n") + 1
        begin = buf.rfind("-----BEGIN", 0, cut)
        if data and begin > buf.rfind("-----END", 0, cut) and len(buf) < TEXT_MAX:
            cut = buf.rfind("\n", 0, begin) + 1
        if cut == 0 and len(buf) >= TEXT_MAX:  # 超长单行（压成一行的 JSON 等）：硬切
            cut = len(buf)
        if cut > 0:
            w.write(scrub(buf[:cut]).encode("utf-8"))
            buf = buf[cut:]
        if not data:
            if buf:
                w.write(scrub(buf).encode("utf-8"))
            return


def _raw_wanted(db: Path, agent_db: Path | None = None) -> list[str]:
    """快照里仍被观察引用的原始仓文件（raw:<源>/<相对路径>[#片段] → 相对 raw/ 的路径），加上还登记着的导入批次的 batch.json（导入列表靠它）。
    pam 快照和 agent_sessions.db 快照都算：agent.* 观察 / 导入批次引用到的原件不能漏带。"""
    from ..ingest.imports import META

    refs: set[str] = set()
    snapshots = [(db, "observations", "ingest_sources")]
    if agent_db is not None:
        snapshots.append((agent_db, "agent_observations", "agent_ingest_sources"))
    for path, obs_table, src_table in snapshots:
        if not Path(path).is_file():
            continue
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if obs_table in have:
                refs |= {r[0][4:].split("#", 1)[0] for r in c.execute(f"SELECT DISTINCT raw_ref FROM {obs_table} WHERE raw_ref LIKE 'raw:%'")}
            if src_table in have:
                refs |= {f"{r[0]}/{META}" for r in c.execute(f"SELECT source FROM {src_table} WHERE source LIKE 'import.%'")}
        finally:
            c.close()
    return sorted(r for r in refs if r)


def _write_raw(z: zipfile.ZipFile, root: Path, rels: list[str], scrub: _Scrub) -> dict:
    """把 rels 里的原始仓文件写进 raw/：只认 root 下、不经软链的普通文件；新的优先，总大小到 RAW_MAX 为止，其余记进 skipped。"""
    out = {"files": 0, "bytes": 0, "skipped_files": 0, "skipped_bytes": 0, "limit": RAW_MAX}
    if not rels or not root.is_dir():
        return out
    found = []
    for rel in rels:
        parts = Path(rel).parts
        if not parts or any(x in ("", ".", "..") for x in parts) or Path(rel).is_absolute():
            continue
        p, linked = root, False
        for x in parts:  # 逐级不跟软链：原始仓里换成软链的不带出原始仓外的文件
            p = p / x
            linked = linked or p.is_symlink()
        try:
            st = p.lstat()
        except OSError:
            continue
        if linked:
            continue
        if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
            found.append((st.st_mtime, rel, p))
    for _, rel, p in sorted(found, reverse=True):
        try:
            fd = oscompat.open_nofollow(p)
        except OSError:
            continue
        st = os.fstat(fd)
        if out["bytes"] + st.st_size > RAW_MAX:
            os.close(fd)
            out["skipped_files"] += 1
            out["skipped_bytes"] += st.st_size
            continue
        with os.fdopen(fd, "rb") as f:
            _write_entry(z, _zip_info("raw/" + Path(rel).as_posix(), st), f, st, scrub)
        out["files"] += 1
        out["bytes"] += st.st_size
    if out["skipped_files"]:
        log.info("export: %d raw files (%d bytes) over RAW_MAX, not included", out["skipped_files"], out["skipped_bytes"])
    return out


def build_archive(app: "App", out: Path, formats: bool = True) -> dict:
    """写一个导出包到 out（先写 .part 再改名）；返回 manifest。同步执行，调用方放到线程里。formats 见 _Scrub。"""
    scrub = _Scrub(app, formats)
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_suffix(".part")
    try:
        return _build(app, out, part, scrub)
    finally:
        part.unlink(missing_ok=True)  # 成功时已改名；失败（盘满等）不留半截


def _build(app: "App", out: Path, part: Path, scrub: _Scrub) -> dict:
    with tempfile.TemporaryDirectory(dir=_tmp_root(app)) as tmp:
        db = Path(tmp) / "pam.db"
        box: dict = {}
        counts = _snapshot_db(app.cfg.db_path, db, scrub, box)
        agent_src = Path(app.cfg.data_dir / AGENT_DB_NAME)
        agent_db = None
        if agent_src.exists():
            agent_db = Path(tmp) / AGENT_DB_NAME
            acounts = _snapshot_agent_db(agent_src, agent_db, scrub)
            counts = {**counts, **acounts}
        diary = app.cfg.data_dir / "diary.db"
        manifest = {"format": FORMAT, "version": VERSION, "schema": SCHEMA_VERSION,
                    "agent_schema": AGENT_SCHEMA_VERSION,
                    "created_at": int(now() * 1000), "app": _app_version(),
                    "contents": {"db": "pam.db", "agent_sessions": AGENT_DB_NAME if agent_db is not None else None,
                                 "diary": "diary.db" if diary.exists() else None, "workspace": "workspace/"}, "counts": counts}
        manifest["memory"] = box["memory"]
        part.touch(mode=0o600)  # 整份聊天记录：只给 Core 自己的用户读
        os.chmod(part, 0o600)
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, allowZip64=True, strict_timestamps=False) as z:
            z.write(db, "pam.db")
            if agent_db is not None:
                z.write(agent_db, AGENT_DB_NAME)
            if diary.exists():
                dd = Path(tmp) / "diary.db"
                s, d = sqlite3.connect(f"file:{diary}?mode=ro", uri=True), sqlite3.connect(str(dd))
                try:
                    s.backup(d)
                    _redact_db(d, scrub, _user_tables(d))
                    d.commit()
                    d.execute("VACUUM")  # 改掉的旧值还在空闲页里
                finally:
                    s.close(), d.close()
                z.write(dd, "diary.db")
            skipped: list[str] = []
            for dfd, name, rel in _ws_files(app.ws.root):
                opened = _open_ws_file(dfd, name)
                if opened is None:  # 读的时候已没了、换成了软链 / 硬链接 / 特殊文件
                    skipped.append(rel)
                    continue
                fd, st = opened
                with os.fdopen(fd, "rb") as f:
                    _write_entry(z, _zip_info("workspace/" + rel, st), f, st, scrub)
            if skipped:
                manifest["skipped"] = skipped[:200]
                log.info("export skipped %d workspace files (linked / special / vanished)", len(skipped))
            manifest["raw"] = _write_raw(z, app.cfg.data_dir / "raw", _raw_wanted(db, agent_db), scrub)
            if manifest["raw"]["files"]:
                manifest["contents"]["raw"] = "raw/"
            key = host_key_file(app.cfg.data_dir)
            if key.is_file() and not key.is_symlink() and _count(db, "share_shares"):  # 恢复时选「搬」用（DEC-103）
                z.write(key, PKG_SHARE_KEY)
                manifest["contents"]["share_key"] = PKG_SHARE_KEY
            manifest["unzipped"] = sum(i.file_size for i in z.infolist())
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    part.replace(out)
    return manifest


def _mask(app: "App") -> str:
    from ..guard.safety import mask

    return mask(app.cfg.language)


def _app_version() -> str:
    """线上实际版本，与 /v1/health 的 core_version.version 同源（不是 pyproject.toml 里固定的包版本）。"""
    from ..conf.config import core_version

    return core_version()["version"]


def _peek(app: "App", name: str) -> Path:
    return app.cfg.data_dir / name


def _dir(app: "App", name: str) -> Path:
    d = _peek(app, name)
    d.mkdir(parents=True, exist_ok=True)
    if name in ("backups", "exports"):  # 里面是整份数据（含回退要用的粘贴过的密钥原文）：目录也只给本用户
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
    return d


def export_path(app: "App", export_id: str) -> Path | None:
    """GET /v1/exports/{id}：都在 exports/。exp_ 是导出包；bak_ 是自动备份全面遮过密钥的下载副本（backup_download 做，备份原件不给下载）。"""
    if not _ID.match(export_id or ""):
        return None
    p = _dir(app, "exports") / f"{export_id}.zip"
    return p if p.is_file() else None


def _backup_meta(p: Path) -> dict:
    try:
        meta = json.loads(p.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    return meta if isinstance(meta, dict) else {}


def _drop_backup(app: "App", p: Path) -> None:
    """删一份自动备份：zip、说明 json、下载副本一起。"""
    p.unlink(missing_ok=True)
    p.with_suffix(".json").unlink(missing_ok=True)
    (app.cfg.data_dir / "exports" / p.name).unlink(missing_ok=True)


def prune_backups(app: "App") -> None:
    """删掉过了 expires_at 的自动备份（重置时标的，DEC-131）。新做备份、Core 启动时各跑一次（列备份只过滤过期的、不删）。"""
    t = int(now() * 1000)
    for p in _dir(app, "backups").glob("bak_*.zip"):
        exp = _backup_meta(p).get("expires_at")
        if isinstance(exp, (int, float)) and exp <= t:
            _drop_backup(app, p)


def expire_backups(app: "App", delete: bool) -> None:
    """重置做完：delete 就把自动备份全删；否则每份标上 30 天后过期（已经标过、更早过期的不往后推）。"""
    exp = int((now() + BACKUP_TTL_S) * 1000)
    for p in _dir(app, "backups").glob("bak_*.zip"):
        if delete:
            _drop_backup(app, p)
            continue
        meta = _backup_meta(p)
        if isinstance(meta.get("expires_at"), (int, float)) and meta["expires_at"] <= exp:
            continue
        meta.setdefault("backup_id", p.stem)
        meta.setdefault("created_at", int(p.stat().st_mtime * 1000))
        oscompat.write_atomic(p.with_suffix(".json"), json.dumps({**meta, "expires_at": exp}, ensure_ascii=False))


def list_backups(app: "App") -> list[dict]:
    """自动备份，新的在前；json 丢了的用文件时间。expires_at：重置时标的自动删除时间（毫秒），没有就是一直留（只受 BACKUPS_KEPT 限）。
    只读：过期的不列，删由 prune_backups（新做备份、启动时）做。"""
    out = []
    t = int(now() * 1000)
    for p in _peek(app, "backups").glob("bak_*.zip"):
        if not _ID.match(p.stem):
            continue
        meta = _backup_meta(p)
        if isinstance(meta.get("expires_at"), (int, float)) and meta["expires_at"] <= t:
            continue
        st = p.stat()
        created = int(meta.get("created_at") or st.st_mtime * 1000)
        out.append({"backup_id": p.stem, "reason": meta.get("reason") or "", "name": download_name(app, created), "size": st.st_size,
                    "created_at": created, "url": f"/v1/exports/{p.stem}", **({"expires_at": meta["expires_at"]} if meta.get("expires_at") else {})})
    return sorted(out, key=lambda b: -b["created_at"])


def delete_backup(app: "App", backup_id: str) -> None:
    if not _ID.match(backup_id or "") or not backup_id.startswith("bak_"):
        raise KeyError("备份不存在")
    p = _dir(app, "backups") / f"{backup_id}.zip"
    if not p.is_file():
        raise KeyError("备份不存在")
    _drop_backup(app, p)


def download_name(app: "App", created_ms: int) -> str:
    """导出包、备份的下载名按所在地的钟点（G-C8-04）。"""
    from ..guard.safety import iso_local

    return f"Familiar-{iso_local(app, created_ms / 1000, '%Y%m%d-%H%M')}.zip"


def room_for_backup(app: "App") -> None:
    ensure_space(app.cfg.data_dir, archive_need(app), "先做自动备份")


def _published_exports(d: Path) -> list[Path]:
    """已经发布出来的完整导出包（只有 .zip；写了一半的 .part 不是可下载的旧包，不算「上一份完整导出」）。"""
    return sorted((p for p in d.glob("exp_*.zip") if _ID.match(p.stem)), key=lambda p: p.stat().st_mtime)


def sweep_exports(app: "App", keep: str | None = None) -> None:
    """清掉不再需要的旧导出、并收拾写了一半的 .part：只按「完整已发布」认旧包，可重入。
    keep 给了就留它（刚发布的那份），否则留最新的一份。发布后、清旧前进程退出只会多留几个完整包，下一次收尾在这里补上。"""
    d = _peek(app, "exports")
    if not d.is_dir():
        return
    for p in d.glob("exp_*.part"):
        p.unlink(missing_ok=True)
    full = [p for p in _published_exports(d) if p.stem != keep]
    for p in (full if keep else (full[:-1] if full else [])):
        try:
            p.unlink(missing_ok=True)
        except OSError:  # 清旧失败不能转而删掉新包，也不能谎称旧包已清空
            log.warning("旧导出包没删掉：%s", p.name)


def make_export(app: "App") -> dict:
    """新导出：构建新包 → 原子发布 → 成功后才回收之前那份完整导出。
    顺序是硬要求：上一份完整导出在新包发布之前一直可下载（空间不够、构建到一半失败时它照旧在），
    也不能先删后建——旧包和新包都不是「可回滚的临时件」。"""
    d = _dir(app, "exports")
    ensure_space(d, archive_need(app), "导出")  # 空间不够：连旧包都不动
    eid = new_id("exp")
    pub = d / f"{eid}.zip"
    m = build_archive(app, pub)  # 自己写 .part、成功才 replace：到这里新包已经完整
    size = pub.stat().st_size
    sweep_exports(app, keep=eid)  # 发布之后才清旧；清旧失败只记日志，新包不动
    return {"export_id": eid, "name": download_name(app, m["created_at"]), "size": size, "created_at": m["created_at"],
            "url": f"/v1/exports/{eid}", "counts": m["counts"], "raw": m["raw"], "restore": restore_fit(size, m["unzipped"])}


def restore_fit(size: int, unzipped: int) -> dict:
    """这个包传得回来、解得开吗（G-D30-10）：恢复走分块续传，单个文件上限 uploads.MAX_RESUMABLE_BYTES，解开总大小上限 UNZIP_MAX。超了导出页先说明。"""
    from ..ingest.uploads import MAX_RESUMABLE_BYTES

    return {"ok": size <= MAX_RESUMABLE_BYTES and unzipped <= UNZIP_MAX, "upload_limit": MAX_RESUMABLE_BYTES, "unzip_limit": UNZIP_MAX,
            "unzipped": unzipped}


def verify_backup(zpath: Path) -> None:
    """备份写完马上读一遍：压缩包逐条校验、包里的 pam.db 过一遍 quick_check。不通过抛 BackupBad。
    备份是换库 / 重置失败时唯一的回退点，写下来没人读过的备份不算备份。"""
    try:
        with zipfile.ZipFile(zpath) as z:
            bad = z.testzip()
            if bad:
                raise BackupBad(f"备份里的 {bad} 读不出来")
            with tempfile.TemporaryDirectory(dir=zpath.parent) as tmp:
                names = set(z.namelist())
                for name in ("pam.db",) + ((AGENT_DB_NAME,) if AGENT_DB_NAME in names else ()):
                    db = Path(z.extract(name, tmp))
                    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
                    try:
                        verdict = c.execute("PRAGMA quick_check").fetchone()[0]
                    finally:
                        c.close()
                    if verdict != "ok":
                        raise BackupBad(f"备份里的 {name} 没通过自检")
    except (zipfile.BadZipFile, sqlite3.DatabaseError, KeyError, OSError) as e:
        raise BackupBad(f"备份读不回来（{type(e).__name__}）") from e


def make_backup(app: "App", reason: str) -> dict:
    """导入 / 重置前的自动备份：<data_dir>/backups/bak_<id>.zip（格式同导出包，能直接拿来导入），保留最近 BACKUPS_KEPT 份。"""
    d = _dir(app, "backups")
    prune_backups(app)
    for stale in d.glob("bak_*.part"):  # 以前写到一半断掉留下的
        stale.unlink(missing_ok=True)
    room_for_backup(app)
    bid = new_id("bak")
    p = d / f"{bid}.zip"
    try:
        m = build_archive(app, p, formats=False)
    except BaseException:
        p.with_suffix(".part").unlink(missing_ok=True)
        raise
    try:
        verify_backup(p)
    except BaseException:  # 读不回来的备份不留着：留着等于让回退点看上去还在
        p.unlink(missing_ok=True)
        raise
    oscompat.write_atomic(d / f"{bid}.json", json.dumps({"backup_id": bid, "reason": reason, "created_at": m["created_at"]}, ensure_ascii=False))
    olds = sorted(d.glob("bak_*.zip"), key=lambda x: x.stat().st_mtime)[:-BACKUPS_KEPT]
    for o in olds:
        _drop_backup(app, o)
    return {"backup_id": bid, "name": download_name(app, m["created_at"]), "size": p.stat().st_size, "created_at": m["created_at"]}


def backup_download(app: "App", backup_id: str) -> dict:
    """自动备份「下载」：备份本身只遮已知值（它是换库失败时的回退点，聊天原文得原样），拿到这台以外之前和导出一样全面遮一遍，
    另存 exports/<backup_id>.zip（只留最近下载的一份；备份删了、过期了一起删）。同步执行，调用方放线程里。"""
    if not _ID.match(backup_id or "") or not backup_id.startswith("bak_"):
        raise KeyError("备份不存在")
    src = _dir(app, "backups") / f"{backup_id}.zip"
    if not src.is_file():
        raise KeyError("备份不存在")
    d = _dir(app, "exports")
    out = d / src.name
    if not out.is_file():
        for old in d.glob("bak_*.zip"):
            old.unlink(missing_ok=True)
        with zipfile.ZipFile(src) as z:
            unzipped = sum(i.file_size for i in z.infolist())
        ensure_space(d, unzipped + _size(src), "准备下载")
        _rescrub(app, src, out)
    created = _backup_meta(src).get("created_at") or int(src.stat().st_mtime * 1000)
    return {"backup_id": backup_id, "name": download_name(app, created), "size": out.stat().st_size, "url": f"/v1/exports/{backup_id}"}


def _rescrub(app: "App", src: Path, out: Path) -> None:
    """把一个只遮了已知值的包（自动备份）按导出的规则（_Scrub 全规则）重遮一遍写到 out：两个库逐列遮、清搜索索引，工作区和原图逐个文件遮，其余原样。"""
    from types import SimpleNamespace

    scrub = _Scrub(app)
    part = out.with_suffix(".part")
    try:
        with tempfile.TemporaryDirectory(dir=_tmp_root(app)) as tmp, zipfile.ZipFile(src) as zin:
            part.touch(mode=0o600)
            os.chmod(part, 0o600)
            with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, allowZip64=True, strict_timestamps=False) as z:
                mem: dict | None = None
                for info in zin.infolist():
                    name = info.filename
                    if name in ("pam.db", "diary.db", AGENT_DB_NAME):
                        p = Path(zin.extract(info, tmp))
                        d = sqlite3.connect(str(p))
                        try:
                            for f in _fts_tables(d):  # 备份里外部内容索引是清空的：改行时触发器要从索引里删旧词，先重建，否则库会坏
                                if _external(d, f):
                                    d.execute(f'INSERT INTO "{f}"("{f}") VALUES(\'rebuild\')')
                            _redact_db(d, scrub, _user_tables(d) + (["kv"] if name == "pam.db" else []))
                            for f in _fts_tables(d):
                                d.execute(f'INSERT INTO "{f}"("{f}") VALUES(\'delete-all\')' if _external(d, f) else f'DELETE FROM "{f}"')
                            d.commit()
                            mem = _mem_manifest(d) if name == "pam.db" else mem  # 重遮过的库要重算，否则清单是假的
                            d.execute("VACUUM")
                        finally:
                            d.close()
                        z.write(p, name)
                        p.unlink()
                    elif name.startswith(("workspace/", "raw/")) and not info.is_dir():
                        ni = zipfile.ZipInfo(name, info.date_time)
                        ni.external_attr, ni.compress_type = info.external_attr, zipfile.ZIP_DEFLATED
                        with zin.open(info) as f:
                            _write_entry(z, ni, f, SimpleNamespace(st_size=info.file_size), scrub)
                    elif name == "manifest.json" and mem:  # 清单最后写（_build 如此），这时 mem 已经算好
                        z.writestr(info, json.dumps({**json.loads(zin.read(info)), "memory": mem}, ensure_ascii=False, indent=2))
                    else:  # 分享身份密钥（导出包同样带，DEC-103）
                        z.writestr(info, zin.read(info))
        part.replace(out)
    finally:
        part.unlink(missing_ok=True)


# ---------- 导入 / 重置 ----------

def validate(zpath: Path) -> dict:
    """校验导入包：zip、manifest format/version、条目路径不越界、解开总大小、pam.db 能打开。不合格抛 Unsupported。"""
    try:
        z = zipfile.ZipFile(zpath)
    except (zipfile.BadZipFile, OSError) as e:
        raise Unsupported("不是 zip 文件") from e
    with z:
        names = set(z.namelist())
        if "manifest.json" not in names or "pam.db" not in names:
            raise Unsupported("缺 manifest.json 或 pam.db")
        try:
            m = json.loads(z.read("manifest.json"))
        except ValueError as e:
            raise Unsupported("manifest.json 不是 JSON") from e
        if not isinstance(m, dict) or m.get("format") != FORMAT:
            raise Unsupported("不是 Familiar 导出包")
        if m.get("version") != VERSION:
            raise Unsupported(f"导出包版本 {m.get('version')} 不受支持（这台 Familiar 只认 {VERSION}）")
        total = 0
        for i in z.infolist():
            n = i.filename
            if n.startswith("/") or "\\" in n or ".." in Path(n).parts or not (n in ("manifest.json", "pam.db", "diary.db", AGENT_DB_NAME, PKG_SHARE_KEY) or n.startswith(("workspace/", "raw/"))):
                raise Unsupported(f"导出包里有不认识的条目：{n}")
            total += i.file_size
        if total > UNZIP_MAX:
            raise Unsupported("导出包解开后太大")
        with tempfile.TemporaryDirectory(dir=zpath.parent) as tmp:  # pam.db 得是带 sessions / messages 表的 sqlite（空库会把数据清空）
            db = Path(z.extract("pam.db", tmp))
            try:
                c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
                try:
                    have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    schema = c.execute("PRAGMA user_version").fetchone()[0]
                    mem = _mem_manifest(c) if isinstance(m.get("memory"), dict) else {}  # 包里有清单才算，老包跳过
                    if mem:  # 不自证完整不算「不是 Familiar 包」：只标 partial 交出去，导入照做
                        gap = [t for t, v in (m["memory"].get("tables") or {}).items()
                               if (mem["tables"].get(t) or {}).get("sha256") != v.get("sha256")]
                        if gap or mem["claims_by_status"] != m["memory"].get("claims_by_status"):
                            m["partial"] = {"tables": gap, "claims_by_status": mem["claims_by_status"]}
                finally:
                    c.close()
            except sqlite3.DatabaseError as e:
                raise Unsupported("pam.db 不是数据库") from e
            schema = max(schema, m.get("schema") if isinstance(m.get("schema"), int) else 0)
            if schema > SCHEMA_VERSION:  # 新版本的包：多出来的表和列这台认不得，换进来会悄悄丢掉
                app_v = f"（{m['app']}）" if m.get("app") else ""
                raise Unsupported(f"这个包是更新版本的 Familiar{app_v}导出的，这台 Familiar 还认不全里面的数据。先把这台 Familiar 升级到新版本再恢复，免得丢东西。")
            if not {"sessions", "messages", "kv"} <= have:
                raise Unsupported("pam.db 缺少必要的表")
            contents = m.get("contents") if isinstance(m.get("contents"), dict) else {}
            wants_agent = schema >= 3 or contents.get("agent_sessions") not in (None, "") or isinstance(m.get("agent_schema"), int)
            if wants_agent and AGENT_DB_NAME not in names:
                raise Unsupported(f"导出包缺少 {AGENT_DB_NAME}，不能恢复（否则会丢其他 AI 工具会话）")
            if AGENT_DB_NAME in names:  # 新包带 agent_sessions.db：版本不得超过这个 Core 认的
                adb = Path(z.extract(AGENT_DB_NAME, tmp))
                try:
                    ac = sqlite3.connect(f"file:{adb}?mode=ro", uri=True)
                    try:
                        afound = int(ac.execute("PRAGMA user_version").fetchone()[0])
                        atables = {r[0] for r in ac.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                        if not set(AGENT_TABLE_NAMES) <= atables:
                            raise Unsupported("agent_sessions.db 缺少必要的表")
                        if [tuple(r) for r in ac.execute("PRAGMA quick_check").fetchall()] != [("ok",)]:
                            raise Unsupported("agent_sessions.db 校验失败")
                    finally:
                        ac.close()
                except sqlite3.DatabaseError as e:
                    raise Unsupported("agent_sessions.db 不是数据库") from e
                agent_schema = max(afound, m.get("agent_schema") if isinstance(m.get("agent_schema"), int) else 0)
                if agent_schema > AGENT_SCHEMA_VERSION:
                    app_v = f"（{m['app']}）" if m.get("app") else ""
                    raise Unsupported(f"这个包是更新版本的 Familiar{app_v}导出的，agent_sessions.db 版本这台 Familiar 还认不全。先把这台 Familiar 升级到新版本再恢复，免得丢东西。")
    return m


def _busy(app: "App") -> bool:
    return any(not t.done() for t in app.agent.turns.tasks().values())


def _merge_raw(src: Path, dst: Path) -> None:
    """包里的原始仓文件放回 raw/（同名覆盖）。本机原有的不删：恢复后不再被引用的由遗忘清理收走，换库失败回退时也不丢图。"""
    if not src.is_dir():
        return
    for d, _dirs, files in os.walk(src):
        rel = Path(d).relative_to(src)
        for n in files:
            to = dst / rel / n
            if any(q.is_symlink() for q in (to, *to.parents) if q == dst or dst in q.parents):
                continue
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(Path(d) / n, to)


def _clear_dir(root: Path, keep: set[str]) -> None:
    if not root.exists():
        return
    for p in root.iterdir():
        if p.name in keep:
            continue
        oscompat.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink(missing_ok=True)


def _restore_diary(app: "App", src: Path | None) -> None:
    store = getattr(getattr(app, "diary", None), "store", None)
    if store is None:
        return
    with store._lock:
        if src is None:
            for (t,) in store._conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
                store._conn.execute(f'DELETE FROM "{t}"')
            store._conn.commit()
        else:
            s = sqlite3.connect(str(src))
            try:
                s.backup(store._conn)
            finally:
                s.close()


def _rebuild_ws(app: "App", msg: str) -> None:
    """工作区补模板、重建版本库并记一版。全是文件和 git 子进程，不碰 EventBus：RPC 里放到线程跑，别卡住事件循环（重置时 git init + 提交约 0.2 s，负载高时几秒，期间所有连接收不到帧）。"""
    app.ws.init()
    app.ws.commit(msg).result()


def _reinit(app: "App") -> None:
    """换 epoch（客户端全量重拉）；清掉 search_index_v1 后 App.init 重建搜索索引、补主会话和内置任务。App.init 会发事件，留在事件循环线程。"""
    app.db.kv_del("search_index_v1")
    app.db.kv_del("identity_hash")
    app.db.kv_set("core.epoch", new_id("ep"))
    app.init()
    tasks = getattr(app, "tasks", None)
    if tasks is not None and callable(getattr(tasks, "_migrate_automation_v1", None)):
        tasks._migrate_automation_v1()


def _archive_unzipped_size(zpath: Path) -> int:
    with zipfile.ZipFile(zpath) as z:
        return sum(i.file_size for i in z.infolist())


def _finish(app: "App", msg: str) -> None:
    """导入 / 重置之后（同步版，CLI 等没有事件循环压力的地方用）。"""
    _rebuild_ws(app, msg)
    _reinit(app)


def _union_blocked(mine: str | None, theirs: str | None) -> str | None:
    """「不再记的话题」（forget.blocked_topics）两份取并集。"""
    from ..mem.forget_block import union_topics

    out: dict[str, list] = {"terms": [], "exclude": []}
    topics: list[dict] = []
    for raw in (mine, theirs):
        try:
            d = json.loads(raw or "{}") or {}
        except ValueError:
            d = {}
        for k in out:
            out[k] = list(dict.fromkeys(out[k] + [str(x) for x in (d.get(k) or []) if x]))
        topics += [t for t in d.get("topics") or [] if isinstance(t, dict) and t.get("label")]
    return json.dumps({**out, "topics": union_topics(topics)}, ensure_ascii=False) if out["terms"] else None


def _log_off(c: sqlite3.Connection, off: bool) -> None:
    """混合模式本机记会话变更的触发器（hybrid/sessions.py SessionLog）：换数据、重置不是会话里的写入，不记进待上送日志、不推给配对的 Core。"""
    set_applying(c, off)


def _copy_table(c: sqlite3.Connection, t: str, verb: str = "INSERT", *, src: str = "imp") -> None:
    cols = [r[1] for r in c.execute(f'PRAGMA main.table_info("{t}")')]
    have = {r[1] for r in c.execute(f'PRAGMA {src}.table_info("{t}")')}
    cs = ",".join(f'"{x}"' for x in cols if x in have)
    if cs:
        c.execute(f'{verb} INTO main."{t}"({cs}) SELECT {cs} FROM {src}."{t}"')


def _apply_agent_archive(app: "App", agent_src: Path | None) -> None:
    """换库时把 agent_sessions.db 的表整体换成包里那份（包没有外库文件时清空，兼容旧包）。"""
    adb = getattr(app, "agent_db", None)
    if adb is None:
        return
    with adb.exclusive() as ac:
        if agent_src is not None:
            ac.execute("ATTACH DATABASE ? AS imp_agent", (str(agent_src),))
        try:
            with adb.write():
                for t in AGENT_TABLE_NAMES:
                    ac.execute(f'DELETE FROM main."{t}"')
                if agent_src is not None:
                    theirs = {r[0] for r in ac.execute("SELECT name FROM imp_agent.sqlite_master WHERE type='table'")}
                    for t in AGENT_TABLE_NAMES:
                        if t in theirs:
                            _copy_table(ac, t, src="imp_agent")
        finally:
            if agent_src is not None:
                ac.execute("DETACH DATABASE imp_agent")


def _snapshot_agent_state(adb: Any, dst: Path) -> None:
    """把当前 agent_sessions.db 备份到 dst，供换库过程中 pam 提交失败时回滚（成对一致）。"""
    s = sqlite3.connect(str(dst))
    try:
        with adb.exclusive() as ac:
            ac.backup(s)
    finally:
        s.close()


def _restore_agent_state(adb: Any, src: Path) -> None:
    """把 agent_sessions.db 恢复到换库前的快照（用 SQLite backup 写回现有连接，保留打开着的句柄）。"""
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        with adb.exclusive() as ac:
            s.backup(ac)
            try:
                ac.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.OperationalError:
                pass
    finally:
        s.close()


SHARE_MODES = ("move", "leave", "exact")


def _refuse_bypass(app: "App", finish: bool) -> None:
    """换库流程里已经有关闭准入 / 冻结 / 记录的操作属主：纯变换函数不能再自己决定「换完初始化、写回遗忘记录」，
    否则就是旁路（重开一个新代、绕过 committed）。命令行 / 内部调用（没有操作在跑）照旧可用。"""
    if finish and data_operations.of(app).changing():
        raise RuntimeError("换库流程里只能由数据操作属主调用（finish=False）")


def apply_archive(app: "App", zpath: Path, finish: bool = True, shares: str = "leave") -> dict:
    """用导入包替换本机数据（调用方已校验、已备份）。保留 KEEP_TABLES、KEEP_KV、本机登录态、工作区的 connectors/skills；
    隐私名单（PRIVACY_*，含禁用表 forget_block）和包里的取并集。shares：这台没有分享时包里的分享 move 搬过来 / leave 不搬（记进 LEFT_KV）；
    这台已有分享时一律留这台的。exact 是回退用：分享照包里的原样换回。回 {"shares": {...}}。
    纯数据变换：恢复 / 导入的正式入口是数据操作属主（data_operations），换完由属主重建工作区、初始化、按禁用表重删；
    finish=True 只留给命令行和内部调用（没有操作属主时自己收尾，同 RPC 的 swap 一样补一遍 forget_block.reapply），换库流程里传 True 会被拒。"""
    from ..mem import forget_block

    if shares not in SHARE_MODES:
        raise ValueError(f"shares 只能是 {SHARE_MODES}")
    _refuse_bypass(app, finish)
    out: dict = {}
    with tempfile.TemporaryDirectory(dir=_tmp_root(app)) as tmp:
        with zipfile.ZipFile(zpath) as z:
            z.extractall(tmp)
        src = Path(tmp) / "pam.db"
        agent_src = Path(tmp) / AGENT_DB_NAME
        if not agent_src.is_file():
            manifest: dict = {}
            mp = Path(tmp) / "manifest.json"
            if mp.is_file():
                try:
                    loaded = json.loads(mp.read_text(encoding="utf-8"))
                    manifest = loaded if isinstance(loaded, dict) else {}
                except (OSError, ValueError):
                    manifest = {}
            contents = manifest.get("contents") if isinstance(manifest.get("contents"), dict) else {}
            wants_agent = (isinstance(manifest.get("schema"), int) and manifest["schema"] >= SCHEMA_VERSION) \
                or contents.get("agent_sessions") not in (None, "") or isinstance(manifest.get("agent_schema"), int)
            # 旧包（没有 agent_sessions.db）：pam.db 里还带着 agent.* 观察 / agent_ingest_files，先在临时副本上做无损分库
            uv = 0
            has_agent = False
            try:
                pc = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
                try:
                    uv = int(pc.execute("PRAGMA user_version").fetchone()[0])
                    tabs = {r[0] for r in pc.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    has_agent = "agent_ingest_files" in tabs or (
                        "observations" in tabs and "source" in {r[1] for r in pc.execute("PRAGMA table_info(observations)")}
                        and bool(pc.execute("SELECT 1 FROM observations WHERE source GLOB 'agent.*' LIMIT 1").fetchone()))
                finally:
                    pc.close()
            except sqlite3.DatabaseError:
                uv, has_agent = 0, False
            if wants_agent or uv >= SCHEMA_VERSION:
                # v3 包必须带外库；缺了就是坏包 / 截断包，fail closed，不拿空表把本机 agent 数据全清掉
                raise Unsupported(f"导出包缺少 {AGENT_DB_NAME}，不能恢复（否则会丢其他 AI 工具会话）")
            if has_agent or uv < SCHEMA_VERSION:
                leg = Path(tmp) / "_legacy_split"
                leg.mkdir()
                shutil.copy2(src, leg / "pam.db")
                from ..store import agent_sessions

                agent_sessions.migrate(leg)
                src = leg / "pam.db"
                if (leg / AGENT_DB_NAME).is_file():
                    agent_src = leg / AGENT_DB_NAME
        db = app.db
        adb = getattr(app, "agent_db", None)
        snap_path: Path | None = None
        agent_committed = False
        if adb is not None:
            fd, snap_name = tempfile.mkstemp(prefix="agent-snap-", suffix=".db", dir=_tmp_root(app))
            os.close(fd)
            snap_path = Path(snap_name)
            _snapshot_agent_state(adb, snap_path)
        try:
            with db.exclusive() as c:
                c.execute("ATTACH DATABASE ? AS imp", (str(src),))
                try:
                    mine = [t for t in _user_tables(c) if t not in LOGIN_TABLES]  # 本机的登录态留着（包里本来也没有）
                    theirs = {r[0] for r in c.execute("SELECT name FROM imp.sqlite_master WHERE type='table'")}
                    local_shares = c.execute("SELECT count(*) FROM main.share_shares").fetchone()[0] if "share_shares" in mine else 0
                    pkg_shares = c.execute("SELECT count(*) FROM imp.share_shares").fetchone()[0] if "share_shares" in theirs else 0
                    if shares == "exact" or (shares == "move" and not local_shares):
                        take_shares = True
                        out["shares"] = {"moved": pkg_shares} if shares == "move" else {}
                    else:
                        take_shares = False
                        if local_shares and pkg_shares:
                            out["shares"] = {"kept_local": local_shares, "skipped": pkg_shares}
                        elif pkg_shares:
                            left = [dict(zip(("share_id", "label", "code_hint", "created_at"), r)) for r in c.execute(
                                "SELECT share_id, label, code_hint, created_at FROM imp.share_shares WHERE revoked_at IS NULL ORDER BY created_at")]
                            out["shares"] = {"left": len(left)}
                            out["left"] = left
                    blocked = c.execute("SELECT value FROM main.kv WHERE key=?", PRIVACY_KV).fetchone()
                    with db.write():
                        _log_off(c, True)
                        for t in mine:
                            if t in PRIVACY_TABLES:  # 取并集：本机的不删，包里的补进来
                                if t in theirs:
                                    _copy_table(c, t, "INSERT OR IGNORE")
                                continue
                            if t in SHARE_TABLES and not take_shares:
                                continue
                            c.execute(f'DELETE FROM main."{t}"')
                            if t in theirs:
                                _copy_table(c, t)
                        c.execute("DELETE FROM main.events")
                        keep = [p + "%" for p in KEEP_KV]
                        c.execute("DELETE FROM main.kv WHERE NOT (" + " OR ".join("key LIKE ?" for _ in keep) + ")", keep)
                        if "kv" in theirs:
                            rows = [r for r in c.execute("SELECT key, value FROM imp.kv").fetchall() if not _kv_kept(r[0]) and not r[0].startswith(DROP_KV)]
                            c.executemany("INSERT OR REPLACE INTO main.kv(key,value) VALUES(?,?)", rows)
                        theirs_blocked = c.execute("SELECT value FROM main.kv WHERE key=?", PRIVACY_KV).fetchone()
                        v = _union_blocked(blocked[0] if blocked else None, theirs_blocked[0] if theirs_blocked else None)
                        c.execute("DELETE FROM main.kv WHERE key=?", PRIVACY_KV)
                        if v:
                            c.execute("INSERT INTO main.kv(key,value) VALUES(?,?)", (PRIVACY_KV[0], v))
                        if not take_shares and out.get("left"):
                            c.execute("INSERT OR REPLACE INTO main.kv(key,value) VALUES(?,?)", (LEFT_KV, json.dumps(out["left"], ensure_ascii=False)))
                        elif take_shares:
                            c.execute("DELETE FROM main.kv WHERE key=?", (LEFT_KV,))
                        _log_off(c, False)
                        # 外库换表也在 pam 事务提交前完成：agent 写失败会让 pam 事务回滚；若随后 pam COMMIT 失败，
                        # 下面用快照把 agent 库恢复回换库前，两个库最终成对一致。
                        if adb is not None:
                            _apply_agent_archive(app, agent_src if agent_src.is_file() else None)
                            agent_committed = True
                finally:
                    c.execute("DETACH DATABASE imp")
        except BaseException:
            if agent_committed and adb is not None and snap_path is not None:
                with best_effort("换库失败恢复 agent_sessions.db 前快照失败不掩盖原始换库异常", log):
                    _restore_agent_state(adb, snap_path)
            raise
        finally:
            if snap_path is not None:
                snap_path.unlink(missing_ok=True)
        db.reopen_readers()  # 读连接重开：换库之后读到的一定是新库
        out.pop("left", None)
        if take_shares and (k := Path(tmp) / PKG_SHARE_KEY).is_file() and pkg_shares:
            _install_share_key(app, k)
        diary = Path(tmp) / "diary.db"
        _restore_diary(app, diary if diary.exists() else None)
        _clear_dir(app.ws.root, SKIP_WS)
        wsrc = Path(tmp) / "workspace"
        if wsrc.is_dir():
            for p in wsrc.iterdir():
                if p.name in SKIP_WS:
                    continue
                dst = app.ws.root / p.name
                shutil.copytree(p, dst) if p.is_dir() else shutil.copy2(p, dst)
        _merge_raw(Path(tmp) / "raw", app.cfg.data_dir / "raw")
    _clear_dir(app.cfg.data_dir / "cache", set())
    if finish:
        _finish(app, "data: import")
        forget_block.reapply(app)  # 包里还带着的忘掉的内容按禁用表删一遍（备份包本身不重写）
    return out


def _install_share_key(app: "App", src: Path) -> None:
    """搬过来的分享身份密钥装成这台的分享方身份（这台此前没有分享，原来的分享方身份没发出去过口令）；已经连着中继的断开，下一轮用新身份连。"""
    dst = app.cfg.data_dir / SHARE_KEY
    dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = dst.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as w:
        w.write(src.read_bytes())
    tmp.replace(dst)
    svc = getattr(app, "compute_share", None)
    if svc is not None:
        svc.relink()


def _same_host(app: "App", zpath: Path) -> bool:
    """包里的分享身份就是这台现在的分享方身份（这台自己的备份）：不用问搬不搬，照常恢复。"""
    mine = host_key_file(app.cfg.data_dir)
    if not mine.is_file():
        return False
    try:
        with zipfile.ZipFile(zpath) as z:
            return PKG_SHARE_KEY in z.namelist() and host_id_of(z.read(PKG_SHARE_KEY)) == host_id_of(mine.read_bytes())
    except (OSError, ValueError, zipfile.BadZipFile):
        return False


def wipe(app: "App", finish: bool = True, trash: Path | None = None, keep_sources: bool = False) -> None:
    """重置：删用户数据（聊天、记忆、文件、目标、点子、任务、日记、导出包、原始摄取仓与截图照片副本、答应过的事、云浏览器登录态、
    工作流运行目录、混合模式副本、其他 AI 工具的 hook、运行日志、App 自学知识、报告），保留 KEEP_*、本机设置（SETTING_KV）、
    隐私名单（PRIVACY_*，含禁用表 forget_block）、共享算力的分享和工作区的 connectors 与装上的 skills（学到的技能删掉：原则 28，从用户内容学来的）；
    工作区版本库重建（旧版本里的内容也删掉）。trash：USER_DIRS / USER_FILES 和学到的技能先挪到这里（做完由调用方删，失败时挪回）；不给就直接删。
    keep_sources：已连着的来源只读以后的，SOURCE_TABLES / SOURCE_KV 的读取进度留着（导入批次登记照删，原始仓已删）。
    「不再记的话题」和忘掉的人（禁用表 forget_block，隐私表）保留（R3-07）：它整张留在库里，不用另读写；
    finish=True 只留给命令行和内部调用，换库流程里由数据操作属主收尾（finish=False），传 True 会被拒——正式入口只有操作属主这一个。"""
    _refuse_bypass(app, finish)
    db = app.db
    with db.write() as c:
        _log_off(c, True)
        for t in _user_tables(c):
            if t in PRIVACY_TABLES or t in SHARE_TABLES or (keep_sources and t in SOURCE_TABLES):
                continue
            c.execute(f'DELETE FROM "{t}"')
        if keep_sources:
            app.ingest.reset_imports(c=c)  # 只做 pam 那一半；agent 侧等 pam 事务提交后再清（reset_imports_agent）
        _scrub_host_text(c)
        app.bus.drop_all(c=c)
        keep = [p + "%" for p in KEEP_KV + SETTING_KV + (SOURCE_KV if keep_sources else ())] + list(PRIVACY_KV)
        c.execute("DELETE FROM kv WHERE NOT (" + " OR ".join("key LIKE ?" for _ in keep) + ")", keep)
        _log_off(c, False)
    adb = getattr(app, "agent_db", None)
    if adb is not None:
        t_obs, t_bodies, t_files, t_sources = AGENT_TABLE_NAMES
        with adb.write() as ac:
            ac.execute(f"DELETE FROM {t_obs}")
            ac.execute(f"DELETE FROM {t_bodies}")
            if keep_sources:
                from ..agent_ingest.scanner import scrub_ingest_state
                scrub_ingest_state(ac)
                ac.execute(f"UPDATE {t_sources} SET items_count=0, error=NULL")
            else:
                ac.execute(f"DELETE FROM {t_files}")
                ac.execute(f"DELETE FROM {t_sources}")
        # 数据版本自增放到释放 agent 写锁之后（锁序统一 pam.db -> agent_sessions.db，避免 ABBA 死锁）。
        try:
            from ..agent_ingest.scanner import bump_data_revision
            bump_data_revision(app.db)
        except (ImportError, AttributeError, TypeError, ValueError, RuntimeError, sqlite3.DatabaseError, OSError):
            log.debug("重置后更新数据版本失败", exc_info=True)
        with best_effort("重置数据时清理 agent_sessions.db 升级副本失败不挡整库重置", log):
            adb.drop_upgrade_copies()
        adb.scrub(vacuum=True)
    app.db.drop_upgrade_copies()
    app.db.scrub(vacuum=True)  # 重置：整库重写、WAL 截断，删掉的聊天原文不留在空闲页 / WAL / 全文索引段里
    app.agent_salvaged = None  # 内存里的旧抢救结果跟着清掉（备份页不再显示重置前的抢救记录）
    app.sentinel.drop_orphans()
    _restore_diary(app, None)
    _clear_dir(app.ws.root, SKIP_WS - {".git"})
    oscompat.rmtree(app.ws.git_dir, ignore_errors=True)  # 版本库在工作区旁边（workspace.py）：旧版本里的内容一起删
    _drop_learned_skills(app, trash)
    for name in ("exports", "cache", "upload-sessions", "work"):  # work/out/：后台命令的输出文件（procs.OutFile），可能含用户内容，重置一并清
        _clear_dir(app.cfg.data_dir / name, set())
    _stash_user_files(app, trash)
    _clear_logs(app)
    if finish:
        _finish(app, "data: reset")


def _scrub_host_text(c: sqlite3.Connection) -> None:
    """重置时本机设置表（HOST_TABLES）整张保留，但里面带着聊天原文的列要清：上送日志整行删（会话都没了，推上去只会把重置前的内容写回云端），
    其余（远程调用结果、待发帧、审批快照）只清文本列、留 id / epoch / 状态（幂等去重和写权靠它们，删了会重做付款之类的调用）。清成什么值看登记表的 blank_vals，没写的列是空值。"""
    have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for name, t in _tb.all_tables().items():
        if not t.host or not t.text_cols or name not in have:
            continue
        if name == "session_log":
            from ..hybrid.sessions import drop_log

            drop_log(c)
            continue
        cols = {r[1] for r in c.execute(f'PRAGMA table_info("{name}")')}
        fill = dict(t.blank_vals)
        sets = {k: fill.get(k) for k in t.text_cols if k in cols}
        if sets:
            c.execute(f'UPDATE "{name}" SET ' + ",".join(f'"{k}"=?' for k in sets), list(sets.values()))


def _drop_learned_skills(app: "App", trash: Path | None) -> None:
    skills = getattr(app, "skills", None)
    if skills is None or not skills.root.is_dir():
        return
    for s in skills.list(include_retired=True):
        if not s["learned"]:
            continue
        src = skills.root / s["dir"]
        if trash is not None:
            (trash / LEARNED_TRASH).mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(trash / LEARNED_TRASH / s["dir"]))
        else:
            oscompat.rmtree(src, ignore_errors=True)


def _stash_user_files(app: "App", trash: Path | None) -> None:
    root = app.cfg.data_dir
    if trash is not None:
        trash.mkdir(parents=True, exist_ok=True)
    for name in USER_DIRS + USER_FILES:
        p = root / name
        if not (p.exists() or p.is_symlink()):
            continue
        if trash is not None:
            shutil.move(str(p), str(trash / name))
        elif p.is_dir() and not p.is_symlink():
            oscompat.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)


def _unstash_user_files(app: "App", trash: Path) -> None:
    """重置没做完：挪进 trash 的放回原处（期间新长出来的同名目录先删）。"""
    if not trash.is_dir():
        return
    root = app.cfg.data_dir
    learned = trash / LEARNED_TRASH
    if learned.is_dir():
        sk = app.ws.root / "skills"
        sk.mkdir(parents=True, exist_ok=True)
        for p in list(learned.iterdir()):
            if not (sk / p.name).exists():
                shutil.move(str(p), str(sk / p.name))
        oscompat.rmtree(learned, ignore_errors=True)
    for p in list(trash.iterdir()):
        dst = root / p.name
        if dst.is_dir() and not dst.is_symlink():
            oscompat.rmtree(dst, ignore_errors=True)
        elif dst.exists() or dst.is_symlink():
            dst.unlink(missing_ok=True)
        shutil.move(str(p), str(dst))
    oscompat.rmtree(trash, ignore_errors=True)


def _clear_logs(app: "App") -> None:
    """logs/：Core 自己的 core.log 正开着写，删了句柄还指着旧 inode；文件就地截成空，子目录删掉。"""
    d = app.cfg.data_dir / "logs"
    if not d.is_dir():
        return
    for p in d.iterdir():
        try:
            if p.is_dir() and not p.is_symlink():
                oscompat.rmtree(p, ignore_errors=True)
            elif p.is_file() and not p.is_symlink():
                with open(p, "r+b") as f:
                    f.truncate(0)
            else:
                p.unlink(missing_ok=True)
        except OSError:
            log.warning("重置：清不掉日志 %s", p.name)


# ---------- 恢复后：定时任务和目标一律先停，用户逐个开启（T-091；用户决定 D-PRO-34，取代 D30「用户建的照跑」） ----------

def settle_restored(app: "App") -> dict:
    """恢复刚换完库：包里所有在跑的定时任务、提醒和目标推进一律先暂停（用户建的、Familiar 自建的、接过来的、系统预设的都一样），由用户在任务页 / 目标页逐个开启；
    包里还在等的审批卡作废（等它的那一轮早就不在了），在途的手机任务收掉。
    返回 {auto: [], paused: [{kind, id, title}], approvals_voided: n}（auto 恒为空，键留着给完成页），并记进 kv 给完成页。"""
    paused = []
    for t in app.db.all("SELECT job_id, title FROM tasks WHERE kind='agent' AND enabled=1"):
        app.tasks.set_state(t["job_id"], enabled=0, paused_reason="restored")
        paused.append({"kind": "task", "id": t["job_id"], "title": t["title"]})
    from ..tasking.loops import SYSTEM

    for g in app.db.all("SELECT goal_id, title, source FROM goals WHERE loop IN ('active','stalled','failing')"):
        app.loops.pause(g["goal_id"], "restored")
        paused.append({"kind": "goal", "id": g["goal_id"], "title": g["title"], **({"preset": True} if g["source"] == SYSTEM else {})})
    phone_tasks.interrupt_restored(app.db, "从备份恢复")  # 包里在途的手机任务：手机上那件早不是这次的了，凭证也没进包（原则 27）
    voided = app.db.all("SELECT approval_id FROM approvals WHERE status='pending'")
    for r in voided:
        try:
            app.sentinel.decide(r["approval_id"], "timed_out")
        except Exception:  # 一张收不掉不挡恢复
            log.exception("恢复后作废审批卡 %s", r["approval_id"])
    out = {"auto": [], "paused": paused, "approvals_voided": len(voided)}
    app.db.kv_set(RESTORED_KV, json.dumps({**out, "at": int(now() * 1000)}, ensure_ascii=False))
    return out


# ---------- 换库后失败 / 被杀 / 旧残留：只按持久记录里的结论处理（T-089） ----------

def _roll_back(app: "App", op: str, backup_id: str) -> None:
    """用开始时的自动备份换回去（同步；调用方之后 _reinit）。重置挪走的原始仓等目录放回原处。"""
    p = _dir(app, "backups") / f"{backup_id}.zip"
    if not p.is_file():
        raise FileNotFoundError(f"备份 {backup_id} 不在了")
    apply_archive(app, p, finish=False, shares="exact")
    app.sentinel.drop_orphans()
    if op == "reset":
        _unstash_user_files(app, app.cfg.data_dir / TRASH)
    _rebuild_ws(app, f"data: {op} rolled back")


def _rollback_note(app: "App", op: str, backup_id: str, why: str) -> str:
    """记下这次自动回退，在主聊天说一句，返回同一句话（RPC 失败时也给端上）。"""
    meta = {}
    try:
        meta = json.loads((_dir(app, "backups") / f"{backup_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    lang = i18n.effective(app)
    when = time.strftime("%m-%d %H:%M", time.localtime(meta["created_at"] / 1000)) if meta.get("created_at") else ""
    if lang == "en":
        reason = {"请求被取消": "was cancelled", "超时": "timed out", "Familiar 中途停了": "was interrupted"}.get(why, "didn't finish")
        stamp = f" from {when}" if when else ""
        text = (f"The {op} {reason}. Your data was restored from the automatic backup{stamp}. "
                "You can find it in Settings › Backup & reset › Automatic backups.")
    else:
        name = data_operations.OP_NAME[op]
        stamp = f" {when} 的" if when else ""
        text = (f"{name}没有做完（{why}），数据已回到{name}之前的状态。"
                f"你可以在「设置 › 备份与重置 › 自动备份」查看{stamp}备份。")
    app.db.kv_set(ROLLBACK_KV, json.dumps({"op": op, "backup_id": backup_id, "at": int(now() * 1000), "why": why}, ensure_ascii=False))
    try:
        app.session_store.post_agent_message(app.session_store.main_session_id(), text, meta={"source": "data_controls"})
    except Exception:  # 说不出来也已经回退了
        log.exception("自动回退后发主聊天说明失败")
    return text


class _Recovery:
    """启动恢复里「怎么回退 / 怎么前向收尾」的那一半（data_operations.recover 只管阶段与结论）。
    只做记录里写明的事：prepared/applying 回退到前态；committed 只补收尾，绝不回退。"""

    def __init__(self, app: "App"):
        self.app = app

    def roll_back(self, kind: str, backup_id: str, stage: Path | None) -> None:
        _roll_back(self.app, kind, backup_id)
        self._bump_epoch()

    def forward(self, rec: dict) -> None:
        app, params = self.app, rec.get("params") or {}
        if rec.get("op") == "reset":
            expire_backups(app, bool(params.get("delete_backups")))  # 用户的选择属于持久化收尾，不能在恢复时丢掉
            oscompat.rmtree(app.cfg.data_dir / TRASH, ignore_errors=True)
        stage = rec.get("stage")
        if stage:
            oscompat.rmtree(Path(stage), ignore_errors=True)
        self._bump_epoch()

    def clean_partials(self) -> None:
        if data_operations.read_state(self.app)[0] == "none":  # 有记录时 TRASH 可能正是回退材料，不能清
            oscompat.rmtree(self.app.cfg.data_dir / TRASH, ignore_errors=True)  # 重置做完、删 TRASH 前被杀：内容本来就该删
        clean_partials(self.app)

    def prune(self) -> None:
        prune_backups(self.app)

    def _bump_epoch(self) -> None:
        app = self.app
        app.db.kv_del("search_index_v1")
        app.db.kv_del("identity_hash")
        app.db.kv_set("core.epoch", new_id("ep"))


def recover_interrupted(app: "App") -> tuple[str, str] | None:
    """Core 启动、App.init 之前（只有拿到数据目录锁的 Core 调，App.open(recover=True)）：
    按 data_operations 里的持久记录收尾——prepared/applying 回到前态，committed 只前向收尾。
    旧版本留下的没有格式版本的标记不自动回退（证明不了方向），呈待决并继续挡着相关写入口。
    回 (op, backup_id) 表示这次真的回退了，调用方 init 完（主会话已在）再 _rollback_note；否则 None。"""
    return data_operations.recover(app, backend=_Recovery(app))


def agent_name(app: "App") -> str:
    """重置确认要输入的名字：IDENTITY.md 的名字，没设时用默认助理名。"""
    return (app.persona.public_identity().get("name") or "").strip() or DEFAULT_NAME


# ---------- 报告问题 ----------

class _Ring(logging.Handler):
    """最近的 Core 日志（内存里，最多 2000 行）：报告问题勾了「添加记录和诊断信息」时写进报告，写之前遮盖已知密钥值。"""

    def __init__(self, n: int = 2000):
        super().__init__(logging.INFO)
        self.lines: deque[str] = deque(maxlen=n)
        self.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append(self.format(record))
        except Exception:  # noqa: BLE001
            pass


RING = _Ring()


def install_log_ring() -> None:
    lg = logging.getLogger("pam")
    if RING not in lg.handlers:
        lg.addHandler(RING)


REPORT_MAX_BYTES = 20 * 1024 * 1024  # report.zip 硬顶 20 MB：服务端预签名网关按同一个数拦截，两边一致
UPLOAD_TIMEOUT_S = 20.0  # 换预签名 + PUT 都用这个时长：上传不通只回状态，本地留档早就好了
UPLOAD_KEY = "PAM_REPORT_UPLOAD_URL"  # 阿里云 FC 预签名入口（配置表登记；开源档留空 = 只留本地）
_REPORT_ID = re.compile(r"^rep_[0-9a-f]{12}$")
_ZIP_ENTRY_SLACK = 256  # 每个 zip 条目（本地头 + 目录项 + 压缩误差）留的余量


def report_upload_url(app: "App") -> str:
    """报告上传入口：只经 familiar_env 读（地址与口令的唯一来源），客户端与 Core 里没有任何静态 AK/SK。
    没配 = 空串：开源 / 自托管档报告只留在本地，端上不露假开关。"""
    from ..conf import familiar_env

    return familiar_env.get(UPLOAD_KEY, app.cfg.data_dir).strip()


def _mask_bytes(app: "App", raw: bytes) -> bytes:
    """整份过 app.redactor.mask_text。文本按字面遮；截图这类二进制用 surrogateescape 往返，没命中密钥时字节一模一样。"""
    return app.redactor.mask_text(raw.decode("utf-8", "surrogateescape"), app.cfg.language).encode("utf-8", "surrogateescape")


def _report_zip(app: "App", d: Path, rep: dict) -> dict:
    """把 <data_dir>/reports/<rid>/ 的留档打成脱敏 report.zip，放回同一目录（本地留档与上传用同一份字节，重试直接重打）。
    包内每一份内容、附件名、report.json 里的描述都过 mask_text；总大小 ≤ REPORT_MAX_BYTES，装不下的附件从小往大挑，
    挑剩的记进 report.json 的 attachments_dropped（团队知道有没看到的截图）。返回 {size_bytes, sha256, dropped}。"""
    head: dict[str, bytes] = {"report.json": json.dumps(rep, ensure_ascii=False, indent=2).encode("utf-8")}
    if (d / "logs.txt").is_file():
        head["logs.txt"] = (d / "logs.txt").read_bytes()
    entries = [(name, _mask_bytes(app, raw)) for name, raw in head.items()]
    used = sum(len(raw) + _ZIP_ENTRY_SLACK for _, raw in entries)
    kept: list[dict] = []
    dropped: list[str] = []
    for a in sorted(rep.get("attachments") or [], key=lambda x: int(x.get("size") or 0)):
        src = d / str(a.get("file") or "")
        if not src.is_file():
            continue
        entry = f"attachments/{app.redactor.mask_text(src.name, app.cfg.language)}"
        raw = _mask_bytes(app, src.read_bytes())
        if used + len(raw) + _ZIP_ENTRY_SLACK > REPORT_MAX_BYTES:
            dropped.append(str(a.get("name") or ""))
            continue
        entries.append((entry, raw))
        used += len(raw) + _ZIP_ENTRY_SLACK
        kept.append({**a, "file": entry})  # 附件的 file 跟着改名走：report.json 里写的路径和包里的条目一致
    body = {**rep, "attachments": kept, "redacted": True}
    if dropped:
        body["attachments_dropped"] = dropped
    entries[0] = ("report.json", _mask_bytes(app, json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8")))
    out = d / "report.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, raw in entries:
            z.writestr(name, raw)
    data = out.read_bytes()
    return {"size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "dropped": dropped}


class ReportUploadError(Exception):
    """上传没成（网关不认、网络不通、OSS 拒收）：本地留档不受影响，端上可一键重试（reports.upload）。"""


def ship_report(app: "App", meta: dict, zpath: Path) -> dict:
    """POST 元信息换 60 s 预签名 URL，再流式 PUT 上传 zip（Content-Type: application/zip）。全程不读 os.environ、不带 AK/SK。
    返回 {object_key, size_bytes}；失败抛 ReportUploadError（消息里不留密钥）。"""
    import httpx

    timeout = httpx.Timeout(UPLOAD_TIMEOUT_S, connect=min(5.0, UPLOAD_TIMEOUT_S))
    with httpx.Client(timeout=timeout, trust_env=False) as c:  # trust_env=False：本机代理配置不参与（和其它出站请求一致）
        try:
            r = c.post(report_upload_url(app).rstrip("/") + "/presign", json=meta)
            r.raise_for_status()
            got = r.json()
        except httpx.HTTPStatusError as e:  # 只带状态码：预签名 URL / 请求原文里有签名，不进日志
            raise ReportUploadError(f"换取上传地址失败：HTTP {e.response.status_code}") from e
        except (httpx.RequestError, ValueError) as e:
            raise ReportUploadError(f"换取上传地址失败：{type(e).__name__}") from e
        url = str((got or {}).get("upload_url") or "")
        if not url:
            raise ReportUploadError("换取上传地址失败：网关没有给出预签名 URL")
        with zpath.open("rb") as f:
            try:
                put = c.put(url, content=f, headers={"Content-Type": "application/zip"})
                put.raise_for_status()
            except httpx.HTTPStatusError as e:
                raise ReportUploadError(f"上传失败：HTTP {e.response.status_code}") from e
            except httpx.RequestError as e:
                raise ReportUploadError(f"上传失败：{type(e).__name__}") from e
    return {"object_key": str(got.get("object_key") or ""), "size_bytes": meta["size_bytes"]}


def _upload(app: "App", d: Path, rep: dict, *, want: bool = True) -> dict:
    """先打脱敏 report.zip（本地留档就是这一份，用户想自己发也能直接发），再按需送出去。
    upload_status 只有三值（与 W07 / A05 约定的闭集一致）：没配入口和端上不勾都回 skipped，用 upload_configured 分清是哪种。
    失败只把状态写回去，绝不抛给调用方——留档已经落好，报告不能因为上传不通就没了。结论回写 report.json 的 upload 块。"""
    packed = _report_zip(app, d, rep)
    url = report_upload_url(app)
    if not want or not url:
        return {"upload_configured": bool(url), "upload_status": "skipped", "error": None}
    meta = {"report_id": rep["report_id"], "app_version": _app_version(), "platform": str((rep.get("client") or {}).get("platform") or "core"),
            "size_bytes": packed["size_bytes"], "sha256": packed["sha256"]}
    try:
        got = ship_report(app, meta, d / "report.zip")
    except ReportUploadError as e:
        msg = app.redactor.mask_text(str(e), app.cfg.language)
        log.warning("问题报告 %s 上传失败：%s", rep["report_id"], msg)
        out = {"upload_configured": True, "upload_status": "failed", "error": msg}
    else:
        out = {"upload_configured": True, "upload_status": "uploaded", "error": None, "object_key": got["object_key"]}
    rep["upload"] = {**out, "at": int(now() * 1000), "size_bytes": packed["size_bytes"]}
    (d / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def create_report(app: "App", p: dict) -> dict:
    desc = str(p.get("description") or "").strip()
    if not desc:
        raise ValueError("缺少参数：description")
    if len(desc) > 5000:
        raise ValueError("描述太长，最多 5000 字")
    ids = p.get("file_ids") or []
    if not isinstance(ids, list):
        raise ValueError("file_ids 必须是数组")
    atts = app.uploads.resolve([str(x) for x in ids])  # 最多 10 个，查不到 KeyError → not_found
    rid = new_id("rep")
    d = _dir(app, "reports") / rid
    d.mkdir()
    files = []
    for a in atts:
        try:
            src = app.ws.path(a["path"])
        except ValueError:
            continue
        if src.is_file():
            (d / "attachments").mkdir(exist_ok=True)
            name = f"{a['file_id']}-{Path(a['name']).name}"
            shutil.copy2(src, d / "attachments" / name)
            files.append({"name": a["name"], "mime": a["mime"], "size": a["size"], "file": f"attachments/{name}"})
    logs = bool(p.get("include_logs"))
    if logs:
        text = "\n".join(RING.lines)
        (d / "logs.txt").write_text(app.redactor.mask_text(text, app.cfg.language) if text else "", encoding="utf-8")
    client = p.get("client") if isinstance(p.get("client"), dict) else {}
    client = {k: str(v)[:200] for k, v in client.items() if k in ("platform", "app_version", "build", "os", "device", "locale")}
    created = int(now() * 1000)
    rep = {"report_id": rid, "created_at": created, "description": desc, "attachments": files, "include_logs": logs,
           "client": client, "core": {"version": _app_version(), "epoch": app.epoch}}
    (d / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    up = _upload(app, d, rep, want=p.get("upload") is not False)  # 先落本地留档，再上传：上传失败不影响这份报告
    return {"report_id": rid, "created_at": created, "saved_to": f"reports/{rid}",
            "upload_configured": up["upload_configured"], "upload_status": up["upload_status"], "error": up["error"]}


def upload_report(app: "App", report_id: str) -> dict:
    """reports.upload：失败一键重试（也用于「当时没勾上传、后来想传」）。按现在的留档重打脱敏包再传，
    所以重试永远带的是最新的遮蔽规则和完整附件。报告不在本地抛 KeyError（端上 not_found）。"""
    if not _REPORT_ID.match(report_id or ""):
        raise KeyError(report_id)
    d = _dir(app, "reports") / report_id
    try:
        rep = json.loads((d / "report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise KeyError(report_id) from e
    up = _upload(app, d, rep)
    return {"report_id": report_id, "upload_configured": up["upload_configured"], "upload_status": up["upload_status"], "error": up["error"]}


# 空白新库（契约 3）的判据清单：用户能感知到的东西都算「不空」，不只是聊天和记忆。
# 为什么必须这么宽：换主机时的「自动带走」只在空白目标机上写包，判窄了（只看 messages + memory_claims）就会把
# 目标机的作品 / 目标 / 定时任务 / 上传件整库覆盖——清掉过消息的机器不是空白机。
# 这里只是表名 + 过滤条件 + 中文类目；is_empty（core.status）与 data.import 前的验证都走 has_user_data，唯一真源。
# 每条都是存在性探测（LIMIT 1），不扫表计数：core.status 每次轮询都问。表名对着 store/db.py 的 SCHEMA、
# ingest/recognition.py 的 media_refs 建表语句核过；tests/test_status_is_empty_user_data.py 钉住「表真的在」
# 「登记表 store/tables.py 里 data='user'」「新装空白机一条都不命中」。
USER_DATA_PROBES: tuple[tuple[str, str, str], ...] = (
    ("messages", "", "聊天"),
    # 会话行：主聊天那一行是 Core 自己建的（session_store.main_session_id，session_id='main'），不算用户数据；
    # task / subagent / workflow / group_member / remote 是 Core 给定时任务、子 agent、工作流、群里各 Bot、混合镜像建的影子会话，
    # 用户看不到（chat_clear.KINDS 只列 main/side/feed/idea/goal + 群），也不算。归档的会话（archived=1）照样算。
    ("sessions", "WHERE NOT (session_id = 'main' AND kind = 'main')"
                 " AND kind NOT IN ('task', 'subagent', 'workflow', 'group_member', 'remote')", "会话"),
    ("memory_claims", "", "记忆"),
    ("memory_items", "", "记忆"),
    ("artifacts", "WHERE deleted = 0", "作品"),
    # 目标：source='system' 是 Familiar 自己的预设目标（tasking/loops.py 的 SYSTEM），用户没建过，不算
    ("goals", "WHERE COALESCE(source, '') <> 'system'", "目标"),
    # 定时任务与提醒：is_heartbeat=1 是内置的后台作业（动态更新、点子、记忆整理…），新装就有，不算
    ("tasks", "WHERE is_heartbeat = 0", "定时任务和提醒"),
    ("todos", "WHERE items NOT IN ('', '[]')", "待办清单"),
    ("uploads", "", "上传的文件"),
    ("media_refs", "", "收进来的照片和录音"),
)

_DATA_NAMES_EN = {
    "聊天": "messages", "会话": "chats", "记忆": "memories", "作品": "files", "目标": "goals",
    "定时任务和提醒": "scheduled tasks and reminders", "待办清单": "to-do lists", "上传的文件": "uploads",
    "收进来的照片和录音": "photos and recordings", "其他 AI 工具会话": "chats from other AI tools", "记忆文件": "memory files",
}


def _incoming_package(app: "App", row: dict, ignore: frozenset[str]) -> bool:
    """这一行上传是不是「等着导进来的 Familiar 导出包」：没挂会话（聊天附件一定带 session_id，见 web/lib/resumable.ts 的
    o.sessionId；搬家的包是 ownMachine 传的，不带会话）+ 内容确实是 Familiar 导出包（manifest.json 的 format + pam.db）。
    它是**要写进来**的东西，不是这台机器上已有的数据；不排掉它，空白机把自己那个包传上来就变成「非空」，搬家永远被自己拦下。"""
    if row["file_id"] in ignore:
        return True
    if row["session_id"]:
        return False
    try:
        p = app.ws.path(row["path"])
    except ValueError:
        return False
    if not p.is_file():
        return False
    try:
        with zipfile.ZipFile(p) as z:
            if {"manifest.json", "pam.db"} - set(z.namelist()):
                return False
            return json.loads(z.read("manifest.json")).get("format") == FORMAT
    except (OSError, ValueError, zipfile.BadZipFile, KeyError, AttributeError):
        return False  # 读不出来 / 不是 zip：按普通上传算（宁可判非空，也不悄悄当成空白机）


def _ws_memory(app: "App") -> bool:
    """工作区里的记忆有没有写过东西：MEMORY.md 只剩标题和空行 = 还是模板（新装就是模板），memory/ 下有 .md = 记过事。"""
    try:
        body = app.ws.read("MEMORY.md")
    except (OSError, ValueError):  # 读不出来（权限、盘、路径）就当没内容：判断不出来的东西不该冒充用户数据
        body = ""
    if any(line.strip() and not line.lstrip().startswith("#") for line in body.splitlines()):
        return True
    try:
        return next(iter(app.ws.root.joinpath("memory").glob("*.md")), None) is not None
    except OSError:
        return False


def user_data_probe(app: "App", *, ignore_uploads: tuple[str, ...] = ()) -> Callable[[], str | None]:
    """先读库，返回只查文件的收尾函数。core.status 归还快照和读线程名额后才检查 ZIP 和工作区。"""
    uploads, upload_label = [], ""
    found = None
    for table, where, label in USER_DATA_PROBES:
        try:
            if table == "uploads":
                # 会话附件必算，只有未挂会话的上传才可能是待导入的包。
                if not app.db.one("SELECT 1 AS x FROM uploads WHERE session_id IS NOT NULL LIMIT 1"):
                    uploads = app.db.all("SELECT file_id, session_id, path FROM uploads")
                    upload_label = label
                    continue
            elif not app.db.one(f'SELECT 1 AS x FROM "{table}" {where} LIMIT 1'):
                continue
        except sqlite3.OperationalError as e:
            if not missing_table(e):  # 没开过这个模块 / 老库还没建这张表：等于没有这类数据
                raise
            continue
        found = label
        break
    if found is None:
        adb = getattr(app, "agent_db", None)
        if adb is not None:
            for table, where, label in (
                ("agent_observations", "WHERE kind<>'agent.toolchain'", "其他 AI 工具会话"),
                ("agent_ingest_files", "WHERE observations>0", "其他 AI 工具会话"),
            ):
                try:
                    if adb.one(f'SELECT 1 AS x FROM "{table}" {where} LIMIT 1'):
                        found = label
                        break
                except (sqlite3.OperationalError, AttributeError) as e:
                    if isinstance(e, sqlite3.OperationalError) and not missing_table(e):
                        raise
                    continue

    def finish() -> str | None:
        # 保持清单优先级：上传件排在 media_refs 前，导入被拦时仍提示第一类已有数据。
        ignore = frozenset(ignore_uploads)
        if any(not _incoming_package(app, row, ignore) for row in uploads):
            return upload_label
        return found or ("记忆文件" if _ws_memory(app) else None)

    return finish


def has_user_data(app: "App", *, ignore_uploads: tuple[str, ...] = ()) -> str | None:
    """返回首个用户数据类目，空白新库返回 None。导入时重查，并忽略这次导入自己的包。"""
    return user_data_probe(app, ignore_uploads=ignore_uploads)()


def is_empty(app: "App", *, probe: Callable[[], str | None] | None = None) -> bool:
    """空白新库（契约 3）：has_user_data 一样都没命中——没聊过、没记下事，也没有作品、目标、定时任务、待办、上传的文件、
    用户看得见的会话（含归档）、记忆文件。只读、存在性探测：core.status 每次轮询都调它。"""
    return (probe() if probe is not None else has_user_data(app)) is None


# ---------- RPC ----------


def routes(app) -> "list[Route]":
    from ..ingest import imports as ing_imp
    from ..base.disk import storage
    from ..base.rpc_base import RpcError

    from ..mem import forget_block

    def _text(zh: str, en: str) -> str:
        return en if i18n.effective(app) == "en" else zh

    def _own(conn) -> None:
        """导出、下载备份、恢复、重置只给本人的设备（R3-37）：混合模式对端（platform=core）、内部登录（auth_tokens.internal，VNC 查看器等）不行。"""
        trust.require(trust.who_of(conn), "owner_device",
                      msg="Use your own device to export data, download backups, restore or reset." if i18n.effective(app) == "en"
                      else "请用你自己的设备导出数据、下载备份、恢复或重置。")

    def _verified(p, conn, op: str, package: str | None = None) -> None:
        """恢复、导入、重置前的身份验证（R3-37）。verify:{device:true} = Mac / Android 壳已弹过系统验证（只认这两种连接，平台是端上自报的，见 account-data.md 已知限制）；
        其余连接走 verify:{confirm_id, phrase?}（data_confirm.py：有别的已登录设备就在那台上允许，没有就输入「删除全部数据」并等满 10 秒）。
        Core 没有登录口令这一层了：身份只有「设备」，确认只有这一条路。conn=None（Core 进程内调用）不验。
        契约 3：空白新库（is_empty = has_user_data 什么都没命中：没聊过、没记下事，也没有作品 / 目标 / 定时任务 / 上传件 /
        用户看得见的会话）上的「导入」免这一步——没有可覆盖的东西、没有东西可丢，10 秒破坏性确认在这儿只挡住新用户首次导入；
        恢复 / 重置照旧，非空库一律不给过。非空目标被拦下时回 verify_required + reason=target_not_empty（端上据此说明「会覆盖什么」）。
        package = 这次导入的包（data.import 传进来）：它本身是「要写进来的东西」，不算这台机器上已有的数据。
        不从 p 里读它——这里读 p 的键会被契约导出算到所有调用方（_verified 是 p 的辅助函数，ops/ci/contract_export.py 追两层）。"""
        if conn is None:
            return
        _own(conn)
        # 契约 3：只有导入免这一步；判据和 core.status.is_empty 同一句
        found = has_user_data(app, ignore_uploads=(package,) if package else ()) if op == "import" else None
        if op == "import" and found is None:  # 空白新库：没有可覆盖的东西，免验证；confirm: true 照旧必填（do_import 先校验）
            return
        v = p.get("verify") if isinstance(p.get("verify"), dict) else {}
        if v.get("device") is True and conn.platform in NATIVE_VERIFY:
            return
        cid = v.get("confirm_id")
        if isinstance(cid, str) and cid:
            try:
                confirms(app).consume(cid, conn.who.get("node_id") or "", op, v.get("phrase"))
            except ConfirmError as e:
                raise RpcError(e.code, str(e)) from None
            return
        if found is not None:
            # 非空目标又被拦下：端上要能显示「为什么没写进去」——不是验证方式不对，是这台已经有东西、导入会整库覆盖它。
            # reason=target_not_empty 给端上单拎这一种（旧的 verify_required 还留着，认它的端照旧走「不覆盖」那一路）。
            en = i18n.effective(app) == "en"
            what = _DATA_NAMES_EN[found] if en else found
            message = (f"Importing will overwrite all data on the Agent Computer, including {what}. Verify your identity to continue." if en
                       else f"导入会覆盖 Agent Computer 上的全部数据，包括{what}。请先验证身份。")
            raise RpcError("verify_required", message, reason="target_not_empty", op="import", what=what)
        raise RpcError("verify_required", "Verify your identity before restoring or resetting." if i18n.effective(app) == "en"
                       else "恢复和重置前要先验证身份")

    def _node(conn) -> str:
        return (conn.who.get("node_id") or "") if conn is not None else ""

    async def confirm_request(p, conn):
        """恢复 / 导入 / 重置的确认框打开就发起：{mode: device, devices} 等别的设备允许；{mode: typed, phrase, wait_s} 输入并等倒计时。"""
        _own(conn)
        name = ""
        if conn is not None and (d := app.auth.device(_node(conn))):
            name = d.get("custom_name") or d.get("display_name") or ""
        try:
            return confirms(app).request(_node(conn), str(p.get("op") or ""), name or conn.who.get("display_name") or "")
        except ConfirmError as e:
            raise RpcError(e.code, str(e)) from None

    async def confirm_list(p, conn):
        return {"requests": confirms(app).list(_node(conn))}

    async def confirm_decide(p, conn):
        _own(conn)
        try:
            return {"status": confirms(app).decide(str(p.get("confirm_id") or ""), _node(conn), p.get("allow") is True)}
        except ConfirmError as e:
            raise RpcError(e.code, str(e)) from None

    async def confirm_cancel(p, conn):
        confirms(app).cancel(str(p.get("confirm_id") or ""), _node(conn))
        return {}

    def _held() -> bool:
        """执行权被别的数据操作占着。"""
        return _lock.locked()

    def _ops() -> data_operations.Manager:
        return data_operations.of(app)

    def _resources(kind: str) -> tuple[str, ...]:
        """这次操作真正会整份替换的资源：维护准入按它关新提交、按它排在途写、按它换代。
        自动备份也在里面：它和换库是同一件事的两半（换完由 forget_block.reapply 把包里还带着的忘掉内容删掉）。"""
        base = (admission.DB, admission.DIARY, admission.WORKSPACE, admission.MEMORY, admission.RAW, admission.BACKUPS)
        return base + (admission.USERDIRS, admission.EXPORTS) if kind == "reset" else base

    async def _export_body(op: data_operations.DataOperation) -> dict:
        return await op.run_sync(make_export, app)

    async def export(p, conn):
        _own(conn)
        if _held():
            raise RpcError("busy", _text("正在处理另一项数据操作", "Another data operation is in progress."))
        # 导出只要执行归属、不写恢复记录：请求超时 / 断开不再放开锁，第二个导出也不会在第一个还在构建时并行清旧
        dop = _ops().start("export", body=_export_body, resources=(), journalised=False, freeze=False)
        try:
            return await dop.wait()
        except NoSpace as e:
            raise RpcError("disk_full", str(e)) from e

    async def _swap_body(op: data_operations.DataOperation, *, kind: str, apply: Callable[[], dict]) -> dict:
        """换库本体（维护准入已关、备份已做、prepared 已落盘）：真实线程里改数据 → 重建工作区
        → 收回旧读池与工作区旧句柄 → 恢复后的收尾 → 重新初始化 → 按禁用表把包里还带着的忘掉内容删一遍。
        任何一步失败都往上抛，由操作自己按备份回退；这里不自己决定成败，也不删记录。"""
        got = await op.run_sync(apply)
        await op.run_sync(_rebuild_ws, app, f"data: {kind}")  # git 子进程放线程：真实跑完才往下
        app.db.reopen_readers()  # 旧读连接不进新代
        app.ws.invalidate()  # 工作区属主：旧 revision 的缓存结果作废
        settled = settle_restored(app) if kind != "reset" else None
        _reinit(app)  # App.init 可能发事件（EventBus 的队列不是线程安全的），回到事件循环线程
        if kind != "reset":  # 禁用表换库时已和包里的取并集；包里还带着的忘掉的内容按表删一遍（备份包本身不重写）
            forget_block.reapply(app)
        return {"got": got, "settled": settled}

    def _cleanup(kind: str, delete_backups: bool) -> Callable[[], None]:
        """committed 之后的前向收尾：重置的用户选择（删不删自动备份）与 TRASH 清理在这里落地，之后才删记录。"""

        def run() -> None:
            if kind == "reset":
                oscompat.rmtree(app.cfg.data_dir / TRASH, ignore_errors=True)
                expire_backups(app, delete_backups)
            app.bus.emit(DATA_REPLACED, {"op": kind, "epoch": app.epoch})  # 其他在线设备收到就整页重拉（发起的那端自己在完成页之后重载）
            try:
                app.agent_ingest.apply_hooks()  # 重置删了 hook 脚本、恢复换了设置：按现在的设置重写或卸掉
            except Exception:
                log.exception("%s 后重装 agent hook 失败", kind)

        return run

    def _backup_failure(kind: str) -> str:
        if i18n.effective(app) == "en":
            return (f"The automatic backup failed, so the {kind} didn't start. "
                    "Try again or export your data in Settings › Backup & reset.")
        return f"自动备份失败，未开始{data_operations.OP_NAME[kind]}。请重试，或先到「设置 › 备份与重置」导出数据。"

    def _guard() -> None:
        if data_operations.of(app).pending is not None:
            raise RpcError("recovery_pending", "Finish the previous operation in Settings › Backup & reset first." if i18n.effective(app) == "en"
                           else "请先到「设置 › 备份与重置」处理上次未完成的操作。")
        if _held() or _busy(app) or app.freeze.on():
            raise RpcError("busy", _text("Familiar 正在忙，稍后再试", "Familiar is busy. Please try again later."))

    def _shares(p) -> str | None:
        v = p.get("shares") or None
        if v not in (None, "move", "leave"):
            raise RpcError("bad_request", _text("请选择是否迁移分享链接。", "Choose whether to move your shared links."))
        return v

    async def _verified_space(zpath: Path) -> dict:
        """预检（只读，不改数据、不产生记录）：包校验、量空间、定 shares 由请求先做完，失败就在这一步出错。"""
        try:
            m = await asyncio.to_thread(validate, zpath)
        except Unsupported as e:
            raise RpcError("unsupported_archive", str(e)) from e
        unzipped = await app.job_manager.thread(_archive_unzipped_size, zpath, kind="data_controls", name="data.archive_size")
        try:  # 解开的包 + 拷进数据目录的一份 + 恢复前的自动备份
            await asyncio.to_thread(lambda: ensure_space(app.cfg.data_dir, 2 * unzipped + archive_need(app), "恢复"))
        except NoSpace as e:
            raise RpcError("disk_full", str(e)) from e
        return m

    async def restore_from(zpath: Path, kind: str, shares: str | None, *, stage: Path, params: dict | None = None,  # default-ok: 无参恢复走默认，参数不是权限
                           pending: dict | None = None, on_owned: Callable[[], None] | None = None) -> dict:
        """恢复 / 导入：预检 → 把执行交给操作对象（它拥有锁、冻结、输入暂存和中间件）→ 只等它的真实结论。
        请求超时 / 取消只撤销等待关系：操作照跑，锁和冻结不跟着请求退出。
        pending 给了 = 这次恢复就是那份待决残留的明确结论：写入口一直关到操作把资源接过去（take_over），
        预检失败就什么都没变（残留还挂着、还能再来一次）；on_owned 在暂存真正归操作时回执。"""
        m = await _verified_space(zpath)
        if shares is None:  # 没选：这台自己的备份照常恢复分享，别人的不搬
            shares = "move" if await asyncio.to_thread(_same_host, app, zpath) else "leave"
        if _busy(app):  # 校验包的那几秒里刚开的回合：冻结之后不会再有新的，这里一并拒掉
            raise RpcError("busy", _text("Familiar 正在忙，稍后再试", "Familiar is busy. Please try again later."))
        if pending is None and _held():
            raise RpcError("busy", _text("正在处理另一项数据操作", "Another data operation is in progress."))
        got: dict = {}
        box: dict = {}

        def _apply() -> dict:
            got.clear()
            got.update(apply_archive(app, zpath, finish=False, shares=shares))
            return got

        async def _rollback() -> None:
            d = box["op"]
            await d.run_sync(_roll_back, app, kind, d.backup_id or "")
            _reinit(app)  # 回退也换一代：端上整页重拉

        owner = ""  # 待决隔离此刻在谁名下（门上有名字的才算）：接手就在同一个锁里把资源换过去
        if pending is not None:
            holders = set(admission.GATE.held().values())
            owner = next(iter(holders)) if len(holders) == 1 else ""

        def _taken() -> None:
            """资源已经在这个操作名下：待决残留到此收下，它名下其余还关着的资源一并放开。"""
            data_operations.of(app).pending = None
            if owner:
                admission.GATE.release_owner(owner)

        dop = _ops().start(kind, params={**(params or {}), "shares": shares}, stage=stage, resources=_resources(kind),
                           journalised=True, freeze=True, rollback=_rollback, cleanup=_cleanup(kind, False),
                           body=lambda d: _swap_body(d, kind=kind, apply=_apply),
                           take_over=owner or None, handover=None if pending is None else _taken)
        box["op"] = dop
        if on_owned is not None:
            on_owned()  # 暂存从这一刻归操作：之后的失败由它自己收，发起方不再管
        try:
            r = await dop.wait()
        except NoSpace as e:  # 先备份才动数据：备份不下就不恢复 / 重置
            raise RpcError("disk_full", str(e)) from e
        except BackupBad as e:  # 备份读不回来就不换：数据一点没动
            raise RpcError("backup_failed", _backup_failure(kind)) from e
        if (svc := getattr(app, "compute_share", None)) is not None:
            svc.resync()  # 分享表可能整张换过：发给中继，表里没有的撤掉，朋友立即看到原因
        if got.get("shares"):
            app.bus.emit("share.updated", {})
        settled = (r or {}).get("settled")
        return {"backup": dop.backup_info, "counts": m.get("counts") or {}, "epoch": app.epoch, "restored": settled,
                **({"partial": m["partial"]} if m.get("partial") else {}),
                **({"shares": got["shares"]} if got.get("shares") else {})}

    async def import_preview(p, conn):
        """恢复确认框先问：包里有几份共享算力的分享、这台已有几份（DEC-103：这台没有时问要不要一起搬）。只读，不改任何东西。"""
        fid = str(p.get("file_id") or "")
        f = app.uploads.get(fid) if fid else None
        if not f or not (src := app.ws.path(f["path"])).is_file():
            raise RpcError("not_found", _text("导入包不存在", "The import file was not found."))

        def peek() -> dict:
            m = validate(src)
            with tempfile.TemporaryDirectory(dir=_tmp_root(app)) as tmp, zipfile.ZipFile(src) as z:
                pkg = _count(Path(z.extract("pam.db", tmp)), "share_shares", "WHERE revoked_at IS NULL")
            return {"counts": m.get("counts") or {}, "app": m.get("app"), "created_at": m.get("created_at"), "shares": pkg,
                    "local_shares": _count(app.cfg.db_path, "share_shares", "WHERE revoked_at IS NULL"), "same_host": _same_host(app, src)}

        try:
            return await asyncio.to_thread(peek)
        except Unsupported as e:
            raise RpcError("unsupported_archive", str(e)) from e

    async def do_import(p, conn):
        if p.get("confirm") is not True:
            raise RpcError("bad_request", _text("请先确认这项操作。", "Confirm this operation to continue."))
        fid = str(p.get("file_id") or "")
        _verified(p, conn, "import", package=fid)  # 包本身不算已有数据（见 _verified 的说明）
        f = app.uploads.get(fid) if fid else None
        if not f:
            raise RpcError("not_found", _text("导入包不存在", "The import file was not found."))
        shares = _shares(p)
        _guard()
        src = app.ws.path(f["path"])
        if not src.is_file():
            raise RpcError("not_found", _text("导入包不存在", "The import file was not found."))
        try:  # 导入前先自动备份：备份不下就不导入，导入包还留在原处
            await asyncio.to_thread(room_for_backup, app)
        except NoSpace as e:
            raise RpcError("disk_full", str(e)) from e
        stage = Path(tempfile.mkdtemp(prefix="pam-import-", dir=_tmp_root(app)))
        z = stage / "import.zip"
        try:
            shutil.move(str(src), z)  # 移交输入：移出工作区，之后只有这个操作拥有它（请求不再删）
            app.uploads.drop([fid])
        except BaseException:
            oscompat.rmtree(stage, ignore_errors=True)
            raise
        return await restore_from(z, "import", shares, stage=stage, params={"file_id": fid})

    async def _restore_backup(bid: str, shares: str | None, *, pending: dict | None = None) -> dict:
        """用一份自动备份恢复：先拷一份出来再做（恢复前的新备份可能把最旧那份挤掉），拷出来的那份归操作所有。
        预检（备份在不在、包读不读得回、空间够不够）在这份隔离里先做完：没交给操作之前 stage 归发起方，
        失败就自己收——原来 restore.zip 每失败一次就多留一份在临时目录里。"""
        src = _dir(app, "backups") / f"{bid}.zip"
        if not src.is_file():
            raise RpcError("not_found", _text("备份不存在", "Backup not found."))
        stage = Path(tempfile.mkdtemp(prefix="pam-restore-", dir=_tmp_root(app)))
        z = stage / "restore.zip"
        try:
            await asyncio.to_thread(shutil.copy2, src, z)
        except BaseException:
            oscompat.rmtree(stage, ignore_errors=True)
            raise
        owned = False

        def _owned() -> None:
            nonlocal owned
            owned = True

        try:
            return await restore_from(z, "restore", shares, stage=stage, params={"backup_id": bid},
                                      pending=pending, on_owned=_owned)
        except BaseException:
            if not owned:  # 所有权没移交：暂存还在发起方手里，由这里收掉
                oscompat.rmtree(stage, ignore_errors=True)
            raise

    async def backups_restore(p, conn):
        """备份列表里「用这份恢复」：不用先下载再上传。"""
        if p.get("confirm") is not True:
            raise RpcError("bad_request", _text("请先确认这项操作。", "Confirm this operation to continue."))
        _verified(p, conn, "restore")
        bid = str(p.get("backup_id") or "")
        if not _ID.match(bid) or not bid.startswith("bak_"):
            raise RpcError("not_found", _text("备份不存在", "Backup not found."))
        shares = _shares(p)
        _guard()
        return await _restore_backup(bid, shares)

    async def recovery_status(p, conn):
        """上次换库留下的待决残留（旧格式、或回退失败）：端上据此让操作者在两条路里明确选一条，不再自动猜方向。"""
        _own(conn)
        pend = data_operations.of(app).pending
        held = admission.GATE.held()
        backup = None
        if pend and pend.get("backup_id"):
            backup = next((b for b in list_backups(app) if b["backup_id"] == pend["backup_id"]), None)
        return {"pending": pend, "held": held, "backup": backup}

    async def recovery_decide(p, conn):
        """把待决残留变成一条**明确**的结论：keep_current = 保留现在的数据只做一致性收尾；
        restore_backup = 明确用那份旧备份覆盖（会舍弃备份之后的变化），作为一条新格式的恢复操作执行并留存结论。"""
        if p.get("confirm") is not True:
            raise RpcError("bad_request", _text("请先确认这项操作。", "Confirm this operation to continue."))
        _verified(p, conn, "restore")
        choice = p.get("choice")
        if choice not in ("keep_current", "restore_backup"):
            raise RpcError("bad_request", _text("请选择保留当前数据或从备份恢复。", "Choose whether to keep the current data or restore a backup."))
        pend = data_operations.of(app).pending
        if not pend:
            raise RpcError("not_found", _text("没有待处理的恢复操作。", "There is no pending recovery."))
        if choice == "keep_current":
            data_operations.resolve_keep(app)
            _reinit(app)  # 换一代：端上整页重拉
            app.bus.emit(DATA_REPLACED, {"op": "recovery", "epoch": app.epoch})
            return {"choice": choice, "epoch": app.epoch}
        bid = str(pend.get("backup_id") or "")
        if not bid:
            raise RpcError("bad_request", _text("没有找到对应的备份，只能保留当前数据。", "No backup was recorded. You can only keep the current data."))
        # 备份在不在、包读不读得回、空间够不够、副本拷没拷成，都在这份隔离里先做完；
        # 写入口与残留只在操作把资源接过去的那一刻一起交出去（预检失败 = 什么都没变，可以再来一次）
        r = await _restore_backup(bid, None, pending=pend)
        return {"choice": choice, "backup": r.get("backup"), "backup_id": bid, "epoch": app.epoch}

    async def reset(p, conn):
        if str(p.get("confirm_name") or "") != agent_name(app):
            raise RpcError("confirm_mismatch", _text("输入的名字和助理名字不一致", "The name you entered does not match your assistant's name."))
        _verified(p, conn, "reset")
        sources = p.get("sources") or "reread"
        if sources not in ("reread", "keep"):
            raise RpcError("bad_request", _text("请选择是否重新读取已有数据。", "Choose whether to read existing data again."))
        delete_backups = p.get("delete_backups") is True
        _guard()
        trash = app.cfg.data_dir / TRASH
        browser = getattr(app, "_browser_manager", None)
        box: dict = {}
        stage = Path(tempfile.mkdtemp(prefix="pam-reset-", dir=_tmp_root(app)))

        async def _before(d: data_operations.DataOperation) -> None:
            """冻结、锁、准入都到手之后才动这两样：先确认确实没有在途回合，再关浏览器窗口（不写回登录态）与清上次的垃圾。
            原来这两个 await（关窗口最长要等十几秒）在冻结之前：期间新回合照常开起来，回来也不复查忙状态。"""
            if _busy(app):
                raise RpcError("busy", _text("Familiar 正在忙，稍后再试", "Familiar is busy. Please try again later."))
            oscompat.rmtree(trash, ignore_errors=True)
            if browser is not None:  # 开着的云浏览器窗口先关、不写回登录态，再删 browser/（原则 28）
                await browser.discard_all()

        async def _rollback() -> None:
            d = box["op"]
            await d.run_sync(_roll_back, app, "reset", d.backup_id or "")
            _reinit(app)  # 回退也换一代：端上整页重拉

        dop = _ops().start("reset", params={"sources": sources, "delete_backups": delete_backups}, stage=stage,
                           resources=_resources("reset"), journalised=True, freeze=True, rollback=_rollback,
                           cleanup=_cleanup("reset", delete_backups), before=_before,
                           on_finish=(None if browser is None else lambda: setattr(browser, "discarding", False)),
                           body=lambda d: _swap_body(d, kind="reset", apply=lambda: wipe(app, finish=False, trash=trash, keep_sources=sources == "keep") or {}))
        box["op"] = dop
        try:
            await dop.wait()
        except NoSpace as e:
            raise RpcError("disk_full", str(e)) from e
        except BackupBad as e:
            raise RpcError("backup_failed", _backup_failure("reset")) from e
        return {"backup": None if delete_backups else dop.backup_info, "epoch": app.epoch}

    async def reset_info(p, conn):
        """sources：已连着、有读取进度的来源数（手机 / 电脑数据源、其他 AI 工具），为 0 时确认框不问「从头再读 / 只读以后的」。"""
        def count() -> int:
            n = app.db.one("SELECT count(*) AS n FROM ingest_sources WHERE source NOT LIKE 'import.%'")["n"]
            adb = getattr(app, "agent_db", None)
            try:
                if adb is not None:
                    n += adb.one("SELECT count(*) AS n FROM agent_ingest_sources WHERE source NOT LIKE 'import.%'")["n"]
                    n += adb.one("SELECT count(DISTINCT agent) AS n FROM agent_ingest_files")["n"]
                else:
                    n += app.db.one("SELECT count(DISTINCT agent) AS n FROM agent_ingest_files")["n"]
            except (sqlite3.OperationalError, AttributeError) as e:  # 没开过其他 AI 工具摄取：表还没建
                if isinstance(e, sqlite3.OperationalError) and not missing_table(e):
                    raise
            return n

        # verify：网页这端恢复 / 重置前怎么确认：只有 confirm 一条路（data.confirm.request；Mac / Android 壳另弹系统验证），没有口令这一层了
        return {"name": agent_name(app), "sources": count(), "verify": "confirm"}

    async def report(p, conn):
        return await bg.current().thread(create_report, app, p, kind="data_controls", name="reports.create", settle=True)

    async def report_upload(p, conn):
        """失败一键重试：按留档重打脱敏包再传（上传不通不阻塞本地留档，所以重试这条路必须在）。
        回包在这里写死字面量：契约表要静态看出回包键（S0-01 的口径）。"""
        try:
            r = await bg.current().thread(upload_report, app, str(p.get("report_id") or ""), kind="data_controls", name="reports.upload", settle=True)
        except KeyError:
            raise RpcError("not_found", _text("报告不存在", "Report not found.")) from None
        return {"report_id": r.get("report_id"), "upload_configured": r.get("upload_configured"),
                "upload_status": r.get("upload_status"), "error": r.get("error")}

    async def report_config(p, conn):
        """报告页打开就问一次：这个 Core 配没配上传入口（开源 / 自托管档没配 → 端上不露假开关，明说只存本机）。
        只读、不碰报告、不探网。"""
        return {"upload_configured": bool(report_upload_url(app))}

    async def backups_list(p, conn):
        _own(conn)
        out: dict = {"backups": list_backups(app)}
        raw = {"rolled_back": app.db.kv_get(ROLLBACK_KV), "restored": app.db.kv_get(RESTORED_KV), "salvage": app.db.kv_get("data.salvage")}
        if getattr(app, "agent_salvaged", None) and raw["salvage"] is None:
            raw["salvage"] = json.dumps(app.agent_salvaged, ensure_ascii=False)
        for name, text in raw.items():
            try:
                v = json.loads(text or "null")
            except ValueError:
                v = None
            if v:
                out[name] = v
        if (pend := data_operations.of(app).pending):
            out["data_op_pending"] = pend  # 上次换库留下的待决残留（data.recovery.decide 里选一条）
        return out

    async def backups_download(p, conn):
        """备份列表里「下载」：先做一份和导出一样全面遮过密钥的副本，回 url（GET /v1/exports/{backup_id}）。"""
        _own(conn)
        if _held():
            raise RpcError("busy", _text("正在处理另一项数据操作", "Another data operation is in progress."))

        async def body(op: data_operations.DataOperation) -> dict:
            return await op.run_sync(backup_download, app, str(p.get("backup_id") or ""))

        dop = _ops().start("download", body=body, resources=(admission.EXPORTS,), journalised=False, freeze=False)
        try:
            return await dop.wait()
        except KeyError:
            raise RpcError("not_found", _text("备份不存在", "Backup not found.")) from None
        except NoSpace as e:
            raise RpcError("disk_full", str(e)) from e

    async def backups_delete(p, conn):
        _own(conn)
        if _lock.locked():
            raise RpcError("busy", _text("正在处理另一项数据操作", "Another data operation is in progress."))
        delete_backup(app, str(p.get("backup_id") or ""))
        return {"backup_id": p["backup_id"]}

    def _idle() -> None:
        if _lock.locked():
            raise RpcError("busy", _text("正在处理另一项数据操作", "Another data operation is in progress."))

    async def imports_paste(p, conn):
        _idle()
        r = ing_imp.import_paste(app, p.get("text") or "", p.get("provider") or "")
        return {"import_id": r["import_id"], "source": r["source"], "kind": "paste", "items": r["observations"], "secret_skipped": 0,
                "over_limit": 0, "limit": None, "consolidating": True}

    async def imports_chatgpt(p, conn):
        fid = str(p.get("file_id") or "")
        f = app.uploads.get(fid) if fid else None
        if not f:
            raise RpcError("not_found", _text("上传的文件不存在", "The uploaded file was not found."))
        _idle()
        async with _lock:  # ChatGPT / Claude / Gemini 导出自动识别，不截会话数
            try:
                r = await bg.current().thread(ing_imp.import_file, app, app.ws.path(f["path"]), None, f["name"], True, kind="data_controls", name="data.imports.chatgpt", settle=True)
            except ing_imp.BadExport as e:
                raise RpcError("unsupported_archive", str(e)) from e
            app.uploads.drop([fid])
        if getattr(app, "ingest_summarizer", None) is not None:
            app.ingest_summarizer.kick()  # 观察是在工作线程里写的，那里排不了定时器
        return {"import_id": r["import_id"], "source": r["source"], "kind": r["kind"], "provider": r["provider"], "items": r["observations"],
                "conversations": r["conversations"], "empty": 0, "over_limit": 0, "limit": None, "secret_skipped": 0, "consolidating": True}

    async def imports_list(p, conn):
        return {"imports": ing_imp.list_imports(app)}

    async def imports_delete(p, conn):
        _own(conn)
        _idle()
        iid = str(p.get("import_id") or "")
        r = await ing_imp.undo(app, iid)  # 批次不存在抛 KeyError → not_found
        return {"import_id": iid, "items": r["items"], "observations": r["observations"], "claims": r["claims"], "files_removed": True}

    async def storage_get(p, conn):
        return await app.job_manager.thread(storage, app, kind="data_controls")  # 清点整个数据目录的占用

    return [
        Route("data.storage", storage_get, owner="U12-data-lifecycle", kind="read"),
        Route("data.export", export, owner="U12-data-lifecycle", kind="write", max_inflight=1),
        Route("data.import", do_import, owner="U12-data-lifecycle", kind="write", max_inflight=1),
        Route("data.import.preview", import_preview, owner="U12-data-lifecycle", kind="read"),
        Route("data.reset", reset, owner="U12-data-lifecycle", kind="write", max_inflight=1),
        Route("data.reset_info", reset_info, owner="U12-data-lifecycle", kind="read"),
        Route("reports.create", report, owner="U12-data-lifecycle", kind="write"),
        Route("reports.upload", report_upload, owner="U12-data-lifecycle", kind="write",
              params_schema=Schema(fields={"report_id": Field("str", required=True)})),
        Route("reports.config", report_config, owner="U12-data-lifecycle", kind="read", params_schema=Schema()),
        Route("data.backups.list", backups_list, owner="U12-data-lifecycle", kind="read"),
        Route("data.backups.delete", backups_delete, owner="U12-data-lifecycle", kind="write"),
        Route("data.backups.restore", backups_restore, owner="U12-data-lifecycle", kind="write"),
        Route("data.recovery.status", recovery_status, owner="U12-data-lifecycle", kind="read"),
        Route("data.recovery.decide", recovery_decide, owner="U12-data-lifecycle", kind="write", max_inflight=1),
        Route("data.backups.download", backups_download, owner="U12-data-lifecycle", kind="write", max_inflight=1),
        Route("data.confirm.request", confirm_request, owner="U12-data-lifecycle", kind="write"),
        Route("data.confirm.list", confirm_list, owner="U12-data-lifecycle", kind="read"),
        Route("data.confirm.decide", confirm_decide, owner="U12-data-lifecycle", kind="write"),
        Route("data.confirm.cancel", confirm_cancel, owner="U12-data-lifecycle", kind="write"),
        Route("data.imports.paste", imports_paste, owner="U12-data-lifecycle", kind="write"),
        Route("data.imports.chatgpt", imports_chatgpt, owner="U12-data-lifecycle", kind="write"),
        Route("data.imports.list", imports_list, owner="U12-data-lifecycle", kind="read"),
        Route("data.imports.delete", imports_delete, owner="U12-data-lifecycle", kind="write")]
