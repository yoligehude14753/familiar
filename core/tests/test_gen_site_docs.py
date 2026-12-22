"""site/agent-prompt/gen.py 的三种跑法各验一次，把「手工维护的文档不受检查」这条缝钉死：
- `--check`：四端生成物和 site/agent-prompt/*.md 一致，恒以官方站点渲染比对；输出里要提示手工文档走 --check-docs。
- `--check-docs`：手工维护的 site/public/download/ai-*.md 必须逐字含精简步骤里的每条命令 / 地址 / URL。
  删一条、改一个字都要红——在 tmp 副本上改，不动真仓库。
- `--render-with-site`：按别的站点渲染，结果里不许残留官方域名（构建时按 PAM_SITE_URL 渲染的自检就是这条）。
怎么跑（从仓库根）：core/.venv/bin/python -m pytest core/tests/test_gen_site_docs.py -q
需要：python3（gen.py 只用标准库，配置表从 core/src 读）；不连网。"""
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GEN = ROOT / "site" / "agent-prompt" / "gen.py"
OFFICIAL_DOMAIN = "familiar.yoliyoli.uk"
ARTIFACTS = (
    "web/src/lib/agentPromptText.ts",
    "site/public/_site/agent-prompt.js",
    "macos/Sources/PamMac/AgentPromptText.swift",
    "android/app/src/main/java/dev/yoli/pam/ui/AgentPromptText.kt",
)
# 精简版（site/agent-prompt/server.zh.md）第 3 步里的安装命令：完整版必须逐字含它
INSTALL_CMD = 'nohup bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)" > ~/familiar-install.log 2>&1 < /dev/null &'


def run(gen: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(gen), *args], cwd=str(ROOT), capture_output=True, text=True, timeout=300)


def copy_workspace(tmp_path: Path) -> Path:
    """复制出改得动的一份：site/agent-prompt 与 site/public/download 照原样，core 用软链（gen.py 只从 core/src 取配置表）。"""
    repo = tmp_path / "repo"
    for part in ("site/agent-prompt", "site/public/download"):
        shutil.copytree(ROOT / part, repo / part, ignore=shutil.ignore_patterns("__pycache__"))
    (repo / "core").symlink_to(ROOT / "core", target_is_directory=True)
    return repo


def test_generated_artifacts_match_sources():
    """四端生成物和来源一致（--check 以官方站点为准），并且提示手工文档另用 --check-docs。"""
    p = run(GEN, "--check")
    assert p.returncode == 0, f"--check 退出码 {p.returncode}\n{p.stdout[-3000:]}\n{p.stderr[-1500:]}"
    assert "--check-docs" in p.stdout, p.stdout


def test_hand_maintained_docs_contain_condensed_steps():
    """现在这四份手工文档就覆盖了精简步骤的全部命令与地址（--check-docs 绿）。"""
    p = run(GEN, "--check-docs")
    assert p.returncode == 0, f"--check-docs 退出码 {p.returncode}\n{p.stdout[-4000:]}\n{p.stderr[-1500:]}"
    assert "4 份" in p.stdout, p.stdout


def test_check_docs_red_when_a_step_is_dropped(tmp_path):
    """完整版里删掉一条命令：--check-docs 必须 rc=1，并指出是哪份来源的第几行。"""
    repo = copy_workspace(tmp_path)
    gen = repo / "site/agent-prompt/gen.py"
    doc = repo / "site/public/download/ai-server.md"
    text = doc.read_text(encoding="utf-8")
    assert INSTALL_CMD in text, "完整版里本来就该有这条安装命令"
    doc.write_text(text.replace(INSTALL_CMD + "\n", ""), encoding="utf-8")
    p = run(gen, "--check-docs")
    assert p.returncode == 1, f"删了命令还是绿：{p.stdout[-3000:]}"
    assert "server.zh.md" in p.stdout and "/install" in p.stdout, p.stdout[-3000:]
    assert "ai-server.md" in p.stdout, p.stdout[-3000:]


def test_check_docs_red_when_a_command_is_rewritten(tmp_path):
    """完整版里把命令改了几个字（不是删）：同样 rc=1，不做模糊匹配。"""
    repo = copy_workspace(tmp_path)
    gen = repo / "site/agent-prompt/gen.py"
    doc = repo / "site/public/download/ai-server.md"
    text = doc.read_text(encoding="utf-8")
    assert "--data-dir ~/.pam-own setup status" in text
    doc.write_text(text.replace("--data-dir ~/.pam-own setup status", "--data-dir ~/.familiar-new setup status"), encoding="utf-8")
    p = run(gen, "--check-docs")
    assert p.returncode == 1, f"改了几个字还是绿：{p.stdout[-3000:]}"
    assert "setup status" in p.stdout, p.stdout[-3000:]


def test_render_with_site_replaces_official_domain():
    """按非官方站点渲染：四份产物都在标准输出里，官方域名出现 0 次（替不全就是构建时那条断言失败）。"""
    p = run(GEN, "--render-with-site", "https://example.test")
    assert p.returncode == 0, f"退出码 {p.returncode}\n{p.stderr[-2000:]}"
    assert OFFICIAL_DOMAIN not in p.stdout, "渲染结果里还残留官方域名"
    assert "https://example.test/download/ai-server.md" in p.stdout
    assert "https://example.test/download/ai-join.en.md" in p.stdout
    for rel in ARTIFACTS:
        assert f"===== {rel} =====" in p.stdout, f"{rel} 没出现在渲染结果里"


def test_render_with_site_red_when_official_domain_survives(tmp_path):
    """替换漏了（文案里出现别的官方域名）必须 rc=1：这条断言不许是空的，否则构建带着官方地址出厂也没人知道。"""
    repo = copy_workspace(tmp_path)
    src = repo / "site/agent-prompt/server.zh.md"
    src.write_text(src.read_text(encoding="utf-8").replace("最后给我一份小结", "官方支持页 https://relay.yoliyoli.uk/support\n\n最后给我一份小结", 1), encoding="utf-8")
    p = run(repo / "site/agent-prompt/gen.py", "--render-with-site", "https://example.test")
    assert p.returncode == 1, f"官方域名还在，渲染却绿了：{p.stdout[-2000:]}"
    assert "relay.yoliyoli.uk" in p.stderr, p.stderr[-2000:]
