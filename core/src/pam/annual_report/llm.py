# B-llm（v4.2 契约 §4）：年终总结里唯一一处「真模型」调用点，只做**独立模式（app=None）的薄适配器**。
#
# 口径（CONTRACT-v4.2 §4 + §0）：
# - 纯标准库 urllib，零新增依赖；只打 OpenAI 对齐的 `POST {base}/chat/completions`。
# - **公开默认端点 + 公开默认模型**：base_url = https://api.deepseek.com/v1，model = deepseek-chat。
#   默认值里没有本机地址、没有内部网关、没有任何中转，也没有绝对用户路径——这份文件要能直接开源。
# - 要换端点只有三个正当入口：显式参数（model=…）/ 环境变量（分模块 ANNUAL_REPORT_LLM_*）/ configure()。
#   解析顺序是**单跳**：显式配置的端点优先，没配就是公开默认端点。不再有「本机网关 → 备选网关」的多跳降级链：
#   端点选不出第二个候选，也不许偷偷把请求转发到调用方没配过的服务上。
# - Key 取法优先级：ANNUAL_REPORT_LLM_API_KEY → DEEPSEEK_API_KEY（env）→
#   读 ~/.dsh/.credentials.yaml 的 refs.DEEPSEEK_API_KEY（标准库手工解析，不 import yaml）。
#   **任何一个环节都不打印、不记录 key 本身**：日志里只有端点、模型、错误码与上游错误消息。
# - **按模块可配**：semantics / themes / angles 三段各有自己的 model / base_url / api_key，没配就继承全局。
# - 宿主内（有 app）不走这里：默认走 kind_call / app.llm，三个 kind（annual_report.semantics /
#   .themes / .angles，见 pam.model.llm_kinds.BUILTIN 与 policies/llm_kinds.toml）各调各的；
#   只有显式覆盖时才落到本文件。KIND_OF_MODULE 给出「模块 → kind」的映射，总装那边照它接。
# - 全程「不抛」：任何失败都 log 后返回 None。调用方必须能退回确定性兜底（semantics / themes / angles
#   的 call=None 分支），所以这里绝不允许把异常漏给上层。
# - 但不许掩盖失败：永久错（401 key 不对 / 402 没余额 / 403 没权限 / 404 端点不对）记 WARNING 并留在
#   last_error() 里，免得「全线 offline」又没人知道为什么。
# - 推理档模型：max_tokens 算「推理 + 正文」的总额；reasoning_content 永远是过程字段，不是可展示文案。
#   独立模式只取最终正文（message.content / choice.text）；只有推理、没有最终正文就按空正文失败处理。
# - 重试 1 次、指数小退避；4xx（401 / 403 / 400 这类）是永久失败，重试只是白白多打一发，直接收工。
from __future__ import annotations

import inspect
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.request
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable

from ..base.textnorm import has_text
from ..model.runtime_health import is_local_url

log = logging.getLogger("pam.annual_report.llm")

# ───────────────────────── 可调常量 ─────────────────────────
# 内置默认 = 公开端点。换端点走显式参数 / 分模块 env / configure()，别改这里的常量。
DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"
BASE_URL = DEFAULT_BASE_URL  # 常量别名：与 DEFAULT_BASE_URL 同值；当前生效端点用 settings() / _base_url()
MODEL = DEFAULT_MODEL

TEMPERATURE = 0.4  # 独立模式的默认温度；三个 kind 各自在 llm_kinds.toml 里写自己的（0.2 / 0.4 / 0.7）
JSON_ONLY_SYSTEM = (
    "你是严格的结构化 JSON 生成器。只输出一个合法 JSON 对象，"
    "禁止输出任何思考过程、解释、前后缀或 markdown 代码块。"
)  # 推理档模型缺这句时会把思考散文写进正文；不写字面量「第一个字符必须是 {」避免 Qwen3.8 非思考模式在 { 后提前 EOS
MAX_TOKENS = 4096  # 推理档模型会把预算先吃在思考上，1600 不够、content 会空或成散文；4096 实测 0.8s 返回干净 JSON
DEFAULT_TIMEOUT = 60.0
DEFAULT_RETRIES = 1  # 首次 + 重试 1 次
RETRY_BACKOFF = 0.5  # 指数小退避的基数（秒）：0.5 → 1.0 → …
MAX_BACKOFF = 4.0  # 退避上限，别让一次调用卡太久
CHAT_PATH = "/chat/completions"  # OpenAI 对齐补全路径
CREDENTIALS_REL = Path(".dsh") / ".credentials.yaml"  # 凭据文件相对家目录的位置
CREDENTIALS_REF = "DEEPSEEK_API_KEY"  # 凭据文件 refs 下的键名
EMPTY_SENTINELS = frozenset({"", "empty", "null", "none", "~", "-"})  # 这些值当作「没配」

# 需要重试的 HTTP 状态：限流 / 冲突 / 超时类可以再打一发，其余 4xx 是永久错
RETRYABLE_STATUS = frozenset({408, 409, 425, 429})

# 三段生成各自的模块名；分模块 env 就是「字段名 + 下划线 + 大写模块名」
MODULES = ("semantics", "themes", "angles")
MODULE_ENV = {
    "base_url": "ANNUAL_REPORT_LLM_BASE_URL_{}",
    "model": "ANNUAL_REPORT_LLM_MODEL_{}",
    "api_key": "ANNUAL_REPORT_LLM_API_KEY_{}",
}
# 三段各自的 LLM kind（契约 §4）：宿主内经 kind_call 调时照这个映射取，独立模式用不到。
KIND_OF_MODULE = {
    "semantics": "annual_report.semantics",
    "themes": "annual_report.themes",
    "angles": "annual_report.angles",
}
# 全局 env（低一层）。端点只认带 ANNUAL_REPORT 前缀的那一个：DEEPSEEK_BASE_URL 是宿主进程自己的环境变量，
# 不当成「用户对本模块的显式配置」，否则谁在 shell 里 export 过一次就会改掉整份报告打哪儿。
GLOBAL_ENV = {
    "base_url": ("ANNUAL_REPORT_LLM_BASE_URL",),
    "model": ("ANNUAL_REPORT_LLM_MODEL",),
    "api_key": ("ANNUAL_REPORT_LLM_API_KEY", "DEEPSEEK_API_KEY"),
}
CONFIG_ENV = "ANNUAL_REPORT_LLM_CONFIG"  # 可选 JSON 配置文件路径
DEFAULT_SECTION = "default"  # 配置字典里「全局那一段」的小节名
_FIELDS = ("base_url", "model", "api_key")
_MODULE_RE = re.compile(r"^[a-z0-9_]+$")  # 模块名只认小写词，避免把奇怪字符串拼进 env 名

# 进程内配置（configure() 写）：{section: {field: value}}。给宿主统一模型配置切换用。
_config: dict[str, dict[str, str]] = {}
# 上一次失败的现场（code / message / url / module），只给自检与日志看，不参与判断
_last_error_var: ContextVar[dict | None] = ContextVar("pam_annual_report_llm_last_error", default=None)
# 独立通道最近一次响应里的 finish_reason。宿主 kind 通道由 _KindCaller.finish_reason 提供；
# 这里给独立 _Caller 包装对象补同一项阶段诊断信息，不记录响应正文或推理原文。
_last_finish_reason_var: ContextVar[str | None] = ContextVar(
    "pam_annual_report_llm_last_finish_reason", default=None)


# ───────────────────────── 配置注入（进程内 + 可选 JSON） ─────────────────────────
def configure(config: dict | None = None) -> None:
    """进程内注入模型配置，优先级高于 JSON 文件、低于分模块 env 与显式参数：

        llm.configure({"semantics": {"model": "deepseek-reasoner"},
                       "default":   {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-…"}})

    传 None / 空 dict 等于清空（测试与「切回默认」都用它）。只认 base_url / model / api_key 三个字段，
    其余一概忽略（别把这里做成大框架）；值必须是字符串，空串等于「这一段没配」。
    """
    global _config
    _config = _normalize_config(config)


def _normalize_config(raw) -> dict[str, dict[str, str]]:
    """把外部配置洗成 {小节: {字段: 值}}：小节名小写、字段白名单、空白值丢掉。形状不对就当没配。"""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for section, values in raw.items():
        name = str(section).strip().lower()
        if not name or not isinstance(values, dict):
            continue
        block: dict[str, str] = {}
        for field in _FIELDS:
            value = values.get(field)
            if isinstance(value, str) and value.strip():
                block[field] = value.strip()
        if block:
            out[name] = block
    return out


def _file_config() -> dict[str, dict[str, str]]:
    """可选 JSON 配置：ANNUAL_REPORT_LLM_CONFIG 指向的文件，形状同 configure()。
    读不到 / 不是 JSON / 不是 dict 一律当没配（一份坏配置不该让整份报告挂掉），只记 debug。"""
    path = os.environ.get(CONFIG_ENV, "").strip()
    if not path:
        return {}
    target = Path(path).expanduser()
    try:
        text = target.read_text(encoding="utf-8")
    except (FileNotFoundError, IsADirectoryError) as e:
        log.debug("LLM 配置文件不在（%s）：%r", target, e)
        return {}
    except (OSError, UnicodeDecodeError) as e:
        log.debug("LLM 配置文件读不出来（%s）：%r", target, e)
        return {}
    try:
        data = json.loads(text)
    except ValueError as e:
        log.debug("LLM 配置文件不是 JSON（%s）：%r", target, e)
        return {}
    return _normalize_config(data)


def _merged_config() -> dict[str, dict[str, str]]:
    """JSON 文件打底，configure() 的进程内配置逐字段盖上去（进程内更「显式」，所以更高）。"""
    merged = _file_config()
    for section, block in _config.items():
        merged.setdefault(section, {}).update(block)
    return merged


# ───────────────────────── 取 key / 端点 / 模型 ─────────────────────────
def _credentials_file() -> Path:
    """凭据文件的路径：默认 ~/.dsh/.credentials.yaml；可用 ANNUAL_REPORT_LLM_CREDENTIALS_FILE 换一份
    （测试与自检用，产品默认不设）。"""
    override = os.environ.get("ANNUAL_REPORT_LLM_CREDENTIALS_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / CREDENTIALS_REL


def _clean_value(raw: str) -> str:
    """把 YAML 里的一段标量洗干净：去首尾空白、去一层引号、去行尾注释。空 / EMPTY 这类返回空串。"""
    text = raw.strip()
    if not text:
        return ""
    if text[0] in "\"'":
        quote = text[0]
        end = text.find(quote, 1)
        if end > 0:
            text = text[1:end]
        else:  # 引号没闭合，退回去当裸值处理
            text = text[1:]
    elif " #" in text:  # 裸值的行尾注释（引号里的 # 不该被切掉，所以只在裸值分支切）
        text = text.split(" #", 1)[0]
    text = text.strip()
    return "" if text.lower() in EMPTY_SENTINELS else text


def _parse_credentials(text: str) -> dict:
    """手工解析那份平面 YAML：只认「顶层小节 + 缩进两层」与「顶层平铺 key: value」两种形状，
    返回 {section: {key: value}} 再加上顶层标量本身。**不 import yaml**（契约要求标准库解析）。

    凭据文件的真实形状是：
        version: 1
        refs:
          DEEPSEEK_API_KEY: sk-…
          COCKPIT_API_KEY: agt_…
        records:
          client-connection/browser-session:
            kind: grant
    这里只需要 refs 那一层，别的行（更深缩进的 payload、多行块）一律跳过。
    """
    top: dict = {}
    section = ""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped in {"---", "..."}:
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        if ":" not in stripped:
            continue
        key, _, value = stripped.partition(":")
        key = key.strip()
        if not key:
            continue
        if indent == 0:
            # 顶层：带值的进顶层标量，不带值的开一个小节
            section = "" if value.strip() else key
            if value.strip():
                top[key] = _clean_value(value)
            continue
        if indent > 0 and _section_is_first_level(indent) and section and value.strip():
            sub = top.get(section)
            if not isinstance(sub, dict):
                sub = {}
                top[section] = sub
            sub[key] = _clean_value(value)
    return top


def _section_is_first_level(indent: int) -> bool:
    """judge：小节下第一层子键的缩进（YAML 里通常是 2 个空格）。2..4 都当第一层，
    更深的（payload / secret 那种）跳过，免得把 records 里的字段也当成 refs。"""
    return 2 <= indent <= 4


def _read_credentials_ref(name: str, path: Path | None = None) -> str:
    """从凭据文件里取一个 ref 的值：先看 refs.<name>，再看顶层平铺的同名键。读不到 → 空串。"""
    target = path or _credentials_file()
    try:
        text = target.read_text(encoding="utf-8")
    except (FileNotFoundError, IsADirectoryError) as e:
        log.debug("凭据文件不在（%s）：%r", target, e)
        return ""
    except (OSError, UnicodeDecodeError) as e:
        log.debug("凭据文件读不出来（%s）：%r", target, e)
        return ""
    parsed = _parse_credentials(text)
    refs = parsed.get("refs")
    if isinstance(refs, dict):
        value = refs.get(name)
        if isinstance(value, str) and value:
            return value
    flat = parsed.get(name)
    return flat if isinstance(flat, str) else ""


def _env(name: str) -> str:
    """读一个 env 值：去空白、空哨兵（EMPTY / null / ~）当没配。"""
    value = os.environ.get(name, "").strip()
    return "" if value.lower() in EMPTY_SENTINELS else value


def module_key(module: str | None = None) -> str:
    """把模块名归一成配置小节名：None / 空 → ""（= 默认段）；非小写词的怪名字也归 ""，
    免得把奇怪字符串拼进 env 名（宁可按默认走，也不猜）。"""
    text = str(module or "").strip().lower()
    return text if text and _MODULE_RE.match(text) else ""


def settings(module: str | None = None) -> dict:
    """某一模块实际生效的 {"base_url", "api_key", "model"}。

    优先级（高 → 低）：
      1. 显式参数（只在 call(model=…) 那一层起作用，本函数看不到）；
      2. 分模块 env：ANNUAL_REPORT_LLM_{BASE_URL,MODEL,API_KEY}_<MODULE>；
      3. 配置字典 / JSON 的模块段：configure({"semantics": {...}})；
      4. 配置字典 / JSON 的 default 段；
      5. 全局 env：ANNUAL_REPORT_LLM_BASE_URL / ANNUAL_REPORT_LLM_MODEL /
         ANNUAL_REPORT_LLM_API_KEY → DEEPSEEK_API_KEY；
      6. 内置默认：公开端点 + deepseek-chat + 凭据文件 refs.DEEPSEEK_API_KEY。
    字段各走各的：只配了 semantics 的 model，端点与 key 照样继承全局。解析是单跳——值定下来就是它，
    没有第二个候选端点。
    """
    name = module_key(module)
    conf = _merged_config()
    sections = (name, DEFAULT_SECTION) if name else (DEFAULT_SECTION,)

    def pick(field: str, builtin: Callable[[], str]) -> str:
        if name:
            value = _env(MODULE_ENV[field].format(name.upper()))
            if value:
                return value
        for section in sections:
            block = conf.get(section) or {}
            value = block.get(field, "")
            if value:
                return value
        for env_name in GLOBAL_ENV[field]:
            value = _env(env_name)
            if value:
                return value
        return builtin()

    base = pick("base_url", lambda: DEFAULT_BASE_URL)
    model = pick("model", lambda: DEFAULT_MODEL)
    key = pick("api_key", lambda: _read_credentials_ref(CREDENTIALS_REF))
    return {"base_url": base.rstrip("/"), "model": model, "api_key": key}


def _target(module: str | None = None, model: str | None = None) -> tuple[str, str, str]:  # default-ok: None=不覆盖，按本模块配置选模型，不是「空模型」
    """这次调用打到哪儿：(base_url, model, api_key)。

    显式参数 model 压过一切；端点与 key 来自 settings()。**单跳**：显式配置过端点就用它，
    没配就是公开默认端点；不挂备选、不偷偷换到他没配过的服务上。
    """
    got = settings(module)
    picked = str(model).strip() if model and str(model).strip() else got["model"]
    return got["base_url"], picked, got["api_key"]


def api_key(module: str | None = None) -> str:
    """当前模块生效的 key（不传模块即走默认段）。只有取 key 的调用点该碰它，日志与返回值里都不许带上。"""
    return settings(module)["api_key"]


def _base_url(module: str | None = None) -> str:
    """当前模块生效的端点：`settings(module)["base_url"]`。"""
    return settings(module)["base_url"]


def model_name(model: str | None = None, module: str | None = None) -> str:  # default-ok: 空=未指定，取当前模块的默认模型
    """模型名：显式入参 → 按模块解析（env / 配置 / 全局 env / 默认）。"""
    if model and str(model).strip():
        return str(model).strip()
    return settings(module)["model"]


def available(module: str | None = None) -> bool:
    """有 base 就算可用：端点定得下来就说明「配了」。连 base 都没有（被显式置空）→ False，
   上层退回确定性兜底。注意这只回答「有没有地方可发」，不回答「key 能不能过」。"""
    return bool(settings(module)["base_url"])


def overridden(module: str | None = None) -> bool:
    """用户是不是**显式**配过这一段的端点 / 模型（v4.2 架构 2 的分叉判据）。

    宿主内默认该走 Familiar 原生 `llm_kinds` / `kind_call`（用户配一次、处处生效）；
    只有他自己写了 `ANNUAL_REPORT_LLM_*` 环境变量或用过 `configure()` 时才说明「我要走这一条独立通道」。
    只看显式配置，不看内置默认值——否则永远判成「配过」，宿主的原生通路就永远用不上。
    """
    section = str(module or DEFAULT_SECTION)
    # _config 没有这一段时 .get() 给的是 None，any(None) 会抛 'NoneType' object is not iterable：
    # 评测核 / 干净装机上本来就没有 annual_report 的模型配置，这里必须按「空配置」处理。
    if any(_config.get(section) or ()) or any(_config.get(DEFAULT_SECTION) or ()):
        return True
    prefix = "ANNUAL_REPORT_LLM_"
    suffix = f"_{section.upper()}" if module else ""
    for name in os.environ:
        if not name.startswith(prefix) or not os.environ.get(name):
            continue
        if not module:
            return True
        if name.endswith(suffix) or not any(name.endswith(f"_{m.upper()}") for m in MODULES):
            return True
    return False


def last_error() -> dict | None:
    """上一次真调用失败的现场：{"code": 401, "message": "…", "url": "…", "module": "semantics"}。
    成功一次就清空。自检脚本用它如实报错码，日志里也留一份（不吞错）。里面永远没有 key。"""
    error = _last_error_var.get()
    return dict(error) if isinstance(error, dict) else None


def last_finish_reason() -> str | None:
    """独立通道最近一次响应里的 finish_reason（没有则 None）；不保存任何正文。"""
    return _last_finish_reason_var.get()


def _remember(code, message: str, url: str, module: str | None) -> dict:
    """记下这次失败的现场：永久错打 WARNING（线上能看见），临时错只 debug。返回该记录。"""
    record = {"code": code, "message": str(message or "")[:400], "url": url, "module": module_key(module)}
    _last_error_var.set(record)
    detail = "LLM 失败 code=%s module=%s url=%s：%s" % (
        record["code"], record["module"] or "default", record["url"], record["message"])
    if isinstance(code, int) and code in (401, 402, 403, 404):
        log.warning(detail)
    else:
        log.debug(detail)
    return record


# ───────────────────────── HTTP 一发 ─────────────────────────
def _payload(prompt: str, system: str, model: str, temperature: float | None = None,
             max_tokens: int | None = None) -> dict:
    """组 OpenAI 对齐请求体：system 为空就不塞 system 消息，别给模型一个空角色。
    temperature / max_tokens 传 None 就用本模块的默认值（三级 kind 各自的值由调用方带来）。"""
    messages = []
    if system and system.strip():
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    return {
        "model": model,
        "messages": messages,
        "temperature": TEMPERATURE if temperature is None else float(temperature),
        "max_tokens": MAX_TOKENS if max_tokens is None else int(max_tokens),
        "stream": False,
    }


def _post(url: str, body: bytes, key: str, timeout: float):
    """发一次 POST，返回响应对象。urlopen 抽成一个函数，测试里拿它当唯一的联网口换掉。
    key 为空就不带 Authorization（带个空 Bearer 反而容易被上游判坏请求）。key 只进请求头，不进日志。"""
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    if is_local_url(url):
        return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)  # 端点来自配置或公开默认，只有 OpenAI 对齐的 http(s)


def _read_body(resp) -> str:
    """把响应体读成 str：真响应给 bytes，测试替身可能直接给 str；读完顺手关掉。"""
    try:
        raw = resp.read()
    finally:
        close = getattr(resp, "close", None)
        if callable(close):
            try:
                close()
            except OSError as e:  # 关闭失败不影响已经读到的内容
                log.debug("响应关闭失败：%r", e)
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    return raw if isinstance(raw, str) else ""


def _error_body(err: urllib.error.HTTPError) -> str:
    """把 HTTPError 的响应体读出来（上游的 JSON 错误消息就在里面，自检要如实报）。
    fp 为 None（测试替身 / 连接已断）时读不到，返回空串——这里只管「能读到就读」。"""
    try:
        raw = err.read()
    except (AttributeError, OSError, ValueError) as e:
        log.debug("HTTP 错误体读不出来：%r", e)
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace").strip()
    return raw.strip() if isinstance(raw, str) else ""


def _content_from(data) -> str:
    """只取补全的最终正文：`message.content` / choice 的 `content` / `text`。

    `reasoning_content` 只属于模型推理过程，绝不作为用户文案或阶段 JSON 的替代正文；只有推理、
    没有最终正文时返回空串。
    """
    if not isinstance(data, dict):
        return ""
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    message = first.get("message")
    buckets = [message, first]  # 先 message 层，再 choice 层（有的实现对齐得不严）
    for bucket in buckets:
        if not isinstance(bucket, dict):
            continue
        for field in ("content", "text"):
            value = bucket.get(field)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _sleep(seconds: float) -> None:
    """退避睡眠抽成函数：测试里换掉它，跑用例不用真等。"""
    if seconds > 0:
        time.sleep(seconds)


def _backoff(attempt: int) -> float:
    """第 attempt 次（0 起）失败后的退避秒数：0.5、1.0、2.0…，封顶 MAX_BACKOFF。"""
    return min(RETRY_BACKOFF * (2 ** attempt), MAX_BACKOFF)


# ───────────────────────── 对外：call ─────────────────────────
def call(
    prompt: str,
    *,
    system: str = "",
    model: str | None = None,  # default-ok: 不传=不覆盖，用 settings() 按模块解析出的模型，不是「空模型」
    module: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> str | None:
    """真模型调用一次（失败可重试 retries 次）。成功返回正文，失败返回 None——**不抛**。

    module 决定用哪一段配置（semantics / themes / angles，None = 默认段）；model 是显式参数，最高优先；
    temperature / max_tokens 传了就进请求体，不传用本模块默认值（三级 kind 的 0.2/0.4/0.7 由调用方带来）。
    失败面覆盖：没 base、网络错、超时、非 2xx、响应不是 JSON、正文为空。
    **单跳**：端点解析出来就是唯一目标，网络失败也不会换到别的服务上再试一遍。
    调用方拿到 None 就退回确定性兜底（call=None 那条路），所以这里绝不能把异常放出去；
    但每次失败现场都进 last_error()，永久错（401/402/403/404）打 WARNING，不掩盖。
    """
    if not isinstance(prompt, str) or not prompt.strip():
        log.debug("LLM 调用跳空 prompt")
        return None

    # 每次独立调用的现场放在当前上下文（线程 / asyncio task）里，并发调用互不覆盖。
    _last_error_var.set(None)
    _last_finish_reason_var.set(None)
    base, target_model, key = _target(module, model)
    if not base:
        _remember("no_base", "没有可用的 base_url", "", module)
        return None
    return _attempt(base, target_model, key, prompt, system, timeout, retries, module,
                    temperature=temperature, max_tokens=max_tokens)


def _attempt(base: str, model: str, key: str, prompt: str, system: str,
             timeout: float, retries: int, module: str | None,
             temperature: float | None = None, max_tokens: int | None = None) -> str | None:
    """对唯一的目标端点跑「首次 + retries 次重试」那一圈。成功返回正文，失败返回 None 并留下 last_error()。"""
    url = base + CHAT_PATH
    body = json.dumps(_payload(prompt, system, model, temperature, max_tokens), ensure_ascii=False).encode("utf-8")
    attempts = max(0, int(retries)) + 1

    for attempt in range(attempts):
        try:
            _last_finish_reason_var.set(None)
            resp = _post(url, body, key, timeout)
            text = _read_body(resp)
            data = json.loads(text) if text else None
            choices = data.get("choices") if isinstance(data, dict) else None
            first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
            finish = first.get("finish_reason") if isinstance(first, dict) else None
            if isinstance(finish, str) and finish.strip():
                _last_finish_reason_var.set(finish.strip())
            content = _content_from(data)
            if content:
                _last_error_var.set(None)  # 成功一次就把上次的现场清掉
                return content
            # 只记录元数据，绝不把响应体（其中可能含 reasoning_content）写进日志或 last_error。
            finish_reason = _last_finish_reason_var.get()
            log.debug("LLM 成功传输但正文为空（第 %d 次）：finish_reason=%s body_chars=%d；交阶段层处理",
                      attempt + 1, finish_reason, len(text or ""))
            _remember("empty", f"empty content (finish_reason={finish_reason or 'unknown'})",
                      url, module)
            # 成功传输但无最终正文：底层不再重试，交阶段层判断是否做唯一一次格式修复。
            return None
        except urllib.error.HTTPError as e:
            code = int(getattr(e, "code", 0) or 0)
            message = _error_body(e) or str(getattr(e, "reason", "") or e)
            _remember(code, message, url, module)
            # 4xx 里的永久错（401 key 不对、402 没余额、403 没权限、400 参数错）重试毫无意义，直接收工
            if 400 <= code < 500 and code not in RETRYABLE_STATUS:
                log.debug("LLM HTTP %s（永久错，不重试）：%s", code, message[:200])
                return None
            log.debug("LLM HTTP %s（第 %d 次）：%s", code or "?", attempt + 1, message[:200])
        except (TimeoutError, urllib.error.URLError, ConnectionError) as e:
            log.debug("LLM 网络失败（第 %d 次）：%r", attempt + 1, e)
            _remember("network", repr(e), url, module)
        except (ValueError, UnicodeDecodeError) as e:
            # json.loads 的 JSONDecodeError 是 ValueError 子类：响应不是合法 JSON，重试可能撞上好的
            log.debug("LLM 响应解不开（第 %d 次）：%r", attempt + 1, e)
            _remember("bad_json", repr(e), url, module)
        except OSError as e:
            log.debug("LLM IO 失败（第 %d 次）：%r", attempt + 1, e)
            _remember("io", repr(e), url, module)
        except (TypeError, ValueError, KeyError, IndexError, AttributeError, RuntimeError, OSError, StopIteration) as e:  # 收口：网络/解析/形状这几类；其它异常继续往上抛
            log.debug("LLM 未知失败（第 %d 次）：%r", attempt + 1, e)
            _remember("unexpected", repr(e), url, module)
        if attempt + 1 < attempts:
            _sleep(_backoff(attempt))
    return None


def caller(module: str | None = None) -> Callable[..., str | None]:
    """给 semantics / themes / angles 用的可调用对象：`caller("themes")` 之后每次调用都自带这一段配置。

        themes.build(census, call=llm.caller("themes"))

    额外 kw 原样转给 call()（system / model / timeout / retries / temperature / max_tokens 都能透传），
    module 默认就是这里给的那段。
    """
    def _call(prompt: str, **kw) -> str | None:
        kw.setdefault("module", module)
        return call(prompt, **kw)

    _call.__name__ = f"llm_caller_{module_key(module) or DEFAULT_SECTION}"
    _call.__doc__ = f"llm.call 绑定到模块 {module_key(module) or DEFAULT_SECTION} 的可调用对象"
    setattr(_call, "mod", sys.modules.get(__name__))
    return _call


# ───────────────────────── JSON / 阶段解析与诊断 ─────────────────────────
_FENCE_RE = re.compile(r"^\s*```[A-Za-z0-9_-]*\s*\n?|\n?\s*```\s*$")
_LONE_FENCE_RE = re.compile(r"```[A-Za-z0-9_-]*")

STAGE_DIAGNOSTIC_KEY = "_stage_diagnostic"
_STAGE_ALIASES = {
    "semantic": "semantics", "semantics": "semantics",
    "angle": "angles", "angles": "angles",
    "theme": "themes", "themes": "themes",
    "narrative": "narrative",
}
# 每阶段至少要有一个「非空且内层类型正确」的目标字段；部分回包仍可逐槽合并，
# 但空壳 / 错误内层类型 / 无关键不再算结构有效。
_NARRATIVE_FIELDS: dict[str, tuple[str, ...]] = {
    "p1": ("headline", "input_line", "output_line", "bill_note"),
    "p2": ("headline", "agent_note", "model_note"),
    "p3": ("headline", "busiest_note", "late_note"),
    "p4": ("headline", "labels_note"),
}
_EXAMPLE_CONTEXT_RE = re.compile(
    r"(?i)(?:\bfor\s+example\b|\bfor\s+instance\b|\be\.?g\.?\b|"
    r"\bexample(?:\s+(?:only|output|format))?\b|\bsample\s+(?:output|json)\b|"
    r"例如|比如|示例(?:如下|输出|内容|格式)?|举个例子|举例如下|例子)"
)
_FINAL_CONTEXT_RE = re.compile(
    r"(?i)(?:\bfinal(?:\s+(?:answer|result|output|json|response))?\b|"
    r"\bhere\s+is\s+(?:(?:the|a|an)\s+)?(?:final\s+)?(?:json|output|result|answer)\b|"
    r"\bbelow\s+is\s+(?:(?:the|a|an)\s+)?(?:final\s+)?(?:json|output|result|answer)\b|"
    r"\bfollowing\s+is\s+(?:(?:the|a|an)\s+)?(?:final\s+)?(?:json|output|result|answer)\b|"
    r"\bactual(?:\s+(?:answer|result|output|json))?\b|\banswer\b|\bresult\b|\boutput\b|"
    r"最终(?:答案|结果|输出|JSON|json)?|答案|实际(?:输出|结果|答案|JSON)?|"
    r"真正(?:的)?(?:输出|答案|结果)?|现在输出|结果如下|输出如下|"
    r"(?:JSON|json)\s*(?:如下|如下所示|见下|is\s+as\s+follows|as\s+follows)|"
    r"(?:如下|以下)(?:是|为)?\s*(?:最终|真正|实际)?\s*(?:的)?\s*(?:JSON|json|答案|结果|输出))"
)
_EXAMPLE_SUFFIX_RE = re.compile(
    r"(?i)^[\s`>*#\-\[\]()（）【】]*[，,。;；:：!！]?\s*"
    r"(?:以上(?:仅|只是|只)?(?:是|为)?(?:示例|例子)|这(?:仅|只)?(?:是|为)?(?:一个)?示例|仅(?:供|作)?示例|"
    r"示例(?:而已|内容|输出)?|不用照抄|不要照抄|别照抄|勿照抄|不能照抄|不要以此为答案|"
    r"不是(?:最终)?答案|非最终答案|(?:this\s+is\s+)?(?:just\s+|only\s+)?an?\s+example(?:\s+only)?|"
    r"example\s+only|for\s+illustration(?:\s+only)?|do\s+not\s+copy|don't\s+copy|"
    r"not\s+the\s+(?:final\s+)?answer)"
)
_FINAL_SUFFIX_RE = re.compile(
    r"(?i)^[\s`>*#\-\[\]()（）【】]*[，,。;；:：!！]?\s*"
    r"(?:以上(?:就)?是?(?:最终|实际)?(?:答案|结果|输出)|最终(?:答案|结果|输出)|"
    r"(?:this\s+is\s+)?(?:the\s+)?final\s+(?:answer|result|output))"
)
_NEGATED_EXAMPLE_RE = re.compile(
    r"(?i)(?:\b(?:not|isn't|is\s+not|ain't|never|no)\s+(?:(?:just|merely|only|really)\s+)?"
    r"(?:an?\s+)?example\b|不是\s*(?:一个)?\s*(?:示例|例子)|并非\s*(?:一个)?\s*(?:示例|例子)|非\s*(?:示例|例子))"
)
_EXAMPLE_CLAUSE_TAIL_RE = re.compile(
    r"(?i)(?:\s*[，,：:]\s*|\s+)?"
    r"(?:(?:输出|结果|内容|JSON|json|output|result|content)\s*)?"
    r"(?:(?:格式|示例|例子|format|sample|only)\s*)?"
    r"(?:(?:如下|如下所示|以下(?:是|为)?|见下|as\s+follows|below)\s*)?"
    r"(?:(?:的)?\s*(?:JSON|json|输出|结果|内容|答案|output|result|content|answer)\s*)?"
    r"(?:\s*[:：，,]\s*)?"
)


class StageDocument(dict):
    """对外仍是原契约里的普通映射（键集合 / JSON 完全不增加字段），阶段诊断挂在属性上。

    调用方用 `stage_diagnostic(doc)` / `take_stage_diagnostic(doc)` 读取；直接 `dict(doc)` 或
    `json.dumps(doc)` 不会把内部诊断带入 HTML / 落盘 payload。
    """

    def __init__(self, *args, stage_diagnostic: dict | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self._stage_diagnostic = dict(stage_diagnostic) if isinstance(stage_diagnostic, dict) else None


def _norm_stage(stage: str | None, *, allow_none: bool = False) -> str | None:
    if stage is None and allow_none:
        return None
    key = str(stage or "").strip().lower()
    if key.startswith("annual_report."):
        key = key.split(".", 1)[1]
    normalized = _STAGE_ALIASES.get(key)
    if normalized is None:
        raise ValueError(f"unsupported annual report stage: {stage!r}")
    return normalized


def _valid_insight_row(value: Any) -> bool:
    if not isinstance(value, dict) or not has_text(value.get("text")):
        return False
    evidence = value.get("evidence")
    if has_text(evidence):
        return True
    return isinstance(evidence, list) and bool(evidence) and all(has_text(item) for item in evidence)


def _valid_day_block(value: Any) -> bool:
    return isinstance(value, dict) and (
        has_text(value.get("name")) or has_text(value.get("quote")))


def _stage_matches(stage: str | None, data: dict) -> bool:
    if stage is None:
        return True
    if stage == "semantics":
        projects = data.get("projects")
        if isinstance(projects, list) and any(
                isinstance(item, dict) and has_text(item.get("name")) for item in projects):
            return True
        return any(_valid_day_block(data.get(key)) for key in ("busiest_day", "latest_night"))
    if stage == "angles":
        if has_text(data.get("letter")):
            return True
        if any(has_text(data.get(key)) for key in ("card_badge", "verdict_title", "golden_quote")):
            return True
        insights = data.get("insights")
        return isinstance(insights, list) and any(_valid_insight_row(item) for item in insights)
    if stage == "themes":
        themes = data.get("themes")
        return isinstance(themes, list) and any(
            isinstance(item, dict) and (
                has_text(item.get("title")) or has_text(item.get("summary")))
            for item in themes
        )
    if stage == "narrative":
        for key, fields in _NARRATIVE_FIELDS.items():
            block = data.get(key)
            if isinstance(block, dict) and any(has_text(block.get(field)) for field in fields):
                return True
        return False
    return False


def _scan_json_layout(text: str) -> tuple[list[tuple[int, int, str]], list[int], list[int]]:
    """扫出 bracket-depth=0 的顶层完整对象、未闭合 opener 位置、全部结构字符位置。

    只在字符串外计 `{}` / `[]`；嵌套对象（例如未闭合顶层数组里的对象）不是顶层答案。
    """
    spans: list[tuple[int, int, str]] = []
    stack: list[tuple[str, int]] = []
    structural: list[int] = []
    in_str = False
    escaped = False
    for index, ch in enumerate(text):
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            structural.append(index)
            stack.append((ch, index))
        elif ch in "}]":
            structural.append(index)
            if not stack:
                continue
            opener, start = stack[-1]
            if (opener, ch) not in {("{", "}"), ("[", "]")}:
                continue
            stack.pop()
            if not stack and opener == "{":
                spans.append((start, index + 1, text[start : index + 1]))
    spans.sort(key=lambda item: (item[1], item[0]))
    return spans, [start for _opener, start in stack], structural


def _is_example_json_final(text: str, match: re.Match[str]) -> bool:
    """`example JSON ...` 不是最终语境正面信号。"""
    if not match.group(0).lower().startswith("json"):
        return False
    before = text[max(0, match.start() - 24):match.start()]
    return bool(re.search(r"(?i)(?:\bexample|\bsample|示例)\s*$", before))


def _example_clause_ranges(text: str, matches: list[re.Match[str]]) -> list[tuple[int, int]]:
    """示例短语 + 紧邻的同一引导分句（如“示例输出如下”“例如，以下是 JSON”）都算示例语境。"""
    ranges: list[tuple[int, int]] = []
    for match in matches:
        end = match.end()
        for _ in range(5):
            tail = _EXAMPLE_CLAUSE_TAIL_RE.match(text, end)
            if tail is None or tail.end() == end:
                break
            end = tail.end()
        ranges.append((match.start(), end))
    return ranges


def _looks_like_example_only(text: str, start: int, end: int, previous_end: int) -> bool:
    """最后一个对象是否只是示例语境且没有最终答案标记；命中时不许当阶段正文。"""
    prefix = text[previous_end:start][-240:]
    suffix = text[end:][:160]
    if _EXAMPLE_SUFFIX_RE.search(suffix):
        return True
    clean_prefix = _NEGATED_EXAMPLE_RE.sub(lambda match: " " * len(match.group(0)), prefix)
    example = list(_EXAMPLE_CONTEXT_RE.finditer(clean_prefix))
    example_ranges = _example_clause_ranges(clean_prefix, example)
    final = [match for match in _FINAL_CONTEXT_RE.finditer(clean_prefix)
             if not _is_example_json_final(clean_prefix, match)
             and not any(match.start() < clause_end and match.end() > clause_start
                         for clause_start, clause_end in example_ranges)]
    if not example:
        return False
    if final and final[-1].start() > example[-1].start():
        return False
    return not _FINAL_SUFFIX_RE.search(suffix)


def stage_parse_detail(raw: Any, stage: str | None) -> dict:
    """解析并说明阶段回包的结果：`{"data", "parse_result", "fallback_reason"}`。

    `parse_result` ∈ {ok, empty_body, truncated, invalid_json, schema_mismatch}。
    只接受完整、配平且内层类型正确非空目标字段的 JSON 对象。正文有多个顶层对象时只检查**最后一个**：
    它非法或结构不符就直接失败，不回退更早候选；示例语境且无最终答案标记的对象同样跳过。
    不会补全、猜测截断内容或拼补字段。
    """
    key = _norm_stage(stage, allow_none=True)
    if isinstance(raw, dict):
        if _stage_matches(key, raw):
            return {"data": raw, "parse_result": "ok", "fallback_reason": None}
        return {"data": None, "parse_result": "schema_mismatch", "fallback_reason": "schema_mismatch"}
    if raw is None:
        return {"data": None, "parse_result": "empty_body", "fallback_reason": "empty_body"}
    if not isinstance(raw, str):
        return {"data": None, "parse_result": "schema_mismatch", "fallback_reason": "schema_mismatch"}
    if not raw.strip():
        return {"data": None, "parse_result": "empty_body", "fallback_reason": "empty_body"}

    stripped = _strip_fence(raw)
    if not stripped:
        return {"data": None, "parse_result": "empty_body", "fallback_reason": "empty_body"}
    try:
        direct = json.loads(stripped)
    except ValueError:
        direct = None
    else:
        if isinstance(direct, dict) and _stage_matches(key, direct):
            return {"data": direct, "parse_result": "ok", "fallback_reason": None}
        return {"data": None, "parse_result": "schema_mismatch", "fallback_reason": "schema_mismatch"}

    spans, unmatched, structural = _scan_json_layout(stripped)
    if unmatched:
        return {"data": None, "parse_result": "truncated", "fallback_reason": "truncated"}
    if not spans:
        if any(ch in stripped for ch in "[]"):
            return {"data": None, "parse_result": "schema_mismatch", "fallback_reason": "schema_mismatch"}
        return {"data": None, "parse_result": "invalid_json", "fallback_reason": "invalid_json"}
    start, end, candidate = spans[-1]
    if any(pos >= end for pos in structural):
        return {"data": None, "parse_result": "invalid_json", "fallback_reason": "invalid_json"}
    try:
        parsed = json.loads(candidate)
    except ValueError:
        return {"data": None, "parse_result": "invalid_json", "fallback_reason": "invalid_json"}
    if not isinstance(parsed, dict):
        return {"data": None, "parse_result": "schema_mismatch", "fallback_reason": "schema_mismatch"}
    previous_end = spans[-2][1] if len(spans) > 1 else 0
    if _looks_like_example_only(stripped, start, end, previous_end):
        return {"data": None, "parse_result": "schema_mismatch", "fallback_reason": "schema_mismatch"}
    if not _stage_matches(key, parsed):
        return {"data": None, "parse_result": "schema_mismatch", "fallback_reason": "schema_mismatch"}
    return {"data": parsed, "parse_result": "ok", "fallback_reason": None}


def parse_stage_json(raw: Any, stage: str) -> dict | None:
    """公共阶段 JSON 入口：dict / 正文 / 围栏 / 配平完整对象；按阶段键与类型取最终有效对象。"""
    return stage_parse_detail(raw, stage)["data"]


def classify_stage_failure(fallback_reason: str | None,
                           parse_result: str | None = "not_attempted") -> str | None:
    """Map a stage fallback/parse outcome to the RPC-visible failure taxonomy."""
    reason = str(fallback_reason or "")
    parse = str(parse_result or "")
    if not reason:
        return None
    if reason == "not_configured":
        return "model_not_configured"
    if reason == "no_material":
        return "no_material"
    if reason == "service_error":
        return "provider_error"
    if reason == "privacy_denied":
        return "privacy_blocked"
    if reason == "fact_rejected":
        return "stage_rejected"
    if reason in {"empty_body", "truncated", "invalid_json", "schema_mismatch"}:
        return "llm_output_invalid"
    if parse in {"empty_body", "truncated", "invalid_json", "schema_mismatch"}:
        return "llm_output_invalid"
    return "stage_rejected"


def make_stage_diagnostic(
    stage: str,
    *,
    attempted: bool = False,
    finish_reason: str | None = None,
    body_length: int = 0,
    parse_result: str = "not_attempted",
    accepted_slots: int = 0,
    fallback_reason: str | None = None,
    stage_failure_kind: str | None = None,
    gate_reason: str | None = None,
) -> dict:
    """构造固定形状的阶段诊断摘要（只含元数据；绝不携带响应原文 / 推理原文）。"""
    key = _norm_stage(stage) or str(stage)
    failure_kind = (str(stage_failure_kind) if stage_failure_kind
                    else classify_stage_failure(fallback_reason, parse_result))
    return {
        "stage": key,
        "attempted": bool(attempted),
        "finish_reason": str(finish_reason) if isinstance(finish_reason, str) and finish_reason else None,
        "body_length": max(0, int(body_length or 0)),
        "parse_result": str(parse_result or "not_attempted"),
        "accepted_slots": max(0, int(accepted_slots or 0)),
        "fallback_reason": str(fallback_reason) if fallback_reason else None,
        "stage_failure_kind": failure_kind,
        "gate_reason": str(gate_reason) if gate_reason else None,
    }


# Public alias for callers that read the taxonomy helper by field name.
stage_failure_kind = classify_stage_failure


def skipped_stage_diagnostic(stage: str, fallback_reason: str) -> dict:
    """未进入模型调用（无材料 / 未配置 / 隐私拒绝等）时供 A、C 复用的阶段摘要。"""
    return make_stage_diagnostic(stage, attempted=False, fallback_reason=fallback_reason)


def attach_stage_diagnostic(doc: dict, diagnostic: dict | None) -> StageDocument:
    """把阶段摘要挂到返回文档属性上；映射键与 JSON 形态保持原契约不变。"""
    return StageDocument(doc if isinstance(doc, dict) else {}, stage_diagnostic=diagnostic)


def stage_diagnostic(doc: Any) -> dict | None:
    """读取真实返回对象上的阶段摘要（也支持普通 dict 的私有键形式）；读取结果总是副本。"""
    if isinstance(doc, StageDocument) and isinstance(getattr(doc, "_stage_diagnostic", None), dict):
        return dict(doc._stage_diagnostic)
    if isinstance(doc, dict) and isinstance(doc.get(STAGE_DIAGNOSTIC_KEY), dict):
        return dict(doc[STAGE_DIAGNOSTIC_KEY])
    return None


def take_stage_diagnostic(doc: Any) -> tuple[Any, dict | None]:
    """拆出 `(plain_doc, diagnostic)`：A / C 在落盘或过材料清洗前调用，避免内部诊断混入公共结构。"""
    diagnostic = stage_diagnostic(doc)
    if isinstance(doc, dict):
        plain = dict(doc)
        plain.pop(STAGE_DIAGNOSTIC_KEY, None)
        return plain, diagnostic
    return doc, diagnostic


def stage_body_length(raw: Any) -> int:
    """阶段正文长度：只看最终回包字符串的原始字符数；dict / None 记 0。"""
    return len(raw) if isinstance(raw, str) else 0


def invoke_stage_call(call: Callable[..., Any], prompt: str, *, retry: bool = False, temperature: float | None = None) -> Any:
    """调用阶段模型：支持只收 prompt、收 system、或收 **kw 的真通道与测试替身。

    修复请求（`retry=True`）对接受 `**kw` 或显式 `retries` 参数的 call 传 `retries=0`，
    让宿主 `_KindCaller` / 独立 `caller` 关闭底层重试；只收 prompt（或只收 system）的原签名
    按原样调用，不传它不支持的参数。
    """
    kwargs: dict[str, Any] = {"system": JSON_ONLY_SYSTEM}
    if retry:
        kwargs["retries"] = 0
    if temperature is not None:
        kwargs["temperature"] = float(temperature)
    try:
        sig = inspect.signature(call)
    except (TypeError, ValueError):
        return call(prompt, **kwargs)
    params = list(sig.parameters.values())
    if not any(param.kind == param.VAR_KEYWORD for param in params):
        names = {
            param.name for param in params
            if param.kind in (param.POSITIONAL_OR_KEYWORD, param.KEYWORD_ONLY)
        }
        kwargs = {name: value for name, value in kwargs.items() if name in names}
    return call(prompt, **kwargs)


def call_finish_reason(call: Any) -> str | None:
    """取本次阶段调用的 finish_reason：宿主 kind 通道读调用器属性，独立通道读最近响应元数据。"""
    value = getattr(call, "finish_reason", None)
    if isinstance(value, str) and value.strip():
        return value.strip()
    if getattr(call, "mod", None) is sys.modules.get(__name__):
        return last_finish_reason()
    return None


def call_error_kind(call: Any) -> str | None:
    """本次调用是否已经给出服务 / 隐私失败类别。

    宿主调用器可在每次调用前重置并暴露 `last_error_kind`（如 `service_error` / `privacy_denied`）；
    独立 `_Caller` 直接读本模块 last_error（`empty` 不算服务异常，由阶段按空正文处理）。
    """
    for attr in ("last_error_kind", "error_kind", "_last_error_kind"):
        value = getattr(call, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    if getattr(call, "mod", None) is sys.modules.get(__name__):
        error = last_error()
        code = error.get("code") if isinstance(error, dict) else None
        if isinstance(code, str) and code and code != "empty":
            return code
        if isinstance(code, int):
            return str(code)
    return None


def is_privacy_error(error: BaseException) -> bool:
    """隐私护栏 / 隐私拒绝：阶段走安全兜底，不发起格式修复请求。"""
    names = [cls.__name__.lower() for cls in type(error).__mro__]
    if any("privacy" in name for name in names):
        return True
    text = str(error or "").lower()
    return "privacy" in text or "隐私" in text


def _strip_fence(text: str) -> str:
    """去掉 ``` / ```json 围栏：先剥首尾那对，再兜底删掉零星的反引号围栏。"""
    out = _FENCE_RE.sub("", text.strip())
    if "```" in out:
        out = _LONE_FENCE_RE.sub("", out)
    return out.strip()


def _first_json_object(text: str) -> str:
    """从文本里切出第一个括号配平的 {...} 块（跳过字符串里的花括号与转义）。找不到 → 空串。"""
    start = text.find("{")
    if start < 0:
        return ""
    depth = 0
    in_str = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return ""  # 括号没配平（回包被截断）


def parse_json(text: str | None) -> dict | None:
    """把模型回包解成 dict：扩展候选提取，取最后一个完整配平的有效对象；截断不拼补。"""
    return stage_parse_detail(text, None)["data"]


def call_json(
    prompt: str,
    *,
    system: str = "",
    keys: tuple[str, ...] = (),
    module: str | None = None,
    **kw,
) -> dict | None:
    """要一段 JSON 回来的调用：call() → 去围栏 → json.loads → 正则/配平抽 {...} 再试 → keys 校验。

    keys 非空时这几个键必须都在（缺一个就返回 None，让调用方退回兜底），其余 **kw 原样转给 call()。
    """
    text = call(prompt, system=system or JSON_ONLY_SYSTEM, module=module, **kw)
    if text is None:
        return None
    data = parse_json(text)
    if data is None:
        log.debug("LLM 回包不是有效 JSON：body_chars=%d", len(text or ""))
        return None
    missing = [k for k in keys if k not in data]
    if missing:
        log.debug("LLM 回包缺键 %s：body_chars=%d", missing, len(text or ""))
        return None
    return data
