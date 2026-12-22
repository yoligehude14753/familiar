# 记忆页的 Core 接口：memory.files.get 带 hash/updated_at（模板为 null）；put 用 base_hash 检测冲突并发 memory.files.updated；
# memory.forget 删一行（hash 过期时按原文找唯一一行，找不到报 conflict）；bank/<key> 不是记忆文件（没有记忆库）。
# 跑：uv run pytest tests/test_memory_ui.py
import pytest

from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）


async def test_files_hash_conflict_forget(client, app):  # noqa: F811
    tok = (await login(client, app))["access_token"]
    w, _ = await connect(client, tok)

    g = (await w.req("memory.files.get", {"name": "USER"}))["result"]
    assert g["updated_at"] is None and len(g["hash"]) == 64  # 还是模板

    r = (await w.req("memory.files.put", {"name": "MEMORY", "content": "# MEMORY\n\n## 喜好\n- 喝美式\n- 不吃香菜\n", "base_hash": (await w.req("memory.files.get", {"name": "MEMORY"}))["result"]["hash"]}))["result"]
    ev = await w.until(lambda f: f.get("event") == "memory.files.updated")
    assert ev["payload"] == {"name": "MEMORY"} and r["updated_at"]
    stale = r["hash"]

    # 过期的 base_hash：put 报 conflict，不写
    app.ws.write("MEMORY.md", app.ws.read("MEMORY.md") + "- 早上跑步\n")
    e = (await w.req("memory.files.put", {"name": "MEMORY", "content": "x", "base_hash": stale}))["error"]
    assert e["code"] == "conflict" and "跑步" in app.ws.read("MEMORY.md")

    # forget：hash 过期但原文唯一，照样删那一行；原文对不上报 conflict；标题行不能删
    f = (await w.req("memory.forget", {"file": "MEMORY", "line": 4, "text": "- 喝美式", "base_hash": stale}))["result"]
    assert "美式" not in app.ws.read("MEMORY.md") and "香菜" in app.ws.read("MEMORY.md") and f["hash"] != stale
    e = (await w.req("memory.forget", {"file": "MEMORY", "line": 4, "text": "- 不存在"}))["error"]
    assert e["code"] == "conflict"
    e = (await w.req("memory.forget", {"file": "MEMORY", "line": 1, "text": "# MEMORY"}))["error"]
    assert e["code"] == "bad_request"

    # 没有记忆库：bank/<key> 不是记忆文件，方法表里也没有 memory.bank.list
    for call in (("memory.files.get", {"name": "bank/world"}), ("memory.forget", {"file": "bank/world", "line": 2, "text": "x"})):
        assert (await w.req(*call))["error"]["code"] == "bad_request"
    assert (await w.req("memory.bank.list"))["error"]["code"] == "unknown_method"
