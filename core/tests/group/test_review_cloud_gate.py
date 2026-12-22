"""Suite T4（WP-05 部分）：模型三级解析、allowCloudReview 硬门禁、Provider 注册零 import 副作用。

测什么（对应规格 §4 Suite T4 第 2/3/4 条）：

1. ``test_model_resolution_precedence_no_hardcoded_cloud``：4 种组合（仅全局 / 全局+项目 / 三层都有 / 全空）
   → 严格按 ``Request > Project > Global`` 命中；全空抛 ``review_model_unconfigured``；``inherit`` 落到主会话模型
   并标 ``inherited``；review 包源码里没有任何具体云端模型 id 字面量。
2. ``test_allow_cloud_review_hard_gate``：目标模型 ``is_cloud=True`` + 项目 ``allow_cloud_review=False`` →
   ``reviews.start`` 回 ``cloud_review_disabled``（CODES 里是 403），Mock 云端 Provider 调用次数**严格 0**；
   打开后放行，调用次数严格 1。
3. ``test_provider_registration_zero_import_side_effects``：干净子进程里 ``import pam.review`` /
   ``import pam.model.providers`` → 全局注册数 0，且没有 socket 连接、没有往数据目录写文件。

跑：cd core && PYTHONPATH=src ../.venv/bin/python -m pytest tests/group/test_review_cloud_gate.py -q
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from conftest import bg_tasks

from pam.base.rpc_base import RpcError
from pam.conf import enterprise_policy
from pam.entry.rpc import Rpc
from pam.group_core.errors import CODES
from pam.iteration import ledger
from pam.model import registry as provider_registry
from pam.model.providers import ProviderSpec
from pam.project import service as project_service
from pam.review import cloud_gate, job_store
from pam.review.model_resolver import resolve
from pam.review.rpc import PROJECT_SETTINGS_KV
from pam.team import store as team_store

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "core" / "src"
CLOUD_MODEL_LITERALS = ("gpt-3", "gpt-4", "gpt-5", "claude-", "deepseek-", "qwen-", "kimi-", "gemini-", "grok-")


# ---------------------------------------------------------------- 夹具（自足，不 import 别的用例文件）


class _Conn:
    """网关那条连接的替身：who 就是登录令牌里的 claims（单用户核退回 owner）。"""

    def __init__(self, **who):
        self.who = who or None
        self.public = False


def _rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def _on(app, *mids: str) -> None:
    for mid in mids:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)


def _project(app, where: Path) -> tuple[Path, str]:
    where.mkdir(parents=True, exist_ok=True)
    pid = project_service.create_project(app.db, where, name="某项目", kind="finance",
                                        owner_member="mem_owner", team_id="tm_local")
    return where, pid


def _ledger_row(root: Path, pid: str, it_id: str = "it_0001") -> dict:
    row = {"op": "add", "it_id": it_id, "project_id": pid, "version": "v1", "parent": None,
           "at": "2026-12-11T10:00:00+08:00", "by": "mem_owner", "session_id": "sess_a",
           "checkpoint": {}, "changes": [], "summary": "第一版：把底稿整理成交付物", "flags": [],
           "visibility": "team"}
    ledger.append_events_sync(project_service.ledger_path(str(root)), [row])
    return row


async def _start_and_wait(r: Rpc, root: Path, **params: object) -> dict:
    """发起检视并等后台任务落终态（``reviews.start`` 只把任务交出去，不阻塞等模型）。"""
    out = await r.call("reviews.start", params)
    await asyncio.gather(*bg_tasks(f"review.job:{out['review_id']}:"), return_exceptions=True)
    return out


def _no_enterprise_policy(monkeypatch, tmp_path: Path) -> None:
    """门禁测试里企业策略必须是不存在（标准版）：否则跑测试那台机器上的 /etc/familiar 会左右结果。

    读取入口只有一个（pam.conf.enterprise_policy），所以这里改它的默认路径 + 清掉两个环境变量名
    （FAMILIAR_ENTERPRISE_POLICY 是准名，PAM_ENTERPRISE_POLICY 是别名），不去改 cloud_gate 上的常量。"""
    monkeypatch.setattr(enterprise_policy, "DEFAULT_PATH", tmp_path / "no_enterprise_policy.toml")
    for name in (enterprise_policy.ENV, enterprise_policy.ENV_ALIAS):
        monkeypatch.delenv(name, raising=False)


# ---------------------------------------------------------------- 2 三级优先级解析


@pytest.mark.parametrize(("request_model", "project_settings", "global_settings", "want_id", "want_origin"), (
    (None, {}, {"default_review_model_id": "g-model"}, "g-model", "global"),
    (None, {"review_model_id": "p-model"}, {"default_review_model_id": "g-model"}, "p-model", "project"),
    ("r-model", {"review_model_id": "p-model"}, {"default_review_model_id": "g-model"}, "r-model", "request"),
    ("", {"review_model_id": ""}, {"default_review_model_id": ""}, None, None),  # 全空：抛错，不静默回退
))
def test_model_resolution_precedence_no_hardcoded_cloud(request_model, project_settings, global_settings,
                                                        want_id, want_origin):
    """Request > Project > Global；全空 = review_model_unconfigured；inherit 落到主会话模型且仍受门禁约束。"""
    if want_id is None:
        with pytest.raises(RpcError) as e:
            resolve(request_model, project_settings, global_settings, main_model="main-session-model")
        assert e.value.code == "review_model_unconfigured", e.value.code
        # 全空时不许回退到任何「默认云端模型」：错误里也不带模型 id
        assert "gpt" not in str(e.value).lower() and "claude" not in str(e.value).lower()
    else:
        got = resolve(request_model, project_settings, global_settings, main_model="main-session-model")
        assert (got.model_id, got.origin) == (want_id, want_origin), (got.model_id, got.origin)

    # inherit：显式继承主会话模型（不是「没配」），继承来的云端模型同样要过门禁（见硬门禁用例）
    inherited = resolve("inherit", {"review_model_id": "p-model"}, {"default_review_model_id": "g-model"},
                        main_model="main-session-model")
    assert (inherited.model_id, inherited.inherited, inherited.origin) == ("main-session-model", True, "request")
    with pytest.raises(RpcError) as e:
        resolve("inherit", {}, {}, main_model="")  # 主会话也没模型：算没配，不猜
    assert e.value.code == "review_model_unconfigured"

    # 全空时连包内默认表也补不出模型：默认表只给 allow_cloud_review=false，没有模型 id
    from pam.review.model_resolver import policy_defaults

    defaults = policy_defaults()
    assert defaults.get("allow_cloud_review") is False
    assert not str(defaults.get("default_review_model_id") or "").strip()
    with pytest.raises(RpcError):
        resolve(None, {}, {}, main_model="main-session-model", defaults=defaults)

    # 没有硬编码云端模型：review 包源码里不许出现具体模型 id 字面量
    blob = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in sorted((SOURCE / "pam" / "review").glob("*.py")))
    hit = [bad for bad in CLOUD_MODEL_LITERALS if bad in blob]
    assert not hit, f"review 包里出现硬编码模型 id 字面量：{hit}"


# ---------------------------------------------------------------- 3 allowCloudReview 硬门禁


async def test_allow_cloud_review_hard_gate(app, tmp_path, monkeypatch):
    """目标模型 is_cloud=True + 关闸 → 403 cloud_review_disabled，且 Provider 调用 0 次；开闸 → 1 次。"""
    _no_enterprise_policy(monkeypatch, tmp_path)
    _on(app, "team", "project", "review")
    root, pid = _project(app, tmp_path / "项目门禁")
    _ledger_row(root, pid)

    calls: list[dict] = []

    async def fake_cloud_review(payload: dict) -> dict:
        calls.append(payload)
        return {"findings": [], "tokens": 0}

    registry = provider_registry.ProviderRegistry("test:wp05")
    registry.register(ProviderSpec(id="mock_cloud", label="Mock 云端", is_cloud=True,
                                   models=("mock-cloud-v1",), runner=fake_cloud_review))
    app.review_providers = registry  # 显式装配（等价于启动时 bootstrap 出来的那份，只是换成 Mock）

    def _set(allow: bool) -> None:
        app.db.kv_set(f"{PROJECT_SETTINGS_KV}{pid}",
                      json.dumps({"review_model_id": "mock-cloud-v1", "allow_cloud_review": allow},
                                 ensure_ascii=False, sort_keys=True))

    r = _rpc(app)

    _set(False)  # 关闸：云端模型 + 项目没开
    with pytest.raises(RpcError) as e:
        await r.call("reviews.start", {"project_id": pid})
    assert e.value.code == "cloud_review_disabled", e.value.code
    assert CODES["cloud_review_disabled"][0] == 403, "cloud_review_disabled 在契约错误码表里必须是 403"
    assert calls == [], f"关闸时云端 Provider 被调用了 {len(calls)} 次（必须 0 次）"

    _set(True)  # 开闸：放行，严格 1 次
    out = await _start_and_wait(r, root, project_id=pid)
    assert len(calls) == 1, f"开闸后云端 Provider 调用 {len(calls)} 次（必须 1 次）"
    assert calls[0]["model"] == "mock-cloud-v1" and calls[0]["project_id"] == pid
    review = job_store.read_review(root, str(out["review_id"]))
    assert review["model"]["is_cloud"] is True and review["model"]["id"] == "mock-cloud-v1"

    # 请求层可以点名一个本机模型绕开云端：Mock 只服务 mock-cloud-v1，点到别的模型就没有出口
    _set(False)
    local = await _start_and_wait(r, root, project_id=pid, model_id="local-model")
    assert job_store.read_review(root, str(local["review_id"]))["model"]["is_cloud"] is False
    assert len(calls) == 1

    # 全局开、项目显式关 = 项目赢（更严的那一侧）
    app.db.kv_set("group.review_settings", json.dumps({"allow_cloud_review": True}, ensure_ascii=False))
    with pytest.raises(RpcError) as e2:
        await r.call("reviews.start", {"project_id": pid})
    assert e2.value.code == "cloud_review_disabled" and len(calls) == 1

    # 企业策略一票否决：项目开、全局开也发不出去
    _set(True)
    monkeypatch.setenv(cloud_gate.ENTERPRISE_POLICY_ENV, str(_policy_file(tmp_path, "force_disable_cloud_review = true")))
    app._review_enterprise_policy = cloud_gate.load_enterprise_policy()
    with pytest.raises(RpcError) as e3:
        await r.call("reviews.start", {"project_id": pid})
    assert e3.value.code == "cloud_review_disabled" and len(calls) == 1


def _policy_file(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "enterprise_policy.toml"
    path.write_text(body + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------- 4 Provider 注册零 import 副作用


def test_provider_registration_zero_import_side_effects(tmp_path):
    """干净子进程 import 后：全局注册数 0、没有 socket 连接、没有往数据目录写文件。"""
    script = textwrap.dedent(
        """
        import sys

        net = []
        def _hook(event, args):
            if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname"):
                net.append(event)
        sys.addaudithook(_hook)

        import pam.review                      # noqa: F401
        import pam.model.providers            # noqa: F401
        from pam.model import registry

        print("count=%d" % registry.count())
        print("ids=%s" % ",".join(registry.global_registry().ids()))
        print("net=%d" % len(net))
        """
    )
    home = tmp_path / "home"
    data = tmp_path / "data"
    home.mkdir()
    env = {**os.environ, "PYTHONPATH": str(SOURCE), "HOME": str(home), "USERPROFILE": str(home),
           "PAM_DATA_DIR": str(data), "PAM__ENGINES__AUTOSETUP": "false"}
    for key in (enterprise_policy.ENV, enterprise_policy.ENV_ALIAS):
        env.pop(key, None)
    p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=180)
    assert p.returncode == 0, p.stderr
    out = dict(line.split("=", 1) for line in p.stdout.strip().splitlines() if "=" in line)
    assert out.get("count") == "0", f"没显式 bootstrap 前全局注册数必须 0，现在是 {out.get('count')}"
    assert out.get("ids") == "", f"没显式 bootstrap 前不许有登记：{out.get('ids')}"
    assert out.get("net") == "0", "import 期间不许有任何网络连接"
    leftovers = sorted(str(x.relative_to(tmp_path)) for x in tmp_path.rglob("*") if x.is_file())
    assert not leftovers, f"import 期间往数据目录写了文件：{leftovers}"


__all__: list[str] = []
