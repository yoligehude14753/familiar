# MVP T7-8：云电脑页「项目与网页」用的 projects.list / projects.versions——托管网页和 projects/<名字>/ 都列出来，
# 带最近修改、版本数、手机能直接打开的完整地址（公网入口优先，否则名册地址）；网页每版给 @n 只读的完整地址，项目按 git 提交列版本。
# 跑：uv run pytest tests/test_projects_rpc.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import json
import subprocess

import pytest

from pam.works import workplace
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext

INDEX = '<!doctype html><html><head></head><body><script src="game.js"></script></body></html>'


async def art(app, **a):
    out = await app.tool_executor.exec_tool("c", "artifact", a, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    return json.loads(out["content"])


def rpc(app):
    return Rpc(app, background=lambda c: None)


async def make_site(app):
    made = await art(app, action="create_app", title="猫抓板打地鼠", files=[
        {"path": "index.html", "content": INDEX}, {"path": "game.js", "content": "const GAME_SECONDS = 30;\n"}])
    await art(app, action="edit", artifact_id=made["artifact_id"], file="game.js", old_string="30", new_string="60")
    return made


def git(cwd, *a):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *a], cwd=cwd, check=True, capture_output=True)


async def test_list_sites_and_projects_with_open_url(app, monkeypatch):
    monkeypatch.setattr(workplace.sys, "platform", "linux")
    app.cfg.internet_url = "https://familiar.example.org"
    made = await make_site(app)
    tok = made["site_url"].split("/")[3]
    proj = app.ws.path("projects/todo-cli")
    proj.mkdir(parents=True)
    (proj / "main.py").write_text("print(1)\n")
    git(proj, "init", "-q")
    git(proj, "add", "-A")
    git(proj, "commit", "-q", "-m", "第一版")
    (proj / "main.py").write_text("print(2)\n")
    git(proj, "commit", "-qam", "改输出")
    (app.ws.path("projects") / ".hidden").mkdir()

    r = await rpc(app).call("projects.list", {})
    assert r["where"] == "云电脑"
    by = {p["id"]: p for p in r["projects"]}
    site = by[f"site:{made['artifact_id']}"]
    assert site["type"] == "site" and site["kind"] == "web_app" and site["name"] == "猫抓板打地鼠"
    assert site["project_dir"] == f"sites/{tok}/" and site["versions_total"] == 2
    assert site["url"] == f"/v1/sites/{tok}/index.html" and site["open_url"] == "https://familiar.example.org" + site["url"]
    rp = by["project:todo-cli"]
    assert rp["type"] == "project" and rp["project_dir"] == "projects/todo-cli/" and rp["versions_total"] == 2 and "open_url" not in rp
    assert all(not p["name"].startswith(".") for p in r["projects"])
    assert r["projects"] == sorted(r["projects"], key=lambda p: p["updated_at"], reverse=True)


async def test_site_versions_have_full_open_url_per_version(app, monkeypatch):
    monkeypatch.setattr(workplace.sys, "platform", "linux")
    app.cfg.internet_url = ""
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]  # P1-4：只剩回环时 open_base 回空串（不给 open_url），要测「完整地址」得有一条真能发给手机的入口
    made = await make_site(app)
    tok = made["site_url"].split("/")[3]
    r = await rpc(app).call("projects.versions", {"id": f"site:{made['artifact_id']}"})
    assert r["total"] == 2 and [v["version"] for v in r["versions"]] == [2, 1]
    assert r["versions"][0]["current"] and r["versions"][0]["kind"] == "edited" and r["versions"][1]["kind"] == "created"
    base = app.access.open_base(prefer_public=True, allow_lan=True)  # 项目与网页列表的 open_url：给本机手机直接打开（允许局域网）
    assert base == app.auth.roster()[0]["url"].rstrip("/") and "127.0.0.1" not in base
    assert app.access.open_base() == ""  # 默认（分享 / 对外）不给局域网地址
    assert r["versions"][1]["url"] == f"/v1/sites/{tok}/@1/index.html"
    assert r["versions"][1]["open_url"] == base + r["versions"][1]["url"]


async def test_project_versions_from_workspace_git_and_errors(app):
    d = app.ws.path("projects/plain")
    d.mkdir(parents=True)
    (d / "a.txt").write_text("x")
    app.ws.commit("建 plain").result()
    (d / "a.txt").write_text("y")
    app.ws.commit("改 plain").result()
    r = await rpc(app).call("projects.versions", {"id": "project:plain"})
    assert r["total"] == 2 and r["versions"][0] == {"version": 2, "at": r["versions"][0]["at"], "message": "改 plain", "current": True}
    for bad in ("project:../etc", "project:nope", "site:art_000000000000", "x:y"):
        with pytest.raises(RpcError):
            await rpc(app).call("projects.versions", {"id": bad})
    with pytest.raises(RpcError):
        await rpc(app).call("projects.versions", {})


async def test_mac_core_says_this_computer_and_empty(app, monkeypatch):
    monkeypatch.setattr(workplace.sys, "platform", "darwin")
    r = await rpc(app).call("projects.list", {})
    assert r == {"where": "这台电脑", "projects": []}
