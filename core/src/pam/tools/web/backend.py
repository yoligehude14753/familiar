# web 搜索与抓取。web_search 只有一种策略（竞速）：backends 里的免费后端（默认 grok、bing）同时发；
# 排在最前的给出结果就用，靠后的先回来、相关结果够 min_good 条时最多等前面的到 prefer_wait_s 秒。没有付费兜底。
# 配置了 Exa（familiar.env 的 PAM_EXA_API_KEY，服务卡片里那个「测试并保存」写进去的）时自动加进竞速，见 _backends。
# 关键词后端（bing）的结果按搜索词做相关性过滤（search_providers/relevance.py）。
# 参照 SearXNG：每个引擎单独短超时、出错后封一段时间（ban_time_on_fail 递增、限流封更久），几个引擎都搜到的排前面。
# 每个后端失败 / 超时 / 排队不动后熔断冷却（按 cfg 实例记，见 _health），冷却中跳过；全在冷却时照样试。全部失败才抛 RuntimeError。
# 冷却按模型门的档分开记（T-226）：一档撞上的只冷却这一档和更靠后的——后台撞到 429 不连累用户这一轮；后台档同时几次搜索受 runs.toml runs.background_search 管。
# web_fetch 先直连，连不上（国内服务器打不开的海外站）再走传入的出口代理（[llm] egress_proxy）；本机 / 内网地址只直连。
# 直连的每一跳都钉住（C5-09）：check_public 用 netpolicy.pin_url 把「校验通过的地址」一次性交出来，连接走 runtime.pinned_http，
# 只连那个 IP、Host / TLS SNI 仍是名字——校验完到建连之间不再按名字解析一次（那是 DNS 重绑的窗口）。
# 用法：await web_search(cfg, "query") -> {"query","answer","results":[{title,url,snippet,published,image}],"xposts":[...],"backends":[...],"dropped"?,"note"?}；
#       await web_fetch(url, proxy=cfg.egress_proxy)
# 依赖：httpx。
from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlsplit

import httpx

from ...conf.config import Config, search_key
from .search_providers import (RateLimited, SearchOutput, get_provider_class, image_url, is_registered, list_providers,
                               relevance)
from .search_providers.exa import ExaProvider  # noqa: F401 —— 导入即注册 "exa"（见 exa.py 末尾）

if TYPE_CHECKING:
    from ...runtime.netpolicy import Pin

log = logging.getLogger("pam.web")


def _warn_once(cfg: Config, key: str, msg: str) -> None:
    """同一条配置错误只喊一次（web_search 每轮都会 _make_provider）：别把日志刷满，但也别静默。"""
    warned = cfg.__dict__.setdefault("_search_warned", set())
    if key not in warned:
        warned.add(key)
        log.warning("web_search: %s", msg)


def _file_env(cfg: Config, name: str) -> str:
    """familiar.env 里写了的就给（explicit 直接读文件，不看配置表登记没登记）。
    配置表登记过的变量 familiar_env.get 已经覆盖；exa 这个新变量还没进配置表（data/config_table.json 是收口时统一重生成的产物），
    backend 这一侧先直接读文件接住它。"""
    from ...conf import familiar_env

    try:
        return (familiar_env.explicit(name, cfg.data_dir) or "").strip()
    except OSError:  # 文件读不了当没写（下面还有进程环境变量和 config.toml 那条路）
        return ""


def _make_provider(cfg: Config, backend_name: str, values: dict[str, str] | None = None):
    """按名字实例化后端；用不了返回 (None, 原因)。
    values = 这次刚从服务卡片上填、还没落盘的值（{变量名: 值}，connectors.configure 探活用）：有就用它，没有就按配置读。"""
    vals = values or {}
    if not is_registered(backend_name):
        return None, f"未注册（可用: {', '.join(list_providers())}）"
    provider_cls = get_provider_class(backend_name)
    if provider_cls is None:
        return None, "无法获取提供者类"
    try:
        if backend_name == "grok":
            # ① 原生 HTTP（grok_url + key 都有）→ ② 本机脚本 → ③ 都没有就跳过（不算故障、不进冷却，直接用其余后端）
            key = vals.get("PAM_GROK_API_KEY") or search_key(cfg.search_grok_token_file, "PAM_GROK_API_KEY", data_dir=cfg.data_dir)
            jobs_url = vals.get("PAM_GROK_SEARCH_URL") or cfg.search_grok_url
            if jobs_url and key:
                return provider_cls(jobs_url=jobs_url, api_key=key, proxy=cfg.egress_proxy or None,
                                    timeout_s=cfg.search_grok_timeout_s, queue_timeout_s=cfg.search_grok_queue_timeout_s), ""
            if cfg.search_script is None:
                if jobs_url:  # 地址配了、key 读不到，连脚本兜底也没有：说清是 key 的事，别混进「没配」
                    return None, (f"grok_url 配了（{jobs_url}）但 key 读不到"
                                  f"（familiar.env 的 PAM_GROK_API_KEY、config.toml [search] grok_token_file），"
                                  "本机脚本也没配，已跳过")
                return None, ("没配 grok：grok_url + key（familiar.env 的 PAM_GROK_SEARCH_URL / PAM_GROK_API_KEY、config.toml [search] grok_url / grok_token_file）"
                              "和本机脚本（PAM_SEARCH_SCRIPT 或 [search] script）都没有，已跳过")
            if not Path(cfg.search_script).is_file():
                return None, f"grok 搜索脚本不存在：{cfg.search_script}，已跳过"
            # grok_url 配了但 key 读不到、脚本又在：照样退回脚本（语义不变：能用就不算故障、不进冷却），
            # 但这属于配置写错，不能静默 —— 打一次 log.warning，并把原因写进 provider_status 的说明（pam doctor 要看得见）。
            note = ""
            if jobs_url and not key:
                note = (f"grok_url 配了（{jobs_url}）但 key 读不到"
                        f"（familiar.env 的 PAM_GROK_API_KEY、config.toml [search] grok_token_file），已退回脚本")
                _warn_once(cfg, "grok-key-unreadable", note)
            return provider_cls(script_path=cfg.search_script, python_exe=cfg.search_python, timeout_s=cfg.search_grok_timeout_s,
                                queue_timeout_s=cfg.search_grok_queue_timeout_s), note
        if backend_name == "searxng":
            base = vals.get("PAM_SEARXNG_URL") or cfg.search_searxng_url
            if not base:
                return None, "没配 searxng 地址（familiar.env 的 PAM_SEARXNG_URL 或 config.toml [search] searxng_url），已跳过"
            return provider_cls(base_url=base, timeout_s=cfg.search_http_timeout_s,
                                proxy=cfg.egress_proxy or None), ""
        if backend_name in ("tavily", "brave", "exa"):
            env = f"PAM_{backend_name.upper()}_API_KEY"
            key = vals.get(env) or search_key(getattr(cfg, f"search_{backend_name}_token_file", ""), env,
                                              data_dir=cfg.data_dir) or _file_env(cfg, env)
            if not key:
                return None, (f"没配 {backend_name} key（familiar.env 的 {env} 或 config.toml "
                              f"[search] {backend_name}_token_file），已跳过")
            return provider_cls(api_key=key, timeout_s=cfg.search_http_timeout_s, proxy=cfg.egress_proxy or None), ""
        if backend_name == "bing":
            return provider_cls(timeout_s=cfg.search_bing_timeout_s, proxy=cfg.egress_proxy or None), ""
        return provider_cls(), ""
    except Exception as e:  # noqa: BLE001
        return None, f"实例化失败: {type(e).__name__}: {e}"


def provider_status(cfg: Config, name: str) -> tuple[str, str]:
    """一个搜索后端现在的状态：(一句话说明, 状态类别 ready_http / ready_script / ready / skipped / error)。
    pam doctor 与测试共用这一份判断，免得「配了什么 → 实际走哪条路」两处口径不一致。"""
    p, note = _make_provider(cfg, name)
    if p is None:
        return note or "已跳过", ("error" if (note or "").startswith("实例化失败") else "skipped")
    if getattr(p, "http_mode", False):
        return f"HTTP 就绪（{cfg.search_grok_url}）", "ready_http"
    if name == "grok":
        detail = f"脚本就绪（{cfg.search_script}）"
        return (f"{detail}；{note}" if note else detail), "ready_script"  # 配置写错也照样标就绪：能用就不算故障
    return "就绪", "ready"


# ---------- 熔断：每个后端失败后冷却一段时间 ----------
def _health(cfg: Config) -> dict:
    """{键: {"fails": 连续失败次数, "until": 冷却到的 monotonic 时刻}}；挂在 cfg 实例上（一个 Core 一份，测试各自独立）。
    键是后端名（当面这一档撞上的）或「后端名#档名」（别的档撞上的，见 _key）。"""
    return cfg.__dict__.setdefault("_search_health", {})


def _tier() -> int:
    """这次搜索算哪档：跟着发起它的回合 / 管线在模型门里的档；没设档的按当面（一处失败大家一起避开，同以前）。"""
    from ...model import model_gate

    p = model_gate.priority()
    return model_gate.USER if p is None else p


def _key(name: str, tier: int) -> str:
    from ...model import model_gate

    return name if tier <= model_gate.USER else f"{name}#{model_gate.TIERS[tier]}"


def cooling_left(cfg: Config, name: str, tier: int | None = None) -> float:
    """这一档现在还要避开这个后端多久：这一档和更靠前的档撞上的冷却都算，更靠后的（后台）撞上的不算。"""
    t, hs, now_ = _tier() if tier is None else tier, _health(cfg), time.monotonic()
    return max([0.0] + [h["until"] - now_ for m in range(t + 1) if (h := hs.get(_key(name, m)))])


def _mark_fail(cfg: Config, name: str, rate_limited: bool = False) -> float:
    h = _health(cfg).setdefault(_key(name, _tier()), {"fails": 0, "until": 0.0})
    h["fails"] += 1
    base = max(0.0, float(cfg.search_cooldown_s))
    cool = min(base * 2 ** (h["fails"] - 1), max(base, float(cfg.search_cooldown_max_s)))
    if rate_limited:
        cool = max(cool, float(cfg.search_rate_limit_cooldown_s))
    h["until"] = time.monotonic() + cool
    return cool


def _mark_ok(cfg: Config, name: str) -> None:
    """成功一次：这一档和更靠后的档的冷却都清掉（更靠前的档撞上的不归这一次判断）。"""
    from ...model import model_gate

    for m in range(_tier(), len(model_gate.TIERS)):
        _health(cfg).pop(_key(name, m), None)


def reset_health(cfg: Config, name: str) -> None:
    """清掉一个后端所有档的冷却态：服务卡片刚填好 Key（connectors.configure），不该还因为「上次没 Key 试过」被跳过。"""
    hs = _health(cfg)
    for k in [k for k in hs if k.split("#", 1)[0] == name]:
        hs.pop(k, None)


async def probe(cfg: Config, name: str, values: dict[str, str] | None = None) -> dict:
    """服务卡片的「测试并保存」：拿这次填的值现起一个后端、真搜一次，回 {status, detail}。
    status ∈ connected / not_configured（还缺项，起不出后端）/ reauth_required（Key 被拒：HTTP 401、403）/ unreachable（连不上、超时、限流）。
    探活不记冷却：这次没通过是用户正在改卡片的事，不该把后端封一段时间。"""
    p, note = _make_provider(cfg, name, values)
    if p is None:
        return {"status": "not_configured", "detail": note or "还没填完"}
    try:
        out = await p.search("Familiar 联网搜索自检", 1)
    except RateLimited as e:
        return {"status": "unreachable", "detail": f"限流：{e}"[:300]}
    # 探活要把失败翻成一句话给界面、不往外抛；只接提供者真会抛的那几类（网络 / 超时 / 解析 / 运行期），别的一律上抛
    except (OSError, TimeoutError, RuntimeError, ValueError, KeyError) as e:
        rejected = re.search(r"HTTP (401|403)\b", str(e)) is not None  # request_json 的报错里带着状态码
        return {"status": "reauth_required" if rejected else "unreachable", "detail": f"{type(e).__name__}: {e}"[:300]}
    return {"status": "connected", "detail": f"搜到 {len(out.results)} 条"}


def _backends(cfg: Config) -> list[str]:
    """这次参与竞速的后端顺序：[search] backends；里面没有 exa 而卡片上填了 Key 时，把它插在 bing 前面
    （[search] backends 的默认值不含 exa —— 它是后加的卡，填了就说明要用；没填就零开销跳过）。"""
    names = list(cfg.search_backends)
    if "exa" not in names and _make_provider(cfg, "exa")[0] is not None:
        at = names.index("bing") if "bing" in names else len(names)
        names.insert(at, "exa")
    return names


async def _bg_slot(cfg: Config) -> None:
    """后台档的搜索同时最多 runs.toml runs.background_search 次（0 = 不限）：满了在这里等。用户、交办、定时的不受它管。"""
    from ...jobs import run_center

    st = cfg.__dict__.setdefault("_bg_search", {"n": 0})
    while 0 < int(run_center.limit("runs.background_search", 2)) <= st["n"]:
        await asyncio.sleep(0.2)
    st["n"] += 1


async def _run(cfg: Config, name: str, provider, query: str, n: int, notes: dict) -> SearchOutput | None:
    """调一个后端：成功清熔断、关键词后端做相关性过滤；失败记熔断、原因写进 notes，回 None。被取消（race 里别的后端先够了）不算失败。"""
    t0 = time.monotonic()
    try:
        out = await provider.search(query, n)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        cool = _mark_fail(cfg, name, isinstance(e, RateLimited))
        notes[name] = f"{type(e).__name__}: {e}"
        log.warning("web_search: %s 失败，%s（%.1fs，冷却 %.0fs）", name, notes[name], time.monotonic() - t0, cool)
        return None
    _mark_ok(cfg, name)
    dropped = 0
    if getattr(provider, "keyword", False):
        kept, dropped = relevance.filter_results(out.results, query)
        out = SearchOutput(query=out.query, answer=out.answer, results=kept, xposts=out.xposts)
    out.__dict__["dropped"] = dropped
    out.__dict__["backend"] = name
    log.debug("web_search: %s %d 条%s（%.1fs）", name, len(out.results), f"，滤掉 {dropped} 条和搜索词对不上的" if dropped else "",
             time.monotonic() - t0)
    return out


def _ready(cfg: Config, notes: dict) -> list[tuple[int, str, object]]:
    """按配置顺序可用的后端 [(序号, 名字, provider)]；冷却中的跳过，全在冷却时都留着。"""
    entries, cooling = [], []
    for i, b in enumerate(_backends(cfg)):
        p, note = _make_provider(cfg, b)
        if p is None:
            notes[b] = note
            log.info("web_search: %s %s", b, note)
            continue
        left = cooling_left(cfg, b)
        (cooling if left > 0 else entries).append((i, b, p, left))
    if not entries:
        entries, cooling = cooling, []
    for _, b, _, left in cooling:
        notes[b] = f"冷却中（上次失败，还剩 {left:.0f}s）"
        log.info("web_search: %s 冷却中，还剩 %.0fs，跳过", b, left)
    return [(i, b, p) for i, b, p, _ in entries]


async def _race(cfg: Config, query: str, n: int, entries: list, notes: dict) -> dict[int, SearchOutput]:
    """entries 同时发。排最前、还在跑的那个之前已经有结果就停；靠后的够 min_good 条时最多等到 prefer_wait_s。返回 {序号: 输出}（只含成功的）。"""
    if not entries:
        return {}
    tasks = {asyncio.ensure_future(_run(cfg, b, p, query, n, notes)): i for i, b, p in entries}
    names = {i: b for i, b, _ in entries}
    outs: dict[int, SearchOutput] = {}
    t0 = time.monotonic()
    pending = set(tasks)
    try:
        while pending:
            good = sum(len(o.results) for o in outs.values())
            timeout = None
            if good >= max(1, min(int(cfg.search_min_good), n)):
                timeout = max(0.0, t0 + float(cfg.search_prefer_wait_s) - time.monotonic())
            done, pending = await asyncio.wait(pending, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                log.info("web_search: 已有 %d 条，不再等 %s（%.1fs）", good, "、".join(names[tasks[t]] for t in pending), time.monotonic() - t0)
                break
            for t in done:
                o = t.result()
                if o is not None and o.results:
                    outs[tasks[t]] = o
                elif o is not None:
                    notes[names[tasks[t]]] = f"结果都和搜索词对不上（滤掉 {o.__dict__.get('dropped', 0)} 条）" if o.__dict__.get("dropped") else "没有结果"
            if outs and all(tasks[t] > min(outs) for t in pending):
                break
    finally:
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    return outs


async def web_search(cfg: Config, query: str, max_results: int | None = None) -> dict:
    """竞速搜索（见文件头）。后台档的先排 _bg_slot。"""
    from ...model import model_gate

    if _tier() < model_gate.IDLE:
        return await _search(cfg, query, max_results)
    await _bg_slot(cfg)
    try:
        return await _search(cfg, query, max_results)
    finally:
        cfg.__dict__["_bg_search"]["n"] -= 1


async def _search(cfg: Config, query: str, max_results: int | None) -> dict:
    n = max(1, int(max_results or cfg.search_max_results))
    notes: dict = {}
    t0 = time.monotonic()
    ready = _ready(cfg, notes)
    outs = await _race(cfg, query, n, ready, notes)
    if not outs:
        tried = [b for _, b, _ in ready]
        if any(notes.get(b, "").startswith(("结果都和搜索词对不上", "没有结果")) for b in tried):
            log.info("web_search: 后端都回了，但结果都和搜索词对不上（%.1fs）", time.monotonic() - t0)
            return {"query": query, "answer": "", "results": [], "xposts": [], "backends": tried,
                    "note": "搜到的结果都和搜索词对不上，已经滤掉。换更具体的词（项目名、报错原文）再搜，或直接打开目标站点。"}
        detail = "；".join(f"{b} {notes[b]}" for b in _backends(cfg) if b in notes) or "[search] backends 为空"
        raise RuntimeError(f"web_search 全部后端失败：{detail}")
    order = sorted(outs)
    merged = _rank_merge([outs[i] for i in order], query, n)
    used = [outs[i].__dict__.get("backend", "") for i in order]
    merged["backends"] = used
    dropped = sum(outs[i].__dict__.get("dropped", 0) for i in order)
    if dropped:
        merged["dropped"] = dropped
    keyword_only = all(getattr(get_provider_class(b), "keyword", False) for b in used)
    if keyword_only:  # 主搜索（grok）这次没给结果：关键词兜底基本只按第一个词找，要告诉模型怎么搜才有用
        merged["note"] = ("这次结果来自关键词兜底搜索（主搜索暂时不可用），它基本只按第一个词找：一次只搜一个具体名字或报错原文；"
                          "要某个站点里的讨论，直接打开该站的搜索页或列表页（如 github.com/<owner>/<repo>/issues?q=…），再点进具体条目读。")
    log.info("web_search: 用 %s，%d 条（%.1fs）", "+".join(used), len(merged["results"]), time.monotonic() - t0)
    return merged


def _rank_merge(outputs: list[SearchOutput], query: str, max_results: int) -> dict:
    """合并：每条按 Σ 1/(名次+1) 计分（几个后端都搜到的分高，参照 SearXNG），同分按后端配置顺序；answer 取第一个非空的。
    image（缩略图）跟着透传：只留 https 地址，没拿到就是空串（下游今日动态按非空才用它当配图）。"""
    score: dict[str, float] = {}
    first: dict[str, tuple[int, int, dict]] = {}
    for oi, o in enumerate(outputs):
        for rank, r in enumerate(o.results):
            key = _url_key(r.url)
            score[key] = score.get(key, 0.0) + 1.0 / (rank + 1)
            if key not in first:
                first[key] = (oi, rank, {"title": r.title, "url": r.url, "snippet": r.snippet, "published": r.published,
                                         "image": image_url(r.image)})
            elif not first[key][2]["image"] and image_url(r.image):  # 先是那个后端没给图：后面谁给了补上
                first[key][2]["image"] = image_url(r.image)
    keys = sorted(first, key=lambda k: (-score[k], first[k][0], first[k][1]))
    xposts = [p for o in outputs for p in o.xposts]
    return {"query": query, "answer": next((o.answer for o in outputs if o.answer), ""),
            "results": [first[k][2] for k in keys[:max_results]], "xposts": xposts[:5]}


def _url_key(url: str) -> str:
    """URL 去重用：scheme/host 小写，去掉 #fragment 和末尾 /。"""
    p = urlsplit(url.strip())
    return f"{p.scheme.lower()}://{p.netloc.lower()}{p.path.rstrip('/')}" + (f"?{p.query}" if p.query else "")


def html_to_text(s: str) -> str:
    """HTML 转纯文本：去掉 script/style 标签，<br>/<p> 转换为换行，其余标签去掉，unescape HTML 实体。"""
    s = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</h\d>|</li>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n\n", s).strip()


_A = re.compile(r"(?is)<a\b[^>]*?\bhref=(?:\"([^\"]*)\"|'([^']*)')[^>]*>(.*?)</a>")
MAX_LINKS = 300


def page_links(page: str, base: str) -> list[dict]:
    """页面里的超链接 [{url, text}]（绝对地址、只要 http/https、去掉 #片段、同一地址留第一次、最多 MAX_LINKS 条）：列表页要靠它点进条目。"""
    out, seen = [], set()
    for m in _A.finditer(page):
        href = html.unescape((m.group(1) if m.group(1) is not None else m.group(2)) or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        u = urljoin(base, href).split("#", 1)[0]
        if not re.match(r"(?i)^https?://", u) or u in seen:
            continue
        seen.add(u)
        out.append({"url": u, "text": re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", m.group(3)))).strip()[:200]})
        if len(out) >= MAX_LINKS:
            break
    return out + _github_embedded(page, base, seen)


_GH_LIST = re.compile(r"(?i)^https?://(?:www\.)?github\.com/([^/]+)/([^/]+)/(issues|pulls|discussions)/?(?:\?|$)")
_GH_ITEM = re.compile(r'"number":(\d+),"title":"((?:[^"\\]|\\.)*)"')


def _github_embedded(page: str, base: str, seen: set) -> list[dict]:
    """GitHub 的 issues / pulls / discussions 列表是前端渲染的，HTML 里没有条目链接，条目在内嵌 JSON 里（"number":…,"title":"…"）。"""
    m = _GH_LIST.match(base)
    if not m:
        return []
    import json

    kind = {"issues": "issues", "pulls": "pull", "discussions": "discussions"}[m.group(3).lower()]
    out = []
    for n, raw in _GH_ITEM.findall(page):
        u = f"https://github.com/{m.group(1)}/{m.group(2)}/{kind}/{n}"
        if u in seen:
            continue
        seen.add(u)
        try:
            title = json.loads(f'"{raw}"')
        except ValueError:
            title = raw
        out.append({"url": u, "text": f"#{n} {title}"[:200]})
        if len(out) >= 50:
            break
    return out


class FetchNetError(RuntimeError):
    """直连和出口代理都没连上（传输层失败）；web_fetch 工具按出网失败处理，让模型改用浏览器。"""


class FetchBlocked(ValueError):
    """本机、内网、云元数据地址不抓（T-045）：网页里的注入能让模型去读这些地址，把内网内容读进上下文。"""


_MAX_REDIRECTS = 10
MAX_BODY_BYTES = 10 << 20  # 一次抓取最多读这么多字节：对方给个几 GB 的文件 / 流不能把内存读满


async def check_public(url: str, resolve_fail_ok: bool = False) -> "Pin | None":
    """目标是本机 / 内网 / 云元数据地址就抛 FetchBlocked；判据就一份（runtime.netpolicy，名单与 browser/egress_relay 同步）。
    返回值为**这一跳要钉住的目标**（Pin: 连哪个 IP、Host 头、TLS SNI）：直连必须拿它去建连，别再按名字解析一次（C5-09）。
    地址口径是 ip_not_local（只排本机 / 内网 / 链路本地 / 保留段），不是 is_public：网页抓取无凭据、失败还有出口代理兜底，
    而国内 DNS 对被墙站点常回假公网地址（198.18/15、2001::1），按 is_public 会把本来能经代理连上的站点判死。
    解析不出来：默认拒绝（fail-closed）；只有配置了出口代理（它会在出口机那边重新解析）才放行，此时返回 None（没有可钉的地址）。"""
    from ...runtime.netpolicy import PinRefused, ip_not_local, pin_url

    try:
        return await pin_url(url, on_resolve_fail="allow" if resolve_fail_ok else "deny", addr_ok=ip_not_local)
    except PinRefused as e:
        raise FetchBlocked(f"{e}：网页读取不访问本机、内网和云服务元数据地址") from None


def peer_addr(r: httpx.Response) -> str | None:
    """连上之后实际对端地址（取不到返回 None）：钉住之后它是「连接确实落在校验过的 IP 上」的现场证据。"""
    stream = (getattr(r, "extensions", None) or {}).get("network_stream")
    try:
        addr = stream.get_extra_info("server_addr") if stream is not None else None
        return str(addr[0]).split("%", 1)[0] if addr else None
    except (AttributeError, IndexError, TypeError):
        return None


def peer_blocked(r: httpx.Response) -> str | None:
    """没钉住时（经代理 / 老路径）看实际对端地址：不是公网就返回原因（拿不到对端地址按没问题）。"""
    import ipaddress

    from ...runtime.netpolicy import ip_public

    addr = peer_addr(r)
    try:
        ip = ipaddress.ip_address(addr) if addr else None
    except ValueError:
        return None
    return None if ip is None or ip_public(ip) else f"实际连到了非公网地址 {ip}"


def peer_verdict(r: httpx.Response, pin: "Pin | None") -> str | None:
    """连上之后校验对端：钉住了就必须**正好是那个 IP**（比「是不是公网」更严，顺带证明没走成二次解析）；
    没钉住（经代理、或解析不出来交给代理）时退回 peer_blocked 的公网判断。"""
    addr = peer_addr(r)
    if addr is None:  # 拿不到对端地址：不下结论（同 peer_blocked 的口径）
        return None
    if pin is not None and pin.ip:
        return None if pin.same_as(addr) else f"实际连到了 {addr}，不是校验过的 {pin.ip}"
    return peer_blocked(r)


def _client(timeout: httpx.Timeout, pin: "Pin | None", proxy: str | None) -> httpx.AsyncClient:
    """这一跳的客户端：钉住时用自己的传输层（连 IP、Host/SNI 用名字，不继承环境代理）；否则按老路走 proxy / 直连。"""
    kw: dict = {"timeout": timeout, "follow_redirects": False, "headers": {"User-Agent": "Mozilla/5.0 pam/0.1"}}
    if pin is not None:
        from ...runtime.pinned_http import pinned_transport

        kw["transport"] = pinned_transport(pin)  # 证书仍按 trust_env 认 SSL_CERT_FILE 之类（企业自签根）
        kw["trust_env"] = False  # 但客户端这边不认环境代理：HTTP(S)_PROXY 会把「连这个 IP」变成「连代理」
    elif proxy:
        kw["proxy"] = proxy
    return httpx.AsyncClient(**kw)


async def _get(url: str, timeout: httpx.Timeout, proxy: str | None, fail_ok: bool = False) -> httpx.Response:
    """逐跳跟重定向：每一跳都先 check_public 拿钉住目标再建连（公网页面 302 到内网地址也拦）。
    直连时连接目标是校验过的 IP（pinned_transport），连完再核对对端确实是它、TLS SNI 确实是名字。"""
    for _ in range(_MAX_REDIRECTS):
        pin = await check_public(url, fail_ok)  # 经代理时校验照做，但没有可钉的地址（代理那一侧解析）
        async with _client(timeout, None if proxy else pin, proxy) as c:
            async with c.stream("GET", url) as r:
                if (why := peer_verdict(r, None if proxy else pin)):  # 走代理时对端是代理，只判直连
                    raise FetchBlocked(f"{why}：网页读取不访问本机、内网和云服务元数据地址")
                loc = r.headers.get("location") if r.is_redirect else None
                if not loc:
                    buf = bytearray()
                    async for chunk in r.aiter_bytes():
                        buf += chunk
                        if len(buf) >= MAX_BODY_BYTES:
                            break
                    r._content = bytes(buf[:MAX_BODY_BYTES])  # 同 httpx 自己 read() 的落法：之后 .text / .content 照常用
                    return r
                await r.aread()
            url = urljoin(str(r.url), loc)
            if not re.match(r"^https?://", url):
                return r
    return r


async def web_fetch(url: str, max_chars: int = 8000, timeout_s: float = 20, connect_timeout_s: float = 8, proxy: str | None = None) -> dict:
    """抓取 URL 内容并转为纯文本。

    Args:
        url: HTTP/HTTPS URL
        max_chars: 最大字符数
        timeout_s: 读、写、等连接池的超时秒数（直连、经代理各自计）
        connect_timeout_s: 建立连接的超时秒数。服务器出网连不上的站点（国内部署访问 reddit 等）要尽快失败，
            让模型改用浏览器，不能每次干等
        proxy: 出口代理；给了且不是本机 / 内网地址时，直连传输层失败（连不上、超时、被重置）就经它再抓一次

    Returns:
        {"url", "status", "title", "text", "truncated", "links"}（links 只有 HTML 页才有内容，见 page_links）
    """
    if not re.match(r"^https?://", url):
        raise ValueError("只支持 http/https URL")

    from ...guard.egress import host_of, is_local

    proxy = (proxy or "").strip() or None
    fail_ok = proxy is not None  # 有出口代理才允许「本机解析不出来」放行（出口机会重新解析）
    if proxy and is_local(host_of(url)):
        proxy = None
    # 出站校验不在这里另做一次：_get 每一跳都 check_public 并把校验过的地址钉住（一次解析、一个连接目标，C5-09）
    try:
        r = await _get(url, httpx.Timeout(timeout_s, connect=min(connect_timeout_s, timeout_s)), None, fail_ok)
    except httpx.TransportError as e:
        if not proxy:
            raise
        log.info("web_fetch: 直连 %s 失败（%s: %s），改走出口代理", host_of(url), type(e).__name__, e)
        try:
            r = await _get(url, httpx.Timeout(timeout_s, connect=min(connect_timeout_s, timeout_s)), proxy, fail_ok)
        except httpx.TransportError as e2:
            raise FetchNetError(f"直连 {type(e).__name__}: {e}；经出口代理 {type(e2).__name__}: {e2}") from e2

    ctype = r.headers.get("content-type", "")
    text = html_to_text(r.text) if "html" in ctype else r.text

    # 提取 <title>
    title = ""
    if "html" in ctype:
        m = re.search(r"(?is)<title[^>]*>(.*?)</title>", r.text)
        if m:
            title = html.unescape(m.group(1).strip())

    return {
        "url": str(r.url),
        "status": r.status_code,
        "title": title,
        "text": text[:max_chars],
        "truncated": len(text) > max_chars,
        "links": page_links(r.text, str(r.url)) if "html" in ctype else [],
    }
