"""macos/scripts 测试脚本的源文件清单、临时目录、swiftc 参数各只有一个来源（scripts/lib）。

根因：每个脚本手写 swiftc 源文件列表、手抄 Store 的替身。Store 新依赖 SoloCore、
FirstRunView 新用 L() 时，只有被顺手改到的脚本更新，其余编不过（test_entry_kind / test_first_run_view 在基线上就红）。
这里的棘轮把这两类写法堵死（临时目录、vfsoverlay 归 claude/fix-mac-scripts-env，不在此处）。
"""
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "macos" / "scripts"
DEPS = SCRIPTS / "lib" / "swift_deps.py"
GLOB_OR_OWN = {"test_typecheck_app.sh", "test_own_machine.sh", "test_desktop_deploy.sh"}  # 全量 glob / 自带整模块 / 只编一个文件


def _statements(text: str):
    out, cur = [], ""
    for line in text.splitlines():
        cur += line + "\n"
        if not line.rstrip().endswith("\\"):
            out.append(cur)
            cur = ""
    return out


def _swiftc_scripts():
    for p in sorted(SCRIPTS.glob("test_*.sh")):
        if "swiftc" in p.read_text(encoding="utf-8") and p.name not in GLOB_OR_OWN:
            yield p


def test_swiftc_sources_come_from_swift_deps_not_hand_lists():
    bad = []
    for p in _swiftc_scripts():
        for st in _statements(p.read_text(encoding="utf-8")):
            if re.match(r"\s*swiftc\b", st) and re.search(r"(Sources/PamMac|\$S)/\w+\.swift", st) and "swift_deps.py" not in st:
                bad.append(p.name)
    assert not bad, f"swiftc 手写 Sources/PamMac 文件列表（改成 $(python3 -I scripts/lib/swift_deps.py … 根文件)）：{bad}"


def test_store_stub_is_shared():
    for n in ("test_entry_kind.sh", "test_custom_entry.sh"):
        t = (SCRIPTS / n).read_text(encoding="utf-8")
        assert "lib/stubs/StoreDeps.swift" in t and not re.search(r"^enum (NodeCommands|LocalCore|SoloCore)\b", t, re.M), n


def _run(src: Path, *args: str) -> list:
    r = subprocess.run([sys.executable, "-I", str(DEPS), *args], env={**os.environ, "PAM_SWIFT_SRC": str(src)}, capture_output=True, text=True, check=True)
    return [Path(x).name for x in r.stdout.split()]


def test_new_swift_file_is_picked_up_without_editing_scripts(tmp_path):
    (tmp_path / "Root.swift").write_text("struct Root { var m = Mid() }\n")
    (tmp_path / "Mid.swift").write_text("struct Mid { var l = L(\"x\") }\n")
    (tmp_path / "L.swift").write_text("func L(_ s: String) -> String { s }\n")
    assert sorted(_run(tmp_path, str(tmp_path / "Root.swift"))) == ["L.swift", "Mid.swift", "Root.swift"]
    (tmp_path / "SoloCore.swift").write_text("enum SoloCore { static var dataURL: URL { URL(fileURLWithPath: \"/\") } }\n")
    (tmp_path / "Mid.swift").write_text("struct Mid { var l = L(\"x\"); var d = SoloCore.dataURL }\n")
    assert "SoloCore.swift" in _run(tmp_path, str(tmp_path / "Root.swift"))


def test_stub_symbols_are_not_pulled_from_sources(tmp_path):
    (tmp_path / "Root.swift").write_text("struct Root { var s = Store() }\n")
    (tmp_path / "Store.swift").write_text("struct Store { var n = NodeCommands() }\n")
    stub = tmp_path / "stub.swift"
    stub.write_text("struct Store {}\n")
    assert _run(tmp_path, "--stub", str(stub), str(tmp_path / "Root.swift")) == ["Root.swift"]


def test_comments_and_strings_do_not_create_dependencies(tmp_path):
    (tmp_path / "Root.swift").write_text('// uses Other\nstruct Root { let s = "Other" }\n')
    (tmp_path / "Other.swift").write_text("struct Other {}\n")
    assert _run(tmp_path, str(tmp_path / "Root.swift")) == ["Root.swift"]


def test_every_real_source_file_resolves():
    spec = importlib.util.spec_from_file_location("swift_deps", DEPS)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    sources = list((ROOT / "macos" / "Sources" / "PamMac").glob("*.swift"))
    assert sources, "没有找到待检查的 Swift 源文件"
    for p in sources:
        assert p.name in m.closure([str(p)], [])
