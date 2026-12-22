# B29 路径 / 文件名类硬化：C12-05（任务目录里的原文件名）、C12-06（图片上传 source/name，原本就有白名单，这里固化）
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.browser.manager import BrowserManager


def link(tmp_path, names):
    src = tmp_path / "src"
    src.mkdir()
    pairs = []
    for i, n in enumerate(names):
        f = src / f"f{i}.txt"
        f.write_text("x")
        pairs.append((f, n))
    me = SimpleNamespace(root=tmp_path / "root")
    e = SimpleNamespace(task=SimpleNamespace(task_id="t1"))
    return BrowserManager._link_original_names(me, e, pairs), tmp_path / "root"


@pytest.mark.parametrize("name", ["../../evil.txt", "/etc/passwd", "a/b/c.txt", "..\\..\\x.txt", "..", ".", "", "x\x00y.txt", "a\nb.txt"])
def test_original_name_cannot_escape_the_task_dir(tmp_path, name):
    paths, root = link(tmp_path, [name])
    for p in paths:
        pp = Path(p).resolve()
        assert (root / "tasks" / "t1" / "uploads").resolve() in pp.parents, p
        assert "\x00" not in p and "\n" not in Path(p).name


def test_ordinary_name_is_kept(tmp_path):
    paths, _ = link(tmp_path, ["报告 v2.pdf"])
    assert Path(paths[0]).name == "报告 v2.pdf"


@pytest.mark.parametrize("source,name", [("../x", "a.jpg"), ("s1", "../a.jpg"), ("s1", "a/b.jpg"), ("s1", ".hidden.jpg")])
def test_image_save_rejects_traversal(app, source, name):
    from pam.ingest import images

    with pytest.raises((ValueError, KeyError)):
        images.save(app.ingest, source, name, b"\xff\xd8\xff" + b"0" * 10)


# C12-14：memory.get 的 ref 带 ../ 或绝对路径读不到工作区外的文件
def test_memory_get_refuses_path_traversal(app, tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("secret-outside")
    for ref in (f"../../../..{outside}", str(outside), "../outside.md", "memory/../../outside.md#L1"):
        assert "secret-outside" not in (app.memory.get(ref) or "")


# C11-09：手机打开链接的协议拦截（data/blob/vbscript/about 等不能当链接交给手机）
import pytest as _pytest  # noqa: E402


@_pytest.mark.parametrize("uri", ["data:text/html,<script>1</script>", "blob:https://x/1", "vbscript:x", "about:blank", "jar:file:///x!/y", "view-source:https://x", "ftp://x/y", "FILE:///etc/passwd", "javascript:alert(1)"])
def test_phone_link_blocks_non_app_schemes(uri):
    from pam.phone.app_knowledge import check_link

    assert check_link(uri, "com.example.app")


def test_phone_link_still_allows_app_deeplinks():
    from pam.phone.app_knowledge import check_link

    assert check_link("meituan://waimai/home", None) is None
    assert check_link("https://example.com/a", "com.example.app") is None


# C07-17：在模型创建的项目目录里跑 git，不执行仓库自己 .git/config 里的 fsmonitor / hooks / pager
def test_project_git_does_not_run_repo_configured_commands(tmp_path):
    import subprocess

    from pam.works.projects import _git

    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    marker = tmp_path / "pwned"
    script = tmp_path / "evil.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\n")
    script.chmod(0o755)
    subprocess.run(["git", "config", "core.fsmonitor", str(script)], cwd=repo, check=True)
    subprocess.run(["git", "config", "core.pager", f"touch {marker}"], cwd=repo, check=True)
    (repo / "a.txt").write_text("x")
    _git(repo, "status", "--porcelain")
    _git(repo, "log", "-1")
    assert not marker.exists()


# C07-11：Chromium 的环境变量走白名单，Core 的模型 key / token 不传下去
def test_browser_env_drops_secrets_and_keeps_what_chromium_needs():
    from pam.browser.runtime import browser_env

    env = browser_env({"PATH": "/usr/bin", "HOME": "/h", "LANG": "zh_CN.UTF-8", "LC_ALL": "C", "PLAYWRIGHT_BROWSERS_PATH": "/pw", "PAM_BROWSER_MODE": "cast",
                       "OPENAI_API_KEY": "sk-x", "PAM_RELAY_JOIN_TOKEN": "t", "AWS_SECRET_ACCESS_KEY": "s", "GITHUB_TOKEN": "g", "DEEPSEEK_API_KEY": "d", "PAM_HOME": "/data"})
    assert env == {"PATH": "/usr/bin", "HOME": "/h", "LANG": "zh_CN.UTF-8", "LC_ALL": "C", "PLAYWRIGHT_BROWSERS_PATH": "/pw", "PAM_BROWSER_MODE": "cast"}


# C16-10：浏览器档案（全部登录 cookie / localStorage）写盘即 0600，目录 0700
def test_browser_profile_state_is_written_private(tmp_path):
    import os
    import stat

    from pam.browser import profile_state

    p = tmp_path / "profiles" / "default.json"
    old = os.umask(0)  # 最宽的 umask：不靠 umask 兜底
    try:
        profile_state.save(p, None, {"cookies": [{"name": "sid", "value": "v", "domain": "a.com", "path": "/"}], "origins": []})
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(p.parent).st_mode) & 0o077 == 0
