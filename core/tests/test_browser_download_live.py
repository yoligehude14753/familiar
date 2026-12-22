# 浏览器下载即时出卡：download 事件存好后马上进工作区 outputs/downloads/、登记产物、在发起会话发文件卡；
# 任务收尾不重复登记。覆盖 agent 下载（expect_download 和 download 事件交来同一个对象）、接管时手动下载、重名、下载失败。
import asyncio

from pam.browser import get_manager
from pam.browser.lease import BrowserTask
from pam.browser.manager import Entry
from pam.browser.runtime import BrowserRuntime

PDF = b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n%%EOF\n"


class FakeDownload:
    def __init__(self, name, body=PDF, fail=False, url="https://example.com/f"):
        self.suggested_filename, self.url, self.body, self.fail, self.saves = name, url, body, fail, 0

    async def save_as(self, path):
        self.saves += 1
        await asyncio.sleep(0)
        if self.fail:
            raise RuntimeError("canceled")
        with open(path, "wb") as f:
            f.write(self.body)


async def entry_with_runtime(app, tmp_path, monkeypatch):
    m = get_manager(app)

    async def start(task_id, root, state):
        (root / "downloads").mkdir(parents=True, exist_ok=True)
        return BrowserRuntime(task_id, root)  # 只用下载那部分，不起 Chromium

    monkeypatch.setattr(m, "runtime_factory", start)
    e = Entry(task=BrowserTask(task_id="browser-task:dl", session_id="main", title="下文件"), parent_session_id="main")
    rt = await m.runtime(e)
    return m, e, rt


def cards(app):
    rows = app.db.all("SELECT message_id FROM messages WHERE session_id='main' AND role='assistant' ORDER BY created_at")
    return [c["data"] for r in rows for c in app.presentations.for_message(r["message_id"])]


async def test_takeover_download_card_appears_immediately(app, tmp_path, monkeypatch):
    m, e, rt = await entry_with_runtime(app, tmp_path, monkeypatch)
    await rt._on_download(FakeDownload("报告.pdf"))  # 用户接管时在页面上点了下载：只有 download 事件
    got = cards(app)
    assert len(got) == 1 and got[0]["source"] == "browser" and got[0]["mime"] == "application/pdf"
    assert got[0]["path"].startswith("outputs/downloads/") and app.ws.path(got[0]["path"]).read_bytes() == PDF
    assert e.task.alive  # 任务还没结束
    m._register_downloads(e)  # 收尾兜底不重复
    assert len(cards(app)) == 1 and len(app.artifacts.list()) == 1
    assert "下载完成时已存进工作区" in m.handoff_text(e, {"status": "completed"})


async def test_agent_download_event_and_expect_saved_once(app, tmp_path, monkeypatch):
    m, e, rt = await entry_with_runtime(app, tmp_path, monkeypatch)
    d = FakeDownload("data.csv", body=b"a,b\n1,2\n")
    await asyncio.gather(rt._on_download(d), rt._on_download(d))  # download 事件 + expect_download 同一个对象
    assert d.saves == 1 and len(rt.downloads) == 1
    assert [c["ext"] for c in cards(app)] == ["csv"]


async def test_same_name_downloads_both_kept(app, tmp_path, monkeypatch):
    m, e, rt = await entry_with_runtime(app, tmp_path, monkeypatch)
    await rt._on_download(FakeDownload("a.txt", body=b"one"))
    await rt._on_download(FakeDownload("a.txt", body=b"two"))
    paths = sorted(c["path"] for c in cards(app))
    assert len(paths) == 2 and len(set(paths)) == 2
    assert sorted(app.ws.path(p).read_bytes() for p in paths) == [b"one", b"two"]
    # 工作区已有同名的另一个文件：不覆盖，另起名
    src = rt.root / "downloads" / "fixed_b.txt"
    src.write_bytes(b"new")
    app.ws.path("outputs/downloads/fixed_b.txt").write_bytes(b"old")
    rt._add_download({"file": str(src), "name": "b.txt", "url": "https://example.com/b"})
    assert app.ws.path("outputs/downloads/fixed_b.txt").read_bytes() == b"old"
    assert app.ws.path("outputs/downloads/fixed_b_2.txt").read_bytes() == b"new"


async def test_failed_download_not_registered(app, tmp_path, monkeypatch):
    m, e, rt = await entry_with_runtime(app, tmp_path, monkeypatch)
    await rt._on_download(FakeDownload("x.zip", fail=True))
    assert rt.downloads == [] and cards(app) == [] and app.artifacts.list() == []
    await rt._on_download(FakeDownload("y.zip", body=b"PK"))  # 之后的下载照常
    assert [c["ext"] for c in cards(app)] == ["zip"]
