# 聊天里带的图交给谁看（T-064）：LLMClient 每换一个候选模型、发出去之前过一遍 prepare。
#   - 这个模型看得了图（或来源没说、也没失败过）：原样送图。
#   - 看不了（tools.toml 标了 / 设置 › 模型「测试」里看图一项没过 / 来源 /models 报只收文字 / 本进程里收图报错过）：
#     先交给顺序里能看图的另一个来源转成文字（同一张图只转一次），没有就去掉图、换成一行说明，让助理如实说看不到。
#   - 某张图在某个模型上发失败过（看不了图、视觉服务坏了、太大）：本会话里不再把这张图带给那个模型（kv vision.skip:<会话>），再发一次就只送文字。
# 看图能力的判断（/models 探测缓存、tools.toml 标注、免费来源）和转述用的提示词都在本文件；phone_vision 反过来取这里的。
# 用法：ModelSources 初始化时建 self.images = Images(app)（SourcePolicy.images）；llm.chat 里 await llm.sources.images.prepare(messages, model)，失败时 llm.sources.images.failed(model, messages, err)。
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from typing import TYPE_CHECKING, Any

from ..base import design
from . import model_config

if TYPE_CHECKING:
    from ..app import App
    from ..conf.config import Provider

log = logging.getLogger("pam.vision_route")
SKIP_KV = "vision.skip:"  # + 会话 id -> {模型别名: [图片指纹]}
SKIP_MAX = 40  # 每个模型最多记这么多张
DESC_MAX = 200  # 转述缓存条数
# 回包里说的是「这个模型不收图」：OpenAI「image_url is only supported by certain models」、DeepSeek「unknown variant `image_url`」、各家 multimodal 字样
UNSUPPORTED = re.compile(r"image|vision|multi.?modal|图片|图像|视觉", re.I)
# 和这张图有关的失败：看不了图、视觉服务坏了、朋友共享收不下（1 MB）
IMAGE_KINDS = frozenset({"image", "vision", "share_too_large"})
NOTES = {
    "cannot": {"zh": "[图片：这张图没有给你看——当前用的模型看不了图。如实告诉用户你看不到这张图，请他用文字说图里是什么，"
                     "或到 设置 › 模型 换一个能看图的来源；不要猜图里有什么]",
               "en": "[Image: this image was not shown to you because the current model can't read images. Tell the user plainly you can't see it, "
                     "ask them to describe it in words or switch to a source that can read images in Settings › Models; don't guess what it shows]"},
    "failed": {"zh": "[图片：这张图之前发给当前模型没成功，这次没有再带上。如实告诉用户你没看到这张图，请他用文字说图里是什么，"
                     "或到 设置 › 模型 换一个能看图的来源；不要猜图里有什么]",
               "en": "[Image: sending this image to the current model failed before, so it was left out this time. Tell the user plainly you didn't see it, "
                     "ask them to describe it in words or switch to a source that can read images in Settings › Models; don't guess what it shows]"},
    "seen": {"zh": "[图片内容（你自己看不了图，这是「{name}」看过之后的转述）]\n{text}",
             "en": "[Image content (you can't read images yourself; this is what \"{name}\" saw in it)]\n{text}"},
}
_LEARNED: dict[str, float] = {}  # 模型别名 -> 收图报「不支持」的时刻：本进程里按看不了图处理
_DESC: dict[str, tuple[str, str]] = {}  # 图片指纹 -> (转述的模型名, 转述)


def fingerprint(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()[:16]


def image_urls(messages: list[dict]) -> list[str]:
    out = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            for p in c:
                if isinstance(p, dict) and p.get("type") == "image_url" and isinstance((p.get("image_url") or {}).get("url"), str):
                    out.append(p["image_url"]["url"])
    return out


def _deny_cloud_images() -> bool:
    return False


def is_image_fault(err: Any) -> bool:
    """这次失败和带的图有关（请求里有图时才问）：视觉服务坏了、共享收不下、413，或 4xx 回包里说的是图。"""
    kind, status = getattr(err, "kind", None), getattr(err, "status", None)
    if kind in IMAGE_KINDS or status == 413:
        return True
    return status in (400, 415, 422) and bool(UNSUPPORTED.search(str(err)))


def unsupported(err: Any) -> bool:
    """回包明说这个模型不收图（不是图太大、不是视觉服务一时坏了）。"""
    return getattr(err, "status", None) in (400, 415, 422) and getattr(err, "kind", None) not in ("vision", "share_too_large") \
        and bool(UNSUPPORTED.search(str(err)))


def _session() -> str | None:
    from ..base.turn_context import CURRENT_SESSION

    return CURRENT_SESSION.get()


class Images:
    def __init__(self, app: "App"):
        self.app, self.db, self.cfg = app, app.db, app.cfg

    # ---------- 能不能看图 ----------
    def tested(self, model: str) -> bool | None:
        """设置 › 模型「测试」里看图一项的当前有效能力：过了 True，答了但没认出图、或回包说不收图 False，没测 / skipped / 其它原因没测成 None。"""
        from ..conf.config import SRC_PREFIX
        from .model_sources import capability_checks_of

        if not model.startswith(SRC_PREFIX):
            return None
        try:
            items = json.loads(self.db.kv_get("models.sources") or "{}").get("items") or []
        except (ValueError, TypeError):
            return None
        it = next((x for x in items if x.get("id") == model[len(SRC_PREFIX):]), None)
        ck = next((c for c in capability_checks_of(it) if c.get("id") == "vision"), None)
        if ck is None:
            return None
        state = ck.get("state") or ("pass" if ck.get("ok") else "fail")
        if state == "pass":
            return True
        if state in ("skipped", "unknown", "na"):
            return None
        return False if ck.get("error_kind") in (None, "unsupported", "image") else None

    def manual(self, model: str) -> bool | None:
        return model_config.vision_manual(self.cfg, model)

    def auto_reason(self, model: str) -> tuple[bool, str] | None:
        """auto 的判断和原因句（给 phone_vision / 数据源页说清楚为什么算看不了图）。"""
        upstream = model_config.upstream_of(self.cfg, model)
        if (o := _override(model, upstream)) is not None:
            return o, "tools.toml 里标注了" if o else "tools.toml 里标了不用"
        if model in _LEARNED:
            return False, "之前收图时模型回包说不支持图片"
        if (t := self.tested(model)) is not None:
            return t, "设置 › 模型 测试里看图通过" if t else "设置 › 模型 测试里看图没通过"
        return None

    def auto(self, model: str) -> bool | None:
        """不发请求就知道的自动判断：tools.toml 标注 > 本进程收图报过不支持 > 「测试」里看图一项；都没有 None（再问来源 /models）。"""
        r = self.auto_reason(model)
        return None if r is None else r[0]

    async def sees_reason(self, model: str) -> tuple[bool | None, str]:
        """与 sees 同口径，另带一句原因：设置手动 > tools.toml / 本进程学到的 / 模型测试 > 来源 /models 自报。"""
        if (m := self.manual(model)) is not None:  # 设置 › 模型「识图」手动定的盖过测试结果、自报和本进程学到的
            return m, "设置里打开了识图" if m else "设置里关掉了识图"
        if (a := self.auto_reason(model)) is not None:
            return a
        try:
            return await reported(self.app, model)
        except Exception:  # noqa: BLE001  探不到按不知道
            return None, "探测来源能否收图失败"

    async def sees(self, model: str) -> bool | None:
        """True 看得了 / False 看不了 / None 不知道（照常送图，失败了再记下）。"""
        return (await self.sees_reason(model))[0]

    # ---------- 发之前 ----------
    def skipped(self, sid: str | None, model: str) -> set[str]:
        if not sid:
            return set()
        try:
            return set((json.loads(self.db.kv_get(SKIP_KV + sid) or "{}")).get(model) or [])
        except (ValueError, TypeError):
            return set()

    async def prepare(self, messages: list[dict], model: str, context: dict | None = None) -> list[dict]:
        """发给 model 之前：看不了图的换成转述或说明，本会话在它上面失败过的图去掉。没有要改的原样返回。"""
        urls = image_urls(messages)
        if not urls:
            return messages
        skip = self.skipped(_session(), model)
        sees = await self.sees(model)
        if sees is not False and not any(fingerprint(u) in skip for u in urls):
            return messages
        lang = self._lang()
        out = []
        for m in messages:
            c = m.get("content")
            if not isinstance(c, list):
                out.append(m)
                continue
            parts = []
            for p in c:
                url = (p.get("image_url") or {}).get("url") if isinstance(p, dict) and p.get("type") == "image_url" else None
                if not isinstance(url, str):
                    parts.append(p)
                    continue
                fp = fingerprint(url)
                if sees is not False and fp not in skip:
                    parts.append(p)
                    continue
                seen = await self.describe(url, model, context)
                if seen:
                    t = NOTES["seen"].get(lang) or NOTES["seen"]["zh"]
                    parts.append({"type": "text", "text": t.format(name=seen[0], text=seen[1])})
                else:
                    t = NOTES["failed" if fp in skip and sees is not False else "cannot"]
                    parts.append({"type": "text", "text": t.get(lang) or t["zh"]})
            out.append({**m, "content": parts})
        return out

    async def describe(self, url: str, model: str, context: dict | None = None) -> tuple[str, str] | None:
        """交给顺序里另一个看得了图的模型转成文字：免费的（平台、本机局域网）先，没有再用别的；同一张图只转一次。
        沿用原请求的完整来源顺序、付费备用身份、no_share、图片外发授权、后台属性与预算：先过滤资格，再问视觉能力或发请求。"""
        from .llm import LLMError

        fp = fingerprint(url)
        if fp in _DESC:
            return _DESC[fp]
        from . import kind_call

        ctx = context or {}
        kcfg = model_config.kind_for(self.app, "phone.vision_look")  # temperature 0.1 / max_tokens 1500 等现状值在 llm_kinds 的登记里（原先借 phone_vision.LOOK_MAX_TOKENS）
        try:
            chain = [kcfg.model] if kcfg.model and kcfg.model != model else [m for m in dict.fromkeys(model_config.chain_of(self.cfg, "subagent")) if m != model]  # model 非空 = 固定用它（仍要它看得了图）
        except Exception:  # noqa: BLE001
            return None
        outer_role = str(ctx.get("role") or "subagent")
        no_share = bool(ctx.get("no_share", False))
        allow_cb = ctx.get("allow_cloud_images")
        if allow_cb is None:
            # 边界显式决定：转述上下文没给图片外发授权时，只允许 OWN/本地来源看这张图（非 OWN 一律拒绝）。
            allow_cb = _deny_cloud_images
        plan_fn = getattr(self.app.llm, "request_plan", None)
        if callable(plan_fn):
            try:
                plan = plan_fn(outer_role, None, bg=ctx.get("bg"), no_share=no_share, has_images=True,
                               allow_cloud_images=allow_cb, fallback=False, models_override=chain)
            except LLMError:
                return None
            eligible = plan.get("by_model") or {}
            chain = [m for m in chain if eligible.get(m)]
            if not chain:
                return None
        chain.sort(key=lambda m: not free_source(self.app, m)[0])
        for m in chain:
            if await self.sees(m) is not True or fp in self.skipped(_session(), m):
                continue
            msgs = [{"role": "system", "content": LOOK_SYSTEM},
                    {"role": "user", "content": [{"type": "text", "text": "这张图里有什么？" if self._lang() != "en" else "What's in this image?"},
                                                 {"type": "image_url", "image_url": {"url": url}}]}]
            try:
                res = await kind_call.chat(self.app.llm, kcfg, msgs, role=outer_role, role_override=outer_role, model=m,
                                           fallback=False, no_share=no_share, allow_cloud_images=allow_cb)
            except LLMError as e:
                log.info("转述图片没成（%s）：%s", m, str(e)[:160])
                continue
            text = (res.text or "").strip()
            if text:
                if len(_DESC) >= DESC_MAX:
                    _DESC.pop(next(iter(_DESC)))
                _DESC[fp] = (model_config.upstream_of(self.cfg, m), text)
                return _DESC[fp]
        return None

    # ---------- 失败之后 ----------
    def failed(self, model: str, messages: list[dict], err: Any) -> None:
        """带图的请求在 model 上失败、且和图有关：这些图本会话不再带给它；回包明说不收图的，本进程里按看不了图处理。"""
        if unsupported(err):
            _LEARNED[model] = time.time()
        sid = _session()
        fps = [fingerprint(u) for u in image_urls(messages)]
        if not sid or not fps:
            return
        try:
            d = json.loads(self.db.kv_get(SKIP_KV + sid) or "{}")
        except (ValueError, TypeError):
            d = {}
        d[model] = list(dict.fromkeys([*(d.get(model) or []), *fps]))[-SKIP_MAX:]
        self.db.kv_set(SKIP_KV + sid, json.dumps(d))

    # ---------- 给端上的 ----------
    async def status(self) -> dict:
        """models.vision：现在聊天先用的那个模型看不看得了图、看不了时有没有别的来源能转述。端上据此在发图前提示（只送文字时）。"""
        self.app.llm.sources.sync()
        try:
            chain = list(dict.fromkeys(model_config.chain_of(self.cfg, "chat")))
        except Exception:  # noqa: BLE001
            chain = []
        if not chain:
            return {"sees": None, "describer": None}
        first = chain[0]
        sees = await self.sees(first)
        describer = None
        if sees is False:
            for m in chain[1:]:
                if await self.sees(m) is True:
                    describer = model_config.upstream_of(self.cfg, m)
                    break
        return {"sees": sees, "describer": describer, "model": model_config.upstream_of(self.cfg, first)}

    def _lang(self) -> str:
        from ..base import locale

        try:
            return locale.effective(self.app)
        except Exception:  # noqa: BLE001
            return "zh"


# ---------- 看图能力的探测（从 phone_vision 搬来：vision_route 在模型层，不向上取）----------
CAP_TTL_S = 600.0  # 某个模型能不能看图：结论留 10 分钟
UNKNOWN_TTL_S = 120.0  # 探不到 / 没报：2 分钟后再探
PROBE_TIMEOUT_S = 4.0
_CAPS: dict[str, tuple[float, bool, str]] = {}  # 模型别名 -> (探测时刻, 能看图, 说明)
LOOK_SYSTEM = ("你替另一个助手看一张图，它自己看不了图。照图里实际有的说：是什么画面、有哪些内容、看得清的文字原样抄出来；"
               "看不清、被挡住的就说看不清，不要猜。它问了具体的问题就先答那个问题。只写看到的，不寒暄。")


def image_input(entry: dict) -> bool | None:
    """/models 里一个模型条目报没报能收图：True / False；没报返回 None。认 architecture.input_modalities（Strata、OpenRouter）、
    input_modalities / modalities、architecture.modality（"text+image->text"）、capabilities（["vision"] 或 {vision: true}）。"""
    arch = entry.get("architecture") if isinstance(entry.get("architecture"), dict) else {}
    mods = entry.get("modalities")
    for v in (arch.get("input_modalities"), entry.get("input_modalities"), mods.get("input") if isinstance(mods, dict) else mods):
        if isinstance(v, list):
            return any(str(m).lower() in ("image", "vision") for m in v)
    if isinstance(arch.get("modality"), str) and "->" in arch["modality"]:
        return "image" in arch["modality"].split("->")[0]
    caps = entry.get("capabilities")
    if isinstance(caps, list):
        return any(str(c).lower() in ("vision", "image", "image_input") for c in caps)
    if isinstance(caps, dict) and any(k in caps for k in ("vision", "image_input")):
        return bool(caps.get("vision") or caps.get("image_input"))
    return None


async def _list_models(app: "App", prov: "Provider") -> list[dict] | None:
    """GET <base_url>/models 的 data；连不上 / 不是 OpenAI 形状返回 None。"""
    if not hasattr(app.llm, "http"):  # 不是真的 LLMClient（测试替身）：不出网
        return None
    headers = {"Authorization": f"Bearer {tok}"} if (tok := prov.read_token()) else {}
    try:
        r = await app.llm.http(prov).get(f"{prov.base_url}/models", headers=headers, timeout=PROBE_TIMEOUT_S)
        if r.status_code >= 400:
            return None
        data = r.json().get("data")
    except Exception as e:  # noqa: BLE001  探不到就当没报
        log.debug("vision probe %s: %r", prov.name, e)
        return None
    return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else None


def _override(model: str, upstream: str) -> bool | None:
    pol = design.policy("tools")
    names = {model, upstream}
    if names & set(pol.get("phone_vision.models_off", []) or []):
        return False
    if names & set(pol.get("phone_vision.models_on", []) or []):
        return True
    return None


async def reported(app: "App", model: str) -> tuple[bool | None, str]:
    """同 capable，但分开「来源报了只收文字」(False) 和「来源没说」(None)：聊天带图时没说的照常送图（pam.vision_route）。"""
    upstream = model_config.upstream_of(app.cfg, model)
    if (m := model_config.vision_manual(app.cfg, model)) is not None:  # 设置 › 模型「识图」手动定的盖过一切自动判断
        return m, "设置里打开了识图" if m else "设置里关掉了识图"
    if (o := _override(model, upstream)) is not None:
        return o, "tools.toml 里标注了" if o else "tools.toml 里标了不用"
    hit = _CAPS.get(model)
    if hit and time.monotonic() - hit[0] < (CAP_TTL_S if hit[1] is not None else UNKNOWN_TTL_S):
        return hit[1], hit[2]
    ok, why = None, "来源没说它能不能看图"
    for prov in app.cfg.providers_for(model):
        models = await _list_models(app, prov)
        if not models:
            continue
        entry = next((m for m in models if m.get("id") in (upstream, model)), None)
        if entry is None and len(models) == 1:
            entry = models[0]
        v = image_input(entry) if entry else None
        if v is not None:
            ok, why = v, "来源报了能收图" if v else "来源报了只收文字"
            break
    _CAPS[model] = (time.monotonic(), ok, why)
    return ok, why


def free_source(app: "App", model: str) -> tuple[bool, str]:
    """免费来源才用来看截图：平台、本机 / 局域网的用户来源可以；用户付费 key、共享算力默认不用（截图一步上千 token）。
    例外：用户在 设置 › 模型 手动打开了这个来源的「识图」= 明确同意，付费 / 公网来源也用（共享算力仍不用）。"""
    conf = app.cfg
    provs = conf.providers_for(model)
    if not provs:
        return False, "没有服务它的来源"
    if all(p.sign for p in provs):
        return False, "共享算力不用来看截图"
    if model_config.vision_manual(conf, model) is True:  # 设置 › 模型「识图」手动打开 = 用户明确同意这个来源看截图（含付费 / 公网来源，截图会发往它）
        return True, ""
    sources = getattr(app.llm, "sources", None)  # 测试替身没有来源策略
    info = sources.source_info(model) if sources is not None else None
    if info is not None:
        return (False, "付费来源") if info.get("paid") else (True, "")
    from .model_sources import is_paid

    if any(p.user for p in provs) and all(is_paid(p.base_url) for p in provs if p.user):
        return False, "付费来源"
    return True, ""
