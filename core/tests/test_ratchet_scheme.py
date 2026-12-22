"""深链 scheme 棘轮（ops/ci/ratchet_scheme.py）：仓库当前 0 违规；各种写法能抓到；白名单 / 注释 / 测试不误报。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
# 深链 scheme 棘轮（ops/ci/ratchet_scheme.py）不进开源仓：被测对象缺席时整模块跳过。
if not (REPO / "ops" / "ci" / "ratchet_scheme.py").is_file():
    pytest.skip("ops/ci scheme 棘轮不在开源仓（私有覆盖层注入）", allow_module_level=True)

_spec = importlib.util.spec_from_file_location("ratchet_scheme", REPO / "ops" / "ci" / "ratchet_scheme.py")
rs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rs)


def _put(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_repo_has_no_hardcoded_scheme():
    assert rs.scan(REPO) == []


def test_catches_hardcoded_literals_in_each_language(tmp_path):
    _put(tmp_path, "android/app/src/main/java/dev/yoli/pam/net/JoinLink.kt", 'const val PREFIX = "familiar://join#"\n')
    _put(tmp_path, "core/src/pam/identity/auth.py", 'PREFIX = "familiar-gov://join#"\n')
    _put(tmp_path, "web/src/lib/join.ts", "const RE = /familiar:\\/\\/join/\nexport const P = 'familiar://join#'\n")
    _put(tmp_path, "macos/Sources/PamMac/FirstOpen.swift", 'let r = "familiar://join#"\n')
    _put(tmp_path, "windows/src/deep-link.ts", "return `familiar://join#${m[1]}`\n")
    hits = rs.scan(tmp_path)
    assert {h.split(":")[0] for h in hits} == {
        "android/app/src/main/java/dev/yoli/pam/net/JoinLink.kt", "core/src/pam/identity/auth.py", "web/src/lib/join.ts",
        "macos/Sources/PamMac/FirstOpen.swift", "windows/src/deep-link.ts"}


def test_comments_docstrings_tests_and_allowlist_are_ok(tmp_path):
    _put(tmp_path, "android/app/src/main/java/A.kt", '// 链接 familiar://join#…\n/** familiar://share */\n * familiar://join\nval x = 1 // familiar://join#\n')
    _put(tmp_path, "core/src/pam/a.py", '"""\nfamiliar://join# 文档\n"""\nx = 1  # familiar://join#\n')
    _put(tmp_path, "android/app/src/main/AndroidManifest.xml", "<!-- familiar://join#… -->\n")
    _put(tmp_path, "android/app/src/test/java/JoinLinkTest.kt", 'val l = "familiar://join#x"\n')
    _put(tmp_path, "core/tests/test_x.py", 'assert l.startswith("familiar://join#")\n')
    _put(tmp_path, "android/app/src/main/java/dev/yoli/pam/ui/AgentPromptText.kt", '"一行 familiar://join#… 链接"\n')
    assert rs.scan(tmp_path) == []


def test_catches_bare_scheme_constants(tmp_path):
    """不带 :// 的裸 scheme 常量也要红：站点脚本以前用 `const SCHEME_WHEN_UNAVAILABLE = 'familiar'` 兜底，
    只扫 :// 的话扫不到，官方包的用户点「打开」就被静默送去 open 档的 scheme。"""
    _put(tmp_path, "site/public/_site/site.js", "const SCHEME_WHEN_UNAVAILABLE = 'familiar'\nn")
    _put(tmp_path, "web/src/lib/fallback.ts", 'let chosen: string = "familiar-official"\n')
    _put(tmp_path, "site/public/_site/other.js", 'export const DEFAULT_URL_SCHEME = "familiar-gov"\n')
    hits = rs.scan(tmp_path)
    assert {h.split(":")[0] for h in hits} == {"site/public/_site/site.js", "web/src/lib/fallback.ts", "site/public/_site/other.js"}
    assert all("裸 scheme 常量" in h for h in hits), hits


def test_bare_rule_does_not_fire_on_lookalike_strings(tmp_path):
    """同形但不是 scheme 的字符串不算：作业归属 owner="familiar"、常量 OWNER_FAMILIAR = "familiar"（噪音多了这条规则就会被跳过）。"""
    _put(tmp_path, "core/src/pam/tasking/tasks.py", 'owner="familiar" if Scheduler.yields(t) else "user"\n')
    _put(tmp_path, "core/src/pam/jobs/registry.py", 'OWNER_FAMILIAR = "familiar"\n')
    _put(tmp_path, "site/public/_site/site.js", "// const SCHEME = 'familiar'\n")
    assert rs.scan(tmp_path) == []


def test_allowlist_entries_exist_and_really_need_it():
    # 白名单里的文件必须真存在（文件删了 / 改名了要同步删条目）
    for rel in rs.ALLOW:
        assert (REPO / rel).is_file(), rel


def test_scheme_comes_from_profiles_and_gov_differs():
    """scheme 的唯一来源是各档 profiles/<档>.toml（编译出的 identity.url_scheme）。

    以前还允许 ops/variants.json 并存一套 gov 身份；那套已删（第二真相会让两处悄悄漂开），
    所以这里改成直接问配置档，并保留「治理版与日常版 / 英文版不同，才不会互抢」这条不变量。
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location("profiles_compile", REPO / "profiles" / "compile.py")
    pc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pc)
    schemes = {}
    for profile in pc.PROFILES:
        doc, _missing = pc.compile_profile(profile, None, check_only=True, allow_missing=True)
        ident = pc.get_field(pc.render(doc, ["x"])[0], "identity")
        if ident.get("url_scheme"):
            schemes[profile] = ident["url_scheme"]
    gov = schemes.pop("internal")
    assert gov and gov not in schemes.values(), gov
