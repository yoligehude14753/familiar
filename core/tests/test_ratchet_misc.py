# ops/ci/ratchet_misc.py：旧写法「只减不增」基线。临时目录造小代码树，不连任何服务，不跑 Core。
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "ops/ci/ratchet_misc.py"
PKG = "core/src/pam"


def run(root: Path, baseline: Path, *args: str):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), "--baseline", str(baseline), *args],
        capture_output=True, text=True, timeout=120,
    )


def put(root: Path, name: str, text: str) -> Path:
    p = root / PKG / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


RPC_SRC = """\
def inline_routes(rpc):
    return [
        Route("a.b", rpc.a_b, owner="U0"),
        Route("c.d", rpc.c_d, owner="U0"),
        Route("e.f", lambda p, c: None, owner="U0"),
    ]
"""


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "repo"
    put(root, "entry/rpc.py", RPC_SRC)
    put(root, "runner.py", "import subprocess\n\ndef f():\n    return subprocess.run(['ls'])\n")
    put(root, "work.py", "import asyncio\n\nasync def f():\n    return await asyncio.to_thread(len, [])\n")
    put(root, "jsonish.py", "def f(x):\n    return extract_json(x)\n")
    base = tmp_path / "baseline.json"
    r = run(root, base, "--init")
    assert r.returncode == 0, r.stderr
    return root, base


def data(base: Path) -> dict:
    return json.loads(base.read_text(encoding="utf-8"))["items"]


def test_init_refuses_when_baseline_exists(tree):
    root, base = tree
    r = run(root, base, "--init")
    assert r.returncode != 0 and "已存在" in r.stderr


def test_unchanged_passes(tree):
    root, base = tree
    r = run(root, base)
    assert r.returncode == 0, r.stderr


def test_shrink_passes_and_update_writes_back(tree):
    root, base = tree
    put(root, "entry/rpc.py", RPC_SRC.replace('        Route("c.d", rpc.c_d, owner="U0"),\n', ""))
    assert run(root, base).returncode == 0
    r = run(root, base, "--update")
    assert r.returncode == 0, r.stderr
    assert data(base)["rpc_inline_methods"]["value"] == 1


def test_update_refuses_to_grow(tree):
    root, base = tree
    before = base.read_text(encoding="utf-8")
    put(root, "jsonish.py", "def f(x):\n    return extract_json(x) or extract_json(x)\n")
    r = run(root, base, "--update")
    assert r.returncode != 0 and "legacy_json_calls" in r.stderr
    assert base.read_text(encoding="utf-8") == before


def test_new_subprocess_call_in_new_file_fails(tree):
    root, base = tree
    put(root, "other.py", "import subprocess\nsubprocess.Popen(['ls'])\n")
    r = run(root, base)
    assert r.returncode != 0
    assert "subprocess_files" in r.stderr and "基线 1" in r.stderr and "现在 2" in r.stderr


def test_more_subprocess_calls_in_known_file_fails(tree):
    root, base = tree
    put(root, "runner.py", "import subprocess\nsubprocess.run(['a'])\nsubprocess.check_output(['b'])\n")
    r = run(root, base)
    assert r.returncode != 0
    assert "runner.py" in r.stderr


def test_asyncio_subprocess_and_aliases_counted(tree):
    root, base = tree
    put(root, "other.py",
        "import asyncio as aio\nfrom subprocess import check_call as cc\n"
        "async def f():\n    await aio.create_subprocess_exec('ls')\n    cc(['ls'])\n")
    r = run(root, base)
    assert r.returncode != 0 and "other.py 0→2" in r.stderr


def test_to_thread_added_fails_with_file(tree):
    root, base = tree
    put(root, "work.py",
        "import asyncio\nfrom asyncio import to_thread\n\nasync def f():\n"
        "    await asyncio.to_thread(len, [])\n    await to_thread(len, [])\n")
    r = run(root, base)
    assert r.returncode != 0
    assert "to_thread_calls" in r.stderr and "work.py 1→2" in r.stderr


def test_extract_json_added_fails(tree):
    root, base = tree
    put(root, "jsonish.py", "def f(x):\n    a = extract_json(x)\n    b = llm.first_object(x)\n    return _first_object(a, b)\n")
    r = run(root, base)
    assert r.returncode != 0 and "legacy_json_calls" in r.stderr and "现在 3" in r.stderr


def test_comments_strings_and_definitions_do_not_count(tree):
    root, base = tree
    put(root, "jsonish.py",
        "def extract_json(x):\n    return x\n\n# extract_json(x) first_object(x)\n"
        "S = 'subprocess.run(x) asyncio.to_thread(y) extract_json(z)'\n"
        "def first_object(x):\n    '''_first_object(x)'''\n    return x\n\n"
        "def f(x):\n    return extract_json(x)\n")
    put(root, "runner.py", "import subprocess\n# subprocess.run(['a'])\nS = \"asyncio.to_thread(x)\"\ndef f():\n    return subprocess.run(['ls'])\n")
    r = run(root, base)
    assert r.returncode == 0, r.stderr


def test_unrelated_calls_do_not_count(tree):
    root, base = tree
    put(root, "other.py",
        "import anyio\nimport subprocess\nx = subprocess.PIPE\n"
        "async def f(loop):\n    await anyio.to_thread.run_sync(len)\n    await loop.run_in_executor(None, len)\n")
    assert run(root, base).returncode == 0


def test_rpc_inline_entry_added_fails(tree):
    root, base = tree
    put(root, "entry/rpc.py", RPC_SRC.replace('Route("e.f"', 'Route("g.h", rpc.g_h, owner="U0"),\n        Route("e.f"'))
    r = run(root, base)
    assert r.returncode != 0 and "rpc_inline_methods" in r.stderr and "现在 3" in r.stderr


def test_missing_file_counts_zero_and_hints_to_drop(tree):
    root, base = tree
    (root / PKG / "entry/rpc.py").unlink()
    r = run(root, base)
    assert r.returncode == 0, r.stderr
    assert "rpc_inline_methods 已为 0，可以把这一项从基线里删掉" in r.stdout
    assert run(root, base, "--update").returncode == 0
    assert "rpc_inline_methods" not in data(base)
    # 删掉之后文件又出现 → 基线里没有这项，按 0 算，变大失败
    put(root, "entry/rpc.py", RPC_SRC)
    r = run(root, base)
    assert r.returncode != 0 and "rpc_inline_methods" in r.stderr and "基线 0" in r.stderr


def test_deleting_nonzero_item_from_baseline_does_not_free_it(tree):
    root, base = tree
    d = json.loads(base.read_text(encoding="utf-8"))
    del d["items"]["rpc_inline_methods"]
    base.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    r = run(root, base)
    assert r.returncode != 0 and "rpc_inline_methods" in r.stderr


def test_missing_baseline_file_fails(tmp_path):
    r = run(tmp_path, tmp_path / "nope.json")
    assert r.returncode != 0 and "--init" in r.stderr


def test_real_tree_passes():
    r = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True, timeout=120, cwd=REPO)
    assert r.returncode == 0, r.stderr


# ---- N19：文本读写必须显式写 encoding（基线 0）----
BAD_ENC = """\
import subprocess, tempfile, os, io, logging
from pathlib import Path

def f(p, fd):
    open(p)
    open(p, "w")
    p.read_text()
    p.write_text("x")
    p.open()
    p.open("a")
    tempfile.NamedTemporaryFile("w")
    os.fdopen(fd, "w")
    io.TextIOWrapper(fd)
    subprocess.run(["x"], text=True)
    subprocess.check_output(["x"], universal_newlines=True)
"""
GOOD_ENC = """\
import subprocess, tempfile, os, io
import zipfile

async def f(p, fd, z, img, opener, req, own):
    open(p, encoding="utf-8")
    open(p, "rb")
    open(p, "w", -1, "utf-8")
    p.read_text(encoding="utf-8")
    p.write_text("x", encoding="utf-8")
    p.write_text("x", "utf-8")
    p.open("rb")
    p.open("ab")
    p.open(encoding="utf-8")
    z.open(info)
    img.open(p)
    opener.open(req, timeout=3)
    await own.open()
    tempfile.NamedTemporaryFile()
    tempfile.NamedTemporaryFile("w", encoding="utf-8")
    os.fdopen(fd, "wb")
    subprocess.run(["x"])
    subprocess.run(["x"], capture_output=True)
    subprocess.run(["x"], text=True, encoding="utf-8")
    subprocess.run(["x"], text=False)
    open(p, **kw)
"""


def test_unspecified_encoding_detector():
    import ast

    sys.path.insert(0, str(REPO / "ops/ci"))
    import ratchet_misc

    bad = ratchet_misc.unspecified_encoding(ast.parse(BAD_ENC))
    assert [k for _n, k in bad] == ["open", "open", "read_text", "write_text", "Path.open", "Path.open", "NamedTemporaryFile", "fdopen", "TextIOWrapper", "subprocess", "subprocess"]
    assert ratchet_misc.unspecified_encoding(ast.parse(GOOD_ENC)) == []


def test_unspecified_encoding_ratchet_fails_on_new_call_and_skips_tests(tree):
    root, base = tree
    assert "unspecified_encoding_calls" not in data(base) or data(base)["unspecified_encoding_calls"]["value"] == 0
    put(root, "newfile.py", "from pathlib import Path\n\ndef f(p: Path):\n    return p.read_text()\n")
    r = run(root, base)
    assert r.returncode != 0 and "unspecified_encoding_calls" in r.stderr and "newfile.py" in r.stderr
    (root / PKG / "newfile.py").write_text("def f(p):\n    return p.read_text(encoding='utf-8')\n", encoding="utf-8")
    assert run(root, base).returncode == 0
    t = root / "core/tests/test_x.py"
    t.parent.mkdir(parents=True, exist_ok=True)
    t.write_text("def test_a(tmp_path):\n    (tmp_path / 'a').write_text('x')\n", encoding="utf-8")
    assert run(root, base).returncode == 0  # 测试文件不查
