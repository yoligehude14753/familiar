# 第 1 波「只减不增」检查对真实代码树各跑一遍（M15）：daheng 的全量 pytest 靠这些用例拦住违规，
# core.yml 与 ops/verify_build.sh 里的 ops/ci/check_ratchets.sh 只是早失败。
# 失败了先改代码，不要改基线；基线只许变小（各脚本的 --update / --prune）。
# 缺工具（ast-grep）直接失败，不跳过。表与键属主、权限登记本身就是 pytest（test_table_owners.py、test_permission_registry.py）。
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / "ops/ci"


def run_script(name: str, *args: str) -> None:
    p = subprocess.run([sys.executable, str(CI / name), *args], capture_output=True, text=True, timeout=300, cwd=ROOT)
    assert p.returncode == 0, f"{name} 退出码 {p.returncode}\n{p.stdout[-3000:]}\n{p.stderr[-1500:]}"


def test_duplicate_functions():
    run_script("dupname.py")


def test_sensitive_defaults():
    run_script("ratchet_sensitive_default.py")


def test_dead_code_and_transition_marks():
    run_script("check_dead.py")


def test_text_io_declares_encoding():
    """文本模式读写和文本模式子进程必须写 encoding（N19，基线 0）：Windows 默认 GBK，不写会在读写 UTF-8 时崩溃。"""
    run_script("ratchet_misc.py")


def test_client_calls_match_core_contract():
    """端上调用点（方法 / 参数键 / 期望返回键 / 事件名 / 状态词）和 proto 契约表对得上（ast-grep 语法树匹配）。"""
    run_script("contract_scan.py")


def test_swallowed_write_failures():
    """try 里写库 / 写文件、except 接住宽异常又不往上抛的地方，每个文件只许变少（docs/design/errors.md）。"""
    run_script("ratchet_write_swallow.py")


def test_no_stale_status_words():
    """旧状态词（jobs/vocab.py OLD_TO_NEW 的旧词）不再被拿来判断读出来的状态值，基线 0（M44 收尾）。"""
    run_script("ratchet_stale_status.py")


def test_every_route_declares_its_kind():
    run_script("ratchet_route_kind.py")


def test_route_kind_ratchet_catches_missing_and_bad_kind(tmp_path):
    pkg = tmp_path / "core/src/pam"
    pkg.mkdir(parents=True)
    (pkg / "a.py").write_text('Route("a.x", f, owner="T")\nRoute("a.y", f, owner="T", kind="oops")\nRoute("a.z", f, owner="T", kind="read")\n', encoding="utf-8")
    p = subprocess.run([sys.executable, str(CI / "ratchet_route_kind.py"), "--root", str(tmp_path)], capture_output=True, text=True)
    assert p.returncode == 1 and "a.x" in p.stderr and "a.y" in p.stderr and "a.z" not in p.stderr


def test_no_unchecked_signature_swallowing_fakes():
    """测试里 *args/**kw 的替身换真函数必须校验签名（tests/faithful.py），自动覆盖不到的写法基线 0。"""
    run_script("ratchet_fake_sig.py")


def test_fake_sig_ratchet_flags_only_unchecked_forms():
    sys.path.insert(0, str(CI))
    from ratchet_fake_sig import scan_source

    bad = "def f(*a, **k): pass\nobj.m = f\nobj.n = lambda *a: 1\nsetattr(obj, 'x', f)\nwith patch.object(o, 'y', side_effect=f): pass\n"
    assert len(scan_source(bad, "t.py")) == 4
    ok = "def f(*a, **k): pass\nobj.m = faithful(f, real)\nfake_llm.chat = f\nobj.n = lambda x: 1\nmonkeypatch.setattr(obj, 'm', f)\n"
    assert scan_source(ok, "t.py") == []


def test_faithful_hook_rejects_bad_calls(monkeypatch):
    import pytest

    class Target:
        def call(self, required):
            return required

    target = Target()
    seen = []
    monkeypatch.setattr(target, "call", lambda *args, **kwargs: seen.append((args, kwargs)))
    target.call("ok")
    assert seen == [(("ok",), {})]
    with pytest.raises(TypeError):
        target.call()
    with pytest.raises(TypeError):
        target.call("ok", unexpected=True)
    assert seen == [(("ok",), {})]


def test_ci_entry_runs_every_script():
    """早失败入口（check_ratchets.sh）真的在跑上面这些脚本：只认以 run 开头的行，注释掉的不算。"""
    sh = (CI / "check_ratchets.sh").read_text(encoding="utf-8")
    active_run_lines = [line for line in sh.splitlines() if line.lstrip().startswith("run ")]
    for needle in ("dupname.py", "check_dead.py", "ratchet_misc.py", "contract_scan.py", "ratchet_stale_status.py", "ratchet_route_kind.py", "ratchet_fake_sig.py", "check_annual_docs.py", "gen_brand_marks.py"):
        assert any(needle in line for line in active_run_lines), needle
    assert not any("if [ -f" in line and "gen_brand_marks.py" in line for line in sh.splitlines())


def test_m60_legacy_mechanisms_stay_deleted():
    """M60 删掉的旧机制不许回来：影子/待删字样、运行时开关调用、card_confirmed、接口上限 enforce 键。"""
    import re

    src = ROOT / "core/src/pam"
    def hits(pattern: str, *dirs: Path) -> list[str]:
        rx, out = re.compile(pattern), []
        for d in dirs:
            for f in d.rglob("*.py"):
                for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                    if rx.search(line):
                        out.append(f"{f.relative_to(ROOT)}:{i}")
        return out

    assert not hits(r"待删|shadow|影子", src / "jobs", src / "runtime")
    assert not hits(r"\bflags\.(on|enabled)\(", src)
    assert not hits(r"card_confirmed", src)
    gw = (src / "prompts/policies/gateway.toml")
    assert not re.search(r"^\s*enforce\s*=", gw.read_text(encoding="utf-8"), re.M)
