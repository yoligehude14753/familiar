# Windows 客户端（壳 agent-ingest.ts）推 Cursor 会话：路径是 C:\ 形状，Core 不能在 push 里抛 KeyError（页面只看到 not_found，每分钟重试一次）。
from __future__ import annotations

import json

import pytest
from conftest import mk

from pam.agent_ingest import AgentIngest
from pam.entry.rpc import Rpc

from test_agent_ingest import _Conn  # noqa: F401
from test_agent_ingest_remote import deflate

WIN = "win-push-1"


@pytest.fixture
def remote_app(app, tmp_path):
    app.agent_ingest = mk(app, AgentIngest, h=tmp_path / "core-home", plat="mac")
    app.agent_ingest._save({**app.agent_ingest.settings(), "local": False})
    return app


async def test_windows_cursor_push_does_not_raise(remote_app):
    rpc = Rpc(remote_app, background=lambda c: None)
    conn = _Conn([WIN])
    plan = await rpc.call("agents.ingest.plan", {"device_id": WIN, "platform": "windows", "home": "C:\\Users\\me",
                                                 "env": {"APPDATA": "C:\\Users\\me\\AppData\\Roaming"}}, conn)
    assert plan["on"] is True
    path = "C:\\Users\\me\\.cursor\\projects\\c-Users-me\\agent-transcripts\\abc\\abc.jsonl"
    line = (json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": "你好"}]}}, ensure_ascii=False) + "\n").encode()
    r = await rpc.call("agents.ingest.push", {"device_id": WIN, "files": [
        {"source": "cursor", "path": path, "size": len(line), "mtime": 1778488100.0, "offset": 0, "end": len(line), "z": deflate(line)}]}, conn)
    assert r["files"] and r["files"][0]["path"] == path
    sid_cwd = remote_app.agent_db.one("SELECT state FROM agent_ingest_files WHERE path LIKE ?", (f"node:{WIN}:%",))
    st = json.loads(sid_cwd["state"])
    assert st["sid"] == "abc" and st["cwd"]
