#!/usr/bin/env python3
# 干什么：两件事，都不绑定任何一次发版的具体内容。
#   ① 取句行为：release_now.sh 里 NOTES=$(python3 …) 对「合成的」CHANGELOG 取到什么（只取本轮新增、只留第一句、去端名、「；」改「，」、≤300 字、没条目退回提交标题）。
#   ② 书写规则：真实 CHANGELOG.md 的 [Unreleased] 每条都满足顶部注释的约定（第一句≤60 字、不含「；」、无 fix(/PR 号/反引号）。[Unreleased] 为空（刚发完版）时规则自然通过。
# 怎么跑：python3 -I ops/release/tools/test_changelog_notes.py（已接进 ops/ci/check_ratchets.sh，CI core、推 main 前钩子、verify_build core 都会跑）
# 需要：git、python3；只在临时仓库里跑，不连远端。默认只核对仓内正本 release_now.sh；
#   要连发版机上正在用的那份副本一起核对，显式给 CHANGELOG_EXTERNAL_SCRIPT=<路径>（不设就跳过，CI 不读 $HOME 下的可变文件）。
# 历史：0.4.0 发版时这里曾断言「[Unreleased] ≥20 条且含不兼容/8MB」，是那一版内容的快照，发完版清空 [Unreleased] 后必红，已移除。
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parents[2]
# 外置副本没有默认位置：写死 $HOME 下的路径会让这个 CI 检查暗含一份随时会落后于仓内正本的机器状态。
EXTERNAL_ENV = "CHANGELOG_EXTERNAL_SCRIPT"
EXTERNAL = os.environ.get(EXTERNAL_ENV, "")


def extract_py(script: Path) -> str:
    """与 release_daheng_build.sh plan 同法：抽出 NOTES=$(python3 - "$RANGE" <<'PY' … PY 之间的 python。"""
    out, on = [], False
    for line in script.read_text("utf-8").splitlines():
        if not on and re.match(r"""^NOTES="\$\(python3 - "\$RANGE" <<.PY. \|\| true$""", line):
            on = True
            continue
        if on and line == "PY":
            break
        if on:
            out.append(line)
    return "\n".join(out)


def run_notes(script: Path, old_changelog: str, new_changelog: str) -> str:
    with tempfile.TemporaryDirectory() as d:
        # git 跑钩子时会设 GIT_DIR / GIT_INDEX_FILE 等（worktree 里必设）：不去掉的话下面的 init / commit 会落进真仓库而不是临时目录
        inherited = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env = dict(inherited, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        g = lambda *a: subprocess.run(["git", *a], cwd=d, env=env, check=True, capture_output=True, text=True).stdout.strip()
        g("init", "-q")
        Path(d, "CHANGELOG.md").write_text(old_changelog, "utf-8")
        g("add", "."); g("commit", "-qm", "old")
        base = g("rev-parse", "HEAD")
        Path(d, "CHANGELOG.md").write_text(new_changelog, "utf-8")
        g("commit", "-qam", "new")
        return subprocess.run(["python3", "-c", extract_py(script), f"{base}..HEAD"], cwd=d, env=env,
                              capture_output=True, text=True, check=True).stdout.strip()



SENT = r"[。！？]"
TAGS = r"(?:\s+(?:macOS|Mac|Android|Web|Core|ops|iOS|e2e|Windows))+\s*$"


def unreleased_entries(text: str) -> list[str]:
    """顶部 `## [Unreleased]` 那一节下的「- 」条目（与发版脚本一样只认标题含 [Unreleased 的节）。"""
    out, on = [], False
    for l in text.splitlines():
        if l.startswith("## "):
            if on:
                break
            on = l.startswith("## [Unreleased")
        elif on and l.startswith("- "):
            out.append(l)
    return out


def headline(entry: str) -> str:
    return re.split(SENT, entry[2:], maxsplit=1)[0].strip()


BASE = "# Changelog\n\n## [Unreleased]\n- 旧条目早就发过了。 Core\n\n## [0.1.0] - 2026-01-01\n- 已发版本的条目。\n"
NEW = (
    "# Changelog\n\n## [Unreleased]\n"
    "- 第一条：用户能感知的变化；带分号。后面是实现细节，不该进说明。 Android macOS\n"
    "- 第二条带 `代码` 的反引号。 Core\n"
    "- 第三条没有句号只有端名 Web Core\n"
    "- 旧条目早就发过了。 Core\n\n"
    "## [0.1.0] - 2026-01-01\n- 已发版本的条目。\n- 本轮才加进已发版本节的条目也不取。\n\n"
    "## 归档\n- 归档里新加的也不取。\n"
)


class ChangelogNotesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / "CHANGELOG.md").read_text("utf-8")

    # ---- ② 书写规则：对真实 CHANGELOG.md，任何一版都成立 ----
    def test_unreleased_entries_follow_writing_convention(self):
        for e in unreleased_entries(self.text):
            h = headline(e)
            self.assertTrue(h, e)
            self.assertLessEqual(len(h), 60, f"第一句超过 60 字：{e}")
            self.assertNotIn("；", h, f"第一句里不要用「；」（客户端按「；」拆条）：{e}")
            self.assertNotRegex(h, r"fix\(|feat\(|refactor\(|#\d{2,}|`", f"用户说明里不要出现提交前缀/PR 号/反引号：{e}")

    def test_changelog_layout(self):
        heads = [l for l in self.text.splitlines() if l.startswith("## ")]
        self.assertTrue(heads and heads[0].startswith("## [Unreleased"), "第一个二级标题必须是 [Unreleased]")
        for l in heads:
            if l.startswith("## 归档"):
                self.assertNotIn("[Unreleased", l, "归档标题带未发布标记会被发版脚本当成本轮说明")

    def test_real_changelog_notes_are_sane(self):
        """把真实 [Unreleased] 当成「本轮全是新增」跑一遍取句：非空时不超长、不带端名、第一句在最前。"""
        entries = unreleased_entries(self.text)
        if not entries:
            self.skipTest("[Unreleased] 目前为空（刚发完版）")
        base = self.text
        for e in entries:
            base = base.replace(e + "\n", "", 1)
        notes = run_notes(TOOLS / "release_now.sh", base, self.text)
        self.assertTrue(notes)
        self.assertLessEqual(len(notes), 300)
        self.assertTrue(notes.startswith(re.sub(TAGS, "", headline(entries[0]))), notes[:80])
        self.assertNotRegex(notes, r"(?m)^##\s*归档|\b(?:macOS|Android|Windows)\b\s*(?:；|$)")

    # ---- ① 取句行为：合成输入，与当前版本内容无关 ----
    def check_behavior(self, script: Path):
        notes = run_notes(script, BASE, NEW)
        items = notes.split("；")
        self.assertEqual(items[0], "第一条：用户能感知的变化，带分号")
        self.assertEqual(items[1], "第二条带 代码 的反引号")
        self.assertEqual(items[2], "第三条没有句号只有端名")
        self.assertEqual(len(items), 3)
        self.assertNotIn("实现细节", notes)
        self.assertNotIn("旧条目早就发过了", notes)
        self.assertNotIn("已发版本", notes)
        self.assertNotIn("归档", notes)

    def check_cap_and_fallback(self, script: Path):
        many = "".join(f"- 第{i}条用户能感知到的变化说明文字用来凑长度，足够长。 Core\n" for i in range(30))
        notes = run_notes(script, "# C\n\n## [Unreleased]\n", "# C\n\n## [Unreleased]\n" + many)
        self.assertLessEqual(len(notes), 300)
        self.assertTrue(notes.startswith("第0条"), notes[:30])
        self.assertFalse(notes.endswith("；"))
        # 本轮没有新增条目：退回提交标题（run_notes 里新提交的标题是 "new"）
        self.assertEqual(run_notes(script, NEW, NEW + "\n"), "new")

    def test_repo_snapshot(self):
        self.check_behavior(TOOLS / "release_now.sh")
        self.check_cap_and_fallback(TOOLS / "release_now.sh")

    def test_external_tools_copy(self):
        """外置副本（发版机上正在用的那份）只在显式设置 CHANGELOG_EXTERNAL_SCRIPT 时核对。"""
        if not EXTERNAL:
            self.skipTest(f"未设置 {EXTERNAL_ENV}：默认只核对仓内正本，不读 $HOME 下的外部文件")
        script = Path(EXTERNAL).expanduser()
        if not script.is_file():
            self.skipTest(f"{EXTERNAL_ENV} 指向的文件不存在：{script}")
        self.check_behavior(script)
        self.check_cap_and_fallback(script)


if __name__ == "__main__":
    unittest.main()
