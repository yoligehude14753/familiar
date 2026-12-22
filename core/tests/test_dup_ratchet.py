"""重复函数检查 ops/ci/dupname.py：新增一组失败、基线只能改小、白名单必须写原因、真实代码树必须通过。"""
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "ops" / "ci" / "dupname.py"

BODY = '''
def {name}(rows, limit):
    """{doc}"""
    out = []
    for r in rows:
        if r.get("ok") and len(out) < limit:
            out.append({{"id": r["id"], "n": int(r.get("n") or 0)}})
    return out
'''


@pytest.fixture(scope="module")
def dup():
    spec = importlib.util.spec_from_file_location("dupname", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def tree(tmp_path):
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    (src / "a.py").write_text(BODY.format(name="pick", doc="甲"), encoding="utf-8")
    (src / "sub" / "b.py").write_text(BODY.format(name="_take", doc="乙，说明不同不影响"), encoding="utf-8")
    allow = tmp_path / "allow.txt"
    allow.write_text("# 空\n", encoding="utf-8")
    return src, tmp_path / "baseline.json", allow


def run(dup, tree, *extra):
    src, baseline, allow = tree
    return dup.main(["--root", str(src), "--baseline", str(baseline), "--allow", str(allow), *extra])


def the_group(dup, src):
    found = dup.scan(src)
    assert len(found) == 1
    return next(iter(found.items()))


def test_new_group_fails_and_removing_one_passes(dup, tree, capsys):
    src = tree[0]
    assert run(dup, tree) == 1
    err = capsys.readouterr().err
    assert "a.py:2 pick" in err and "sub/b.py:2 _take" in err   # 新组的全部成员位置都打印
    (src / "sub" / "b.py").unlink()
    assert run(dup, tree) == 0


def test_scan_rules(dup, tmp_path):
    """同一个文件里的两份不算；太小的函数不算；双下划线方法不算。"""
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text(BODY.format(name="one", doc="") + BODY.format(name="two", doc=""), encoding="utf-8")
    assert dup.scan(src) == {}
    small = "def {n}(x):\n    return x + 1\n"
    dunder = BODY.format(name="__call__", doc="").replace("\n", "\n    ")
    (src / "a.py").write_text(small.format(n="p") + "class A:" + dunder + "\n", encoding="utf-8")
    (src / "b.py").write_text(small.format(n="q") + "class B:" + dunder + "\n", encoding="utf-8")
    assert dup.scan(src) == {}


def test_more_members_in_baseline_group_fails(dup, tree, capsys):
    src, baseline, _ = tree
    fp, group = the_group(dup, src)
    dup.write_baseline(baseline, {fp: dup.members(group)})
    assert run(dup, tree) == 0
    (src / "c.py").write_text(BODY.format(name="third", doc=""), encoding="utf-8")
    assert run(dup, tree) == 1
    err = capsys.readouterr().err
    assert "c.py:2 third" in err and "a.py:2 pick" in err


def test_update_only_shrinks(dup, tree):
    src, baseline, _ = tree
    fp, group = the_group(dup, src)
    (src / "c.py").write_text(BODY.format(name="third", doc=""), encoding="utf-8")
    dup.write_baseline(baseline, {fp: dup.members(group)})
    before = baseline.read_text(encoding="utf-8")
    assert run(dup, tree, "--update") == 1           # 组内成员变多：不写回
    assert baseline.read_text(encoding="utf-8") == before
    baseline.write_text("{}\n", encoding="utf-8")
    assert run(dup, tree, "--update") == 1           # 新增一组：不写回
    assert baseline.read_text(encoding="utf-8") == "{}\n"

    three = dup.members(dup.scan(src)[fp])
    dup.write_baseline(baseline, {fp: three, "f" * 32: ["x.py::gone", "y.py::gone"]})
    (src / "c.py").unlink()
    assert run(dup, tree, "--update") == 0           # 少了一组、组内少了一个：写回
    assert json.loads(baseline.read_text(encoding="utf-8")) == {fp: ["a.py::pick", "sub/b.py::_take"]}
    (src / "sub" / "b.py").unlink()
    assert run(dup, tree, "--update") == 0
    assert json.loads(baseline.read_text(encoding="utf-8")) == {}


def test_baseline_file_is_stable_and_has_no_line_numbers(dup, tmp_path):
    p = tmp_path / "b.json"
    dup.write_baseline(p, {"b" * 32: ["z.py::f", "a.py::g"], "a" * 32: ["m.py::h", "k.py::h"]})
    text = p.read_text(encoding="utf-8")
    assert list(json.loads(text)) == ["a" * 32, "b" * 32]
    assert json.loads(text)["b" * 32] == ["a.py::g", "z.py::f"]
    dup.write_baseline(p, json.loads(text))
    assert p.read_text(encoding="utf-8") == text


def test_allowlist(dup, tree, capsys):
    src, _, allow = tree
    fp, _ = the_group(dup, src)
    allow.write_text(f"# 头\n\n{fp} protocol 两端协议各自实现\n", encoding="utf-8")
    assert run(dup, tree) == 0                       # 白名单里的指纹不报
    allow.write_text(f"{fp} deferred 会话协作暂缓\n", encoding="utf-8")
    assert run(dup, tree) == 0
    for bad in (f"{fp} protocol", f"{fp}", f"{fp} 随便写的类别 有原因", "notafingerprint protocol 有原因"):
        allow.write_text(bad + "\n", encoding="utf-8")
        assert run(dup, tree) == 2, bad              # 没写原因 / 类别不对 → 失败
        assert "allow.txt:1" in capsys.readouterr().err


def test_real_tree_passes(dup, capsys):
    """对真实代码树跑一遍：重复函数不许比基线多。失败时照输出把新增的重复合并掉。"""
    rc = dup.main([])
    out = capsys.readouterr()
    assert rc == 0, out.err
    baseline = dup.read_baseline(dup.BASELINE)
    assert list(baseline) == sorted(baseline)
