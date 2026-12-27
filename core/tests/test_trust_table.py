# 信任判定表（M36）：(来源路由 × 联网方式 × 凭据种类 × 路径) → 放行 / 拒绝 / 错误码，逐格和改之前（旧函数）生成的期望值（data/trust_table.json）比对。
# 格子见 trust_table_cases.py；172.21 地址、Tailscale 地址、.local 名字几格在表里，改前改后结论必须一致。
import json
from pathlib import Path

import pytest

import trust_table_cases as T
from pam.identity import trust
from pam.entry.gateway import Gateway

EXPECTED = json.loads((Path(__file__).parent / "data/trust_table.json").read_text(encoding="utf-8"))


class New:
    def http(self, gw, req):
        o = trust.origin_of(req, gw.app)
        return {"route": o.route, "this_machine": o.this_machine(), "public": o.public(), "auto": trust.auto_login_ok(gw.app, o),
                "native": trust.allows(None, "this_machine", origin=o, page_ok=False)}

    async def gate(self, gw, req):
        from aiohttp import web

        async def ok(r):
            return web.Response(text="ok")

        resp = await gw._admit(req, ok)
        return "pass" if resp.status == 200 else f"{resp.status}:{json.loads(resp.text)['error']['code']}"

    async def session(self, gw, ws, hello, frames, peer, via, noise):
        public = via.split("+")[0] in ("edge", "cloudflare", "relay")
        await gw.session(ws, hello, frames, peer, public, via, noise_pub=noise)


async def test_table_cell_by_cell_equal_to_the_old_functions(app, tmp_path):
    gw = Gateway(app, tmp_path)
    got: dict = {}
    await T.drive(New(), gw, app, got)
    assert got.keys() == EXPECTED.keys()
    diff = {}
    for k, v in got.items():
        want = EXPECTED[k]
        if k.startswith("http|") and "|::ffff:127.0.0.1|" in k:
            # 唯一有意的差别：回环判断统一把 IPv4 映射地址还原（旧的手写判断在 Python 3.12 上不认 ::ffff:127.0.0.1），其余字段必须相等
            assert v["native"] == (v["this_machine"] and "Origin" not in k), k
            v, want = {**v, "native": None}, {**want, "native": None}
        if k.startswith("http|") and "|['X-Real-IP']|" in k:
            # 有意收紧：旧的 hook 入口只拒 Origin/Forwarded/X-Forwarded-For/X-Pam-Via/CF-Connecting-IP，漏了本机反代常加的 X-Real-IP；统一后算反代转进来的，不算本机进程
            assert v["native"] in (False, None), k  # 旧的只会更松，不会更严
            v, want = {**v, "native": None}, {**want, "native": None}
        if k.startswith("http|") and "|8.8.8.8|" in k and not want["public"]:
            # 有意收紧（r2 S06-F7）：公网 IP 直连也算公网入口（路线 public），于是不再免口令、「只局域网」对它生效；只会更严
            assert v["public"] is True and v["route"] == "public" and v["auto"] is False and not v["this_machine"], (k, v)
            continue
        if (k.startswith("session|") and k.endswith("|lan") and want.startswith("error:")
                and k.split("|")[2].split("+")[0] in ("edge", "cloudflare", "relay") and not k.endswith("|not_hello|lan")):
            # 有意改动（E-08.1 / F01「准入先于凭据消费」，并入 r2 S06-F8）：「只局域网」先于凭据检查，经公网入口 / 中继的会话一律先回 lan_only，
            # 凭据坏的也不再先报 unauthorized（旧格子里的 unauthorized 正是「先兑换 / 先建出设备、再拒绝」的副作用，claim / 加入码不被用掉）。
            # 这些格子在旧写法里也都是拒绝，没有哪一格从拒绝变成放行；device / internal 凭据本来就建不成会话，那几格照旧相等。
            assert v == "error:lan_only:4403", (k, want, v)
            continue
        # ── 有意收紧（blue-patches/0001）──
        # 这张表的用处是「改完不许比改前更松」，不是「一格都不许变」：
        #   · auto（能不能免登录）：允许 True→False，不允许 False→True；
        #   · gate（准入结论）：允许 pass→403，不允许 403→pass（错误码 / 先后顺序可以变，都是拒绝）。
        # 下面两条就是这两个方向的机器判据；其余字段（route / this_machine / public / native）仍要求逐字相等。
        if k.startswith("http|") and v.get("auto") != want.get("auto"):
            assert want.get("auto") is True and v.get("auto") is False, (k, want, v)
            v, want = {**v, "auto": None}, {**want, "auto": None}
        if k.startswith("gate|") and (v == "pass") != (want == "pass"):
            assert v != "pass", f"{k}: 这一格从拒绝变成了放行（{want} -> {v}）"
            continue
        if k.startswith("gate|") and str(want).startswith("403") and str(v).startswith("403"):
            continue  # 都是拒绝，只是先报哪一条（来源检查现在先于「只局域网」）
        if v != want:
            diff[k] = (want, v)
    assert not diff, f"{len(diff)} 格和旧写法不一致（方向没错但不是预期的那几类），例如 {dict(list(diff.items())[:5])}"


@pytest.mark.parametrize("remote,route", [("172.21.0.5", "lan"), ("100.70.1.2", "tailscale"), ("127.0.0.1", "local"), ("8.8.8.8", "public")])
def test_pinned_cells_172_21_tailscale_and_names(app, remote, route):
    """172.21 属私网（出口策略不在这里，来源判断保持现状）；.local / 单段名可信，evil.example 不可信。"""
    assert trust.origin_of(T.make_req(remote, T.hdrs({}, "127.0.0.1:1"), 8000), app).route == route
    # 单段名（nas）不再默认可信：只有登记进 _known_names（public_url / 入口 / gw_hosts / 本机主机名）的才算入口（blue-patches/0001）
    for host, ok in (("mac.local", True), ("box.tail1234.ts.net", True), ("nas", False), ("172.21.0.5", True), ("100.70.1.2", True), ("evil.example", False)):
        assert trust.host_ok(app, host) is ok, host
    for origin, ok in (("http://172.21.0.5", True), ("http://100.70.1.2", True), ("http://x.local", True), ("http://8.8.8.8", False), ("https://evil.example", False)):
        o = trust.origin_of(T.make_req("127.0.0.1", {"Host": "127.0.0.1:1", "Origin": origin}, 8000), app)
        assert trust.origin_ok(app, o, "/v1/ws") is ok, origin


def test_public_peer_counts_as_public_entry(app):
    """r2 S06-F7：网关直接绑在公网地址上、没配 internet_port，公网 IP 直连进来也算公网入口；「只局域网」时被拒。"""
    app.cfg.internet_url = ""
    o = trust.origin_of(T.make_req("8.8.8.8", T.hdrs({}, "203.0.113.1:18810"), 18810), app)
    assert o.public() and o.route == "public" and o.client == "8.8.8.8"
    app.access.set_mode("lan")
    with pytest.raises(trust.Denied) as e:
        trust.admit(app, o)
    assert e.value.code == "lan_only"
    lan = trust.origin_of(T.make_req("192.168.1.9", T.hdrs({}, "192.168.1.2:18810"), 18810), app)
    trust.admit(app, lan)  # 局域网照常进


def test_mac_device_cap_is_the_old_desktop_rpc_check():
    """desktop.* 的旧判断是 conn.platform == "macos" 且不是公网入口；mac_device 能力逐格给同样的结论。"""
    local = trust.conn_origin("192.168.1.9", False, "lan")
    public = trust.conn_origin("1.2.3.4", True, "edge")
    for platform, origin, want in (("macos", local, True), ("macos", public, False), ("android", local, False),
                                   ("windows", local, False), ("linux", local, False), ("core", local, False)):
        assert trust.allows({"platform": platform}, "mac_device", origin=origin) is want, (platform, origin.via)
    assert trust.allows(None, "mac_device", origin=local) is False
    for platform in ("windows", "linux"):
        assert trust.allows({"platform": platform}, "owner_device") is True
        assert trust.allows({"platform": platform, "node_id": "desktop-node"}, "owner_device") is True
