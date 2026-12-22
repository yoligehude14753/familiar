# 单元登记表（core/UNITS.toml，docs/design/units-layers.md）：core/src/pam 下每个 .py 恰好登记一次或在待删清单里；
# 没有多余登记；只有 U22「会话协作（暂缓）」带 status；层号只取 0–3；待删清单里每项都真实存在。
# 只读文件系统和 tomllib，不 import pam。跑：uv run pytest tests/test_units_registry.py
from __future__ import annotations

import collections
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAM = ROOT / "core/src/pam"
DOC = tomllib.loads((ROOT / "core/UNITS.toml").read_text(encoding="utf-8"))
UNITS = DOC["unit"]
EXCLUDED = [e["module"] for e in DOC["excluded"]["modules"]]


def on_disk() -> set[str]:
    out = set()
    for p in PAM.rglob("*.py"):
        rel = p.relative_to(PAM).with_suffix("").as_posix().replace("/", ".")
        out.add(rel[:-9] if rel.endswith(".__init__") else rel)
    return out


def registered() -> list[str]:
    return [m for u in UNITS for m in u["modules"]]


def test_every_module_registered_exactly_once():
    disk, regs = on_disk(), registered()
    dup = sorted(m for m, n in collections.Counter(regs).items() if n > 1)
    assert not dup, f"重复登记：{dup}"
    stray = sorted(set(regs) - disk)
    assert not stray, f"登记表里有磁盘上没有的模块，删掉这些行：{stray}"
    missing = sorted(disk - set(regs))
    assert not missing, f"core/src/pam 下这些 .py 没登记（在 UNITS.toml 对应单元的 modules 里加一行）：{missing}"


def test_excluded_entries_exist_and_have_reason():
    assert not sorted(set(EXCLUDED) - on_disk()), "待删清单里的模块已经删了，从清单拿掉"
    assert all(e.get("reason") for e in DOC["excluded"]["modules"])


def test_excluded_list_is_empty():
    assert not [m for m in registered() if m.split(".")[0] == "channels"]
    assert EXCLUDED == [], "渠道待删清单已清空；之后要往里放东西得有新的拍板"


def test_top_level_py_only_reserved():
    top = DOC["top_level"]
    allowed = set(top["fixed"]) | {d["module"] for d in top["deferred"]}
    assert all(d["reason"] for d in top["deferred"])
    actual = {p.stem for p in PAM.glob("*.py")}
    assert actual <= allowed, f"顶层多出不在保留清单里的文件：{sorted(actual - allowed)}（搬进单元目录，或在 UNITS.toml [top_level] 登记并写原因）"
    assert allowed - actual == set(), f"保留清单里的文件不存在：{sorted(allowed - actual)}"


# ---------- 垫片（ops/ci/move_module.py --shim 才会产生；默认搬家不留垫片，清单可以不存在）----------
SHIMS = ROOT / "ops/ci/shims.txt"


def shim_pairs() -> list[tuple[str, str]]:
    if not SHIMS.is_file():
        return []
    return [tuple(ln.split()) for ln in SHIMS.read_text(encoding="utf-8").splitlines() if ln.strip()]  # type: ignore[misc]


def is_shim_file(p: Path) -> bool:
    code = [ln.strip() for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    return len(code) == 2 and code[0] == "import importlib, sys" and code[1].startswith("sys.modules[__name__] = importlib.import_module(")


def test_shims_listed_are_only_two_lines():
    for old, new in shim_pairs():
        p = PAM / (old.replace(".", "/") + ".py")
        assert p.is_file() and is_shim_file(p), f"{old} 在 shims.txt 里，但文件内容不止两行垫片"
        assert (PAM / (new.replace(".", "/") + ".py")).is_file(), f"垫片 {old} 指向的 {new} 不存在"


def test_shims_txt_matches_files_on_disk():
    listed = {old for old, _ in shim_pairs()}
    on = {m for m in on_disk() if (PAM / (m.replace(".", "/") + ".py")).is_file() and is_shim_file(PAM / (m.replace(".", "/") + ".py"))}
    assert listed == on, f"shims.txt 与实际垫片文件不一致：清单多 {sorted(listed - on)}，磁盘多 {sorted(on - listed)}"
