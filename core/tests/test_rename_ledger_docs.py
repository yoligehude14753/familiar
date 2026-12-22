"""改名账目「文档那一半」（M-13）：docs/rename-mapping.md 的生成块必须等于现算值。

为什么要有这个用例：`rename_ledger.py --check` 只校验 ops/ci/rename_ledger.json，
`docs/rename-mapping.md` 里的「167 处重命名 / 2723 个文件」是手抄的——JSON 再怎么绿，
文档照样可以撒谎。`--check-docs` 把块内每一项与现算值逐项比对，这里守三件事：

  1. 当前仓库的块与现算值一致（rc=0）；
  2. 块内改一个数字 → rc=1，并且点名是哪个字段（不是只说「不一致」）；
  3. 块标记没了 → rc=2，明确报「文档里没有块标记」。

用例 2/3 在 tmp 里造一个最小仓库跑：不碰真文档，也不依赖真仓库的 git 历史长度
（那里造出来的 base 就是 HEAD，diff 天然为空，块里的数字是确定的 0，改一位就一定对不上）。
tmp 里的 `git init / add / commit` 是夹具的一部分，与仓库本身无关。
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "ops/ci/rename_ledger.py"
DOC = ROOT / "docs/rename-mapping.md"
BEGIN = "<!-- rename-ledger:begin -->"
END = "<!-- rename-ledger:end -->"

# 最小仓库：满足 compute() 读的四处（profiles/*.toml、六个 scheme 注册点针脚、被扫的文本文件、一个已跟踪文件）。
FIXTURE = {
    "profiles/open.toml": '[mac.zh]\nlaunchd_label = "uk.example.open"\n',
    "profiles/official-cn.toml": '[mac.zh]\nlaunchd_label = "app.example.core"\n[site]\nhost = "@inject:site_host"\n',
    "android/app/src/main/AndroidManifest.xml": '<intent-filter android:scheme="${urlScheme}" />\n',
    "android/app/build.gradle.kts": 'manifestPlaceholders["urlScheme"] = urlScheme\n',
    "macos/Resources/Info.plist": "<key>CFBundleURLSchemes</key>\n",
    "macos/scripts/build_app.sh": "plutil CFBundleURLSchemes\n",
    "windows/package.json": '{"protocols": {}}\n',
    "site/public/_site/identity.js": 'window.FAMILIAR_IDENTITY = {"schemes": []};\n',
    "core/fixture.py": 'PAM_SITE_URL = "https://example.test"\n',
    "docs/rename-mapping.md": "# 品牌命名\n\n" + BEGIN + "\n" + END + "\n",
}


def run(script: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True,
                          encoding="utf-8", timeout=300, cwd=cwd)


def _git(repo: Path, *args: str) -> None:
    p = subprocess.run(["git", "-C", str(repo),
                        "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
                        "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main", *args],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert p.returncode == 0, f"git {' '.join(args)} 失败：{p.stderr}"


def make_repo(tmp: Path) -> Path:
    for rel, text in FIXTURE.items():
        p = tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    _git(tmp, "init", "-q")
    _git(tmp, "add", "-A")
    _git(tmp, "commit", "-q", "-m", "fixture")
    return tmp


def test_current_repo_doc_block_matches_ledger():
    """真仓库：文档块 == 现算值。分叉 / 手改块 / 忘了 --write-docs 都从这里红。"""
    p = run(SCRIPT, "--check-docs", cwd=ROOT)
    assert p.returncode == 0, f"--check-docs 退出码 {p.returncode}\n{p.stdout[-2000:]}\n{p.stderr[-2000:]}"
    assert DOC.is_file()


def test_tampered_number_in_block_fails_and_names_the_field(tmp_path):
    """块内改一个数字：rc=1，并且报出被改的字段名与两边的值（不是「不一致」四个字）。"""
    repo = make_repo(tmp_path)
    script = repo / "ops/ci/rename_ledger.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_bytes(SCRIPT.read_bytes())

    w = run(script, "--base", "HEAD", "--write-docs", cwd=repo)
    assert w.returncode == 0, f"--write-docs 退出码 {w.returncode}\n{w.stderr[-2000:]}"

    doc = repo / "docs/rename-mapping.md"
    text = doc.read_text(encoding="utf-8")
    m = re.search(r"^\| 重命名条数 \| (\d+) \|$", text, re.M)
    assert m, f"块里没有「重命名条数」这一行：\n{text}"
    real = int(m.group(1))
    doc.write_text(text.replace(m.group(0), f"| 重命名条数 | {real + 1} |", 1), encoding="utf-8")

    c = run(script, "--base", "HEAD", "--check-docs", cwd=repo)
    assert c.returncode == 1, f"改了块内数字还绿了（rc={c.returncode}）\n{c.stdout[-1500:]}\n{c.stderr[-1500:]}"
    assert "重命名条数" in c.stderr, f"差异里没点名被改的字段：\n{c.stderr[-1500:]}"
    assert str(real + 1) in c.stderr and str(real) in c.stderr, f"没写出两边各自的值：\n{c.stderr[-1500:]}"
    assert "重新渲染" in c.stderr


def test_missing_markers_is_rc2_and_says_so(tmp_path):
    """标记缺失：rc=2（结构坏了，不是数字漂了），并且明说「文档里没有块标记」。"""
    repo = make_repo(tmp_path)
    script = repo / "ops/ci/rename_ledger.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_bytes(SCRIPT.read_bytes())

    doc = repo / "docs/rename-mapping.md"
    doc.write_text("# 品牌命名\n\n块被删了。\n", encoding="utf-8")

    c = run(script, "--base", "HEAD", "--check-docs", cwd=repo)
    assert c.returncode == 2, f"标记缺失应是 rc=2，实际 {c.returncode}\n{c.stdout[-1500:]}\n{c.stderr[-1500:]}"
    assert "文档里没有块标记" in c.stderr, f"报错没说清是标记缺失：\n{c.stderr[-1500:]}"

    w = run(script, "--base", "HEAD", "--write-docs", cwd=repo)
    assert w.returncode == 2, f"--write-docs 在没有标记的文档上不许自己找地方插入（rc={w.returncode}）"
