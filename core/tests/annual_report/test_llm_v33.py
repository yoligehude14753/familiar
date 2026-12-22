# B-llm（v3.3 契约 §5 / §6 / §7）自检：真模型客户端的取 key 优先级、请求形状、重试与失败收口。
# 全程离线：联网口只有 urllib.request.urlopen 一处，本文件把整个套接字层也关掉（socket.socket 一律报错），
# 谁要是偷偷联网就会当场炸，而不是悄悄跑通。退避睡眠同样换掉，用例不会真的等。
import json
import socket
import threading
import urllib.error
from urllib.parse import urlsplit

import pytest

from pam.annual_report import llm

BASE = "https://fake-llm.invalid/v1"
ENV_KEYS = (
    "ANNUAL_REPORT_LLM_API_KEY",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_BASE_URL",
    "ANNUAL_REPORT_LLM_BASE_URL",
    "ANNUAL_REPORT_LLM_MODEL",
    "ANNUAL_REPORT_LLM_CREDENTIALS_FILE",
    "ANNUAL_REPORT_LLM_CONFIG",
) + tuple(
    # 分模块 env 也要清干净：谁在自己 shell 里配过 semantics/themes/angles，都不许漏进用例
    f"ANNUAL_REPORT_LLM_{field}_{module.upper()}"
    for field in ("BASE_URL", "MODEL", "API_KEY")
    for module in llm.MODULES
)
GOOD_TEXT = "  今年的关键词是发版。  "  # 前后空白应被剥掉
# 公开默认端点里一个本机地址都不许有（v4.2 §4：默认就是 https://api.deepseek.com/v1）
LOCAL_MARKERS = ("127.0.0.1", "localhost", "0.0.0.0", "::1", "192.168.", "[::]")
PUBLIC_HOST = "api.deepseek.com"


def has_local_marker(text: str) -> bool:
    """这段配置是不是指着本机（回环 / 通配 / 私网段）。"""
    return any(marker in str(text) for marker in LOCAL_MARKERS)


# ───────────────────────── 夹具 ─────────────────────────
class FakeResp:
    """假响应：只给 read() / close()，和 urllib 的返回对象在被用到的那两个面上等价。"""

    def __init__(self, body):
        self._body = body
        self.closed = False

    def read(self):
        return self._body

    def close(self):
        self.closed = True


class FakeHTTP:
    """假的 urlopen：按脚本逐次回包。脚本项是异常实例就抛，否则当响应体包成 FakeResp。

    顺带记下每次(urlopen 收到的 request, timeout)，用来验请求头 / 端点 / 重试次数。
    """

    def __init__(self, *script):
        self.script = list(script)
        self.calls = []

    @property
    def count(self):
        return len(self.calls)

    def __call__(self, req, timeout=None):
        self.calls.append((req, timeout))
        if not self.script:
            raise AssertionError("脚本用完了还在打网络")
        item = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        if isinstance(item, BaseException):
            raise item
        return FakeResp(item)


def ok_body(content=GOOD_TEXT, model="deepseek-chat"):
    """一份形状正确的 OpenAI 兼容回包。"""
    return json.dumps(
        {"id": "chatcmpl-fake", "object": "chat.completion", "model": model,
         "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                      "finish_reason": "stop"}]},
        ensure_ascii=False,
    ).encode("utf-8")


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    """每个用例都从干净的离线环境起步：清掉真机的 key / 端点，凭据文件指到空文件，禁网 + 禁睡眠。"""
    for name in ENV_KEYS:
        monkeypatch.delenv(name, raising=False)
    llm.configure(None)  # 进程内配置同样是全局状态，用例之间必须清干净
    empty_creds = tmp_path / "no-credentials.yaml"
    empty_creds.write_text("version: 1\nrefs:\n  DEEPSEEK_API_KEY: EMPTY\n", encoding="utf-8")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_CREDENTIALS_FILE", str(empty_creds))
    # 用例统一把端点钉在假端点上：DEEPSEEK_BASE_URL 已经不被 llm 认了（见 GLOBAL_ENV 注释），
    # 这里必须用带前缀的 ANNUAL_REPORT_LLM_BASE_URL，否则就落到「公开默认端点」那一个上（单跳，没有备选）。
    monkeypatch.setenv("ANNUAL_REPORT_LLM_BASE_URL", BASE)
    monkeypatch.setenv("ANNUAL_REPORT_LLM_API_KEY", "sk-test-offline")

    def no_socket(*a, **k):  # 真联网的兜底警报：任何没被替身接住的连接都在这里炸掉
        raise AssertionError("测试不许联网")

    monkeypatch.setattr(socket, "socket", no_socket)
    monkeypatch.setattr(socket, "create_connection", no_socket)

    slept = []
    monkeypatch.setattr(llm, "_sleep", lambda s: slept.append(s))
    llm._last_error_var.set(None)
    llm._last_finish_reason_var.set(None)
    return slept


def wire(monkeypatch, *script):
    """装上假 urlopen，返回那个替身（好让用例断言打了几发、请求长什么样）。"""
    fake = FakeHTTP(*script)
    monkeypatch.setattr(llm.urllib.request, "urlopen", fake)
    return fake


# ───────────────────────── 取 key / 端点 / 模型 ─────────────────────────
def test_available_true_with_env_key(offline):
    assert llm.available() is True


def test_available_without_key_because_base_is_enough(monkeypatch, tmp_path):
    """没有 key（env 空 + 凭据文件里只有 EMPTY）**仍然可用**：可用的判据是「有 base」，
    不是「有 key」（端点定得下来就算配了，能不能过 key 由上游回 401 来说）。"""
    for name in ("ANNUAL_REPORT_LLM_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    creds = tmp_path / "empty.yaml"
    creds.write_text("version: 1\nrefs:\n  DEEPSEEK_API_KEY: EMPTY\n", encoding="utf-8")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_CREDENTIALS_FILE", str(creds))
    assert llm.api_key() == ""
    assert llm.available() is True


def test_credentials_file_key_used_when_no_env(monkeypatch, tmp_path):
    """env 全空 → 从 ~/.dsh/.credentials.yaml 的 refs.DEEPSEEK_API_KEY 拿 key（手工解析，不 import yaml）。"""
    for name in ("ANNUAL_REPORT_LLM_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    creds = tmp_path / "creds.yaml"
    creds.write_text(
        "version: 1\n"
        "refs:\n"
        "  DEEPSEEK_API_KEY: sk-from-file-0001\n"
        "  COCKPIT_API_KEY: agt_codex_other\n"
        "records:\n"
        "  client-connection/browser-session:\n"
        "    kind: grant\n"
        "    payload:\n"
        "      secret: should_not_be_mistaken_for_key\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ANNUAL_REPORT_LLM_CREDENTIALS_FILE", str(creds))
    assert llm.api_key() == "sk-from-file-0001"
    assert llm.available() is True


def test_env_key_wins_over_credentials_file(monkeypatch, tmp_path):
    """优先级：ANNUAL_REPORT_LLM_API_KEY > DEEPSEEK_API_KEY > 凭据文件。"""
    monkeypatch.delenv("ANNUAL_REPORT_LLM_API_KEY", raising=False)  # 夹具默认塞了一个 env key，先撤掉
    creds = tmp_path / "creds.yaml"
    creds.write_text("refs:\n  DEEPSEEK_API_KEY: sk-from-file\n", encoding="utf-8")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_CREDENTIALS_FILE", str(creds))

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-from-env-deepseek")
    assert llm.api_key() == "sk-from-env-deepseek"  # 第二优先，已经压过文件

    monkeypatch.setenv("ANNUAL_REPORT_LLM_API_KEY", "sk-from-env-annual")
    assert llm.api_key() == "sk-from-env-annual"  # 第一优先

    monkeypatch.delenv("ANNUAL_REPORT_LLM_API_KEY")
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    assert llm.api_key() == "sk-from-file"  # 都撤了才轮到文件


def test_credentials_parser_handles_flat_and_quoted(monkeypatch, tmp_path):
    """顶层平铺 / 带引号 / 行尾注释三种写法都要认，'EMPTY' 当没配。"""
    flat = llm._parse_credentials('DEEPSEEK_API_KEY: "sk-quoted"  # 备注\n')
    assert flat["DEEPSEEK_API_KEY"] == "sk-quoted"
    flat2 = llm._parse_credentials("DEEPSEEK_API_KEY: 'sk-single'\n")
    assert flat2["DEEPSEEK_API_KEY"] == "sk-single"
    nested = llm._parse_credentials("refs:\n  DEEPSEEK_API_KEY: sk-plain\n")
    assert nested["refs"]["DEEPSEEK_API_KEY"] == "sk-plain"
    empty = llm._parse_credentials("refs:\n  DEEPSEEK_API_KEY: EMPTY\n")
    assert empty["refs"]["DEEPSEEK_API_KEY"] == ""


def test_missing_credentials_file_is_not_fatal(monkeypatch, tmp_path):
    """凭据文件不存在 → 空 key、不抛（家目录没这个文件也不能让整份报告挂掉）；端点照样定得下来。"""
    monkeypatch.delenv("ANNUAL_REPORT_LLM_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setenv("ANNUAL_REPORT_LLM_CREDENTIALS_FILE", str(tmp_path / "nope.yaml"))
    assert llm.api_key() == ""
    assert llm.available() is True


def test_base_url_and_model_resolution(monkeypatch):
    """端点与模型：env 优先、缺省兜底、行尾斜杠剥掉。"""
    assert llm._base_url() == BASE
    monkeypatch.setenv("ANNUAL_REPORT_LLM_BASE_URL", "https://other.invalid/v9/")
    assert llm._base_url() == "https://other.invalid/v9"
    # DEEPSEEK_BASE_URL 是 DSH 进程的旁路 env，不许影响本模块的端点选择
    monkeypatch.delenv("ANNUAL_REPORT_LLM_BASE_URL")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
    assert llm._base_url() == llm.DEFAULT_BASE_URL
    monkeypatch.delenv("DEEPSEEK_BASE_URL")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_BASE_URL", BASE)  # 还原成夹具的假端点，后面只看模型

    assert llm.model_name() == llm.DEFAULT_MODEL == "deepseek-chat"  # 默认 = 公开端点上的公开模型
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL", "deepseek-reasoner")
    assert llm.model_name() == "deepseek-reasoner"
    assert llm.model_name("explicit-model") == "explicit-model"  # 入参最高优先


def test_defaults_are_public_endpoint_without_any_local_address(monkeypatch):
    """契约 §4：内置默认必须是公开端点 https://api.deepseek.com/v1 + deepseek-chat，
    **不含任何本机地址**（回环 / 通配 / 私网段一个都不许有），主机就是公开的那一个（不是任何中转）。"""
    assert llm.DEFAULT_BASE_URL == "https://api.deepseek.com/v1"
    assert llm.DEFAULT_MODEL == "deepseek-chat"
    assert llm.BASE_URL == llm.DEFAULT_BASE_URL and llm.MODEL == llm.DEFAULT_MODEL  # 兼容常量同源
    for name in ("ANNUAL_REPORT_LLM_BASE_URL", "ANNUAL_REPORT_LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    got = llm.settings()
    assert got["base_url"] == "https://api.deepseek.com/v1" and got["model"] == "deepseek-chat"
    assert not has_local_marker(got["base_url"])
    assert urlsplit(got["base_url"]).hostname == PUBLIC_HOST  # 只有这一个主机，没有第二个候选
    for module in llm.MODULES:
        assert llm.settings(module)["base_url"] == "https://api.deepseek.com/v1"
        assert not has_local_marker(llm.settings(module)["base_url"])
        assert urlsplit(llm.settings(module)["base_url"]).hostname == PUBLIC_HOST
    assert not has_local_marker(llm.DEFAULT_MODEL)


# ───────────────────────── call：正常与请求形状 ─────────────────────────
def test_call_ok_returns_stripped_text(monkeypatch):
    fake = wire(monkeypatch, ok_body())
    assert llm.call("写下我这一年的关键词") == "今年的关键词是发版。"
    assert fake.count == 1


def test_call_request_shape(monkeypatch):
    """请求必须打在 {base}/chat/completions，带 Bearer key + JSON，body 里是契约口径的温度 / 上限 / 消息。"""
    fake = wire(monkeypatch, ok_body())
    llm.call("你好", system="你是老友", model="deepseek-chat", timeout=12.5)

    req, timeout = fake.calls[0]
    assert req.full_url == BASE + "/chat/completions"
    assert req.get_method() == "POST"
    assert req.get_header("Authorization") == "Bearer sk-test-offline"
    assert req.get_header("Content-type") == "application/json"
    assert timeout == 12.5

    body = json.loads(req.data.decode("utf-8"))
    assert body["model"] == "deepseek-chat"
    assert body["temperature"] == 0.4
    assert body["max_tokens"] == llm.MAX_TOKENS >= 1200  # reasoning 模型要留推理额度，不能是 8 / 16
    assert body["stream"] is False
    assert body["messages"] == [
        {"role": "system", "content": "你是老友"},
        {"role": "user", "content": "你好"},
    ]


def test_call_without_system_has_single_user_message(monkeypatch):
    fake = wire(monkeypatch, ok_body())
    llm.call("只有用户这一句")
    body = json.loads(fake.calls[0][0].data.decode("utf-8"))
    assert body["messages"] == [{"role": "user", "content": "只有用户这一句"}]


def test_call_uses_env_model(monkeypatch):
    monkeypatch.setenv("ANNUAL_REPORT_LLM_MODEL", "deepseek-reasoner")
    fake = wire(monkeypatch, ok_body())
    llm.call("随便说一句")
    assert json.loads(fake.calls[0][0].data.decode("utf-8"))["model"] == "deepseek-reasoner"


def test_call_no_base_never_touches_network(monkeypatch):
    """端点被置空 → 完全不可用：available() False，call() 一发都不打（宁走兜底，也不试错端点）。"""
    monkeypatch.setattr(llm, "DEFAULT_BASE_URL", "")
    for name in ("ANNUAL_REPORT_LLM_BASE_URL", "DEEPSEEK_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    fake = wire(monkeypatch, ok_body())
    assert llm.available() is False
    assert llm.call("没人接的这一句") is None
    assert fake.count == 0
    assert (llm.last_error() or {}).get("code") == "no_base"


def test_call_without_key_still_sends_request(monkeypatch, tmp_path):
    """没有 key 也照发一发，只是不带 Authorization 头（key 空不等于不可用；401 由上游回，别在本地猜）。"""
    monkeypatch.delenv("ANNUAL_REPORT_LLM_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    creds = tmp_path / "empty.yaml"
    creds.write_text("refs:\n  DEEPSEEK_API_KEY: EMPTY\n", encoding="utf-8")
    monkeypatch.setenv("ANNUAL_REPORT_LLM_CREDENTIALS_FILE", str(creds))
    fake = wire(monkeypatch, ok_body("零 key 也通"))
    assert llm.api_key() == ""
    assert llm.available() is True
    assert llm.call("只回四个字：链路已通") == "零 key 也通"
    assert fake.count == 1
    assert fake.calls[0][0].get_header("Authorization") is None


def test_reasoning_only_is_empty_not_final_copy(monkeypatch, caplog):
    """只有 reasoning_content、没有最终正文：底层不重试，交阶段层；推理原文不入文案或错误现场。"""
    secret_reasoning = "只属于推理过程的原文，不可展示"
    body = json.dumps({"choices": [{"finish_reason": "length",
                                    "message": {"role": "assistant", "content": None,
                                                "reasoning_content": secret_reasoning}}]}).encode("utf-8")
    fake = wire(monkeypatch, body, body)
    with caplog.at_level("DEBUG", logger="pam.annual_report.llm"):
        assert llm.call("只回四个字：链路已通") is None
    assert fake.count == 1  # 成功传输但空正文不在底层重复打
    assert llm.last_finish_reason() == "length"
    assert llm.last_error() and llm.last_error()["code"] == "empty"
    assert secret_reasoning not in str(llm.last_error())
    assert secret_reasoning not in caplog.text


def test_choice_level_reasoning_is_ignored_too(monkeypatch):
    """choice 层 reasoning_content 同样不是最终正文；content/text 才可返回。"""
    body = json.dumps({"choices": [{"message": {"content": ""}, "reasoning_content": "备选推理"}]}).encode("utf-8")
    fake = wire(monkeypatch, body, body)
    assert llm.call("随便") is None
    assert fake.count == 1


def test_final_content_wins_over_reasoning(monkeypatch):
    body = json.dumps({"choices": [{"message": {"content": "最终正文",
                                                "reasoning_content": "不应采用"}}]}).encode("utf-8")
    wire(monkeypatch, body)
    assert llm.call("给最终正文") == "最终正文"


def test_call_empty_content_returns_none(monkeypatch):
    """回包结构对但正文空 → None（上层照样走兜底，不会拿到空字符串去渲染）。"""
    body = json.dumps({"choices": [{"message": {"content": "   "}}]}).encode("utf-8")
    fake = wire(monkeypatch, body)
    assert llm.call("空回答") is None
    assert fake.count == 1


def test_call_error_shapes_return_none(monkeypatch):
    """形状不对的回包一律 None：不是 dict、choices 空、choices 项不是 dict、message 不是 dict。"""
    shapes = [
        b"[]",
        json.dumps({"choices": []}).encode("utf-8"),
        json.dumps({"choices": ["nope"]}).encode("utf-8"),
        json.dumps({"choices": [{"message": "nope"}]}).encode("utf-8"),
    ]
    for shape in shapes:
        fake = wire(monkeypatch, shape, shape)
        assert llm.call("形状坏掉") is None
        assert fake.count == 1  # 成功传输但无最终正文：交阶段层，不在底层重试


# ───────────────────────── call：失败面 ─────────────────────────
def test_timeout_retries_then_none(monkeypatch, offline):
    """超时按契约重试 1 次（共 2 发），两次都超时 → None，且只退避一次。"""
    fake = wire(monkeypatch, TimeoutError("timed out"), TimeoutError("timed out"))
    assert llm.call("超时那一路") is None
    assert fake.count == 2
    assert offline == [llm.RETRY_BACKOFF]


def test_http_401_no_retry(monkeypatch, offline):
    """401 是永久错（key 不对），重试只是多打一发，所以只发一次就收工。"""
    err = urllib.error.HTTPError(BASE + "/chat/completions", 401, "Unauthorized", {}, None)
    fake = wire(monkeypatch, err, ok_body())
    assert llm.call("key 不对") is None
    assert fake.count == 1
    assert offline == []


def test_http_500_retries_and_can_recover(monkeypatch, offline):
    """5xx 是暂时性错：重试一次，第二发成功就正常返回正文。"""
    err = urllib.error.HTTPError(BASE + "/chat/completions", 503, "Service Unavailable", {}, None)
    fake = wire(monkeypatch, err, ok_body("缓过来了"))
    assert llm.call("先挂后通") == "缓过来了"
    assert fake.count == 2
    assert offline == [llm.RETRY_BACKOFF]


def test_bad_json_retries_then_none(monkeypatch, offline):
    """坏 JSON（不是合法回包）走重试，两发都坏 → None，退避一次。"""
    fake = wire(monkeypatch, b"<html>502 Bad Gateway</html>", b"Server Error, not json")
    assert llm.call("回包是 HTML") is None
    assert fake.count == 2
    assert offline == [llm.RETRY_BACKOFF]


def test_network_error_returns_none(monkeypatch):
    fake = wire(monkeypatch, urllib.error.URLError("dns fail"), urllib.error.URLError("dns fail"))
    assert llm.call("域名挂了") is None
    assert fake.count == 2


def test_unexpected_exception_is_swallowed(monkeypatch):
    """谁都想不到的怪异常也不许漏给上层：log.debug 之后回 None。"""
    fake = wire(monkeypatch, RuntimeError("boom"), RuntimeError("boom"))
    assert llm.call("怪异常") is None
    assert fake.count == 2


def test_retries_zero_means_single_attempt(monkeypatch, offline):
    fake = wire(monkeypatch, TimeoutError("timed out"), ok_body())
    assert llm.call("不重试", retries=0) is None
    assert fake.count == 1
    assert offline == []


def test_empty_prompt_skips_call(monkeypatch):
    fake = wire(monkeypatch, ok_body())
    assert llm.call("   ") is None
    assert fake.count == 0


# ───────────────────────── call_json ─────────────────────────
def test_call_json_plain(monkeypatch):
    payload = {"themes": [{"title": "发版与开源"}], "prompts": [{"text": "先读 CLAUDE.md", "count": 42}]}
    wire(monkeypatch, ok_body(json.dumps(payload, ensure_ascii=False)))
    got = llm.call_json("给我主题", keys=("themes", "prompts"))
    assert got == payload


def test_call_json_with_fence(monkeypatch):
    """最常见的 ```json 围栏必须剥掉再解。"""
    payload = {"angle": "diagnosis", "insights": [{"text": "凌晨四点还在跑"}]}
    fenced = "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
    wire(monkeypatch, ok_body(fenced))
    assert llm.call_json("给我视角", keys=("angle", "insights")) == payload


def test_call_json_with_other_fence_language(monkeypatch):
    fenced = "```JSON\n{\"a\": 1}\n```\n"
    wire(monkeypatch, ok_body(fenced))
    assert llm.call_json("随便") == {"a": 1}


def test_call_json_with_prose_around_object(monkeypatch):
    """模型爱说话：前后一堆人话 + 中间一个 JSON，靠括号配平抽出来。"""
    text = "好的，这是结果：\n{\"title\": \"连肝三周\", \"note\": \"含{a}括号\"}\n以上。"
    wire(monkeypatch, ok_body(text))
    assert llm.call_json("夹在中间") == {"title": "连肝三周", "note": "含{a}括号"}


def test_call_json_fenced_with_prose(monkeypatch):
    text = "结果是：\n```json\n{\"k\": \"v\"}\n```\n希望有帮助。"
    wire(monkeypatch, ok_body(text))
    assert llm.call_json("围栏加废话") == {"k": "v"}


def test_call_json_missing_key_returns_none(monkeypatch):
    """keys 非空时缺键即 None：宁可让上层兜底，也不要把半份 JSON 塞进渲染。"""
    wire(monkeypatch, ok_body(json.dumps({"themes": []})))
    assert llm.call_json("缺键", keys=("themes", "prompts")) is None


def test_call_json_bad_json_returns_none(monkeypatch, offline):
    """传输层没问题、只是正文不是 JSON：call_json 回 None，不再重发（重试只发生在传输层）。"""
    fake = wire(monkeypatch, ok_body("这不 JSON"), ok_body("这不是 JSON"))
    assert llm.call_json("全坏") is None
    assert fake.count == 1
    assert offline == []


def test_call_json_passes_kw_to_call(monkeypatch):
    """**kw 原样转给 call：model / timeout / retries 都能从 call_json 传下去。"""
    fake = wire(monkeypatch, ok_body(json.dumps({"ok": True})))
    assert llm.call_json("给我 json", model="deepseek-reasoner", timeout=7.0, retries=0) == {"ok": True}
    req, timeout = fake.calls[0]
    assert timeout == 7.0
    assert json.loads(req.data.decode("utf-8"))["model"] == "deepseek-reasoner"


def test_call_json_none_when_call_fails(monkeypatch):
    fake = wire(monkeypatch, TimeoutError("timed out"), TimeoutError("timed out"))
    assert llm.call_json("调不通", keys=("a",)) is None
    assert fake.count == 2


# ───────────────────────── 纯解析函数 ─────────────────────────
def test_parse_json_variants():
    assert llm.parse_json(None) is None
    assert llm.parse_json("") is None
    assert llm.parse_json("   ") is None
    assert llm.parse_json("401 Unauthorized") is None
    assert llm.parse_json("[1, 2, 3]") is None  # 只要 dict
    assert llm.parse_json("{\"a\": {\"b\": 2}}") == {"a": {"b": 2}}
    # 字符串里带花括号 / 反斜杠转义：括号配平不能被骗
    tricky = json.dumps({"a": '}{"quoted": 1}'})
    assert llm.parse_json(tricky) == {"a": '}{"quoted": 1}'}


def test_parse_json_truncated_object_is_rejected():
    """回包被截断（括号没配平）→ 不硬解，返回 None 让上层兜底。"""
    assert llm.parse_json("前置废话 {\"a\": 1, \"b\": [1, 2") is None


def test_parse_stage_json_skips_examples_and_takes_final_valid_object():
    sample = "这是一个示例 {\"card_badge\": 123} 无关对象 {\"foo\": 1} 最终：\n```json\n" + json.dumps({
        "card_badge": "真实年度称号",
        "insights": [{"text": "真实句子", "evidence": ["tokens.total"]}],
        "golden_quote": "",
    }, ensure_ascii=False) + "\n```\n"
    parsed = llm.parse_stage_json(sample, "angles")
    assert parsed and parsed["card_badge"] == "真实年度称号"
    assert llm.stage_parse_detail(sample, "angles")["parse_result"] == "ok"


def test_parse_stage_json_accepts_dict_and_rejects_wrong_shape():
    assert llm.parse_stage_json({"projects": []}, "semantics") is None
    assert llm.parse_stage_json({"projects": [{"name": "有效项目名称"}]}, "semantics") == {
        "projects": [{"name": "有效项目名称"}]}
    assert llm.parse_stage_json({"projects": {"bad": 1}}, "semantics") is None
    detail = llm.stage_parse_detail({"projects": {"bad": 1}}, "semantics")
    assert (detail["parse_result"], detail["fallback_reason"]) == ("schema_mismatch", "schema_mismatch")
    assert llm.parse_stage_json({"card_badge": 123}, "angles") is None
    assert llm.parse_stage_json({"golden_quote": ""}, "angles") is None
    assert llm.parse_stage_json({"golden_quote": "有效原话"}, "angles") == {"golden_quote": "有效原话"}


def test_parse_stage_json_only_checks_last_top_level_object_no_fallback():
    bad_last = ('例如 {"card_badge":"示例称号"}；最终：'
                '{"card_badge":"真实称号", "insights":[invalid]}')
    detail = llm.stage_parse_detail(bad_last, "angles")
    assert detail["data"] is None
    assert (detail["parse_result"], detail["fallback_reason"]) == ("invalid_json", "invalid_json")

    unrelated_last = ('{"card_badge":"真实称号","insights":[{"text":"有效句子","evidence":["tokens.total"]}]} '
                      '{"unrelated": true}')
    detail = llm.stage_parse_detail(unrelated_last, "angles")
    assert detail["data"] is None
    assert (detail["parse_result"], detail["fallback_reason"]) == ("schema_mismatch", "schema_mismatch")

    good_last = ('例如 {"card_badge":"示例称号"}；最终：'
                 '{"card_badge":"真实称号","insights":[{"text":"有效句子","evidence":["tokens.total"]}]}')
    parsed = llm.parse_stage_json(good_last, "angles")
    assert parsed and parsed["card_badge"] == "真实称号"


def test_parse_stage_json_skips_example_only_object_without_final_answer():
    for raw in (
        '例如 {"card_badge":"示例称号"}；不用照抄。',
        '示例输出：\n```json\n{"card_badge":"示例称号","insights":[{"text":"示例句子","evidence":["tokens.total"]}]}\n```',
        '示例输出如下：{"p2":{"headline":"这是示例里的工具搭配"},"p3":{"headline":"这是示例中的一段回顾"}}',
        'For example:\n{"card_badge":"示例称号"}',
        'Example output: {"card_badge":"示例称号"}',
        '例如，以下是 JSON：{"card_badge":"示例称号"}',
        'Here is an example JSON:\n{"card_badge":"示例称号"}',
        '示例 JSON如下：\n{"card_badge":"示例称号"}',
        '{"card_badge":"示例称号"}（以上仅为示例，不用照抄）',
    ):
        detail = llm.stage_parse_detail(raw, "angles")
        assert detail["data"] is None, raw
        assert (detail["parse_result"], detail["fallback_reason"]) == ("schema_mismatch", "schema_mismatch")


def test_parse_stage_json_accepts_explicit_final_context_after_example_mention():
    for raw in (
        'Following the example format, here is the JSON:\n{"card_badge":"有效称号"}',
        'Here is the final JSON (not an example):\n{"card_badge":"有效称号"}',
        'Here is the final JSON:\n{"card_badge":"有效称号"}',
        '这不是示例，以下是最终结果：\n{"card_badge":"有效称号"}',
        '最终 JSON 如下：\n```json\n{"card_badge":"有效称号"}\n```',
        '{"card_badge":"有效称号"}',
    ):
        detail = llm.stage_parse_detail(raw, "angles")
        assert detail["data"] == {"card_badge": "有效称号"}, raw
        assert (detail["parse_result"], detail["fallback_reason"]) == ("ok", None)

    example_obj = json.dumps({"p2": {"headline": "这是示例里的工具搭配"}}, ensure_ascii=False)
    final_obj = json.dumps({"p3": {"headline": "这段是最后答案"}}, ensure_ascii=False)
    combo = f"示例：{example_obj} 最后答案 {final_obj}"
    assert llm.parse_stage_json(combo, "narrative") == {"p3": {"headline": "这段是最后答案"}}

    prose_last = '说明：下面给正式结果。\n```json\n{"card_badge":"有效称号"}\n```\n'
    assert llm.parse_stage_json(prose_last, "angles") == {"card_badge": "有效称号"}


def test_parse_stage_json_rejects_unfinished_top_array_or_trailing_structure_without_old_draft():
    for raw in (
        '最终结果：[{"p1":{"headline":"这句来自未完成的数组"}}',
        '{"p1":{"headline":"这个标题来自旧稿"}}{"p1":',
    ):
        detail = llm.stage_parse_detail(raw, "narrative")
        assert detail["data"] is None, raw
        assert detail["parse_result"] in {"truncated", "invalid_json"}, raw
        assert detail["fallback_reason"] == detail["parse_result"], raw

    valid = '{"p1":{"headline":"有效标题"}}'
    assert llm.parse_stage_json(valid + ' 备注："说明里的 { [ } ] 不算结构"', "narrative") == {
        "p1": {"headline": "有效标题"}}
    for tail in (" }", " ]", " [1, 2]", " {残留}"):
        detail = llm.stage_parse_detail(valid + tail, "narrative")
        assert detail["data"] is None, tail
        assert detail["parse_result"] in {"truncated", "invalid_json"}, tail
    assert llm.stage_parse_detail('最终结果：[{"p1":{"headline":"有效标题"}}]', "narrative")["parse_result"] == (
        "schema_mismatch")


def test_parse_stage_json_requires_nonempty_typed_target_fields():
    for stage, raw in (
        ("narrative", {"p1": {}}),
        ("narrative", {"p1": {"headline": 123}}),
        ("narrative", {"p1": {"unknown": "不是重要字段"}}),
        ("narrative", {"p2": {"agent_note": "   "}}),
        ("angles", {"insights": []}),
        ("angles", {"insights": [{}]}),
        ("angles", {"insights": [{"text": "有效句子", "evidence": []}]}),
        ("angles", {"insights": [{"text": 123, "evidence": ["tokens.total"]}]}),
        ("angles", {"card_badge": "   ", "insights": []}),
        ("semantics", {"projects": []}),
        ("semantics", {"projects": [{"name": ""}]}),
        ("semantics", {"latest_night": {}}),
        ("semantics", {"latest_night": {"name": 123}}),
        ("themes", {"themes": []}),
        ("themes", {"themes": [{}]}),
    ):
        detail = llm.stage_parse_detail(raw, stage)
        assert detail["data"] is None, (stage, raw)
        assert (detail["parse_result"], detail["fallback_reason"]) == ("schema_mismatch", "schema_mismatch")

    for stage, raw in (
        ("narrative", {"p1": {"headline": "有效标题"}}),
        ("narrative", {"p2": {"agent_note": "有效说明"}}),
        ("angles", {"insights": [{"text": "有效句子", "evidence": ["tokens.total"]}]}),
        ("angles", {"card_badge": "有效称号"}),
        ("semantics", {"projects": [{"name": "有效项目名"}]}),
        ("semantics", {"latest_night": {"name": "有效名称"}}),
        ("themes", {"themes": [{"title": "有效主题标题"}]}),
    ):
        assert llm.parse_stage_json(raw, stage) == raw, (stage, raw)


def test_parse_stage_json_supports_themes_and_narrative_shapes():
    themes = {"year": 2026, "themes": [{"title": "发版与文档", "summary": "把发版与文档补齐"}]}
    assert llm.parse_stage_json("说明：{\"unrelated\": true}\n" + json.dumps(themes, ensure_ascii=False), "themes") == themes
    narrative = {"p1": {"headline": "今年的账"}, "p4": {"headline": "主题"}}
    assert llm.parse_stage_json(json.dumps(narrative, ensure_ascii=False), "narrative") == narrative
    assert llm.stage_parse_detail('{"year": 2026}', "themes")["parse_result"] == "schema_mismatch"


def test_parse_stage_json_never_splices_truncated_target_after_example():
    text = '例如 {"card_badge":"示例称号"} 最终 {"card_badge":"真实称号", "insights":[{"text":"半截'
    detail = llm.stage_parse_detail(text, "angles")
    assert detail["data"] is None
    assert (detail["parse_result"], detail["fallback_reason"]) == ("truncated", "truncated")
    assert llm.stage_parse_detail('{"a":1, "b":', "semantics")["parse_result"] == "truncated"
    assert llm.stage_parse_detail("这不是 JSON", "semantics")["parse_result"] == "invalid_json"
    assert llm.stage_parse_detail("   ", "semantics")["parse_result"] == "empty_body"


def test_parse_json_extended_candidates_skip_broken_prefix():
    text = '先看坏例子 {not json}，最后答案 {"a": "}{", "b": 2} 结束。'
    assert llm.parse_json(text) == {"a": "}{", "b": 2}


def test_finish_reason_and_error_metadata_helpers(monkeypatch):
    class Wrapped:
        mod = llm

    wrapped = Wrapped()
    monkeypatch.setattr(llm, "_last_finish_reason_var", llm.ContextVar("test_finish_reason", default=None))
    monkeypatch.setattr(llm, "_last_error_var", llm.ContextVar("test_last_error", default=None))
    llm._last_finish_reason_var.set("length")
    llm._last_error_var.set({"code": "network", "message": "x", "url": "", "module": ""})
    assert llm.call_finish_reason(wrapped) == "length"
    assert llm.call_error_kind(wrapped) == "network"
    llm._last_error_var.set({"code": "empty", "message": "x", "url": "", "module": ""})
    assert llm.call_error_kind(wrapped) is None

    class HostCaller:
        last_error_kind = "service_error"

    assert llm.call_error_kind(HostCaller()) == "service_error"


def test_call_state_is_isolated_across_threads(monkeypatch):
    post_barrier = threading.Barrier(2)
    read_barrier = threading.Barrier(2)
    results: dict[str, tuple] = {}

    def fake_post(_url, body, _key, _timeout):
        prompt = json.loads(body.decode("utf-8"))["messages"][-1]["content"]
        post_barrier.wait(timeout=5)
        if prompt == "fail":
            raise TimeoutError("boom")
        return FakeResp(ok_body(f"ok:{prompt}"))

    monkeypatch.setattr(llm, "_post", fake_post)

    def worker(prompt: str):
        text = llm.call(prompt, retries=0)
        read_barrier.wait(timeout=5)
        results[prompt] = (text, llm.last_error(), llm.last_finish_reason())

    threads = [threading.Thread(target=worker, args=(prompt,)) for prompt in ("ok", "fail")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert all(not thread.is_alive() for thread in threads)
    assert results["ok"] == ("ok:ok", None, "stop")
    assert results["fail"][0] is None
    assert results["fail"][1]["code"] == "network"
    assert results["fail"][2] is None


def test_successful_empty_http_body_gets_one_stage_repair_not_bottom_retry(monkeypatch):
    from pam.annual_report import semantics

    empty_body = json.dumps({
        "choices": [{"finish_reason": "length",
                     "message": {"role": "assistant", "content": None}}],
    }).encode("utf-8")
    fake = wire(monkeypatch, empty_body, empty_body, ok_body('{"projects":[{"name":"不应到这里"}]}'))
    census = {
        "schema": "pam.annual_report.census/1", "year": 2026, "language": "zh", "empty": False,
        "projects": {"count": 1, "top": [
            {"cwd": "/tmp/annual-demo", "name": "annual-demo", "sessions": 5,
             "samples": ["帮我把发版脚本跑一遍"]},
        ]},
        "activity": {"busiest_day": None, "latest_night": None},
    }
    out = semantics.build(census, call=llm.caller("semantics"))
    assert fake.count == 2  # 首次空正文不重试 + 阶段层唯一一次修复
    diag = llm.stage_diagnostic(out)
    assert diag["attempted"] is True and diag["finish_reason"] == "length"
    assert (diag["parse_result"], diag["fallback_reason"]) == ("truncated", "truncated")


def test_service_rejection_does_not_trigger_stage_format_repair(monkeypatch):
    from pam.annual_report import semantics

    err = urllib.error.HTTPError(BASE + "/chat/completions", 401, "Unauthorized", {}, None)
    fake = wire(monkeypatch, err, ok_body('{"projects":[{"name":"不应到这里"}]}'))
    census = {
        "schema": "pam.annual_report.census/1", "year": 2026, "language": "zh", "empty": False,
        "projects": {"count": 1, "top": [
            {"cwd": "/tmp/annual-demo", "name": "annual-demo", "sessions": 5,
             "samples": ["帮我把发版脚本跑一遍"]},
        ]},
        "activity": {"busiest_day": None, "latest_night": None},
    }
    out = semantics.build(census, call=llm.caller("semantics"))
    assert fake.count == 1
    diag = llm.stage_diagnostic(out)
    assert (diag["attempted"], diag["parse_result"], diag["fallback_reason"]) == (
        True, "not_attempted", "service_error")


def test_invoke_stage_call_passes_retries_zero_only_when_supported():
    calls: list[dict] = []

    def accepts_kw(prompt: str, **kwargs):
        calls.append(dict(kwargs))
        return "ok"

    assert llm.invoke_stage_call(accepts_kw, "p", retry=True) == "ok"
    assert calls[-1]["system"] == llm.JSON_ONLY_SYSTEM and calls[-1]["retries"] == 0
    assert llm.invoke_stage_call(accepts_kw, "p", retry=False) == "ok"
    assert calls[-1]["system"] == llm.JSON_ONLY_SYSTEM and "retries" not in calls[-1]

    explicit_calls: list[dict] = []

    def accepts_explicit(prompt: str, *, system: str = "", retries: int = 1):
        explicit_calls.append({"system": system, "retries": retries})
        return "ok"

    assert llm.invoke_stage_call(accepts_explicit, "p", retry=True) == "ok"
    assert explicit_calls == [{"system": llm.JSON_ONLY_SYSTEM, "retries": 0}]

    original_calls: list[str] = []

    def original_signature(prompt: str):
        original_calls.append(prompt)
        return "ok"

    assert llm.invoke_stage_call(original_signature, "p", retry=True) == "ok"
    assert original_calls == ["p"]

    system_calls: list[str] = []

    def original_with_system(prompt: str, *, system: str = ""):
        system_calls.append(system)
        return "ok"

    assert llm.invoke_stage_call(original_with_system, "p", retry=True) == "ok"
    assert system_calls == [llm.JSON_ONLY_SYSTEM]

    class CallableObject:
        def __init__(self):
            self.seen: dict | None = None

        def __call__(self, prompt: str, **kwargs):
            self.seen = dict(kwargs)
            return "ok"

    obj = CallableObject()
    assert llm.invoke_stage_call(obj, "p", retry=True) == "ok"
    assert obj.seen == {"system": llm.JSON_ONLY_SYSTEM, "retries": 0}


def test_first_json_object_skips_strings():
    text = 'x {"a": "}{", "b": 1} tail'
    assert llm._first_json_object(text) == '{"a": "}{", "b": 1}'


def test_strip_fence_variants():
    assert llm._strip_fence("```json\n{\"a\": 1}\n```") == '{"a": 1}'
    assert llm._strip_fence("```\n{\"a\": 1}\n```") == '{"a": 1}'
    assert llm._strip_fence('{"a": 1}') == '{"a": 1}'


def test_response_bytes_and_str_both_handled(monkeypatch):
    """真响应是 bytes，替身可能给 str：两条路都要能读。"""
    wire(monkeypatch, ok_body("bytes 那条路"))
    assert llm.call("bytes") == "bytes 那条路"
    wire(monkeypatch, ok_body("bytes 那条路").decode("utf-8"))
    assert llm.call("str") == "bytes 那条路"
