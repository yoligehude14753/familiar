# Android App Links 的验签文件与站点深链 scheme 都由配置档生成：assetlinks.json 必须列出每个公开档的 Android 包名，
# 且每个包名同时带当前签名（B5:F5…）与换签前的历史签名（D9:A5…）——旧版 APK 还要能验过，新版 APK 才能从旧签名升级。
# 站点页面不许再写 scheme 字面量。两处任何一处漂了（换包名 / 换档 / 换签名 / 有人把字面量写回页面），这里就红。
# 反例是用 --check 的真退出码做的：临时仓库里删掉官方包的条目，生成器必须返回 1，不是「读一遍代码觉得对」。
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GEN = ROOT / "ops" / "ci" / "gen_site_assets.py"
SIGNING = ROOT / "proto" / "android_signing.json"
SITE_AL = ROOT / "site" / "public" / ".well-known" / "assetlinks.json"
WEB_AL = ROOT / "web" / "public" / ".well-known" / "assetlinks.json"
IDENTITY_JS = ROOT / "site" / "public" / "_site" / "identity.js"
SITE_JS = ROOT / "site" / "public" / "_site" / "site.js"
PUBLIC_PROFILES = ("open", "official-cn", "official-global")
OFFICIAL_PKG = "app.familiar.android"   # official-cn 的包名：以前 assetlinks 里没有它，官方包点 https 链接验签失败
HINT = "改了 profiles/<档>.toml 或 proto/android_signing.json 之后要跑 python3 ops/ci/gen_site_assets.py 并提交三份生成物"

# 站点（site/）与生成器（ops/ci/gen_site_assets.py）都不进开源仓：本文件每一处断言都要么跑生成器、
# 要么读 site/public 下的生成物，两者缺席时整文件没有测的对象 —— 整模块跳过（私有树里照原样跑全部断言）。
if not GEN.is_file() or not SITE_AL.is_file():
    pytest.skip("站点生成器与 site/public 生成物不在开源仓（私有覆盖层注入）", allow_module_level=True)


def packages(path: Path) -> set[str]:
    return {e["target"]["package_name"] for e in json.loads(path.read_text(encoding="utf-8"))}


def identity_of(profile: str, out: Path) -> dict:
    """跑 compile.py 拿这一档的整份结果（identity 段 + android.<变体>.app_id）。"""
    r = subprocess.run([sys.executable, str(ROOT / "profiles" / "compile.py"), "--profile", profile,
                        "--allow-missing-inject", "--out", str(out), "--quiet"],
                       capture_output=True, text=True, encoding="utf-8", timeout=120, cwd=str(ROOT))
    assert r.returncode == 0, (r.stdout, r.stderr)
    return json.loads((out / f"{profile}.json").read_text(encoding="utf-8"))


def test_generator_check_passes_on_this_repo():
    """(a) 仓库里的三份生成物和配置档 + 签名一致。没有覆盖层的机器上也要能跑（公开档的身份是字面量）。"""
    r = subprocess.run([sys.executable, str(GEN), "--check"], capture_output=True, text=True, encoding="utf-8", timeout=180, cwd=str(ROOT))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "一致" in r.stdout


def make_root(tmp_path: Path) -> Path:
    """只装生成器的临时仓库：profiles 与 proto 拷一份（可以往里改档 / 改签名试反例），core 软链回真仓库（只读），
    三份生成物拷成真文件（好改）。"""
    root = tmp_path / "repo"
    for d in ("ops/ci", "site/public/.well-known", "site/public/_site", "web/public/.well-known", "proto"):
        (root / d).mkdir(parents=True, exist_ok=True)
    shutil.copy2(GEN, root / "ops/ci/gen_site_assets.py")
    shutil.copytree(ROOT / "profiles", root / "profiles", ignore=shutil.ignore_patterns("out", "__pycache__"))
    shutil.copy2(SIGNING, root / "proto/android_signing.json")
    os.symlink(ROOT / "core", root / "core", target_is_directory=True)
    for p in (SITE_AL, WEB_AL, IDENTITY_JS):
        shutil.copy2(p, root / p.relative_to(ROOT))
    return root


def check_in(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "ops/ci/gen_site_assets.py"), "--check"],
                          capture_output=True, text=True, encoding="utf-8", timeout=180, cwd=str(root))


def generate_in(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "ops/ci/gen_site_assets.py")],
                          capture_output=True, text=True, encoding="utf-8", timeout=180, cwd=str(root))


def signing_doc() -> dict:
    return json.loads(SIGNING.read_text(encoding="utf-8"))


def write_signing(root: Path, **overrides) -> None:
    """改临时仓库里的签名事实；只动那份拷贝，不碰真仓库的 proto/android_signing.json。"""
    doc = signing_doc()
    doc.update(overrides)
    (root / "proto" / "android_signing.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def test_every_package_has_current_and_previous_fingerprints():
    """每个公开包都要同时列当前 B5:F5… 与历史 D9:A5…：旧版 APK 升级后验签不断，新版 APK 也能验签。"""
    doc = signing_doc()
    current = doc["sha256_cert_fingerprints"]
    previous = doc["previous_sha256_cert_fingerprints"]
    assert len(current) == 1 and current[0].startswith("B5:F5:"), current
    assert len(previous) == 1 and previous[0].startswith("D9:A5:"), previous
    wanted = current + previous
    assert len(set(wanted)) == 2, wanted
    for path in (SITE_AL, WEB_AL):
        entries = json.loads(path.read_text(encoding="utf-8"))
        assert entries
        for entry in entries:
            got = entry["target"]["sha256_cert_fingerprints"]
            assert got == wanted, f"{entry['target']['package_name']} 的指纹 {got} != {wanted}（{path}）"


def test_generator_merges_current_and_previous_fingerprints(tmp_path):
    """生成器对每个包写「当前指纹 + 历史指纹」，不是只写当前那一组。"""
    root = make_root(tmp_path)
    r = generate_in(root)
    assert r.returncode == 0, (r.stdout, r.stderr)
    doc = signing_doc()
    wanted = doc["sha256_cert_fingerprints"] + doc["previous_sha256_cert_fingerprints"]
    for rel in (SITE_AL, WEB_AL):
        for entry in json.loads((root / rel.relative_to(ROOT)).read_text(encoding="utf-8")):
            assert entry["target"]["sha256_cert_fingerprints"] == wanted


def test_generator_requires_previous_fingerprint_array(tmp_path):
    """历史指纹数组缺失就是不变量坏了：退出 2，不拿只含当前的列表兜底，也不写半份生成物。"""
    root = make_root(tmp_path)
    target = root / SITE_AL.relative_to(ROOT)
    before = target.read_bytes()
    doc = signing_doc()
    doc.pop("previous_sha256_cert_fingerprints")
    (root / "proto" / "android_signing.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    r = generate_in(root)
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert "previous_sha256_cert_fingerprints" in r.stderr
    assert target.read_bytes() == before


def test_generator_rejects_malformed_previous_fingerprint(tmp_path):
    """历史指纹也要和当前指纹一样校验格式：坏值退出 2，不静默丢掉。"""
    root = make_root(tmp_path)
    write_signing(root, previous_sha256_cert_fingerprints=["D9:A5"])
    r = generate_in(root)
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert "previous_sha256_cert_fingerprints" in r.stderr
    assert "SHA-256" in r.stderr


def test_generator_dedupes_each_fingerprint_array(tmp_path):
    """两个数组各自去重，合并时也不重复：重复项不会把同一个指纹写两遍。"""
    root = make_root(tmp_path)
    doc = signing_doc()
    current = doc["sha256_cert_fingerprints"][0]
    previous = doc["previous_sha256_cert_fingerprints"][0]
    write_signing(root,
                  sha256_cert_fingerprints=[current, current],
                  previous_sha256_cert_fingerprints=[previous, previous, current])
    r = generate_in(root)
    assert r.returncode == 0, (r.stdout, r.stderr)
    for rel in (SITE_AL, WEB_AL):
        for entry in json.loads((root / rel.relative_to(ROOT)).read_text(encoding="utf-8")):
            assert entry["target"]["sha256_cert_fingerprints"] == [current, previous]


def test_check_goes_red_when_official_package_is_missing(tmp_path):
    """(b) 从 assetlinks 里删掉官方包 → --check 必须非 0（M-07 的那个失效模式，现在由结构拦住）。"""
    root = make_root(tmp_path)
    ok = check_in(root)
    assert ok.returncode == 0, (ok.stdout, ok.stderr)
    target = root / SITE_AL.relative_to(ROOT)
    entries = json.loads(target.read_text(encoding="utf-8"))
    kept = [e for e in entries if e["target"]["package_name"] != OFFICIAL_PKG]
    assert len(kept) == len(entries) - 1, "当前 assetlinks 里没有官方包，反例构造不出来"
    target.write_text(json.dumps(kept, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    bad = check_in(root)
    assert bad.returncode == 1, (bad.stdout, bad.stderr)
    assert "site/public/.well-known/assetlinks.json" in bad.stdout + bad.stderr


def test_check_goes_red_when_one_copy_drifts(tmp_path):
    """web 那份和站点那份是同一份内容：只改一边也红（两份都会被部署到同一个主机名）。"""
    root = make_root(tmp_path)
    target = root / WEB_AL.relative_to(ROOT)
    target.write_text(target.read_text(encoding="utf-8").replace(OFFICIAL_PKG, "app.example.other"), encoding="utf-8")
    bad = check_in(root)
    assert bad.returncode == 1, (bad.stdout, bad.stderr)


def test_every_public_profile_android_app_id_is_in_assetlinks(tmp_path):
    """(c) 反查：profiles 的 identity 段里每个公开档的 Android 包名，都必须出现在两份 assetlinks 里。"""
    site, web = packages(SITE_AL), packages(WEB_AL)
    assert site == web, HINT
    seen = 0
    for profile in PUBLIC_PROFILES:
        data = identity_of(profile, tmp_path / f"out-{profile}")
        variants = data["identity"]["variants"]["android"]
        assert variants, f"{profile}: 公开档必须有 Android 变体"
        for v in variants:
            app_id = data["android"][v]["app_id"]
            assert not app_id.startswith("@inject:"), f"{profile}.android.{v}: 还没补全"
            assert app_id in site, f"{profile}.android.{v} = {app_id} 不在 assetlinks 里（官方包点链接就会退回浏览器）"
            seen += 1
    assert seen >= 4, seen   # open cn/global + official-cn + official-global


def test_identity_js_schemes_come_from_profiles(tmp_path):
    """identity.js 的 scheme 就是各公开档的 identity.url_scheme，default 是 open 档：站点不再有第二份 scheme 表。"""
    text = IDENTITY_JS.read_text(encoding="utf-8")
    head = "window.FAMILIAR_IDENTITY = "
    assert text.count(head) == 1, HINT
    body = text.split(head, 1)[1].rstrip()
    ident = json.loads(body[: body.rindex("}") + 1])
    want = {"open": identity_of("open", tmp_path / "i-open")["identity"]["url_scheme"],
            "official": identity_of("official-cn", tmp_path / "i-official")["identity"]["url_scheme"],
            "officialGlobal": identity_of("official-global", tmp_path / "i-global")["identity"]["url_scheme"]}
    assert ident["schemes"] == want, HINT
    assert ident["default"] == want["open"]


def test_site_js_has_no_scheme_literal():
    """(d) 站点脚本里不再出现 `<scheme>://` 字面量，只从 window.FAMILIAR_IDENTITY 取。"""
    text = SITE_JS.read_text(encoding="utf-8")
    ident = json.loads(IDENTITY_JS.read_text(encoding="utf-8").split("window.FAMILIAR_IDENTITY = ", 1)[1])
    for scheme in ident["schemes"].values():
        assert f"{scheme}://" not in text, f"site.js 里还有 {scheme}:// 字面量：scheme 只能来自 _site/identity.js"
    assert "FAMILIAR_IDENTITY" in text, "site.js 没读 window.FAMILIAR_IDENTITY"


def test_a_profile_outside_the_public_whitelist_is_reported_but_not_published(tmp_path):
    """档集合是 profiles/*.toml（新档自动进集合），公开文件只列白名单里的档：白名单外的档给一行告警，不进 assetlinks。"""
    root = make_root(tmp_path)
    src = (root / "profiles" / "parallel.toml").read_text(encoding="utf-8")
    (root / "profiles" / "extra.toml").write_text(src.replace('id = "parallel"', 'id = "extra"'), encoding="utf-8")
    r = check_in(root)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "告警" in r.stderr and "extra" in r.stderr, r.stderr
    assert "internal" in r.stderr and "parallel" in r.stderr, r.stderr
    published = packages(root / SITE_AL.relative_to(ROOT))
    assert published == packages(SITE_AL), "白名单外的档不该改变公开的 assetlinks"
