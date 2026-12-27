# 三个 SQLite 源：OpenCode（opencode.db）、Cursor IDE 聊天库（state.vscdb）、Devin CLI（sessions.db）。
# 口径（契约 v4.2 §1）——**一个库 ≠ 一条 Session**：
#   - 三个处理器统一 `-> list[Session]`，逐**真实** Session 返回（旧实现把 180MB 的 opencode.db 里 55 条会话压成 1 条，
#     下游只能拿整场累计 token 猜长上下文，于是普通多轮会话被整体乘 2 倍价，这就是 2,144 场虚高的根）；
#   - 每一轮 API 回包（一条带 usage 的 assistant 事件）算它自己的一枚 `UsageSlice`：`long_context` 按**这一轮**的
#     input + cached_input 判，用 `pricing.is_long_context(这一轮的模型, 这一轮的 usage)`；
#   - 同一 message 的流式重复行按 `usage.total` 最大者只收一份（Devin 实测 12,947 行 / 6,134 个 message id，1.84×–2.13×）；
#   - **显式占位**模型（`<synthetic>` / `synthetic` / `unknown`）的轮次不进切片、不进 usage（契约 §1.3.3）；
#   - **空模型名不跳过**：opencode 的 message 常常没有 `modelID`、session 表也没有 model 列的值，这些轮次
#     带着真 usage，按「空名 = 占位」整轮丢掉就是静默丢账（实测 120–1020 token/轮）。口径：空名 → 取
#     `Session.model`；会话级也没有 → 切片 `model=""`，按未知模型 0 价计费，token 一分不少地进 `usage.total`；
#   - 源里根本没有 usage（Cursor）时才按正文估算并标 `estimated`，**不许**为估算编造切片（契约 §1.3.4）；
#   - 一律只读打开（`common.connect_ro`：`mode=ro&immutable=1`），单库一个连接，逐行流式读，不整表进内存；
#   - 表 / 列探测容错：缺表、缺列、脏 JSON、时间列是秒还是毫秒，全部兜住；不认识就 `[]`，绝不抛（契约 I6）。
from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterator
from datetime import tzinfo
from pathlib import Path
from typing import Any

from .. import usage_parsers
from ..pricing import is_long_context
from ..types import (USER_TEXT_CAP, USER_TEXT_MAX, ProjectIdentity, ProjectIdentityProvenance, Session, Usage,
                     UsageEvidence)
from . import common
from .jsonl_generic import (ESTIMATE_CHARS, PARSE_ERRORS, has_num, in_year, main_model, mtime, num, split_input,
                            usage_from)

log = logging.getLogger(__name__)

# SQLite 的失败面：DatabaseError 是 OperationalError / IntegrityError / ProgrammingError 的父类。
# 刻意不写 sqlite3.Error（它就是 DatabaseError 的别名，门禁 ratchet_swallow 会把 attr 名为 Error 的捕获算成宽捕获）。
SQLITE_ERRORS = (sqlite3.DatabaseError, sqlite3.InterfaceError, ValueError)

# 显式占位模型（`<synthetic>` / `synthetic` / `unknown`）的判定只有一份：`common.placeholder_model`。
# 这里只多收几种「客户端把**没有值**写成字符串」的等价写法：它们语义上**就是空名**（不是占位），
# 所以取字段时归成 ""，走「取会话主模型 / 记 `model=""` 但照样记账」那条路，而不是整轮丢掉。
EMPTY_MODEL_LITERALS = frozenset({"n/a", "none", "null"})


# ---------------------------------------------------------------- 探测小工具


def _q(name: str) -> str:
    """把表名 / 列名安全地包进双引号（名字虽然来自 sqlite_master，仍然防一手内嵌引号）。"""
    return '"' + str(name).replace('"', '""') + '"'


def _tables(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """库里的表 → 列名；读不到任何表返回空字典。"""
    out: dict[str, list[str]] = {}
    try:
        names = [str(row[0]) for row in conn.execute("select name from sqlite_master where type='table'")]
    except SQLITE_ERRORS:
        log.debug("sqlite_master 读不出来", exc_info=True)
        common.record_parse_error()
        return out
    for name in names:
        try:
            out[name] = [str(row[1]) for row in conn.execute(f"pragma table_info({_q(name)})")]
        except SQLITE_ERRORS:  # 视图 / 虚表 / 加密表：跳过这一个表，不影响其它表
            log.debug("表结构读不出来 table=%s", name, exc_info=True)
            common.record_parse_error()
    return out


def _table_with(tables: dict[str, list[str]], names: tuple[str, ...], *groups: tuple[str, ...]) -> str | None:
    """找到「同时具备每组列名之一」的表（组内 OR、组间 AND）：先按名字找，再退回列形状。

    `groups` 就是容错点：不同版本的 OpenCode 把会话列写成 `session_id` / `sessionID` / `session`，
    正文列写成 `data` / `content` / `chat_message`，所以判据是「任一同义词命中」而不是写死一个名字。
    """
    want = [{c.lower() for c in group} for group in groups]

    def fits(columns: list[str]) -> bool:
        got = {c.lower() for c in columns}
        return all(group & got for group in want)

    lower = {name.lower(): name for name in tables}
    for wanted in names:
        real = lower.get(wanted.lower())
        if real and fits(tables[real]):
            return real
    for name, columns in tables.items():
        if fits(columns):
            return name
    return None


def _rows(conn: sqlite3.Connection, sql: str, params: Any = ()) -> Iterator[dict[str, Any]]:  # default-ok: 空元组=无绑定参数的查询常态，不是缺省的空凭据
    """执行一条只读查询，逐行给 {列名: 值}（流式，不整表进内存）。"""
    cur = conn.execute(sql, params)
    names = [str(d[0]) for d in (cur.description or ())]
    for row in cur:
        yield dict(zip(names, row))


def _val(row: Any, *names: str) -> Any:
    """按列名候选取值（先精确、再大小写不敏感）：各版本列名写法不一，统一在这里兜。"""
    if not isinstance(row, dict):
        return None
    for name in names:
        if name in row:
            return row[name]
    lower = {str(k).lower(): v for k, v in row.items()}
    for name in names:
        if name.lower() in lower:
            return lower[name.lower()]
    return None


def _json(value: Any) -> Any:
    """SQLite 里存的 JSON 文本 → 对象；不是 JSON 返回 None（脏值当没有）。"""
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", "replace")
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _close(conn: sqlite3.Connection | None) -> None:
    """关连接（打不开时给的是 None，这里不抛）。"""
    if conn is not None:
        try:
            conn.close()
        except SQLITE_ERRORS:
            log.debug("sqlite 连接关闭失败", exc_info=True)


def _dig(obj: Any, *path: str) -> Any:
    """按点号路径取嵌套值（'time.created' → obj['time']['created']）；取不到返回 None。"""
    cur = obj
    for seg in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(seg)
    return cur


def _real_model(*names: Any) -> str:
    """按顺序挑第一个**真实**模型名（会话主模型 / 多数票用）；全是占位 / 空名 → `""`。

    注意这不是「这一轮记不记账」的判定：空名留到收尾时取会话主模型，见 `_Rounds.add` 与 `_Builder.session`。
    """
    for name in names:
        text = str(name or "").strip()
        if not text or text.lower() in EMPTY_MODEL_LITERALS or common.placeholder_model(text):
            continue
        return text
    return ""


def _round_model(*names: Any) -> str:
    """这一轮**自己报**的模型名（原样，可能是 `""`）：按顺序挑第一个非空、非「空值字面量」的串。

    为什么不在取字段的地方就把占位名判掉：占位与空名是两种不同的处置（占位整轮不记账、空名取会话模型
    照记账），在取字段时一起归成 `""` 会把「没写模型名」的轮次连 token 一起丢掉 —— 那就是静默丢账。
    `n/a` / `none` / `null` 是「没有值」的字符串写法，等同空名（`EMPTY_MODEL_LITERALS`）。
    """
    for name in names:
        text = str(name or "").strip()
        if text and text.lower() not in EMPTY_MODEL_LITERALS:
            return text
    return ""


def _guard(fn, source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """跑一个处理器的内部实现；预期内的失败只记 debug 后返回 `[]`（脏库不许打断整年扫描，契约 I6）。"""
    try:
        return fn(source, Path(path), year=year, tz=tz)
    except PARSE_ERRORS:
        log.debug("annual_report 解析失败 source=%s path=%s", getattr(source, "id", "?"), path, exc_info=True)
        common.record_parse_error()
        return []


# ---------------------------------------------------------------- 逐轮账本


class _Rounds:
    """一个 Session 里「一轮 = 一次带 usage 的回包」的账本，按契约 §1.3.1 去重。

    去重键由调用方给（message.id → requestId → uuid → 行号+时间戳）：同一键只留 `usage.total` 最大的一份，
    并列时后出现的那行覆盖用量（时间戳仍取最早那次）。于是流式重复的 1.84×–2.13× 不会进账单，`turns` 也不虚增。
    """

    def __init__(self) -> None:
        self._order: list[str] = []
        self._items: dict[str, tuple[Usage, str, float]] = {}
        self.saw_placeholder = 0  # 有 usage 但模型是**显式占位**的轮次：这类会话不许再退回文本估算（不许编造额度）
        self.zero_evidence: list[UsageEvidence] = []  # 明确上报全零的轮次：保留证据，不当成“没 usage”

    def add(self, key: str, usage: Usage | None, model: str, ts: float) -> None:
        """登记一轮回包：全零回包不占槽（免得账单里全是 0 元切片），**显式占位**模型只计数不落账。

        `model` 是这一轮**原样**报的模型名（允许是空串）：空名照样入队，收尾时取会话主模型 / 记 `""`。
        """
        if usage is None:
            return
        if not usage.total and not usage.reasoning:
            evidence = getattr(usage, "evidence", None)
            if (isinstance(evidence, UsageEvidence) and not evidence.estimated and not evidence.unverified
                    and (evidence.reported or evidence.derived)):
                self.zero_evidence.append(evidence)
            return
        if common.placeholder_model(model):  # §1.3.3 唯一允许整轮丢掉的情形：显式占位（`<synthetic>` 等）
            self.saw_placeholder += 1
            return
        model = str(model or "").strip()
        current = self._items.get(key)
        if current is None:
            self._order.append(key)
            self._items[key] = (usage, model, ts)
            return
        if usage.total >= current[0].total:
            self._items[key] = (usage, model, current[2] or ts)

    def items(self) -> list[tuple[Usage, str]]:
        """按首次出现顺序（≈ 时间顺序）给 (这一轮的 usage, 这一轮报的模型名，可能是 `""`)。"""
        return [(self._items[key][0], self._items[key][1]) for key in self._order]

    def __len__(self) -> int:
        return len(self._order)


class _Builder:
    """一条真实 Session 的账本：逐轮回包 → 切片，外加用户原话 / 首末时间 / cwd / 模型 / 人开判定。

    与 `jsonl_generic.Ledger` 的分工：Ledger 是「一份文件 = 一条会话」的扁平账，这里必须按**轮**记账，
    所以 usage 不在这里累加——`Session.push_slice` 自己累加，`Session.usage ≡ usage_of(slices)`（I1）由它维持。
    """

    def __init__(self, source, path: Path, session_id: str) -> None:
        self.source = str(getattr(source, "id", "") or "")
        self.agent = str(getattr(source, "agent", "") or "")
        self.path = str(path)
        self.session_id = session_id or Path(path).stem
        self.cwd = ""
        self.project_identity: ProjectIdentity | None = None
        self.project_identity_provenance: ProjectIdentityProvenance | None = None
        self.session_model = ""
        self.human = True
        # 只有「这个源本来就不给 usage」的库（Cursor）才允许按正文估算；OpenCode / Devin 给了真 usage，
        # 某条会话里没有 = 它确实没花额度（人只打了一句话、回包被中断），给它估算等于凭空造账。
        self.allow_estimate = False
        self.saw = 0
        self.started_at = 0.0
        self.ended_at = 0.0
        self.rounds = _Rounds()
        self.users: dict[str, list[Any]] = {}  # 去重键 → [时间, 原话]
        self.models: dict[str, int] = {}
        self._texts: list[str] = []
        self._chars = 0

    def note_cwd(self, cwd: Any) -> None:
        """记第一个非空工作目录（同一会话里各轮 cwd 可能不同，取首个）。"""
        text = str(cwd or "").strip()
        if text and not self.cwd:
            self.cwd = text

    def note_model(self, model: Any) -> None:
        """真实模型按出现次数累计（占位名不进候选），收尾按多数票定会话主模型。"""
        name = _real_model(model)
        if name:
            self.models[name] = self.models.get(name, 0) + 1

    def touch(self, ts: Any) -> None:
        """记一次事件时间，维护会话的首末（0 / None 不算）。"""
        value = float(ts or 0.0)
        if value <= 0:
            return
        self.started_at = value if not self.started_at else min(self.started_at, value)
        self.ended_at = max(self.ended_at, value)

    def note_text(self, text: str) -> None:
        """攒估算用的正文（源里一条真 usage 都没有时按它估算），到上限就停。"""
        raw = (text or "").strip()
        if not raw or self._chars >= ESTIMATE_CHARS:
            return
        chunk = raw[: max(0, ESTIMATE_CHARS - self._chars)]
        self._texts.append(chunk)
        self._chars += len(chunk)

    def add_user(self, key: str, ts: Any, text: str) -> None:
        """记一条用户消息（同一去重键只记一次）：`turns` 与 `user_texts` 都从这里来。"""
        self.touch(ts)
        body = (text or "").strip()
        self.note_text(body)
        slot = self.users.get(key)
        if slot is None:
            self.users[key] = [float(ts or 0.0), body]
            return
        if not slot[1] and body:
            slot[1] = body  # 正文后来才从 part / prompt 表补上
        slot[0] = slot[0] or float(ts or 0.0)

    def add_round(self, key: str, usage: Usage | None, model: str, ts: Any) -> None:
        """登记一轮 API 回包（去重 + 占位模型过滤都在 `_Rounds` 里）。"""
        self.rounds.add(key, usage, model, float(ts or 0.0))

    def session(self) -> Session | None:
        """收尾成一枚 Session：本年一条可用事件都没有 → None。

        切片规则（契约 §1.3）：
          - 每一轮各自一枚 `UsageSlice`，`long_context` 用**这一轮**的模型与用量判（不是整场累计！）；
          - 这一轮没写模型名 → 取会话主模型；会话级也没有 → 切片 `model=""`（未知模型 0 价），token 照记；
          - `Session.long_context` 一律 False：会话级长上下文这个字段从 v4.2 起只对老数据 / 无切片会话有意义；
          - 一轮真 usage 都没有、但攒到了正文 → 按正文估算并标 `estimated`，不编造切片。
        """
        if not self.saw:
            return None
        model = main_model(self.models) or _real_model(self.session_model)
        texts: list[str] = []
        for _, raw in self.users.values():
            clean = common.clean_text(str(raw or "")).strip()
            if clean and len(texts) < USER_TEXT_MAX:
                texts.append(clean[:USER_TEXT_CAP])
        session = Session(
            source=self.source, agent=self.agent, session_id=self.session_id or Path(self.path).stem,
            path=self.path, started_at=self.started_at, ended_at=self.ended_at or self.started_at,
            cwd=self.cwd, project=self.project_identity.name if self.project_identity is not None else "",
            model=model, human=self.human,
            turns=len(self.users), user_texts=texts,
            project_identity=self.project_identity,
            project_identity_provenance=self.project_identity_provenance,
            zero_usage_evidence=tuple(self.rounds.zero_evidence),
        )
        rounds = self.rounds.items()
        for usage, round_name in rounds:
            name = common.billing_model(round_name, model)  # None = 显式占位（`_Rounds.add` 已挡过，这里兜一次）
            if name is None:
                continue
            session.push_slice(usage, model=name, long_context=is_long_context(name, usage))
        if (not rounds and not self.rounds.saw_placeholder and not self.rounds.zero_evidence
                and self.allow_estimate and self._texts):
            estimated = usage_parsers.estimate(self._texts, model)
            if estimated.total > 0:
                session.usage = estimated
                session.estimated = True
        return session


def _collect(builders: dict[str, _Builder]) -> list[Session]:
    """账本收尾：逐条 Session、丢掉空壳，按开始时间排序（同一份库重跑顺序稳定）。"""
    out: list[Session] = []
    for led in builders.values():
        session = led.session()
        if session is not None:
            out.append(session)
    out.sort(key=lambda item: (item.started_at, item.session_id))
    return out


# ---------------------------------------------------------------- OpenCode


def parse_opencode(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """OpenCode 的 opencode.db → 逐 Session 的 list（session + message + part 三张表，一条会话一行账）。"""
    return _guard(_opencode, source, path, year=year, tz=tz)


def _open_tokens(raw: Any) -> Usage | None:
    """OpenCode 的 data.tokens = {input, output, reasoning, cache:{read, write}} → 四维 Usage。

    「input 含不含缓存」不靠猜，用源自己给的 total 反推（两种口径都见过）：
      - 实测本机 opencode.db：total = input + cache.read + cache.write + output + reasoning（input 已不含缓存）；
      - 契约夹具那种写法：total 只等于 input + output + reasoning（input 含缓存读）。
    给了 total 就选能对上的那条口径；没给 total 就退回 split_input 的通用判据。
    output 里不含 reasoning，按契约「output 含 reasoning」并进 output。
    """
    if not isinstance(raw, dict):
        return None
    cache = raw.get("cache") if isinstance(raw.get("cache"), dict) else {}
    inp = num(raw, "input", "input_tokens", "inputTokens") or 0
    out = num(raw, "output", "output_tokens", "outputTokens") or 0
    reasoning = num(raw, "reasoning", "reasoning_tokens") or 0
    read = num(raw, "cache_read", "cacheReadTokens") or num(cache, "read") or 0
    write = num(raw, "cache_write", "cacheWriteTokens") or num(cache, "write") or 0
    total = num(raw, "total", "totalTokens", "total_tokens")
    if not inp and not out and not read and not write:
        return None
    raw_inp = max(0, inp)
    derived: list[str] = []
    exclusive = inp + read + write + out + reasoning
    inclusive = inp + out + reasoning
    if total and abs(total - inclusive) < abs(total - exclusive):
        inp, read = split_input(inp, read)  # total 更像「input 含缓存」：扣掉缓存读
        if read > 0 and raw_inp >= read:
            derived.append("input")
    elif not total:
        inp, read = split_input(inp, read)  # 没有 total 可对：走通用判据
        if read > 0 and raw_inp >= read:
            derived.append("input")
    read_present = has_num(raw, "cache_read", "cacheReadTokens") or has_num(cache, "read", "read_tokens")
    write_present = has_num(raw, "cache_write", "cacheWriteTokens") or has_num(cache, "write", "write_tokens", "creation")
    out_present = has_num(raw, "output", "output_tokens", "outputTokens")
    reason_present = has_num(raw, "reasoning", "reasoning_tokens")
    if not out_present and reason_present:
        derived.append("output")
    reported = tuple(dim for dim, present in (
        ("input", has_num(raw, "input", "input_tokens", "inputTokens")),
        ("cached_input", read_present),
        ("cache_write", write_present),
        ("output", out_present),
    ) if present)
    return Usage(input=max(0, inp), cached_input=max(0, read), cache_write=max(0, write),
                 output=max(0, out) + max(0, reasoning), reasoning=max(0, reasoning),
                 evidence=UsageEvidence(parser="opencode", reported=reported, derived=tuple(derived)))


def _parts_text(conn: sqlite3.Connection, tables: dict[str, list[str]], msg_ids) -> dict[str, str]:
    """把用户消息的正文从 part 表里取出来（opencode 把正文拆在 part 里，message.data 只有角色与用量）。

    只查**待补正文的用户消息**（part 表按 message_id 有索引），分批流式读，不整表进内存。
    """
    table = _table_with(tables, ("part", "parts"), ("message_id",), ("data",))
    ids = [str(i) for i in msg_ids]
    if table is None or not ids:
        return {}
    out: dict[str, str] = {}
    for start in range(0, len(ids), 400):
        chunk = ids[start:start + 400]
        marks = ",".join("?" * len(chunk))
        try:
            rows = conn.execute(f"select * from {_q(table)} where message_id in ({marks})", chunk)
        except SQLITE_ERRORS:
            log.debug("part 表查询失败 table=%s", table, exc_info=True)
            return out
        names = [str(d[0]) for d in (rows.description or ())]
        for values in rows:
            row = dict(zip(names, values))
            blob = _json(_val(row, "data"))
            if not isinstance(blob, dict) or str(blob.get("type") or "") != "text":
                continue
            text = blob.get("text")
            if isinstance(text, str) and text.strip():
                key = str(_val(row, "message_id") or "")
                out[key] = (out.get(key, "") + "\n" + text).strip()
    return out


def _opencode(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """探测 session / message / part 三张表，**逐 session_id 起一本账**：每轮回包一枚切片。

    session 表给 cwd（directory / path）、会话级模型、parent_id（有父会话 = 子 agent 派生 → human=False）；
    message 表给人话 / 用量 / 每轮模型；part 表只用来补用户消息正文。
    """
    conn = common.connect_ro(path)
    if conn is None:
        log.debug("opencode.db 打不开 path=%s", path)
        return []
    try:
        tables = _tables(conn)
        msg_table = _table_with(tables, ("message", "messages", "session_message"),
                                ("session_id", "sessionID", "session"), ("data",))
        if msg_table is None:
            log.debug("opencode 库结构不认识（没有带 data 的消息表）path=%s", path)
            common.record_parse_error()
            return []
        sess_table = _table_with(tables, ("session", "sessions"), ("id",))
        meta: dict[str, dict[str, Any]] = {}
        if sess_table is not None:
            for row in _rows(conn, f"select * from {_q(sess_table)}"):
                sid = str(_val(row, "id") or "")
                if sid:
                    meta[sid] = row
        project_names: dict[str, str] = {}
        project_table = _table_with(tables, ("project", "projects"), ("id", "project_id"), ("name",))
        if project_table is not None:
            for row in _rows(conn, f"select * from {_q(project_table)}"):
                pid = str(_val(row, "id", "project_id") or "").strip()
                raw_name = _val(row, "name")
                if not isinstance(raw_name, str) or not raw_name.strip():
                    blob = _json(_val(row, "data"))
                    raw_name = blob.get("name") if isinstance(blob, dict) else ""
                if pid and isinstance(raw_name, str) and raw_name.strip():
                    project_names[pid] = raw_name
        builders: dict[str, _Builder] = {}

        def ledger(sid: str) -> _Builder:
            """一个 session_id 一本账（会话级元信息只在第一次建账时读一次）。"""
            found = builders.get(sid)
            if found is not None:
                return found
            info = meta.get(sid, {})
            found = _Builder(source, path, sid or f"{path.stem}:{len(builders) + 1}")
            found.note_cwd(_val(info, "directory", "path", "workspace"))
            native_id = str(_val(info, "project_id", "projectID") or "").strip()
            if native_id and native_id in project_names:
                common.remember_project_identity(found, common.native_project_identity(
                    "opencode", native_id, project_names[native_id], field="project.id+project.name",
                    provenance_source="opencode.project"))
            else:
                common.remember_project_identity(found, common.project_identity_from_metadata(
                    info, source="opencode", field_prefix="session"))
            found.session_model = _real_model(_val(info, "model"))
            found.human = not str(_val(info, "parent_id", "parentID") or "")
            builders[sid] = found
            return found

        pending: dict[str, list[str]] = {}  # 正文在 part 表里的用户消息：message_id → 归属的 session_id
        for row in _rows(conn, f"select * from {_q(msg_table)}"):
            data = _json(_val(row, "data"))
            if not isinstance(data, dict):
                continue
            sid = str(_val(row, "session_id", "sessionID", "session") or "")
            ts = common.to_epoch(_dig(data, "time", "created") or _val(row, "time_created"))
            if not in_year(ts, year, tz):
                continue
            role = str(data.get("role") or _val(row, "role") or "").strip().lower()
            if role not in {"user", "assistant"}:
                continue
            led = ledger(sid)
            led.saw += 1
            led.touch(ts)
            led.note_cwd(_dig(data, "path", "cwd"))
            flat_model = data.get("model") if isinstance(data.get("model"), str) else ""
            # 这一轮原样报的模型名（可能空）：占位过滤留给 `_Rounds.add`，空名取会话模型留给 `session()`。
            # 以前这里就 `_real_model` 归成 ""，于是「没写 modelID 且 session 表也没 model」的轮次整轮被丢掉。
            round_model = _round_model(_dig(data, "model", "modelID"), data.get("modelID"), flat_model)
            led.note_model(round_model)  # 主模型多数票只收真实名（占位 / 空不进候选）
            message_id = str(_val(row, "id") or "")
            text = common.text_of(data.get("text") if data.get("text") is not None else data.get("content"))
            if role == "user":
                led.add_user(message_id or f"u:{ts}", ts, text)
                if not text and message_id:
                    pending.setdefault(message_id, []).append(sid)
            else:
                led.add_round(message_id or f"a:{ts}", _open_tokens(data.get("tokens")), round_model, ts)
                led.note_text(text)
        if pending:
            bodies = _parts_text(conn, tables, pending)
            for message_id, sids in pending.items():
                body = bodies.get(message_id, "")
                if not body:
                    continue
                for sid in sids:
                    found = builders.get(sid)
                    if found is not None:
                        found.add_user(message_id, 0.0, body)  # 时间已记过，这里只补正文
        return _collect(builders)
    finally:
        _close(conn)


# ---------------------------------------------------------------- Cursor IDE 聊天库


def parse_cursor_db(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Cursor 的 state.vscdb → 逐 composer 的 list（cursorDiskKV 的 bubbleId:* / composerData:*；没有 usage，估算）。"""
    return _guard(_cursor_db, source, path, year=year, tz=tz)


def _bubble_ts(data: dict) -> float:
    """一条 bubble 的时间：timingInfo.clientStartTime / clientEndTime（ISO），取不到给 0。"""
    timing = data.get("timingInfo") if isinstance(data.get("timingInfo"), dict) else {}
    return common.to_epoch(timing.get("clientStartTime") or timing.get("clientEndTime")) or 0.0


def _cursor_db(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """按 composer 分组扫 bubble：type 1 = 人打的，2 = 模型回的；**一个 composer 一条 Session**。

    库里没有 usage，一律按正文估算并标 `estimated`（契约 §1.3.4：估算会话允许 slices 为空，不许编幽灵切片）。
    """
    conn = common.connect_ro(path)
    if conn is None:
        log.debug("state.vscdb 打不开 path=%s", path)
        return []
    try:
        tables = _tables(conn)
        kv_table = _table_with(tables, ("cursordiskkv", "diskKV", "ItemTable"), ("key",), ("value",))
        if kv_table is None:
            log.debug("cursor 库结构不认识（没有 key/value 表）path=%s", path)
            common.record_parse_error()
            return []
        composer_start: dict[str, float] = {}
        composer_meta: dict[str, dict[str, Any]] = {}
        for row in _rows(conn, f"select * from {_q(kv_table)} where key like 'composerData:%'"):
            data = _json(_val(row, "value"))
            if isinstance(data, dict):
                ts = common.to_epoch(data.get("createdAt") or data.get("createdAtMs") or data.get("created_at"))
                composer = str(_val(row, "key") or "").split(":", 1)[-1]
                composer_meta[composer] = data
                if ts:
                    composer_start[composer] = ts
        fallback = mtime(path)
        builders: dict[str, _Builder] = {}
        for row in _rows(conn, f"select * from {_q(kv_table)} where key like 'bubbleId:%'"):
            key = str(_val(row, "key") or "")
            parts = key.split(":")
            if len(parts) < 3:
                continue
            composer = parts[1]
            data = _json(_val(row, "value"))
            if not isinstance(data, dict):
                continue
            ts = _bubble_ts(data) or composer_start.get(composer, 0.0) or fallback
            if not in_year(ts, year, tz):
                continue
            kind = data.get("type")
            role = "user" if kind in (1, "1", "user") else ("assistant" if kind in (2, "2", "assistant") else "")
            if not role:
                continue
            text = common.text_of(data.get("text") if data.get("text") is not None else data.get("richText"))
            if not text:
                continue
            led = builders.get(composer)
            if led is None:
                led = _Builder(source, path, composer or path.stem)
                led.allow_estimate = True  # Cursor 库里根本没有 token 数：整条会话只能按正文估算
                common.remember_project_identity(led, common.project_identity_from_metadata(
                    composer_meta.get(composer, {}), source="cursor_db", field_prefix="composerData"))
                led.note_model(_real_model(data.get("modelType"), data.get("model"), data.get("modelName")))
                builders[composer] = led
            led.saw += 1
            led.touch(ts)
            if role == "user":
                led.add_user(key, ts, text)
            else:
                led.note_text(text)
        return _collect(builders)
    finally:
        _close(conn)


# ---------------------------------------------------------------- Devin CLI


def parse_devin(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """Devin CLI 的 sessions.db → 逐 Session 的 list（sessions / message_nodes / prompt_history / subagent_heads）。"""
    return _guard(_devin, source, path, year=year, tz=tz)


def _devin_prompts(conn: sqlite3.Connection, tables: dict[str, list[str]], year: int,
                   tz: tzinfo | None) -> dict[str, list[tuple[str, float, str]]]:
    """prompt_history 兜底：老库只把用户原话存在这张表里 → {session_id: [(去重键, 时间, 正文)]}。

    只收非 shell 的行（发到 shell 的命令不是对 AI 说的话），按 session_id 分组，供「没有用户消息的会话」认领。
    """
    table = _table_with(tables, ("prompt_history", "prompts"), ("content",))
    if table is None:
        return {}
    out: dict[str, list[tuple[str, float, str]]] = {}
    for row in _rows(conn, f"select * from {_q(table)}"):
        ts = common.to_epoch(_val(row, "timestamp", "created_at"))
        if not in_year(ts, year, tz):
            continue
        if _val(row, "is_shell") in (1, True):
            continue
        sid = str(_val(row, "session_id", "sessionID") or "")
        key = f"prompt:{_val(row, 'id') or ts}"
        out.setdefault(sid, []).append((key, float(ts or 0.0), str(_val(row, "content") or "")))
    return out


def _devin(source, path: Path, *, year: int, tz: tzinfo | None = None) -> list[Session]:
    """探测 Devin 的表：会话元信息给 cwd / model，message_nodes.chat_message 给角色与 metrics 用量。

    每条 node 一行账：`metadata.message_id` → `request_id` → `node_id+时间` 去重（实测同一 node 的流式重复行是 1.84×–2.13×）。
    """
    conn = common.connect_ro(path)
    if conn is None:
        log.debug("devin sessions.db 打不开 path=%s", path)
        return []
    try:
        tables = _tables(conn)
        msg_table = _table_with(tables, ("message_nodes", "messages", "message"), ("session_id", "sessionID"))
        if msg_table is None:
            log.debug("devin 库结构不认识（没有带 session_id 的消息表）path=%s", path)
            common.record_parse_error()
            return []
        msg_cols = {c.lower() for c in tables[msg_table]}
        text_col = next((c for c in ("chat_message", "message", "data", "content", "payload", "body")
                         if c in msg_cols), "")
        if not text_col:
            log.debug("devin 消息表没有可读正文列 table=%s cols=%s", msg_table, sorted(msg_cols))
            common.record_parse_error()
            return []
        spawned: set[str] = set()
        sub_table = _table_with(tables, ("subagent_heads", "subagents"), ("session_id",))
        if sub_table is not None:
            spawned = {str(_val(row, "session_id") or "") for row in _rows(conn, f"select * from {_q(sub_table)}")}
        meta: dict[str, dict[str, Any]] = {}
        sess_table = _table_with(tables, ("sessions", "session"), ("id",))
        if sess_table is not None:
            for row in _rows(conn, f"select * from {_q(sess_table)}"):
                sid = str(_val(row, "id") or "")
                if sid:
                    meta[sid] = row
        builders: dict[str, _Builder] = {}

        def ledger(sid: str) -> _Builder:
            """一个 session_id 一本账：cwd / 会话级模型 / 是否是父会话派出去的分身。"""
            found = builders.get(sid)
            if found is not None:
                return found
            info = meta.get(sid, {})
            found = _Builder(source, path, sid or f"{path.stem}:{len(builders) + 1}")
            found.note_cwd(_val(info, "working_directory", "directory", "cwd"))
            common.remember_project_identity(found, common.project_identity_from_metadata(
                info, source="devin", field_prefix="sessions"))
            found.session_model = _real_model(_val(info, "model"))
            found.human = sid not in spawned
            builders[sid] = found
            return found

        for row in _rows(conn, f"select * from {_q(msg_table)}"):
            payload = _json(row.get(text_col))
            if not isinstance(payload, dict):
                continue
            sid = str(_val(row, "session_id", "sessionID") or "")
            extra = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
            ts = common.to_epoch(extra.get("created_at") or _val(row, "created_at"))
            if not in_year(ts, year, tz):
                continue
            role = str(payload.get("role") or "").strip().lower()
            if role not in {"user", "assistant"}:
                continue
            led = ledger(sid)
            led.saw += 1
            led.touch(ts)
            round_model = _round_model(extra.get("generation_model"), extra.get("model"), payload.get("model"))
            led.note_model(round_model)
            text = common.text_of(payload.get("content"))
            dedupe = str(payload.get("message_id") or extra.get("request_id") or payload.get("uuid")
                         or f"{_val(row, 'node_id')}:{ts}")
            if role == "user":
                led.add_user(dedupe, ts, text)
            else:
                metrics = extra.get("metrics")
                exclusive = isinstance(metrics, dict) and "input_tokens" in metrics and "cache_read_tokens" in metrics
                led.add_round(dedupe, usage_from(metrics, exclusive=exclusive), round_model, ts)
                led.note_text(text)
        prompts = _devin_prompts(conn, tables, year, tz)
        for sid, entries in prompts.items():
            led = builders.get(sid)
            if led is not None and led.users:
                continue  # 消息表已经认出人话了：prompt_history 只补空白
            if led is None:
                if not sid:
                    continue
                led = ledger(sid)
            for key, ts, body in entries:
                led.saw += 1
                led.add_user(key, ts, body)
        return _collect(builders)
    finally:
        _close(conn)
