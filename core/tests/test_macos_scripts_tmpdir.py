"""macos/scripts 的 shell 脚本不许用固定临时路径，一律私有 `mktemp -d` + 清理 trap。

根因：脚本曾写成 OUT="${TMPDIR:-/tmp}/pam-test-xxx"（固定目录名）。两个 agent / 两个 CI job / 本机同时跑同一个脚本，就在同一目录里互相覆盖、
互相 rm，swiftc 报 "XCTestShim.swift was modified during the build" 之类假红（rc4-gov 验收 56 个脚本时实测）。
修法：OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-xxx.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT。

扫描规则（只看非注释行）：
1. 出现 /tmp 或 TMPDIR 的行必须同时有 mktemp（URL 样例 file:///tmp、Swift 里的虚拟路径 /tmp/pam-test-home 除外）；
2. 文件里只要用了 mktemp -d，就必须有 trap ... EXIT 或 cleanup trap，不留垃圾。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "macos" / "scripts"

TMP_REF = re.compile(r"/tmp\b|\$\{?TMPDIR\b")
HARMLESS = ("file:///tmp", "/tmp/pam-test-home")


def _code_lines(text: str):
    for n, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        yield n, line


def test_scripts_dir_found():
    assert len(list(SCRIPTS.glob("*.sh"))) >= 40


def test_no_fixed_temp_paths_in_macos_scripts():
    bad = []
    for p in sorted(SCRIPTS.glob("*.sh")):
        for n, line in _code_lines(p.read_text(errors="ignore")):
            if TMP_REF.search(line) and "mktemp" not in line and not any(h in line for h in HARMLESS):
                bad.append(f"{p.name}:{n}: {line.strip()[:110]}")
    assert not bad, (
        "固定临时路径会让并发运行互相覆盖；改成 OUT=\"$(mktemp -d \"${TMPDIR:-/tmp}/pam-test-名字.XXXXXX\")\"; trap 'rm -rf \"$OUT\"' EXIT：\n"
        + "\n".join(bad)
    )


def test_every_mktemp_dir_has_cleanup_trap():
    bad = []
    for p in sorted(SCRIPTS.glob("*.sh")):
        code = "\n".join(l for _, l in _code_lines(p.read_text(errors="ignore")))
        if re.search(r"mktemp\s+-d", code) and not re.search(r"\btrap\b.*\bEXIT\b", code):
            bad.append(p.name)
    assert not bad, f"mktemp -d 之后没有 trap ... EXIT 清理：{bad}"

