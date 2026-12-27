# Familiar 自己的 pam.db → list[Session]（CONTRACT-v4.2 §6.3 / §1.2 / §1.3）。
# 口径：
#   - **只读**打开当前 Familiar 数据目录的 pam.db（契约点名的 `file:...?mode=ro`）；默认路径的唯一真相源是
#     `pam.conf.config.resolve_data_dir()` + `Config.db_path`，本文件只调它，绝不硬编码任何绝对路径；
#     显式传了 path 就用 path（传目录则在里面找 pam.db）；库不存在 / 缺表 / 空库 / 权限不足 / 坏库一律 `[]`，永不抛（I6）；
#   - 一个库里有 N 条真实 session → N 条 Session（§1.2 对 SQLite 源的硬要求：不许把整库压成 1 条）；
#   - usage 表的一行 = 一轮 API 回包的**增量**，逐轮 `push_slice`；长上下文由 `pricing.is_long_context`
#     **逐轮**判定后随切片下沉，`Session.long_context` 一律 False（§1.3.2：拿整场累计 token 反推长上下文，
#     正是 2,144 场被整体乘 2 倍的根因）；同一身份（usage 主键）重复出现只留 total 最大的那份（§1.3.1）；
#   - 四维口径：`prompt_tokens` → `input`、`completion_tokens` → `output`。Familiar 的 usage 表没有缓存维度，
#     所以 `cached_input` / `cache_write` / `reasoning` 一律 0，**不凭空编**（§1.3.4 估算轮不造假）；
#   - `user_texts` 只收 `role='user'` 的主对话原话（tool / system / `meta.hidden` 的合成提示词都不算），
#     ≤8 条、每条 ≤400 字；`turns` 同上，只数用户真人消息；
#   - 列名差异容错：先 `PRAGMA table_info` 探真实列名，每个字段都按「有这列就用，没有就退到别名 / 默认值」取值
#     （老库没有 usage.source / artifacts.deleted，写法差异也不会让整条源变空）；
#   - `artifacts` **仅计数**（契约 §6.3）：Session 里没有这个字段，要用的地方走本文件的 `artifact_counts()`。
from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import tzinfo
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..pricing import is_long_context
from .. import privacy
from .. import usage_parsers
from ..types import USER_TEXT_CAP, USER_TEXT_MAX, ProjectIdentity, Session, Usage, UsageEvidence
from . import common

log = logging.getLogger(__name__)

DEFAULT_SOURCE = "familiar"
DEFAULT_AGENT = "familiar"  # 契约 §2.1：agent 键 familiar → brand_id familiar
DB_NAME = "pam.db"  # Config.db_path 的同一份名字（数据目录规则在 conf.config，本文件不另立规则）
READ_ONLY_TIMEOUT_S = 5.0
USER_ROLE = "user"
ANNUAL_CONTROL_TOOL = "annual_report"
ANNUAL_CONTROL_ACTIONS = frozenset({"usage", "generate", "reangle", "restyle", "latest"})

# 列名换写的别名组（老库把正文写成 text / body、把 token 写成 input_tokens / output_tokens）：
# 表探测必须和 `_pick` 能读的列名是同一份名单，否则库里明明有数据，探表这一步就先把整条源判成「缺表」。
BODY_COLS = ("content", "text", "body")  # messages 正文
INPUT_COLS = ("prompt_tokens", "input_tokens", "prompt")  # usage 输入
OUTPUT_COLS = ("completion_tokens", "output_tokens", "completion")  # usage 输出

# 占位模型（§1.3.3）：`<synthetic>` / `synthetic` / `unknown` 的轮次是错误 / 合成消息，整轮跳过
# （切片与 usage 都不进）。名单只有一份 —— `common.PLACEHOLDER_MODELS`，判定走 `common.placeholder_model`。
# 空串**不在**名单里：usage 表里模型列留空的轮次（老库 / 未标注）照样有真 token，取会话主模型照记账，
# 会话级也没有就记 `model=""` 按未知模型 0 价 —— 按「空名 = 占位」丢掉就是静默丢账。

# 失败面：这些异常一律降级成「这条源今年没数据」，绝不往上抛。
# 刻意不写 `sqlite3.Error`（它就是 DatabaseError 的别名，吞错棘轮会按宽捕获计），也绝不写 Exception。
SQLITE_ERRORS = (sqlite3.DatabaseError, sqlite3.InterfaceError)
PARSE_ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RuntimeError,
                UnicodeError, LookupError, ArithmeticError, *SQLITE_ERRORS)


# ---------------------------------------------------------------- 对外入口


def parse(source, path: Path | str | None, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Familiar 的 pam.db → `list[Session]`（每条真实 session 一条）；任何脏情况都给 `[]`。

    与其它 handler 完全同签名（`source.id == "familiar"` / `source.agent == "familiar"`）。
    year / tz 是**事件时间**口径（usage.ts 与 messages.created_at 的本地年），跨年的行既不进四维、
    也不进 turns / user_texts，更不会留下切片。
    """
    try:
        return _parse_db(source, _db_path(path), year=year, tz=tz)
    except PARSE_ERRORS:
        log.debug("annual_report familiar 解析失败 path=%s", path, exc_info=True)
        return []


def parse_scoped(source, path: Path | str | None, *, year: int, tz: tzinfo | None = None,
                 exclude: dict[str, Any] | None = None) -> list[Session]:
    """年报内部入口：同 `parse`，并排除本轮触发消息及其后的用户文本。

    边界是易失的即时保护；触发消息上的持久用途标记由 `_talk` 单独识别，二者命中任一即可。
    usage 仍原样逐轮入账，历史会话和较早用户原话保留。
    """
    try:
        return _parse_db(source, _db_path(path), year=year, tz=tz, exclude=exclude)
    except PARSE_ERRORS:
        log.debug("annual_report familiar 限定范围解析失败 path=%s", path, exc_info=True)
        return []


def default_db_path() -> Path:
    """当前 Familiar 数据目录里的 pam.db 路径（数据目录规则直接复用现成实现，不在这里再写一份）。

    优先级：`pam.conf.config.resolve_data_dir()`（`PAM_HOME` 或 `~/.pam`，`Config.db_path` 就是它 +
    `pam.db`）→ `pam.conf.familiar_env.default_data_dir()`（同一表达式的轻量版，conf.config 导不进来时用）。
    """
    for resolve in (_conf_data_dir, _env_data_dir):
        root = resolve()
        if root is not None:
            return Path(root) / DB_NAME
    return Path("~/.pam").expanduser() / DB_NAME  # Familiar 的出厂默认（与 familiar_env.default_data_dir 同值）


def familiar_agent_db_path(home: Path | None = None) -> Path:
    """agent_sessions.db 的路径：给了数据目录就是 <home>/agent_sessions.db；没给按 Familiar 数据目录默认形状。"""
    if home is not None:
        h = Path(home)
        if (h / ".pam").is_dir() and h.name != ".pam":
            return h / ".pam" / "agent_sessions.db"
        return h / "agent_sessions.db"
    return default_db_path().with_name("agent_sessions.db")


def artifact_counts(path: Path | str | None = None, *, year: int, tz: tzinfo | None = None) -> dict[str, int]:
    """artifacts 表按 session 计数（契约 §6.3「artifacts 仅计数」的唯一出口）。

    Session 里没有产物字段，需要产物数量的下游从这里取，避免再开一次库；读不动就是 `{}`，不抛。
    """
    try:
        conn = _connect_ro(_db_path(path))
        if conn is None:
            return {}
        try:
            # 产物表必须自带 artifact_id：光凭 session_id 的话，sessions / messages 这些表都会冒充它（产物数拿会话行充数）。
            a_tab = _find_table(_tables(conn), ("artifacts",), "session_id", "artifact_id")
            if not a_tab:
                return {}
            y_start, y_end = common.year_window(year, tz)
            return _artifacts(conn, a_tab, y_start=y_start, y_end=y_end)
        finally:
            _close(conn)
    except PARSE_ERRORS:
        log.debug("annual_report familiar 产物计数失败 path=%s", path, exc_info=True)
        return {}


# ---------------------------------------------------------------- 路径 / 连接


def _db_path(path: Path | str | None) -> Path:
    """显式给的 path 优先（给目录就在里面找 pam.db）；没给才落到 Familiar 数据目录规则。"""
    if path is not None and str(path).strip():
        given = Path(path).expanduser()
        return given / DB_NAME if given.is_dir() else given
    return default_db_path()


def _conf_data_dir() -> Path | None:
    """`pam.conf.config.resolve_data_dir()`：Familiar 数据目录的唯一真相源（读不到返回 None，由调用方降级）。"""
    try:
        from ...conf.config import resolve_data_dir
    except ImportError:  # 只装了 annual_report 的裁剪包 / 单测环境：降级到轻量版
        log.debug("annual_report familiar 读不到 pam.conf.config", exc_info=True)
        return None
    try:
        return Path(resolve_data_dir())
    except PARSE_ERRORS:
        log.debug("annual_report familiar 数据目录解析失败", exc_info=True)
        return None


def _env_data_dir() -> Path | None:
    """`pam.conf.familiar_env.default_data_dir()`（与 resolve_data_dir 同值的轻量实现）。"""
    try:
        from ...conf.familiar_env import default_data_dir
    except ImportError:
        log.debug("annual_report familiar 读不到 pam.conf.familiar_env", exc_info=True)
        return None
    try:
        return Path(default_data_dir())
    except PARSE_ERRORS:
        log.debug("annual_report familiar 默认数据目录失败", exc_info=True)
        return None


def _connect_ro(db: Path) -> sqlite3.Connection | None:
    """只读打开（契约 §6.3 点名的 `file:...?mode=ro`）：不写库、不建表、不动 -wal / -shm。

    Familiar 的 pam.db 是活库（-wal 里可能有还没 checkpoint 的页），所以先按 `mode=ro` 开；
    个别 WAL 场景只读连接拿不到 -shm 会开不起来，此时退到 `immutable=1`（依然纯只读，只是读快照）。
    两条都失败 = 「这条源今年没数据」，返回 None 让调用方给 `[]`。
    """
    try:
        if not db.is_file():
            log.debug("annual_report familiar 库不存在：%s", db)
            return None
    except OSError:
        return None
    target = str(db.absolute()).replace("\\", "/")
    params = ("?mode=ro", "?mode=ro&immutable=1")
    for param in params:
        try:
            return sqlite3.connect(f"file:{quote(target, safe='/:')}{param}", uri=True, timeout=READ_ONLY_TIMEOUT_S)
        except SQLITE_ERRORS + (ValueError,) as exc:
            log.debug("annual_report familiar 只读打开失败 %s%s：%s", db, param, exc)
    return None


def _open_ro_checked(db: Path) -> tuple[sqlite3.Connection | None, bool]:
    """只读打开并把「库不存在」（空数据）与「库在但读不了」（失败）分开。返回 (conn, failed)。"""
    try:
        exists = Path(db).is_file()
    except OSError:
        return None, True
    if not exists:
        return None, False
    conn = _connect_ro(Path(db))
    if conn is None:
        return None, True
    try:
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except SQLITE_ERRORS:
        _close(conn)
        return None, True
    return conn, False


def _close(conn: sqlite3.Connection | None) -> None:
    """关连接（打不开时给的是 None，这里也不抛）。"""
    if conn is None:
        return
    try:
        conn.close()
    except SQLITE_ERRORS:
        log.debug("annual_report familiar 连接关闭失败", exc_info=True)


# ---------------------------------------------------------------- 表 / 列探测


def _q(name: str) -> str:
    """把表名 / 列名安全地包进双引号（名字来自 sqlite_master，仍然防一手内嵌引号）。"""
    return '"' + str(name).replace('"', '""') + '"'


def _tables(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """库里的表 → 真实列名（`PRAGMA table_info`）；坏库 / 加密库读不到就是空字典，不抛。"""
    out: dict[str, list[str]] = {}
    try:
        names = [str(row[0]) for row in conn.execute("select name from sqlite_master where type='table'")]
    except SQLITE_ERRORS:
        log.debug("annual_report familiar sqlite_master 读不出来", exc_info=True)
        return out
    for name in names:
        try:
            out[name] = [str(row[1]) for row in conn.execute(f"pragma table_info({_q(name)})")]
        except SQLITE_ERRORS:  # 视图 / 虚表 / 坏表：跳过这一个，不影响其它表
            log.debug("annual_report familiar 表结构读不出来 table=%s", name, exc_info=True)
    return out


def _find_table(tables: dict[str, list[str]], names: tuple[str, ...],
                *cols: str | tuple[str, ...]) -> str | None:
    """先按表名（大小写不敏感）找，再退回「列齐全」的第一个表；都没有给 None（→ 缺表 → `[]`）。

    `cols` 里每一项写一个列名，或写一个别名元组表示「这几个里**任意一个**在就算有」——探测要求与
    `_pick` 能读的别名必须同源（BODY_COLS / INPUT_COLS / OUTPUT_COLS），换过列名的老库才不会被误判成缺表。
    """
    def full(columns: list[str]) -> bool:
        have = {str(c).lower() for c in columns}
        for want in cols:
            alias = want if isinstance(want, (tuple, list, set, frozenset)) else (want,)
            if not any(str(c).lower() in have for c in alias):
                return False
        return True

    lower = {name.lower(): name for name in tables}
    for wanted in names:
        real = lower.get(wanted.lower())
        if real and full(tables[real]):
            return real
    for name, columns in tables.items():
        if full(columns):
            return name
    return None


def _rows(conn: sqlite3.Connection, sql: str) -> list[dict[str, Any]]:
    """执行一条只读查询 → `[{列名: 值}]`（pam.db 是聊天库，这几张表量级很小，整表取回来更好写容错逻辑）。"""
    cur = conn.execute(sql)
    names = [str(d[0]) for d in (cur.description or ())]
    return [dict(zip(names, row)) for row in cur]


def _pick(row: dict[str, Any], *names: str) -> Any:
    """按优先顺序取第一个**有值**的列：列名差异（新旧库改名）在这里退，调用点不用逐列写 if。"""
    for name in names:
        if name in row and row[name] is not None:
            return row[name]
    return None


def _epoch(row: dict[str, Any], *names: str) -> float | None:
    """时间列（epoch 秒 / ISO / 毫秒都认）→ epoch 秒；认不出给 None。"""
    return common.to_epoch(_pick(row, *names))


def _json(value: Any) -> dict:
    """库里存的 JSON 文本 → dict；不是 JSON / 是列表都给空 dict（脏值当没有）。"""
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", "replace")
    if not isinstance(value, str) or not value.strip():
        return {}
    try:
        got = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


# ---------------------------------------------------------------- 解析主体


@dataclass(frozen=True)
class _Meta:
    """sessions 表里这一条的时间轴（判年 / 时间轴兜底用）。"""

    created: float  # default-ok: 0=这一行没写时间，调用方按「判不出年」处理
    updated: float  # default-ok: 同上
    project_identity: ProjectIdentity | None = None


@dataclass(frozen=True)
class _Round:
    """一轮 API 回包：这一行自己的模型 + 增量用量 + 时间。"""

    ts: float
    model: str
    usage: Usage


@dataclass
class _Talk:
    """一个 session 本年内的对话侧记账（用户原话、轮次、时间轴）。"""

    texts: list[str] = field(default_factory=list)
    text_times: list[float] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    turns: int = 0
    times: list[float] = field(default_factory=list)


def _parse_db(source, db: Path, *, year: int, tz: tzinfo | None,
              exclude: dict[str, Any] | None = None) -> list[Session]:
    """整库扫描主体：探表 → 三张表各跑一遍 → 每条真实 session 收成一条 Session。"""
    conn = _connect_ro(db)
    if conn is None:
        return []
    try:
        tables = _tables(conn)
        s_tab = _find_table(tables, ("sessions",), "session_id")
        m_tab = _find_table(tables, ("messages",), "session_id", "role", BODY_COLS)
        u_tab = _find_table(tables, ("usage",), "session_id", INPUT_COLS, OUTPUT_COLS)
        # 列名兜底是给「表改名」用的，但光凭 session_id 一列几乎每张表都能冒充 sessions（messages / artifacts 都带它）：
        # 三张表必须是**三张不同的表**，否则宁可当缺表给 []（§6.3：绝不拿消息行伪造会话、拿会话行伪造 usage）。
        if not (s_tab and m_tab and u_tab) or len({s_tab, m_tab, u_tab}) != 3:
            log.debug("annual_report familiar 缺表（sessions/messages/usage 至少一张没对上）：%s", db)
            return []
        a_tab = _find_table(tables, ("artifacts",), "session_id", "artifact_id")
        y_start, y_end = common.year_window(year, tz)
        registry = _project_registry(conn, tables)
        meta = _session_meta(conn, s_tab, registry)
        rounds = _rounds(conn, u_tab, meta, y_start=y_start, y_end=y_end, exclude=exclude)
        talk = _talk(conn, m_tab, y_start=y_start, y_end=y_end, exclude=exclude)
        arts = _artifacts(conn, a_tab, y_start=y_start, y_end=y_end) if a_tab else {}
        # 骨架 = sessions 表（孤儿 usage / 消息不产生 Session：那条会话已经不在这份库里了）
        out: list[Session] = []
        for sid, info in meta.items():
            got, said = rounds.get(sid, []), talk.get(sid)
            if not got and said is None:
                # 本年这条 session 一条 usage、一条消息都没有：不算「当年有效 Session」（同 sqlite.py 的既有口径）
                continue
            out.append(_build(source, sid, info, got, said, arts.get(sid, 0)))
        log.debug("annual_report familiar 库=%s 年=%s：sessions 行 %d → Session %d（产物 %d 件）",
                  db, year, len(meta), len(out), sum(arts.values()))
        return out
    finally:
        _close(conn)


def _build(source, sid: str, info: _Meta, rounds: list[_Round], talk: _Talk | None,
           artifacts: int) -> Session:
    """一条 session → 一条 Session：逐轮 push_slice（usage 只由它累加，I1 靠这一条维持）。"""
    texts = list(talk.texts) if talk else []
    turns = talk.turns if talk else 0
    stamps = [rnd.ts for rnd in rounds] + (talk.times if talk else [])
    started, ended = common.span(stamps)
    if not started and not ended:  # 本年内没有任何带时间的行：退回会话自己的时间轴，别留 0
        started, ended = info.created, info.updated
    session = Session(
        source=str(getattr(source, "id", "") or DEFAULT_SOURCE),
        agent=str(getattr(source, "agent", "") or DEFAULT_AGENT),
        session_id=sid,
        # 一个库对应 N 条 session，把绝对路径写进每条 Session 只会到处散落本机目录：用「库名#会话」当稳定身份。
        path=f"{DB_NAME}#{sid}",
        started_at=started,
        ended_at=ended,
        usage=Usage(),  # 只由 push_slice 累加：I1（usage ≡ usage_of(slices)）靠这一条维持
        cwd="",  # Familiar 的 sessions 表不存 cwd（context 里也没有）：不猜，交给下游归 unknown
        project="",
        model=_main_model([rnd.model for rnd in rounds]),
        human=True,  # 契约 §6.3：这些就是用户在 Familiar 里真实跑出来的 session
        estimated=False,  # usage 表就是真实账单；没有 usage 行也不拿文本估额度（§1.3.4）
        turns=turns,
        user_texts=texts,
        user_times=tuple(talk.text_times) if talk else (),
        service_tier="",  # Familiar 库没有 service_tier 维度：留空 = 标准档，不编造
        long_context=False,  # §1.3.2：逐轮判定已下沉到切片，整场不再有一个 long_context 结论
        project_identity=info.project_identity,
        project_identity_provenance=(info.project_identity.provenance if info.project_identity is not None else None),
    )
    if talk is not None:
        # 不扩公共 Session 结构（types.py 属另一包）；仅内存交给 census 做事件计数。
        session._user_event_ids = tuple(talk.events)
    for rnd in rounds:
        # 这一轮自己有模型名就用它；空名取会话主模型；会话级也没有 → ""（未知模型 0 价，token 照记不丢）
        name = common.billing_model(rnd.model, session.model)
        if name is None:  # 显式占位：整轮不记账（上游 `_round_model` 已挡过，这里收尾再兜一次）
            continue
        session.push_slice(rnd.usage, model=name, service_tier="", long_context=_long_context(name, rnd.usage))
    if artifacts:
        log.debug("annual_report familiar session=%s 产物 %d 件（仅计数，不进 Session）", sid, artifacts)
    return session


# ---------------------------------------------------------------- sessions


def _project_registry(conn: sqlite3.Connection, tables: dict[str, list[str]]) -> dict[str, str]:
    """Familiar 自己的项目注册表（pam.db.projects）→ project_id: name；软删除 / 空名不算。

    这张表是 `.familiar/project.json` 的投影，是产品级显式注册；`history_projects` 只是模型归纳，
    不在这里读，也永远不会被拿来做项目身份。
    """
    table = _find_table(tables, ("projects",), ("project_id", "id"), ("name",))
    if table is None:
        return {}
    cols = {str(c).lower() for c in tables[table]}
    out: dict[str, str] = {}
    for row in _rows(conn, f"SELECT * FROM {_q(table)}"):
        pid = str(_pick(row, "project_id", "id") or "").strip()
        name = str(_pick(row, "name") or "").strip()
        if "status" in cols and str(_pick(row, "status") or "active").strip().lower() not in ("", "active"):
            continue
        if "deleted_at" in cols and _pick(row, "deleted_at") not in (None, "", 0):
            continue
        if pid and name:
            out[pid] = name
    return out


def _session_meta(conn: sqlite3.Connection, table: str, registry: dict[str, str] | None = None) -> dict[str, _Meta]:
    """`session_id → 时间轴`；同一 id 重复出现只认第一条（真库里 session_id 是主键）。"""
    out: dict[str, _Meta] = {}
    names = registry or {}
    for row in _rows(conn, f"SELECT * FROM {_q(table)}"):
        sid = str(_pick(row, "session_id", "sessionId", "id") or "").strip()
        if not sid or sid in out:
            continue
        context = _json(_pick(row, "context"))
        project_id = str(context.get("project_id") or "").strip()
        identity = None
        if project_id and project_id in names:
            identity = common.make_project_identity(
                f"pam.project:{project_id}", names[project_id], kind="product_registry",
                source="familiar.projects", field="sessions.context.project_id", record_id=project_id)
        elif context:
            identity = common.project_identity_from_metadata(context, source="familiar", field_prefix="sessions.context")
        out[sid] = _Meta(created=_epoch(row, "created_at", "started_at", "created") or 0.0,
                         updated=_epoch(row, "updated_at", "ended_at", "updated") or 0.0,
                         project_identity=identity)
    return out


# ---------------------------------------------------------------- usage（逐轮切片）


def _row_usage(row: dict[str, Any]) -> tuple[Usage, UsageEvidence]:
    """逐行口径优先走 `usage_parsers.familiar_usage`；换过列名的老库（无原列）退回保守解析，旧库无新列不造假。"""
    got = usage_parsers.familiar_usage(row)
    if isinstance(got, tuple) and len(got) == 2 and isinstance(got[0], Usage):
        evidence = got[1] if isinstance(got[1], UsageEvidence) else got[0].evidence
        return (Usage(input=got[0].input, cached_input=got[0].cached_input, cache_write=got[0].cache_write,
                      output=got[0].output, reasoning=got[0].reasoning, evidence=evidence), evidence)
    usage = Usage(
        input=common.as_count(_pick(row, "prompt_tokens", "input_tokens", "prompt")),
        output=common.as_count(_pick(row, "completion_tokens", "output_tokens", "completion")),
        evidence=UsageEvidence(
            parser="familiar",
            reported=tuple(dim for dim, keys in (
                ("input", INPUT_COLS),
                ("output", OUTPUT_COLS),
            ) if any(row.get(key) is not None for key in keys)),
        ),
    )
    return usage, usage.evidence


def _rounds(conn: sqlite3.Connection, table: str, meta: dict[str, _Meta], *,
            y_start: float, y_end: float, exclude: dict[str, Any] | None = None) -> dict[str, list[_Round]]:
    """usage 表 → 每条 session 的轮次列表（按时间升序），同身份重复行只留 total 最大的那份（§1.3.1）。"""
    best: dict[str, dict[str, _Round]] = {}
    dropped_placeholder = dropped_year = no_time = 0
    for row in _rows(conn, f"SELECT * FROM {_q(table)}"):
        sid = str(_pick(row, "session_id", "sessionId") or "").strip()
        if not sid:
            continue
        model = _round_model(_pick(row, "model", "model_id", "model_name"))
        if model is None:  # §1.3.3：**显式占位**（`<synthetic>` / `synthetic` / `unknown`）整轮不记账
            dropped_placeholder += 1
            continue
        ts = _epoch(row, "ts", "created_at", "at", "timestamp", "time")
        if ts is None:
            # 行内没时间：用会话 created_at 判年（只补时间、不伪造用量）；两者都缺就是判不出年，丢这一轮
            ts = (meta.get(sid).created if meta.get(sid) else 0.0) or None
            if ts is None:
                no_time += 1
                continue
        if not (y_start <= ts < y_end):
            dropped_year += 1
            continue
        boundary = exclude if isinstance(exclude, dict) else {}
        captured_at = boundary.get("captured_at")
        if (sid == str(boundary.get("session_id") or "")
                and isinstance(captured_at, (int, float)) and not isinstance(captured_at, bool)
                and ts > float(captured_at)):
            # 本轮工具调用受理后新记的模型轮次不属于这次快照；不删库，受理前的真实费用照常入账。
            continue
        usage, _evidence = _row_usage(row)
        _keep_round(best.setdefault(sid, {}), _round_key(row, ts, model, usage),
                    _Round(ts=ts, model=model, usage=usage))
    if dropped_placeholder or dropped_year or no_time:
        log.debug("annual_report familiar usage 逐轮过滤：占位模型 %d、非本年 %d、判不出时间 %d",
                  dropped_placeholder, dropped_year, no_time)
    return {sid: sorted(rows.values(), key=lambda rnd: rnd.ts) for sid, rows in best.items()}


def _round_key(row: dict[str, Any], ts: float, model: str, usage: Usage) -> str:
    """这一行的轮次身份：usage 主键 → 「时间 + 模型 + 两个 token 数」（§1.3.1 去重口径在 SQLite 上的等价写法）。"""
    rid = _pick(row, "id", "usage_id", "row_id", "seq")
    if rid not in (None, ""):
        return f"uid:{rid}"
    return f"t:{int(ts)}:{model}:{usage.input}:{usage.output}"


def _keep_round(target: dict[str, _Round], key: str, fresh: _Round) -> None:
    """同一身份的多行只留**最终 / 最大**那份 usage：total 更大就换掉，并列取后出现的一行。"""
    prev = target.get(key)
    if prev is None or fresh.usage.total >= prev.usage.total:
        target[key] = fresh


def _real_model(value: Any) -> str:
    """**会话主模型候选**用的模型名；占位 / 空名返回 ""（§8.2：占位名与空名都不许当主模型）。"""
    name = str(value or "").strip()
    return "" if not name or common.placeholder_model(name) else name


def _round_model(value: Any) -> str | None:
    """usage 表里这一轮**自己报**的模型名（原样，可能是空串）；`None` = 显式占位，整轮不记账。

    空名不是占位：它表示「这一轮没记模型名」，收尾时取会话主模型（`common.billing_model` 那条路径）。
    """
    name = str(value or "").strip()
    return None if common.placeholder_model(name) else name


def _main_model(models: list[str]) -> str:
    """主模型：出现次数最多的真实模型；平票取先出现的；一个都没有给 ""（下游归 unknown、按 0 价）。"""
    counts: dict[str, int] = {}
    for name in models:
        if name:
            counts[name] = counts.get(name, 0) + 1
    best, best_n = "", 0
    for name, n in counts.items():
        if n > best_n:
            best, best_n = name, n
    return best


def _long_context(model: str, usage: Usage) -> bool:
    """这一轮是否按长上下文计价：阈值与判定全走 `pricing.is_long_context`，解析层不自己写数字。

    价目快照缺失 / 覆盖文件坏掉时可能抛：降级成「不是长上下文」并记 debug，只影响这一片的档位，
    不许因为一次查价把整份会话的切片全丢掉（I6）。
    """
    try:
        return is_long_context(model, usage)
    except PARSE_ERRORS:
        log.debug("annual_report familiar 长上下文判定失败 model=%r", model, exc_info=True)
        return False


# ---------------------------------------------------------------- messages（用户原话 / 轮次 / 时间轴）


def _control_meta(meta: dict) -> bool:
    """可靠的宿主/控制元数据：隐藏、系统/工具/派单来源、已持久化的年报控制输入。"""
    if meta.get("hidden") or meta.get(privacy.REPORT_CONTROL_META_KEY):
        return True
    origin = str(meta.get("origin") or "").strip().lower()
    if origin in {"system", "tool", "subagent", "workflow"}:
        return True
    inp = meta.get("input") if isinstance(meta.get("input"), dict) else {}
    if str(inp.get("origin") or "").strip().lower() in {"system", "tool", "subagent"}:
        return True
    return bool(meta.get("runtime") and meta.get("kind") in {"tool_result", "system"} )


def _json_value(value: Any) -> Any:
    """tool_calls / arguments 的 JSON 列 → 原生值；坏行按没有，不打断整库解析。"""
    if isinstance(value, (list, dict)):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", "replace")
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _is_annual_control_call(raw: Any) -> bool:
    """这条持久 tool_calls 是否真的调用了年报控制动作（不是普通聊天或 tool_search.load）。"""
    calls = _json_value(raw)
    if isinstance(calls, dict):
        calls = calls.get("tool_calls") if isinstance(calls.get("tool_calls"), list) else [calls]
    if not isinstance(calls, list):
        return False
    for call in calls:
        if not isinstance(call, dict):
            continue
        fn = call.get("function") if isinstance(call.get("function"), dict) else call
        if str(fn.get("name") or call.get("name") or "").strip() != ANNUAL_CONTROL_TOOL:
            continue
        args = fn.get("arguments", fn.get("input", call.get("arguments", call.get("input"))))
        args = _json_value(args)
        if not isinstance(args, dict):
            continue
        action = str(args.get("action") or "").strip().lower()
        if action in ANNUAL_CONTROL_ACTIONS:
            return True
    return False


def _inferred_control_ids(conn: sqlite3.Connection, table: str, rows: list[dict[str, Any]]) -> set[str]:
    """从旧库持久轨迹还原年报控制轮的用户消息事件键（不靠正文关键词、不改库）。

    优先 assistant 消息的 `reply_to` 精确映射同会话 user；缺失/旧格式时，先找 `turns`
    （input_message_id + created_at..settled_at）覆盖该 assistant 的回合，再退回同会话
    最近前置可见 user。`tool_search.load` 组、普通聊天、无 annual_report 有效 action 都不标。
    """
    tables = _tables(conn)
    mcols = {str(name).lower() for name in tables.get(table, ())}
    if "tool_calls" not in mcols or "role" not in mcols or "session_id" not in mcols:
        return set()  # 旧库缺维护列：没有可靠历史关联，不猜正文
    users: dict[tuple[str, str], dict[str, Any]] = {}
    visible_users: dict[str, list[tuple[float, str]]] = {}
    for row in rows:
        if str(_pick(row, "role", "kind") or "").strip().lower() != USER_ROLE:
            continue
        sid = str(_pick(row, "session_id", "sessionId") or "").strip()
        mid = str(_pick(row, "message_id", "id", "msg_id") or "").strip()
        ts = _epoch(row, "created_at", "ts", "at", "time")
        if not sid or not mid or ts is None:
            continue
        users[(sid, mid)] = row
        if not bool(_json(_pick(row, "meta", "metadata")).get("hidden")):
            visible_users.setdefault(sid, []).append((ts, mid))
    if not users:
        return set()

    turns_by_sid: dict[str, list[tuple[float, float | None, str]]] = {}
    t_tab = next((name for name in tables if name.lower() == "turns"), None)
    if t_tab is not None:
        tcols = {str(name).lower() for name in tables[t_tab]}
        if {"session_id", "input_message_id", "created_at"} <= tcols:
            for turn in _rows(conn, f"SELECT * FROM {_q(t_tab)}"):
                sid = str(_pick(turn, "session_id") or "").strip()
                mid = str(_pick(turn, "input_message_id") or "").strip()
                created = _epoch(turn, "created_at")
                if not sid or not mid or created is None or (sid, mid) not in users:
                    continue
                settled_raw = _pick(turn, "settled_at")
                settled = _epoch(turn, "settled_at") if settled_raw is not None else None
                turns_by_sid.setdefault(sid, []).append((created, settled, mid))

    found: set[str] = set()
    for row in rows:
        if str(_pick(row, "role", "kind") or "").strip().lower() != "assistant":
            continue
        if not _is_annual_control_call(_pick(row, "tool_calls")):
            continue
        sid = str(_pick(row, "session_id", "sessionId") or "").strip()
        at = _epoch(row, "created_at", "ts", "at", "time")
        reply_to = str(_pick(row, "reply_to") or "").strip()
        if reply_to:
            # 持久 reply_to 非空但指向已删除/不存在的 user：关联明确悬空，停止时间猜测，
            # 不把同会话普通历史误标成旧控制轮。
            if not sid or users.get((sid, reply_to)) is None:
                continue
            target_mid = reply_to
        else:
            target_mid = ""
        if not reply_to and sid and at is not None:
            matches = [item for item in turns_by_sid.get(sid, ())
                       if item[0] <= at and item[1] is not None and at <= item[1]]
            if matches:
                _created, _settled, turn_mid = max(matches, key=lambda item: (item[0], item[1] or float("-inf")))
                if (sid, turn_mid) in users:
                    target_mid = turn_mid
        if not reply_to and not target_mid and sid and at is not None:
            before = [(ts, mid) for ts, mid in visible_users.get(sid, ()) if ts <= at]
            if before:
                target_mid = max(before, key=lambda item: item[0])[1]
        if target_mid and (sid, target_mid) in users:
            target_row = users[(sid, target_mid)]
            target_ts = _epoch(target_row, "created_at", "ts", "at", "time")
            found.add(_msg_key(target_row, target_ts or 0.0, sid))
    return found


def _talk(conn: sqlite3.Connection, table: str, *, y_start: float, y_end: float,
          exclude: dict[str, Any] | None = None) -> dict[str, _Talk]:
    """messages 表 → 每条 session 的用户原话与时间轴：只有合格的 `role='user'` 历史才算原话。"""
    out: dict[str, _Talk] = {}
    seen: set[str] = set()
    rows = _rows(conn, f"SELECT * FROM {_q(table)}")
    boundary = exclude if isinstance(exclude, dict) else {}
    bound_sid = str(boundary.get("session_id") or "").strip()
    bound_mid = str(boundary.get("user_mid") or "").strip()
    inferred_control = _inferred_control_ids(conn, table, rows)
    trigger_ts: float | None = None
    if bound_sid and bound_mid:
        for candidate in rows:
            if str(_pick(candidate, "message_id", "id", "msg_id") or "").strip() != bound_mid:
                continue
            if str(_pick(candidate, "session_id", "sessionId") or "").strip() != bound_sid:
                continue
            if str(_pick(candidate, "role", "kind") or "").strip().lower() != USER_ROLE:
                continue
            trigger_ts = _epoch(candidate, "created_at", "ts", "at", "time")
            if trigger_ts is not None:
                break
    for row in rows:
        sid = str(_pick(row, "session_id", "sessionId") or "").strip()
        if not sid:
            continue
        ts = _epoch(row, "created_at", "ts", "at", "time")
        if ts is None or not (y_start <= ts < y_end):
            continue  # 本年之外的行：不进 turns、不进 user_texts、不进时间轴
        slot = out.setdefault(sid, _Talk())
        slot.times.append(ts)
        if str(_pick(row, "role", "kind") or "").strip().lower() != USER_ROLE:
            continue  # assistant 行只贡献时间轴；tool / system 行一条都不算
        meta = _json(_pick(row, "meta", "metadata"))
        key = _msg_key(row, ts, sid)
        mid = str(_pick(row, "message_id", "id", "msg_id") or "").strip()
        if key in inferred_control:
            continue  # 早期记录未写 meta 标记，但持久 tool_calls 证明这条 user 消息触发了年报控制动作
        if _control_meta(meta):
            continue
        if bound_sid and sid == bound_sid:
            # 只有 (sid, mid) 真实匹配且时间可解析，才允许按事件时间保留该会话更早的历史。
            # 行缺失（例如只读快照看不到未 checkpoint 的 WAL）或时间不可解析时保守停掉整会话引文，
            # 不猜测最近一句；使用量与消息时间轴仍保留。
            if not bound_mid or trigger_ts is None or (mid and mid == bound_mid) or key == f"mid:{bound_mid}":
                continue
            if ts >= trigger_ts:
                continue
        if key in seen:
            continue
        text = common.text_of(_pick(row, "content", "text", "body"))
        # 先作来源结构过滤，再清掉宿主包装标签后复核：`<system-reminder>` 包着用户自己的正文时
        # 保留正文；只剩省略号/占位/派单模板的整条不能计轮次或进采样截断。
        if privacy.is_non_evidence_text(text):
            cleaned_try = common.clean_text(text)
            if not cleaned_try or privacy.is_non_evidence_text(cleaned_try):
                continue
        else:
            cleaned_try = ""
        seen.add(key)
        slot.turns += 1
        if len(slot.texts) < USER_TEXT_MAX:  # 只清洗前 8 条：后面的只数轮次
            cleaned = cleaned_try or common.clean_text(text)
            if cleaned and not privacy.is_non_evidence_text(cleaned):
                slot.texts.append(cleaned[:USER_TEXT_CAP])
                slot.text_times.append(ts)
                slot.events.append(key)
    return out


def _msg_key(row: dict[str, Any], ts: float, sid: str) -> str:
    """一条用户消息的身份：message_id → 「会话 + 时间 + 正文前缀」（缺主键的老库也不虚增 turns）。"""
    mid = str(_pick(row, "message_id", "id", "msg_id") or "").strip()
    if mid:
        return f"mid:{mid}"
    head = str(_pick(row, "content", "text", "body") or "").strip()[:64]
    return f"m:{sid}:{int(ts)}:{head}"


# ---------------------------------------------------------------- artifacts（仅计数）


def _artifacts(conn: sqlite3.Connection, table: str, *, y_start: float, y_end: float) -> dict[str, int]:
    """artifacts 表 → 每条 session 的本年产物件数（已删的不算；老库没有 deleted 列就全算）。"""
    out: dict[str, int] = {}
    for row in _rows(conn, f"SELECT * FROM {_q(table)}"):
        sid = str(_pick(row, "session_id", "sessionId") or "").strip()
        if not sid or _deleted(_pick(row, "deleted", "deleted_at", "archived")):
            continue
        ts = _epoch(row, "created_at", "ts", "at")
        if ts is None or not (y_start <= ts < y_end):
            continue
        out[sid] = out.get(sid, 0) + 1
    return out


def _deleted(value: Any) -> bool:
    """删除标记：1 / True / "1" / 非空时间戳都算已删；0 / None / False / "" 算没删。"""
    if value is None or isinstance(value, bool):
        return bool(value)
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() not in ("", "0", "false", "none")


# 远端水位和观察必须来自同一个只读快照。只有 node: 水位证明会话来自其它设备。
@dataclass
class _Remote:
    session: Session
    state: dict
    paths: set[str] = field(default_factory=set)
    project: tuple = ()
    intents: list = field(default_factory=list)
    observed: bool = False
    multiple_files: bool = False
    fallback: bool = False
    extra_rounds: list[tuple[str, list]] = field(default_factory=list)

    def touch(self, ts: float, start: float, end: float) -> None:
        if start <= ts < end:
            s = self.session
            s.started_at = min(s.started_at or ts, ts)
            s.ended_at = max(s.ended_at, ts)


def _remote_usage(item: _Remote, rounds: list, start: float, end: float) -> None:
    from .jsonl_generic import Ledger, main_model
    s = item.session
    ledger = Ledger(source=s.source, agent=s.agent, path=s.path, session_id=s.session_id)
    batches: list[tuple[str, list]] = [("", rounds)]
    for idx, (_path, sibling_rounds) in enumerate(item.extra_rounds, 1):
        if isinstance(sibling_rounds, list) and sibling_rounds:
            batches.append((f"f{idx}:", sibling_rounds))
    for prefix, batch in batches:
        for row in batch:
            if not isinstance(row, list) or len(row) != 4:
                continue
            ts, key, model, data = row
            if not isinstance(ts, (float, int)) or not start <= ts < end or not isinstance(model, str) or not isinstance(key, str):
                continue
            # Claude 的 key 是 message.id:requestId（跨父会话与 subagent 天然全局唯一且流式可合并）；
            # Codex 等其他源同 sid 多份 rollout 文件的轮次 key 可能都是 turn-0/1，按文件序号加前缀防覆盖。
            scoped_key = key if (not prefix or s.agent == "claude") else f"{prefix}{key}"
            usage = None
            if (isinstance(data, list) and len(data) == 8 and all(type(n) is int and n >= 0 for n in data[:5])
                    and isinstance(data[5], list) and isinstance(data[6], list)):
                raw_input = data[7] if type(data[7]) is int and data[7] >= 0 else None
                evidence = UsageEvidence(parser=s.agent, reported=tuple(data[5]), derived=tuple(data[6]),
                                         cache_in_input=(s.agent == "workbuddy"), raw_input=raw_input)
                usage = Usage(*data[:5], evidence=evidence)
                ledger.receipt_times.setdefault(scoped_key, ts)
                item.touch(ts, start, end)
            ledger.note_model(model)
            ledger.observe_assistant(key=scoped_key, model=model, usage=usage)
    s.model = main_model(ledger._models) or s.model
    s.usage_missing = len(ledger._missing_rounds)
    # 不走 Ledger.session() 的正文估算分支。
    ledger._push_rounds(s)


def _remote_body(conn: sqlite3.Connection, oid: str, *, body_table: str = "observation_bodies") -> str:
    try:
        row = conn.execute(f"SELECT text FROM {body_table} WHERE obs_id=?", (oid,)).fetchone()
    except sqlite3.DatabaseError:
        row = None
    return str(row[0] or "") if row else ""


def _finish_remote(conn: sqlite3.Connection, item: _Remote, start: float, end: float, *, body_table: str = "observation_bodies") -> Session | None:
    from ...agent_ingest.sources import NAMES
    s, state = item.session, item.state
    if not item.observed or s.privacy_blocked:
        return None
    summary = {}
    fields = {}
    if item.project:
        _, oid, summary = item.project
        for line in _remote_body(conn, oid, body_table=body_table).splitlines():
            name, _, value = line.partition("：")
            fields.setdefault(name, value.strip())
    first, last = (common.to_epoch(state.get(k) or summary.get(k)) or 0 for k in ("first_ts", "last_ts"))
    for ts in (first, last):
        item.touch(ts, start, end)
    s.model = str(summary.get("model") or fields.get("模型") or state.get("model") or "")
    rounds = state.get("usage_rounds") or summary.get("usage_rounds") or []
    has_rounds = (isinstance(rounds, list) and bool(rounds)) or any(
        isinstance(sr, list) and bool(sr) for _, sr in item.extra_rounds
    )
    aggregate = summary.get("usage") or state.get("usage_summary")
    if has_rounds:
        _remote_usage(item, rounds if isinstance(rounds, list) else [], start, end)
    elif isinstance(aggregate, dict) and start <= first <= last < end:
        # 只有整场汇总时不分摊到跨年会话，也不根据累计值猜测长上下文。
        dims = ("input", "cached_input", "cache_write", "output", "reasoning")
        values = {k: aggregate[k] for k in dims if type(aggregate.get(k)) is int and aggregate[k] >= 0}
        if values and not aggregate.get("estimated"):
            evidence = UsageEvidence(parser="agent_ingest.remote",
                reported=tuple(aggregate.get("reported", [k for k in values if k != "reasoning"])),
                derived=tuple(aggregate.get("derived", ())), cache_in_input=bool(aggregate.get("cache_in_input")))
            usage = Usage(**values, evidence=evidence)
            if usage.total:
                s.usage = usage
            else:
                s.push_slice(usage)
    if not s.started_at:
        return None
    s.activity_cwds = tuple(sorted(item.paths))
    s.turns = len(item.intents)
    if not s.turns and start <= first <= last < end and item.project and start <= item.project[0] < end:
        count = str(summary.get("turns", fields.get("用户回合", "")))
        if count.isdecimal() and len(count) < 10:
            s.turns = int(count)
    for ts, oid, texts in sorted(item.intents):
        if len(s.user_texts) >= USER_TEXT_MAX:
            break
        if not isinstance(texts, list):
            body = _remote_body(conn, oid, body_table=body_table)
            header, sep, rest = body.partition("\n\n")
            if sep and header.startswith(f"{NAMES.get(s.agent, s.agent)} · ") and header.endswith(f" · 会话 {s.session_id}"):  # annual-words: ignore 解析历史入库正文头
                body = rest
            texts = [body]
        for raw in texts:
            if isinstance(raw, str) and len(s.user_texts) < USER_TEXT_MAX and (text := common.clean_text(raw).strip()):
                s.user_texts.append(text[:USER_TEXT_CAP])
                s.user_times += (ts,)
    return s


REMOTE_READ_ERROR = "!read_error"


@dataclass(frozen=True)
class RemoteSnapshot:
    """远端会话与水位必须来自同一只读快照：读失败是显式状态，不伪装成空数据。"""

    sessions: list[Session] = field(default_factory=list)
    watermark: str = ""
    read_failed: bool = False
    error: str = ""

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def __getitem__(self, key: str) -> Any:
        try:
            return getattr(self, key)
        except AttributeError as exc:
            raise KeyError(key) from exc


def load_remote_sessions(db: Path, *, year: int, tz: tzinfo | None, disabled: frozenset[str],
                         device_off: frozenset[tuple[str, str]], local: set[tuple[str, str]],
                         skip_device_sources: frozenset[tuple[str, str]] = frozenset(),
                         agent_db: Path | None = None,
                         _conn: sqlite3.Connection | None = None,
                         _aconn: sqlite3.Connection | None = None) -> list[Session]:
    from ...agent_ingest import agent_of, source_id
    from ...agent_ingest.remote import session_of
    from ...agent_ingest.sources import BY_ID
    from ...ingest import DEVICE_OFF_KV
    from ..familiar_context import device_switches

    agent_path = Path(agent_db) if agent_db is not None else Path(db).with_name("agent_sessions.db")
    if _conn is None:
        managed = True
        conn = _connect_ro(db)
        if conn is None:
            return []
        aconn = _connect_ro(agent_path) if agent_path.is_file() and agent_path.resolve() != Path(db).resolve() else None
    else:
        managed = False
        conn = _conn
        aconn = _aconn
    try:
        if managed:
            conn.execute("BEGIN")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        atables = {r[0] for r in aconn.execute("SELECT name FROM sqlite_master WHERE type='table'")} if aconn is not None else set()
        split = bool(aconn is not None and {"agent_ingest_files", "agent_observations", "agent_observation_bodies"} <= atables)
        if split:
            src_conn = aconn
            files_table, obs_table, body_table, sources_table = "agent_ingest_files", "agent_observations", "agent_observation_bodies", "agent_ingest_sources"
            if managed:
                try:
                    aconn.execute("BEGIN")
                except sqlite3.OperationalError:
                    pass
        else:
            src_conn = conn
            files_table, obs_table, body_table, sources_table = "agent_ingest_files", "observations", "observation_bodies", "ingest_sources"
            if not {"agent_ingest_files", "observations", "observation_bodies"} <= tables:
                return []
        # 独立 --home 没有宿主 ctx，仍须遵守该库的显式关闭项。
        if "kv" in tables:
            row = conn.execute("SELECT value FROM kv WHERE key=?", (DEVICE_OFF_KV,)).fetchone()
            if row:
                device_off = device_off.union(device_switches(row[0]))
        disabled_set = set(disabled)
        if sources_table in (atables if split else tables):
            disabled_set |= {agent_of(r[0]) for r in src_conn.execute(
                f"SELECT source FROM {sources_table} WHERE read_enabled=0 AND source GLOB 'agent.*'")}
        if not split and "ingest_sources" in tables:
            disabled_set |= {agent_of(r[0]) for r in conn.execute(
                "SELECT source FROM ingest_sources WHERE read_enabled=0 AND source GLOB 'agent.*'")}
        disabled = frozenset(disabled_set)
        start, end = common.year_window(year, tz)
        candidates: dict[tuple[str, str], _Remote] = {}
        for path, parser, agent, raw, observed_count in src_conn.execute(
                f"SELECT path,source_id,agent,state,observations FROM {files_table} "
                "WHERE path >= 'node:' AND path < 'node;' AND (observations > 0 OR "
                "(json_valid(state) AND json_type(state, '$.usage_rounds') = 'array' "
                "AND json_array_length(state, '$.usage_rounds') > 0)) ORDER BY updated_at DESC,path"):
            device, _, original = path[5:].partition(":")
            if not device or not original or parser not in BY_ID or BY_ID[parser].agent != agent:
                continue
            if parser in disabled or agent in disabled or (parser, device) in device_off:
                continue
            if (device, parser) in skip_device_sources or (device, agent) in skip_device_sources:
                continue
            state = _json(raw)
            state_sid = str(state.get("sid") or "").strip()
            sid = str(state_sid or session_of(original)).strip()
            if not sid or (agent, sid) in local:
                continue
            key = (source_id(f"agent:{agent}"), sid)
            rounds = state.get("usage_rounds")
            first = common.to_epoch(state.get("first_ts")) or 0.0
            last = common.to_epoch(state.get("last_ts")) or 0.0
            if key in candidates:
                winner = candidates[key]
                if winner.session.path.startswith(f"node:{device}:"):
                    winner.multiple_files = True
                    # 同设备同 sid 的其它文件（Codex 分叉/恢复 rollout、Claude 分片与 subagents/*.jsonl）：
                    # 不再直接 continue 丢弃，合并其 usage_rounds 与时间范围，同时严格遵守隐私屏蔽。
                    if state.get("masked_session_file") or state.get("paths_redacted"):
                        continue
                    if isinstance(rounds, list) and rounds:
                        winner.extra_rounds.append((original, rounds))
                        if first and (not winner.state.get("first_ts") or first < (common.to_epoch(winner.state.get("first_ts")) or first)):
                            winner.state["first_ts"] = first
                        if last and last > (common.to_epoch(winner.state.get("last_ts")) or 0.0):
                            winner.state["last_ts"] = last
                        if start <= (first or start) and (last or start) < end:
                            winner.fallback = True
                        for field_name in ("cwd",):
                            val = state.get(field_name)
                            if isinstance(val, str) and val:
                                winner.paths.add(val)
                        for field_name in ("privacy_files", "files"):
                            values = state.get(field_name)
                            if isinstance(values, list):
                                winner.paths.update(x for x in values if isinstance(x, str) and x)
                continue
            is_subagent_file = "/subagents/" in original.replace("\\", "/") or bool(state.get("subagent_file"))
            session = Session(parser, agent, sid, path, 0, 0, cwd=str(state.get("cwd") or ""),
                              human=(not is_subagent_file and not state.get("parent")
                                     and state.get("spawned") not in ("sdk", "exec", "codex_exec")))
            # pending、title 和工具输出可能很大，也不应当作原话保存。
            kept = {k: state[k] for k in ("first_ts", "last_ts", "model", "usage_rounds", "usage_summary") if k in state}
            item = _Remote(session, kept, {session.cwd})
            has_year_rounds = isinstance(rounds, list) and any(
                isinstance(r, list) and len(r) == 4 and isinstance(r[0], (int, float)) and start <= r[0] < end
                for r in rounds
            )
            if ((state_sid or is_subagent_file)
                    and ((first and last and start <= first <= last < end) or has_year_rounds)
                    and (int(observed_count or 0) > 0 or (isinstance(rounds, list) and bool(rounds)))):
                # 老节点的旧 observation 可能没有 privacy_session 实体，subagents/ 仅用量文件也没有 observation：
                # 以水位行自身的会话状态入账，但仍遵守来源/设备开关、本机优先与下面的隐私路径过滤。
                item.fallback = True
                if state.get("masked_session_file") or state.get("paths_redacted"):
                    session.privacy_blocked = True
                for field_name in ("privacy_files", "files"):
                    values = state.get(field_name)
                    if isinstance(values, list):
                        item.paths.update(x for x in values if isinstance(x, str) and x)
            candidates[key] = item
        if not candidates:
            return []
        # agent_turn 也含用户文字，SQL 层就排除未获授权的来源和设备。
        allowed = sorted({(source, item.session.path.split(":", 2)[1]) for (source, _), item in candidates.items()})
        marks = ",".join("(?,?)" for _ in allowed)
        params = [field_val for pair in allowed for field_val in pair]
        rows = src_conn.execute(f"""SELECT source,device_id,kind,observed_at,id,entities FROM {obs_table}
            WHERE (source,device_id) IN (VALUES {marks}) AND (kind='agent.project' OR
            (kind IN ('agent.intent','agent.transcript') AND observed_at>=? AND observed_at<?))""", (*params, start, end))
        unidentified: dict[tuple[str, str], int] = {}
        for source, device, kind, ts, oid, raw in rows:
            entities = _json_value(raw)
            if not isinstance(entities, list):
                continue
            by_type = {e['type']: e for e in entities if isinstance(e, dict) and isinstance(e.get('type'), str)}
            meta = by_type.get('privacy_session') if isinstance(by_type.get('privacy_session'), dict) else {}
            sid_obs = str(meta.get("sid") or "").strip()
            if not sid_obs:
                # 旧 observation 没有 privacy_session，退到会话摘要实体自带的会话号。
                for entity_name in ("agent_session", "agent_turn"):
                    entity = by_type.get(entity_name)
                    if isinstance(entity, dict) and entity.get("value"):
                        sid_obs = str(entity["value"]).strip()
                        break
            if not sid_obs and not meta:
                unidentified[(source, device)] = unidentified.get((source, device), 0) + 1
            item = candidates.get((source, sid_obs))
            if not item or not item.session.path.startswith(f"node:{device}:") or not isinstance(ts, (float, int)):
                continue
            if meta:
                if (not meta.get("session_file")
                        or meta.get("device_id") not in (None, "", device)):
                    continue
                if item.multiple_files:
                    original = item.session.path.split(":", 2)[2].replace("\\", "/")
                    observed = str(meta["session_file"]).removeprefix("file://").replace("\\", "/")
                    if original not in (observed, f"{observed}#{item.session.session_id}"):
                        continue
                if meta.get("agent") and agent_of(str(meta["agent"])) != item.session.agent:
                    continue
            elif not item.fallback or item.multiple_files:
                continue
            item.observed = True
            s = item.session
            if meta.get('paths_redacted'):
                s.privacy_blocked = True
                continue
            if meta.get('cwd'):
                s.cwd = str(meta['cwd'])
            if meta:
                item.paths.update((s.cwd, str(meta['session_file'])))
                if isinstance(meta.get('files'), list):
                    item.paths.update(x for x in meta['files'] if isinstance(x, str))
            else:
                for entity in entities:
                    if isinstance(entity, str) and entity:
                        item.paths.add(entity)
                    elif isinstance(entity, dict) and entity.get('type') == 'path' and isinstance(entity.get('value'), str):
                        item.paths.add(entity['value'])
            item.touch(ts, start, end)
            if kind == 'agent.intent':
                item.intents.append((ts, oid, by_type.get('agent_turn', {}).get('user_texts')))
            elif kind == 'agent.project' and (not item.project or (ts, oid) > item.project[:2]):
                item.project = (ts, oid, by_type.get('agent_session', {}))
        for key, item in candidates.items():
            if item.observed or not item.fallback:
                continue
            device = item.session.path.split(":", 2)[1]
            rounds = item.state.get("usage_rounds")
            has_any_rounds = (isinstance(rounds, list) and bool(rounds)) or any(
                isinstance(sr, list) and bool(sr) for _, sr in item.extra_rounds
            )
            if has_any_rounds or unidentified.get((key[0], device), 0) > 0:
                item.observed = True
        return [s for item in candidates.values() if (s := _finish_remote(src_conn, item, start, end, body_table=body_table)) is not None]
    except PARSE_ERRORS:
        log.debug("年报远端采集记录不可读", exc_info=True)
        return []
    finally:
        if managed:
            if aconn is not None:
                _close(aconn)
            _close(conn)


def _remote_revision(conn: sqlite3.Connection | None) -> int:
    if conn is None:
        return 0
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "kv" not in tables:
        return 0
    row = conn.execute("SELECT value FROM kv WHERE key=?", ("agent_ingest.data_revision",)).fetchone()
    if not row or row[0] is None:
        return 0
    try:
        return max(0, int(str(row[0]).strip() or "0"))
    except (TypeError, ValueError):
        return 0


def _watermark_on(conn: sqlite3.Connection | None, aconn: sqlite3.Connection | None) -> str:
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")} if conn is not None else set()
    atables = {r[0] for r in aconn.execute("SELECT name FROM sqlite_master WHERE type='table'")} if aconn is not None else set()
    revision = _remote_revision(conn)
    src_conn: sqlite3.Connection | None = None
    if aconn is not None and {"agent_ingest_files", "agent_observations", "agent_observation_bodies"} <= atables:
        src_conn = aconn
    elif conn is not None and "agent_ingest_files" in tables:
        src_conn = conn
    count = 0
    newest = 0.0
    usage_rows = 0
    if src_conn is not None:
        row = src_conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(updated_at), 0), "
            "SUM(CASE WHEN json_valid(state) AND json_type(state, '$.usage_rounds') = 'array' "
            "AND json_array_length(state, '$.usage_rounds') > 0 THEN 1 ELSE 0 END) "
            "FROM agent_ingest_files WHERE path >= 'node:' AND path < 'node;'"
        ).fetchone()
        if row:
            count = int(row[0] or 0)
            newest = float(row[1] or 0)
            usage_rows = int(row[2] or 0)
    if not count and not revision:
        return ""
    return f"n={count},u={newest:.3f},r={usage_rows},rev={revision}"


def remote_watermark(db: Path, agent_db: Path | None = None) -> str:
    """远端水位指纹（只读）：单调 revision + 行数 / 最新更新时间 / 含 usage_rounds 行数。

    读失败返回显式哨兵 ``REMOTE_READ_ERROR``，与「真的没有远端数据」（空串）区分开；
    拆库后水位与 revision 仍来自同一次只读事务里的两个库。"""
    db_path = Path(db)
    agent_path = Path(agent_db) if agent_db is not None else Path(db).with_name("agent_sessions.db")
    conn, failed = _open_ro_checked(db_path)
    if failed:
        return REMOTE_READ_ERROR
    if conn is None:
        # pam.db 不存在时 read_remote_snapshot 返回空快照；水位也必须为空，不能只读 agent_sessions.db 造成永久不一致。
        return ""
    aconn: sqlite3.Connection | None = None
    try:
        if agent_path.is_file() and agent_path.resolve() != db_path.resolve():
            aconn, agent_failed = _open_ro_checked(agent_path)
            if agent_failed:
                return REMOTE_READ_ERROR
        try:
            try:
                conn.execute("BEGIN")
            except sqlite3.OperationalError:
                pass
            if aconn is not None:
                try:
                    aconn.execute("BEGIN")
                except sqlite3.OperationalError:
                    pass
            return _watermark_on(conn, aconn)
        except PARSE_ERRORS:
            return REMOTE_READ_ERROR
    finally:
        if aconn is not None:
            _close(aconn)
        _close(conn)


def read_remote_snapshot(db: Path, *, year: int, tz: tzinfo | None, disabled: frozenset[str],
                         device_off: frozenset[tuple[str, str]], local: set[tuple[str, str]],
                         skip_device_sources: frozenset[tuple[str, str]] = frozenset(),
                         agent_db: Path | None = None) -> RemoteSnapshot:
    """统一远端快照：同一只读事务里读会话、水位与显式读失败状态。"""
    db_path = Path(db)
    conn, failed = _open_ro_checked(db_path)
    if failed:
        return RemoteSnapshot([], REMOTE_READ_ERROR, True, "pam.db read failed")
    if conn is None:
        return RemoteSnapshot([], "", False, "")
    agent_path = Path(agent_db) if agent_db is not None else Path(db).with_name("agent_sessions.db")
    aconn: sqlite3.Connection | None = None
    try:
        if agent_path.is_file() and agent_path.resolve() != db_path.resolve():
            aconn, agent_failed = _open_ro_checked(agent_path)
            if agent_failed:
                return RemoteSnapshot([], REMOTE_READ_ERROR, True, "agent_sessions.db read failed")
        try:
            try:
                conn.execute("BEGIN")
            except sqlite3.OperationalError:
                pass
            if aconn is not None:
                try:
                    aconn.execute("BEGIN")
                except sqlite3.OperationalError:
                    pass
            watermark = _watermark_on(conn, aconn)
            sessions = load_remote_sessions(
                db_path, year=year, tz=tz, disabled=disabled, device_off=device_off, local=local,
                skip_device_sources=skip_device_sources, agent_db=agent_path,
                _conn=conn, _aconn=aconn)
            return RemoteSnapshot(sessions, watermark, False, "")
        except PARSE_ERRORS as exc:
            log.debug("年报远端快照读取失败", exc_info=True)
            return RemoteSnapshot([], REMOTE_READ_ERROR, True, f"{type(exc).__name__}: {exc}")
    finally:
        if aconn is not None:
            _close(aconn)
        _close(conn)
