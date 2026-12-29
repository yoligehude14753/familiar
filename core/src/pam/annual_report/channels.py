# 接入渠道分类（CONTRACT v3.3 §1）：一个会话走的是「官方订阅 / 官方 API / 中转 / 本地」里的哪一类。
#
# 判据只看**各 Agent 自己的本地配置文件**：
#   ~/.claude/settings.json · ~/.claude/settings.local.json · ~/.codex/config.toml
#   ~/.dsh/config* · ~/.gemini/settings.json（能找到几个算几个）
#
# **绝不看进程环境变量**：os.environ 里挂着什么 base_url，说的是「这台机器装过什么东西」，
# 不是「这批会话走了哪条线」。真实盘面里进程环境常年挂着某个中转的 DEEPSEEK_BASE_URL /
# OPENAI_BASE_URL，照它判会把 37% 的官方会话冤枉成 relay —— v3.3 就是来修这个的。
#
# 配置文件里没有 base_url / 中转域 / 本地模型迹象 → 这个会话「拿不准」，classify() 返回 ""，
# 既不进分子也不进分母；summarize() 只在「至少两类都真的判出来」时才输出，否则返回 []
# （渲染隐藏整块）。拿不准的宁愿不写。
#
# 输出只有类别与占比：**零域名、零 Key、零账号**（域名只在模块内部当判据用）。
from __future__ import annotations
from decimal import Decimal, ROUND_HALF_UP

import json
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .privacy import private_host

try:  # Python 3.11+ 自带 tomllib；没有它时 `.codex/config.toml` 只做行级读取（_toml_lite）
    import tomllib
except ImportError:  # pragma: no cover - 旧解释器兜底
    tomllib = None  # type: ignore[assignment]

log = logging.getLogger("pam.annual_report.channels")

# 四类渠道：顺序即 census.channels 的输出顺序（渲染与评测按位置取，别改先后）
CHANNEL_IDS = ("official_subscription", "official_api", "relay", "local")
CHANNEL_NAMES = {"official_subscription": "官方订阅", "official_api": "官方 API", "relay": "中转", "local": "本地"}
UNDETERMINED = ""  # 拿不准：配置里看不出这条会话走了哪条线，一律不给类别
_SCALE = 1_000_000  # share 用百万分之一的定点数分，余数补给最大的那一类，浮点相加也稳在 1

# 官方直连域名（各家自己的域名）。不在这里、也不是本机 / 内网的 base_url 一律当中转站。
_OFFICIAL_HOSTS = (
    "anthropic.com", "claude.ai",
    "openai.com", "chatgpt.com", "oaistatic.com", "oaiusercontent.com",
    "googleapis.com", "google.com", "antigravity.google",
    "deepseek.com",
    "moonshot.cn", "moonshot.ai", "kimi.com",
    "bigmodel.cn", "zhipuai.cn",
    "minimaxi.com", "minimax.io",
    "x.ai",
    "cursor.com", "cursor.sh",
    "qoder.com", "codebuddy.ai", "factory.ai",
)

# 模型名自带的「这是本地部署」标记：推理框架名、量化标签、:7b 这类尺寸标签
_LOCAL_MODEL = re.compile(
    r"(?:ollama|lm-?studio|llama[-.]?cpp|vllm|gguf|mlx|localai|llamafile|text-generation-webui)"
    r"|(?::\d+(?:\.\d+)?b\b)"
    r"|(?:-\d+(?:\.\d+)?b(?:-|$))"
    r"|(?:q[2-8]_k(?:_[ms])?)",
    re.I,
)
# 模型名带路由前缀（CONTRACT §3.2 的剥离清单）：这种前缀本身就说明走了中转 / 聚合站
_RELAY_MODEL = re.compile(
    r"^(?:cpa|openrouter|relay|oneapi|one-api|newapi|new-api|proxy|mirror|siliconflow|together|groq|deepinfra|"
    r"fireworks|novita|hyperbolic|aihubmix|ohmygpt)/",
    re.I,
)

# 本机 / 内网 base_url 上「确实是本地推理服务」的端口：ollama 11434/11435、LM Studio 1234、
# llamafile 1337、text-generation-webui 7860、vLLM / LocalAI 8000。
# 不往里塞 8080/5000 这种通用端口 —— 本机网关（cockpit / grouter 之类）也长这样，猜成 local 是冤枉人。
_LOCAL_INFERENCE_PORTS = frozenset({1234, 1337, 7860, 8000, 11434, 11435})
# base_url 里带这些字样 → 本地推理服务（域名 / 路径都算证据）
_LOCAL_ENDPOINT_WORDS = (
    "ollama", "lmstudio", "lm-studio", "vllm", "llama.cpp", "llamacpp",
    "localai", "llamafile", "text-generation-webui", "mlx",
)

# 厂商家族 → 它的 base_url 键 / API Key 键。按家族挑，别的家族的键不当数（免得张冠李戴）。
_FAMILY_ENV: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "anthropic": (("ANTHROPIC_BASE_URL", "CLAUDE_BASE_URL"), ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")),
    "openai": (("OPENAI_BASE_URL", "OPENAI_API_BASE", "OPENAI_API_BASE_URL"), ("OPENAI_API_KEY",)),
    "google": (("GEMINI_BASE_URL", "GOOGLE_GEMINI_BASE_URL", "GOOGLE_BASE_URL"), ("GEMINI_API_KEY", "GOOGLE_API_KEY")),
    "deepseek": (("DEEPSEEK_BASE_URL",), ("DEEPSEEK_API_KEY",)),
    "moonshot": (("MOONSHOT_BASE_URL", "KIMI_BASE_URL"), ("MOONSHOT_API_KEY", "KIMI_API_KEY")),
    "xai": (("XAI_BASE_URL", "GROK_BASE_URL"), ("XAI_API_KEY", "GROK_API_KEY")),
}
_GENERIC_BASE_ENV = ("LLM_BASE_URL", "API_BASE_URL", "AI_BASE_URL", "BASE_URL")
_ANY_API_KEYS = tuple(key for _urls, keys in _FAMILY_ENV.values() for key in keys)
_MODEL_ENVS = ("ANTHROPIC_MODEL", "CLAUDE_MODEL", "OPENAI_MODEL", "GEMINI_MODEL", "DEEPSEEK_MODEL", "LLM_MODEL")
_SUBSCRIPTION_TOKEN_ENVS = ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_SUBSCRIPTION", "CODEX_OAUTH_TOKEN",
                            "CHATGPT_ACCESS_TOKEN", "GEMINI_OAUTH_TOKEN")
_SUBSCRIPTION_MODES = frozenset({"chatgpt", "subscription", "oauth", "oauth-personal", "login", "sub"})
_MODE_ENVS = ("OPENAI_AUTH_MODE", "CODEX_AUTH_MODE", "CLAUDE_AUTH_MODE", "ANTHROPIC_AUTH_MODE", "AUTH_MODE")
_FAMILY_WORDS = (
    ("anthropic", ("claude", "anthropic")),
    ("openai", ("gpt", "codex", "openai", "o1-", "o3-", "o4-")),
    ("google", ("gemini", "google", "antigravity")),
    ("deepseek", ("deepseek",)),
    ("moonshot", ("kimi", "moonshot")),
    ("xai", ("grok", "xai")),
)
_SOURCE_WORDS = (("anthropic", ("claude",)), ("openai", ("codex", "copilot")), ("google", ("gemini", "antigravity")),
                 ("deepseek", ("dsh",)), ("moonshot", ("kimi",)), ("xai", ("grok",)))

# 配置文件里认得出「这是模型端点」的键（MCP / 工具的 url 不叫这个名字，不会误伤）
_BASE_URL_KEYS = frozenset({"base_url", "baseurl", "api_base", "api_base_url", "base_uri"})
_API_KEY_KEYS = frozenset({"api_key", "apikey", "api_token", "auth_token", "bearer_token", "experimental_bearer_token"})
_CONFIG_MODEL_KEYS = frozenset({"model", "default_model", "model_name"})

_UNSET = object()
_BOOK: Any = _UNSET  # 定价层（A1 的 pricing）加载一次：值是 (PriceBook, cost) 或 None
_CONFIG_CACHE: dict[str, dict[str, list[dict[str, Any]]]] = {}  # HOME → {家族: [配置证据, …]}


def _attr(session: Any, key: str, default: Any = None) -> Any:
    """Session 或它的 as_dict() 形态都认（评测脚本里有时直接喂字典）。"""
    if isinstance(session, dict):
        return session.get(key, default)
    return getattr(session, key, default)


def _env_map(env: Any) -> dict[str, str]:
    """env 可能是显式 dict 或它的混合形态：只留字符串值，键统一大写（值是 None / 空串当没设）。"""
    if env is None:
        return {}
    items = env.items() if hasattr(env, "items") else ()
    return {str(k).upper(): v.strip() for k, v in items if isinstance(v, str) and v.strip()}


def _family(session: Any) -> str:
    """按模型名判厂商家族；模型名认不出再看源（claude / codex / gemini …）；都认不出返回空串。"""
    model = str(_attr(session, "model", "") or "").lower()
    for fam, words in _FAMILY_WORDS:
        if any(word in model for word in words):
            return fam
    src = f"{_attr(session, 'agent', '') or ''} {_attr(session, 'source', '') or ''}".lower()
    for fam, words in _SOURCE_WORDS:
        if any(word in src for word in words):
            return fam
    return ""


# ---------------------------------------------------------------- 配置证据（signals）
#
# 一份 signal = 「某个 Agent 的配置说：这条线指向这个 base_url / 有没有 Key / 是不是登录态 / 跑什么模型」。
# 它只活在内存里，键名是内部字段名，永远不进输出。


def _blank_signals() -> dict[str, Any]:
    """空证据：base_url 空、无 Key、无订阅、无模型。"""
    return {"base_url": "", "api_key": False, "subscription": False, "model": ""}


def _has_evidence(sig: dict[str, Any]) -> bool:
    """这份配置到底说了点什么：什么都没有的文件不参与投票（否则会把「不知道」污染成「拿不准」）。"""
    return bool(sig.get("base_url") or sig.get("api_key") or sig.get("subscription") or sig.get("model"))


def _absorb_env_map(sig: dict[str, Any], env: dict[str, str], family: str) -> None:
    """把一份 env 形状的配置（键名照环境变量写）吸收进 signals。

    家族认得出来就只看那一家（别的家族的 Key 不当这个会话的凭据），认不出来才看通用键。
    """
    if family in _FAMILY_ENV:
        url_keys, key_keys = _FAMILY_ENV[family]
    else:
        url_keys, key_keys = _GENERIC_BASE_ENV, _ANY_API_KEYS
    if not sig["base_url"]:
        for key in url_keys:
            if env.get(key):
                sig["base_url"] = env[key]
                break
    if not sig["api_key"]:
        sig["api_key"] = any(env.get(key) for key in key_keys)
    if not sig["subscription"]:
        if any(env.get(key) for key in _SUBSCRIPTION_TOKEN_ENVS):
            sig["subscription"] = True
        elif any((env.get(key) or "").strip().lower() in _SUBSCRIPTION_MODES for key in _MODE_ENVS):
            sig["subscription"] = True
    if not sig["model"]:
        for key in _MODEL_ENVS:
            if env.get(key):
                sig["model"] = env[key]
                break


def _signals_from_env(env: dict[str, str], model: str, family: str) -> dict[str, Any]:
    """显式给的配置元数据 → 一份 signal（模型名以会话自己的为准）。"""
    sig = _blank_signals()
    sig["model"] = model
    _absorb_env_map(sig, env, family)
    return sig


# ---------------------------------------------------------------- 读各 Agent 的本地配置文件


def _load_json(path: Path) -> Any:
    """读一个 JSON 配置；读不了 / 不是 JSON（含 JSONC 注释）就记一条 warning 并当没有。"""
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except FileNotFoundError:  # 没装这个 Agent：正常情况，不当错误
        return None
    except OSError as exc:
        log.warning("年度报告渠道占比：读不了 %s（%s）", path.name, exc)
    except ValueError as exc:
        log.warning("年度报告渠道占比：%s 不是合法 JSON（%s）", path.name, exc)
    return None


def _load_toml(path: Path) -> Any:
    """读一个 TOML 配置；没有 tomllib 就退回行级读取（只认 _toml_lite 里那几个键）。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:  # 没装这个 Agent：正常情况，不当错误
        return None
    except OSError as exc:
        log.warning("年度报告渠道占比：读不了 %s（%s）", path.name, exc)
        return None
    if tomllib is None:  # pragma: no cover - 只有 3.11 以下会走到
        return _toml_lite(text)
    try:
        return tomllib.loads(text)
    except ValueError as exc:
        log.warning("年度报告渠道占比：%s 不是合法 TOML（%s）", path.name, exc)
        return None


_SECTION_LINE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
_KV_LINE = re.compile(r"^\s*([A-Za-z0-9_.\-]+)\s*=\s*(.+?)\s*$")


def _toml_scalar(raw: str) -> str:
    """TOML 标量的极小解析：去引号、去行尾注释。**只**用于 _toml_lite。"""
    text = raw.split(" #", 1)[0].strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1]
    return text


def _toml_lite(text: str) -> dict[str, Any]:
    """没有 tomllib 时的兜底：只挑 `model` / `model_provider` / 鉴权方式 /
    `[model_providers.<名字>].base_url`，形状与 tomllib 的结果一致，够渠道判定用。"""
    data: dict[str, Any] = {}
    providers: dict[str, dict[str, Any]] = {}
    section: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        head = _SECTION_LINE.match(stripped)
        if head:
            section = [part.strip().strip('"').strip("'") for part in head.group(1).split(".")]
            continue
        pair = _KV_LINE.match(stripped)
        if not pair:
            continue
        key, value = pair.group(1), _toml_scalar(pair.group(2))
        if not section:
            if key in ("model", "model_provider", "preferred_auth_method", "auth_mode"):
                data[key] = value
        elif section[0] == "model_providers" and len(section) == 2 and key == "base_url":
            providers.setdefault(section[1], {})["base_url"] = value
    if providers:
        data["model_providers"] = providers
    return data


def _claude_signals(path: Path) -> dict[str, Any] | None:
    """`~/.claude/settings.json`：`env` 里的 ANTHROPIC_* 覆盖、OAuth 登录态、主 Key。"""
    data = _load_json(path)
    if not isinstance(data, dict):
        return None
    sig = _blank_signals()
    env = data.get("env")
    if isinstance(env, dict):
        _absorb_env_map(sig, _env_map(env), "anthropic")
    if not sig["subscription"] and data.get("oauthAccount"):
        sig["subscription"] = True
    if not sig["api_key"]:
        primary = data.get("primaryApiKey")
        if isinstance(primary, str) and primary.strip():
            sig["api_key"] = True
    return sig


def _codex_signals(path: Path) -> dict[str, Any] | None:
    """`~/.codex/config.toml`：只看**当前生效**的那个 provider 的 base_url。

    `[model_providers.*]` 是一张目录（里面常年躺着好几个中转），不生效的那些不是证据 ——
    把它们都算进来，等于把所有会话都判成 relay，这就是要修的那个错。
    """
    data = _load_toml(path)
    if not isinstance(data, dict):
        return None
    sig = _blank_signals()
    model = data.get("model")
    if isinstance(model, str) and model.strip():
        sig["model"] = model.strip()
    provider = str(data.get("model_provider") or "").strip()
    providers = data.get("model_providers")
    if provider and isinstance(providers, dict):
        block = providers.get(provider)
        if isinstance(block, dict):
            url = block.get("base_url")
            if isinstance(url, str) and url.strip():
                sig["base_url"] = url.strip()
    mode = str(data.get("preferred_auth_method") or data.get("auth_mode") or "").strip().lower()
    if mode in _SUBSCRIPTION_MODES:
        sig["subscription"] = True
    return sig


def _gemini_signals(path: Path) -> dict[str, Any] | None:
    """`~/.gemini/settings.json`：`security.auth.selectedType` 是登录态还是 API Key，外加可能的 base_url。"""
    data = _load_json(path)
    if not isinstance(data, dict):
        return None
    sig = _blank_signals()
    security = data.get("security")
    auth = security.get("auth") if isinstance(security, dict) else None
    selected = str((auth or {}).get("selectedType") or "").strip().lower() if isinstance(auth, dict) else ""
    if selected:
        if selected in _SUBSCRIPTION_MODES or "oauth" in selected:
            sig["subscription"] = True
        elif "key" in selected:
            sig["api_key"] = True
    env = data.get("env")
    if isinstance(env, dict):
        _absorb_env_map(sig, _env_map(env), "google")
    for key in ("baseUrl", "base_url", "apiBaseUrl"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            sig["base_url"] = value.strip()
            break
    if not sig["api_key"]:
        for key in ("apiKey", "api_key"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                sig["api_key"] = True
                break
    return sig


_YAML_BASE_URL = re.compile(r"^\s*(?:base_url|baseUrl|api_base|api_base_url)\s*:\s*['\"]?([^\s'\"#]+)", re.I)
_YAML_API_KEY = re.compile(r"^\s*(?:api_key|apiKey|api_token|auth_token|bearer_token)\s*:\s*['\"]?[^\s'\"#]", re.I)
_YAML_MODEL = re.compile(r"^\s*(?:model|default_model)\s*:\s*['\"]?([^\s'\"#]+)", re.I)


def _yaml_signals(path: Path) -> dict[str, Any] | None:
    """无依赖的行级扫描：只认 `base_url:` / `api_key:` / `model:` 这几行（YAML 深解析要依赖，不加）。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:  # 没装这个 Agent：正常情况，不当错误
        return None
    except OSError as exc:
        log.warning("年度报告渠道占比：读不了 %s（%s）", path.name, exc)
        return None
    sig = _blank_signals()
    for line in text.splitlines():
        if not sig["base_url"]:
            hit = _YAML_BASE_URL.match(line)
            if hit:
                sig["base_url"] = hit.group(1)
                continue
        if not sig["api_key"] and _YAML_API_KEY.match(line):
            sig["api_key"] = True
            continue
        if not sig["model"]:
            hit = _YAML_MODEL.match(line)
            if hit:
                sig["model"] = hit.group(1)
    return sig


def _walk_signals(node: Any, sig: dict[str, Any], depth: int = 0) -> None:
    """结构化配置（JSON / TOML）里递归找端点迹象：base_url 类键、Key 类键、模型名。"""
    if depth > 6 or not isinstance(node, (dict, list)):
        return
    if isinstance(node, list):
        for item in node:
            _walk_signals(item, sig, depth + 1)
        return
    for key, value in node.items():
        name = str(key).strip().lower()
        text = value.strip() if isinstance(value, str) else ""
        if name in _BASE_URL_KEYS and text and not sig["base_url"]:
            sig["base_url"] = text
        elif name in _API_KEY_KEYS and text and not sig["api_key"]:
            sig["api_key"] = True
        elif name in _CONFIG_MODEL_KEYS and text and not sig["model"]:
            sig["model"] = text
        else:
            _walk_signals(value, sig, depth + 1)


def _dsh_signals(path: Path) -> dict[str, Any] | None:
    """`~/.dsh/config*`：json / toml 走结构化遍历，yaml 与无后缀走行级扫描。"""
    suffix = path.suffix.lower()
    if suffix == ".json":
        data = _load_json(path)
    elif suffix == ".toml":
        data = _load_toml(path)
    elif suffix in (".yaml", ".yml"):
        return _yaml_signals(path)
    else:
        data = _load_json(path)
        if data is None:
            return _yaml_signals(path)
    if not isinstance(data, dict):
        return None
    sig = _blank_signals()
    _walk_signals(data, sig)
    return sig


def _scan_agent_configs(root: Path) -> dict[str, list[dict[str, Any]]]:
    """扫一遍 root 下各 Agent 的配置，返回 {家族: [有内容的证据, …]}；没有的文件直接跳过。"""
    out: dict[str, list[dict[str, Any]]] = {}

    def add(family: str, sig: dict[str, Any] | None) -> None:
        if sig and _has_evidence(sig):
            out.setdefault(family, []).append(sig)

    add("anthropic", _claude_signals(root / ".claude" / "settings.json"))
    add("anthropic", _claude_signals(root / ".claude" / "settings.local.json"))
    add("openai", _codex_signals(root / ".codex" / "config.toml"))
    for rel in (".gemini/settings.json", ".gemini/config/settings.json"):
        add("google", _gemini_signals(root / rel))
    for path in sorted(root.glob(".dsh/config*")):  # ~/.dsh/config*：能找到几个算几个
        if path.is_file():
            add("deepseek", _dsh_signals(path))
    return out


def load_agent_configs(home: str | Path | None = None) -> dict[str, list[dict[str, Any]]]:
    """读各 Agent 的本地配置文件 → {家族: [配置证据, …]}，按 HOME 缓存一次。

    只读配置文件本身，不读进程环境变量；Key 的内容不保留（只记「有没有」），所以结果里没有秘密。
    """
    root = Path(home) if home is not None else Path.home()
    key = str(root)
    if key not in _CONFIG_CACHE:
        _CONFIG_CACHE[key] = _scan_agent_configs(root)
    return _CONFIG_CACHE[key]


def clear_config_cache() -> None:
    """清掉配置缓存：换了 HOME（测试、批量跑多份语料）之后必须重读。"""
    _CONFIG_CACHE.clear()


def _config_signals(session: Any, model: str) -> list[dict[str, Any]]:
    """这个会话能用的配置证据：家族认得出来就只取那几份，认不出就全取来（结论必须一致才算数）。"""
    table = load_agent_configs()
    family = _family(session)
    sigs = table.get(family, []) if family else [sig for items in table.values() for sig in items]
    return [dict(sig, model=model or sig.get("model", "")) for sig in sigs]


# ---------------------------------------------------------------- 判类


def _host_of(url: str) -> str:
    """base_url → host（认不出返回空串）。"""
    if not url:
        return ""
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _official_host(host: str) -> bool:
    """host 是不是官方直连域名（等于某个官方域名，或是它的子域）。"""
    h = (host or "").lower().rstrip(".")
    return bool(h) and any(h == base or h.endswith("." + base) for base in _OFFICIAL_HOSTS)


def is_remote_session(session: Any) -> bool:
    """远端会话的回环地址属于它自己的设备。"""
    return bool(_attr(session, "is_remote", False)
                or str(_attr(session, "path", "")).startswith("node:")
                or str(_attr(session, "source_path", "")).startswith("node:"))


def model_channel(model: str) -> str:
    """先认明确的中转前缀，避免把上游模型的参数量误判成本机部署。"""
    name = str(model or "").strip()
    if _RELAY_MODEL.match(name):
        return "relay"
    return "local" if _LOCAL_MODEL.search(name) else UNDETERMINED


def _local_endpoint(url: str, host: str, *, remote: bool) -> bool:
    """按引擎名或已知端口判定本地推理，回环地址还可由受管安装标记确认。"""
    text = f"{url} {host}".lower()
    if any(word in text for word in _LOCAL_ENDPOINT_WORDS):
        return True
    try:
        port = urlsplit(url).port
    except ValueError:
        return False
    if port in _LOCAL_INFERENCE_PORTS:
        return True
    if remote:
        return False
    try:
        from ..model import compute_kind
    except ImportError:  # 独立扫描环境没有宿主模型模块
        return False
    return compute_kind.is_local_url(url) and compute_kind._managed_local_marker(url)


def _kind(sig: dict[str, Any], *, remote: bool) -> str:
    """一份配置证据 → 渠道 id；证据只够说「中间隔了个服务」但说不清是什么，返回 UNDETERMINED。"""
    if channel := model_channel(sig.get("model")):
        return channel
    url = str(sig.get("base_url") or "").strip()
    host = _host_of(url)
    if url:
        if not host:  # host 都认不出的 base_url 不作数
            return UNDETERMINED
        if _official_host(host):
            return "official_api" if sig.get("api_key") and not sig.get("subscription") else "official_subscription"
        if private_host(host):
            # 本机 / 内网：可能是本地推理服务，也可能是本机网关（cockpit / grouter 这类转发到官方或中转）。
            # 配置里分不出来 —— 拿不准的宁愿不写。
            return "local" if _local_endpoint(url, host, remote=remote) else UNDETERMINED
        return "relay"  # 公网域名又不是官方 → 中转站
    if sig.get("subscription"):
        return "official_subscription"
    if sig.get("api_key"):
        return "official_api"
    return UNDETERMINED


def classify(session: Any, env: Any = None) -> str:
    """一个会话属于哪类接入渠道：CHANNEL_IDS 之一；配置里看不出来 → 返回 ""（拿不准，不进任何一类）。

    判据只有两样，都不读进程环境变量：
    1. 会话自己的模型名：`ollama/qwen3:8b` / `:14b-q4_k_m` 这类本地部署标记 → local，
       `openrouter/…` / `cpa/…` 这类路由前缀 → relay（这种模型名只可能从中转站出来）。
    2. 各 Agent 的本地配置文件：`~/.claude/settings.json` 的 `env.ANTHROPIC_BASE_URL`、
       `~/.codex/config.toml` 里**当前生效**那个 `model_providers.<model_provider>.base_url`、
       `~/.gemini/settings.json` 的 `security.auth.selectedType`、`~/.dsh/config*` 里的 base_url。
       host 是官方域 → 官方（有 Key 且不是登录态 → official_api，否则 official_subscription）；
       是公网非官方域 → relay；是本机 / 内网 → 只有落在已知本地推理端口、带引擎字样
       或有匹配的本机受管安装标记才判 local，其余拿不准。

    元数据的取值顺序：函数参数 env → 会话自己的元数据 → 本地配置文件。
    远端会话不借用宿主机的配置或受管安装标记。显式传 {} 也不走本地配置文件。
    """
    model = str(_attr(session, "model", "") or "").strip()
    if channel := model_channel(model):
        return channel
    meta = env if env is not None else _attr(session, "env", None)
    remote = is_remote_session(session)
    base_url = _attr(session, "base_url", "")
    if meta is not None or remote or base_url:
        sig = _signals_from_env(_env_map(meta), model, _family(session))
        if not sig["base_url"]:
            sig["base_url"] = base_url
        candidates = [sig]
    else:
        candidates = _config_signals(session, model)
    kinds = {_kind(sig, remote=remote) for sig in candidates}
    if len(kinds) == 1:  # 多份配置结论一致（或只有一份）才算判出来
        return kinds.pop()
    return UNDETERMINED  # 一份都没有 / 互相打架 → 拿不准


# ---------------------------------------------------------------- 汇总与计费


def _tokens(session: Any) -> int:
    """会话的总 token（Usage 或它的 as_dict 形态）；认不出记 0。"""
    usage = _attr(session, "usage", None)
    if isinstance(usage, dict):
        return max(0, int(usage.get("total") or 0))
    return max(0, int(getattr(usage, "total", 0) or 0))


def _price_book() -> Any:
    """定价层加载一次：返回 (PriceBook, cost)；模块还没落地 / 价目表读不了时返回 None 并只记一次 warning。"""
    global _BOOK
    if _BOOK is not _UNSET:
        return _BOOK
    try:
        from .pricing import PriceBook, cost

        _BOOK = (PriceBook.load(), cost)
    except (ImportError, OSError, ValueError) as exc:  # 定价层不在 / 价目表读坏：usd 这列先空着，占比照算
        log.warning("年度报告渠道占比：定价层不可用，channels[].usd 记为 0（%s）", exc)
        _BOOK = None
    return _BOOK


def _usd(session: Any) -> Decimal:
    """一个会话的美元成本：census 给精确 Decimal 时直接保留；独立调用按定价层算并转 Decimal 累计。"""
    pre = _attr(session, "usd", None)
    if isinstance(pre, Decimal):
        return pre
    if isinstance(pre, (int, float)) and not isinstance(pre, bool):
        return Decimal(str(pre))
    book = _price_book()
    if book is None:
        return Decimal(0)
    price_book, cost_fn = book
    try:
        price = price_book.priced(str(_attr(session, "model", "") or ""),
                                  long_context=bool(_attr(session, "long_context", False)),
                                  service_tier=str(_attr(session, "service_tier", "") or ""))
        value = cost_fn(_attr(session, "usage", None), price)
        return value if isinstance(value, Decimal) else Decimal(str(value))
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        log.debug("渠道占比：%r 的价目查不到（%s），usd 记 0", _attr(session, "model", ""), exc)
        return Decimal(0)


def _shares(weights: dict[str, float], total: float) -> dict[str, float]:
    """按总量归一：百万分之一定点分开，四舍五入的余数补给最大的那一类，留下的几类相加稳定为 1。"""
    ids = [cid for cid in CHANNEL_IDS if cid in weights]
    units = {cid: int(round(weights[cid] / total * _SCALE)) for cid in ids}
    rest = _SCALE - sum(units.values())
    if rest:  # 余数最多几个单位：整笔给占比最大的那一类，不会把谁压成负数
        top = max(ids, key=lambda cid: units[cid])
        units[top] += rest
    return {cid: units[cid] / _SCALE for cid in ids}


def summarize(sessions: Any) -> list[dict]:
    """会话列表 → census.channels。判据（CONTRACT v3.3 §1 + §0.2，改口径先改这段）：

    1. **只读各 Agent 的本地配置文件**（`~/.claude/settings.json`、`~/.codex/config.toml`、
       `~/.dsh/config*`、`~/.gemini/settings.json`），**不读进程环境变量**：进程里挂着哪个
       base_url，说的是「这台机器装过什么」，不是「这批会话走了哪条线」。配置里没有 base_url /
       中转域 / 本地模型迹象的会话一律算「拿不准」，downstream 靠 classify() 返回 ""。
    2. **零值隐藏**：share 为 0 的类不出现（不给空条、不给 0 标签）。
    3. **拿不准的宁愿不写**：非零类别少于两类（一类都判不出，或高置信只判出一类）→ 返回 `[]`，
       渲染隐藏整块。只判出一类说明这台的配置只覆盖了一种接入方式，写「100% 官方订阅」是编的。
    4. `share` 在本函数保留的类别之间归一，**之和恒为 1**（单类那档已经被 3 挡掉了，不会出现 1.0 单行）。
    5. 每行只有 `{id, share, usd}`：**零域名、零 Key、零账号**。

    权重：有 token 就按会话 token 加权（渠道占比说的是「用量从哪来」），全是 0 token 才退回按会话条数。
    「拿不准」的会话既不进分子也不进分母。
    """
    tokens = {cid: 0.0 for cid in CHANNEL_IDS}
    counts = {cid: 0.0 for cid in CHANNEL_IDS}
    usd = {cid: Decimal(0) for cid in CHANNEL_IDS}
    for session in sessions or ():
        cid = classify(session)
        if cid not in tokens:  # 拿不准：不给类别，也不参与占比
            continue
        tokens[cid] += float(_tokens(session))
        counts[cid] += 1.0
        usd[cid] += _usd(session)
    kept = [cid for cid in CHANNEL_IDS if counts[cid] > 0]  # 非零项：至少有一个会话落在这类里
    if len(kept) < 2:  # 一类都判不出 / 只判出一类 → 整块隐藏
        return []
    total = sum(tokens[cid] for cid in kept)
    if total > 0:
        shares = _shares({cid: tokens[cid] for cid in kept}, total)
    else:  # 全是 0 token（估不出用量的源）就退回按会话条数
        shares = _shares({cid: counts[cid] for cid in kept}, float(sum(counts[cid] for cid in kept)))
    rows = [{"id": cid, "share": shares[cid], "usd": float(usd[cid].quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))}
            for cid in kept if shares[cid] > 0]
    return rows if len(rows) >= 2 else []
