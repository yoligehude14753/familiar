#!/usr/bin/env python3
"""几类旧写法的「只减不增」基线（M05）。大文件行数项已删除（不再限制文件长度）。

只用标准库（ast），纯静态，不 import Core。

用法：
  python3 ops/ci/ratchet_misc.py            # 检查：任何一项比基线大就非零退出
  python3 ops/ci/ratchet_misc.py --update   # 把基线改小；任何一项变大都拒绝
  python3 ops/ci/ratchet_misc.py --init     # 基线文件不存在时第一次生成（已存在则拒绝）
  python3 ops/ci/ratchet_misc.py --root DIR --baseline FILE   # 指定仓库根 / 基线文件（测试用）

五条基线（口径见 ratchet_misc_baseline.json 各项的 desc）：
  rpc_inline_methods     rpc.py 里 Route("方法名", rpc.<名字>, …) 的条目数
  subprocess_files       直接起子进程的文件数（asyncio.create_subprocess_* / subprocess.run 等调用，用 ast 数）
  to_thread_calls        to_thread(...) 调用数
  legacy_json_calls      extract_json( / first_object( / _first_object( 调用数（不含定义）
  unspecified_encoding_calls  文本模式读写 / 文本模式子进程不写 encoding 的调用数（N19，基线 0；口径见 unspecified_encoding()）

被数的文件不存在 = 该项按 0 算，并提示可以从基线里删掉这一项；基线里没有的项按 0 算，
所以删项只能删数值已经是 0 的项（否则下次检查就是「变大」）。
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

PKG = "core/src/pam"  # 扫描 / 计数的源码目录（相对仓库根）

RPC_FILE = f"{PKG}/entry/rpc.py"

SUBPROCESS_CALLS = {
    "asyncio.create_subprocess_exec", "asyncio.create_subprocess_shell",
    "subprocess.run", "subprocess.Popen", "subprocess.call",
    "subprocess.check_output", "subprocess.check_call",
}
JSON_FUNCS = {"extract_json", "first_object", "_first_object"}

# 带「文件 → 次数」明细的项
DETAIL_KEYS = ("subprocess_files", "to_thread_calls", "legacy_json_calls", "unspecified_encoding_calls")

ITEMS = (
    "rpc_inline_methods",
    "subprocess_files", "to_thread_calls", "legacy_json_calls", "unspecified_encoding_calls",
)

# 编码项扫描的范围：整个仓库的 Python，跳过这些目录（测试、第三方、vendor、规格里的示例代码、构建产物）
ENC_SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", "third_party", "tmp", "vendor", ".kiro",
    "build", "dist", "tests", "test", ".xj-cursor",
}

# 基线文件里每一项的说明与「由谁清零」（--init 写入；--update 保留已有的）
META = {
    "rpc_inline_methods": ("rpc.py 里 Route(\"方法名\", rpc.<名字>, …) 的条目数（ast）", "X37"),
    "subprocess_files": (
        "直接起子进程的文件数：ast 找 asyncio.create_subprocess_exec/shell、subprocess.run/Popen/call/check_output/check_call 调用；"
        "Playwright 起 Chromium、MCP 的 stdio 服务不经 subprocess 模块，不在口径内", "M18"),
    "to_thread_calls": ("asyncio.to_thread(...) / to_thread(...) 调用数", "M55（它另立自己的闸门，届时本条并过去）"),
    "legacy_json_calls": ("调用 extract_json( / first_object( / _first_object( 的处数，不含定义", "X29"),
    "unspecified_encoding_calls": (
        "文本模式读写 / 文本模式子进程不写 encoding 的调用数（open / io.open / Path.open / read_text / write_text / "
        "NamedTemporaryFile / fdopen / TextIOWrapper / subprocess 的 text=True）；Windows 上默认编码是 GBK，"
        "不写就会按 GBK 读写 UTF-8 文件", "N19（基线 0，只许保持 0）"),
}


def _parse(path: Path) -> ast.AST:
    return ast.parse(path.read_bytes(), filename=str(path))


def _rpc_inline(path: Path) -> int:
    """rpc.py 里 Route("方法名", rpc.<名字>, …) 的条目数（处理函数还是 Rpc 类自己的方法）；文件不存在按 0。"""
    if not path.is_file():
        return 0
    n = 0
    for node in ast.walk(_parse(path)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Route" and len(node.args) >= 2):
            continue
        v = node.args[1]
        if isinstance(v, ast.Attribute) and isinstance(v.value, ast.Name) and v.value.id in ("rpc", "self"):
            n += 1
    return n


class _Scan(ast.NodeVisitor):
    """一个文件里：起子进程的调用数、to_thread 调用数、旧 JSON 抽取调用数。"""

    def __init__(self) -> None:
        self.mod_alias: dict[str, str] = {}  # 本地名 → 模块（import subprocess as sp → sp: subprocess）
        self.name_alias: dict[str, str] = {}  # 本地名 → 「模块.名字」（from subprocess import run as r → r: subprocess.run）
        self.subprocess = 0
        self.to_thread = 0
        self.json = 0

    def visit_Import(self, node: ast.Import) -> None:
        for a in node.names:
            if a.name in ("asyncio", "subprocess"):
                self.mod_alias[a.asname or a.name] = a.name

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module in ("asyncio", "subprocess") and not node.level:
            for a in node.names:
                self.name_alias[a.asname or a.name] = f"{node.module}.{a.name}"

    def visit_Call(self, node: ast.Call) -> None:
        f = node.func
        qual = None  # 「模块.名字」
        name = None  # 调用的最后一个名字
        if isinstance(f, ast.Name):
            name = f.id
            qual = self.name_alias.get(f.id)
        elif isinstance(f, ast.Attribute):
            name = f.attr
            if isinstance(f.value, ast.Name) and f.value.id in self.mod_alias:
                qual = f"{self.mod_alias[f.value.id]}.{f.attr}"
        if qual in SUBPROCESS_CALLS:
            self.subprocess += 1
        if qual == "asyncio.to_thread" or (isinstance(f, ast.Name) and f.id == "to_thread"):
            self.to_thread += 1
        if name in JSON_FUNCS:
            self.json += 1
        self.generic_visit(node)


def _kw(call: ast.Call, name: str):
    return next((k for k in call.keywords if k.arg == name), None)


def _has_star(call: ast.Call) -> bool:
    return any(k.arg is None for k in call.keywords) or any(isinstance(a, ast.Starred) for a in call.args)


def _mode(call: ast.Call, pos: int, default: str) -> str | None:
    """open 类调用的 mode 字面量；没写取默认值；不是字符串字面量返回 None（当文本处理）。"""
    k = _kw(call, "mode")
    m = k.value if k else (call.args[pos] if len(call.args) > pos else None)
    if m is None:
        return default
    return m.value if isinstance(m, ast.Constant) and isinstance(m.value, str) else None


_SUB_FUNCS = {"run", "Popen", "call", "check_call", "check_output"}
_TEMP_FUNCS = {"NamedTemporaryFile": 0, "TemporaryFile": 0, "SpooledTemporaryFile": 1, "fdopen": 1}


def unspecified_encoding(tree: ast.AST) -> list[tuple[ast.Call, str]]:
    """文本模式却没写 encoding 的调用，返回 [(调用节点, 种类)]。

    口径（编码在 Windows 上默认是 GBK，不写就会读写出乱码或直接抛 UnicodeDecodeError）：
      · open(...) / io.open(...)：mode 不含 b 且没有 encoding（第 4 个位置参数算写了）
      · X.read_text() / X.write_text(data)：没有 encoding（位置参数算写了）
      · X.open(...)：没有位置参数，或第一个参数是不含 : 的 mode 字符串字面量（Path.open 的写法；
        Image.open(path) / zipfile.open(info) / opener.open(req) 第一个参数不是字符串字面量，不会命中），
        mode 不含 b 且没有 encoding；`await x.open()` 不算
      · tempfile.NamedTemporaryFile / TemporaryFile / SpooledTemporaryFile、os.fdopen：mode 是文本且没有 encoding
      · io.TextIOWrapper(buf)：没有 encoding
      · subprocess.run / Popen / call / check_call / check_output：text=True 或 universal_newlines=True 且没有 encoding
    带 *args / **kwargs 的调用看不出来，不算。
    """
    awaited = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Await)}
    out: list[tuple[ast.Call, str]] = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call) or _has_star(n):
            continue
        f = n.func
        enc = _kw(n, "encoding") is not None
        if isinstance(f, ast.Name) and f.id == "open" or (
            isinstance(f, ast.Attribute) and f.attr == "open" and isinstance(f.value, ast.Name) and f.value.id == "io"
        ):
            m = _mode(n, 1, "r")
            if (m is None or "b" not in m) and not enc and len(n.args) < 4:
                out.append((n, "open"))
        elif isinstance(f, ast.Attribute):
            a = f.attr
            if a == "read_text" and not enc and not n.args:
                out.append((n, a))
            elif a == "write_text" and not enc and len(n.args) < 2:
                out.append((n, a))
            elif a == "open" and id(n) not in awaited:
                first = n.args[0] if n.args else None
                pathlike = first is None or (
                    isinstance(first, ast.Constant) and isinstance(first.value, str) and ":" not in first.value
                )
                if pathlike and not enc and "b" not in (_mode(n, 0, "r") or ""):
                    out.append((n, "Path.open"))
            elif a in _TEMP_FUNCS and not enc:
                m = _mode(n, _TEMP_FUNCS[a], "r" if a == "fdopen" else "w+b")
                if m is None or "b" not in m:
                    out.append((n, a))
            elif a == "TextIOWrapper" and not enc and len(n.args) < 2:
                out.append((n, a))
            elif a in _SUB_FUNCS and isinstance(f.value, ast.Name) and f.value.id in ("subprocess", "sp") and not enc:
                t = _kw(n, "text") or _kw(n, "universal_newlines")
                if t is not None and not (isinstance(t.value, ast.Constant) and not t.value.value):
                    out.append((n, "subprocess"))
    return out


def iter_py_files(root: Path):
    """整个仓库的 Python 文件（跳过 ENC_SKIP_DIRS，以及 test_*.py / conftest.py）。"""
    import os
    root = Path(root)
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in ENC_SKIP_DIRS)
        for fn in sorted(files):
            p = Path(d) / fn
            if fn.endswith(".py") and not fn.startswith("test_") and fn != "conftest.py":
                yield p


def measure(root: Path) -> dict[str, dict]:
    """返回 {项: {"value": 数, "files": {文件: 次数}（仅明细项）}}。"""
    root = Path(root)
    out: dict[str, dict] = {}
    out["rpc_inline_methods"] = {"value": _rpc_inline(root / RPC_FILE)}

    sub: dict[str, int] = {}
    thr: dict[str, int] = {}
    js: dict[str, int] = {}
    pkg = root / PKG
    for p in sorted(pkg.rglob("*.py")) if pkg.is_dir() else []:
        rel = p.relative_to(root).as_posix()
        s = _Scan()
        s.visit(_parse(p))
        if s.subprocess:
            sub[rel] = s.subprocess
        if s.to_thread:
            thr[rel] = s.to_thread
        if s.json:
            js[rel] = s.json
    out["subprocess_files"] = {"value": len(sub), "files": sub}
    out["to_thread_calls"] = {"value": sum(thr.values()), "files": thr}
    out["legacy_json_calls"] = {"value": sum(js.values()), "files": js}

    enc: dict[str, int] = {}
    for p in iter_py_files(root):
        try:
            tree = _parse(p)
        except SyntaxError:
            continue
        hits = unspecified_encoding(tree)
        if hits:
            enc[p.relative_to(root).as_posix()] = len(hits)
    out["unspecified_encoding_calls"] = {"value": sum(enc.values()), "files": enc}
    return {k: out[k] for k in ITEMS}


def _base_value(base: dict, key: str) -> int:
    return int(base.get("items", {}).get(key, {}).get("value", 0))  # 基线里没有的项按 0


def _base_files(base: dict, key: str) -> dict[str, int]:
    return dict(base.get("items", {}).get(key, {}).get("files", {}))


def compare(cur: dict[str, dict], base: dict) -> tuple[list[str], list[str]]:
    """返回 (失败信息, 提示信息)。"""
    fails: list[str] = []
    notes: list[str] = []
    for key in ITEMS:
        c = cur[key]["value"]
        b = _base_value(base, key)
        if c > b:
            msg = f"{key}（{META[key][0]}）：基线 {b}，现在 {c}（+{c - b}）"
            if key in DETAIL_KEYS:
                bf, cf = _base_files(base, key), cur[key]["files"]
                more = [f"{f} {bf.get(f, 0)}→{n}" for f, n in sorted(cf.items()) if n > bf.get(f, 0)]
                if more:
                    msg += "；变多的文件：" + "，".join(more)
            fails.append(msg)
        elif key == "subprocess_files":
            # 文件数没变大，但某个已在基线里的文件调用次数变多，同样算变大
            bf, cf = _base_files(base, key), cur[key]["files"]
            more = [f"{f} {bf.get(f, 0)}→{n}" for f, n in sorted(cf.items()) if f in bf and n > bf[f]]
            if more:
                fails.append(f"{key}：文件数没变（{c}），但这些文件里起子进程的调用变多：" + "，".join(more))
        if c == 0 and key in base.get("items", {}):
            notes.append(f"{key} 已为 0，可以把这一项从基线里删掉")
        elif c < b:
            notes.append(f"{key} 比基线小（{b} → {c}），可以 --update 收紧")
    return fails, notes


def _build_baseline(cur: dict[str, dict], old: dict | None) -> dict:
    items: dict[str, dict] = {}
    old_items = (old or {}).get("items", {})
    for key in ITEMS:
        entry = old_items.get(key, {})
        desc, owner = META[key]
        item = {"value": cur[key]["value"], "desc": entry.get("desc", desc), "owner": entry.get("owner", owner)}
        if key in DETAIL_KEYS:
            item["files"] = dict(sorted(cur[key]["files"].items()))
        items[key] = item
    return {
        "说明": "只减不增的基线（M05）。脚本：ops/ci/ratchet_misc.py；任何一项变大即失败。owner = 由哪个后续包把这一项清零。"
                "--update 只许改小；基线里没有的项按 0 算，所以只能删数值已为 0 的项。",
        **({"swallow": old["swallow"]} if old and "swallow" in old else {}),
        "items": items,
    }


def _write(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    here = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=str(here.parent.parent), help="仓库根目录")
    ap.add_argument("--baseline", default=str(here / "ratchet_misc_baseline.json"), help="基线文件")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--update", action="store_true", help="把基线改小（变大则拒绝）")
    g.add_argument("--init", action="store_true", help="基线文件不存在时第一次生成")
    args = ap.parse_args(argv)

    root, bpath = Path(args.root), Path(args.baseline)
    cur = measure(root)

    if args.init:
        if bpath.exists():
            print(f"拒绝：基线文件已存在 {bpath}；要改小用 --update", file=sys.stderr)
            return 1
        _write(bpath, _build_baseline(cur, None))
        print(f"已生成基线 {bpath}")
        for k in ITEMS:
            print(f"  {k} = {cur[k]['value']}")
        return 0

    if not bpath.is_file():
        print(f"找不到基线文件 {bpath}；第一次请用 --init 生成", file=sys.stderr)
        return 1
    base = json.loads(bpath.read_text(encoding="utf-8"))
    fails, notes = compare(cur, base)

    if args.update:
        if fails:
            print("拒绝 --update：基线只许改小，下面这些变大了：", file=sys.stderr)
            for f in fails:
                print(f"  ✗ {f}", file=sys.stderr)
            return 1
        data = _build_baseline(cur, base)
        # 数值已为 0 的项可以从基线里删掉（缺省按 0 算）
        data["items"] = {k: v for k, v in data["items"].items() if v["value"] > 0}
        _write(bpath, data)
        for k in ITEMS:
            print(f"  {k}: {_base_value(base, k)} → {cur[k]['value']}")
        print(f"基线已更新 {bpath}")
        return 0

    for n in notes:
        print(f"  · {n}")
    if fails:
        print("只减不增检查失败：", file=sys.stderr)
        for f in fails:
            print(f"  ✗ {f}", file=sys.stderr)
        return 1
    print("ratchet_misc 通过：" + "，".join(f"{k}={cur[k]['value']}" for k in ITEMS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
