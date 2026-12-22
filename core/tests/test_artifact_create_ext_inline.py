# artifact.create 的 ext（AP-22）与 HTML 相对路径资源内联（artifacts-preview C1 C2 §5）。
# 跑法：uv run pytest tests/test_artifact_create_ext_inline.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import base64
import json

from pam.works import artifacts as arts_mod
from pam.base.tool_api import ToolContext


async def test_code_ext_and_type(app):
    out = await app.tool_executor.exec_tool("c", "artifact.create_file", {"title": "抓取脚本", "content": "# 注释\nprint(1)\n", "kind": "code", "ext": "python"},
                                    ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    r = json.loads(out["content"])
    assert r["path"].endswith(".py"), r
    row = app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (r["artifact_id"],))
    assert row["kind"] == "code"
    item = next(x for x in app.artifacts.list_items() if x["artifact_id"] == r["artifact_id"])
    assert item["ext"] == "py" and item["type"] == "code" and item["preview"].startswith("# 注释")
    # 只给 ext 不给 kind 也按代码存；不认识的语言退回 .txt，仍是 code
    assert app.artifacts.create("a", "x", ext=".TS")["path"].endswith(".ts")
    b = app.artifacts.create("b", "x", "code", ext="brainfuck")
    assert b["path"].endswith(".txt")
    assert app.db.one("SELECT kind FROM artifacts WHERE artifact_id=?", (b["artifact_id"],))["kind"] == "code"
    # 没有 ext 的 markdown 照旧
    assert app.artifacts.create("c", "# x")["path"].endswith(".md")
    assert arts_mod.mime_of("a.kt") == "text/plain" and arts_mod.is_text("a.rs")
    # AP-22 新增的代码后缀：登记进来（kind 不是 code）也认成 code，和 CODE_EXT 一致
    for ext in ("c", "cpp", "rb", "php", "lua", "toml", "dart", "vue", "svelte"):
        app.ws.write(f"outputs/x.{ext}", "x")
        reg = app.artifacts.register(f"outputs/x.{ext}")
        assert next(x for x in app.artifacts.list_items() if x["artifact_id"] == reg["artifact_id"])["type"] == "code", ext
    assert all(arts_mod.TYPE_OF_EXT[f".{e}"] == "code" for e in arts_mod.CODE_EXT - {"txt"})


def test_inline_relative_assets(app, tmp_path):
    ws = app.ws
    ws.write("outputs/deck/img/a.png", "")
    (ws.path("outputs/deck/img/a.png")).write_bytes(b"\x89PNG fake")
    ws.write("outputs/deck/style.css", "body{background:url('img/a.png')}</style>")
    ws.write("outputs/deck/app.js", "var s='</script>';")
    ws.write(".secret.png", "nope")
    html = ('<html><head><link rel="stylesheet" href="style.css"><script src="app.js"></script></head>'
            '<body><img src="img/a.png" alt="x"><img src="https://e.com/b.png"><img src="../../.secret.png">'
            '<img src="missing.png"><div style="background:url(img/a.png)"></div><a href="#s2">2</a></body></html>')
    ws.write("outputs/deck/index.html", html)
    a = app.artifacts.register("outputs/deck/index.html")
    out = ws.path(a["path"]).read_text()
    uri = "data:image/png;base64," + base64.b64encode(b"\x89PNG fake").decode()
    assert f'<img src="{uri}" alt="x">' in out
    assert "<style>body{background:url(" + uri + ")}<\\/style></style>" in out
    assert "<script>var s='<\\/script>';</script>" in out
    assert 'src="https://e.com/b.png"' in out and 'src="../../.secret.png"' in out and 'src="missing.png"' in out
    assert f'style="background:url({uri})"' in out and 'href="#s2"' in out
    # 再登记一次不再改（幂等）
    app.artifacts.register("outputs/deck/index.html")
    assert ws.path(a["path"]).read_text() == out


def test_create_html_inlines_and_sites_untouched(app):
    app.ws.write("outputs/logo.svg", "<svg xmlns='http://www.w3.org/2000/svg'/>")
    r = app.artifacts.create("演示", '<img src="outputs/logo.svg"><img src="/outputs/logo.svg">', "html")
    out = app.ws.path(r["path"]).read_text()
    assert out.count("data:image/svg+xml;base64,") == 2
    app.ws.write("sites/tok/index.html", '<img src="a.png">')
    app.ws.write("sites/tok/a.png", "x")
    app.artifacts.register("sites/tok/index.html")
    assert app.ws.path("sites/tok/index.html").read_text() == '<img src="a.png">'


def test_inline_several_attrs_in_one_tag(app):
    ws = app.ws
    ws.path("outputs/v/img").mkdir(parents=True, exist_ok=True)
    ws.path("outputs/v/img/a.png").write_bytes(b"PNG-A")
    ws.path("outputs/v/img/b.png").write_bytes(b"PNG-B")
    ws.path("outputs/v/img/v.mp4").write_bytes(b"MP4")
    ws.write("outputs/v/index.html", '<video poster="img/a.png" src="img/v.mp4"></video>'
                                      '<img src="img/a.png" srcset="img/a.png 1x, img/b.png 2x, https://e.com/c.png 3x">'
                                      '<img srcset="missing.png 2x">')
    a = app.artifacts.register("outputs/v/index.html")
    out = ws.path(a["path"]).read_text()
    png_a = "data:image/png;base64," + base64.b64encode(b"PNG-A").decode()
    png_b = "data:image/png;base64," + base64.b64encode(b"PNG-B").decode()
    mp4 = "data:video/mp4;base64," + base64.b64encode(b"MP4").decode()
    assert f'<video poster="{png_a}" src="{mp4}"></video>' in out
    assert f'srcset="{png_a} 1x, {png_b} 2x, https://e.com/c.png 3x"' in out and f'<img src="{png_a}"' in out
    assert '<img srcset="missing.png 2x">' in out
    app.artifacts.register("outputs/v/index.html")
    assert ws.path(a["path"]).read_text() == out
