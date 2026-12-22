# 浏览器两处独立修复的回归（11b R6）：
# - 剪贴板助手一问超时：进程被杀掉重启，下一次 read() 拿到的是自己的应答，不是上一次迟到的那条（G09-F6）；
# - steer 判断用内部状态词：awaiting_user_input 时能收指令，不再拿显示态 waiting 去比（G09-F8）。
# 跑：uv run pytest tests/test_browser_clipboard_steer.py -q
import sys

import pytest

from pam.browser import xclip
from pam.browser.lease import BrowserTask
from pam.browser.manager import BrowserManager, Entry
from pam.guard import subproc

# 假助手：按行回 JSON；所有进程共用一个计数文件，全程第一问睡 6 秒（超过 _call 的 5 秒）再回，之后立即回 reply-<序号>
FAKE_HELPER = r"""
import json, sys, time
counter = sys.argv[1]
for line in sys.stdin:
    try:
        n = int(open(counter).read() or 0)
    except FileNotFoundError:
        n = 0
    n += 1
    open(counter, "w").write(str(n))
    if n == 1:
        time.sleep(6)
    sys.stdout.write(json.dumps({"ok": True, "text": f"reply-{n}"}) + "\n")
    sys.stdout.flush()
"""


async def test_clipboard_timeout_kills_helper_and_next_read_gets_own_reply(tmp_path, monkeypatch):
    script = tmp_path / "fake_helper.py"
    script.write_text(FAKE_HELPER)
    counter = tmp_path / "count"
    real_start = subproc.start
    spawned = []

    async def fake_start(argv, **kw):
        handle = await real_start([sys.executable, str(script), str(counter)], **kw)
        spawned.append(handle)
        return handle

    monkeypatch.setattr(xclip.subproc, "start", fake_start)
    clipboard = xclip.XClipboard(":0")
    try:
        with pytest.raises(TimeoutError):
            await clipboard.read()
        assert clipboard.proc is None and spawned[0].returncode is not None  # 超时的那个进程已杀
        assert await clipboard.read() == "reply-2"  # 新进程回的是这一问，不是上一问迟到的 reply-1
        assert len(spawned) == 2
    finally:
        await clipboard.close()


def test_steer_accepted_while_awaiting_user_input():
    task = BrowserTask(task_id="browser-task:00000000-0000-0000-0000-000000000002", session_id="main", title="测试")
    entry = Entry(task=task, parent_session_id="main")
    for status in ("running", "awaiting_user_input"):
        task.status = status
        assert BrowserManager.steer_refusal(entry) is None, status
    task.status = "needs_user"
    assert "不支持 steer" in BrowserManager.steer_refusal(entry)["error"]
