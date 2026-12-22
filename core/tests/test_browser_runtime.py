# 浏览器运行时增量：像素程序实际点击、超时退出，以及裁剪后标注坐标。
# 用法：pytest tests/test_browser_runtime.py；只用本机 Chromium 和内存页面，不访问外部服务。
import asyncio

import pytest
from PIL import Image

from pam.browser.runtime import ActionRefused, BrowserRuntime
from browser_env import skip_unless_live_display


@pytest.fixture(autouse=True)
def _own_display_slots(monkeypatch):
    """云浏览器的虚拟显示槽位（显示号 / VNC 端口 / websockify 端口）只在本进程里记账，「查到空闲 → 真起进程」之间别的进程也能挑中同一个槽位：
    整批并发（xdist 每个 worker 一个进程）时两个 worker 抢到同一槽位，一方的 x11vnc / websockify 起不来，或连到了对方的画面（这几条浏览器用例偶发的根因）。
    每个 worker 用自己的号段，互不相交；产品里一台机器只有一个 Core 进程，不受影响。"""
    import os

    from pam.browser import runtime

    n = int("".join(c for c in os.environ.get("PYTEST_XDIST_WORKER", "") if c.isdigit()) or 0)
    monkeypatch.setattr(runtime, "DISPLAY_BASE", 400 + n * 64)
    monkeypatch.setattr(runtime, "VNC_BASE", 20000 + n * 64)
    monkeypatch.setattr(runtime, "WS_BASE", 22500 + n * 64)


async def test_program_clicks_from_rgba_frame_and_cleans_runner(tmp_path):
    skip_unless_live_display()  # 真起浏览器：xvfb 模式下要 Xvfb + x11vnc + websockify
    rt = await BrowserRuntime.start("browser-task:program", tmp_path / "runtime")
    try:
        page = rt.page("t1")
        await page.set_content('<button style="width:150px;height:90px" onclick="this.textContent=\'clicked\'">ready</button>')
        out = await rt.act_program("t1", """function step(frame) {
            if (typeof document !== 'undefined') throw new Error('unexpected DOM');
            if (frame.pixels.length !== frame.width * frame.height * 4) throw new Error('bad frame');
            return {steps: [{kind:'move',x:30,y:30},{kind:'down'},{kind:'up'}], done:true};
        }""")
        assert out == {"frames": 1, "steps": 3, "done": True}
        assert await page.locator("button").inner_text() == "clicked"
        assert len(rt.browser.contexts) == 1 and len(rt.context.pages) == 1
    finally:
        await rt.close()


async def test_program_infinite_loop_times_out_and_browser_still_works(tmp_path):
    skip_unless_live_display()  # 真起浏览器（同上）
    rt = await BrowserRuntime.start("browser-task:timeout", tmp_path / "runtime")
    try:
        with pytest.raises(ActionRefused) as err:
            await asyncio.wait_for(rt.act_program("t1", "function step(frame) { while (true) {} }", 500), 5)
        assert err.value.reason == "page_unresponsive"
        assert len(rt.browser.contexts) == 1
        await rt.page("t1").set_content("<p>still works</p>")
        assert (await rt.view("t1", mode="text"))["text"] == "still works"
    finally:
        await rt.close()


async def test_image_annotations_use_original_coordinates(tmp_path):
    rt = BrowserRuntime("browser-task:image", tmp_path)
    (tmp_path / "screens").mkdir()
    Image.new("RGB", (200, 200), "white").save(tmp_path / "screens" / "act_0001.jpg")
    rt._n = 1
    result = await rt.observe_image("t1", {
        "source": {"screenshot": "act_0001"},
        "crop": {"x": 100, "y": 100, "width": 50, "height": 50}, "scale": 2,
        "annotations": [{"points": [[110, 110], [110, 110], [300, 300]]}],
    })
    assert result["width"] == result["height"] == 100
    assert result["duplicate_points"] == 1 and result["outside_points"] == 1
    with Image.open(result["path"]) as img:
        r, g, b = img.getpixel((20, 20))
        assert r > 180 and g < 80 and b < 80
    with pytest.raises(ActionRefused):
        await rt.observe_image("t1", {"source": {"screenshot": "../../secret"}})


async def test_auto_view_reports_snapshot_failure_and_returns_text(tmp_path, monkeypatch):
    skip_unless_live_display()  # 真起浏览器（同上）
    from unittest.mock import AsyncMock

    rt = await BrowserRuntime.start("browser-task:snapshot", tmp_path / "runtime")
    try:
        page = rt.page("t1")
        await page.set_content("<p>可读正文</p>")
        body = page.locator("body")
        monkeypatch.setattr(body, "aria_snapshot", AsyncMock(side_effect=TimeoutError("snapshot unavailable")))
        monkeypatch.setattr(page, "locator", lambda selector: body)
        view = await rt.view("t1")
        assert view["content"] == "可读正文"
        assert "snapshot unavailable" in view["snapshot_error"]
        assert "screenshot" in view
    finally:
        await rt.close()


async def test_submit_probe_marks_station_picker_not_composer(tmp_path):
    """12306 出发站输入框（「请输入或选择出发站，按回车确认输入」）是选择框：回车选候选，不算对外提交；普通填了字的输入框照旧不是。"""
    skip_unless_live_display()  # 真起浏览器（同上）
    rt = await BrowserRuntime.start("browser-task:picker", tmp_path / "runtime")
    try:
        await rt.page("t1").set_content(
            '<form><input id="fromStationText" aria-label="请输入或选择出发站，按回车确认输入" value="上海">'
            '<input id="train_date" placeholder="出发日期" value="2026-11-21"><input id="nick" value="阿林"></form>')
        page, got = rt.page("t1"), {}
        for el in ("fromStationText", "train_date", "nick"):
            await page.focus(f"#{el}")
            got[el] = await rt.submit_probe("t1", {"kind": "press", "key": "Enter"})
        station, date, nick = got["fromStationText"], got["train_date"], got["nick"]
        assert station["picker"] and date["picker"] and not nick["picker"]
        assert station["value"] and nick["value"]
    finally:
        await rt.close()


def test_covered_click_names_blocker_and_how_to_clear():
    """点击被弹层挡住（12306 出发站候选框）：说出是谁挡的、怎么收起，而不是截半截 Playwright 日志。"""
    err = Exception('Locator.click: Timeout 15000ms exceeded.\nCall log:\n  - waiting for locator("aria-ref=e118")\n'
                    '    - locator resolved to <li id="isHighDan">…</li>\n  - attempting click action\n'
                    '      - <div id="panel_cities" class="popcitylist">…</div> intercepts pointer events\n  - retrying click action')
    out = BrowserRuntime._classify(err)
    assert out["reason"] == "covered"
    assert 'panel_cities' in out["detail"] and "Escape" in out["detail"] and "Call log" not in out["detail"]
    sub = Exception('  - <span>高铁</span> from <div class="mask">…</div> subtree intercepts pointer events')
    assert BrowserRuntime._classify(sub)["reason"] == "covered"


async def test_picker_fill_fires_keyup_so_candidates_filter(tmp_path):
    """选择框（候选在 keyup 里过滤，像 12306 出发站）：fill 带 picker 时补一个真实按键，回车选中的是打的那一项而不是列表第一项。"""
    skip_unless_live_display()  # 真起浏览器（同上）
    rt = await BrowserRuntime.start("browser-task:picker-fill", tmp_path / "runtime")
    try:
        page = rt.page("t1")
        await page.set_content(
            '<input id="s" aria-label="请输入或选择出发站，按回车确认输入"><input id="code"><script>'
            'const all={"北京北":"VAP","上海":"SHH"};window.first="北京北";const s=document.getElementById("s");'
            's.addEventListener("keyup",e=>{if(e.key==="Enter")return;window.first=Object.keys(all).find(k=>k.startsWith(s.value))||"北京北";});'
            's.addEventListener("keydown",e=>{if(e.key==="Enter"){s.value=window.first;document.getElementById("code").value=all[window.first];}});</script>')

        async def target(p, a, need=True):
            return p.locator("#s")

        rt._target = target
        await rt._step(page, {"kind": "fill", "ref": "e1", "text": "上海", "picker": True})
        await page.keyboard.press("Enter")
        assert await page.locator("#code").input_value() == "SHH"
        await page.evaluate("window.first = '北京北'")
        await rt._step(page, {"kind": "fill", "ref": "e1", "text": "上海"})  # 不带 picker：照旧整段 fill，不补按键
        await page.keyboard.press("Enter")
        assert await page.locator("#s").input_value() == "北京北"
    finally:
        await rt.close()


async def test_text_view_keeps_table_rows_together(tmp_path):
    """结果表格（像 12306 余票表，单元格里套块元素）：text 视图里一趟车一行，用 query 过滤能拿到整行。"""
    skip_unless_live_display()  # 真起浏览器（同上）
    rt = await BrowserRuntime.start("browser-task:table", tmp_path / "runtime")
    try:
        cell = lambda *xs: "<td>" + "".join(f"<div>{x}</div>" for x in xs) + "</td>"  # noqa: E731
        rows = "".join(f"<tr>{cell(n)}{cell('上海虹桥', '杭州东')}{cell(a, b)}{cell(p)}</tr>"
                       for n, a, b, p in [("G7541", "05:52", "06:51", "有"), ("G7311", "13:05", "13:59", "8"), ("G7377", "17:22", "18:21", "候补")])
        await rt.page("t1").set_content(f"<p>共 3 个车次</p><table><tr><th>车次</th><th>站</th><th>时间</th><th>二等座</th></tr>{rows}</table>")
        out = await rt.view("t1", mode="text", query="G7311")
        assert "G7311 | 上海虹桥 杭州东 | 13:05 13:59 | 8" in out["text"], out["text"]
        assert "G7541" not in out["text"]
        assert "共 3 个车次" in (await rt.view("t1", mode="text"))["text"]
    finally:
        await rt.close()


def test_observe_query_brings_back_the_whole_table_row():
    """T3 连跑：12306 查「G7591」只回车次那一格，同一行的「预订」和它的 ref 不在里面。"""
    from pam.browser.runtime import grep_view

    snap = """- table:
  - rowgroup:
    - row "G7591 上海虹桥 杭州东" [ref=e10]:
      - cell "G7591" [ref=e11]
      - cell "G7591次列车，二等座票价87元，余票有" [ref=e12]: 有
      - cell "预订" [ref=e13]:
        - link "预订" [ref=e14]
    - row "G7193 上海南 杭州东" [ref=e20]:
      - cell "G7193" [ref=e21]
      - cell "预订" [ref=e23]:
        - link "预订" [ref=e24]
- button "查询" [ref=e90]"""
    got = "\n".join(grep_view(snap, "g7591", rows=True))
    assert "ref=e14" in got and "ref=e12" in got and "G7193" not in got and "查询" not in got
    assert grep_view(snap, "查询", rows=True) == ['- button "查询" [ref=e90]']  # 不在表格行里：只回命中行
    assert len(grep_view(snap, "预订", rows=True, max_rows=1)) == 4  # 命中的行太多：只回命中行
    assert grep_view(snap, "g7591", rows=False) == [ln for ln in snap.splitlines() if "G7591" in ln]
    assert grep_view(snap, "登录|查询|密码", rows=True) == ['- button "查询" [ref=e90]']  # 「a|b」按任一个算


def test_bwrap_dir_survives_a_different_tmpdir_in_the_child(tmp_path, monkeypatch):
    """回归：启动方算出的 pam-bwrap 目录要原样传给 chrome.sh 起的子进程。子进程的 TMPDIR 和启动方不同时（用户设了 TMPDIR、Playwright 驱动改了环境），
    各自 tempfile.gettempdir() 会指到两个目录，bwrap 报 Can't find source path .../resolv.conf。"""
    import os
    import shutil
    import subprocess
    from pathlib import Path
    import sys
    import tempfile
    from pam.browser import runtime as rt

    parent, other = tmp_path / "parent", tmp_path / "other"
    parent.mkdir()
    other.mkdir()
    monkeypatch.delenv("PAM_BWRAP_DIR", raising=False)
    monkeypatch.setattr(tempfile, "tempdir", str(parent))  # 启动方的 gettempdir 缓存
    monkeypatch.setattr(shutil, "which", lambda b: "/bin/" + b)
    sh = Path(rt._bwrap_launcher("/fake/chrome"))
    assert (sh.parent / "resolv.conf").exists() and sh.parent.parent == parent
    body = sh.read_text(encoding="utf-8")
    head = body.split("\nexec ", 1)[0]  # 壳里 exec 之前的环境准备，原样跑；exec 换成只打印子进程算出的目录
    code = f"import sys;sys.path.insert(0,{str(Path(rt.__file__).parent.parent.parent)!r});from pam.browser import runtime as r;print(r._bwrap_dir())"
    out = subprocess.run(["sh", "-c", head + f"\nexec {sys.executable} -c \"$0\"", code], env={**os.environ, "TMPDIR": str(other)},
                         capture_output=True, text=True, check=True).stdout.strip()
    assert Path(out) == sh.parent and (Path(out) / "resolv.conf").exists()
