# 治理版版本串：ops/variants.json 的 version_suffix 是唯一来源，只有 gov 带后缀，各端构建脚本都从它取；
# 后缀接在显示版本号之后、"+build" 之前，所有比较（OTA、客户端「更新」判断、Core 自更新）只看整数 build，版本串只用于显示；
# 发版计数器与 VERSION 仍是纯数字，不会混进后缀。
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from pam.conf import config as conf
from pam.datalife import app_latest, selfupdate
from test_gateway import connect, login
from test_lan_login import client  # noqa: F401  （client 是夹具）

REPO = Path(__file__).resolve().parents[2]
# 治理版版本表（ops/variants.json）与内部档（profiles/internal.toml）只在私有树里，开源仓导出时两者都不带。
# 表在：按真实后缀跑全部断言。表不在：只把「版本串怎么被解析、怎么透传到 selfupdate / health」这几条纯 Core 用例
# 用一个合成后缀继续跑（导出仓照样能挡住「后缀把客户端更新判断搞崩」这类回归），依赖表与 ops 脚本的用例就地跳过。
TABLE_PATH = REPO / "ops" / "variants.json"
HAS_GOV_TABLE = TABLE_PATH.is_file()
TABLE = json.loads(TABLE_PATH.read_text(encoding="utf-8")) if HAS_GOV_TABLE else {}
HELPER = REPO / "ops" / "lib" / "variant_version.py"
BASE = TABLE.get("version_base", {}).get("gov", "0.0.0")
SUFFIX = TABLE.get("version_suffix", {}).get("gov", "-gov.0")
GOV = BASE + SUFFIX
FORMAL = {"mac": ("zh", "en"), "android": ("cn", "global"), "windows": ("zh", "en")}
NEED_GOV_TABLE = pytest.mark.skipif(not HAS_GOV_TABLE, reason="治理版版本表不在开源仓（私有覆盖层注入）")
NEED_INTERNAL_PROFILE = pytest.mark.skipif(not (REPO / "profiles" / "internal.toml").is_file(),
                                           reason="治理版内部档不在开源仓（私有覆盖层注入）")


def helper(*args: str) -> str:
    return subprocess.run([sys.executable, "-I", str(HELPER), *args], check=True, capture_output=True, text=True).stdout.strip()


@NEED_GOV_TABLE
@NEED_INTERNAL_PROFILE
def test_only_gov_has_a_suffix_and_it_is_a_prerelease_tag():
    suffix = TABLE["version_suffix"]
    assert set(suffix) == {"gov"}
    assert re.fullmatch(r"-gov\.\d+", suffix["gov"])
    # 「治理版有 gov 变体」由配置档保证（ops/variants.json 只留版本表，不再并存一份身份）
    internal = (REPO / "profiles" / "internal.toml").read_text(encoding="utf-8")
    for platform, names in FORMAL.items():
        assert f"[{platform}.gov]" in internal, platform
        assert not set(names) & set(suffix)


@NEED_GOV_TABLE
def test_helper_appends_only_for_gov_and_formal_values_are_untouched():
    assert helper("gov", BASE) == GOV
    assert helper("--suffix", "gov") == SUFFIX
    for v in ("zh", "en", "cn", "global", ""):
        assert helper(v, "0.3.9.85") == "0.3.9.85" and helper("--suffix", v) == ""
    assert helper("gov") == GOV and helper("--base", "gov") == BASE
    assert helper("zh") == (REPO / "VERSION").read_text().strip()


@NEED_GOV_TABLE
def test_release_counter_never_takes_the_suffix():
    seq = REPO / "ops" / "release_seq.sh"
    r = subprocess.run(["bash", str(seq), "commit", GOV], capture_output=True, text=True)
    assert r.returncode == 2
    v = REPO / "VERSION"
    helper("--check", v.read_text().strip())  # VERSION 是 x.y.z[.n]（格式权威 ops/lib/variant_version.py），不含后缀；不合法时 helper 非 0 退出直接报错


def test_core_and_clients_compare_builds_not_version_strings(monkeypatch):
    monkeypatch.setattr(selfupdate, "core_version", lambda: {"version": f"{GOV}+462890", "sha": ""})
    assert selfupdate.current() == (GOV, 462890)
    monkeypatch.setattr(selfupdate, "core_version", lambda: {"version": GOV, "sha": ""})
    assert selfupdate.current() == (GOV, 0)
    got = app_latest._parse({"android-gov": {"build": 462900, "version": f"{GOV}+462900"}, "android-cn": {"build": 461071, "version": "0.3.9.85+461071"}})
    assert got["android"] == (462900, GOV)


@pytest.fixture
def gov_core_dir(tmp_path, monkeypatch):
    (tmp_path / "BUILD_INFO.json").write_text(json.dumps({"version": GOV, "sha": "abcd1234"}))
    monkeypatch.setattr(conf.respath, "core_dir", lambda: tmp_path)
    conf.core_version.cache_clear()
    yield
    conf.core_version.cache_clear()


def test_core_version_reads_the_suffixed_build_info(gov_core_dir):
    assert conf.core_version() == {"version": GOV, "sha": "abcd1234"}


async def test_health_and_core_status_report_the_suffixed_version(client, app, gov_core_dir):
    h = await (await client.get("/v1/health")).json()
    assert h["core_version"] == {"version": GOV, "sha": "abcd1234"}
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    st = await w.req("core.status")
    assert st["result"]["core_version"]["version"] == GOV
    await w.ws.close()


def make_repo(tmp_path: Path) -> Path:
    for rel in ("ops/lib/variant_version.py", "ops/variants.json", "VERSION"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text((REPO / rel).read_text(encoding="utf-8"), encoding="utf-8")
    git = lambda *a: subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True, text=True)  # noqa: E731
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "x")
    return tmp_path, git


@NEED_GOV_TABLE
def test_rc_number_is_the_suffix_number_and_only_goes_up(tmp_path):
    root, _ = make_repo(tmp_path)
    run = lambda *a: subprocess.run([sys.executable, "-I", str(root / "ops/lib/variant_version.py"), *a], capture_output=True, text=True)  # noqa: E731
    n = int(SUFFIX.removeprefix("-gov."))
    assert run("--rc").stdout.strip() == f"rc{n}-gov"
    assert run("--set-rc", str(n)).returncode != 0 and run("--set-rc", str(n - 1)).returncode != 0
    assert run("--set-rc", str(n + 1)).returncode == 0
    assert run("--rc").stdout.strip() == f"rc{n + 1}-gov" and run("--suffix", "gov").stdout.strip() == f"-gov.{n + 1}"
    table = json.loads((root / "ops/variants.json").read_text())
    assert table["version_base"] == TABLE["version_base"] and set(table["version_suffix"]) == {"gov"}
    assert "zh" not in table["version_suffix"]


@NEED_GOV_TABLE
def test_check_rc_rejects_a_tag_that_disagrees_with_the_suffix(tmp_path):
    root, git = make_repo(tmp_path)
    n = int(SUFFIX.removeprefix("-gov."))
    run = lambda *a: subprocess.run([sys.executable, "-I", str(root / "ops/lib/variant_version.py"), *a], capture_output=True, text=True)  # noqa: E731
    assert run("--check-rc").returncode == 0
    git("tag", f"rc{n}-gov")
    assert run("--check-rc").returncode == 0
    git("tag", "-d", f"rc{n}-gov")
    git("tag", f"rc{n + 1}-gov")
    assert run("--check-rc").returncode == 1


@NEED_GOV_TABLE
@pytest.mark.skipif(not (REPO / ".git").exists(), reason="远端同步目录没有 .git")
def test_gov_build_entry_computes_everything_from_the_table():
    r = subprocess.run(["bash", str(REPO / "ops" / "gov_build.sh"), "info"], capture_output=True, text=True, cwd=REPO)
    assert r.returncode == 0, r.stderr
    kv = dict(line.split("=", 1) for line in r.stdout.splitlines())
    assert kv["display"] == GOV and kv["rc"] == f"rc{SUFFIX.removeprefix('-gov.')}-gov"
    assert kv["build"].isdigit() and kv["sha"]
