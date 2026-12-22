# 测试夹具：脚本化假 LLM（按调用顺序或按规则返回文本/工具调用）、假搜索脚本、临时数据目录的 App。
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import socket
import sys
import textwrap
from pathlib import Path

import pytest

os.environ.setdefault("PAM_MIN_DISK_GB", "0")  # 磁盘护栏不看跑测试那台机器的剩余空间（要测护栏的用例自己改 cfg.min_disk_gb）
os.environ.setdefault("PAM_DISK_TIERS", "0")  # 低水位三档（diskspace.py）不看跑测试那台机器的剩余空间（要测的用例自己换假 statvfs 并打开）
os.environ.setdefault("PAM__ENGINES__AUTOSETUP", "false")  # 测试里起的 Core 不去探跑测试那台机器上的真引擎（要测自动接入的用例直接调 engines.autosetup）
# 测试进程就是评测沙箱装置：入口 entry/runtime_rpc.py 的三条 test.* 路由按显式开关才注册（PAM_TEST_MODE=1 或这个），
# 而 proto/methods.json 里它们仍在（标了 sandbox_only），对账全集的用例（test_route_table / test_contract_sync /
# test_nogroup_contract）要看到它们才等于契约表。只开注册闸、不开 PAM_TEST_MODE：执行闸还是各 handler 自己那道
# forbidden（要测「沙箱里能跑」的用例自己 setenv PAM_TEST_MODE=1，要测「产品进程没有这个方法」的用例自己 delenv 两个）。
os.environ.setdefault("PAM_EVAL_SANDBOX", "1")

from pam.app import App
from pam.conf.config import load_config
from pam.tasking.sentinel import Sentinel
from pam.model.llm import LLMResult, ToolCall
from pam.model import llm_kinds as _llm_kinds

_llm_kinds.strict_unknown_kinds = True  # 测试里调用没登记的 LLM 类别名要抛 UnknownKind（产品默认回退到全默认；见 llm_kinds._strict）

from faithful import install as _install_faithful

_install_faithful()

# .example 主机名在测试里一律解析成这个地址：它对 ipaddress 算公网（文档网段 TEST-NET 被 ipaddress 归进 is_private），是 example.com 多年的地址。
# 用例不往它真发东西（取页面都走 mock）；只是让 NXDOMAIN 或把未知域名劫持到 127.0.0.1 的 DNS 不影响结果。
EXAMPLE_HOST_ADDRESS = "93.184.216.34"
DEAD_PROXY = "http://127.0.0.1:9"
PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy")
SECRET_SUFFIXES = ("_API_KEY", "_API_KEYS", "_KEY", "_TOKEN", "_SECRET")
KEEP_PAM = ("PAM_MIN_DISK_GB", "PAM_DISK_TIERS", "PAM__ENGINES__AUTOSETUP", "PAM_TEST_", "PAM_EVAL_SANDBOX", "PAM_EXEC_BWRAP", "PAM_RESOURCE_LIMITS", "PAM_BROWSER_", "PAM_CONTRACT_WRITE")  # 测试机器本身的适配，不是数据或凭据


def _is_example_host(host) -> bool:
    return isinstance(host, str) and (host == "example" or host.endswith(".example"))


@pytest.fixture(autouse=True)
def _design_no_stat_ttl(monkeypatch):
    """design._read 线上按 STAT_TTL_S 隔一会才复查文件；测试里改了覆盖文件要立刻生效，TTL 归零（要测 TTL 的用例自己改回来）。"""
    from pam.base import design

    monkeypatch.setattr(design, "STAT_TTL_S", 0.0, raising=False)


@pytest.fixture(autouse=True)
def _legacy_unrestricted_mode(request, monkeypatch):
    """包内默认是正式版行为（policies/edition.toml unrestricted = false）；既有浏览器用例按原日常版（过验证专家自动过）写，夹具打开无限制模式。
    要测真实默认与切换的用例加 @pytest.mark.real_edition（tests/test_edition.py）。"""
    if request.node.get_closest_marker("real_edition"):
        return
    from pam.conf import edition

    monkeypatch.setattr(edition, "unrestricted", lambda: True)


@pytest.fixture(autouse=True)
def _gateway_wired(monkeypatch):
    """用例里直接 Gateway(app) 构造：serve 里由 gateway.wire / browser.attach 两个服务做的接线，这里照做一遍。"""
    from pam.base import lifecycle
    from pam.entry.gateway import Gateway

    init = Gateway.__init__

    def wired(self, app, *a, **k):
        init(self, app, *a, **k)
        ctx = lifecycle.Ctx(gw=self, serving=True)
        for s in lifecycle.collect():
            if s.name in ("gateway.wire", "browser.attach"):
                s.start(app, ctx)

    monkeypatch.setattr(Gateway, "__init__", wired)


# 出处：nanoMuse tests/conftest.py（GPL-3.0-or-later，commit f86708a）_example_hosts_resolve_offline
@pytest.fixture(autouse=True)
def _example_hosts_resolve_offline(monkeypatch):
    """.example 主机名不问 DNS，直接给固定公网地址；别的主机名（含数字地址）照常走真的 getaddrinfo。"""
    real = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        if _is_example_host(host):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (EXAMPLE_HOST_ADDRESS, port or 0))]
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.fixture(autouse=True)
def _feed_hero_fetch_offline(monkeypatch):
    """期刊卡配头图会去来源网页读 og:image（真实出网）。用例里默认把这笔请求关掉：
    写一期不该因为「测试机上能不能连 example.com」而变慢或变红；要测这条链路的用例自己 monkeypatch 回来（tests/test_feed_pipeline_fixes.py）。"""
    from pam.feeds import feed as feed_mod

    async def offline(url, cfg):
        return None

    monkeypatch.setattr(feed_mod, "_hero_from_page", offline)


@pytest.fixture(autouse=True)
def _compaction_summary_stand_in(monkeypatch):
    """压缩摘要模块 pam.turn.compaction_summary 由另一条线提供：还没合进来时装上按约定接口的替身（走 fake_llm 的 compaction 角色）。"""
    import importlib.util

    if importlib.util.find_spec("pam.turn.compaction_summary") is None:
        from compaction_fakes import install_fake_summary

        install_fake_summary(monkeypatch)
    yield


@pytest.fixture(autouse=True)
def _fresh_resource_quota():
    """执行资源配额是进程级一份（pam.jobs.resources.shared）：用例改过的容量 / 留下的票不带进下一个用例。"""
    from pam.jobs import policy, resources

    resources.shared().clear()
    yield
    policy.reset()
    resources.shared().clear()


@pytest.fixture(autouse=True)
def _not_shutting_down():
    """shutdown.begin() 是进程级标记（正常关停）：测关停的用例立了它，后面的用例不能当成还在关停。"""
    from pam.entry import layer_wiring
    from pam.runtime import shutdown

    shutdown.reset()
    layer_wiring.reset_all()  # X05：向低层的 6 个登记口每个用例复位，由 app 夹具装配时重新登记
    yield
    shutdown.reset()
    layer_wiring.reset_all()


# 手机那一族（phone.use / 排队中心 / 读页 / 截图路由）的进程级内存账：键是会话 id、node_id、run_id、屏幕指纹、模型别名，
# 而用例之间这些值高度重复（"main" / "phone-1" / "淘宝看物流" / 同一个 App 包名）。不清的话「单跑绿、批量红」：
#   · query_cache._SESSIONS：同一个会话同一个 goal 第 2 次派单直接回上一例的摘要（含**上一例的 run_id**），
#     用例拿它去 phone_use.RUNS 找，那一例的 Run 早没了 → StopIteration / None.phase / AttributeError（219 条里的大头）。
#   · session_state._STATES：导航历史 / 当前屏进 query_cache 的键，也决定「这屏点过了」。
#   · phone_use.RUNS/CENTERS/CONSENTS/CAPS…：进程里第二份「任务表」和排队中心，上一例没结束的 run 还在排队挡着下一例。
#   · venue.APPS：node_id -> 手机装了哪些 App，上一例的假 App 清单会被下一例的「该不该在手机上做」当成真的。
# 只清测试进程里的内存状态（产品代码一行不改）：产品的账本来就活在一个 App 的生命里，用例各起一个 App，这里对着同一个口径复位。
_PHONE_MEMORY: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("pam.phone.phone_use", ("RUNS", "CENTERS", "CAPS", "CONSENTS", "PENDING_CANCELS", "A11Y_DOWN", "_SEEN_NODES", "_BOOTED", "ACKED")),
    ("pam.phone.phone_card", ("_SAID", "_TITLE", "_WATCH", "_FRAME", "_ENDED", "_SCREEN", "_STEERED")),
    ("pam.phone.phone_pay", ("_READS", "_READ_WITH_DETAIL", "_STATE", "_REMIND", "_FAILS", "_EVIDENCE")),
    ("pam.phone.llm_proxy", ("GRANTS",)),
    ("pam.model.vision_route", ("_LEARNED", "_DESC", "_CAPS")),
    ("pam.turn.venue", ("APPS", "_REFRESH")),
    ("pam.tools.phone", ("UPLOADS",)),
)


def reset_phone_memory() -> None:
    """把手机那一族的进程级内存账按「新 App、新会话」的口径清一遍（用例前后各一次）。"""
    from importlib import import_module

    import pam.phone.phone_use as phone_use
    from pam.phone import pay_latch, query_cache, session_state

    query_cache.reset()  # 重复查询抑制的摘要：跨用例复用就是回上一例的 run_id
    pay_latch.reset()  # 段级付款闩：会话 id 常是 "main"，跨用例复用就是回上一例那条「等他确认」（fix-pay-latch）
    session_state.reset()  # 导航历史、当前屏
    for mod, names in _PHONE_MEMORY:
        m = import_module(mod)
        for name in names:
            d = getattr(m, name, None)
            if d is not None:
                d.clear()
    # 事件循环是每个用例一个：上一例的 _APP 指向已经关掉的 App，留着会让 list_view 的兜底读到死对象
    phone_use._APP = None


@pytest.fixture(autouse=True)
def _phone_memory_isolated():
    """手机那一族的模块级内存状态每个用例前后复位：单跑 = 批量跑（-n 2 --dist loadfile 时一个 worker 里连跑多个文件）。
    用例自己要在同一进程里验「跨调用累积」的，直接调 _dispatch / 具体函数，别挂在 phone.use 工具上（那个会进 query_cache）。"""
    reset_phone_memory()
    yield
    reset_phone_memory()


# 出处：nanoMuse tests/conftest.py（GPL-3.0-or-later，commit f86708a）_own_environment / dead_proxy，改成 FAMILIAR 的变量并对所有用例生效
@pytest.fixture(autouse=True)
def _own_environment(monkeypatch, request, tmp_path_factory):
    """开发机 shell 里的东西不进测试：模型 / 服务 key、PAM_HOME 等指到真数据的变量、
    DIARY_*、代理。代理换成谁都不接的 127.0.0.1:9：用例过了就说明请求没走环境代理（FAMILIAR 的出站一律 trust_env=False，模型出口走 [llm] egress_proxy）。
    要某个变量的用例自己 monkeypatch.setenv。live 用例要真网络，不动。"""
    if request.node.get_closest_marker("live"):
        return
    for name in list(os.environ):
        if name in PROXY_VARS or name.startswith("DIARY_") or name in ("HA_SHARE_RELAY_URL", "HA_RELAY_URL") \
                or (name.startswith("PAM_") and not name.startswith(KEEP_PAM)) \
                or (name.endswith(SECRET_SUFFIXES) and not name.startswith("GIT_")):
            monkeypatch.delenv(name, raising=False)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, DEAD_PROXY)
    # 用例按「平台组有 provider」写（临时数据目录的默认配置带开发机隧道）；测用户机器默认配置的用例自己 delenv
    monkeypatch.setenv("TMPDIR", str(tmp_path_factory.mktemp("tmpdir")))  # 临时目录每个用例一个空的：扫「临时目录残留」的代码（runtime.ui / reconcile）不看机器上别的进程留在 /tmp 里的东西
    monkeypatch.setenv("PAM_DEV_PROVIDERS", "1")
    monkeypatch.setenv("PAM_ASR_AUTOSTAGE", "0")  # 安卓设备连上 / serve 启动不去官方托管下识别模型（test_asr_dist 自己打开、指到本地假托管）


class FakeLLM:
    """responder(messages, role, tools) -> str | dict(text=..., tool_calls=[(name, args), ...])；
    也可 push() 预排队按顺序返回。记录所有调用到 self.calls。"""

    def __init__(self):
        self.queue: list = []
        self.calls: list[dict] = []
        self.responder = None
        self.hook = None  # async hook(messages) 在返回前执行（用于测试取消等）
        self.ledger = None  # app fixture 接上：假模型不经 llm.chat 记账，自己写一行用量（会话 / 来源取 ledger.scope 里设的；旧 App.record_usage 已删）

    def push(self, *items):
        self.queue.extend(items)

    async def chat(self, messages, *, role="chat", tools=None, on_text=None, model=None, temperature=None, max_tokens=None, **kw):
        self.calls.append({"messages": messages, "role": role, "tools": tools, **kw})
        if self.hook:
            await self.hook(messages)
        if self.queue:
            item = self.queue.pop(0)
        elif self.responder:
            item = self.responder(messages, role, tools)
        else:
            item = "好的。"
        if callable(item):
            item = item(messages, role, tools)
        if isinstance(item, str):
            item = {"text": item}
        text = item.get("text", "")
        rs, on_r = item.get("reasoning", ""), kw.get("on_reasoning")  # 会思考的模型：思考先逐块流出，开始写正文前推一次 None（同 LLMClient）
        if rs and on_r:
            for i in range(0, len(rs), 8):
                on_r(rs[i : i + 8])
            on_r(None)
        if text and on_text:
            for i in range(0, len(text), 8):  # 模拟流式增量
                r = on_text(text[i : i + 8])
                if hasattr(r, "__await__"):
                    await r
        calls = [ToolCall(id=f"call_{len(self.calls)}_{i}", name=n, arguments=json.dumps(a, ensure_ascii=False))
                 for i, (n, a) in enumerate(item.get("tool_calls", []))]
        if self.ledger is not None:
            self.ledger.record(role=role, model="fake-model", prompt=10, completion=5)
        return LLMResult(text=text, tool_calls=calls, model="fake-model", usage={"prompt_tokens": 10, "completion_tokens": 5})

    async def chat_json(self, messages, *, role, model=None, kind=None):
        r = await self.chat(messages, role=role, model=model)
        from pam.model import llm_json

        v = llm_json.extract(r.text)
        if v is None:
            return json.loads((r.text or "").strip())  # 同真 chat_json：取不到抛 ValueError
        return v


FAKE_SEARCH = textwrap.dedent('''
    import json, sys
    q = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--query=")), None) or sys.argv[sys.argv.index("--query") + 1]
    print(json.dumps({"query": q, "answer": "fake answer",
      "webSearchResults": [
        {"title": "", "url": "https://example.com/agent-news-1", "preview": "Published: 2026-10-25\\n# Agent 新闻一\\n个人助理 agent 发布了主动提醒功能。"},
        {"title": "Agent 新闻二", "url": "https://example.com/agent-news-2", "preview": "某开源项目支持定时任务。"}],
      "xposts": [{"name": "alice", "username": "alice", "postId": "123", "text": "agents are getting proactive", "createTime": "2026-10-26T00:00:00Z"}]}))
''')


@pytest.fixture
def fake_llm():
    return FakeLLM()


@pytest.fixture
def stream_frames(monkeypatch):
    """进程内用例看 stream v2 实际推出的增量帧（stream.frame）：正文与思考只经消息流，不进事件总线、不入 events 表。"""
    from pam.store.stream_v2 import MessageStream

    frames: list[dict] = []
    original_append = MessageStream.append

    def recording_append(self, payload, **kwargs):
        frame = original_append(self, payload, **kwargs)
        if frame:
            frames.append(frame)
        return frame

    monkeypatch.setattr(MessageStream, "append", recording_append)
    return frames


def streamed_text(frames: list[dict], message_id: str | None = None, channel: str = "text") -> str:
    """stream_frames 里某条消息（不给就是全部）某个通道拼起来的文字；思考通道用 channel="reasoning:<id>" 或 "reasoning" 前缀匹配。"""
    return "".join(f["text"] for f in frames
                   if (f["channel"] == channel or (channel == "reasoning" and f["channel"].startswith("reasoning:")))
                   and (message_id is None or f["message_id"] == message_id))


@pytest.fixture(autouse=True)
def _kind_floors(request, monkeypatch):
    """类别配置的护栏下限（timeout_s ≥ 1、max_tokens ≥ 16）只管线上的覆盖文件；别的测试要用 0.05 秒这类小超时跑得快，这里放开。验下限本身的 test_llm_kinds_check 用真值。"""
    if request.module.__name__.rsplit(".", 1)[-1] != "test_llm_kinds_check":
        from pam.model import llm_kinds

        monkeypatch.setattr(llm_kinds, "MIN_TIMEOUT_S", 0.001)
        monkeypatch.setattr(llm_kinds, "MIN_MAX_TOKENS", 1)


LIVE = os.environ.get("PAM_LIVE") == "1"  # 收集时读：_own_environment 之后会清掉 PAM_*

# 测试里的「本机客户端」口令（对应真实部署 <数据目录>/core.json 的 token 与 X-Pam-Local 头）：
# trust.auto_login_ok 只认「带对本机口令的回环直连」和「同源的本机控制台页面」，不再认“对端是回环”这件事本身。
TEST_LOCAL_TOKEN = "test-local-cli-token"


def pytest_configure(config):
    config.addinivalue_line("markers", "cfg(**fields): 覆盖 app 夹具的 Config 字段，例如 @pytest.mark.cfg(modules={'diaries': True})")
    config.addinivalue_line("markers", "option_agent: 开着「选项补全」（pam.option_agent，回复像在问他选择时多调一次选项模型）。默认关：免得别的用例里问句式回复多出一次模型调用、改了它们数的调用次数")
    config.addinivalue_line("markers", "live: 要真网络 / 真服务的用例；默认跳过，PAM_LIVE=1 uv run pytest -m live 才跑")
    config.addinivalue_line("markers", "real_edition: 不打开无限制模式，按包内默认（正式版行为）与真实的 policies/edition.toml 覆盖跑")


@pytest.fixture(autouse=True)
def _option_agent_off(request, monkeypatch):
    """选项补全默认关（和别的用例无关）；要测它的用例标 @pytest.mark.option_agent（test_option_unify / test_stale_reminder_options）。"""
    if request.node.get_closest_marker("option_agent"):
        return
    from pam.turn import option_agent

    real = option_agent._pol
    monkeypatch.setattr(option_agent, "_pol", lambda k, d: False if k == "agent" else real(k, d))


def pytest_collection_modifyitems(config, items):
    if not LIVE:
        skip = pytest.mark.skip(reason="live 用例：PAM_LIVE=1 才跑")
        for item in items:
            if item.get_closest_marker("live"):
                item.add_marker(skip)
    _skip_group_variant(items)
    _skip_private_tooling(items)


# 整文件都在验私有工具（ops/ 与 site/ 里的脚本、生成器、棘轮）的测试：导出到开源仓时那些目录整棵不在，
# 用例连第一步都跨不过去（不是「行为变了」而是「被测对象没了」）。值 = 该文件必须存在的那个目录。
# 私有树里目录都在 → 这一跳不生效，照旧全量真跑；导出的开源仓里 → 整文件挂一条 skip，看得见、不被静默丢弃。
_PRIVATE_TOOLING_TESTS: dict[str, str] = {
    "test_ops_scripts.py": "ops",                 # 每日冷备 / 自托管安装 / 发版 OTA 这些 ops 脚本
    "test_move_module.py": "ops/ci",              # 搬家引擎
    "test_governance_ratchets.py": "ops/ci",      # 治理棘轮的统一入口 check_ratchets.sh
    "test_ratchet_misc.py": "ops/ci",             # 旧写法「只减不增」基线
    "test_error_discipline.py": "ops/ci",         # 吞错写操作棘轮 ratchet_write_swallow.py
    "test_sensitive_defaults.py": "ops/ci",       # 敏感默认值棘轮 ratchet_sensitive_default.py
    "test_rename_ledger_docs.py": "ops/ci",       # 改名账本 rename_ledger.py
    "test_home_direct_path.py": "ops",            # 家里直连（DDNS / Caddy）运维脚本
    "test_gen_site_docs.py": "site/agent-prompt",  # 官网文档生成器与它的产物
}


def _skip_private_tooling(items) -> None:
    """开源仓（不带 ops/ 与 site/）下，私有工具的验收脚本按文件整体跳过。"""
    tree = Path(__file__).resolve().parents[2]
    missing = {name: rel for name, rel in _PRIVATE_TOOLING_TESTS.items() if not (tree / rel).is_dir()}
    if not missing:
        return
    for item in items:
        name = Path(str(item.fspath)).name
        rel = missing.get(name)
        if rel is not None:
            item.add_marker(pytest.mark.skip(reason=f"{rel}/ 私有工具不在开源仓（私有覆盖层注入）"))


def _skip_group_variant(items) -> None:
    """无 Group 构建（PAM_GROUP=0，core/src/pam/conf/group_variant.py）下 tests/group 整目录 skip。

    为什么是 skip 而不是「让它们绿」：那些用例测的是 Group 那 5 个模块（团队 / 项目 / 迭代 / 检视 / 只读链接）的功能，
    而无 Group 版里这 5 个 RPC 域**根本没登记**（45 个方法一律 unknown_method）、模块清单里也没有它们。
    拿它们去跑无 Group 版只能在第一步撞上「没有方法」，为了让它变绿去绕过装配门控就是伪造证据。
    无 Group 版真正该验的东西在 tests/test_group_variant.py（开关解析、四处装配门控、45 条 unknown_method、
    路由表不变、事件不发、devices 无成员字段、onboarding 不变）与 tests/test_nogroup_contract.py（与契约产物对账）。

    这里读的是**收集时**的环境变量：_own_environment 那个夹具在每个用例前才清 PAM_*，
    所以 `PAM_GROUP=0 pytest tests/group` 能按真实变体决定 skip，不受夹具清理影响。"""
    from pam.conf import group_variant

    if group_variant.current():
        return
    skip = pytest.mark.skip(reason="PAM_GROUP=0（无 Group 构建）：tests/group 测的是 Group 5 个模块，这一份构建里它们不存在")
    for item in items:
        if Path(str(item.fspath)).parent.name == "group":
            item.add_marker(skip)


_WS_TEMPLATES: dict[str, Path] = {}


def _ws_template(tmp_factory, lang: str) -> Path:
    """每个进程按语言建一次已初始化的工作区（git init + 种子 skills/connectors 三次提交，约 0.7 s 子进程），之后每个用例拷一份。
    种子按内容哈希判断，拷来的副本 init 时不再提交。"""
    if lang not in _WS_TEMPLATES:
        cfg = load_config(tmp_factory.mktemp(f"ws-template-{lang}") / "pam")
        cfg.language = lang
        cfg.include_machine_status = False
        a = App(cfg, llm=FakeLLM())
        a.init()
        a.ws.flush()
        close_app(a)
        _WS_TEMPLATES[lang] = cfg.workspace
    return _WS_TEMPLATES[lang]


@pytest.fixture
def app(tmp_path: Path, fake_llm, request, tmp_path_factory):
    script = tmp_path / "fake_search.py"
    script.write_text(FAKE_SEARCH)
    cfg_dir = tmp_path / "pam"
    cfg = load_config(cfg_dir)
    cfg.search_script = script
    cfg.search_python = sys.executable
    cfg.search_backends = ["grok"]  # 只用假脚本，不连 bing / duckduckgo（多后端见 test_web_search.py）
    cfg.include_machine_status = False
    cfg.approval_timeout_s = 5
    cfg.auto_login = True  # 新装默认不免口令（Q10，config.toml 的 [auth] auto_login = false）；既有用例按免口令写，夹具恢复旧默认。新默认由 test_profile_seed.py 直接走 load_config 验
    cfg.relay_auto = False  # 不在 serve() 里自动登记官方中继（self_relay.auto_enable；用例要测时自己打开并给假中继）
    # 新装默认数据源全关、agent_ingest 模块关（B36，config.toml 的 [sources] / [modules]）；既有用例按「登记即读、模块开」写，夹具恢复旧默认，
    # 新默认由 test_source_defaults.py 直接走 load_config 验。要测新装行为的用例加 @pytest.mark.cfg(source_default_read=False, ...) 自行覆盖
    cfg.source_default_read = True
    cfg.source_default_sync = True
    # 新装默认「询问」（B10，config.toml 的 [permissions] / [sources] media_text_default）：既有用例按旧行为写，夹具恢复旧默认；新默认由 test_permission_defaults.py 直接走 load_config 验
    cfg.media_text_default = True
    cfg.exec_ask_all = False
    cfg.images_cloud_default = "allow"
    cfg.share_link_ask = False
    cfg.share_link_ttl_days = 0
    cfg.skill_install_ask = False
    cfg.calendar_write_ask = False
    cfg.voice_model_ask = False
    for seeded_module in ("agent_ingest", "diaries", "relationships", "computer_use", "im_patrol"):  # 新装种子写关的模块：夹具回到注册表默认，既有用例按旧默认写；新装值由 test_profile_seed.py 验
        cfg.modules.pop(seeded_module, None)
    for m in request.node.iter_markers("cfg"):
        for k, v in m.kwargs.items():
            setattr(cfg, k, v)
    if cfg.desktop_runtime != "local" and not cfg.workspace.exists():
        shutil.copytree(_ws_template(tmp_path_factory, cfg.language), cfg.workspace, symlinks=True)
    a = App(cfg, llm=fake_llm)
    a.local_token = TEST_LOCAL_TOKEN  # 本机命令行口令（真实 Core 由 cli.py 写 app.local_token）：夹具里的“本机客户端”带它进门
    fake_llm.ledger = a.ledger
    a.sentinel.poll_s = 0.05
    a.init()
    a.ws.flush()  # 版本库在后台建（workspace.init 不等）：用例里直接查 git 的要等它建好
    a.internal_events = []  # 只在进程内传的事件（events.INTERNAL）不写 events 表，用例从这里核对：internal_events(app, 名字)
    a.bus.observe(lambda ev: a.internal_events.append(ev) if ev.get("internal") else None)
    yield a
    drain_probes(a)
    drain_heavy(a)
    close_app(a)
    from pam.phone import phone_use
    from pam.jobs import pipeline

    for rid in [rid for rid, w in pipeline.ACTIVE.items() if w.app is a]:
        pipeline.ACTIVE.pop(rid, None)  # 进程级的进行中管线表：关掉的 app 留下的没收尾的，不让同一 xdist worker 的下一个用例碰到

    phone_use.RUNS.clear()  # 模块级的手机任务表：上一个用例没收尾的任务会被下一个用例的交回回合当成「没交回的结果」


def close_app(a) -> None:
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(a.close())
    finally:
        loop.close()


def drain_probes(a) -> None:
    """用例收尾：后台探测（读平台组的引擎自报、分享预热）先在它自己那个循环里取消、等收尾，再关循环。
    不等的话，pytest-asyncio 关循环那一刻还在连接的 httpx 请求会在 anyio 的 TaskGroup 里留一个没 awaited 的 try_connect 协程：
    GC 什么时候碰到它不确定，RuntimeWarning 就落到随便哪一行（真实出现过 modules/__init__.py:120 这种和 HTTP 毫无关系的行）。"""
    ms = getattr(a, "model_sources", None)
    tasks = [t for t in getattr(ms, "_plat_tasks", ()) if not t.done()] if ms is not None else []
    if not tasks:
        return
    loop = tasks[0].get_loop()
    if loop.is_closed() or loop.is_running():  # 循环已经关了（任务随它一起没了）或还在跑（不能从外面插队）
        return
    loop.run_until_complete(ms.aclose())


def drain_heavy(a, deadline_s: float = 5.0) -> None:
    """用例收尾：和 gateway 关停同一条路（jm.stop_heavy）先把还在跑的重活（记一笔后台重建检索索引的子进程等）单个取消、等它们收完，再让事件循环关。
    不做这一步，pytest-asyncio 关循环时一次性取消全部任务，其中包括 asyncio 自己起子进程时内部的 _connect_pipes 任务：那一刻若有重活正在起子进程，
    子进程传输永远等不到管道收尾，_drive 卡在 transp._wait()，循环收不了尾，整个 xdist worker 挂死（并发下才出现：起子进程慢，用例已经收尾）。"""
    heavy = a.job_manager._heavy
    live = [e.task for e in heavy._inflight.values() if not e.task.done()] if heavy is not None else []
    if not live:
        return
    loop = live[0].get_loop()
    if loop.is_closed() or loop.is_running():
        return
    loop.run_until_complete(asyncio.wait_for(a.job_manager.stop_heavy(deadline_s), deadline_s + 5))
    assert not a.job_manager.heavy_runner.running(), f"重活没收完：{a.job_manager.heavy_runner.running()}"


def internal_events(app, name: str) -> list[dict]:
    """这个用例里发过的某个进程内事件的 payload（按发出顺序）。"""
    return [json.loads(json.dumps(e["payload"], default=str)) for e in app.internal_events if e["event"] == name]


def modules_on(*ids: str):
    """整个测试文件测的是某些默认关的模块开着时的行为：文件里写 `_mods = modules_on("companion")`，用到 app 的用例开头显式打开。"""
    @pytest.fixture(autouse=True)
    def _modules_on(request):
        if "app" in request.fixturenames:
            a = request.getfixturevalue("app")
            for mid in ids:
                a.modules.set(mid, True)
    return _modules_on


def unwrap_external(content: str) -> str:
    """去掉外部内容包（<<<外部内容 …>>> / 来源：… / <<<外部内容结束 …>>>），回里面的正文；没包原样回。"""
    if not content.startswith("<<<外部内容"):
        return content
    return "\n".join(content.split("\n")[2:-1])


@pytest.fixture(autouse=True)
def _vet_off(monkeypatch):
    """chat.vet（pam.vet）是回复发出前多一次模型调用：默认关，免得每个带工具的用例都多吃一条假模型的排队回复；要测它的用例请 `vet_on` fixture。"""
    from pam.turn import vet

    monkeypatch.setitem(vet.DEFAULTS, "enabled", False)


@pytest.fixture
def vet_on(monkeypatch, fake_llm):
    """打开 chat.vet 并让假模型按用例脚本回答核对：vet_on(consistent=True) 或 vet_on(reply="修正后的回复", issues=[...])，返回收到的核对请求列表（system 提示全文）。"""
    from pam.turn import vet

    monkeypatch.setitem(vet.DEFAULTS, "enabled", True)
    seen: list[str] = []

    def script(consistent: bool = True, reply: str = "", issues: list[str] | None = None):
        def responder(messages, role, tools):
            if "回复发出前的核对员" in str(messages[0].get("content")):
                seen.append(messages[0]["content"])
                return json.dumps({"consistent": consistent, "issues": issues or [], "reply": reply}, ensure_ascii=False)
            if "你只回答一件事" in str(messages[0].get("content")):  # N18：只有常驻事实时先问范围；这里一律答「都谈到了」，让用例脚本的完整核对照常跑
                return json.dumps({"claims": ["phone_usable", "last_read"]})
            return "好的。"
        fake_llm.responder = responder
        return seen

    return script


def tool_call(name: str, **args) -> dict:
    return {"text": "", "tool_calls": [(name, args)]}


def hold_turn(agent, sid: str, task=None, *, visible: bool | None = None, run: dict | None = None,
              input_message_id: str | None = None, state: dict | None = None):
    """测试里模拟「这个会话正有一次运行占着」：走 TurnRegistry 的公开入口占住并登记，返回句柄；收尾用 agent.turns.finish(句柄, ...)。"""
    from pam.store.db import new_id

    handle = agent.turns.claim(sid, new_id("run"))
    assert not isinstance(handle, BaseException), handle
    agent.turns.bind(handle, task, input_message_id, state, visible=visible, run=run)
    return handle


def finish(**data) -> dict:
    """管线步骤交结果：pam.finish_step（线上名 pam__finish_step）。"""
    return tool_call("pam__finish_step", **data)


def schema_names(schemas) -> set[str]:
    """把 OpenAI action schema 展开成工具显示名。"""
    names = set()
    for schema in schemas:
        function = schema.get("function", {})
        name = str(function.get("name") or "").replace("__", ".")
        if not name:
            continue
        actions = function.get("parameters", {}).get("properties", {}).get("action", {}).get("enum")
        if actions:
            names.update(f"{name}.{action}" for action in actions)
        else:
            names.add(name)
    return names


def bg_tasks(*prefixes: str) -> list:
    """jobs/bg.py 登记里名字以这些前缀开头、还没结束的任务（M55：各模块自己的「任务集合」都并进了这一本账）。不给前缀 = 全部。"""
    from pam.jobs import bg

    return [t for p in (prefixes or ("",)) for t in bg.pending(p)]


def gw_tasks() -> list:
    """网关和 RPC 起的后台任务（原 gw.tasks）。"""
    return bg_tasks("gateway.", "rpc.", "relay.", "asr_dist.", "once:asr")


def agent_tasks() -> list:
    """Agent 起的交回 / 续跑 / 重启后接着做的任务（原 agent._bg）。"""
    return bg_tasks("agent.")


def hybrid_tasks() -> list:
    """桌面混合起的任务（原 DesktopHybrid._children）。"""
    return bg_tasks("hybrid.")


async def wait_background(app, timeout=10):
    """等所有当前子 agent、后台进程和 handoff 回合完成。"""
    def pending():
        tasks = [*app.subagents.tasks.values(), *(item.get("task") for item in app.procs.items.values()), *agent_tasks()]
        return {task for task in tasks if task is not None and not task.done()}

    async with asyncio.timeout(timeout):
        while tasks := pending():
            await asyncio.gather(*tasks, return_exceptions=True)


def turn_context(messages) -> str:
    """这一轮输入前面那条本轮上下文（记忆检索、相关目标、清单、现在几点、本轮指令；docs/design/prompt-prefix.md），没有就空。"""
    return next((m["content"] for m in reversed(messages) if m["role"] == "user" and isinstance(m["content"], str)
                 and m["content"].startswith("# 本轮上下文")), "")


def prompt_of(messages) -> str:
    """这一轮模型拿到的全部指令：系统提示 + 本轮上下文。"""
    ctx = turn_context(messages)
    return messages[0]["content"] + ("\n\n" + ctx if ctx else "")


def chat_rows(messages) -> list[dict]:
    """去掉本轮上下文那条之后的消息（只看历史与输入时用）。"""
    return [m for m in messages if not (m["role"] == "user" and isinstance(m["content"], str) and m["content"].startswith("# 本轮上下文"))]


def step_of(messages) -> str:
    """从管线步骤的系统提示里取 "<workflow>/<step>"；不是管线步骤返回 ""。"""
    m = re.search(r"后台管线里的一个内部步骤（(\w+) / (\w+)）", messages[0]["content"])
    return f"{m.group(1)}/{m.group(2)}" if m else ""




@pytest.fixture
def read_says_not_pay(monkeypatch):
    """手机操作器用例里读屏模型说「这一屏不是付款页」（M62 付款硬判定读的就是它）：这些用例测的是点击 / 知识 / 路由，不是付款，
    读屏不另外脚本化，免得多出来的读页调用吃掉脚本里的下一条回复。读屏真的读不出 / 判到付款的语义在 test_phone_pay_force.py。"""
    from pam.phone import phone_risk

    async def page(app, run):
        return {"kind": "other", "charges_now": False, "primary_action": None}

    monkeypatch.setattr(phone_risk, "_page_for", page)


def mk(app, cls, **extra):
    """测试里按装配方式构造服务（App._mk）：服务要哪几样就传哪几样，extra 可覆盖。"""
    return app._mk(cls, **extra)


def ui_rows(app):
    """运行中心现在的行（runs.status.jobs_ui）：平铺的行 + 生成卡片汇总里的逐条。"""
    from pam.jobs import ui as jobs_ui

    u = jobs_ui.payload(app)
    return u["rows"] + (u["card_gen"]["items"] if u["card_gen"] else [])


def grants_of(app, v) -> list[dict]:
    """待批卡上的放权范围（Sentinel.grant_options）：审批 view 不再下发 grant_options（M59，端上读 options[].scope / value），测试按库里的行取。"""
    row = app.db.one("SELECT * FROM approvals WHERE approval_id=?", (v["approval_id"],))
    if not row or row["status"] != "pending":
        return []
    return Sentinel.grant_options(row["tool"], json.loads(row["card"] or "{}"), json.loads(row["scope"] or "{}"))


@pytest.fixture(autouse=True)
def _tap_effect_model_not_connected(monkeypatch):
    """outbound 点按的复核（phone_risk.recheck_outbound）要调一次读屏模型；测试里的假模型是按顺序出牌的队列，多一次调用会抢走别的步骤的回复。
    默认当「模型没接上」（None → 照常出卡，与复核上线前一致）；测 outbound 复核的用例（test_phone_tap_risk）自己再 monkeypatch 成要的答案。"""
    from pam.phone import phone_risk

    async def not_connected(app, run, p):
        return None

    monkeypatch.setattr(phone_risk, "_model_effect", not_connected)
