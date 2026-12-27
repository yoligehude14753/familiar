"""品牌门禁（ops/ci/check_brand.py）的反例测试：每一类绕过都必须让检查器红。

为什么用 subprocess 而不是 import：门禁的唯一契约是退出码（0 干净 / 1 有残留 / 2 异常），
import 进来测函数测不到这条契约。

为什么用例里不写死旧名：旧名只在 core/src/pam/data/pre_rename_identity.json 这一张数据表里，
别名只在 ops/ci/brand_aliases.json 里，本文件从这两处读。改名再发生时，测试跟着数据表走，
不会变成第二份真相。

覆盖的绕过：二进制 / 路径名 / 未跟踪 / 白名单外新文件 / 百分号编码 / 全角与同形字 / 混合大小写 /
别名 / 白名单腐化 —— 还有后续补的三类：扫工作区而不扫被推的提交、数字编码（0x… / 十进制码点）、
编码上限触顶时静默 break、子模块内容免检、白名单目录整棵洗白。
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / "ops/ci"
GATE = CI / "check_brand.py"
SHELL_ENTRY = CI / "check_brand.sh"
LEGACY_TABLE = ROOT / "core/src/pam/data/pre_rename_identity.json"
ALIASES_TABLE = CI / "brand_aliases.json"
WHITELIST_TABLE = CI / "brand_whitelist.json"

# 品牌门禁本体（ops/ci/check_brand.py + 两张表）不进开源仓：这里验的是门禁的退出码契约，没有门禁就没有被测对象。
if not GATE.is_file() or not ALIASES_TABLE.is_file():
    pytest.skip("ops/ci 品牌门禁不在开源仓（私有覆盖层注入）", allow_module_level=True)

OLD = json.loads(LEGACY_TABLE.read_text(encoding="utf-8"))["env_files"][0].split(".")[0]
ALIAS = json.loads(ALIASES_TABLE.read_text(encoding="utf-8"))["aliases"][0]["text"]

# 白名单的冻结集合：多一条少一条都必须让 test_whitelist_set_is_frozen 红。
EXPECTED_WHITELIST = {
    ".kiro/**",
    "CHANGELOG.md",
    "cli/data/uninstall-manifest.json",
    "core/src/pam/data/pre_rename_identity.json",
    "core/src/pam/data/uninstall_manifest.json",
    "docs/archive/**",
    "docs/reports/**",
    "ops/ci/brand_aliases.json",
    "ops/ci/brand_whitelist.json",
    "ops/ci/check_brand.py",
    "ops/rename_rollback.sh",
    "proto/codes_vectors.json",
    "relay/share/codes.generated.js",
    "relay/share/wrangler.legacy.jsonc",
    "site/public/_site/codes.generated.js",
    "third_party/**",
    "web/src/lib/codes.generated.ts",
    # 三端手写实现：剪贴板 / 深链要在 Core 连上之前就解析出算力链接，随包发布读不到身份表，
    # 历史口令前缀只能各写一次（ShareScreens.kt 的 ShareCode.HISTORIC_PREFIXES、FirstOpen.swift 的
    # historicPrefixes、share-code.ts 的 HISTORIC_PREFIXES）。只做「输入宽容、输出规范」。
    "android/app/src/main/java/dev/yoli/pam/ui/ShareScreens.kt",
    "macos/Sources/PamMac/FirstOpen.swift",
    "windows/src/share-code.ts",
}

# fixture 仓库里的白名单：检查器自身与别名表必须列进去（它们本来就写着旧名/别名原文），
# 其余用例在此基础上加/减。
BASE_WHITELIST = [
    {"path": "CHANGELOG.md", "reason": "fixture 里的历史文件"},
    {"path": "ops/ci/check_brand.py", "reason": "检查器自身写着模式"},
    {"path": "ops/ci/brand_aliases.json", "reason": "别名表自身必须有别名原文"},
]


def whitelist_with(*extra: dict) -> dict:
    return {"schema": 1, "whitelist": [*BASE_WHITELIST, *extra]}


DEFAULT_FILES = {
    "CHANGELOG.md": "发布历史：0.5.1 之前叫另一个名字，这里如实记录。\n",
    "core/main.py": "print('hello')\n",
}


def _clean_env() -> dict[str, str]:
    """git 钩子里跑 pytest 时会带 GIT_DIR / GIT_INDEX_FILE，临时仓库会写进真仓库。"""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=_clean_env())


def _write(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


def make_repo(
    tmp_path: Path,
    files: dict[str, str | bytes] | None = None,
    *,
    whitelist: dict | None = None,
    baseline: dict | None = None,
    commit: bool = True,
) -> Path:
    repo = tmp_path / "repo"
    if repo.exists():
        shutil.rmtree(repo)
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "gate@example.invalid")
    _git(repo, "config", "user.name", "gate")
    (repo / "ops/ci").mkdir(parents=True)
    shutil.copy2(GATE, repo / "ops/ci/check_brand.py")
    shutil.copy2(SHELL_ENTRY, repo / "ops/ci/check_brand.sh")
    _write(repo / "ops/ci/brand_aliases.json", json.dumps({"schema": 1, "aliases": [{"text": ALIAS, "reason": "别名表（fixture）"}]}, ensure_ascii=False))
    _write(
        repo / "ops/ci/brand_whitelist.json",
        json.dumps(
            whitelist if whitelist is not None else whitelist_with(),
            ensure_ascii=False,
        ),
    )
    _write(repo / "ops/ci/brand_binary_baseline.json", json.dumps(baseline if baseline is not None else {"schema": 1, "binary": {}, "alias": {}}, ensure_ascii=False))
    for name, content in (DEFAULT_FILES if files is None else files).items():
        _write(repo / name, content)
    if commit:
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "fixture")
    return repo


def run_gate(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(repo / "ops/ci/check_brand.py"), *args],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=300,
        env=_clean_env(),
    )


def output(proc: subprocess.CompletedProcess[str]) -> str:
    return proc.stdout + proc.stderr


# ------------------------------------------------------------------ 反例：9 类绕过


def test_bypass_1_binary_with_old_name(tmp_path):
    """1. 二进制里写旧名：老脚本的 awk 把 "binary file matches" 整行丢掉，等于放行。"""
    payload = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIDAT" + OLD.upper().encode() + b"\x00" * 24
    repo = make_repo(tmp_path, {**DEFAULT_FILES, "assets/logo.png": payload})
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    assert "assets/logo.png" in output(proc)
    # 新增的二进制不许靠 --update 洗掉基线
    before = (repo / "ops/ci/brand_binary_baseline.json").read_text(encoding="utf-8")
    proc = run_gate(repo, "--update")
    assert proc.returncode == 1, output(proc)
    assert (repo / "ops/ci/brand_binary_baseline.json").read_text(encoding="utf-8") == before


def test_bypass_2_old_name_in_filename(tmp_path):
    """2. 旧名只在文件名/路径里，内容干净：老脚本只查内容，整类漏检。"""
    repo = make_repo(tmp_path, {**DEFAULT_FILES, f"docs/{OLD}_map.md": "见附录。\n"})
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    assert "路径名" in output(proc)


def test_bypass_3_untracked_old_name_two_states(tmp_path):
    """3. 旧名只在未跟踪文件里：--tracked 不红、--all 必须报出来（两态各一例）。"""
    repo = make_repo(tmp_path)
    _write(repo / "eval/wip.md", f"这里还写着 {OLD}。\n")

    tracked = run_gate(repo)
    assert tracked.returncode == 0, output(tracked)

    every = run_gate(repo, "--all")
    assert every.returncode == 0, output(every)
    assert "eval/wip.md" in output(every)


def test_bypass_4_new_file_outside_whitelist(tmp_path):
    """4. 白名单目录外的新文件带旧名：白名单从"目录前缀"改成精确路径后，这类必须红。"""
    repo = make_repo(tmp_path, {**DEFAULT_FILES, "core/new_module.py": f"CONST = '{OLD}'\n"})
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    assert "core/new_module.py" in output(proc)


def test_bypass_5_percent_encoded_variant(tmp_path):
    """5. 百分号编码：首字母写成 %xx 之后，老脚本只认三种 ASCII 写法，整类漏检。"""
    encoded = "%" + format(ord(OLD[0]), "02x") + OLD[1:]
    repo = make_repo(tmp_path, {**DEFAULT_FILES, "web/link.md": f"https://example.invalid/{encoded}\n"})
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    assert "encoded" in output(proc)


def test_bypass_6_fullwidth_and_cyrillic_variants(tmp_path):
    """6. 全角与西里尔同形字：NFKC/同形字归一化之前，两种写法都能混过去。"""
    fullwidth = chr(ord(OLD[0].lower()) + 0xFEE0) + OLD[1:]
    cyrillic = {"p": "\u0440", "u": "\u0443", "s": "\u0455", "e": "\u0435"}[OLD[0]] + OLD[1:]
    repo = make_repo(
        tmp_path,
        {**DEFAULT_FILES, "site/fullwidth.md": f"页面：{fullwidth}\n", "site/cyrillic.md": f"页面：{cyrillic}\n"},
    )
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    assert "site/fullwidth.md" in output(proc) and "site/cyrillic.md" in output(proc)


def test_bypass_7_mixed_case(tmp_path):
    """7. 混合大小写：老脚本写死三种大小写形态，交替大小写的写法不是其中任何一种。"""
    mixed = "".join(ch.upper() if index % 2 == 0 else ch for index, ch in enumerate(OLD))
    repo = make_repo(tmp_path, {**DEFAULT_FILES, "macos/Info.plist": f"<string>{mixed}</string>\n"})
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    assert "macos/Info.plist" in output(proc)


def test_bypass_8_alias(tmp_path):
    """8. 别名（昵称候选表里的旧品牌联想）：不是 ASCII 写法，正则永远抓不到。"""
    repo = make_repo(tmp_path, {**DEFAULT_FILES, "core/naming.py": f'CANDIDATES = ["Familiar", "{ALIAS}"]\n'})
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    assert "core/naming.py" in output(proc)


def test_bypass_9_whitelist_widening_and_rot(tmp_path):
    """9. 白名单被扩大/腐化：集合不等于预期、裸目录、缺 reason、指向已删文件，四种都必须红。"""
    # (a) 白名单集合被悄悄扩大 —— 冻结集合断言
    payload = json.loads(run_gate(ROOT, "--list-whitelist").stdout)
    paths = {entry["path"] for entry in payload["entries"]}
    assert paths == EXPECTED_WHITELIST, f"白名单集合被改动：多了 {paths - EXPECTED_WHITELIST}，少了 {EXPECTED_WHITELIST - paths}"
    assert payload["problems"] == [], payload["problems"]
    assert all(entry["reason"].strip() for entry in payload["entries"])

    # (b) 扩一条不存在的路径（例如 pre_rename_identity.json 被改名却忘了删条目）
    widened = whitelist_with({"path": "core/src/pam/data/history.json", "reason": "并不存在"})
    repo = make_repo(tmp_path, whitelist=widened)
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    assert "history.json" in output(proc)

    # (c) 目录写成裸目录（会把整棵子树未来文件洗白）
    bare_dir = whitelist_with({"path": "docs", "reason": "裸目录"})
    repo = make_repo(tmp_path / "bare", whitelist=bare_dir, files={**DEFAULT_FILES, "docs/x.md": "x\n"})
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    assert "docs/**" in output(proc)

    # (d) 缺 reason
    no_reason = {"schema": 1, "whitelist": [*BASE_WHITELIST, {"path": "core/extra.py"}]}
    repo = make_repo(tmp_path / "norsn", whitelist=no_reason)
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    assert "reason" in output(proc)


# ------------------------------------------------------------------ 正向与接线


def test_clean_repo_passes(tmp_path):
    repo = make_repo(tmp_path)
    proc = run_gate(repo)
    assert proc.returncode == 0, output(proc)


def test_whitelisted_history_does_not_fail(tmp_path):
    """白名单里的历史文件照样可以写旧名（否则改历史），但摘要要打印出来。"""
    repo = make_repo(tmp_path, {**DEFAULT_FILES, "CHANGELOG.md": f"## 0.5.1\n- 还叫 {OLD}\n"})
    proc = run_gate(repo)
    assert proc.returncode == 0, output(proc)
    assert "白名单" in proc.stdout


def test_boundary_safety_keeps_english_words_green(tmp_path):
    """边界安全：旧名作子串出现在更长单词里不算命中（否则 -i 会误报英文标识符）。

    这批词是实测当前仓库里真实存在的形态：cpuset / setAppUserModelId /
    ITSAppUsesNonExemptEncryption / corpus / wrap_user_context。
    """
    body = "\n".join(
        [
            "cgroups = 'cpuset'",
            "app.setAppUserModelId(APP_ID)",
            "ITSAppUsesNonExemptEncryption = NO",
            "corpus = load()",
            "wrap_user_context(text)",
            "tcp_user_timeout = 30",
        ]
    )
    repo = make_repo(tmp_path, {**DEFAULT_FILES, "windows/src/main.ts": body + "\n"})
    proc = run_gate(repo)
    assert proc.returncode == 0, output(proc)


def test_old_name_next_to_identifier_separator_still_fails(tmp_path):
    """边界另一侧：下划线/点/连字符是分隔符，不是单词的一部分，贴着它们必须红。"""
    env = (OLD + "_HOME").upper()
    repo = make_repo(
        tmp_path,
        {**DEFAULT_FILES, "ops/env.sh": f"export {env}=1\n", "docs/dir.md": f"目录：.{OLD}-official\n"},
    )
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    assert "ops/env.sh" in output(proc) and "docs/dir.md" in output(proc)


def test_base64_encoded_variant_fails(tmp_path):
    """base64 是最省事的隐写：解一层再看，命中要红。"""
    blob = base64.b64encode(b"host=" + OLD.encode() + b"-prod").decode()
    repo = make_repo(tmp_path, {**DEFAULT_FILES, "web/config.json": json.dumps({"blob": blob}, ensure_ascii=False) + "\n"})
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    assert "base64" in output(proc)


def test_update_only_shrinks_the_baseline(tmp_path):
    """基线只许变少：实际命中比基线少时 --update 收紧，收紧后照旧通过。"""
    blob = b"\x00\x01\x02" + OLD.encode() + b"\x00" * 8
    baseline = {"schema": 1, "binary": {"assets/icon.bin": 3}, "alias": {}}
    repo = make_repo(tmp_path, {**DEFAULT_FILES, "assets/icon.bin": blob}, baseline=baseline)
    passing = run_gate(repo)
    assert passing.returncode == 0, output(passing)
    assert "--update" in output(passing)
    proc = run_gate(repo, "--update")
    assert proc.returncode == 0, output(proc)
    tightened = json.loads((repo / "ops/ci/brand_binary_baseline.json").read_text(encoding="utf-8"))
    assert tightened["binary"] == {"assets/icon.bin": 1}
    assert run_gate(repo).returncode == 0


def test_missing_git_is_fail_closed(tmp_path):
    """fail-closed：跑在非 git 目录里、或 PATH 里没有 git，都必须退出 2，不许像老脚本那样静默通过。"""
    plain = tmp_path / "plain"
    (plain / "ops/ci").mkdir(parents=True)
    shutil.copy2(GATE, plain / "ops/ci/check_brand.py")
    proc = subprocess.run(
        [sys.executable, str(plain / "ops/ci/check_brand.py")],
        cwd=plain,
        capture_output=True,
        text=True,
        timeout=120,
        env={**_clean_env(), "GIT_CEILING_DIRECTORIES": str(plain.parent)},
    )
    assert proc.returncode == 2, output(proc)

    # 工具缺失即失败：PATH 里没有 git 时不许当成"零命中"
    repo = make_repo(tmp_path / "nogit")
    proc = subprocess.run(
        [sys.executable, str(repo / "ops/ci/check_brand.py")],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=120,
        env={**_clean_env(), "PATH": "/nonexistent"},
    )
    assert proc.returncode == 2, output(proc)
    assert "git" in output(proc)


def test_shell_entry_still_forwards(tmp_path):
    """老命令 bash ops/ci/check_brand.sh 仍可用，参数原样透传。"""
    repo = make_repo(tmp_path)
    proc = subprocess.run(["bash", str(repo / "ops/ci/check_brand.sh"), "--count"], cwd=repo, capture_output=True, text=True, timeout=300, env=_clean_env())
    assert proc.returncode == 0, output(proc)
    assert "白名单外命中" in proc.stdout

    dirty = make_repo(tmp_path / "dirty", {**DEFAULT_FILES, "core/x.py": f"X = '{OLD}'\n"})
    proc = subprocess.run(["bash", str(dirty / "ops/ci/check_brand.sh")], cwd=dirty, capture_output=True, text=True, timeout=300, env=_clean_env())
    assert proc.returncode == 1, output(proc)


def test_whitelist_entries_are_not_rotten():
    """白名单条目指向的路径必须还在：文件被删或改名时条目要一起删（否则门禁替幽灵放行）。"""
    payload = json.loads(run_gate(ROOT, "--list-whitelist").stdout)
    for entry in payload["entries"]:
        rel = entry["path"]
        if rel.endswith("/**"):
            assert (ROOT / rel[:-2]).is_dir(), f"{rel} 指向的目录不存在"
        else:
            assert (ROOT / rel).exists(), f"{rel} 指向的文件不存在"


def test_real_repo_is_clean(tmp_path):
    """本仓库真实树：默认模式必须 rc=0（二进制噪声走只减不增的基线）。"""
    # 工作区里尚未提交的已跟踪文件删除会让默认工作区扫描按设计 fail-closed（git ls-files 仍列出该路径）。
    # 删除已提交后默认模式仍会扫全树；这里在有未提交删除时改扫 HEAD 提交树，避免把「还没 git add -u」
    # 误报成品牌残留。
    deleted = subprocess.run(
        ["git", "ls-files", "--deleted"], cwd=ROOT, capture_output=True, text=True, env=_clean_env(), check=True
    ).stdout.strip()
    proc = run_gate(ROOT, "--rev", "HEAD") if deleted else run_gate(ROOT)
    assert proc.returncode == 0, output(proc)
    assert "白名单外 0 处" in proc.stdout


# ------------------------------------------------------------------ 扫「被推的提交」而不是工作区


def test_rev_scans_the_pushed_commit_not_the_worktree(tmp_path):
    """门禁必须查被推的那棵树：commit 里带旧名、工作区改干净，工作区扫描是绿的（这就是原来的绕过）。

    两态各一例，缺一不可：
      * commit 带旧名 + 工作区干净（相对 HEAD 有改动）→ --rev 红、--tracked 绿；
      * commit 干净 + 工作区带旧名（未提交）→ --rev 绿、--tracked 红（证明 --rev 读的是提交，不是磁盘）。
    """
    # (a) 提交里带旧名，工作区事后改干净
    repo = make_repo(tmp_path / "dirty_commit", {**DEFAULT_FILES, "core/legacy.py": f"NAME = '{OLD}'\n"})
    _write(repo / "core/legacy.py", "NAME = 'brand'\n")  # 只改工作区，不提交
    tracked = run_gate(repo)
    assert tracked.returncode == 0, output(tracked)
    rev = run_gate(repo, "--rev", "HEAD")
    assert rev.returncode == 1, output(rev)
    assert "core/legacy.py" in output(rev)

    # (b) 提交干净，工作区脏
    clean = make_repo(tmp_path / "clean_commit")
    _write(clean / "core/wip.py", f"NAME = '{OLD}'\n")  # 未跟踪且未提交
    rev = run_gate(clean, "--rev", "HEAD")
    assert rev.returncode == 0, output(rev)
    every = run_gate(clean, "--all", "--untracked=fail")
    assert every.returncode == 1, output(every)


def test_rev_rejects_conflicting_modes(tmp_path):
    """--rev 与 --tracked / --all 互斥：两种扫描面混在一起就说不清查的是哪个。"""
    repo = make_repo(tmp_path)
    for extra in (("--tracked",), ("--all",), ("--update",)):
        proc = run_gate(repo, "--rev", "HEAD", *extra)
        assert proc.returncode == 2, output(proc)
        assert "互斥" in output(proc)


def test_rev_fails_closed_on_unknown_sha(tmp_path):
    """--rev 给了读不到的提交：退出码 2（fail-closed），不许当成零命中。"""
    repo = make_repo(tmp_path)
    proc = run_gate(repo, "--rev", "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef")
    assert proc.returncode == 2, output(proc)


# ------------------------------------------------------------------ 数字编码档


def test_numeric_encoded_variants_fail(tmp_path):
    """旧名以整数常量活着（十六进制写法，含带分隔符的写法）或以十进制码点表活着：文本档看不见，数字档必须抓。

    这就是 macos/Sources/PamMac/OperateLease.swift 那种形态：注释写着新名、值是旧名的字节。
    """
    legacy = OLD.encode("ascii")
    big = int.from_bytes(legacy, "big")
    little = int.from_bytes(legacy, "little")
    dec = ", ".join(str(b) for b in legacy.upper())
    repo = make_repo(
        tmp_path,
        {
            **DEFAULT_FILES,
            "macos/Legacy.swift": f"static let marker: Int64 = {hex(big)}\n",
            "macos/LegacyUnderscored.swift": "static let marker: Int64 = "
            + hex(big)[:6]
            + "_"
            + hex(big)[6:]
            + "\n",
            "windows/byte-table.ts": f"const BYTES = [{dec}]\n",
            "core/little-endian.py": f"MARKER = {hex(little)}\n",
        },
    )
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    text = output(proc)
    for name in ("macos/Legacy.swift", "macos/LegacyUnderscored.swift", "windows/byte-table.ts", "core/little-endian.py"):
        assert name in text, text
    assert "hex" in text and "decimal" in text


# ------------------------------------------------------------------ 编码上限触顶 = 失败


def test_encoding_cap_truncation_fails_closed(tmp_path):
    """0.6MB 的 base64 填充把候选预算吃光，尾部再放一条 base64 编码的旧名：不许静默 break。

    两半都要断言：小文件里同一条尾部会被抓（证明它真是命中），大文件里抓不到时必须报「截断」并红。
    """
    tail = base64.b64encode(b"host=" + OLD.upper().encode() + b"-prod").decode()
    small = make_repo(tmp_path / "small", {**DEFAULT_FILES, "web/config.json": json.dumps({"blob": tail}) + "\n"})
    proc = run_gate(small)
    assert proc.returncode == 1, output(proc)
    assert "base64" in output(proc)

    # 8 字符一行 = 每行一个 base64 候选，66000 行把 20000 的预算吃光
    padding = "\n".join(["AAAAAAAA"] * 66000)
    big = make_repo(
        tmp_path / "big",
        {**DEFAULT_FILES, "web/padded.json": padding + "\n" + json.dumps({"blob": tail}) + "\n"},
    )
    proc = run_gate(big)
    assert proc.returncode == 1, output(proc)
    assert "截断" in output(proc)


# ------------------------------------------------------------------ 白名单不变量（脚本级）


def test_whitelist_dir_entry_cannot_whitewash_first_class_tree(tmp_path):
    """`core/**` 这种目录条目必须直接红：一等公民目录里只许精确文件条目。

    副本实验：把 core/** 加进白名单，core 里带旧名的新文件仍然要被抓到，而不是整棵树洗白。
    """
    widened = whitelist_with({"path": "core/**", "reason": "整棵树洗白（不该通过）"})
    repo = make_repo(
        tmp_path,
        {**DEFAULT_FILES, "core/new_module.py": f"CONST = '{OLD}'\n"},
        whitelist=widened,
    )
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    text = output(proc)
    assert "core/ 是一等公民目录" in text, text
    assert "core/new_module.py" in text, text


def test_whitelist_invariants_cap_dir_coverage_and_entries(tmp_path):
    """另外两条不变量：目录条目覆盖的已跟踪文件数有上限（超了打印清单）、条目总数有上限。"""
    many = {**DEFAULT_FILES, **{f"big/blobs/f{i:02d}.md": "x\n" for i in range(60)}}
    repo = make_repo(
        tmp_path / "coverage",
        many,
        whitelist=whitelist_with({"path": "big/**", "reason": "一次洗掉 60 个文件"}),
    )
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    text = output(proc)
    assert "超过上限 50" in text and "big/blobs/f00.md" in text, text

    flood = {"schema": 1, "whitelist": [*BASE_WHITELIST, *[{"path": f"x{i}.md", "reason": "凑数"} for i in range(20)]]}
    repo = make_repo(
        tmp_path / "entries",
        {**DEFAULT_FILES, **{f"x{i}.md": "x\n" for i in range(20)}},
        whitelist=flood,
    )
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    assert "超过上限 20" in output(proc)


# ------------------------------------------------------------------ 子模块 / 目录条目


def _git_out(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=_clean_env())
    return proc.stdout.strip()


def test_submodule_content_is_scanned_or_fails_closed(tmp_path):
    """子模块的内容原来完全免检（_scan_path 在 except IsADirectoryError 之后，内容也读不到）。

    现在：递归 `git -C <path> ls-files` 扫内容；扫不了（没 init / 目录不在）就 fail-closed 并点名。
    """
    inner = tmp_path / "inner"
    inner.mkdir()
    _git(inner, "init", "-q", "-b", "main")
    _git(inner, "config", "user.email", "gate@example.invalid")
    _git(inner, "config", "user.name", "gate")
    _write(inner / "legacy.md", f"子模块内部还写着 {OLD}\n")
    _git(inner, "add", "-A")
    _git(inner, "commit", "-q", "-m", "inner")
    head = _git_out(inner, "rev-parse", "HEAD")

    repo = make_repo(tmp_path / "outer")
    subprocess.run(["git", "clone", "-q", str(inner), str(repo / "sub")], check=True, capture_output=True, env=_clean_env())
    _git(repo, "update-index", "--add", "--cacheinfo", "160000", head, "sub")
    _git(repo, "commit", "-q", "-m", "add gitlink")

    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    text = output(proc)
    assert "sub/legacy.md" in text, text

    # 子模块没检出（目录不在）→ 扫不了就必须红并点名，不许静默放过
    shutil.rmtree(repo / "sub")
    proc = run_gate(repo)
    assert proc.returncode == 1, output(proc)
    text = output(proc)
    assert "子模块 sub" in text and "扫不了" in text, text


# ------------------------------------------------------------------ 安装命令生成器：被 add 之后仍然一致


def test_sync_install_copy_stays_green_after_files_are_tracked(tmp_path):
    """cli/lib/install_command.mjs 与 ops/ci/sync_install_copy.py 自身写着旧命令原文。

    它们一旦被 git add 就进扫描面，--check 会要求改写它们自己（把判据改成产物、正则当场失效）。
    这里在临时仓库里真跑一遍：两个文件被 add 之后 --check 仍是 0，而普通文件里的旧命令照样被抓。
    """
    repo = tmp_path / "cli-repo"
    (repo / "cli/lib").mkdir(parents=True)
    (repo / "ops/ci").mkdir(parents=True)
    shutil.copy2(ROOT / "cli/lib/install_command.mjs", repo / "cli/lib/install_command.mjs")
    shutil.copy2(ROOT / "ops/ci/sync_install_copy.py", repo / "ops/ci/sync_install_copy.py")
    _write(repo / "docs/install.md", "安装：npx @yoliyoli/familiar install\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "gate@example.invalid")
    _git(repo, "config", "user.name", "gate")
    _git(repo, "add", "-A")

    proc = subprocess.run(
        [sys.executable, str(repo / "ops/ci/sync_install_copy.py"), "--check"],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=300,
        env=_clean_env(),
    )
    assert proc.returncode == 0, output(proc)
    assert "全仓一致" in proc.stdout

    # 反证：同样的仓库里，普通文档写着旧命令就必须红（豁免只覆盖那两个文件本身）
    _write(repo / "docs/install.md", "安装：npx familiar install\n")
    _git(repo, "add", "-A")
    proc = subprocess.run(
        [sys.executable, str(repo / "ops/ci/sync_install_copy.py"), "--check", "--verbose"],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=300,
        env=_clean_env(),
    )
    assert proc.returncode == 1, output(proc)
    assert "docs/install.md" in output(proc)
