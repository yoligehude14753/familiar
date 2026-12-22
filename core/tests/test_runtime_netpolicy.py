# 运行环境管理步 1：is_public() 单一函数 + 影子对照（docs/design/runtime-environment.md §9 步 1、§10 W1～W3）。
# 影子对照只记日志、不改变任何行为：开关关着时各处判断与以前逐个一致，开着时结论也一致，只多一份新旧不一致的计数。
# W2 在用户 11-16 的最新意见下改成「清单守卫」：不清理现有的私网判断写法（decisions-log #34），但新增的判断必须进 netpolicy。
import asyncio
import ipaddress
import re
from pathlib import Path

import pytest


from pam.tasking import bg_guard
from pam.guard import egress
from pam.tasking import lan_guard
from pam.model import model_sources
from pam.browser import egress_relay
from pam.runtime import conf, netpolicy

SRC = Path(__file__).resolve().parents[1] / "src" / "pam"
FORBIDDEN = "172" + ".21"  # 拆开写：本文件自己也在被扫的范围里

PUBLIC = ["8.8.8.8", "1.1.1.1", "93.184.216.34", "2606:4700:4700::1111", "::ffff:8.8.8.8", "example.com", "api.openai.com"]
# 172.16 / 172.31 是私网段的头和尾，用来验整段；不使用被禁的那个网段
NOT_PUBLIC = [
    "127.0.0.1", "127.255.255.254", "::1", "0.0.0.0", "::", "10.0.0.1", "10.255.255.255", "172.16.0.1", "172.31.255.254", "192.168.1.1",
    "100.64.0.1", "100.127.255.254", "169.254.169.254", "169.254.0.1", "224.0.0.1", "239.255.255.250", "ff02::1", "ff05::2",
    "192.0.2.1", "198.51.100.7", "203.0.113.9", "240.0.0.1", "255.255.255.255", "fe80::1", "fc00::1", "fd12:3456::1", "2001:db8::1",
    "::ffff:10.0.0.1", "::ffff:127.0.0.1", "::ffff:169.254.169.254", "[::1]", "localhost", "nas", "router.local", "box.lan", "x.internal",
    "mac.ts.net", "a.home.arpa", "intranet.corp", "", "foo.localhost",
]


@pytest.mark.parametrize("host", PUBLIC)
def test_w1_public(host):
    assert netpolicy.is_public(host) is True


@pytest.mark.parametrize("host", NOT_PUBLIC)
def test_w1_not_public(host):
    assert netpolicy.is_public(host) is False


def test_w1_multicast_is_global_in_stdlib_but_not_public_here():
    """标准库的 is_global 把多播当全局：这是旧代码有的地方漏判的原因（文档 §7.1），新函数必须额外排除。"""
    assert ipaddress.ip_address("224.0.0.1").is_global is True
    assert netpolicy.is_public("224.0.0.1") is False


def test_w1_accepts_ip_objects_and_unmaps():
    assert netpolicy.is_public(ipaddress.ip_address("8.8.8.8")) is True
    assert netpolicy.is_public(ipaddress.ip_address("::ffff:192.168.0.9")) is False


def test_local_suffixes_stay_in_step_with_the_standalone_relay_script():
    assert netpolicy.LOCAL_SUFFIXES == egress_relay.LOCAL_SUFFIXES


def _resolver(*addrs):
    async def r(_name):
        return list(addrs)

    return r


async def test_w3_resolved_addresses_are_judged_again():
    assert (await netpolicy.public_target("a.example.com", resolver=_resolver("93.184.216.34")))[0] is True
    assert (await netpolicy.public_target("a.example.com", resolver=_resolver("93.184.216.34", "2606:4700:4700::1111")))[0] is True
    ok, why = await netpolicy.public_target("rebind.example.com", resolver=_resolver("10.1.2.3"))
    assert ok is False and "10.1.2.3" in why
    # 多个解析结果里有一个不是公网就整个拒绝（防解析结果被换）
    ok, why = await netpolicy.public_target("mixed.example.com", resolver=_resolver("93.184.216.34", "192.168.0.8"))
    assert ok is False and "192.168.0.8" in why
    assert (await netpolicy.public_target("mapped.example.com", resolver=_resolver("::ffff:127.0.0.1")))[0] is False
    assert (await netpolicy.public_target("mc.example.com", resolver=_resolver("224.0.0.1")))[0] is False


async def test_w3_literals_and_local_names_skip_dns():
    async def boom(_n):  # 字面量和本机名不该去解析
        raise AssertionError("不该解析")

    assert (await netpolicy.public_target("8.8.8.8", resolver=boom))[0] is True
    assert (await netpolicy.public_target("10.0.0.1", resolver=boom))[0] is False
    assert (await netpolicy.public_target("printer.local", resolver=boom))[0] is False
    assert (await netpolicy.public_target("nas", resolver=boom))[0] is False


async def test_w3_resolve_failure_follows_the_chosen_mode():
    async def fail(_n):
        raise OSError("no dns")

    # B5 / C5-10：默认改成 fail-closed（解析不出来 / 超时都拒）；旧行为（放行）要点名 on_resolve_fail="allow"
    assert (await netpolicy.public_target("x.example.com", resolver=fail))[0] is False
    assert (await netpolicy.public_target("x.example.com", resolver=fail, on_resolve_fail="allow"))[0] is True
    assert (await netpolicy.public_target("x.example.com", resolver=fail, on_resolve_fail="deny"))[0] is False

    async def slow(_n):
        await asyncio.sleep(5)

    assert (await netpolicy.public_target("x.example.com", resolver=slow, timeout=0.05, on_resolve_fail="deny"))[0] is False


# ---------- 参数文件 ----------
def test_defaults_and_policy_file_is_wired(app):
    from pam.base import design

    conf.reset()
    assert conf.value("reconcile.reap", None) is True and conf.value("lease.reap", None) is False and conf.value("workflow.sandbox", None) is False
    assert conf.value("browser_pool.max_windows", -1) == 0 and conf.value("browser_pool.queue_timeout_s", -1) == 1800

    ids = {u["id"] for u in design.registry()}
    assert "runtime.policy" in ids
    p = app.cfg.data_dir / "design" / "policies"
    p.mkdir(parents=True, exist_ok=True)
    (p / "runtime.toml").write_text('[reconcile]\nreap = false\n[lease]\nreap = true\n')
    import os
    import time

    os.utime(p / "runtime.toml", (time.time() + 5, time.time() + 5))
    conf.reset()
    try:
        assert conf.value("reconcile.reap", True) is False and conf.value("lease.reap", False) is True
    finally:
        (p / "runtime.toml").unlink()
        conf.reset()


IP_LITERALS = [h.strip("[]") for h in PUBLIC + NOT_PUBLIC if re.match(r"^[0-9a-f:.\[\]]+$", h) and h]


def _unmap(ip):
    return getattr(ip, "ipv4_mapped", None) or ip


# M60：5 处出口里 4 处（egress.is_local / model_sources.is_paid / bg_guard._lan / lan_guard.literal_local）的旧判断和对照代码已删，结论只由 netpolicy.is_public 判；
# 沙箱里独立跑的 egress_relay 自带一份名单（不能 import pam），它对 IP 字面量的结论与 netpolicy.is_public 必须逐个一致。
def test_four_exits_answer_exactly_like_is_public():
    for h in IP_LITERALS:
        pub = netpolicy.is_public(h)
        if "." in h:  # 不带点的字面量（IPv6）在 egress.is_local 开头就被当成本机名，走不到 IP 分支
            assert egress.is_local(h) is (not pub), h
        assert lan_guard.literal_local(h) is (not pub), h
        assert bg_guard._lan(h) is (not pub), h
        url = f"http://[{h}]/v1" if ":" in h else f"http://{h}/v1"
        assert model_sources.is_paid(url) is pub, h


def test_names_follow_the_same_rule_in_every_exit():
    for h in ("localhost", "nas", "router.local", "box.lan", "x.internal", "mac.ts.net", "a.home.arpa", "intranet.corp", "foo.localhost"):
        assert netpolicy.is_public(h) is False and egress.is_local(h) is True and bg_guard._lan(h) is True and model_sources.is_paid(f"http://{h}/v1") is False, h
        assert lan_guard.literal_local(h) is True, h
    for h in ("example.com", "api.openai.com"):
        assert netpolicy.is_public(h) is True and egress.is_local(h) is False and model_sources.is_paid(f"https://{h}/v1") is True, h
        assert lan_guard.literal_local(h) is None, h  # 带点的名字要解析才知道


def test_172_21_verdict_is_unchanged():
    """这一段的规则保持现状（用户 11-16）：和 172.16 / 172.31 一样是私网段，删旧判断前后结论相同。"""
    h = FORBIDDEN + ".0.9"
    assert netpolicy.is_public(h) is False and egress.is_local(h) is True and lan_guard.literal_local(h) is True and bg_guard._lan(h) is True
    assert model_sources.is_paid(f"http://{h}/v1") is False


async def test_relay_copy_agrees_with_is_public_on_literals():
    for h in IP_LITERALS:
        assert (await egress_relay.target_allowed(h))[0] is netpolicy.is_public(h), h


async def test_relay_resolved_addresses_keep_their_own_rule(monkeypatch):
    """relay 自己的规则不变：本机解析出内网 / 回环就拒；国内 DNS 给被墙域名回的假地址（2001::1）不在内网名单里，放行（egress_relay 文件头注释）。"""
    async def fake_getaddrinfo(self, host, port, **kw):
        return [(2, 1, 6, "", ("2001::1", 0))] if host == "gfw.example.com" else [(2, 1, 6, "", ("10.9.9.9", 0))]

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(type(loop), "getaddrinfo", fake_getaddrinfo, raising=False)
    assert (await egress_relay.target_allowed("gfw.example.com"))[0] is True
    assert (await egress_relay.target_allowed("rebind.example.com"))[0] is False


# ---------- W2：清单守卫 ----------
# 现有的「判本机 / 内网 / 公网」写法不清理（decisions-log #34）；这里把它们登记成清单，新增文件里再出现同类判断就失败，要求改调 netpolicy.is_public。
# 理由写在每一项后面：目的与出站拦截不同的不并入（文档 §5.2），属于同一类的留给下一阶段统一。
KNOWN_JUDGEMENT_FILES = {
    "identity/auth.py": "不并入：给来源分「局域网 / 公网」信任等级（文档 §5.2 豁免）",
    "model/engines.py": "不并入：局域网里主动找推理引擎，要的就是内网（文档 §5.2 豁免）",
    "identity/trust.py": "不并入：Host 头 / 请求来源的信任判断（M36 从 gateway.py、agent_ingest 收到这里），与出站拦截目的不同",
    "mesh/self_relay.py": "不并入：判自己的通道地址是不是回环",
    "browser/egress_relay.py": "沙箱里独立跑的脚本，import 不到 pam 包，自带一份名单（M60 删了对照代码，一致性由本文件 test_relay_* 用例守）",
    "browser/runtime.py": "PRIVATE_NETS 路由名单，退役属步 9（用户 11-16 暂不做）",
    "runtime/netpolicy.py": "新的唯一判断",
    "enterprise/net_guard.py": "不并入：管理面监听地址的白名单（只许回环 + Tailnet 两段），比 is_public 更窄——netpolicy 只能答「是不是公网」，"
                              "答不了「是不是我允许绑的那两段」（192.168.x 不公网但必须拒），还带 EX_CONFIG 退出码语义",
    "model/providers.py": "不并入：判的是「这条模型 base_url 算不算云端」（is_cloud → 要不要拦、计费口径），口径**刻意比 netpolicy 保守**："
                          "域名判不准一律算云端（.ts.net 这类也当云端，敏感底稿才发不出去，REV-06）；netpolicy 按 LOCAL_SUFFIXES / 裸名把 ts.net、nas 判成本机侧。"
                          "合并要么放宽这里（底稿可能静默外发）、要么收紧 netpolicy（example.com 变本地），两个方向都是行为变更，留给步 9 统一",
    "share_sync/sensitive_gate.py": "不并入：判的是「待同步的项目文字里有没有内网地址串」（同步前把敏感内容隐藏起来），不是出站拦截；"
                                    "判的对象是文档正文里的地址，跟这条连接要发去哪里无关",
}
JUDGEMENT = re.compile(r"\.is_(private|global|loopback|link_local|multicast)\b|ip_network\(|PRIVATE_NETS|ipv4_mapped")


def test_w2_new_files_must_not_grow_their_own_public_private_judgement():
    found = {str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if JUDGEMENT.search(p.read_text(encoding="utf-8"))}
    assert found - set(KNOWN_JUDGEMENT_FILES) == set(), "新文件里出现了自写的公网 / 私网判断：改调 pam.runtime.netpolicy.is_public（清单见本文件顶部）"
    assert set(KNOWN_JUDGEMENT_FILES) - found == set(), "清单里的文件已经没有这类判断了：从 KNOWN_JUDGEMENT_FILES 里删掉"


def test_runtime_package_never_creates_network_objects_or_names_the_forbidden_net():
    """硬性约束（decisions-log #34）：运行环境管理的代码不创建 / 路由 / 使用被禁止的网段，也不创建任何网络对象。"""
    bad = re.compile(r"ip\s+link\s+add|ip\s+addr\s+add|ip\s+route\s+add|brctl|iptables\s+-[AIDFXNP]|nft\s+(add|insert)|docker\s+network|sysctl\s+-w\s+net")
    files = list((SRC / "runtime").rglob("*.py"))
    assert files
    for p in files:
        text = p.read_text(encoding="utf-8")
        assert not bad.search(text), p.name
        assert FORBIDDEN not in text, p.name
    test_files = list(Path(__file__).parent.glob("*runtime*.py"))
    assert test_files
    for p in test_files:
        assert FORBIDDEN not in p.read_text(encoding="utf-8"), p.name
