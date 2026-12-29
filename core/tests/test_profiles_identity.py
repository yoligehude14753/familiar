# 身份唯一源（P1）：profiles/out/<档>.json 的 identity 段、跨档唯一性、@inject 的 fail-closed、变体不静默回落。
# 这里守五件事：
#   1. identity 段形状固定（C1 契约），顶层值按 mac → windows → android 取代表变体，未补全的 @inject 原样保留、不猜值；
#   2. 跨档唯一性：mac / windows 按 (平台, 字段, 值) 比，变体不进键（变体不是安装位置——a 的 zh 与 b 的 en 给同一个名字
#      一样是抢同一个位置）；端口按 (平台, 端口) 单独判；android 保留变体（包名就是独立 App）；只有 --all 才判；
#   3. 覆盖层补出来的值照样参与判定；还是 @inject 的字段记「未判定」并列出，--strict 下未判定即非 0；
#   4. --check 缺 @inject 即非 0（与真正打包同一口径），唯一放行开关是 --allow-missing-inject；
#   5. 缺字段 / 缺变体一律报错退出，不返回空串继续（scripts/lib/profile.sh、ops/gov_build.sh 的口径锁），
#      档集合来自 profiles/*.toml（新增一档只加一个文件，不用改任何元组）。
from __future__ import annotations

import copy
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("profiles_compile", ROOT / "profiles" / "compile.py")
compile_mod = importlib.util.module_from_spec(_spec)
sys.modules["profiles_compile"] = compile_mod
_spec.loader.exec_module(compile_mod)

PROFILES = compile_mod.PROFILES
# 私有覆盖层注入的两个档：internal（治理版）与 parallel（并行版）。开源仓导出时这两个 toml 不在，
# 所以「关于这两档」的断言在导出仓里无处施加；公开三档（open / official-cn / official-global）的判定一条不减。
# 私有树里两档都在 → 下面所有这些分支都走「照旧全量断言」那一支。
PRIVATE_PROFILES = {"internal", "parallel"} <= set(PROFILES)
NEEDS_PRIVATE_PROFILES = pytest.mark.skipif(not PRIVATE_PROFILES, reason="治理版/并行版档不在开源仓（私有覆盖层注入）")
IDENTITY_FIELDS = {"profile", "display_name", "app_name", "bundle_id", "data_dir", "launchd_label", "port", "url_scheme",
                   "support_dir", "android_app_id", "windows_app_id", "updater_dir", "ota_channel", "variants"}
# 测试夹具覆盖层：给官方档 / internal 的全部 @inject 补上 example 域名与假包名（与生成器测试共用同一份）
TEST_OVERLAY = ROOT / "profiles" / "testdata" / "overlay"


def doc_of(pid: str) -> dict:
    """档的合并结果（缺的 @inject 原样保留；拆掉各端测试替身需要的私有覆盖层）。"""
    return compile_mod.compile_profile(pid, None, check_only=True, allow_missing=True)[0]


def ident(pid: str) -> dict:
    return compile_mod.identity_section(doc_of(pid))


def cli(*args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items()
           if k not in ("FAMILIAR_OVERLAY_DIR", "FAMILIAR_PROFILE") and not k.startswith("FAMILIAR_INJECT_")}
    return subprocess.run([sys.executable, str(ROOT / "profiles" / "compile.py"), *args], cwd=ROOT, env=env,
                          capture_output=True, text=True)


def make_doc(mac=None, android=None, windows=None, pid="x") -> dict:
    """构造一份只有身份表的档：用来独立验证唯一性判据，不依赖真实档的取值。"""
    doc: dict = {"id": pid}
    if mac is not None:
        doc["mac"] = mac
    if android is not None:
        doc["android"] = android
    if windows is not None:
        doc["windows"] = windows
    return doc


def mac_variant(app_name="App", bundle_id="app.x.mac", launchd_label="app.x.core", data_dir=".x",
                url_scheme="x", port=19000) -> dict:
    return {"app_name": app_name, "bundle_id": bundle_id, "locale": "zh", "data_dir": data_dir,
            "launchd_label": launchd_label, "port": port, "url_scheme": url_scheme, "support_dir": "X",
            "ota_channel": "zh"}


def win_variant(product_name="P", app_id="app.p", data_dir=".p", port=19200, url_scheme="p",
                updater_dir="p-updater") -> dict:
    return {"product_name": product_name, "exe_name": product_name, "app_id": app_id, "nsis_guid": "g",
            "installer": f"{product_name}-Setup", "data_dir": data_dir, "port": port, "url_scheme": url_scheme,
            "updater_dir": updater_dir, "ota_channel": "zh"}


# ── 1. identity 段形状与取值 ─────────────────────────────────────────────────

def test_identity_shape_is_fixed_for_every_profile():
    for pid in PROFILES:
        identity = ident(pid)
        assert set(identity) == IDENTITY_FIELDS, pid
        assert identity["profile"] == pid
        assert isinstance(identity["variants"], dict) and identity["variants"], pid
        for plat, names in identity["variants"].items():
            assert plat in compile_mod.PLATFORMS
            assert names == [v for v in compile_mod.VARIANTS[plat] if v in names], (pid, plat, names)


def test_identity_prefers_zh_and_falls_back_to_the_only_variant():
    assert ident("open")["variants"] == {"mac": ["zh", "en"], "android": ["cn", "global"], "windows": ["zh", "en"]}
    assert ident("open")["app_name"] == "Familiar"                    # 多语言档取 zh
    assert ident("official-global")["variants"]["mac"] == ["en"]      # 没有 zh 就取第一个变体
    assert ident("official-global")["app_name"] == "Familiar Official"
    if PRIVATE_PROFILES:
        assert ident("internal")["variants"] == {"mac": ["gov"], "android": ["gov"], "windows": ["gov"]}


def test_identity_carries_every_platform_identity_field():
    identity = ident("official-cn")
    assert (identity["app_name"], identity["bundle_id"], identity["launchd_label"]) == ("Familiar 正式版", "app.familiar.mac", "app.familiar.core")
    assert (identity["data_dir"], identity["port"], identity["url_scheme"], identity["support_dir"]) == (".familiar-official", 18870, "familiar-official", "FamiliarOfficial")
    assert (identity["android_app_id"], identity["windows_app_id"]) == ("app.familiar.android", "app.familiar.windows")
    assert (identity["updater_dir"], identity["ota_channel"]) == ("familiar-official-windows-updater", "official-zh")
    assert identity["display_name"] == identity["app_name"]


def test_identity_of_a_windows_only_profile_leaves_mac_fields_null():
    identity = compile_mod.identity_section(make_doc(
        windows={"zh": win_variant(product_name="Win Only", app_id="org.example.familiar.winonly")},
        pid="win-only",
    ))
    assert identity["variants"] == {"windows": ["zh"]}
    assert identity["bundle_id"] is None and identity["launchd_label"] is None and identity["support_dir"] is None
    assert identity["app_name"] == "Win Only" and identity["windows_app_id"] == "org.example.familiar.winonly"


@NEEDS_PRIVATE_PROFILES
def test_identity_of_parallel_profile_covers_mac_and_windows_and_leaves_android_null():
    identity = ident("parallel")
    assert identity["variants"] == {"mac": ["zh"], "windows": ["zh"]}
    assert (identity["app_name"], identity["bundle_id"], identity["launchd_label"]) == (
        "Familiar Parallel", "org.example.familiar.mac.par", "org.example.familiar.pam-par")
    assert (identity["data_dir"], identity["port"], identity["url_scheme"], identity["support_dir"]) == (
        ".pam-par", 18840, "familiar-par", "FamiliarPar")
    assert identity["windows_app_id"] == "org.example.familiar.par"
    assert identity["android_app_id"] is None


@NEEDS_PRIVATE_PROFILES
def test_unresolved_inject_is_kept_verbatim_not_invented():
    doc, missing = compile_mod.compile_profile("internal", None, check_only=True, allow_missing=True)
    identity = compile_mod.identity_section(doc)
    assert identity["bundle_id"] == "@inject:mac_gov_bundle_id"
    assert identity["android_app_id"] == "@inject:android_gov_app_id"
    rendered, _ = compile_mod.render(doc, missing)
    assert rendered["pending_inject"] == missing and "mac_gov_bundle_id" in missing
    assert rendered["identity"] == identity


# ── 2. 跨档唯一性 ───────────────────────────────────────────────────────────

def test_real_profiles_are_unique_and_the_unjudged_fields_are_named():
    """真实档之间没有冲突；internal 的身份字段没有覆盖层就判不了，必须出现在「未判定」里而不是被当成没冲突。"""
    report = compile_mod.check_identity_unique({pid: doc_of(pid) for pid in PROFILES})
    assert report["checked"] > 0 and not report["conflicts"]
    if PRIVATE_PROFILES:
        unjudged = " ".join(report["unchecked"])
        for field in ("mac.gov.bundle_id", "mac.gov.launchd_label", "windows.gov.app_id"):
            assert field in unjudged, report["unchecked"]


def test_official_profiles_use_the_documented_names_and_open_is_untouched():
    assert ident("official-cn")["app_name"] == "Familiar 正式版"
    assert ident("official-global")["app_name"] == "Familiar Official"
    assert ident("open")["app_name"] == "Familiar"                    # open 已装在 Familiar.app，改名会破升级路径
    if PRIVATE_PROFILES:
        assert ident("internal")["app_name"] == "Familiar 治理版"
        assert ident("parallel")["app_name"] == "Familiar Parallel"


def test_reverting_the_official_names_to_the_shared_one_goes_red():
    """M-04 的旧行为：official 档的 app 名与 open 档同一个值（"Familiar" / "Familiar Global"）。改回去就必须红。"""
    docs = {pid: doc_of(pid) for pid in PROFILES}
    docs["official-cn"]["mac"]["zh"]["app_name"] = "Familiar"
    docs["official-global"]["mac"]["en"]["app_name"] = "Familiar Global"
    with pytest.raises(compile_mod.ProfileError) as e:
        compile_mod.check_identity_unique(docs)
    assert "mac.app_name" in str(e.value) and "'Familiar'" in str(e.value)


@pytest.mark.parametrize("field,value", [
    ("app_name", "Same Name"),
    ("bundle_id", "app.same.mac"),
    ("launchd_label", "app.same.core"),
    ("data_dir", ".same"),
    ("url_scheme", "same"),
])
def test_mac_identity_collision_between_two_profiles_is_rejected(field, value):
    a = mac_variant(app_name="A", bundle_id="app.a.mac", launchd_label="app.a.core", data_dir=".a", url_scheme="a", port=19100)
    b = mac_variant(app_name="B", bundle_id="app.b.mac", launchd_label="app.b.core", data_dir=".b", url_scheme="b", port=19101)
    a[field] = b[field] = value
    with pytest.raises(compile_mod.ProfileError, match=rf"mac\.{field}"):
        compile_mod.check_identity_unique({"a": make_doc(mac={"zh": a}, pid="a"), "b": make_doc(mac={"zh": b}, pid="b")})


def test_windows_and_android_identity_collisions_are_rejected():
    win = {"zh": win_variant()}
    dup = {"zh": win_variant()}
    with pytest.raises(compile_mod.ProfileError, match=r"windows\.data_dir"):
        compile_mod.check_identity_unique({"a": make_doc(windows=win, pid="a"), "b": make_doc(windows=dup, pid="b")})
    upd = {"zh": win_variant(product_name="Q", app_id="app.q", data_dir=".q", port=19210, url_scheme="q")}
    with pytest.raises(compile_mod.ProfileError, match=r"windows\.updater_dir"):
        compile_mod.check_identity_unique({"a": make_doc(windows=win, pid="a"), "b": make_doc(windows=upd, pid="b")})
    andr = {"cn": {"app_id": "app.p", "label": "P", "url_scheme": "p", "site_host": "", "ota_channel": "cn"}}
    with pytest.raises(compile_mod.ProfileError, match=r"android\.cn\.app_id"):
        compile_mod.check_identity_unique({"a": make_doc(android=andr, pid="a"), "b": make_doc(android=copy.deepcopy(andr), pid="b")})


def test_the_same_name_in_different_variants_is_still_a_collision():
    """旧行为（rc=0）：a 的 zh 与 b 的 en 同名，被判成「不同安装位置」。变体不是安装位置，这就是抢同一个位置。"""
    a = make_doc(mac={"zh": mac_variant(app_name="Same", bundle_id="app.a.mac", launchd_label="app.a.core",
                                       data_dir=".a", url_scheme="a", port=19100)}, pid="a")
    b = make_doc(mac={"en": mac_variant(app_name="Same", bundle_id="app.b.mac", launchd_label="app.b.core",
                                       data_dir=".b", url_scheme="b", port=19101)}, pid="b")
    with pytest.raises(compile_mod.ProfileError) as e:
        compile_mod.check_identity_unique({"a": a, "b": b})
    assert "mac.app_name = 'Same'" in str(e.value)
    assert "a 的 mac.zh.app_name" in str(e.value) and "b 的 mac.en.app_name" in str(e.value)


def test_the_same_port_in_different_variants_is_still_a_collision():
    """端口是整机资源：a 的 zh 与 b 的 en 占同一个端口，两个档的核会互相 kill。"""
    a = make_doc(windows={"zh": win_variant(product_name="A", app_id="app.a", data_dir=".a", port=19300, url_scheme="a",
                                            updater_dir="a-updater")}, pid="a")
    b = make_doc(windows={"en": win_variant(product_name="B", app_id="app.b", data_dir=".b", port=19300, url_scheme="b",
                                            updater_dir="b-updater")}, pid="b")
    with pytest.raises(compile_mod.ProfileError, match=r"windows\.port = 19300"):
        compile_mod.check_identity_unique({"a": a, "b": b})


def test_two_variants_of_one_profile_with_the_same_name_are_rejected():
    """同 profile 两个变体同名但 bundle id 不同 = 两个独立 App 写进同一个产物路径（旧行为 rc=0）。"""
    docs = {pid: doc_of(pid) for pid in PROFILES}
    docs["official-cn"]["mac"]["en"] = dict(docs["official-cn"]["mac"]["zh"], bundle_id="app.familiar.mac.en", locale="en")
    with pytest.raises(compile_mod.ProfileError) as e:
        compile_mod.check_identity_unique(docs)
    assert "official-cn 的 mac.zh 与 mac.en 同名" in str(e.value)


def test_language_variants_of_one_product_may_share_a_name():
    """同一档的两个语言变体、同一个 bundle id（open 的 windows zh/en 是同一个安装包）不算冲突。"""
    docs = {"open": make_doc(windows={"zh": win_variant(), "en": win_variant()}, pid="open")}
    assert compile_mod.check_identity_unique(docs)["conflicts"] == []


def test_unresolved_inject_is_not_compared_but_reported_as_unjudged():
    a = make_doc(mac={"gov": mac_variant(bundle_id="@inject:mac_gov_bundle_id")}, pid="a")
    b = make_doc(mac={"gov": mac_variant(bundle_id="@inject:mac_gov_bundle_id", app_name="B", data_dir=".b",
                                        launchd_label="app.b.core", url_scheme="b", port=19101)}, pid="b")
    report = compile_mod.check_identity_unique({"a": a, "b": b})
    assert any("a 的 mac.gov.bundle_id" in line and "b 的 mac.gov.bundle_id" in line for line in [" ".join(report["unchecked"])])
    assert len(report["unchecked"]) == 2


def test_cross_profile_check_runs_only_with_all(monkeypatch):
    seen: list[list[str]] = []

    def fake_report(docs):
        seen.append(sorted(docs))
        return {"checked": 0, "unchecked": [], "conflicts": []}

    monkeypatch.setattr(compile_mod, "identity_report", fake_report)
    assert compile_mod.main(["--profile", "open", "--check", "--allow-missing-inject"]) == 0
    assert seen == []                                                 # 单档没有全集，不报跨档冲突
    assert compile_mod.main(["--check", "--all", "--allow-missing-inject"]) == 0
    assert seen == [sorted(compile_mod.profile_ids())]


# ── 3. @inject 未补全 fail-closed / 未判定与 --strict ────────────────────────

def test_check_without_overlay_fails_and_names_every_missing_key():
    r = cli("--check", "--all")
    assert r.returncode != 0
    wanted = [("official-cn", "android_cn_site_host"), ("official-global", "android_global_site_host")]
    if PRIVATE_PROFILES:
        wanted.append(("internal", "mac_gov_bundle_id"))
    for pid, keys in wanted:
        assert f"档 {pid} 有" in r.stderr and keys in r.stderr, r.stderr


def test_allow_missing_inject_is_the_only_escape_hatch():
    r = cli("--check", "--all", "--allow-missing-inject")
    assert r.returncode == 0, r.stderr
    # 结论行必须打印「已判定 / 未判定」：未判定不为 0 时 rc 仍是 0，但结论得看得见
    assert "唯一性：已判定" in r.stdout and "未判定 " in r.stdout, r.stdout
    if PRIVATE_PROFILES:
        # 「未判定 4 项」是私有树的事实（两档的身份字段没覆盖层就判不了、只能记未判定）；
        # 导出仓里这两档缺席，数字天然变小，所以只在私有树里钉死，导出仓只验结论行还在。
        assert "项，未判定 4 项（缺覆盖层的 @inject）" in r.stdout, r.stdout
        assert "未判定：internal 的 mac.gov.bundle_id（@inject:mac_gov_bundle_id）" in r.stdout, r.stdout


@NEEDS_PRIVATE_PROFILES
def test_strict_turns_unjudged_fields_into_a_failure():
    r = cli("--check", "--all", "--allow-missing-inject", "--strict")
    assert r.returncode != 0
    assert "唯一性：已判定" in r.stdout and "未判定 4 项" in r.stdout, r.stdout
    assert "--strict 下未判定项必须为 0" in r.stderr, r.stderr


def test_strict_passes_when_the_overlay_fills_every_identity_field():
    r = cli("--check", "--all", "--allow-missing-inject", "--strict", "--overlay", str(TEST_OVERLAY))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "未判定 0 项" in r.stdout and "未判定：" not in r.stdout, r.stdout


@NEEDS_PRIVATE_PROFILES
def test_overlay_filling_internal_with_the_official_values_goes_red(tmp_path):
    """覆盖层唯一会出错的方式：把 internal 的身份填成 official 的值。旧行为 --check --all 仍 rc=0。"""
    overlay = tmp_path / "overlay"
    (overlay / "profiles").mkdir(parents=True)
    shared = (TEST_OVERLAY / "profiles" / "inject.toml").read_text(encoding="utf-8")
    shared = (shared.replace('mac_gov_bundle_id = "org.example.pam.mac.gov"', 'mac_gov_bundle_id = "app.familiar.mac"')
                    .replace('mac_gov_launchd_label = "org.example.pam-gov"', 'mac_gov_launchd_label = "app.familiar.core"')
                    .replace('windows_gov_app_id = "org.example.familiar.gov"', 'windows_gov_app_id = "app.familiar.windows"'))
    (overlay / "profiles" / "inject.toml").write_text(shared, encoding="utf-8")
    r = cli("--check", "--all", "--allow-missing-inject", "--strict", "--overlay", str(overlay))
    assert r.returncode != 0, r.stdout + r.stderr
    assert "未判定 0 项" in r.stdout, r.stdout                  # 全补上了：红的原因只能是冲突
    for want in ("mac.bundle_id = 'app.familiar.mac'", "mac.launchd_label = 'app.familiar.core'",
                 "windows.app_id = 'app.familiar.windows'"):
        assert want in r.stderr, r.stderr


def test_single_profile_compile_still_fails_closed_without_overlay(tmp_path):
    r = cli("--profile", "official-cn", "--out", str(tmp_path / "out"))
    assert r.returncode != 0 and "没被覆盖层补全" in r.stderr
    assert not (tmp_path / "out" / "official-cn.json").exists()


# ── 4. 档集合来自 profiles/*.toml，不写死元组 ────────────────────────────────

def copy_profiles(tmp_path: Path, extra: str | None = None) -> Path:
    """把真实档目录拷到临时目录（可以多塞一个 extra.toml），返回新的 profiles 目录。"""
    d = tmp_path / "profiles"
    d.mkdir()
    for pid in compile_mod.profile_ids():
        (d / f"{pid}.toml").write_text((compile_mod.HERE / f"{pid}.toml").read_text(encoding="utf-8"), encoding="utf-8")
    if extra is not None:
        (d / "extra.toml").write_text(extra, encoding="utf-8")
    return d


def test_the_profile_set_is_the_sorted_stems_of_the_toml_files():
    assert compile_mod.profile_ids() == tuple(sorted(p.stem for p in (ROOT / "profiles").glob("*.toml")))
    # 公开三档一定在；internal / parallel 由私有覆盖层注入，导出仓里没有。除这两档以外多出来的新档仍要被认出来。
    assert {"open", "official-cn", "official-global"} <= set(compile_mod.profile_ids()) \
        <= {"open", "official-cn", "official-global", "internal", "parallel"}


def test_a_new_toml_is_recognised_by_check_all_without_touching_any_tuple(tmp_path, monkeypatch):
    """反例：往档目录塞一个 extra.toml（旧的硬编码元组会让 --check --all 全绿且根本不认识它）。"""
    if (ROOT / "profiles" / "parallel.toml").is_file():
        src = (ROOT / "profiles" / "parallel.toml").read_text(encoding="utf-8")
        extra = (src.replace('id = "parallel"', 'id = "extra"')
                    .replace("org.example.familiar.mac.par", "org.example.familiar.mac.x")
                    .replace("org.example.familiar.pam-par", "org.example.familiar.pam-x")
                    .replace("org.example.familiar.par", "org.example.familiar.x")
                    .replace("Familiar Parallel", "Familiar Extra")
                    .replace("FamiliarPar", "FamiliarExtra")
                    .replace("familiar-par", "familiar-x")
                    .replace(".pam-par", ".pam-x")
                    .replace("port = 18840", "port = 18841"))
        assert 'id = "extra"' in extra and "18841" in extra
    else:
        # 开源仓里没有并行版档：换 open 档当模板塞一个新档。这条要证的是「目录里多一个 toml 就被立刻认出来」，
        # 与模板取自哪一档无关（跨档冲突由下面 fake_report 抹掉，本来就不在这条的口径里）。
        src = (ROOT / "profiles" / "open.toml").read_text(encoding="utf-8")
        # [core] ota_channel = "src" 是 open 档专属（非 open 档用它就是错），换模板时一并改掉。
        extra = src.replace('id = "open"', 'id = "extra"').replace('ota_channel = "src"', 'ota_channel = "extra"')
        assert 'id = "extra"' in extra
    monkeypatch.setattr(compile_mod, "HERE", copy_profiles(tmp_path, extra))
    seen: list[list[str]] = []

    def fake_report(docs):
        seen.append(sorted(docs))
        return {"checked": 0, "unchecked": [], "conflicts": []}

    monkeypatch.setattr(compile_mod, "identity_report", fake_report)
    assert compile_mod.main(["--check", "--all", "--allow-missing-inject", "--quiet"]) == 0
    assert "extra" in seen[-1] and len(seen[-1]) == len(compile_mod.profile_ids())


# ── 5. 缺字段 / 缺变体报错，不返回空串 ───────────────────────────────────────

def run_profile_sh(tmp_path, payload: dict, dotted: str) -> subprocess.CompletedProcess:
    f = tmp_path / "open.json"
    f.write_text(json.dumps(payload), encoding="utf-8")
    script = f'source "{ROOT / "scripts" / "lib" / "profile.sh"}"\nfamiliar_profile_get {dotted}\n'
    return subprocess.run(["bash", "-c", script], cwd=ROOT, capture_output=True, text=True,
                          env={**os.environ, "FAMILIAR_PROFILE_JSON": str(f)})


def test_familiar_profile_get_errors_on_missing_field(tmp_path):
    r = run_profile_sh(tmp_path, {"id": "open", "mac": {"zh": {}}}, "mac.zh.bundle_id")
    assert r.returncode != 0 and r.stdout.strip() == ""
    assert "档里没有 mac.zh.bundle_id" in r.stderr


def test_familiar_profile_get_errors_on_missing_platform(tmp_path):
    r = run_profile_sh(tmp_path, {"id": "open", "mac": {"zh": {"bundle_id": "app.x"}}}, "windows.zh.app_id")
    assert r.returncode != 0 and "档里没有 windows.zh.app_id" in r.stderr


def test_familiar_profile_get_prints_the_value_it_has(tmp_path):
    r = run_profile_sh(tmp_path, {"id": "open", "mac": {"zh": {"bundle_id": "app.x"}}}, "mac.zh.bundle_id")
    assert r.returncode == 0 and r.stdout.strip() == "app.x"


def test_gov_build_always_passes_the_internal_profile():
    """治理版三端都必须显式 --profile internal：漏了就落 open 档，gov 变体在 open 档里不存在，治不了理版的身份也产不出来。"""
    if not (ROOT / "ops" / "gov_build.sh").is_file():
        pytest.skip("ops/gov_build.sh 私有发版脚本不在开源仓（私有覆盖层注入）")
    text = (ROOT / "ops" / "gov_build.sh").read_text(encoding="utf-8")
    for line in text.splitlines():
        if "--variant gov" in line and not line.lstrip().startswith("#"):
            assert "--profile internal" in line, line
    assert '"-PpamProfile=internal"' in text
