# 这一步走哪种算力（用户 11-11）：own = 自己的——平台组（config.toml / 部署生成的）、本机 / 局域网 / tailnet 上的模型；
# share = 朋友分享的、官方免费算力（中继签名的来源）；paid = 用户自己填的、按量计费的云端 key（地址不在本机局域网）。
# 后台的活（主动判断、画像整理、目标 loop、定时任务、整理管线 …）按 own → share → paid 排；链里有 share 时不用 paid——
# 朋友额度用完就停、第二天接着，不自动换到要付费的模型。闲时档（记忆整理、常驻目标…）不走朋友的（用户 11-13，llm.idle_now），只有朋友的时先不做。没有朋友分享时，自己的连不上照旧走 D9 的「付费兜底要你同意」
# （llm._hold_paid：每次问 / 他点过「换」才用）；只有付费 key 的用户，后台照旧用它（按 D9 和他自设的预算）。
# 前台（用户自己发起的回合）不走这里，按他在 设置 › 模型 里排的顺序。按计费定额度的（目标 loop）用 step_kind(app, role) == "paid" 判断。
#
# W2-T4 计费分类与可信本地资格是两件事（绝不能用 kind == OWN 或 localhost 当免费）：
#   - provider_kind / kind_of 保留既有计费分类（own / share / paid），供模型门容量与后台排序复用；
#   - is_trusted_local_inference 只认能确认由本机直接执行推理的来源（Familiar 受管 Strata 安装标记 /
#     引擎自报事实 / 识别的本地推理引擎 kind）；localhost 上带 key 的付费代理、未验证的 localhost 代理、
#     未知自定义端点一律 False；
#   - 成本优先级严格为 trusted_local_free > friend_share > external_subscription_agent > paid_key；
#   - unlimited_eligible 只给可信本地免费与明确的朋友 / 官方免费共享，付费 key / 未知付费代理恒 False。
# 用法：kind_of(cfg, model)；provider_kind(provider)（模型门按后端记名额用，pam.model_gate）；background_chain(cfg, models)；step_kind(app, role)
from __future__ import annotations

import ipaddress
import re
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from ..app import App
    from ..conf.config import Config

OWN, SHARE, PAID = "own", "share", "paid"
RANK = {OWN: 0, SHARE: 1, PAID: 2}

# 严格成本分类（W2-T4）：优先级按 COST_RANK 从小到大。
TRUSTED_LOCAL_FREE = "trusted_local_free"
FRIEND_SHARE = "friend_share"
EXTERNAL_SUBSCRIPTION_AGENT = "external_subscription_agent"
PAID_KEY = "paid_key"
COST_RANK = {TRUSTED_LOCAL_FREE: 0, FRIEND_SHARE: 1, EXTERNAL_SUBSCRIPTION_AGENT: 2, PAID_KEY: 3}


def _host(base_url: str) -> str:
    try:
        host = (urlsplit(str(base_url or "")).hostname or "").lower()
    except ValueError:
        return ""
    return "127.0.0.1" if host in ("localhost", "::1", "0.0.0.0") else host


def _is_loopback(host: str) -> bool:
    if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.startswith("127.")


def _is_local_host(host: str) -> bool:
    if not host:
        return False
    if _is_loopback(host) or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return bool(ip.is_private or ip.is_link_local)
    except ValueError:
        # 单段主机名（如 nas / 内网机器名）按局域网处理；公网域名不是本机。
        return "." not in host


def is_local_url(url: str) -> bool:
    """严格回环主机判断：只认 localhost、127.0.0.0/8、::1（不把 0.0.0.0 或局域网当成本机）。"""
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        host = (urlsplit(raw).hostname or "").strip("[]").lower()
    except ValueError:
        return False
    if not host:  # 也接受裸主机写法：localhost / 127.0.0.1 / [::1] / [::1]:8080
        candidate = raw.split("/", 1)[0]
        if candidate.startswith("["):
            end = candidate.find("]")
            host = candidate[1:end].lower() if end > 0 else ""
        elif candidate.count(":") == 1:
            host = candidate.split(":", 1)[0].lower()
        else:
            host = candidate.lower()
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _managed_local_marker(base_url: str) -> bool:
    """Familiar 受管引擎安装标记（familiar-install.json）是否与这个本机端点对得上。"""
    try:
        sp = urlsplit(str(base_url or ""))
        host = (sp.hostname or "").lower()
        port = sp.port or (443 if (sp.scheme or "").lower() == "https" else 80)
    except ValueError:
        return False
    if not _is_loopback(host):
        return False
    try:
        from . import engines

        recs = engines._managed_markers()
    except (ImportError, AttributeError, OSError, ValueError, TypeError, RuntimeError):
        return False
    for rec in recs or []:
        if not isinstance(rec, dict) or not rec.get("valid"):
            continue
        marker = rec.get("marker") if isinstance(rec.get("marker"), dict) else {}
        try:
            mport = int(marker.get("port"))
        except (TypeError, ValueError):
            continue
        if mport == port:
            return True
    return False


def _engine_facts_evidence(prov) -> bool:
    """Provider 上是否有可信的本机推理引擎证据：本机回环地址，或经 /v1/models 之外的特征端点确认过
    （engine_confirmed：/v1/status、/props、/get_server_info、/metrics、/api/ps、/api/v0/models）。
    远端 / 私网代理在 /v1/models 里自报 owned_by=vllm/sglang 不算证据。"""
    base_url = str(getattr(prov, "base_url", "") or "")
    host = _host(base_url)
    loopback = _is_loopback(host)
    confirmed = bool(getattr(prov, "engine_confirmed", False))
    if not (loopback or confirmed):
        return False
    kind = str(getattr(prov, "engine_kind", None) or getattr(prov, "engine", None) or "").strip().lower()
    if kind in {"strata", "llamacpp", "llama.cpp", "ollama", "vllm", "sglang", "lmstudio", "tgi"}:
        return True
    for attr in ("engine_ctx", "engine_gpus", "auto_concurrency"):
        v = getattr(prov, attr, None)
        if v not in (None, "", 0, False):
            return True
    return False


# 转发标记也会直接拼在引擎名后面，如 OllamaTunnel、SSHForward。
_NON_LOCAL_NAME_RE = re.compile(r"tunnel|backup|peer|relay|proxy|forward|remote|隧道|转发|代理|远程|备用", re.I)


def non_local_source_name(name: str | None) -> bool:
    return bool(_NON_LOCAL_NAME_RE.search(str(name or "")))


def direct_local_endpoint(prov: object) -> tuple[str, int | None] | None:
    """跨机隧道也监听回环地址，并能透传引擎信息。平台和用户来源都先排除它们。"""
    if any(non_local_source_name(getattr(prov, attr, None)) for attr in ("name", "id", "source_id")):
        return None
    url = str(getattr(prov, "base_url", "") or "").strip()
    proxy = str(getattr(prov, "proxy", "") or "").strip().lower()
    if (not is_local_url(url) or proxy not in ("", "direct")
            or getattr(prov, "type", "") == "share" or getattr(prov, "sign", None)
            or getattr(prov, "key", None) or getattr(prov, "token_file", None)):
        return None
    try:
        port = urlsplit(url if "://" in url or url.startswith("//") else "//" + url).port
    except ValueError:
        return None
    # deploy_config 的双向隧道和本地转发端口优先于名称、引擎探测和安装记录。
    if port in (18792, 18098, 9009):
        return None
    return url, port


def is_verified_local_platform_provider(prov: object) -> bool:
    endpoint = direct_local_endpoint(prov)
    name = str(getattr(prov, "name", "") or "").strip().lower()
    if endpoint is None:
        return False
    url, port = endpoint
    return (port == 18099 or name.startswith("local-") or name.endswith("-local")
            or _managed_local_marker(url) or _engine_facts_evidence(prov))


def _has_credential(prov) -> bool:
    tf = getattr(prov, "token_file", None)
    if tf is None:
        return False
    try:
        # 配了 token_file 就视为带凭据（哪怕测试里文件还没落盘 / 读不到）：本机带 key 的端点可能是计费代理。
        return True
    except (OSError, ValueError, TypeError, AttributeError):
        return True


def is_trusted_local_inference(prov) -> bool:
    """是否可确认是「本机直接执行推理、且不产生费用」的受信来源（W2-T4 费用防火墙）。
    只认：非签名共享、非公网地址、无凭据（带 key 的 localhost 可能是计费代理）、非出口代理策略，
    且能确认是本地推理引擎（Familiar 受管安装标记 / 引擎自报事实 / 发现的引擎 kind）。
    未验证的 localhost 代理（可能转给云端 API）与未知端点一律 False。"""
    if prov is None:
        return False
    if getattr(prov, "sign", None):
        return False
    base_url = str(getattr(prov, "base_url", "") or "")
    host = _host(base_url)
    if not host or not _is_local_host(host):
        return False
    try:
        from .model_sources import is_paid

        if is_paid(base_url):
            return False
    except (ImportError, ValueError, TypeError, AttributeError):
        return False
    proxy = str(getattr(prov, "proxy", "") or "").strip().lower()
    if proxy not in ("", "direct"):
        return False
    if _has_credential(prov):
        return False
    if _managed_local_marker(base_url) or _engine_facts_evidence(prov):
        return True
    # 平台组（config.toml / 部署生成，非用户自填）指向本机回环地址：是运维配在本机的后端，
    # 不是远端 / 私网代理自报；仍要求无凭据（上面已检查）、非出口代理、非共享签名。
    return bool(_is_loopback(host) and not getattr(prov, "user", False))


def is_unlimited_eligible(prov) -> bool:
    """能否进入「无限累计用量 / 自动扩展」的来源集合：可信本地免费引擎，或明确的朋友 / 官方免费共享。
    付费 key、localhost 上的带 key 代理、未知自定义端点恒为 False。"""
    if prov is None:
        return False
    if is_trusted_local_inference(prov):
        return True
    if getattr(prov, "sign", None):
        return True
    return False


def provider_kind(p) -> str:
    """一条路（provider）是哪类算力（既有计费分类；可信本地资格见 is_trusted_local_inference）。"""
    from .model_sources import is_paid

    if getattr(p, "sign", None):
        return SHARE
    return PAID if getattr(p, "user", False) and is_paid(getattr(p, "base_url", "")) else OWN


def cost_class(p) -> str:
    """一条路的严格成本分类：trusted_local_free > friend_share > external_subscription_agent > paid_key。
    这里刻意不用 kind == OWN 直接判免费：未知的 own（localhost 带 key / 自定义端点）按 paid_key 处理。"""
    if is_trusted_local_inference(p):
        return TRUSTED_LOCAL_FREE
    if getattr(p, "sign", None):
        return FRIEND_SHARE
    if getattr(p, "user", False):
        return PAID_KEY
    # 平台组（config.toml / 部署生成）里无法确认本地免费的后端：外部订阅 / 平台代理，仍不是无限免费。
    return EXTERNAL_SUBSCRIPTION_AGENT


def cost_rank(p) -> int:
    return COST_RANK.get(cost_class(p), 9)


def kind_of(cfg: "Config", model: str) -> str | None:
    """一个模型候选落在哪类算力上；没有 provider 服务它返回 None。一个候选有多条路时，有一条是自己的就算自己的。"""
    kinds = {provider_kind(p) for p in cfg.providers_for(model)}
    if not kinds:
        return None
    return OWN if OWN in kinds else SHARE if SHARE in kinds else PAID


def share_blocked_for_bg(cfg: "Config", model: str) -> bool:
    """这个候选在后台调用里不能用：它的路全是朋友分享的（非官方免费算力），而用户没在 设置 › 模型 给它开「后台也用」（H-02 / D-PRO-22）。没有 provider 的候选不算。"""
    provs = cfg.providers_for(model)
    pref = getattr(cfg, "bg_share_pref", None) or {}
    return bool(provs) and all(getattr(p, "friend", False) and not pref.get(model) for p in provs)


def background_chain(cfg: "Config", models: list[str]) -> list[str]:
    """后台候选按严格成本优先级排：trusted_local_free > friend_share > external_subscription_agent > paid_key
    （同类保持原顺序）；有朋友的就不留付费来源（包括无法确认免费的未知 own / localhost 代理）。没人服务的候选原样放最后。"""
    def _rank(m: str) -> tuple[int, int]:
        provs = cfg.providers_for(m)
        if not provs:
            return (9, 9)
        return (min(cost_rank(p) for p in provs),
                min(RANK.get(provider_kind(p), 9) for p in provs))

    ranks = {m: _rank(m) for m in models}
    shared = any(cost_class(p) == FRIEND_SHARE for m in models for p in cfg.providers_for(m))
    keep = [m for m in models if not (shared and ranks[m][0] >= COST_RANK[PAID_KEY])]
    return sorted(keep, key=lambda m: ranks[m])


def step_kind(app: "App", role: str) -> str | None:
    """后台这一步（role）会先走哪类算力：own / share / paid / None（没有可用来源）。"""
    cfg = app.cfg
    models = cfg.chain_for(role) if cfg.sources else [cfg.model_for(role), *cfg.role_fallback.get(role, []), *cfg.fallback]
    chain = background_chain(cfg, [m for m in models if not share_blocked_for_bg(cfg, m)])
    return kind_of(cfg, chain[0]) if chain else None
