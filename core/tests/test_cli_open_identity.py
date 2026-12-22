"""CLI / 本机核里写死的开源档身份（数据目录、launchd 标签、端口）必须等于 profiles/open.toml 的 identity 段。

为什么是常量而不是运行时读档：两处都在用户机上跑——CLI 的 npm 包里只有 bin / lib / data，本机核脚本随 .app 发出去，
运行时都没有仓库的 profiles/。所以身份在两侧各留一份常量，这里的断言就是那份「第二真相」的看门人：改了档（data_dir /
launchd_label / port）不改常量，这个文件红；两份常量之间对不上，也红。
"""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "profiles" / "open.toml"
INSTALL_MJS = ROOT / "cli" / "lib" / "install.mjs"
INSTALL_CORE_PY = ROOT / "macos" / "scripts" / "install_core.py"


def open_mac_identity() -> dict:
    """开源档 mac 段的身份（代表变体 zh：CLI 与 install_core.py 装的就是这一份）。"""
    doc = tomllib.loads(PROFILE.read_text(encoding="utf-8"))
    mac = doc["mac"]["zh"]
    return {"data_dir": mac["data_dir"], "launchd_label": mac["launchd_label"], "port": mac["port"]}


def code_lines(path: Path) -> list[str]:
    """去掉整行注释 / 文档字符串后的代码行：常量只能有一处赋值，注释里举例说明不算。"""
    out: list[str] = []
    in_doc = False
    in_block = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if path.suffix == ".py" and line.count('"""') % 2 == 1:
            in_doc = not in_doc
            continue
        if in_doc:
            continue
        body = line.strip()
        if body.startswith("/*"):
            in_block = not body.endswith("*/")
            continue
        if in_block:
            in_block = not body.endswith("*/")
            continue
        if not body or body.startswith("#") or body.startswith("//") or body.startswith("*"):
            continue
        out.append(line)
    return out


def js_constant() -> dict:
    text = INSTALL_MJS.read_text(encoding="utf-8")
    m = re.search(r"export const OPEN_IDENTITY = \{\s*dataDir: '([^']+)',\s*port: (\d+)\s*,?\s*\}", text)
    assert m, "cli/lib/install.mjs 里没有 OPEN_IDENTITY { dataDir, port } 常量"
    return {"data_dir": m.group(1), "port": int(m.group(2))}


def py_constant() -> dict:
    text = INSTALL_CORE_PY.read_text(encoding="utf-8")
    got = {}
    for name, pat in (("SOLO_LABEL", r'"([^"]+)"'), ("SOLO_PORT", r"(\d+)"), ("SOLO_DATA_DIR", r'"([^"]+)"')):
        m = re.search(rf"^{name} = {pat}$", text, re.M)
        assert m, f"macos/scripts/install_core.py 里没有 {name} 常量"
        got[name] = m.group(1)
    return {"launchd_label": got["SOLO_LABEL"], "port": int(got["SOLO_PORT"]), "data_dir": got["SOLO_DATA_DIR"]}


def test_cli_open_identity_matches_profile():
    want = open_mac_identity()
    got = js_constant()
    assert got == {"data_dir": want["data_dir"], "port": want["port"]}, (
        f"cli/lib/install.mjs 的 OPEN_IDENTITY {got} 与 profiles/open.toml 的 mac.zh "
        f"(data_dir={want['data_dir']}, port={want['port']}) 不一致")


def test_mac_local_core_identity_matches_profile():
    want = open_mac_identity()
    got = py_constant()
    assert got == want, f"macos/scripts/install_core.py 的 {got} 与 profiles/open.toml 的 mac.zh {want} 不一致"


def literal_hits(lines: list[str], value: str) -> list[str]:
    """value 作为独立字面量出现的代码行（`uk.yoliyoli.pam-solo` 里的 `.pam-solo` 不算一次；
    argparse 的 help 说明里举的例子也不算——它不是身份）"""
    pat = re.compile(rf"(?<![\w.-]){re.escape(value)}(?![\w.-])")
    return [ln.strip() for ln in lines if "help=" not in ln and pat.search(ln)]


def test_identity_literal_appears_once_per_file():
    """身份只剩常量一处：别处再写一遍数据目录 / 标签 / 端口，就又成了第二真相（install.mjs 的路径拼接已经改成读常量）。"""
    want = open_mac_identity()
    mjs = code_lines(INSTALL_MJS)
    for value in (want["data_dir"], str(want["port"])):
        hits = literal_hits(mjs, value)
        assert len(hits) == 1, f"cli/lib/install.mjs 里 {value!r} 出现在 {len(hits)} 处代码行：{hits}"
    py = code_lines(INSTALL_CORE_PY)
    for value in (want["data_dir"], want["launchd_label"], str(want["port"])):
        hits = literal_hits(py, value)
        assert len(hits) == 1, f"macos/scripts/install_core.py 里 {value!r} 出现在 {len(hits)} 处代码行：{hits}"
