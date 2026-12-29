# 并行版（profiles/parallel.toml）：与已装的正式版共存、互不覆盖。
# 这里守住两件事：并行版的 Windows 标识和 open / internal 档一个字段都不重合；版本号只是正式版基础号加后缀，后缀不进 VERSION，也不新发版本线。
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
# 并行版档（profiles/parallel.toml）由私有覆盖层注入，开源仓导出时不存在，整份文件都是关于这一档的。
# 必须在 import 阶段就停：模块级 `PARALLEL = _profile("parallel")` 会先抛 ProfileError，
# 只写 pytestmark 拦不到它（pytestmark 要到用例执行时才生效）。
if not (REPO / "profiles" / "parallel.toml").is_file():
    pytest.skip("并行版档不在开源仓（私有覆盖层注入）", allow_module_level=True)

HELPER = REPO / "scripts" / "lib" / "variant_version.py"
IDENTITY_FIELDS = ("product_name", "exe_name", "app_id", "nsis_guid", "installer", "data_dir", "port", "url_scheme", "updater_dir", "ota_channel")
MAC_IDENTITY_FIELDS = ("app_name", "bundle_id", "data_dir", "launchd_label", "port", "url_scheme", "support_dir", "ota_channel")
RESERVED_PORTS = {18810, 18811, 18820, 18830, 18860, 18861, 18870, 18871}


def _profile(profile_id: str) -> dict:
    spec = importlib.util.spec_from_file_location("familiar_profile_compile", REPO / "profiles" / "compile.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.compile_profile(profile_id, None, check_only=True, allow_missing=True)[0]


def _helper(*args: str) -> str:
    return subprocess.run([sys.executable, "-I", str(HELPER), *args], check=True, capture_output=True, text=True,
                          env={**os.environ, "FAMILIAR_PROFILE": "parallel"}).stdout.strip()


PARALLEL = _profile("parallel")["windows"]["zh"]
PARALLEL_MAC = _profile("parallel")["mac"]["zh"]


def test_parallel_profile_has_no_inject_placeholders():
    assert "@inject" not in str(_profile("parallel"))


def test_parallel_windows_identity_shares_nothing_with_other_profiles():
    for other in (_profile("open")["windows"]["zh"], _profile("open")["windows"]["en"], _profile("internal")["windows"]["gov"]):
        for field in IDENTITY_FIELDS:
            assert PARALLEL[field] != other[field], field
    assert PARALLEL["port"] not in RESERVED_PORTS


def test_parallel_mac_identity_shares_nothing_with_other_profiles():
    others = (
        _profile("open")["mac"]["zh"],
        _profile("open")["mac"]["en"],
        _profile("official-cn")["mac"]["zh"],
        _profile("official-global")["mac"]["en"],
        _profile("internal")["mac"]["gov"],
    )
    for other in others:
        for field in MAC_IDENTITY_FIELDS:
            assert PARALLEL_MAC[field] != other[field], field
    assert PARALLEL_MAC["port"] not in RESERVED_PORTS


def test_parallel_version_is_the_base_plus_a_suffix_and_not_a_new_release_line():
    table = _profile("parallel")
    base, suffix = table["version_base"]["zh"], table["version_suffix"]["zh"]
    assert suffix.startswith("-par.")
    assert _helper("zh") == base + suffix
    assert _helper("--semver3", base + suffix) == ".".join(base.split(".")[:3])
    _helper("--check-tag", base + suffix)
    assert not (REPO / "VERSION").read_text().strip().endswith(suffix)
