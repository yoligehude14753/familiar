"""发布身份门禁的 registry 判定（ops/ci/check_release_identity.py）：403 不是 404。

registry 拒绝查询（E403：限流 / 要 token / 企业代理）时什么都没证明，必须落进 UNVERIFIED，
不能像以前那样和「真 404 = 名字没被占」走同一条路，然后打印一句「registry 上 X 不存在（npm view 404）」——
那是没被证实的结论，而它决定的是「敢不敢发布」。

用假 npm 输出跑真实现（check_npm），再把 main 的打印路径也过一遍：修的是“报出来的话”，不是内部返回值。
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
# 发布身份门禁（ops/ci/check_release_identity.py）不进开源仓：本文件既调它又跑它的 main，缺席即整模块跳过。
if not (REPO / "ops" / "ci" / "check_release_identity.py").is_file():
    pytest.skip("ops/ci 发布身份门禁不在开源仓（私有覆盖层注入）", allow_module_level=True)

_spec = importlib.util.spec_from_file_location("check_release_identity", REPO / "ops" / "ci" / "check_release_identity.py")
cri = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cri)

PKG = "@yoliyoli/familiar"


def fake_npm(monkeypatch, returncode: int, stdout: str = "", stderr: str = "") -> None:
    monkeypatch.setattr(cri.shutil, "which", lambda name: "/usr/bin/npm" if name == "npm" else None)

    def run(*a, **k):
        return subprocess.CompletedProcess(args=[str(x) for x in a], returncode=returncode, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(cri.subprocess, "run", run)


def test_e403_is_unverified_not_a_free_pass(monkeypatch):
    fake_npm(monkeypatch, 1, stderr="npm error code E403\nnpm error 403 Forbidden - GET https://registry.npmjs.org/x")
    bad, _hint, unverified = cri.check_npm(PKG, offline=False, verbose=False)
    assert bad == []
    assert unverified is not None and "E403" in unverified, unverified


def test_real_404_means_the_name_is_free(monkeypatch):
    fake_npm(monkeypatch, 1, stderr="npm error code E404\nnpm error 404 Not Found - GET https://registry.npmjs.org/x")
    bad, _hint, unverified = cri.check_npm(PKG, offline=False, verbose=False)
    assert (bad, unverified) == ([], None)


def test_taken_name_still_fails(monkeypatch):
    fake_npm(monkeypatch, 0, stdout="0.2.0\n")
    bad, _hint, unverified = cri.check_npm(PKG, offline=False, verbose=False)
    assert bad and "已经存在" in bad[0]
    assert unverified is None


def test_offline_says_unverified(monkeypatch):
    bad, hint, unverified = cri.check_npm(PKG, offline=True, verbose=False)
    assert (bad, hint) == ([], [])
    assert unverified == "npm namespace"


def test_main_with_e403_prints_unverified_and_never_claims_404(monkeypatch, capsys):
    """门禁的输出：403 那次不能出现「不存在（npm view 404）」这句话。"""
    monkeypatch.setattr(cri, "check_package_json", lambda name: [])
    monkeypatch.setattr(cri, "check_copy", lambda: ([], [], "测试用摘要"))
    fake_npm(monkeypatch, 1, stderr="npm error code E403\nnpm error 403 Forbidden")
    assert cri.main(["--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True
    assert doc["unverified"] and "E403" in doc["unverified"]

    monkeypatch.setattr(cri, "check_package_json", lambda name: [])
    monkeypatch.setattr(cri, "check_copy", lambda: ([], [], "测试用摘要"))
    fake_npm(monkeypatch, 1, stderr="npm error code E403")
    assert cri.main([]) == 0
    out = capsys.readouterr()
    text = out.out + out.err
    assert "UNVERIFIED" in text
    assert "npm view 404" not in text, "没看到 404 就不许打印 404 的结论"
