"""ops/attach_cn_mirrors.py 单测：中文渠道按同 SHA-256 精确挂接魔搭 OTA 镜像，缺失/null/SHA 不符/非法地址一律清旧且不误挂。"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "ops" / "attach_cn_mirrors.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("attach_cn_mirrors", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sample():
    sha_mac = "9" * 64
    sha_win = "f" * 64
    sha_and = "7" * 64
    sha_en = "a" * 64
    manifest = {
        "macos-zh": {"version": "0.6.4.3+522640", "build": 522640, "file": "macos-zh.zip", "sha256": sha_mac, "size": 100},
        "macos-en": {"version": "0.6.4.3+522640", "build": 522640, "file": "macos-en.zip", "sha256": sha_en, "size": 100},
        "windows-zh": {"version": "0.6.4.3+522640", "build": 522640, "file": "windows-zh.exe", "sha256": sha_win, "size": 200},
        "windows-en": {"version": "0.6.4.3+522640", "build": 522640, "file": "windows-en.exe", "sha256": sha_en, "size": 200},
        "android-cn": {"version": "0.6.4.3+522640", "build": 522640, "file": "android-cn.apk", "sha256": sha_and, "size": 50},
        "android-global": {"version": "0.6.4.3+522640", "build": 522640, "file": "android-global.apk", "sha256": sha_en, "size": 50},
        "core-src": {"version": "0.6.4.3+522640", "build": 522640, "file": "core-src.zip", "sha256": sha_en, "size": 10},
    }
    dl = {
        "mac": {
            "zh": {
                "sha256": sha_mac,
                "cn_url": "https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=stable%2Fmacos-zh.zip",
            },
            "en": {
                "sha256": sha_en,
                "cn_url": "https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=stable%2Fmacos-en.zip",
            },
        },
        "windows": {
            "zh": {
                "sha256": sha_win,
                "cn_url": "https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=stable%2Fwindows-zh.exe",
            },
            "en": {
                "sha256": sha_en,
                "cn_url": "https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=stable%2Fwindows-en.exe",
            },
        },
        "android": {
            "cn": {
                "sha256": sha_and,
                "cn_url": "https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=stable%2Fandroid-cn.apk",
            },
            "global": {
                "sha256": sha_en,
                "cn_url": "https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=stable%2Fandroid-global.apk",
            },
        },
    }
    return manifest, dl


def test_attach_cn_mirrors_happy_path_and_exclusions():
    mod = _load_mod()
    manifest, dl = _sample()
    out = mod.attach_cn_mirrors(manifest, dl, "https://site.example/")
    assert out["macos-zh"]["mirror"] == dl["mac"]["zh"]["cn_url"]
    assert "cn_url" not in out["macos-zh"]
    assert out["android-cn"]["mirror"] == dl["android"]["cn"]["cn_url"]
    assert "cn_url" not in out["android-cn"]
    assert out["windows-zh"]["mirror"] == f"https://site.example/v1/app/cn/{'f' * 16}/windows-zh.exe"
    assert out["windows-zh"]["cn_url"] == dl["windows"]["zh"]["cn_url"]
    for untouched in ("macos-en", "windows-en", "android-global", "core-src"):
        assert "mirror" not in out[untouched] and "cn_url" not in out[untouched], untouched


def test_attach_cn_mirrors_clears_stale_when_channel_missing_null_or_sha_mismatch():
    mod = _load_mod()
    manifest, dl = _sample()
    # 先正常挂上镜像
    attached = mod.attach_cn_mirrors(manifest, dl, "https://site.example")
    assert attached["windows-zh"]["mirror"] and attached["windows-zh"]["cn_url"]
    assert attached["macos-zh"]["mirror"] and attached["android-cn"]["mirror"]
    # 模拟发布中间态：windows.zh 为 null、mac 整组缺失、android.cn SHA 不符 → 必须彻底清掉旧 mirror / cn_url
    attached["windows-zh"]["sha256"] = "1" * 64
    attached["macos-zh"]["sha256"] = "2" * 64
    attached["android-cn"]["sha256"] = "3" * 64
    dl["windows"]["zh"] = None
    del dl["mac"]
    out = mod.attach_cn_mirrors(attached, dl, "https://site.example")
    for k in ("windows-zh", "macos-zh", "android-cn"):
        assert "mirror" not in out[k] and "cn_url" not in out[k], k


def test_attach_cn_mirrors_rejects_invalid_urls_and_reads_env_or_config_table(monkeypatch):
    mod = _load_mod()
    manifest, dl = _sample()
    # 默认站点来自 config_table.json，且可被 PAM_SITE_URL 覆盖，脚本源码不硬编码官方域名
    assert mod.default_site_url().startswith("https://")
    monkeypatch.setenv("PAM_SITE_URL", "https://custom.example/")
    assert mod.default_site_url() == "https://custom.example"
    out_env = mod.attach_cn_mirrors(manifest, dl)
    assert out_env["windows-zh"]["mirror"] == f"https://custom.example/v1/app/cn/{'f' * 16}/windows-zh.exe"
    # 畸形/跨文件/非 ASCII/反斜杠 cn_url → 不挂
    dl["mac"]["zh"]["cn_url"] = "https://www.modelscope.cn:443/api/v1/datasets/a/b/repo?FilePath=stable%2Fmacos-zh.zip"
    dl["android"]["cn"]["cn_url"] = "https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=中文/android-cn.apk"
    dl["windows"]["zh"]["cn_url"] = "https://www.modelscope.cn/api/v1/datasets/a/b\\repo?FilePath=stable%2Fwindows-zh.exe"
    out = mod.attach_cn_mirrors(manifest, dl, "https://site.example")
    for k in ("windows-zh", "macos-zh", "android-cn"):
        assert "mirror" not in out[k] and "cn_url" not in out[k], k


def test_attach_cn_mirrors_seed_aliases_and_no_unverified_dist_source():
    mod = _load_mod()
    manifest, dl = _sample()
    # dl.json 使用 publish_public.sh 首装文件名别名（同 64 位 SHA-256）时可正常挂接，跨渠道英文名仍拒绝
    dl["mac"]["zh"]["cn_url"] = "https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=stable%2Ffamiliar-mac.zip"
    dl["android"]["cn"]["cn_url"] = "https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=stable%2Ffamiliar-android.apk"
    out = mod.attach_cn_mirrors(manifest, dl, "https://site.example")
    assert out["macos-zh"]["mirror"] == dl["mac"]["zh"]["cn_url"]
    assert out["android-cn"]["mirror"] == dl["android"]["cn"]["cn_url"]
    assert out["windows-zh"]["mirror"] == f"https://site.example/v1/app/cn/{'f' * 16}/windows-zh.exe"


def test_attach_cn_mirrors_cli_write_and_release_wiring(tmp_path):
    manifest, dl = _sample()
    mf = tmp_path / "ota-manifest.json"
    df = tmp_path / "dl.json"
    mf.write_text(json.dumps(manifest), encoding="utf-8")
    df.write_text(json.dumps(dl), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPT), "--manifest", str(mf), "--dl-json", str(df), "--site", "https://site.example", "--write"],
                       capture_output=True, text=True, check=True)
    assert r.stdout == ""
    saved = json.loads(mf.read_text(encoding="utf-8"))
    assert saved["windows-zh"]["mirror"] == f"https://site.example/v1/app/cn/{'f' * 16}/windows-zh.exe"
    assert saved["macos-zh"]["mirror"] == dl["mac"]["zh"]["cn_url"]
    assert saved["android-cn"]["mirror"] == dl["android"]["cn"]["cn_url"]
    # 仓内两条正式发版入口都只信已核验 dl.json（含站点刷新后二次挂接、支持默认主机解析与 PAM_REMOTE_HOME），
    # 且 release_now.sh 用 urlsplit().path.startswith("/v1/app/i/") 判定旧静态镜像，不误命中魔搭 FilePath
    ota_sh = (ROOT / "ops" / "release_ota.sh").read_text(encoding="utf-8")
    now_sh = (ROOT / "ops" / "release" / "tools" / "release_now.sh").read_text(encoding="utf-8")
    assert ota_sh.count("attach_cn_mirrors.py") >= 2
    assert "HA_FIRST_HOST" in ota_sh and "PAM_REMOTE_HOME" in ota_sh
    assert now_sh.count("attach_cn_mirrors.py") >= 2 and "~/.pam/dist/ota-manifest.json" in now_sh
    assert 'urlsplit(v["mirror"]).path.startswith("/v1/app/i/")' in now_sh and "except ValueError:" in now_sh
    # 验证 urlsplit 判据不会把自定义目录含 /v1/app/i/ 的魔搭直链误判为旧静态镜像
    from urllib.parse import urlsplit
    ms_tricky = "https://www.modelscope.cn/api/v1/datasets/a/b/repo?Revision=master&FilePath=stable%2Fv1%2Fapp%2Fi%2Fandroid-cn.apk"
    assert not urlsplit(ms_tricky).path.startswith("/v1/app/i/")
    assert urlsplit("http://59.110.42.197:28811/v1/app/i/0123456789abcdef/android-cn.apk").path.startswith("/v1/app/i/")

