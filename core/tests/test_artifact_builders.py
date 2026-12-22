# 产物生成工具（artifact-builders）：create_file 生成 docx/pptx/xlsx/pdf 并挂文件卡、inspect/edit 原地重建、list/delete，
# create_web_static 托管成 /v1/sites/<token>/（CSP sandbox、越界 404、下载给 zip、删除后失效）。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_artifact_builders.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import io
import json
import zipfile

import pytest

from conftest import agent_tasks, tool_call
from test_gateway import client, login  # noqa: F401  （client 是夹具）

SLIDES = [{"layout": "title", "title": "第三季度复盘", "subtitle": "产品组 · 10 月"},
          {"title": "进展", "bullets": ["上线 **3** 个功能", ["安卓", "桌面"], "留存提升 4%"], "notes": "先讲留存"},
          {"layout": "two_column", "title": "对比", "left": {"title": "之前", "bullets": ["慢"]}, "right": {"title": "之后", "bullets": ["快"]}},
          {"layout": "table", "title": "数据", "table": [["指标", "数值"], ["日活", "1200"]]}]


LAST: dict = {}


async def run(app, fake_llm, *calls, text="好了。", say="做一下"):
    fake_llm.push(*[tool_call(n, **a) for n, a in calls], text)
    LAST["n"], LAST["res"] = len(calls), await app.agent.run_turn(say, session_id="main")
    return LAST["res"]


def tool_results(fake_llm):
    """上一次 run 这一轮自己的 tool 结果（按调用顺序），取自 run_turn 的返回值。
    不从假 LLM 最后一次请求的上下文里倒数：这一轮没走到最后一步时，那里倒数出来的是上一轮的结果（偶发 KeyError 'actions' 就是这样来的）。"""
    res = LAST["res"]
    assert res["status"] == "done", f"这一轮没正常结束：{res['status']} {res.get('error')}；工具 {[(c['name'], c['status'], c['content'][:200]) for c in res['tool_calls']]}"
    assert len(res["tool_calls"]) == LAST["n"], [(c["name"], c["status"]) for c in res["tool_calls"]]
    return [json.loads(c["content"]) for c in res["tool_calls"]]


async def test_office_files_cards_inspect_edit_list_delete(app, fake_llm):
    res = await run(app, fake_llm,
                    ("artifact.create_file", {"format": "pptx", "title": "Q3 复盘", "slides": SLIDES}),
                    ("artifact.create_file", {"format": "docx", "title": "会议纪要", "content": "# 会议纪要\n\n## 决定\n- 下周发版\n- **负责人**：小王\n\n| 项 | 状态 |\n|---|---|\n| A | 完成 |\n\n见 [文档](https://example.com)"}),
                    ("artifact.create_file", {"format": "xlsx", "title": "预算", "sheets": [{"name": "十月", "rows": [["项目", "金额"], ["房租", 3000], ["吃饭", 1500], ["合计", "=SUM(B2:B3)"]],
                                                                                         "number_formats": {"B": "#,##0"}, "chart": {"type": "bar", "categories": 0, "values": [1]}}]}),
                    ("artifact.create_file", {"format": "key", "title": "x"}))
    pptx, docx_, xlsx, bad = tool_results(fake_llm)
    assert "format 只能是" in bad["error"]
    cards = [p["data"] for p in res["presentations"]]
    assert [c["name"] for c in cards] == ["Q3 复盘.pptx", "会议纪要.docx", "预算.xlsx"]
    assert all(c["path"].startswith("outputs/") and c["url"].endswith("/file") for c in cards)
    assert cards[0]["pages"] == 4 and cards[0]["page_unit"] == "slides" and cards[0]["kind"] == "pptx"
    assert pptx["embed_token"] and pptx["pages"] == 4 and cards[2]["pages"] == 1
    # 文件属性里不留生成库的名字
    from docx import Document
    from openpyxl import load_workbook
    from pptx import Presentation

    d = Document(str(app.ws.path("outputs/会议纪要.docx")))
    assert d.core_properties.author == "" and [p.text for p in d.paragraphs][:2] == ["会议纪要", "决定"] and len(d.tables) == 1
    assert Presentation(str(app.ws.path("outputs/Q3 复盘.pptx"))).core_properties.author == ""
    wb = load_workbook(str(app.ws.path("outputs/预算.xlsx")))
    assert wb["十月"]["B4"].value == "=SUM(B2:B3)" and wb["十月"]["A1"].font.b and wb["十月"].freeze_panes == "A2"
    # app.xml 不留库名 / 模板名 / 4:3，created 不是模板自带的 2013 年
    for f in ("Q3 复盘.pptx", "会议纪要.docx", "预算.xlsx"):
        with zipfile.ZipFile(app.ws.path(f"outputs/{f}")) as z:
            appx, core = z.read("docProps/app.xml").decode(), z.read("docProps/core.xml").decode()
        assert not any(w in appx for w in ("Openpyxl", "Microsoft", "Normal.dotm", "4:3")) and "2013-" not in core, f
    with zipfile.ZipFile(app.ws.path("outputs/Q3 复盘.pptx")) as z:
        assert "<Slides>4</Slides>" in z.read("docProps/app.xml").decode()
    # 联网函数的公式按文字存
    await run(app, fake_llm, ("artifact.create_file", {"format": "xlsx", "title": "注入", "sheets": [{"rows": [["a"], ["=WEBSERVICE(\"http://x\")"], ["=1+1"]]}]}))
    inj = tool_results(fake_llm)[0]
    ws = load_workbook(str(app.ws.path("outputs/注入.xlsx")))["Sheet1"]
    assert ws["A2"].data_type == "s" and ws["A3"].data_type == "f" and inj["warnings"]

    # inspect → edit（改生成时的内容，原地重建，同一个 artifact_id）
    aid = pptx["artifact_id"]
    await run(app, fake_llm, ("artifact.inspect", {"artifact_id": aid}),
              ("artifact.edit", {"artifact_id": aid, "old_string": "留存提升 4%", "new_string": "留存提升 6%"}),
              ("artifact.edit", {"artifact_id": aid, "old_string": "不存在"}),
              ("artifact.inspect", {"artifact_id": aid}))
    ins, ed, miss, ins2 = tool_results(fake_llm)
    assert [s["title"] for s in ins["slides"]] == ["第三季度复盘", "进展", "对比", "数据"] and ins["slides"][1]["notes"] == "先讲留存" and ins["editable"]
    assert ed["updated"] and ed["artifact_id"] == aid and ed["embed_token"] != pptx["embed_token"]
    # 已挂在聊天里的旧卡换成新数据
    old_card = next(p for p in res["presentations"] if p["data"]["artifact_id"] == aid)
    assert app.presentations.get(old_card["presentation_id"])["data"]["mtime"] >= old_card["data"]["mtime"]
    assert app.presentations.get(old_card["presentation_id"])["data"]["size"] == app.ws.path("outputs/Q3 复盘.pptx").stat().st_size
    assert "没找到" in miss["error"]
    assert "留存提升 6%" in ins2["slides"][1]["text"] and ins2["source"]["slides"][1]["bullets"][2] == "留存提升 6%"
    # exec 写出来的 pptx 不能原地改，inspect 照样能看
    docx_path = app.ws.path("outputs/会议纪要.docx")
    docx_bytes = docx_path.read_bytes()
    app.ws.path("outputs/外来.txt").write_text("hello")
    await run(app, fake_llm, ("artifact.inspect", {"path": "outputs/外来.txt"}), ("artifact.list", {"kind": "slides"}),
              ("artifact.delete", {"artifact_id": docx_["artifact_id"], "confirmed": True}), ("artifact.list", {}), say="把会议纪要删了")
    ext, lst, dele, lst2 = tool_results(fake_llm)
    assert ext["text"] == "hello"
    assert [x["artifact_id"] for x in lst["artifacts"]] == [aid]
    assert dele["deleted"] and dele["trashed"] and docx_["artifact_id"] not in [x["artifact_id"] for x in lst2["artifacts"]] and xlsx["artifact_id"] in [x["artifact_id"] for x in lst2["artifacts"]]
    # 软删保留文件和内容；同名生成避让原路径，恢复后仍是原来的产物。
    assert app.tools.get("artifact.delete").audiences == frozenset({"chat", "side"})
    assert docx_path.read_bytes() == docx_bytes
    assert docx_["artifact_id"] in [x["artifact_id"] for x in app.artifacts.trashed()]
    await run(app, fake_llm, ("artifact.create_file", {"format": "docx", "title": "会议纪要", "content": "# 新"}))
    again = tool_results(fake_llm)[0]
    assert again["name"] == "会议纪要 (2).docx" and again["artifact_id"] != docx_["artifact_id"]
    await run(app, fake_llm, ("artifact", {"action": "restore", "artifact_id": docx_["artifact_id"]}), ("artifact.list", {}))
    restored, lst3 = tool_results(fake_llm)
    assert restored["restored"] and restored["artifact_id"] == docx_["artifact_id"]
    assert docx_["artifact_id"] in [x["artifact_id"] for x in lst3["artifacts"]]
    assert docx_["artifact_id"] not in [x["artifact_id"] for x in app.artifacts.trashed()]
    assert docx_path.read_bytes() == docx_bytes
    duplicate_path = app.ws.path("outputs/会议纪要 (2).docx")
    assert duplicate_path.is_file()
    # 不适用的字段报错；改标题时文件名跟着改
    await run(app, fake_llm, ("artifact.edit", {"artifact_id": again["artifact_id"], "html": "<p>x</p>"}),
              ("artifact.edit", {"artifact_id": again["artifact_id"], "title": "周会纪要", "content": "# 周会\n\n- 一"}))
    bad_html, renamed = tool_results(fake_llm)
    assert "不认 html" in bad_html["error"]
    assert renamed["name"] == "周会纪要.docx" and app.ws.path("outputs/周会纪要.docx").is_file() and not duplicate_path.exists()
    assert docx_path.read_bytes() == docx_bytes


async def test_pdf(app, fake_llm):
    from playwright.async_api import async_playwright

    try:
        async with async_playwright() as pw:
            await (await pw.chromium.launch()).close()
    except Exception:  # noqa: BLE001
        pytest.skip("本机没有 Playwright Chromium")
    res = await run(app, fake_llm, ("artifact.create_file", {"format": "pdf", "title": "旅行清单", "content": "# 旅行清单\n\n- 护照\n- 充电器\n\n" + "正文。" * 800}))
    card = res["presentations"][0]["data"]
    assert card["name"] == "旅行清单.pdf" and card["mime"] == "application/pdf" and card["pages"] >= 2
    await run(app, fake_llm, ("artifact.inspect", {"artifact_id": card["artifact_id"]}))
    assert "护照" in tool_results(fake_llm)[0]["text"]
    from pypdf import PdfReader

    meta = dict(PdfReader(str(app.ws.path(card["path"]))).metadata or {})
    assert meta.get("/Title") == "旅行清单" and not meta.get("/Creator") and not meta.get("/Producer")
    # 整页 HTML 引用工作区外的本地文件：打印不进去；工作区里的相对路径照常
    app.ws.path("outputs/pic.txt").write_text("工作区里的字")
    await run(app, fake_llm, ("artifact.create_file", {"format": "pdf", "title": "越界", "html": "<p>正文</p><iframe src='file:///etc/hosts'></iframe>"
                                                       "<iframe src='/outputs/pic.txt'></iframe><iframe src='/../../etc/hosts'></iframe>"}))
    txt = "\n".join(pg.extract_text() or "" for pg in PdfReader(str(app.ws.path("outputs/越界.pdf"))).pages)
    assert "localhost" not in txt
    # 打印关 JS、断外网：页面脚本读不到工作区文件、外链图片不去请求
    app.ws.path("USER.md").write_text("秘密画像")
    await run(app, fake_llm, ("artifact.create_file", {"format": "pdf", "title": "脚本", "html": "<p id=x>正本</p><script>fetch('/USER.md').then(r=>r.text())"
                                                       ".then(t=>document.getElementById('x').textContent=t)</script><img src='https://example.com/t.png'>"}))
    txt = "\n".join(pg.extract_text() or "" for pg in PdfReader(str(app.ws.path("outputs/脚本.pdf"))).pages)
    assert "正本" in txt and "秘密" not in txt
    # 另存 PDF（invoke_action export_pdf）：pptx 一页一张
    await run(app, fake_llm, ("artifact.create_file", {"format": "pptx", "title": "两页", "slides": [{"layout": "title", "title": "封面"}, {"title": "正文", "bullets": ["一"]}]}))
    deck = tool_results(fake_llm)[0]
    await run(app, fake_llm, ("artifact.actions", {"artifact_id": deck["artifact_id"]}),
              ("artifact.invoke", {"artifact_id": deck["artifact_id"], "operation": "export_pdf"}),
              ("artifact.invoke", {"artifact_id": deck["artifact_id"], "operation": "nope"}))
    acts, exp, nope = tool_results(fake_llm)
    assert [x["action"] for x in acts["actions"]] == ["export_pdf", "rebuild"] and exp["name"] == "两页.pdf" and "没有 nope" in nope["error"]
    pdf = PdfReader(str(app.ws.path("outputs/两页.pdf")))
    assert len(pdf.pages) == 2 and "封" in (pdf.pages[0].extract_text() or "")
    # 缩略图：pptx 首页 PNG，缓存到 data_dir/cache/thumbs
    from pam.works.office_preview import thumbnail

    out = await thumbnail(app.ws.path("outputs/两页.pptx"), app.cfg.data_dir / "cache" / "thumbs" / "t.png")
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


async def test_web_static_hosting(client, app, fake_llm):  # noqa: F811
    tok = (await login(client, app))["access_token"]
    files = [{"path": "index.html", "content": "<!doctype html><title>记账</title><link rel=stylesheet href=css/app.css><script src=app.js></script>"},
             {"path": "css/app.css", "content": "body{color:#222}"}, {"path": "app.js", "content": "localStorage.x=1"}]
    res = await run(app, fake_llm, ("artifact.create_web", {"title": "记账小工具", "files": files}),
                    ("artifact.create_web", {"title": "坏", "files": [{"path": "../x.html", "content": ""}]}))
    ok, bad = tool_results(fake_llm)
    assert "不合法" in bad["error"]
    card = res["presentations"][0]["data"]
    assert card["viewer"] == "site" and card["files"] == 3 and card["download_name"] == "记账小工具.zip" and card["site_url"] == ok["site_url"]
    assert card["site_url"].startswith("/v1/sites/") and card["site_url"].endswith("/index.html") and card["summary"] == "记账"
    assert not app.artifacts.collect("main", 0)  # 站内文件不会被逐个登记成产物
    base = card["site_url"].rsplit("/", 1)[0]
    r = await client.get(card["site_url"])  # 能力地址：不带令牌也能开
    page = await r.text()
    assert r.status == 200 and "记账" in page and "defineProperty(window,'localStorage'" in page
    assert r.headers["Content-Security-Policy"].startswith("sandbox allow-scripts") and r.headers["Referrer-Policy"] == "no-referrer"
    r = await client.get(base + "/css/app.css")
    assert r.status == 200 and r.headers["Content-Type"] == "text/css; charset=utf-8"
    assert (await client.get(base + "/", allow_redirects=False)).status == 200
    assert "/~" in base and (await client.get(base, allow_redirects=False)).headers["Location"] == base + "/"  # 地址带内容指纹（A10）
    assert (await client.get(base.rsplit("/", 1)[0], allow_redirects=False)).status == 301
    assert (await client.get(base + "/%2e%2e/%2e%2e/MEMORY.md")).status == 404
    r = await client.get(base + "/nope.html")  # 站里没有的页面：给用户看的 HTML，不是 JSON
    assert r.status == 404 and "这个页面不在网页里" in await r.text()
    assert (await client.get("/v1/sites/" + "A" * 24 + "/index.html")).status == 404
    # 下载：整站 zip；inline 跳到托管地址
    h = {"Authorization": f"Bearer {tok}"}
    r = await client.get(card["url"], headers=h)
    assert r.headers["Content-Type"] == "application/zip"
    assert sorted(zipfile.ZipFile(io.BytesIO(await r.read())).namelist()) == ["app.js", "css/app.css", "index.html"]
    r = await client.get(card["url"] + "?inline=1", headers=h, allow_redirects=False)
    assert r.status == 302 and r.headers["Location"] == card["site_url"]
    # edit：改一个文件、加一个文件
    await run(app, fake_llm, ("artifact.edit", {"artifact_id": ok["artifact_id"], "file": "css/app.css", "old_string": "#222", "new_string": "#000"}),
              ("artifact.edit", {"artifact_id": ok["artifact_id"], "files": [{"path": "data.json", "content": "[]"}]}),
              ("artifact.inspect", {"artifact_id": ok["artifact_id"]}))
    e1, e2, ins = tool_results(fake_llm)
    assert e1["updated"] and e2["updated"] and [f["path"] for f in ins["files"]] == ["app.js", "css/app.css", "data.json", "index.html"]
    assert "#000" in await (await client.get(base + "/css/app.css")).text()
    # localStorage 代存：POST 存盘，下次打开注入初值；存盘文件不对外、不进 zip
    site_root = base.rsplit("/", 1)[0]  # 页面数据存盘地址在站点根（注入脚本里写的是绝对地址），不在 ~<指纹>/ 下
    assert (await client.post(site_root + "/.storage", data='{"todo":"[1,2]"}', headers={"Content-Type": "text/plain"})).status == 204
    assert '"todo": "[1,2]"' in await (await client.get(card["site_url"])).text()
    assert (await client.get(base + "/.storage.json")).status == 404
    assert (await client.post(site_root + "/.storage", data="[]")).status == 400
    assert "files" in ins and ".storage.json" not in [f["path"] for f in site_files_of(app, card)]
    # edit 半路失败整站还原（old_string 没找到时前面写的文件也不留）；覆盖同名文件不重复算大小
    await run(app, fake_llm, ("artifact.edit", {"artifact_id": ok["artifact_id"], "files": [{"path": "new.js", "content": "1"}], "old_string": "不存在"}),
              ("artifact.edit", {"artifact_id": ok["artifact_id"], "content": "x"}))
    fail, bad_field = tool_results(fake_llm)
    assert "没找到" in fail["error"] and "new.js" not in [f["path"] for f in site_files_of(app, card)]
    assert "不认 content" in bad_field["error"]
    from pam.works import builders

    root = app.ws.path(site_dir(card))
    big = "x" * (12 << 20)
    assert builders.write_site_files(app, root, [{"path": "big.txt", "content": big}]) >= 12 << 20
    builders.write_site_files(app, root, [{"path": "big.txt", "content": big}], sum(f["size"] for f in builders.site_files(root)))
    # 单文件网页下载名是「标题.html」，不是 index.html
    await run(app, fake_llm, ("artifact.create_web", {"title": "单页", "files": [{"path": "index.html", "content": "<p>1</p>"}]}))
    one = tool_results(fake_llm)[0]
    r = await client.get(f"/v1/artifacts/{one['artifact_id']}/file", headers={"Authorization": f"Bearer {tok}"})
    assert r.status == 200 and "index.html" not in r.headers["Content-Disposition"] and ".html" in r.headers["Content-Disposition"]
    # 原文：网页产物跳到托管地址
    r = await client.get(f"/v1/artifacts/{ok['artifact_id']}/raw?access_token={tok}", allow_redirects=False)
    assert r.status == 302 and r.headers["Location"] == app.artifacts.file_info(app.artifacts._live(ok["artifact_id"]))["site_url"] != card["site_url"]
    # 删除后链接失效，站点目录保留；恢复后原链接与页面内容重新可用
    await run(app, fake_llm, ("artifact.delete", {"artifact_id": ok["artifact_id"], "confirmed": True}), say="删掉这个网页")
    assert tool_results(fake_llm)[0]["trashed"]
    r = await client.get(card["site_url"])  # 删了：给用户看的 HTML 页，不是 JSON
    assert r.status == 404 and r.headers["Content-Type"].startswith("text/html") and "这个网页已删除" in await r.text()
    assert root.is_dir() and (root / "index.html").is_file()
    await run(app, fake_llm, ("artifact", {"action": "restore", "artifact_id": ok["artifact_id"]}))
    restored = tool_results(fake_llm)[0]
    r = await client.get(card["site_url"])
    page = await r.text()
    assert restored["restored"] and restored["artifact_id"] == ok["artifact_id"] and r.status == 200
    assert "记账" in page and '"todo": "[1,2]"' in page
    assert "#000" in await (await client.get(base + "/css/app.css")).text()


def site_files_of(app, card):
    from pam.works import builders

    return builders.site_files(app.ws.path(site_dir(card)))


def site_dir(card):
    return "/".join(card["site_url"].split("/v1/")[1].split("/")[:2])  # sites/<token>；地址里后面是 ~<指纹>/入口



async def test_preview_delete_rules_and_subagent(app, fake_llm):
    """office 预览页、old_string 不碰结构字段、edit 认 page_size/accent、inspect.editable 与 edit 一致、删除要确认、子 agent 卡交回父会话、界面删除彻底清文件。"""
    from pam.works.office_preview import preview_html
    from pam.base.tool_api import ToolContext

    await run(app, fake_llm,
              ("artifact.create_file", {"format": "pptx", "title": "版式", "accent": "#D24726", "slides": [
                  {"layout": "table", "title": "表", "table": [["table", "bar"], ["1", "2"]]}]}),
              ("artifact.create_file", {"format": "docx", "title": "深标题", "content": "# 一\n\n##### 五级\n\n###### 六级\n\n| a |\n|---|\n| b |"}),
              ("artifact.create_file", {"format": "xlsx", "title": "图表", "sheets": [{"rows": [["bar", "n"], ["x", 1], ["合计", "=SUM(B2:B2)"]],
                                                                                    "chart": {"type": "bar", "categories": 0, "values": [1]}}]}))
    deck, doc, xl = tool_results(fake_llm)
    from docx import Document
    from pptx import Presentation

    styles = [p.style.name for p in Document(str(app.ws.path("outputs/深标题.docx"))).paragraphs]
    assert "Heading 5" in styles and "Heading 6" in styles
    tbl = next(sh for sh in Presentation(str(app.ws.path("outputs/版式.pptx"))).slides[0].shapes if sh.has_table).table
    assert str(tbl.cell(0, 0).fill.fore_color.rgb) == "D24726"
    # 预览 HTML：不带脚本，标题层级、表格、页码都在
    h = preview_html(app.ws.path("outputs/深标题.docx"))
    assert "<h5>" in h and "<h6>" in h and "<table>" in h and "<script" not in h
    hp = preview_html(app.ws.path("outputs/版式.pptx"))
    assert "class='slide'" in hp and "table" in hp and "#D24726" in hp
    hx = preview_html(app.ws.path("outputs/图表.xlsx"))
    assert "=SUM(B2:B2)" in hx and "合计" in hx
    card = app.artifacts.card(app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (deck["artifact_id"],)))
    assert card["preview_url"].endswith("/preview") and card["thumb_url"].endswith("/thumb")
    # old_string 只换正文：版式名、图表类型不动
    await run(app, fake_llm, ("artifact.edit", {"artifact_id": deck["artifact_id"], "old_string": "table", "new_string": "表头"}),
              ("artifact.edit", {"artifact_id": xl["artifact_id"], "old_string": "bar", "new_string": "柱"}),
              ("artifact.edit", {"artifact_id": xl["artifact_id"], "old_string": "SUM", "new_string": "MAX"}),
              ("artifact.edit", {"artifact_id": deck["artifact_id"], "accent": "#217346"}),
              ("artifact.inspect", {"artifact_id": deck["artifact_id"]}))
    e1, e2, e3, e4, ins = tool_results(fake_llm)
    assert e1["updated"] and ins["source"]["slides"][0]["layout"] == "table" and ins["source"]["slides"][0]["table"][0][0] == "表头"
    assert e2["updated"] and "没找到" in e3["error"] and e4["updated"] and ins["source"]["accent"] == "#217346"
    from pam.works.builders import load_spec

    assert load_spec(app, xl["artifact_id"])["sheets"][0]["chart"]["type"] == "bar"
    # .yaml 文本产物：inspect 说能改，edit 也真能改
    app.ws.path("outputs/c.yaml").write_text("a: 1\n")
    y = app.artifacts.register("outputs/c.yaml")
    await run(app, fake_llm, ("artifact.inspect", {"artifact_id": y["artifact_id"]}),
              ("artifact.edit", {"artifact_id": y["artifact_id"], "old_string": "1", "new_string": "2"}))
    yi, ye = tool_results(fake_llm)
    assert yi["editable"] and ye["updated"]
    # 删除：没 confirmed 不删；不是用户对话的轮次不删
    await run(app, fake_llm, ("artifact.delete", {"artifact_id": doc["artifact_id"]}))
    ask = tool_results(fake_llm)[0]
    assert ask["needs_confirmation"] and app.ws.path("outputs/深标题.docx").exists()
    r = await app.tool_executor.exec_tool("c", "artifact.delete", {"artifact_id": doc["artifact_id"], "confirmed": True}, ToolContext(session_id="main", origin="proactive", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    assert "只能在用户的对话里" in r["content"] and app.ws.path("outputs/深标题.docx").exists()
    # 界面删除保持硬删：从登记与回收站移除，并清理生成文件
    from pam.entry.rpc import Rpc

    await Rpc(app, lambda *a, **k: None).call("artifacts.remove", {"artifact_id": doc["artifact_id"]}, None)
    assert not app.ws.path("outputs/深标题.docx").exists()
    # 子 agent 的文件卡与最终答复由后台 handoff 回合交回。
    started, release = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        if any(m["role"] == "user" and "[子任务]" in (m.get("content") or "") for m in messages):
            started.set()
            await release.wait()

    fake_llm.hook = hook
    fake_llm.push(tool_call("subagent.spawn", task="做一份清单 docx"), "我派一个去做清单。",
                  tool_call("artifact.create_file", format="docx", title="子清单", content="- 牛奶"), "做好了。",
                  "清单在这里。")
    try:
        dispatched = await asyncio.wait_for(app.agent.run_turn("帮我做个清单", session_id="main"), 5)
        await asyncio.wait_for(started.wait(), 5)
        child = app.db.one("SELECT agent_id, status FROM subagents ORDER BY created_at DESC LIMIT 1")
        assert dispatched["status"] == "done" and "我派一个去做清单。" in dispatched["text"]
        assert child["status"] == "running" and not [p for p in dispatched["presentations"] if p["kind"] == "file"]
        release.set()
        await asyncio.wait_for(app.subagents.tasks[child["agent_id"]], 5)
        if agent_tasks():
            await asyncio.wait_for(asyncio.gather(*list(agent_tasks())), 5)
        row = app.db.one("SELECT status, delivered, result FROM subagents WHERE agent_id=?", (child["agent_id"],))
        assert row["status"] == "succeeded" and row["delivered"] == 1 and "[[widget:" in row["result"]
        files = app.db.all("SELECT p.session_id, m.session_id AS message_session_id, p.data, m.meta FROM presentations p "
                           "JOIN messages m ON m.message_id=p.message_id WHERE p.kind='file' AND json_extract(p.data,'$.name')='子清单.docx'")
        assert len(files) == 1 and files[0]["session_id"] == "main" and files[0]["message_session_id"] == "main"
        assert json.loads(files[0]["data"])["name"] == "子清单.docx" and json.loads(files[0]["meta"])["origin"] == "handoff"
        assert any(x["content"] == "清单在这里。" and json.loads(x["meta"]).get("origin") == "handoff"
                   for x in app.session_store.history("main") if x["role"] == "assistant")
    finally:
        release.set()
        tasks = [task for task in [*app.subagents.tasks.values(), *agent_tasks()] if not task.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_stop_while_building_office_file_leaves_nothing(app, fake_llm, monkeypatch):
    """T-183：按停止时正在生成的 docx 一起停：不出半个文件的卡、不留占名字的文件，下一轮也不会冒出来"""
    import threading

    from pam.works import builders

    started, release = threading.Event(), threading.Event()
    real = builders.BUILD["docx"]

    def slow(app_, spec, out):
        started.set()
        release.wait(10)
        out.write_bytes(b"half")  # 线程停不下来：取消后它照样写完
        return {}

    monkeypatch.setitem(builders.BUILD, "docx", slow)
    fake_llm.push(tool_call("artifact.create_file", format="docx", title="周报", content="# 周报"))
    t = asyncio.ensure_future(app.agent.run_turn("写周报", session_id="main"))
    await asyncio.to_thread(started.wait, 10)
    assert app.agent.cancel("main")
    res = await asyncio.wait_for(t, 10)
    assert res["status"] == "cancelled"
    release.set()
    outs = app.ws.path("outputs")
    for _ in range(100):
        if not list(outs.glob(".*")):
            break
        await asyncio.sleep(0.05)
    assert not outs.exists() or [p.name for p in outs.iterdir()] == []
    assert not app.db.one("SELECT 1 FROM artifacts WHERE path LIKE 'outputs/周报%'")
    assert builders.free_rel(app, "outputs", "周报.docx") == "outputs/周报.docx"  # 名字没被占
    monkeypatch.setitem(builders.BUILD, "docx", real)
    await run(app, fake_llm, ("artifact.create_file", {"format": "docx", "title": "周报", "content": "# 周报"}))
    tool_results(fake_llm)
    assert [r["path"] for r in app.db.all("SELECT path FROM artifacts WHERE path LIKE 'outputs/周报%'")] == ["outputs/周报.docx"]
