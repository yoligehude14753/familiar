# B-llm 分模块配置自检（v3.3 §5 / §6 / §7 三段生成各自的模型）。
#
# 只测「这一段到底打到哪个 base_url / model / key」这类纯配置真值表，不联网：
# 联网口只有 urllib.request.urlopen，这里整体换成假替身；socket 也一并封死（谁偷偷连网就当场炸）。
# 分段生成真的把 caller(module) 用起来之后，模型切换只要改 env / configure()，代码一行不动。
import json
import socket
from urllib.parse import urlsplit

import pytest

from pam.annual_report import llm

BASE = "https://fake-llm.invalid/v1"
# 公开默认端点里一个本机地址都不许有（v4.2 §4）
LOCAL_MARKERS = ("127.0.0.1", "localhost", "0.0.0.0", "::1", "192.168.", "[::]")
PUBLIC_HOST = "api.deepseek.com"


def has_local_marker(text: str) -> bool:
    """这段配置是不是指着本机（回环 / 通配 / 私网段）。"""
    return any(marker in str(text) for marker in LOCAL_MARKERS)


CLEAN_ENV = (
    "ANNUAL_REPORT_LLM_API_KEY",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_BASE_URL",
    "ANNUAL_REPORT_LLM_BASE_URL",
    "ANNUAL_REPORT_LLM_MODEL",
    "ANNUAL_REPORT_LLM_CREDENTIALS_FILE",
    "ANNUAL_REPORT_LLM_CONFIG",
) + tuple(
    f"ANNUAL_REPORT_LLM_{field}_{module.upper()}"
    for field in ("BASE_URL", "MODEL", "API_KEY")
    for module in llm.MODULES
)


class FakeResp:
    """假响应：只需要 read() / close() 两个面。"""

    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body

    def close(self):
        pass


class FakeHTTP:
    """假 urlopen：按顺序回包（异常实例就抛），并记下每次收到的 request。"""

    def __init__(self, *script):
        self.script = list(script)
        self.calls = []

    @property
    def count(self):
        return len(self.calls)

    def __call__(self, req, timeout=None):
        self.calls.append(req)
        if not self.script:
            raise AssertionError("脚本用完了还在打网络")
        item = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        if isinstance(item, BaseException):
            raise item
        return FakeResp(item)

    def body(self, index=0):
        return json.loads(self.calls[index].data.decode("utf-8"))

    def url(self, index=0):
        return self.calls[index].full_url


def ok_body(content="好"):
    return json.dumps({"choices": [{"message": {"role": "assistant", "content": content}}]},
                      ensure_ascii=False).encode("utf-8")


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    """干净起步：所有相关 env 清空、进程内配置清空、凭据文件指向空文件、禁网禁睡眠。"""
    for name in CLEAN_ENV:
        monkeypatch.delenv(name, raising=False)
    llm.configure(None)
    empty = tmp_path / "empty.yaml"
    empty.write_text("version: 1\nrefs:\n  DEEPSEEK_API_KEY: EMPTY\n", encoding="utf-8")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_CREDENTIALS_FILE", str(empty))

    def no_socket(*a, **k):
        raise AssertionError("测试不许联网")

    monkeypatch.setattr(socket, "socket", no_socket)
    monkeypatch.setattr(socket, "create_connection", no_socket)
    monkeypatch.setattr(llm, "_sleep", lambda s: None)
    return tmp_path


def wire(monkeypatch, *script):
    fake = FakeHTTP(*script)
    monkeypatch.setattr(llm.urllib.request, "urlopen", fake)
    return fake


# ───────────────────────── 默认值：公开端点，不是本机、不是中转 ─────────────────────────
def test_default_is_public_endpoint(clean):
    """什么都不配 → 公开端点 https://api.deepseek.com/v1 + deepseek-chat，凭据全空时 key 为空。"""
    got = llm.settings()
    assert got["base_url"] == "https://api.deepseek.com/v1"
    assert got["model"] == "deepseek-chat"
    assert got["api_key"] == ""
    assert llm.available() is True
    assert not has_local_marker(got["base_url"])  # 默认值里不许出现任何本机地址
    assert llm._base_url() == "https://api.deepseek.com/v1"
    assert llm.model_name() == "deepseek-chat"


def test_default_is_not_relay_and_has_no_local_address(clean):
    """默认绝不能是本机地址 / 内部网关，也不能是任何中转：它就是一个公开端点（主机名对得上官方）。"""
    base = llm.settings()["base_url"]
    assert base == llm.DEFAULT_BASE_URL and llm.DEFAULT_MODEL == "deepseek-chat"
    assert "api.deepseek.com" in base  # v4.2 §4：官方公开端点就是默认值
    assert urlsplit(base).hostname == PUBLIC_HOST  # 没有第二个主机名可落
    for module in llm.MODULES:
        assert not has_local_marker(llm.settings(module)["base_url"])
        assert urlsplit(llm.settings(module)["base_url"]).hostname == PUBLIC_HOST
    assert not has_local_marker(llm.DEFAULT_MODEL)


def test_ambient_deepseek_base_url_does_not_hijack(monkeypatch, clean):
    """宿主进程里挂着的 DEEPSEEK_BASE_URL 不许改写本模块的端点：端点只认带 ANNUAL_REPORT 前缀的显式配置，
    没配就用公开默认值（谁在 shell 里 export 过一次，不该改掉整份报告打哪儿）。"""
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
    assert llm.settings()["base_url"] == llm.DEFAULT_BASE_URL
    assert llm._target(None)[0] == llm.DEFAULT_BASE_URL
    monkeypatch.setenv("ANNUAL_REPORT_LLM_BASE_URL", "https://configured.invalid/v1")  # 显式配才生效
    assert llm.settings()["base_url"] == "https://configured.invalid/v1"


def test_default_chain_is_single_hop(clean):
    """v4.2 §4：端点解析是**单跳**——显式配置的端点优先，没配就是公开默认端点；
    不再有「本机网关 → 备选网关」那条多跳降级链（第二个候选端点不存在）。"""
    target = llm._target(None)
    assert target[0] == "https://api.deepseek.com/v1" and target[1] == "deepseek-chat"
    assert not has_local_marker(target[0])
    assert not hasattr(llm, "FALLBACKS")  # 降级链的常量已经整个删掉
    assert llm._target(None, model="explicit-model")[1] == "explicit-model"

    import os
    os.environ["ANNUAL_REPORT_LLM_BASE_URL"] = BASE
    try:
        assert llm._target(None) == (BASE, "deepseek-chat", "")
    finally:
        del os.environ["ANNUAL_REPORT_LLM_BASE_URL"]


# ───────────────────────── 分模块真值表：env / configure / 显式参数 ─────────────────────────
def test_module_env_overrides_global(monkeypatch, clean):
    """分模块 env 压过全局 env：只换 semantics 的模型，端点与 key 继承全局。"""
    monkeypatch.setenv("ANNUAL_REPORT_LLM_BASE_URL", BASE)
    monkeypatch.setenv("ANNUAL_REPORT_LLM_API_KEY", "sk-global")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL", "global-model")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL_SEMANTICS", "sem-model")

    assert llm.settings("semantics") == {"base_url": BASE, "api_key": "sk-global", "model": "sem-model"}
    assert llm.settings("themes")["model"] == "global-model"  # 没配的模块继承全局
    assert llm.settings()["model"] == "global-model"


def test_module_env_for_all_three_modules(monkeypatch, clean):
    """三段各配各的：模型名、端点、key 都按模块走，互不串台。"""
    monkeypatch.setenv("ANNUAL_REPORT_LLM_BASE_URL", BASE)
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL_SEMANTICS", "m-sem")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL_THEMES", "m-themes")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL_ANGLES", "m-angles")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_BASE_URL_ANGLES", "https://angles.invalid/v1/")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_API_KEY_ANGLES", "sk-angles")

    assert llm.settings("semantics")["model"] == "m-sem"
    assert llm.settings("themes")["model"] == "m-themes"
    angles = llm.settings("angles")
    assert angles["model"] == "m-angles"
    assert angles["base_url"] == "https://angles.invalid/v1"  # 行尾斜杠剥掉
    assert angles["api_key"] == "sk-angles"


def test_configure_module_section(monkeypatch, clean):
    """configure() 的模块段：不用改 env 就能切某一段的模型。"""
    llm.configure({"semantics": {"model": "cfg-sem", "base_url": "https://cfg.invalid/v1"},
                   "default": {"base_url": BASE, "api_key": "sk-cfg-default"}})
    sem = llm.settings("semantics")
    assert sem == {"base_url": "https://cfg.invalid/v1", "api_key": "sk-cfg-default", "model": "cfg-sem"}
    assert llm.settings("themes") == {"base_url": BASE, "api_key": "sk-cfg-default",
                                      "model": llm.DEFAULT_MODEL}  # 只配了 default


def test_configure_beats_global_env(monkeypatch, clean):
    """配置字典 default 压过全局 env（优先级表里 config > 全局 env）。"""
    monkeypatch.setenv("ANNUAL_REPORT_LLM_BASE_URL", "https://from-env.invalid/v1")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL", "env-model")
    llm.configure({"default": {"model": "cfg-model"}})
    got = llm.settings()
    assert got["model"] == "cfg-model"  # 配置段赢
    assert got["base_url"] == "https://from-env.invalid/v1"  # 没配的字段继续走 env


def test_module_env_beats_configure(monkeypatch, clean):
    """分模块 env 压过 configure()（优先级表里 env 最高）。"""
    llm.configure({"semantics": {"model": "cfg-sem"}})
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL_SEMANTICS", "env-sem")
    assert llm.settings("semantics")["model"] == "env-sem"


def test_explicit_model_param_beats_everything(monkeypatch, clean):
    """显式 model 参数最狠：env / configure 全配了也压不过它。"""
    monkeypatch.setenv("ANNUAL_REPORT_LLM_BASE_URL", BASE)
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL_SEMANTICS", "env-sem")
    llm.configure({"semantics": {"model": "cfg-sem"},
                   "default": {"model": "cfg-default"}})
    fake = wire(monkeypatch, ok_body())
    llm.call("随便说一句", module="semantics", model="explicit-model")
    assert fake.body()["model"] == "explicit-model"


def test_configure_none_clears(monkeypatch, clean):
    """configure(None) 清空：切回全局 env / 内置默认。"""
    llm.configure({"semantics": {"model": "cfg-sem"}})
    assert llm.settings("semantics")["model"] == "cfg-sem"
    llm.configure(None)
    assert llm.settings("semantics")["model"] == llm.DEFAULT_MODEL


def test_configure_ignores_junk(clean):
    """脏输入不许进配置：非 dict / 非字符串 / 白名单外的字段一律丢。"""
    llm.configure({"semantics": {"model": "  sem  ", "temperature": "9", "base_url": 404},
                   "nope": "not-a-dict", None: {"model": "x"}})
    sem = llm.settings("semantics")
    assert sem["model"] == "sem"  # 值洗白，非字符串的 base_url 丢掉
    assert set(sem) == {"base_url", "api_key", "model"}  # 白名单字段，没混进 temperature
    assert sem["base_url"] == llm.DEFAULT_BASE_URL


def test_config_json_file(monkeypatch, clean):
    """ANNUAL_REPORT_LLM_CONFIG 指向的 JSON：作为最低的配置层，configure() 能盖住它。"""
    path = clean / "llm-config.json"
    path.write_text(json.dumps({"semantics": {"model": "file-sem"},
                                "default": {"base_url": "https://file.invalid/v1"}},
                               ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_CONFIG", str(path))
    assert llm.settings("semantics")["model"] == "file-sem"
    assert llm.settings("themes")["base_url"] == "https://file.invalid/v1"

    llm.configure({"semantics": {"model": "proc-sem"}})
    assert llm.settings("semantics")["model"] == "proc-sem"  # 进程内 > JSON 文件


def test_config_json_broken_is_ignored(monkeypatch, clean):
    """坏 JSON / 不存在的路径 → 当没配，不抛（一份坏配置不该让报告挂掉）。"""
    bad = clean / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_CONFIG", str(bad))
    assert llm.settings()["base_url"] == llm.DEFAULT_BASE_URL
    monkeypatch.setenv("ANNUAL_REPORT_LLM_CONFIG", str(clean / "missing.json"))
    assert llm.settings()["model"] == llm.DEFAULT_MODEL


# ───────────────────────── caller(module)：真的打到对应模型 ─────────────────────────
def test_caller_semantics_hits_semantics_model(monkeypatch, clean):
    monkeypatch.setenv("ANNUAL_REPORT_LLM_BASE_URL", BASE)
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL_SEMANTICS", "m-sem")
    fake = wire(monkeypatch, ok_body("语义好了"))
    assert llm.caller("semantics")("给我项目名") == "语义好了"
    assert fake.body()["model"] == "m-sem"
    assert fake.url() == BASE + "/chat/completions"


def test_caller_three_modules_hit_their_own_models(monkeypatch, clean):
    """三段各打自己的模型：一次跑完，逐个核对请求体里的 model。"""
    monkeypatch.setenv("ANNUAL_REPORT_LLM_BASE_URL", BASE)
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL_SEMANTICS", "m-sem")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL_THEMES", "m-themes")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL_ANGLES", "m-angles")
    fake = wire(monkeypatch, ok_body())
    for module in llm.MODULES:
        llm.caller(module)(f"{module} 的 prompt")
    assert [fake.body(i)["model"] for i in range(3)] == ["m-sem", "m-themes", "m-angles"]


def test_unconfigured_module_uses_default(monkeypatch, clean):
    """没配的模块走默认（公开端点上的 deepseek-chat），不会因为别人配了而串台。"""
    monkeypatch.setenv("ANNUAL_REPORT_LLM_BASE_URL", BASE)
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL_SEMANTICS", "m-sem")
    fake = wire(monkeypatch, ok_body())
    llm.caller("themes")("主题 prompt")
    assert fake.body()["model"] == llm.DEFAULT_MODEL


def test_caller_passes_extra_kw(monkeypatch, clean):
    """caller 的额外 kw 透传下去（system / model / timeout 都能覆盖）。"""
    monkeypatch.setenv("ANNUAL_REPORT_LLM_BASE_URL", BASE)
    fake = wire(monkeypatch, ok_body())
    llm.caller("angles")("视角 prompt", system="你是老友", model="kw-model", timeout=3.0, retries=0)
    assert fake.body()["model"] == "kw-model"
    assert fake.body()["messages"][0] == {"role": "system", "content": "你是老友"}


def test_caller_name(clean):
    """caller 自报家门：日志里能看出是哪一段。"""
    assert llm.caller("semantics").__name__ == "llm_caller_semantics"
    assert llm.caller(None).__name__ == "llm_caller_default"


# ───────────────────────── available / key 解析 ─────────────────────────
def test_available_needs_base_only(monkeypatch, clean):
    """有 base 就可用（本机网关零 key）；base 被置空才不可用。"""
    assert llm.available() is True
    assert llm.available("semantics") is True
    monkeypatch.setattr(llm, "DEFAULT_BASE_URL", "")
    assert llm.available() is False
    assert llm.call("不许发出这一发") is None


def test_key_priority_env_then_credentials(monkeypatch, clean):
    """key 优先级：ANNUAL_REPORT_LLM_API_KEY → DEEPSEEK_API_KEY → 凭据文件 refs.DEEPSEEK_API_KEY。"""
    creds = clean / "creds.yaml"
    creds.write_text("version: 1\nrefs:\n  DEEPSEEK_API_KEY: sk-file\n", encoding="utf-8")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_CREDENTIALS_FILE", str(creds))
    assert llm.settings()["api_key"] == "sk-file"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-ds")
    assert llm.settings()["api_key"] == "sk-env-ds"
    monkeypatch.setenv("ANNUAL_REPORT_LLM_API_KEY", "sk-env-annual")
    assert llm.settings()["api_key"] == "sk-env-annual"
    # 分模块 key 只影响那一段
    monkeypatch.setenv("ANNUAL_REPORT_LLM_API_KEY_THEMES", "sk-themes")
    assert llm.settings("themes")["api_key"] == "sk-themes"
    assert llm.settings("semantics")["api_key"] == "sk-env-annual"


def test_no_base_means_zero_request(monkeypatch, clean):
    """完全没有端点 → 零请求（单跳，没有别的端点可试）。"""
    monkeypatch.setattr(llm, "DEFAULT_BASE_URL", "")
    fake = wire(monkeypatch, ok_body())
    assert llm.call("不该出网") is None
    assert fake.count == 0


def test_network_failure_never_moves_to_another_host(monkeypatch, clean):
    """默认端点连不上 → 首次 + 重试 1 次都在同一个端点上，收工回 None；不换主机、不换模型（单跳）。"""
    fake = wire(monkeypatch, ConnectionError("connection refused"), ConnectionError("connection refused"),
                ok_body("不该打到任何别的地方"))
    assert llm.call("连不上就收工") is None
    assert fake.count == 2  # 首次 + 重试 1 次，没有第三发
    assert all(fake.url(i) == llm.DEFAULT_BASE_URL + "/chat/completions" for i in range(fake.count))
    assert all(fake.body(i)["model"] == "deepseek-chat" for i in range(fake.count))

    monkeypatch.setenv("ANNUAL_REPORT_LLM_BASE_URL", BASE)
    fake2 = wire(monkeypatch, ConnectionError("connection refused"),
                 ConnectionError("connection refused"), ok_body("不该到这里"))
    assert llm.call("显式端点连不上也不换") is None
    assert fake2.count == 2  # 首次 + 重试 1 次，只打显式端点
    assert all(fake2.url(i) == BASE + "/chat/completions" for i in range(fake2.count))


def test_http_error_does_not_move_to_fallback(monkeypatch, clean):
    """端点回了 4xx（key/余额这类）换端点没意义：直接收工，不偷偷换个服务再打一遍。"""
    import urllib.error

    err = urllib.error.HTTPError(llm.DEFAULT_BASE_URL + "/chat/completions", 402, "Payment Required", {}, None)
    fake = wire(monkeypatch, err, ok_body("不该打到备选"))
    assert llm.call("余额不足") is None
    assert fake.count == 1
    assert llm.last_error()["code"] == 402


# ───────────────────────── 模块级 call_json ─────────────────────────
def test_call_json_module(monkeypatch, clean):
    monkeypatch.setenv("ANNUAL_REPORT_LLM_BASE_URL", BASE)
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL_ANGLES", "m-angles")
    fake = wire(monkeypatch, ok_body('{"ok": true}'))
    assert llm.call_json("只输出 JSON", keys=("ok",), module="angles") == {"ok": True}
    assert fake.body()["model"] == "m-angles"


def test_module_key_normalization(clean):
    """模块名归一：大小写 / 前后空白随便，怪字符串一律回落默认段（不拼进 env 名）。"""
    assert llm.module_key("SEMANTICS") == "semantics"
    assert llm.module_key(" themes ") == "themes"
    assert llm.module_key(None) == ""
    assert llm.module_key("weird-name!") == ""
