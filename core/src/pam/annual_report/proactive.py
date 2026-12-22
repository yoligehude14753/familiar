# 年度报告主动推卡（CONTRACT v4.2 §5「登录主动推卡协议」）。
#
# 一句话：一年只问一次「要不要出你的年度总结」，问的顺序是「登录 / 首启」→「还没出就递入口、出好了就递入口直达产物」，
# 其余情况一句话都不说。
#
# 红线（§5 与 §0 第 4 条）：**零新增卡种**。这里只在调用侧，100% 走 app.proactive_exits.post(...) 发
# chat/cards.py 已登记的那种主动卡（created_in = initiative/proactive_exits.py）；本文件不建卡、
# 不调 presentations.create、不认识任何 kind 的建卡参数。建卡处、卡种表、render / census / rpc / types / pricing 全都不碰。
#
# 判定顺序（照抄 §5 的表）：
#   1. 宿主缺 proactive_exits / modules → 软降级 return None（不抛）；
#   2. 幂等：一年只推 1 次，**两处都查**（落盘标记 <数据目录>/annual_report/proactive_state.json，与 rpc.state_path
#      同一目录风格；以及 pam.db 的 proactive_exits 表里同 origin 的那条记录）——重装 / 换掉状态文件不该让旧卡再弹一次；
#   3. 数据源页所有 ingest_sources.read_enabled 都是 0 → 严格静默（一条都不读，也就没什么可总结）；
#   4. 当年**库里没有真人对话的证据** → 严格静默（`has_sessions` 真的只读查 pam.db 数 会话 / 活跃日 / 真人消息，
#      见「静默门槛」那一节；「pam.db 这个文件存在」从来不是证据，那正是空库安装 3.6 秒就弹卡的原因）；
#   5. 还没出过 → exit="suggest" + 按钮 ("生成我的年度总结", "go") + do=**一句去调工具的话**（不是裸方法名，
#      见 do_generate()：卡上的 do 会原样当 instruction 交给点卡那一轮，只塞 "annual_report.generate" 时
#      模型未必真去调那条工具）；
#      出过了 → exit="done" + 按钮 ("打开我的年度总结", "open") + artifact_id 直达产物。
#   统一 kind="annual_report"、origin="annual_report:{year}"、topic 带年份、timely=True、payload={"year": year}。
#
# 卡上**只有一个收尾动作**（v5 收口，用户 12-17）：「生成我的年度总结」或「打开我的年度总结」，`dismiss=None`。
# 这里不出、也不许后来的人加「换成杂志视角 / 换成吹爆视角 / 导出 Word / 先不用」这类选项：卡片/网页本身就是结果，
# 让他先挑一个视角再出一次没有意义。动作键只出现在 post 的那一个 `button=` 上——不是把按钮 hidden 掉，
# 而是数据里就只有这一个（`test_proactive_no_options_v5.py` 钉住这一点）。
#
# 总开关 modules.enabled("proactive") 与安静时段的软预算**由 post() 自己挡**（这里不再判一遍：重复判定会让
# 「存着 / 放行」两处状态错位）。post 返回 None = 这次没发（总开关关着），那就不记标记，等放开再问；
# post 返回条目 = 已经出去了（含安静时段 / 预算存着、放开时发），记标记，这一年不再问第二次。
#
# 时间口径：这里的「现在」一律取 base.clock.now_local()（PAM_TEST_MODE=1 + PAM_TEST_NOW 生效），**不写 time.time()**：
# 评测核要能把「登录那一刻」冻在某一天，钉死真实钟的话「哪天登录」这件事就没法测。
#
# 钩子：install(app) 只注册、不干活（Lead 在在 app.py 加一行）。两条路径都是 Familiar 既有事件：
#   · 登录：store/events.py 的 DEVICES_UPDATED（payload change == "connected"，设备第一条醒着的连接，gateway._device_presence 发）；
#   · 别的 agent 收尾：store/events.py 的 AGENTS_SESSION_ENDED（"agents.session_ended"，agent_ingest 读完发）。
#   外加「首启」：install 那一刻排一次延后的检查（进程刚起来先让路给启动那几件急事）。
#   install 常落在同步构造期（还没有运行中的事件循环）：那时**排不上**，所以把「首启还没问过」记在 app 上
#   （FIRST_START_PENDING_ATTR），等第一条登录 / 会话结束事件到达时用 0 延后补一次（取走标记，只补一次）。
#   循环不可用这件事本身记一条 debug——静默吞掉正是这次要修的那条边界。
# 观察钩子必须轻：命中事件只排一个后台任务（jobs.bg），判定本身在任务里做，失败只记日志，绝不挡住发事件的一方。
from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from ..base import clock, locale as i18n, oscompat
from ..base.rpc_base import RpcError
from ..jobs import bg
from ..store.events import AGENTS_SESSION_ENDED, DEVICES_UPDATED

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.annual_report.proactive")

# 只读探测的真实失败面：宿主半装配（AttributeError / TypeError）、配置与状态畸形（ValueError / KeyError /
# IndexError）、盘与权限（OSError）、宿主自己的运行期错（RuntimeError）、读 ingest_sources 时的库错（sqlite3 那两条）、
# 编码 / 查找 / 算术，外加 `RpcError`（app 层自己那一类：post 的校验 / 忙线 / 无权都抛它，
# 而推卡挂在登录与事件链上，一条都不许冒出去）。
# **刻意不写 `Exception`**（吞错棘轮只减不增），也避开 `sqlite3.Error`（= DatabaseError 别名）。
SQLITE_ERRORS = (sqlite3.DatabaseError, sqlite3.InterfaceError)
HOST_ERRORS = (AttributeError, TypeError, ValueError, KeyError, IndexError, OSError, RuntimeError,
               UnicodeError, LookupError, ArithmeticError, RpcError, *SQLITE_ERRORS)
PROBE_ERRORS = (*HOST_ERRORS, ImportError)  # 只读探测还要算上 import 失败（rpc / agent_ingest 那一层不在）

MARK_SCHEMA = "pam.annual_report.proactive/1"  # 标记文件自带版本：认不出就按没推过处理，最多多问一次
STATE_DIR = "annual_report"  # 与 rpc.STATE_DIR 同一个目录：<数据目录>/annual_report/
MARK_FILE = "proactive_state.json"  # 契约 §5 允许的两种落盘二选一，这里选独立文件（不碰 rpc 那份 state.json）

KIND = "annual_report"  # 同一件事的键：post 按 kind + topic 认「这件事的卡还开着就改那张」
DO_TOOL = "annual_report.generate"  # 点卡之后要调的那条工具（唯一真相：工具名只在这里出现一次）
# 卡上的 do 会原样当 instruction 交给点卡那一轮（proactive_exits.build_snapshot）。只塞一个裸方法名
# "annual_report.generate" 时，LLM 那一轮未必真去调这条工具（它可能只回一句「好的我来生成」）；
# 但也不能写成「请调用 X 工具……」那种技术指令腔——那句话会被当成用户说的话原样递给模型，一张主动卡不该这么开口。
# 所以写成他本人会说的那句请求：做什么、哪一年、做完给我看；工具名顺手带在句子里（不说就未必真去调）。
# 长度远在 post 的 do[:800] 之内。
DO_GENERATE_TMPL = "帮我把 {year} 年的年终总结做出来吧，用 {tool} 生成一下，出好了直接给我看"
LABEL_GENERATE = "生成我的年度总结"
LABEL_OPEN = "打开我的年度总结"

# ───────────────────────── 卡面文案的兜底清洗（v5 收口：内部叫法不许上屏） ─────────────────────────
# 用户能看见的只有这一张卡上的几句话。产品内部怎么叫它（视角 / 皮肤 / 模板）是他不该知道的事：
# 一句话里出现这些词，整句丢掉；全丢光就换成一句只讲结果的兜底话。
# **只清文案，不动卡的形状**：卡上仍然只有 post 签名里的那一个 `button=`（外加 `dismiss=None`），
# 本模块从头到尾不认识「换视角 / 导出」这类动作键——它们不该出现在这张卡上，也不该出现在数据里。
INTERNAL_WORDS = ("视角", "皮肤", "skin", "模板")
_SENTENCES = re.compile(r"[^。！？；!?;\n]*[。！？；!?;\n]?")
SAFE_SEEN = "{year} 年的年度总结"
SAFE_DID_DONE = "已经做好了，随时能打开"
SAFE_DID_SUGGEST = "你点头我就去做"


def _hits_internal(text: str) -> bool:
    """这句话里有没有内部叫法（ASCII 那一条不分大小写：Skin / SKIN 一样算）。"""
    low = str(text or "").lower()
    return any(word in low for word in INTERNAL_WORDS)


def public_copy(text: str, fallback: str = "") -> str:
    """一句要上卡的话洗成「他能看的」：含内部叫法（视角 / 皮肤 / skin / 模板）的**整句**丢掉，剩不下就用 fallback。

    为什么是兜底而不是文案来源：`_texts` 自己写的两行本来就没有这些词（有就是 bug）。这里是「后来有人
    把内部叫法写回来了」时的最后一道，保证卡面上一次都不会出现——用户看到的是一句结果，不是产品内部的叫法。
    句子按 `。！？；` 与换行切（保留原标点），所以丢掉一句不会把相邻两句粘成半句话。
    """
    raw = str(text or "")
    if not raw or not _hits_internal(raw):
        return raw or fallback  # 没有内部词就原样返回（一个字符都不动）；空串才用兜底
    kept = "".join(part for part in _SENTENCES.findall(raw) if part.strip() and not _hits_internal(part)).strip()
    return kept or fallback


# ───────────────────────── 静默门槛（「这一年值不值得出一份总结」的判据） ─────────────────────────
# 冷启动不该被打扰，但真有几天在用它就该问一句。门槛不能设在「库里有 1 条消息」这种一碰就过的位置：
# 一条初始化提示词、一次旁聊各算一条消息，按「≥1」放行等于空白安装也照样弹卡——线上实测就是登录 3.6 秒弹出
# 「这一年你的 AI 对话攒够了」。
#
# 判据分两层，**「跨天」是门槛，不是与场数并列的另一条路**（v5 收口）：
#   ① 先必须跨天：当年他本人说话的活跃日 ≥ MIN_DAYS（2）。一天之内的任何热闹都不算——
#      新装用户在**安装首日**连聊 3 场，看到的只是「今晚试了试」，一天的记录还看不出「这一年」；
#      而新装用户恰恰最容易被一张「要不要出你的年度总结」吓到（他还没建立「这东西会主动说话」的预期）。
#      跨天是「不是误触」的最小证据，也是唯一能证明他第二天还回来的证据；门槛只要 2 天，
#      不会把「一周里认真用了两天」的人挡在外面——那正是最想看总结的人。
#   ② 跨过门槛之后再量多少：≥MIN_SESSIONS（3）场对话里出现过他本人说的话，**或**累计 ≥MIN_MESSAGES（5）句。
#      取「或」是因为两种真实用法都该放行：几件分开的事（场数够），与一场里聊透（句数够）。
# 合起来就是 `days >= 2 and (sessions >= 3 or messages >= 5)`。再高就把认真用两天的人挡在外面；
# 再低（1 天 / 1 场）就等于把「点开试一句」也算成一年。
# **这套判据只在一处实现：`_enough_evidence`（下面那个有名字的小函数）。** worth_report 只取数 + 类型防御。
#
# 同一道门槛管两条取数路（两边的三个数必须同口径，否则一道门槛两套尺）：
#   · 自家 `pam.db`：`own_db_activity` 直接按本地年 count 整年（场数 / 活跃日 / 他的话数）；
#   · 外部 Agent 的会话文件：**轻量解析**后再数（`parsers.parse_file(src, path, year=year)`，
#     解析器按**事件本地年**过滤，所以 2025 的内容在 `year=2026` 下就是 0 条）。
# 外部那条路上 **mtime 只用来剪枝，不是证据**：`iter_files` 按 since（当年 1-1）剪掉旧树，
# 但 `cp -p` / 编辑器 / 同步工具都能把 2025 的文件改出 2026 的 mtime（内容仍是 2025、解析 0 条）；
# 2026 的残渣文件（只有 system / 工具回显、0 条他的话）也一样躺在盘上。只判「文件在不在」就会为这两种
# 假证据弹卡，所以必须真解析、真过 `worth_report`；解析在**预算**里做（登录那一拍不许变成全盘扫描）：
# 最多 `MAX_PROBE_FILES`（24）个文件、最多 `MAX_PROBE_MS`（800ms）。
MIN_SESSIONS = 3
MIN_DAYS = 2
MIN_MESSAGES = 5

# 第②步（外部源盘面）的**探测预算**：这一拍挂在登录 / 会话收尾上，不许退化成全盘扫描。
#   · MAX_PROBE_FILES：最多真解析这么多个候选文件（`iter_files` 已按 mtime 剪过枝，正常盘面远到不了这个数）；
#   · MAX_PROBE_MS：真解析最多花这么久（`time.perf_counter()` 单调时钟；取不到时钟就只按文件数封顶）。
# 预算用完仍没攒够证据 → `_year_files` 给 0（宁可这一年先不问，也不许把登录那一刻卡在盘上）。
# 两个数都是「探测」的上限，不是「扫描」的上限：真正整年扫盘是 generate 时 census.scan 那件事。
MAX_PROBE_FILES = 24
MAX_PROBE_MS = 800.0


def _enough_evidence(sessions: int, days: int, messages: int) -> bool:
    """够不够格问一句「要不要出你的年度总结」（判据与理由见上面的静默门槛一节）。

    唯一实现处，一句话就是：`days >= MIN_DAYS and (sessions >= MIN_SESSIONS or messages >= MIN_MESSAGES)`。
    **`days >= MIN_DAYS` 是必要条件**：安装首日聊 3 场、甚至 10 场 20 句也算「只有一天」，一律不推——一天的
    记录看不出「这一年」，新装用户也最容易被一张卡吓到；跨天是「不是误触」的最小证据。跨过门槛之后再看
    场数或句数够不够。

    入参是**已经数好的三个整数**（取数与类型防御在 worth_report 那边）：这里只做纯布尔判断，
    这样「门槛是什么」只有一套口径，单测直接对着这三个数打表，不用先造一个库。
    """
    return int(days) >= MIN_DAYS and (int(sessions) >= MIN_SESSIONS or int(messages) >= MIN_MESSAGES)


# 只读探测短超时：推卡挂在登录 / 会话收尾那一拍上，一把锁住的全库不许把那一拍卡在那儿。
DB_PROBE_TIMEOUT_S = 1.0
# `meta.hidden` 的两种落盘写法（json.dumps 带空格 / 紧凑分隔符）：命中即不算他的话（Familiar 自己藏起来的合成提示词）。
_HIDDEN_META = ('%"hidden": true%', '%"hidden":true%')

FIRST_START_DELAY_S = 45.0  # 首启：等启动那几件急事（握手、首屏、回填首拍）过去再问
LOGIN_DELAY_S = 20.0  # 登录 / 会话结束：让这一拍先做完再问
TASK_PREFIX = "annual_report.proactive"  # 后台任务名：同名的还在跑就不再排一个
INSTALLED_ATTR = "_annual_report_proactive_installed"  # 挂在 app 上：重复 install 幂等
FIRST_START_PENDING_ATTR = "_annual_report_proactive_first_start_pending"  # 挂在 app 上：构造期没排上的首启


def do_generate(year: int, *, lang: str) -> str:
    """契约 §5 的 `do=`：**可执行指令**，不是裸方法名（见 DO_GENERATE_TMPL 的说明）。"""
    if lang == "en":
        return f"Use {DO_TOOL} to create my {int(year)} Year in Review and show it to me here."
    return DO_GENERATE_TMPL.format(tool=DO_TOOL, year=int(year))


DO_GENERATE = do_generate  # 旧名字指向「造这条指令」的那个函数：读代码的人别再当它是字符串


# ───────────────────────── 落盘标记（一年只推 1 次） ─────────────────────────
def mark_path(app: "App") -> Path:
    """标记文件位置：<数据目录>/annual_report/proactive_state.json（与 rpc 的 state.json 同目录）。"""
    return Path(app.cfg.data_dir) / STATE_DIR / MARK_FILE


def _load_marks(app: "App") -> dict:
    """读标记：没推过 / 文件坏了 / 版本不认识 → 空（当没推过，最多多问一次，不该因为缓存坏了就不问）。"""
    try:
        raw = mark_path(app).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as e:
        log.debug("年度报告推卡标记读不出来（按没推过走）：%r", e)
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        log.debug("年度报告推卡标记不是合法 JSON（按没推过走）")
        return {}
    if not isinstance(data, dict) or data.get("schema") != MARK_SCHEMA or not isinstance(data.get("pushed"), dict):
        return {}
    return data


def pushed(app: "App", year: int) -> dict | None:
    """这一年推过没有：推过就返回那次的记录（{at, exit, item_id, artifact_id}），没推过 None。

    **两处都查，任一命中就算推过**：
      ① 落盘标记 `<数据目录>/annual_report/proactive_state.json`（快、且带得出当初的 exit / artifact）；
      ② `pam.db` 的 `proactive_exits` 表里 `origin = "annual_report:<year>"` 的那一条（只读查）。
    只读标记的话，重装 / 换掉 / 删掉那个状态文件（或换了数据目录的 PAM_HOME 关联）就会当成没推过：于是重新推一遍，
    还会把已经发过、甚至已经被他处理过的旧卡按 kind + topic 改到置顶。表里已经有那一行就是「问过了」的铁证。
    表不存在（老库 / 还没初始化）或读不动 → 当没推过（只少一层保险，不会因此不推）。
    """
    try:
        key = str(int(year))
    except (TypeError, ValueError):
        return None
    row = _load_marks(app).get("pushed", {}).get(key)
    if isinstance(row, dict):
        return row
    return _exits_row(app, int(year))


def _exits_row(app: "App", year: int) -> dict | None:
    """`proactive_exits` 里这一年已经推过的那一条（只读）；表不在 / 列不齐 / 读不动 → None。

    只认 origin（`annual_report:<year>`），不认 kind：kind 是同一种卡，origin 才是「这一年这件事」的键。
    不按 created_at 排（老库的列可能缺），一律 `ORDER BY rowid DESC` 取最新那一条——rowid 每张表都有。
    """
    db = _own_db(app)
    if db is None:
        return None
    conn = _open_ro(db)
    if conn is None:
        return None
    try:
        cols = set(_columns(conn, "proactive_exits"))
        if "origin" not in cols:
            return None  # 老库 / 还没初始化：没有这张表就是没推过
        pick = ", ".join(c for c in ("item_id", "exit", "created_at", "artifact_id") if c in cols)
        if not pick:
            return None
        row = conn.execute(f"SELECT {pick} FROM proactive_exits WHERE origin=? ORDER BY rowid DESC LIMIT 1",
                           (f"{KIND}:{int(year)}",)).fetchone()
        if row is None:
            return None
        keys = set(row.keys())
        return {"at": float(row["created_at"] or 0.0) if "created_at" in keys else 0.0,
                "exit": str(row["exit"] or "") if "exit" in keys else "",
                "item_id": str(row["item_id"] or "") if "item_id" in keys else "",
                "artifact_id": str(row["artifact_id"] or "") if "artifact_id" in keys else ""}
    except SQLITE_ERRORS:  # 只读探测：库锁着 / 半截写入 / 表名不符都当「查不到推过的记录」
        log.debug("年度报告：proactive_exits 里这一年的记录查不到（按没推过走）", exc_info=True)
        return None
    finally:
        _close(conn)

def _mark(app: "App", *, year: int, exit: str, item: dict, at: float, artifact_id: str | None) -> None:
    """记下「这一年已经问过了」。写不进去只记一条 warning：宁可下次再问一次，也不该让推卡失败。"""
    marks = _load_marks(app)
    pushed_rows = dict(marks.get("pushed") or {})
    pushed_rows[str(int(year))] = {"at": float(at), "exit": exit,
                                   "item_id": str(item.get("item_id") or ""), "artifact_id": artifact_id or ""}
    try:
        p = mark_path(app)
        p.parent.mkdir(parents=True, exist_ok=True)
        oscompat.write_atomic(p, json.dumps({"schema": MARK_SCHEMA, "pushed": pushed_rows}, ensure_ascii=False))
    except OSError as e:
        log.warning("年度报告推卡标记写不进去（这一年可能再问一次）：%r", e)


# ───────────────────────── 只读取数（都不抛） ─────────────────────────
def _report_state(app: "App") -> dict:
    """落盘状态（rpc.load_state 的只读用法）：没生成过返回空字典。rpc 不在 / 读坏了都当没生成过。"""
    try:
        from . import rpc

        state = rpc.load_state(app)
        return state if isinstance(state, dict) else {}
    except PROBE_ERRORS:  # 只读取数：缺模块 / 状态半截 / 假宿主都不该让推卡炸掉
        log.debug("年度报告落盘状态取不到（按没生成过走）", exc_info=True)
        return {}


def _state_total(state: dict, year: int) -> int | None:
    """落盘 census 里这一年的 Session 总数；状态不是这一年的、或没扫过就是 None（不知道，别当 0）。"""
    try:
        if int(state.get("year") or 0) != int(year):
            return None
        sessions = state.get("census", {}).get("sessions") if isinstance(state.get("census"), dict) else None
        if not isinstance(sessions, dict) or "total" not in sessions:
            return None
        return max(0, int(sessions.get("total") or 0))
    except (TypeError, ValueError):
        return None


def _artifact_id(state: dict, year: int) -> str | None:
    """这一年的产物 id（出过才有）：不是这一年的、或没有产物就是 None。"""
    try:
        if int(state.get("year") or 0) != int(year):
            return None
        art = state.get("artifact") if isinstance(state.get("artifact"), dict) else {}
        aid = art.get("artifact_id")
        return str(aid) if aid else None
    except (TypeError, ValueError):
        return None


def _enabled(value: Any) -> bool:
    """read_enabled 是 0/1 存的，也可能是布尔：一律按真值判。"""
    return bool(value)


def reading_off(app: "App") -> bool:
    """数据源页的读取开关是不是**全部**关着（契约 §5 的第二个严格静默条件）。

    先看 ingest_sources 那张表（`app.ingest.sources()`，每行带 read_enabled）：登记过任何一行、而一行都没开 → 全关。
    一行都没登记（还没走过数据源页）就看 agent_ingest 各工具的开关；两处都判不了 → 不当成全关（无法判定就别静默）。
    """
    ing = getattr(app, "ingest", None)
    rows: list[dict] = []
    if ing is not None and hasattr(ing, "sources"):
        try:
            rows = [r for r in (ing.sources() or []) if isinstance(r, dict)]
        except HOST_ERRORS:  # 表缺失 / 假宿主：往下走 agent_ingest 那条
            rows = []
    if rows:
        return not any(_enabled(r.get("read_enabled")) for r in rows)
    ag = getattr(app, "agent_ingest", None)
    agent_on = getattr(ag, "agent_on", None)
    if ag is not None and callable(agent_on):
        try:
            from ..agent_ingest.sources import AGENTS

            return not any(bool(agent_on(a)) for a in AGENTS)
        except PROBE_ERRORS:  # 判不了就不静默（缺模块 / 开关表半截都归这里）
            return False
    return False


def _year_bounds(year: int) -> tuple[float, float]:
    """目标年的 [since, until) epoch 边界（本地时区的 1-1 00:00 → 次年 1-1 00:00），与 census._year_bounds 同口径。"""
    return datetime(year, 1, 1).timestamp(), datetime(year + 1, 1, 1).timestamp()


def _texts_tuple(value: Any) -> tuple[str, ...]:
    """一串字符串的原样归一（去空、去重、保序）：护栏清单只做前缀 / 相等比较，不做路径解析。"""
    if not isinstance(value, (list, tuple, set, frozenset)):
        return ()
    out: list[str] = []
    for item in value:
        try:
            s = str(item or "").strip()
        except ValueError:  # 畸形条目（__str__ 抛错）：跳过这一条，别整份清单作废
            continue
        if s and s not in out:
            out.append(s)
    return tuple(out)


def guard_lists(app: "App") -> tuple[tuple[str, ...], tuple[str, ...]]:
    """§6.2 的两条护栏清单：(屏蔽目录, 关掉的源)。

    屏蔽目录取 familiar_context 的 `blocked_dirs`（用户在设置里屏蔽的文件夹）；关掉的源取 `sources_disabled`
    （数据源页 read_enabled=0 的那些源）。后者是 Worker B 正在给 FamiliarContext 加的字段：**用 getattr 读、
    取不到就当空**——字段没落地时这里只少一层过滤，不该让「有没有东西可总结」这条判断整体失败。
    取数失败（模块不在 / 宿主半装配 / 库坏了）同样按两个空清单走：护栏判不了就照常问，不因此静默。
    """
    try:
        from . import familiar_context

        ctx = familiar_context.collect(app)
    except PROBE_ERRORS:
        log.debug("年度报告：Familiar 上下文取不到（屏蔽目录 / 关掉的源按空走）", exc_info=True)
        return (), ()
    if ctx is None:
        return (), ()
    return (_texts_tuple(getattr(ctx, "blocked_dirs", ())),
            _texts_tuple(getattr(ctx, "sources_disabled", ())))


def _flat(path: Any) -> str:
    """路径比较用的形状：分隔符归一、去掉尾部斜杠（`/a/b/` 与 `/a/b` 是同一个目录）。"""
    return str(path or "").replace("\\", "/").rstrip("/")


def _under(path: Any, blocked: tuple[str, ...]) -> bool:
    """这个文件在不在屏蔽目录里（前缀比较，与 familiar_context 护栏②同一口径）。"""
    p = _flat(path)
    if not p:
        return True  # 空路径当不能读（与 FamiliarContext.allows_path 同一句）
    for b in blocked:
        bb = _flat(b)
        if bb and (p == bb or p.startswith(bb + "/")):
            return True
    return False


def _source_keys(src: Any) -> tuple[str, ...]:
    """一个源在库里可能被叫的几种名字：表内 id（claude）、agent（claude）、observation 的 source（agent:claude）。
    `sources_disabled` 里存哪一种都认——否则「关掉 Claude 的读取」在推卡这一侧等于没关。"""
    sid = str(getattr(src, "id", "") or "").strip()
    agent = str(getattr(src, "agent", "") or "").strip() or sid
    return tuple(k for k in dict.fromkeys((sid, agent, f"agent:{agent}", f"agent.{agent}")) if k)


def _own_db(app: "App") -> Path | None:
    """Familiar 自己的库：`<数据目录>/pam.db`（`PAM_HOME` 改过的机器上库在这里，默认的 `~/.pam/` 那套找不到它）。"""
    data_dir = getattr(getattr(app, "cfg", None), "data_dir", None)
    if not data_dir:
        return None
    candidate = Path(data_dir) / "pam.db"
    try:
        return candidate if candidate.is_file() else None
    except OSError:  # 权限 / 盘不在：当没有，别在登录那一拍炸
        return None


# ───────────────────────── 自家库的只读查询（都不抛，查不动给 None） ─────────────────────────
def _open_ro(db: Path) -> sqlite3.Connection | None:
    """只读打开（契约 §6.3 点名的 `file:...?mode=ro`）：不写库、不建表、不动 -wal / -shm。

    先按 `mode=ro` 开；活库的 -shm 拿不到时退 `immutable=1`（依然纯只读，只是读快照）。两条都开不起来，
    或者开起来了但第一条查询就报「不是数据库」（空文件 / 坏库在这一步才报）→ None。
    超时用 DB_PROBE_TIMEOUT_S：登录那一拍上不许被一把锁住的库拖住。
    """
    try:
        if not db.is_file():
            return None
    except OSError:
        return None
    target = str(db.absolute()).replace("\\", "/")
    for param in ("?mode=ro", "?mode=ro&immutable=1"):
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(f"file:{quote(target, safe='/:')}{param}", uri=True, timeout=DB_PROBE_TIMEOUT_S)
            conn.row_factory = sqlite3.Row
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()  # 空文件 / 坏库在这一步才抛
            return conn
        except SQLITE_ERRORS + (ValueError,) as e:
            log.debug("年度报告：只读打开 %s%s 失败：%r", db, param, e)
            _close(conn)
    return None


def _close(conn: sqlite3.Connection | None) -> None:
    """关连接（打不开时给的是 None，这里也不抛）。"""
    if conn is None:
        return
    try:
        conn.close()
    except SQLITE_ERRORS:
        log.debug("年度报告：只读连接关闭失败", exc_info=True)


def _columns(conn: sqlite3.Connection, table: str) -> tuple[str, ...]:
    """这张表真实有哪些列（`PRAGMA table_info`）；表不在 / 坏库 → 空元组（调用方据此当「查不动」）。"""
    try:
        rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    except SQLITE_ERRORS:
        log.debug("年度报告：%s 的列读不出来", table, exc_info=True)
        return ()
    return tuple(str(r[1]) for r in rows)


def own_db_activity(db: Path | str, year: int) -> dict | None:
    """自家库里「这一年他本人真的说过话」的证据：`{"sessions": n, "days": n, "messages": n}`。

    口径与 census / parsers.familiar 一致：只有 `role='user'` 且 `meta` 里没打 `hidden` 的才是他的话
    （Familiar 自己塞进去的合成提示词、工具结果、初始化那一轮都不算）。年份按本地时区的 [1-1, 次年 1-1)，
    与 census._year_bounds / 本文件 _year_bounds 同一把尺；活跃日按本地日切（`date(...,'localtime')`）。

    返回 None = **查不动**（库不在 / 打不开 / 锁着 / `sessions` `messages` 两张表或它们的列不齐 = 空库、老库）：
    这时「有没有东西可总结」这件事没有证据，调用方不许把 None 当成「有」，也不许当成「确定是 0」去替别的源下结论。
    """
    conn = _open_ro(Path(db))
    if conn is None:
        return None
    try:
        have_s, have_m = _columns(conn, "sessions"), _columns(conn, "messages")
        if not {"session_id", "created_at"} <= set(have_s) or not {"session_id", "role", "created_at"} <= set(have_m):
            log.debug("年度报告：自家库缺 sessions / messages 的表或列（按查不动走）")
            return None
        hidden = ""
        hidden_args: tuple[str, ...] = ()
        if "meta" in have_m:  # 老库没有 meta 列：不按 hidden 过滤（宁可多算，也不因此判成查不动）
            hidden = " AND COALESCE(m.meta,'') NOT LIKE ? AND COALESCE(m.meta,'') NOT LIKE ?"
            hidden_args = _HIDDEN_META
        since, until = _year_bounds(int(year))
        row = conn.execute(
            "SELECT count(*) FROM sessions s WHERE s.created_at>=? AND s.created_at<? AND EXISTS ("
            " SELECT 1 FROM messages m WHERE m.session_id=s.session_id AND m.role='user'"
            " AND m.created_at>=? AND m.created_at<?" + hidden + ")",
            (since, until, since, until, *hidden_args)).fetchone()
        sessions = int(row[0] or 0) if row is not None else 0
        row = conn.execute(
            "SELECT count(DISTINCT date(m.created_at,'unixepoch','localtime')), count(*) FROM messages m"
            " WHERE m.role='user' AND m.created_at>=? AND m.created_at<?" + hidden,
            (since, until, *hidden_args)).fetchone()
        days = int(row[0] or 0) if row is not None else 0
        messages = int(row[1] or 0) if row is not None else 0
        return {"sessions": sessions, "days": days, "messages": messages}
    except SQLITE_ERRORS:  # 只读探测：库锁着 / 半截写入 / 列名对不上都当查不动
        log.debug("年度报告：自家库这一年的话数不出来（按查不动走）", exc_info=True)
        return None
    finally:
        _close(conn)


def worth_report(activity: dict | None) -> bool:
    """这份证据够不够格问一句「要不要出你的年度总结」（门槛与理由见上面的静默门槛一节）。

    **只做两件事**：① 取数（sessions / days / messages，缺项当 0）；② 类型防御（None / 坏类型 / 畸形值 → False）。
    判定本身全在 `_enough_evidence` —— 布尔表达式不在这里再写一份：两处各写一遍就是两套口径，
    迟早一处改了另一处没改（「首日 3 场就弹卡」正是这么来的）。
    查不动（None）→ False：没有证据就是没有，冷启动不打扰。
    """
    if not isinstance(activity, dict):
        return False
    try:
        return _enough_evidence(int(activity.get("sessions") or 0),
                                int(activity.get("days") or 0),
                                int(activity.get("messages") or 0))
    except (TypeError, ValueError):
        return False


def _probe_clock() -> float | None:
    """单调时钟读数（毫秒预算用）；取不到就返回 None —— 调用方只按文件数封顶，不因此中止探测。

    刻意用 `time.perf_counter()`：探测挂在登录那一拍上，量的是「花了多久」，跟墙上的钟无关
    （本模块不读墙钟，见顶部的「时间口径」；这里也从没出现过 `time.time`）。
    """
    try:
        from time import perf_counter

        return float(perf_counter())
    except PROBE_ERRORS:  # 假宿主 / 被替换掉的 time 模块：时间预算不生效，只按文件数封顶
        log.debug("年度报告：取不到单调时钟，探测时间预算按不生效处理", exc_info=True)
        return None


def _probe_spent(started: float | None) -> bool:
    """时间预算用完了没有（取不到时钟 → 永远 False：只按文件数封顶）。"""
    if started is None:
        return False
    now = _probe_clock()
    if now is None:
        return False
    return (now - started) * 1000.0 >= MAX_PROBE_MS


def _file_evidence(src: Any, path: Any, year: int) -> tuple[int, set[str], int]:
    """解析一个候选文件 → (有他的话的场数, 不同本地日的键集合, 他的话总句数)；解析不出来一律 0。

    **真解析，不猜**（`parsers.parse_file`）：解析器按**事件本地年**过滤（`year_window`），所以一个 2025 的
    内容文件在 `year=2026` 下就是 0 条——mtime 被 `cp -p` / 编辑器 / 同步工具改过也骗不过这一关。
    口径与自家库那条路（`own_db_activity`）对齐：
      · 场数：只算 `human_turns > 0` 的 Session（他的用户消息条数；子 Agent 行 / tool_result / 流式重复行都不算）；
      · 日数：`types.day_key(started_at)` 去重（本地日，与 census 热力图 / `date(...,'localtime')` 同一把尺）；
      · 句数：`Session.human_turns` 累加。
    单个文件脏 / 读不动 → 全 0，继续看下一个（`parse_file` 自己也不抛，这里再兜一层权限与库损坏）。
    """
    try:
        from .parsers import parse_file
        from .types import day_key

        # tz=None = 系统本地时区（与 `_year_bounds` / `own_db_activity` 的 `date(...,'localtime')` 同一把尺）。
        sessions = parse_file(src, path, year=int(year), tz=None) or []
        count = said = 0
        days: set[str] = set()
        for session in sessions:
            turns = session.human_turns
            if turns <= 0:
                continue  # 残渣文件（只有 system / 工具回显）在这一条上落地：不算一场
            count += 1
            said += turns
            at = float(getattr(session, "started_at", 0.0) or 0.0)
            if at > 0:  # 没时间戳就不占一天（不拿 0 当 1970 那一天）
                days.add(day_key(at, None))
        return count, days, said
    except PROBE_ERRORS:  # 脏文件 / 权限 / 库坏了：这一个是 0 条，继续看下一个
        log.debug("年度报告：候选文件解析失败（按 0 条走）：%s", path, exc_info=True)
        return 0, set(), 0


def _year_files(app: "App", year: int) -> int:
    """盘上这一年有没有**够格**出报告的会话文件：mtime 只用来剪枝，证据靠轻量解析 + 同一个 `worth_report` 门槛。

    来源两处，有次序：
      ① `<数据目录>/pam.db`：自定义 `PAM_HOME` 下 Familiar 自己的库住这儿，默认位置那套发现表找不到它。
         **这一条要真查库**（`own_db_activity` + `worth_report`：几场对话、几个活跃日、几句他的话），
         「这个文件存在」不算证据——原来就是这里 `return 1` 让空白库、老库、只有初始化提示词的库全被当成
         「这一年攒够了」。查不动（空库 / 老库 / 锁着）→ 这一条不成立，往下走②，不替外部源下结论；
      ② 发现表的目录清单（`iter_files(home())`，含 `~/.pam/pam.db` 这个默认位置）。
         **这一条也不许只看「文件在不在」**：`iter_files` 已经按 `since`（当年 1-1）按 mtime 剪过枝，但 mtime
         是能被人改的（`cp -p` / 编辑器 / 同步工具），于是两种假证据会混进候选：
           · 2025 的旧文件被改出 2026 的 mtime（内容仍是 2025，`year=2026` 解析出来 0 条）；
           · 2026 的残渣文件（只有 system / 工具回显、0 条他的话）。
         所以命中候选后用**真解析器**读它（`parsers.parse_file(src, path, year=year)`；解析器按事件本地年过滤），
         把解析结果数成与自家库同口径的三项：有他的话（`turns > 0`）的场数 / 不同本地日数
         （`types.day_key(started_at)` 去重）/ 他的话总句数（`Session.turns` 就是他的用户消息条数）。
         **攒够 `worth_report` 才 `return 1`；不够就继续看下一个文件**——一条小文件可能是残渣，真正有货的在后面，
         不因为一条否掉整年。
    两处都过 §6.2 的两条护栏：落在屏蔽目录里的文件不算，属于已关掉的源的文件也不算——否则用户明明屏蔽 / 关掉了，
    推卡还是照样问一句「要不要出总结」，然后生成出一份空报告。

    成本（登录 / 会话结束那一拍**不许**变成全盘扫描，所以第②步上了两条预算）：
      · 最多解析 `MAX_PROBE_FILES`（24）个候选文件——`iter_files` 已按 mtime 剪枝，正常盘面到不了这个数；
      · 最多花 `MAX_PROBE_MS`（800ms，`time.perf_counter()` 单调时钟）；取不到时钟就只按文件数封顶；
      · 单个文件解析失败（脏文件 / 权限）当 0 条继续，不中止整轮探测；
      · 预算用完仍没攒够 → 0（宁可这一年先不问，也不许卡住登录那一刻）。
    自家库那边仍是两条走索引的 count（`ix_messages_user_at` 正好是 `role='user'` 的 created_at）。
    读盘出错（目录没了、权限）当 0：宁可这一年先不问，也别在登不上盘的时候问一句「要不要出总结」。
    """
    blocked, disabled = guard_lists(app)

    def _usable(src: Any, path: Any) -> bool:
        if _under(path, blocked):
            return False
        return not (set(_source_keys(src)) & set(disabled))

    try:
        from ..agent_ingest import sources as ingest_sources
        from .parsers import OWN_SOURCE, iter_files

        own = _own_db(app)
        # ① 自家库：真查（不是「文件在就算有」）。查不动 → 落到②，不抛。
        if own is not None and _usable(OWN_SOURCE, own) and worth_report(own_db_activity(own, int(year))):
            return 1
        since, until = _year_bounds(int(year))
        # ② 外部 Agent 的文件：**轻量解析 + 同一个 worth_report 门槛**，攒够就停，不够继续看下一个。
        # **必须跳过 Familiar 自己的库**：`parsers.iter_files` 末尾会无条件 yield `~/.pam/pam.db`，
        # 不跳的话第 ① 步刚被 worth_report 挡下的空库 / 首日用户，会在这一步被重新放行（G3 破静默的绕过口）。
        started = _probe_clock()
        probed = 0
        count = said = 0
        day_keys: set[str] = set()
        for src, path in iter_files(Path(ingest_sources.home()), since=since, until=until):
            if getattr(src, "id", "") == OWN_SOURCE.id:
                continue
            if not _usable(src, path):
                continue
            if probed >= MAX_PROBE_FILES:
                log.debug("年度报告：外部源探测撞上文件数上限 %d，这一年先不问", MAX_PROBE_FILES)
                break
            if _probe_spent(started):
                log.debug("年度报告：外部源探测撞上时间预算 %sms，这一年先不问", MAX_PROBE_MS)
                break
            probed += 1
            n, keys, turns = _file_evidence(src, path, int(year))
            count += n
            said += turns
            day_keys |= keys
            # 每看完一个文件就用同一道门槛量一次：累计口径与自家库那条路一致（整年数，不是单文件数）。
            if worth_report({"sessions": count, "days": len(day_keys), "messages": said}):
                return 1
    except PROBE_ERRORS:  # 只读探测：发现表 / 家目录 / 权限任何一条不通都当没有
        log.debug("年度报告：当年会话文件探测失败（按 0 条走）", exc_info=True)
        return 0
    return 0


def has_sessions(app: "App", year: int) -> bool:
    """生成邀请只看本人活动。已出成品可直接打开，扫描为零时保持静默。"""
    state = _report_state(app)
    total = _state_total(state, year)
    if total == 0:
        return False
    if total is not None:
        if _artifact_id(state, year):
            return True
        activity = state["census"].get("activity") or {}
        if "human_activity" in activity:
            return worth_report(activity["human_activity"])
    # 未扫描、或扫描结果只有会话总数时，仍从原始记录核实本人活动。
    return _year_files(app, int(year)) > 0


# ───────────────────────── 推卡（契约 §5 的表，逐格照抄） ─────────────────────────
def _texts(year: int, *, generated: bool, lang: str) -> tuple[str, str, str, tuple[str, str]]:
    """卡上四段字：看到了什么 / 做了什么 / 为什么现在说 / 按钮。全是人话，不出现行话与「会话」这类内部叫法。

    两行正文都不许有「扫盘」「读取本机会话」这类会让人起防备的话：他不是在授权一次全盘扫描，只是被问一句
    要不要看总结。所以这里只说「这一年的数字、项目和聊过的那些事」，不提怎么拿到它们。
    **也不许出现「视角 / 皮肤 / 模板」**（见 public_copy）：那是产品内部的叫法，卡上只讲结果；
    按钮只有 `("打开我的年度总结", "open")` / `("生成我的年度总结", "go")` 这一个收尾动作，没有第二个。
    """
    if lang == "en":
        if generated:
            return (f"Your {year} Year in Review is ready.",
                    "Open it to see your AI usage, projects and conversations.",
                    "Your report is ready to read.",
                    ("Open my report", "open"))
        return (f"You have enough AI conversations for a {year} Year in Review.",
                "I can put together your usage, projects and the topics you discussed.",
                "I ask once a year.",
                ("Create my report", "go"))
    if generated:
        return (f"{year} 年的年度总结已经出好了",
                "把这一年跑过的 AI 对话做成了一份能翻的总结，随时能打开",
                "刚做完这一年的年度总结，先说一声",
                (LABEL_OPEN, "open"))
    return (f"这一年你的 AI 对话攒了一些，可以出一份 {year} 年度总结",
            "备好了入口，你点头我就把这一年的数字、项目和聊过的那些事整理成一份总结",
            "一年一次，趁你在的时候问一句",
            (LABEL_GENERATE, "go"))


def maybe_notify(app: "App", *, year: int | None = None, now: float | None = None) -> dict | None:
    """看一眼该不该问一句「要不要出你的年度总结」：该问就走 app.proactive_exits.post(...) 出一条主动卡，返回那个条目；
    任何不该问的情况（宿主缺件 / 这一年问过了（标记或 `proactive_exits` 表任一命中）/ 读取全关 /
    当年库里没有真人对话的证据 / 总开关关着）都返回 None，**一条都不发**。

    `year` 默认是 now 所在的那一年；`now` 是 epoch 秒（默认**注入的钟**：base.clock.now_local()，让 PAM_TEST_NOW 生效），
    只用来定年份与标记时间——安静时段由 post 自己看。
    """
    if app is None:
        return None
    exits = getattr(app, "proactive_exits", None)
    if exits is None or not callable(getattr(exits, "post", None)):
        return None  # 宿主没挂主动出口：软降级，不自己建卡、不抛
    if getattr(app, "modules", None) is None:
        return None  # 宿主没挂模块开关：软降级（总开关本来就该由 post 判，这里也不替它判）
    try:
        # 「现在」一律走注入的钟：不写 time.time()，否则「登录那一刻」冻不住，评测核没法把登录模拟在某一天。
        at = float(now) if now is not None else float(clock.now_local().timestamp())
        target = int(year) if year is not None else year_of(at)
        if pushed(app, target) is not None:
            return None  # 幂等：这一年已经问过了
        if reading_off(app):
            return None  # 数据源读取全关：一条都不读，没什么可总结（严格静默）
        # 唯一一道够格判定就在这条链上：has_sessions → _year_files → worth_report（→ _enough_evidence）。
        # 这里不另补一条「有场数就放行」：首日 3 场正是要挡的那一种。
        if not has_sessions(app, target):
            return None  # 当年库里没有真人对话的证据（空库 / 老库 / 只有初始化 / 只有一两句）：严格静默
        aid = _artifact_id(_report_state(app), target)
        from .rpc import report_title

        lang = i18n.effective(app)
        topic = report_title(target, lang) if lang == "en" else f"{target} 年度报告"
        seen, did, why, button = _texts(target, generated=bool(aid), lang=lang)
        # 上卡前最后一道：内部叫法（视角 / 皮肤 / 模板）不许出现在卡面（只清文案，不动卡的形状与那一个按钮）。
        seen = public_copy(seen, fallback=topic if lang == "en" else SAFE_SEEN.format(year=target))
        safe_did = ("Your report is ready." if aid else "I can create it for you.") if lang == "en" else (
            SAFE_DID_DONE if aid else SAFE_DID_SUGGEST)
        did = public_copy(did, fallback=safe_did)
        why = public_copy(why)
        item = exits.post(
            exit="done" if aid else "suggest",
            seen=seen,
            did=did,
            button=button,
            dismiss=None,
            why=why,
            topic=topic,
            kind=KIND,
            origin=f"{KIND}:{target}",
            timely=True,
            do="" if aid else do_generate(target, lang=lang),
            artifact_id=aid,
            payload={"year": target},
        )
        if not isinstance(item, dict) or not item.get("item_id"):
            return None  # post 自己挡掉了（主动消息总开关关着 / 暂停）：不记标记，放开之后照问
        _mark(app, year=target, exit=str(item.get("exit") or ""), item=item, at=at, artifact_id=aid)
        return item
    except HOST_ERRORS:  # 后台观察者：宿主取数 / post 抛错都记日志，绝不影响触发它的那件事
        log.exception("年度报告推卡失败")
        return None


# ───────────────────────── 钩子（Lead 在 app.py 加一行 install(app)） ─────────────────────────
def _loop_ready() -> bool:
    """现在这一线程有没有运行中的事件循环：`bg.spawn` 只在循环里起得来，同步构造期（app 装配那一段）没有循环。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def mark_first_start_pending(app: "App", pending: bool) -> None:
    """把「首启这一次还没问过、但没排上」记在 app 上（不可写的假宿主就算了：下次登录还会再来一条事件）。"""
    try:
        setattr(app, FIRST_START_PENDING_ATTR, bool(pending))
    except (AttributeError, TypeError):
        pass


def take_first_start_pending(app: "App") -> bool:
    """把那条待补的首启取走：取到返回 True 并**立刻**清标记（只补一次，绝不因为两条事件连着来就推两次）。"""
    try:
        if not getattr(app, FIRST_START_PENDING_ATTR, False):
            return False
    except (AttributeError, TypeError):
        return False
    mark_first_start_pending(app, False)
    return True


def _schedule(app: "App", delay: float, reason: str) -> bool:
    """排一次延后的检查：同名的还在跑就不再排（登录 + 首启 + 会话结束连着来时只有一条任务）。

    返回「这次算排上了没有」：没有运行中的事件循环 / 同名任务已在跑 / 排不进去都算 False（调用方据此决定要不要记下来）。
    """
    if not _loop_ready():
        log.debug("年度报告推卡：当前没有运行中的事件循环，%s 这一次排不上", reason)
        return False
    try:
        if bg.pending(TASK_PREFIX):
            return True  # 已经有一条要问了：不再排第二个（同一件事问一次）
        return bg.spawn(_run(app, delay, reason), name=TASK_PREFIX, quiet=True) is not None
    except HOST_ERRORS:  # 排不上就算了：下一条事件 / 下一次登录还会来
        log.debug("年度报告推卡任务排不上（%s）", reason, exc_info=True)
        return False


async def _run(app: "App", delay: float, reason: str) -> None:
    """后台任务：等这一拍过去，再看一眼该不该问。判定里的读盘探测有预算（MAX_PROBE_FILES / MAX_PROBE_MS），不会整年扫盘。"""
    try:
        if delay > 0:
            await asyncio.sleep(delay)
        maybe_notify(app)
    except asyncio.CancelledError:
        raise
    except HOST_ERRORS:  # 后台任务：记日志，不冒到 tasks 登记里（取消由上面那条原样上抛）
        log.exception("年度报告推卡检查出错（%s）", reason)


def _on_event(app: "App", ev: dict) -> None:
    """事件观察者（同步、必须极轻）：只认登录与「别的 agent 收尾」两条，只排任务，不做判定。"""
    try:
        name = ev.get("event")
        payload = ev.get("payload") or {}
        if name == DEVICES_UPDATED:
            if payload.get("change") != "connected":  # 只认上线那一刻；下线 / 改名 / 移除不重复问
                return
            reason = "login"
        elif name == AGENTS_SESSION_ENDED:
            reason = "session_ended"
        else:
            return
        # 构造期（没有事件循环）没排上的首启：登录 / 会话结束这一刻补一次。取走标记 → 只补一次；
        # 已经到「他在用」的这一拍了，不用再等 LOGIN_DELAY_S。
        delay = 0.0 if take_first_start_pending(app) else LOGIN_DELAY_S
        _schedule(app, delay, reason)
    except HOST_ERRORS:  # 观察者不能挡住发事件的一方（与 initiative/proactive_triggers 同一条规矩）
        log.exception("年度报告推卡观察者出错：%s", (ev or {}).get("event"))


def install(app: "App") -> None:
    """注册轻观察钩子：登录（DEVICES_UPDATED change=connected）+ 别的 agent 会话结束（AGENTS_SESSION_ENDED）+ 首启一次。

    只注册，不判定；import 期没有任何副作用；重复 install 幂等（app 上记一个属性）。
    首启这一次：有运行中的事件循环就照旧排（延后 FIRST_START_DELAY_S）；**没有**（同步构造期是常态）就把它记在 app 上，
    等第一条登录 / 会话结束事件到达时补一次——原来那句 `bg.spawn(quiet=True)` 在没有循环时静默返回 None，首启就这么吞掉了。
    """
    if app is None:
        return
    if getattr(app, INSTALLED_ATTR, False):
        return
    bus = getattr(app, "bus", None)
    if bus is None or not callable(getattr(bus, "observe", None)):
        return  # 没有事件总线：什么也不挂（不抛）
    try:
        bus.observe(lambda ev: _on_event(app, ev))
    except HOST_ERRORS:  # 挂不上就退化成「只有首启那一次」
        log.warning("年度报告推卡没挂上事件观察者", exc_info=True)
    try:
        setattr(app, INSTALLED_ATTR, True)
    except (AttributeError, TypeError):  # 不可写的假宿主（slots / 冻结对象）：照样往下走首启那一次
        pass
    if _schedule(app, FIRST_START_DELAY_S, "first_start"):  # 首启：进程刚起来先让路给启动那几件急事
        return
    # 排不上（同步构造期没有事件循环是常态，`bg.spawn(quiet=True)` 这时返回 None）：记下来，等登录 / 会话结束补一次。
    # 原来这一步是静默吞掉的——首启那次推卡在真实安装形态下从来没发生过。
    mark_first_start_pending(app, True)


def year_of(at: float | None = None) -> int:
    """`now` 这个时刻所在的那一年（本地时区）；不给就读现在的钟（尊重 PAM_TEST_NOW）。"""
    if at is None:
        return int(clock.now_local().year)
    return int(datetime.fromtimestamp(float(at)).year)
