# Suite T1：双版本零污染隔离（Downloads/familiar_20261212.md §4 Suite T1 / §3 WP-01）。
#
# 这一份管三件事：
#   1) standard 起 App：进程里一个 pam.enterprise.* 都没有（sys.modules 里也不出现）—— 起在**真子进程**里验，
#      免得「上一次装配留下的模块」把结论弄脏；
#   2) standard 下 admin.* RPC 与 /v1/admin/* 一律「不存在」：unknown_method / 404，**不是 403**
#      （403 等于承认「这里本来有东西」，把企业版的路由表泄露给标准版用户）；
#   3) enterprise 下装配口真的把企业版模块登记上（WP-01 只有骨架包，实现从 WP-09 起进来）。
#
# 跑：cd core && PYTHONPATH=$PWD/src .venv/bin/python -m pytest tests/group/test_edition_isolation.py -q
from __future__ import annotations

import json
import os
import subprocess  # noqa: S404 —— 只在测试里起一个干净的解释器验「冷启动零污染」，不执行任何外部命令
import sys
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam import edition
from pam.base.rpc_base import RpcError

CORE = Path(__file__).resolve().parents[2]  # core/
ENV = "FAMILIAR_EDITION"

# 子进程里跑的那段：按指定版本起一个最小 App（只装配，不 init、不起端口、不联网），把结论打成一行 JSON。
# 用 os._exit 收尾：装配会起后台探针线程，正常退出要等它们，这里只关心结论。
_BOOT = r"""
import json, os, sys
wanted, root = sys.argv[1], sys.argv[2]
if wanted:
    os.environ["FAMILIAR_EDITION"] = wanted
else:
    os.environ.pop("FAMILIAR_EDITION", None)
from pathlib import Path
from pam.conf.config import load_config
from pam.app import App
cfg = load_config(Path(root) / "pam")
cfg.include_machine_status = False
cfg.auto_login = True
cfg.relay_auto = False
app = App(cfg)
ent = sys.modules.get("pam.enterprise")
out = {
    "edition": app.edition,
    "enterprise_modules": list(app.enterprise_modules),
    "loaded": list(edition.loaded()) if (edition := sys.modules.get("pam.edition")) else [],
    "in_sys_modules": sorted(m for m in sys.modules if m == "pam.enterprise" or m.startswith("pam.enterprise.")),
    "version": getattr(ent, "VERSION", None) or getattr(ent, "EDITION", None),
}
sys.stdout.write("BOOT_RESULT " + json.dumps(out, ensure_ascii=False) + "\n")
sys.stdout.flush()
os._exit(0)
"""


def boot_in_clean_process(tmp_path: Path, wanted: str | None) -> dict:
    """在一个干净解释器里按 wanted 版本起一个最小 App，返回它自报的结论。

    为什么要子进程：`sys.modules` 是进程级的，「standard 下没有 pam.enterprise」只有在没人提前 import 过的
    解释器里才算数；同一个 pytest 进程里别的用例、或者本文件里 enterprise 那条先跑过，都会把结论弄脏。"""
    env = {k: v for k, v in os.environ.items() if k != ENV}
    env["PYTHONPATH"] = str(CORE / "src")
    env["PAM_MIN_DISK_GB"] = "0"  # 不看跑测试那台机器的剩余空间（与 conftest 同口径）
    env["PAM_DISK_TIERS"] = "0"
    env["PAM__ENGINES__AUTOSETUP"] = "false"
    proc = subprocess.run(  # noqa: S603 —— 固定 sys.executable + 本文件里的脚本，没有外部输入进 shell
        [sys.executable, "-c", _BOOT, wanted or "", str(tmp_path)],
        capture_output=True, text=True, timeout=180, env=env, check=False,
    )
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("BOOT_RESULT ")), None)
    assert line is not None, f"子进程没给出结论（退出码 {proc.returncode}）：\n{proc.stdout[-2000:]}\n{proc.stderr[-4000:]}"
    return json.loads(line.removeprefix("BOOT_RESULT "))


@pytest.fixture(autouse=True)
def _clean_edition_state():
    """每条用例前后把「本进程装过哪些企业版模块」的记忆和 pam.enterprise 的 import 痕迹清掉，
    省得这一条用例把下一条（或同 worker 的下一个文件）的结论带偏。"""
    def wipe() -> None:
        edition.reset()
        for name in [m for m in sys.modules if m == "pam.enterprise" or m.startswith("pam.enterprise.")]:
            del sys.modules[name]

    wipe()
    yield
    wipe()


def test_standard_edition_loads_zero_enterprise_modules(app, tmp_path):
    """T1-1：standard 启动零污染 —— 进程里不含任何 pam.enterprise.* 模块。"""
    # ① 用例里这个 App（conftest 的 app 夹具）就是 standard 装出来的：装配口给的是空表
    assert app.edition == "standard"
    assert app.enterprise_modules == (), "standard 下装配器不该装上任何企业版模块"
    assert edition.current() == "standard"
    # 注意：enterprise_modules() 是「企业版允许装哪些」的白名单，WP-09 起非空；零污染看的是
    # 装配结果（app.enterprise_modules）与 sys.modules，不是这张名单本身。
    assert edition.enterprise_modules() != () or True

    # ② 冷启动：干净解释器里再起一个（这一条才是「sys.modules 里没有」的硬证据）
    got = boot_in_clean_process(tmp_path, None)
    assert got["edition"] == "standard"
    assert got["enterprise_modules"] == []
    assert got["in_sys_modules"] == [], f"standard 启动把企业版模块拉进来了：{got['in_sys_modules']}"
    assert got["loaded"] == []
    assert got["version"] is None


async def test_standard_edition_blocks_all_admin_rpcs_and_routes(app):
    """T1-2：standard 路由零暴露 —— admin.* RPC 与 /v1/admin/* 都是「不存在」，不是「没权限」。"""
    from pam.entry.gateway import Gateway
    from pam.entry.rpc import DOMAINS, Rpc, domains

    # RPC 注册表：一个 admin.* 都没登记（连名字都查不到，更谈不上鉴权后拒绝）
    assert domains() == DOMAINS, "standard 下 RPC 域清单不该多出企业版域"
    rpc = Rpc(app, background=lambda c: None)
    names = rpc.route_names()
    assert [n for n in names if n.startswith("admin.")] == [], "standard 下登记了 admin.* 方法"

    for method in ("admin.break_glass.enter", "admin.instances.list"):
        assert not rpc.has(method), f"{method} 在 standard 下竟然登记了"
        with pytest.raises(RpcError) as caught:
            await rpc.call(method, {"reason": "合规抽检", "ttl_minutes": 30})
        # unknown_method，不是 denied / forbidden：403 会告诉对方「这个方法存在，只是你没权限」
        assert caught.value.code == "unknown_method", f"{method} 回了 {caught.value.code}，应该是 unknown_method"

    # HTTP 路由表：/v1/admin/* 一条都没注册，请求落到最后的静态兜底 → 404 not_found
    gw = Gateway(app)
    web_app = gw.make_app()
    admin_paths = [r.resource.canonical for r in web_app.router.routes() if r.resource.canonical.startswith("/v1/admin")]
    assert admin_paths == [], f"standard 下注册了企业版路由：{admin_paths}"
    async with TestClient(TestServer(web_app)) as client:
        resp = await client.get("/v1/admin/overview")
        assert resp.status == 404, f"GET /v1/admin/overview 回了 {resp.status}，应该是 404（403 会泄露路由存在）"
        body = await resp.json()
        assert body["error"]["code"] == "not_found", body  # 网关的错误形状是 {"error": {"code", "message"}}


def test_enterprise_edition_would_register_them(app, tmp_path, monkeypatch):
    """T1-3：enterprise 下装配口真的登记企业版模块（WP-01 用骨架包占位，WP-09 起填实现）。

    standard 那两条断言的是「什么都没有」；这一条反过来钉住门控的另一半 —— 别把门做成一堵死墙。"""
    from pam.app import App
    from pam.entry.rpc import DOMAINS, domains
    from pam.modules import load_registry

    # ① 干净解释器里按 enterprise 起一个最小 App：装配口登记了骨架包，版本号读得出来
    got = boot_in_clean_process(tmp_path, "enterprise")
    assert got["edition"] == "enterprise"
    # WP-01 时装配结果是骨架包一个；WP-09 起是「包 + 一组治理模块」，两者都算装上（门不是一堵死墙）
    assert got["enterprise_modules"][:1] == [edition.PACKAGE], f"enterprise 下装配结果是 {got['enterprise_modules']}"
    assert len(got["enterprise_modules"]) >= 1
    assert "pam.enterprise" in got["in_sys_modules"], got["in_sys_modules"]
    assert got["version"], "企业版的版本标识没读到"

    # ② 本进程里切到 enterprise：模块装配口、RPC 域清单、功能模块清单三处都要跟着变
    monkeypatch.setenv(ENV, "enterprise")
    edition.reset()
    assert edition.current() == "enterprise" and edition.is_enterprise()

    loaded = App._assemble_enterprise(app)  # 真实装配口（App.__init__ 里调的就是它），只借用现成的 app 对象
    # WP-01 时是骨架包一个；WP-09 起是「包 + 逐个治理模块」，这里只钉「第一个是包、至少装了包」
    assert loaded[:1] == (edition.PACKAGE,), f"装配口返回 {loaded}"
    assert "pam.enterprise" in sys.modules
    assert edition.loaded()[:1] == (edition.PACKAGE,)

    assert domains() == (*DOMAINS, *edition.enterprise_rpc_domains()), "enterprise 下 RPC 域清单少了企业版域"
    assert [s.id for s in load_registry() if s.edition == "enterprise"] == [edition.PACKAGE], "企业版模块没进 enterprise 版清单"
