# 冒烟：用户真实会走的几条路，各一条最短检查。S1 每条入口是同一个 Core、同一版网页；S2 每条入口连上并发一条消息收到回复；
#   S3 默认关的模块在 Core 报关、Web/Mac 网页的兜底表一致、Android 没有另一份默认表；S4 Mac 实际载入的网页就是当前 Core 的那份。
# 用法：e2e/run.sh 起临时 Core 后 E2E_TESTS=test_smoke.py e2e/run.sh；对线上：E2E_URL=http://<Core 局域网地址>:18810 E2E_SSH=<Core 机器> E2E_TESTS=test_smoke.py e2e/run.sh
#   多入口：SMOKE_ENTRIES="lan=http://10.10.11.198:18810 ts=http://100.87.251.9:18810 cf=https://familiar.yoliyoli.uk"（格式与 ops/smoke_entries.py 相同，
#   解析在 ops/entry_spec.py：空白或逗号分隔、「名=地址」或纯地址）。S1/S4 以第一条为基准比对；S2/S3 拿令牌的基准入口：给了 E2E_PASS_FILE 用第一条，
#   没口令就只能用 Core 本机回环（测试端是 internal 登录，Core 只认本机发来的免口令 internal）：入口里的回环地址，或 E2E_SSH 开的隧道（conftest）；
#   都没有时 S2/S3 跳过并说明（0.3.7 发版冒烟曾用空口令在 cf 登录 401 误报）
#   范围：SMOKE_SCOPE=mvp（默认）跑 S1/S2/S4；S3 查的是默认关模块（多为 MVP 后置项），只在 SMOKE_SCOPE=all 时跑
# 需要：conftest.py 的 Client；S2 要真实模型；S4 只在装了 Familiar.app 的 Mac 上跑（读 ~/Library/Caches/dev.yoli.pam.mac/web_loaded.json），否则跳过
from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import aiohttp
import pytest

from conftest import EXTERNAL, PASS_FILE, URL, Client, run, turn

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ops"))
from core_tunnel import is_loopback  # noqa: E402
from entry_spec import parse_entries  # noqa: E402

ENTRIES = parse_entries(os.environ.get("SMOKE_ENTRIES")) or [("core", URL)]
HAS_PASS = bool(PASS_FILE and os.path.isfile(PASS_FILE) and open(PASS_FILE).read().strip())


def _login_entry() -> tuple[str, str]:
    """拿令牌的基准入口。给了口令：第一条（任何入口都能凭口令登录）；没口令：Core 本机回环（入口里的回环地址，或 E2E_SSH 隧道后的 URL）；
    都没有就 skip——局域网 / 公网来的 internal 空口令登录被拒是正确行为，不该当成入口故障报失败。"""
    if HAS_PASS:
        return ENTRIES[0]
    if local := next(((n, u) for n, u in ENTRIES if is_loopback(u)), None):
        return local
    if is_loopback(URL):
        return ("本机", URL)
    pytest.skip(f"入口（{', '.join(n for n, _ in ENTRIES)}）都不是 Core 本机且没给口令：局域网、公网来的 internal 空口令登录会被拒，拿不到令牌。"
                "在 Core 机器上跑，或设 E2E_SSH=<Core 机器> 经 ssh 隧道走它的回环，或传 E2E_PASS_FILE")
T_REPLY = float(os.environ.get("SMOKE_REPLY_TIMEOUT", "120"))
SCOPE = os.environ.get("SMOKE_SCOPE", "mvp")  # 11-06 MVP 收缩：必跑集只留 MVP 路径
MAC_LOADED = Path(os.environ.get("MAC_WEB_LOADED", Path.home() / "Library/Caches/dev.yoli.pam.mac/web_loaded.json"))
INDEX_JS = re.compile(r'/assets/index-[A-Za-z0-9_-]+\.js')


async def _get(http: aiohttp.ClientSession, url: str, timeout: float = 15) -> tuple[int, str]:
    async with http.get(url, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
        return r.status, await r.text()


async def _health_all() -> dict[str, dict | str]:
    async with aiohttp.ClientSession(trust_env=False) as http:
        async def one(url: str) -> dict | str:
            try:
                st, body = await _get(http, url + "/v1/health")
                h = __import__("json").loads(body) if st == 200 else {}
                st2, page = await _get(http, url + "/")
                h["index_js"] = (INDEX_JS.findall(page) or [""])[0] if st2 == 200 else ""
                return h if st == 200 else f"HTTP {st}"
            except Exception as e:  # noqa: BLE001  入口不通就是结论，原样记下
                return f"{type(e).__name__} {e}"[:160]
        res = await asyncio.gather(*(one(u) for _, u in ENTRIES))
    return {n: r for (n, _), r in zip(ENTRIES, res)}


@pytest.fixture(scope="module")
def health():
    return run(_health_all(), 60)


def test_s1_entries_same_core_same_web(health, step):
    """每条入口都应答，且 core_id / web_build / 首页 index-*.js 和第一条一致。拦：公网入口落到另一台旧 Core（F96 双主，Mac 显示旧网页、推荐灵感残留）。"""
    ref_name = ENTRIES[0][0]
    ref = health[ref_name]
    assert isinstance(ref, dict), f"基准入口 {ref_name} 不通：{ref}"
    assert ref.get("web_build") and ref.get("index_js"), f"{ref_name} 没有托管网页：web_build={ref.get('web_build')!r}"
    bad = []
    for name, h in health.items():
        if not isinstance(h, dict):
            bad.append(f"{name} 不通：{h}")
            continue
        step(f"{name} core_id={h.get('core_id')} web_build={h.get('web_build')} {h.get('index_js')}")
        for k in ("core_id", "host_id", "web_build", "index_js"):
            if h.get(k) != ref.get(k):
                bad.append(f"{name} 的 {k}={h.get(k)!r}，基准 {ref_name}={ref.get(k)!r}")
    if not EXTERNAL:  # 临时 Core 托管的就是本分支 web/dist：网页版本要等于刚构建出来的那份
        dist = ROOT / "web/dist/index.html"
        if dist.is_file():
            import hashlib
            want = hashlib.sha256(dist.read_bytes()).hexdigest()[:12]
            if ref.get("web_build") != want:
                bad.append(f"Core 托管的 web_build={ref.get('web_build')} 不是本分支 web/dist 的 {want}")
    assert not bad, "入口不一致：\n" + "\n".join(bad)


def test_s2_each_entry_connects_and_replies(health, step):
    """每条入口：在基准入口登录拿令牌（_login_entry：口令 > Core 本机回环免口令 > skip）→ 每条入口 WS hello_ok → 旁聊发一句 → 收到非空回复。
    拦：Mac/安卓「暂时连不上」、握手或鉴权回归。"""
    login_name, login_url = _login_entry()

    async def go():
        http = aiohttp.ClientSession(trust_env=False)
        node = "smoke-" + os.urandom(3).hex()
        out = {}
        try:
            base = Client(http, node, "macos", login_url)
            await base.login()  # 失败就是真失败（基准入口登录不了），不吞
            step(f"令牌来自 {login_name}")
            for name, url in ENTRIES:
                c = Client(http, node, "macos", url)
                c.token = base.token
                try:
                    hello = await c.connect()
                    r = await turn(c, f"只回复两个字：在的（冒烟 {node}）", T_REPLY, side=True)
                    out[name] = (hello.get("core_id"), r["done"]["payload"]["status"], r["text"].strip()[:40])
                except Exception as e:  # noqa: BLE001
                    out[name] = ("?", "fail", f"{type(e).__name__} {e}"[:200])
                finally:
                    await c.close()
        finally:
            await http.close()
        return out

    out = run(go(), T_REPLY * len(ENTRIES) + 60)
    for name, (core, status, text) in out.items():
        step(f"{name} core={core} status={status} 回复={text!r}")
    bad = [f"{n}: {s} {t}" for n, (_, s, t) in out.items() if s != "done" or not t]
    assert not bad, "有入口连不上或收不到回复：\n" + "\n".join(bad)


def _registry_default_off() -> set[str]:
    reg = tomllib.loads((ROOT / "core/src/pam/modules/REGISTRY.toml").read_text())
    return {m["id"] for m in reg["module"] if m.get("default") is False}


def _web_default_off(js: str) -> set[str] | None:
    """从网页主 chunk 里找 DEFAULT_OFF 那个 Set 字面量：认得出的标志是里面同时有 feed_stream 和 pupu_persona。"""
    for m in re.finditer(r'new Set\(\[([^\]]*)\]\)', js):
        ids = set(re.findall(r'["\'`]([a-z_]+)["\'`]', m.group(1)))  # 压缩后用反引号
        if {"feed_stream", "pupu_persona"} <= ids:
            return ids
    return None


def test_s3_default_off_modules_hidden_everywhere(health, step):
    """默认关的模块：Core 的 hello 报 default=false；Web/Mac 网页（同一份 bundle）表未知时的兜底表 DEFAULT_OFF 要全包含；
    Android 不许有自己的默认表（表未知一律不显示，ui/Modules.kt）。拦：web DEFAULT_OFF 漏了 accounts/desk_hybrid/phone，表没到时先画出来。"""
    if SCOPE != "all":
        pytest.skip("默认关模块多为 MVP 后置项，不进必跑集；SMOKE_SCOPE=all 时跑")
    ref_url = ENTRIES[0][1]
    _, login_url = _login_entry()

    async def go():
        async with aiohttp.ClientSession(trust_env=False) as http:
            c = Client(http, "smoke-mod-" + os.urandom(3).hex(), "macos", login_url)
            await c.login()
            hello = await c.connect()
            await c.close()
            _, page = await _get(http, ref_url + "/")
            for path in dict.fromkeys(re.findall(r'/assets/[A-Za-z0-9_.-]+\.js', page)):  # 逐个 chunk 找，找到就停（vendor 大，经 Tailscale 慢）
                if "vendor" in path:
                    continue
                found = _web_default_off((await _get(http, ref_url + path, 60))[1])
                if found is not None:
                    return hello, found
            return hello, None

    hello, web_off = run(go(), 240)
    mods = hello.get("modules") or {}
    core_off = {k for k, v in mods.items() if v.get("default") is False}
    assert core_off, "hello_ok 里没有模块表"
    if not EXTERNAL:  # 临时 Core 是新数据目录：默认关的就该关着，且与注册表一致
        assert core_off == _registry_default_off(), f"Core 报的默认关 {sorted(core_off)} ≠ 注册表 {sorted(_registry_default_off())}"
        still_on = sorted(k for k in core_off if mods[k].get("enabled"))
        assert not still_on, f"新数据目录里默认关的模块却开着：{still_on}"
    step(f"Core 默认关 {len(core_off)} 个；网页兜底表 {sorted(web_off or [])}")
    assert web_off is not None, "网页 bundle 里找不到 DEFAULT_OFF 表（web/src/lib/modules.ts 改名了？同步改这里）"
    missing = sorted(core_off - web_off)
    assert not missing, f"网页兜底表缺默认关模块 {missing}：表还没到时 Web/Mac 会先把这些入口画出来"
    kt = subprocess.run(["grep", "-rnE", r"(setOf|listOf)\([^)]*\"(feed_stream|pupu_persona|desk_hybrid)\"", str(ROOT / "android/app/src/main/java")],
                        capture_output=True, text=True).stdout
    assert not kt.strip(), f"Android 出现了另一份写死的模块默认表，会和注册表漂移：\n{kt[:600]}"


def test_s4_mac_loads_current_web(health, step):
    """Mac：Familiar.app 实际载入的 index-*.js 必须是基准入口首页那份（web_loaded.json 由 WebView.swift 写）。拦：web_override 指到旧 Core、Mac 显示旧网页。"""
    if not MAC_LOADED.parent.is_dir():
        pytest.skip("这台机器没装过 Familiar.app")
    if not EXTERNAL:
        pytest.skip("临时 Core 不是 Mac App 连的那个，S4 只对线上跑")
    ref = health[ENTRIES[0][0]]
    assert isinstance(ref, dict) and ref.get("index_js"), f"基准入口不通：{ref}"
    assert MAC_LOADED.is_file(), f"没有 {MAC_LOADED}：装的 Familiar.app 早于 e064b7ff，不记录实际载入的网页，无法确认不是旧网页"
    d = __import__("json").loads(MAC_LOADED.read_text())
    got = "/assets/" + d.get("index_js", "").split("/assets/")[-1]
    step(f"Mac 载入 {d.get('index_js')}（入口 {d.get('base')}，覆盖={d.get('override')}，{d.get('at')}）；基准 {ref['index_js']}")
    assert got == ref["index_js"], f"Mac 载入的是 {d.get('index_js')}，当前 Core 提供的是 {ref['index_js']}：Mac 显示的是旧网页"
