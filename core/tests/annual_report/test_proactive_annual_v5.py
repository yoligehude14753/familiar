# 年度报告登录主动推卡（CONTRACT v4.2 §5）单测：正样本 / 已生成 / 两种严格静默 / 一年一次 / 换年再问 / 宿主缺件不炸 / 零新增卡种。
# 纪律：全部用假 app，不碰真 $HOME、不碰真库、不碰真 proactive_exits（那是别人独占的文件，跨 Worker 只许按契约的公开签名耦合）。
# 断言都是定值或「调用次数」这类可证事实，不写「跑一遍看看」。
from __future__ import annotations

import inspect
import json
from datetime import timezone
from pathlib import Path

import pytest

from pam.annual_report import census, parsers, proactive, rpc
from pam.annual_report.types import Session

YEAR = 2026
# 2026-06-01 12:00 本地时间；只用来钉住「哪一年」，不断言具体时刻
NOW = 1_780_000_000.0


# ---------------------------------------------------------------- 假宿主

class FakeExits:
    """假的主动出口：只按契约的公开签名收 post(...)，把每次调用原样记下来。"""

    def __init__(self, ret=None):
        self.calls: list[dict] = []
        self.ret = {"item_id": "pci_test1"} if ret is None else ret

    def post(self, **kw):
        self.calls.append(kw)
        return dict(self.ret, **({"exit": kw["exit"]} if "exit" not in self.ret else {}))


class FakeModules:
    """假的模块开关：enabled(...) 记下来，返回固定值（真判定在 post 里，这里只是宿主得在）。"""

    def __init__(self, on: bool = True):
        self.on = on
        self.asked: list[str] = []

    def enabled(self, name: str) -> bool:
        self.asked.append(name)
        return self.on


class FakeIngest:
    """假的数据源表：sources() 返回带 read_enabled 的行（contract §5 的「全部 read_enabled == 0」用这张表判）。"""

    def __init__(self, rows):
        self.rows = list(rows)
        self.asked = 0

    def sources(self):
        self.asked += 1
        return list(self.rows)


class FakeCfg:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.language = "zh"


class FakeApp:
    """假 app：有 cfg.data_dir / proactive_exits / modules，其余按需挂（ingest）。"""

    def __init__(self, data_dir: Path, *, exits=None, modules=None, ingest=None):
        self.cfg = FakeCfg(data_dir)
        if exits is not None:
            self.proactive_exits = exits
        if modules is not None:
            self.modules = modules
        if ingest is not None:
            self.ingest = ingest


@pytest.fixture
def app_factory(tmp_path, monkeypatch):
    """默认「盘上有当年文件」：探盘那条用 monkeypatch 钉住，测试不读真 $HOME。"""

    def make(*, files: int = 1, **kw) -> FakeApp:
        monkeypatch.setattr(proactive, "_year_files", lambda app, year: 0 if files <= 0 else files)
        return FakeApp(tmp_path, exits=kw.pop("exits", FakeExits()), modules=kw.pop("modules", FakeModules()), **kw)

    return make


def _write_state(data_dir: Path, *, year: int = YEAR, sessions: int = 0, artifact_id: str | None = None) -> None:
    """往 <data_dir>/annual_report/state.json 写一份 rpc 认得的落盘状态（schema 必须逐字一样，否则 rpc 当没生成过）。"""
    art = {"artifact_id": artifact_id, "presentation_id": "prs_1", "embed_token": "emb_1"} if artifact_id else None
    state = {"schema": rpc.STATE_SCHEMA, "year": year, "language": "zh", "timezone": "Asia/Shanghai",
             "census": {"schema": "pam.annual_report.census/1", "year": year, "sessions": {"total": sessions}},
             "artifact": art, "narrative": {"headline": "这一年"}}
    p = Path(data_dir) / "annual_report" / "state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------- 正样本

def test_suggest_when_has_sessions_and_not_generated(app_factory):
    """有当年 Session、还没出过 → 一条 suggest 卡：按钮 ("生成我的年度总结", "go")、do 指到生成方法、payload 带年份。"""
    app = app_factory(files=1)

    item = proactive.maybe_notify(app, year=YEAR, now=NOW)

    assert item is not None and item["item_id"] == "pci_test1"
    assert len(app.proactive_exits.calls) == 1
    call = app.proactive_exits.calls[0]
    assert call["exit"] == "suggest"
    assert call["button"] == (proactive.LABEL_GENERATE, "go")
    # do 是可执行指令（P1-2 第 4 条）：含工具名、是句子，不是裸方法名
    assert call["do"] == proactive.do_generate(YEAR, lang="zh")
    assert proactive.DO_GENERATE is proactive.do_generate
    assert proactive.DO_TOOL == "annual_report.generate"
    assert call["kind"] == "annual_report"
    assert call["origin"] == f"annual_report:{YEAR}"
    assert str(YEAR) in call["topic"]
    assert call["timely"] is True
    assert call["payload"] == {"year": YEAR}
    assert call["artifact_id"] is None
    assert call["seen"] and call["did"]  # 卡上必须有「看到了什么 / 做了什么」，不能是空卡


def test_done_when_already_generated(app_factory, tmp_path):
    """已生成 → 一条 done 卡：按钮 ("打开我的年度总结", "open") + artifact_id 透传，do 不再指生成。"""
    _write_state(tmp_path, sessions=42, artifact_id="art_2026")
    app = app_factory(files=0)  # 落盘状态说这一年扫过 42 条：不该再去探盘

    item = proactive.maybe_notify(app, year=YEAR, now=NOW)

    assert item is not None
    call = app.proactive_exits.calls[0]
    assert call["exit"] == "done"
    assert call["button"] == (proactive.LABEL_OPEN, "open")
    assert call["artifact_id"] == "art_2026"
    assert call["do"] == ""
    assert call["payload"] == {"year": YEAR}


def test_state_total_zero_is_authoritative(app_factory, tmp_path, monkeypatch):
    """落盘状态说这一年扫过、0 条 → 就是 0 条（不再探盘、严格静默）。"""
    _write_state(tmp_path, sessions=0)
    app = app_factory(files=9)  # 探盘说「有文件」，但扫过的权威口径是 0
    probed: list[int] = []
    monkeypatch.setattr(proactive, "_year_files", lambda app, year: probed.append(year) or 9)

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []
    assert probed == []  # 权威口径在，就不探盘


# ---------------------------------------------------------------- 负样本（严格静默）

@pytest.mark.parametrize("rows, expected", [
    ([(0, True, 3), (0, True, 3), (0, True, 3)], False),
    ([(0, False, 3), (1, False, 3)], False),
    ([(0, True, 5), (1, False, 4), (1, True, 0)], False),
    ([(0, True, 2), (1, True, 2)], False),
    ([(0, True, 3), (1, True, 2)], True),
    ([(0, True, 1), (1, True, 1), (1, True, 1)], True),
])
def test_scan_and_saved_activity_agree(app_factory, monkeypatch, tmp_path, rows, expected):
    sessions = [
        Session("claude", "claude", str(i), "sample", NOW + d * 86400, NOW + d * 86400 + 1,
                human=human, turns=turns)
        for i, (d, human, turns) in enumerate(rows)
    ]
    monkeypatch.setattr(parsers, "parse_file", lambda *args, **kwargs: sessions)
    count, days, said = proactive._file_evidence(None, "sample", YEAR)
    assert proactive.worth_report(dict(sessions=count, days=len(days), messages=said)) is expected
    data = census._aggregate(sessions, year=YEAR, zone=timezone.utc, tz_name="UTC", language="zh",
                             generated_at="", files=1, bytes_=1, elapsed_ms=0, empty_note="", home=tmp_path)
    app = app_factory(files=int(not expected))
    rpc.save_state(app, {"schema": rpc.STATE_SCHEMA, "year": YEAR, "census": data})
    assert proactive.has_sessions(app, YEAR) is expected


def test_unknown_legacy_activity_requires_evidence(app_factory, tmp_path):
    _write_state(tmp_path, sessions=42)
    assert not proactive.has_sessions(app_factory(files=0), YEAR)


def test_silent_when_zero_sessions(app_factory):
    """当年 0 条有效 Session → post 一次都没被调用。"""
    app = app_factory(files=0)

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []
    assert proactive.pushed(app, YEAR) is None  # 没发就不记标记：以后有了数据还能问


def test_silent_when_all_sources_read_off(app_factory):
    """全部 ingest_sources.read_enabled == 0 → 同样静默（哪怕盘上有一堆文件）。"""
    app = app_factory(files=5, ingest=FakeIngest([{"source": "agent.claude", "read_enabled": 0},
                                                 {"source": "agent.codex", "read_enabled": 0}]))

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert app.proactive_exits.calls == []
    assert app.ingest.asked == 1


def test_one_off_source_is_enough_to_ask(app_factory):
    """只要有一个数据源开着就不是「全关」→ 照常问（严格静默不能被误伤）。"""
    app = app_factory(files=1, ingest=FakeIngest([{"source": "agent.claude", "read_enabled": 0},
                                                 {"source": "agent.codex", "read_enabled": 1}]))

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is not None
    assert len(app.proactive_exits.calls) == 1


# ---------------------------------------------------------------- 幂等

def test_idempotent_one_push_per_year(app_factory, tmp_path):
    """连调两次，第二次不发；标记落在 <数据目录>/annual_report/proactive_state.json，换年（2027）能再发。"""
    app = app_factory(files=1)

    first = proactive.maybe_notify(app, year=YEAR, now=NOW)
    second = proactive.maybe_notify(app, year=YEAR, now=NOW + 3600)

    assert first is not None and second is None
    assert len(app.proactive_exits.calls) == 1
    marks = json.loads(proactive.mark_path(app).read_text(encoding="utf-8"))
    assert marks["schema"] == proactive.MARK_SCHEMA
    assert marks["pushed"][str(YEAR)]["exit"] == "suggest"
    assert marks["pushed"][str(YEAR)]["item_id"] == "pci_test1"
    assert proactive.mark_path(app) == Path(tmp_path) / "annual_report" / "proactive_state.json"

    third = proactive.maybe_notify(app, year=YEAR + 1, now=NOW)
    assert third is not None
    assert len(app.proactive_exits.calls) == 2
    assert app.proactive_exits.calls[1]["origin"] == f"annual_report:{YEAR + 1}"
    assert set(json.loads(proactive.mark_path(app).read_text(encoding="utf-8"))["pushed"]) == {str(YEAR), str(YEAR + 1)}


def test_suppressed_by_master_switch_does_not_burn_the_year(app_factory):
    """post 返回 None（主动消息总开关关着 / 暂停）→ 不算推过：不记标记，放开之后这一年还会问。"""
    exits = FakeExits(ret=None)
    exits.ret = None  # post 明确返回 None
    app = app_factory(files=1, exits=exits)

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None
    assert len(app.proactive_exits.calls) == 1
    assert proactive.pushed(app, YEAR) is None

    exits.ret = {"item_id": "pci_retry"}
    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is not None
    assert len(app.proactive_exits.calls) == 2


def test_corrupt_mark_is_treated_as_not_pushed(app_factory):
    """标记文件坏了 → 当没推过（最多多问一次），不许因为缓存坏了就永远不问。"""
    app = app_factory(files=1)
    p = proactive.mark_path(app)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{ 这不是 json", encoding="utf-8")

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is not None
    assert len(app.proactive_exits.calls) == 1


# ---------------------------------------------------------------- 宿主缺件 / 出错

def test_app_none_returns_none():
    assert proactive.maybe_notify(None, year=YEAR, now=NOW) is None


@pytest.mark.parametrize("broken", ["no_exits", "no_post", "no_modules"])
def test_host_missing_pieces_degrades(app_factory, broken):
    """宿主缺 proactive_exits / 缺 post / 缺 modules → 软降级 return None，不抛。"""
    app = app_factory(files=1)
    if broken == "no_exits":
        delattr(app, "proactive_exits")
    elif broken == "no_post":
        app.proactive_exits = object()
    else:
        delattr(app, "modules")

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None


def test_post_raising_does_not_escape(app_factory):
    """post 自己炸了（宿主半装配）→ 记日志、return None，不许把异常带回登录 / 会话收尾那一拍。"""
    class Boom(FakeExits):
        def post(self, **kw):
            raise RuntimeError("宿主半装配")

    app = app_factory(files=1, exits=Boom())

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is None


def test_broken_state_file_does_not_break_probe(app_factory, tmp_path):
    """落盘状态半截 / 不是 JSON → 当没生成过，照常按探盘判（不抛）。"""
    p = Path(tmp_path) / "annual_report" / "state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"schema": "pam.annual_report.state/2", "year": 2026, "census": {"sessions": "坏"}}', encoding="utf-8")
    app = app_factory(files=1)

    assert proactive.maybe_notify(app, year=YEAR, now=NOW) is not None
    assert app.proactive_exits.calls[0]["exit"] == "suggest"


# ---------------------------------------------------------------- 卡上文案（§3.2 禁用词）

def test_card_texts_are_user_facing_and_clean():
    """卡上四段字不许出现 §3.2 黑名单里的词，也不许出现「会话」这种内部叫法，更不许出现 a.b.c 字段名。"""
    banned = ("AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式", "含估算来源",
              "含代理价", "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体", "Bonjour",
              "损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单", "会话")
    for generated in (False, True):
        seen, did, why, button = proactive._texts(YEAR, generated=generated, lang="zh")
        blob = f"{seen}\n{did}\n{why}\n{button[0]}"
        assert str(YEAR) in seen
        for word in banned:
            assert word not in blob
        assert "." not in blob.replace(f"{YEAR} ", "")  # 不打 a.b.c 字段名
        assert button[0] == (proactive.LABEL_OPEN if generated else proactive.LABEL_GENERATE)
        assert button[1] == ("open" if generated else "go")


# ---------------------------------------------------------------- 零新增卡种

def test_no_new_card_kind_is_created_here():
    """契约 §5「零新增卡种」：这个文件里不许有 presentations.create(...)，也不许出现建 proactive 卡的 kind 字面量。"""
    src = inspect.getsource(proactive)

    assert "presentations.create(" not in src
    assert '"proactive_card"' not in src
    assert "'proactive_card'" not in src
    assert "app.proactive_exits.post(" in src  # 唯一的出口就是它
    assert "EXITS" in src or 'exit="' in src


# ---------------------------------------------------------------- 钩子安装

class FakeBus:
    def __init__(self):
        self.observers: list = []

    def observe(self, fn) -> None:
        self.observers.append(fn)


def test_install_registers_once_and_is_idempotent(tmp_path):
    """install 只注册钩子：重复 install 幂等（观察者只有一条）；事件只看登录上线与 agent 会话结束。"""
    app = FakeApp(tmp_path, exits=FakeExits(), modules=FakeModules())
    app.bus = FakeBus()

    proactive.install(app)
    proactive.install(app)
    proactive.install(app)

    assert len(app.bus.observers) == 1
    assert getattr(app, proactive.INSTALLED_ATTR) is True

    # 不相关的事件：不排任务（_schedule 换成计数器来证）
    scheduled: list[str] = []
    app2 = FakeApp(tmp_path, exits=FakeExits(), modules=FakeModules())
    app2.bus = FakeBus()
    proactive.install(app2)
    import pam.annual_report.proactive as mod

    old = mod._schedule
    try:
        mod._schedule = lambda a, delay, reason: scheduled.append(reason)
        observer = app2.bus.observers[0]
        observer({"event": "devices.updated", "payload": {"change": "disconnected"}})
        observer({"event": "devices.updated", "payload": {"change": "renamed"}})
        observer({"event": "sessions.updated", "payload": {}})
        assert scheduled == []
        observer({"event": "devices.updated", "payload": {"change": "connected"}})
        observer({"event": "agents.session_ended", "payload": {"agent": "claude", "observations": 3}})
        assert scheduled == ["login", "session_ended"]
    finally:
        mod._schedule = old


def test_install_without_bus_or_app_is_safe(tmp_path):
    """没有事件总线 / app=None：不抛（只是没有钩子可挂）。"""
    proactive.install(None)
    app = FakeApp(tmp_path)
    proactive.install(app)


def test_observer_never_raises_to_emitter(tmp_path, monkeypatch):
    """观察者挂在同步事件链上：里面任何错都得吞掉，不能挡住发事件的一方。"""
    app = FakeApp(tmp_path, exits=FakeExits(), modules=FakeModules())
    app.bus = FakeBus()
    proactive.install(app)
    observer = app.bus.observers[0]

    def boom(*_a, **_k):
        raise RuntimeError("排任务失败")

    monkeypatch.setattr(proactive, "_schedule", boom)
    observer({"event": "agents.session_ended", "payload": {}})  # 排任务炸了：不抛
    observer({"event": "devices.updated", "payload": {"change": "connected"}})  # 同上
    observer({"event": None, "payload": None})  # 半截 / 空事件：也不抛
    observer({})  # 连 event 键都没有：依旧不抛


# ---------------------------------------------------------------- 时间口径

def test_year_of_uses_local_year():
    assert proactive.year_of(NOW) == YEAR
    assert proactive.year_of(None) >= 2026  # 不给就读现在的钟（尊重 PAM_TEST_NOW）


def test_year_defaults_to_now(app_factory):
    """不传 year → 用 now 所在的那一年（origin / payload / topic 都跟着它）。"""
    app = app_factory(files=1)

    proactive.maybe_notify(app, now=NOW)

    assert app.proactive_exits.calls[0]["origin"] == f"annual_report:{proactive.year_of(NOW)}"
    assert app.proactive_exits.calls[0]["payload"] == {"year": proactive.year_of(NOW)}
