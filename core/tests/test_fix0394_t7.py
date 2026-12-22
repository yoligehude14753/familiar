# MVP T7（从手机发起开发，在云电脑上做完并反复改）0.3.9.3 工具链路：
# 网页产物结果说清做在哪（where / project_dir）、手机能打开的完整地址（open_url）、第几版；Core 上跑的命令活动行写「在 云电脑 上」；
# 模型把数组参数整段写成 JSON 字符串也能执行（首轮 create_app 三次「files 至少一个」）；上游 429 在没有别的路时等一等再试，不让整轮失败。
# 跑：uv run pytest tests/test_fix0394_t7.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import json

import httpx
import pytest

from pam.model import model_gate
from pam.works import workplace
from pam.conf.config import Provider, load_config
from pam.model.llm import LLMClient, LLMError
from pam.base.tool_api import ToolContext

INDEX = '<!doctype html><html><head></head><body><button id="go">开始</button><script src="game.js"></script></body></html>'


async def art(app, **a):
    out = await app.tool_executor.exec_tool("c", "artifact", a, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    return json.loads(out["content"])


def files():
    return [{"path": "index.html", "content": INDEX}, {"path": "game.js", "content": "const GAME_SECONDS = 30;\n"}]


async def test_create_app_reports_where_project_version_and_open_url(app, monkeypatch):
    monkeypatch.setattr(workplace.sys, "platform", "linux")
    app.cfg.internet_url = "https://familiar.example.org,https://b.example.org"
    made = await art(app, action="create_app", title="打地鼠", files=files())
    tok = made["site_url"].split("/")[3]
    assert made["where"] == "云电脑" and made["project_dir"] == f"sites/{tok}/" and made["version"] == 1
    assert made["open_url"] == "https://familiar.example.org" + made["site_url"]
    ed = await art(app, action="edit", artifact_id=made["artifact_id"], file="game.js", old_string="30", new_string="60")
    assert ed["version"] == 2 and ed["versions_total"] == 2 and ed["where"] == "云电脑"
    assert ed["open_url"] == "https://familiar.example.org" + ed["site_url"] and ed["open_url"] != made["open_url"]
    rv = await art(app, action="revert", artifact_id=made["artifact_id"], version=1)
    assert rv["version"] == 3 and rv["reverted_to"] == 1 and rv["project_dir"] == f"sites/{tok}/"


async def test_open_url_falls_back_to_roster_and_mac_says_this_computer(app, monkeypatch):
    app.cfg.internet_url = ""
    # P1-4：只有回环时 open_base 回空串、不给 open_url；名册回退要有一条真能发给手机的入口（局域网）
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]
    monkeypatch.setattr(workplace.sys, "platform", "darwin")
    made = await art(app, action="create_web", title="页", files=files())
    assert made["where"] == "这台电脑"
    # 托管页的 open_url 是「给本机手机直接打开」：open_base 要显式 allow_lan=True 才给局域网地址（默认会把局域网当成对外地址）
    base = app.access.open_base(prefer_public=True, allow_lan=True)
    assert base == app.auth.roster()[0]["url"].rstrip("/") and app.access.open_base() == ""
    assert made["open_url"] == base + made["site_url"] and "127.0.0.1" not in made["open_url"]


async def test_json_string_array_args_are_decoded(app):
    made = await art(app, action="create_app", title="打地鼠", files=json.dumps(files(), ensure_ascii=False))
    assert made.get("artifact_id") and made["files"] >= 2, made
    # 不是 JSON 的字符串原样交给工具，照旧报错
    bad = await art(app, action="create_app", title="打地鼠", files="index.html")
    assert "files 至少一个" in bad["error"]


def test_decode_json_args_only_touches_matching_types(app):
    reg = app.tools
    a = {"action": "create_app", "title": "[不是数组]", "files": '[{"path": "a.html", "content": "x"}]'}
    out = reg.decode_json_args("artifact", a)
    assert out["files"] == [{"path": "a.html", "content": "x"}] and out["title"] == "[不是数组]"
    assert reg.decode_json_args("artifact", {"action": "create_app", "files": '{"path": "a"}'})["files"] == '{"path": "a"}'  # 要数组给了对象：不动
    assert reg.decode_json_args("no_such_tool", {"x": "[1]"}) == {"x": "[1]"}


async def test_core_exec_doing_says_where(app, fake_llm, monkeypatch):
    monkeypatch.setattr(workplace.sys, "platform", "linux")
    await app.tool_executor.exec_tool("c1", "exec.run", {"command": "echo hi"}, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    started = [e["payload"] for e in app.bus.since(0, 100000) if e["event"] == "delta.tool_started"]
    assert started and started[0]["doing"].startswith("在 云电脑 上运行：echo hi")


# ---------- 429 ----------
@pytest.fixture
def one_model(tmp_path):
    c = load_config(tmp_path)
    tok = tmp_path / "tok"
    tok.write_text("secret")
    c.providers = [Provider("relay", "http://relay/v1", tok, ["*"])]
    c.max_retries = 1
    c.fallback = []
    c.probe_ttl_s = 0
    return c


def sse_ok():
    body = 'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())


async def test_429_waits_on_last_path_then_succeeds(one_model, monkeypatch):
    waits, calls = [], []

    async def sleep(s):
        waits.append(s)

    monkeypatch.setattr("pam.model.llm.asyncio.sleep", sleep)

    def handler(req):
        calls.append(1)
        if len(calls) <= 5:
            return httpx.Response(429, headers={"retry-after": "7"} if len(calls) == 1 else {}, json={"message": "API rate limit exceeded"})
        return sse_ok()

    with model_gate.level(model_gate.USER):  # 用户当面说话：不在模型门口等，自己按退避等
        r = await LLMClient(one_model, transport=httpx.MockTransport(handler)).chat([{"role": "user", "content": "hi"}])
    assert r.text == "ok" and len(calls) == 6
    # Retry-After 优先；之后照 Mika RetryPolicy：上限 min(8, 1·2^n)，一半固定一半随机（n = 这个后端连续出错几次）
    assert waits[0] == 7.0 and all(lo <= w <= hi for w, (lo, hi) in zip(waits[1:5], [(1, 2), (2, 4), (4, 8), (4, 8)])), waits


async def test_429_gives_up_after_budget(one_model, monkeypatch):
    waits = []

    async def sleep(s):
        waits.append(s)

    monkeypatch.setattr("pam.model.llm.asyncio.sleep", sleep)
    llm = LLMClient(one_model, transport=httpx.MockTransport(lambda req: httpx.Response(429, json={"message": "rate"})))
    with pytest.raises(LLMError) as e:
        await llm.chat([{"role": "user", "content": "hi"}])
    assert e.value.status == 429 and sum(w for w in waits if w >= 5) <= 90.0 + 1e-6


# ---------- edit 一次改多处（edits） ----------
async def test_edit_accepts_multi_edits_atomically(app):
    made = await art(app, action="create_app", title="打地鼠", files=files())
    aid = made["artifact_id"]
    ok = await art(app, action="edit", artifact_id=aid, edits=json.dumps([
        {"path": "game.js", "old_string": "30", "new_string": "60"},
        {"file": "index.html", "old_string": "开始", "new_string": "开始游戏"}], ensure_ascii=False))
    assert ok["version"] == 2 and {f["file"] for f in ok["changed_files"]} == {"game.js", "index.html"}
    root = app.ws.path(made["project_dir"])
    assert "GAME_SECONDS = 60" in (root / "game.js").read_text() and "开始游戏" in (root / "index.html").read_text()
    bad = await art(app, action="edit", artifact_id=aid, edits=[
        {"file": "game.js", "old_string": "60", "new_string": "90"}, {"file": "game.js", "old_string": "不存在", "new_string": "x"}])
    assert "edits 第 2 处" in bad["error"] and "GAME_SECONDS = 60" in (root / "game.js").read_text()  # 整次不改
    assert (await art(app, action="versions", artifact_id=aid))["total"] == 2
    miss = await art(app, action="edit", artifact_id=aid, edits=[{"file": "game.js"}])
    assert "要有 old_string" in miss["error"]


async def test_edits_rejected_with_reason_on_text_artifact(app):
    made = await art(app, action="create_file", format="markdown", title="清单", content="- 苹果\n")
    r = await art(app, action="edit", artifact_id=made["artifact_id"], edits=[{"old_string": "苹果", "new_string": "梨"}])
    assert "不认 edits" in r["error"]


async def test_versions_give_full_open_url(app, monkeypatch):
    app.cfg.internet_url = "https://familiar.example.org"
    made = await art(app, action="create_app", title="打地鼠", files=files())
    await art(app, action="edit", artifact_id=made["artifact_id"], file="game.js", old_string="30", new_string="60")
    vs = await art(app, action="versions", artifact_id=made["artifact_id"])
    assert [v["open_url"] for v in vs["versions"]] == ["https://familiar.example.org" + v["url"] for v in vs["versions"]]
    assert vs["versions"][0]["url"].endswith("/@1/index.html") and "open_url" in vs["note"]
    one = await art(app, action="version", artifact_id=made["artifact_id"], version=1)
    assert one["open_url"] == "https://familiar.example.org" + one["url"]


async def test_artifact_doing_says_where_and_what(app, monkeypatch):
    monkeypatch.setattr(workplace.sys, "platform", "linux")
    made = await art(app, action="create_app", title="打地鼠", files=files())
    await art(app, action="edit", artifact_id=made["artifact_id"], edits=[{"file": "game.js", "old_string": "30", "new_string": "60"}])
    await art(app, action="revert", artifact_id=made["artifact_id"], version=1)
    doing = [e["payload"].get("doing") for e in app.bus.since(0, 100000) if e["event"] == "delta.tool_started"]
    assert doing == ["在 云电脑 上做网页应用：打地鼠", "在 云电脑 上改：game.js", "在 云电脑 上换回：第 1 版"]
