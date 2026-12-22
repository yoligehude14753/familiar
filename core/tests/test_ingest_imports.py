# C0-5 导入升级：粘贴 / ChatGPT / Claude / Gemini → observations(import.<kind>.<批次>) → Summarizer → memory_items；整批撤销。
from __future__ import annotations

import asyncio
import io
import json
import zipfile
from pathlib import Path

import pytest

import pam.ingest as ingest_pkg
from pam.jobs import bg
from conftest import finish
from test_data_controls import rpc, up
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）
from pam.ingest import imports
from pam.ingest.parsers.ai_export import BadExport

DATA = Path(__file__).parent / "data" / "ingest"
pytestmark = pytest.mark.skipif(not hasattr(ingest_pkg, "Ingest"), reason="需要 C0-1 的 app.ingest")


@pytest.fixture
def consolidations(monkeypatch):
    seen: list = []

    async def fake(app, asked):
        assert asked  # 他自己导入的：摘完接着整理算他交办的
        seen.append(app)

    monkeypatch.setattr(imports, "_consolidate", fake)
    return seen


async def settle(app):
    s = app.ingest_summarizer
    for _ in range(300):
        await asyncio.sleep(0.01)
        if s._running is not None and s._running.done() and s._timer is None and not s._rerun:
            break
    if bg.pending("ingest.consolidate"):
        await asyncio.gather(*bg.pending("ingest.consolidate"))


def summarize_reply(messages, role, tools):
    task = messages[0]["content"]
    rows = []
    for i in range(1, 50):
        if f"[o{i}]" in task:
            rows.append({"text": f"用户在别的助手里聊过第 {i} 件事", "refs": [f"o{i}"]})
    return finish(rows=rows)


async def test_chatgpt_export_through_summarizer(app, fake_llm, consolidations):
    fake_llm.responder = summarize_reply
    r = imports.import_file(app, DATA / "chatgpt_conversations.json")
    assert r["kind"] == "chatgpt" and r["observations"] == 2 and r["conversations"] == 2 and r["provider"] == "ChatGPT"
    source = r["source"]
    assert source == f"import.chatgpt.{r['import_id']}" and (app.ingest.raw_dir(source) / "chatgpt_conversations.json").is_file()
    assert (DATA / "chatgpt_conversations.json").is_file()  # 默认复制，不动原件
    await settle(app)
    items = app.db.all("SELECT * FROM memory_items WHERE source=?", (f"import:{source}",))
    obs = {o["id"]: o for o in app.db.all("SELECT * FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source=?", (source,))}
    assert len(items) == 2 and all(o["summarized_at"] for o in obs.values())
    for it in items:
        ref = it["source_ref"].removeprefix("obs:")
        assert ref in obs and it["kind"] == "conversation" and it["observed_at"] == obs[ref]["observed_at"]
    assert len(fake_llm.calls) == 2 and consolidations == [app]  # 导入：不去抖，摘完接着整理
    [row] = imports.list_imports(app)
    assert row["import_id"] == r["import_id"] and row["observations"] == 2 and row["items"] == 2 and row["pending"] == 0


async def test_paste_is_passthrough(app, fake_llm, consolidations):
    r = imports.import_paste(app, "- 我叫小林\n- 住在杭州\n- 我叫小林", provider="Claude")
    assert r["lines"] == 2 and r["observations"] == 2
    await settle(app)
    texts = sorted(x["text"] for x in app.db.all("SELECT text FROM memory_items WHERE source=?", (f"import:{r['source']}",)))
    assert texts == ["住在杭州", "我叫小林"] and fake_llm.calls == []
    with pytest.raises(ValueError):
        imports.import_paste(app, "   ")


async def test_claude_and_gemini_exports(app, fake_llm, consolidations, tmp_path):
    fake_llm.responder = summarize_reply
    z = tmp_path / "data-2026.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.write(DATA / "claude_conversations.json", "conversations.json")
        f.writestr("memories.json", json.dumps([{"conversations_memory": "用户住在上海"}], ensure_ascii=False))
    c = imports.import_file(app, z)
    assert c["kind"] == "claude" and c["conversations"] == 1 and c["notes"] == 1
    g = imports.import_file(app, DATA / "gemini_activity.json")
    assert g["kind"] == "gemini" and g["conversations"] == 2
    await settle(app)
    kinds = {r["source"]: r["kind"] for r in imports.list_imports(app)}
    assert kinds == {c["source"]: "claude", g["source"]: "gemini"}
    assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE summarized_at IS NULL")["n"] == 0


def test_bad_export_changes_nothing(app, tmp_path):
    p = tmp_path / "random.json"
    p.write_text('[{"hello": 1}]')
    with pytest.raises(BadExport):
        imports.import_file(app, p)
    assert app.db.one("SELECT COUNT(*) AS n FROM ingest_sources WHERE source LIKE 'import.%'")["n"] == 0
    with pytest.raises(FileNotFoundError):
        imports.import_file(app, tmp_path / "nope.zip")


async def test_undo_batch(app, fake_llm, consolidations):
    fake_llm.responder = summarize_reply
    a = imports.import_file(app, DATA / "chatgpt_conversations.json")
    b = imports.import_paste(app, "- 喜欢爬山")
    await settle(app)
    origin = f"import:{a['source']}"
    with app.db.write() as c:  # C0-6 以后会写带 origin 的 claim：撤销要连带撤回
        c.execute("INSERT INTO memory_claims(claim_id, kind, text, quote, source, status, created_at, origin) VALUES(?,?,?,?,?,?,?,?)",
                  ("clm_x", "fact", "用户计划去京都", "", "n1", "active", 1.0, origin))
    out = await imports.undo(app, a["import_id"])
    assert out["observations"] == 2 and out["items"] == 2 and out["claims"] == 1
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_items WHERE source=?", (origin,))["n"] == 0
    assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE source=?", (a["source"],))["n"] == 0
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='clm_x'")["status"] == "forgotten"
    assert not (app.ingest.raw_root() / a["source"]).exists()
    assert [r["import_id"] for r in imports.list_imports(app)] == [b["import_id"]]  # 别的批次不动
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_items WHERE source=?", (f"import:{b['source']}",))["n"] == 1
    with pytest.raises(KeyError):
        await imports.undo(app, a["import_id"])
    with pytest.raises(KeyError):
        await imports.undo(app, "../etc")


# 摄入模块关着时，用户主动的导入照常可用（导入是用户主动动作，不受模块开关控制）。


async def test_module_off_import_list_undo_still_work(app, fake_llm, consolidations, monkeypatch):
    fake_llm.responder = summarize_reply
    monkeypatch.setattr(app.ingest, "on", lambda: False)
    r = imports.import_paste(app, "- 在杭州\n- 养猫")
    assert r["observations"] == 2
    out = await app.ingest.observations_to_items()  # 模块关着：import.* 照常摘
    assert out["observations"] == 2 and out["items"] == 2
    assert [x["import_id"] for x in imports.list_imports(app)] == [r["import_id"]]
    other = "macos.clipboard"
    app.ingest.register_source(other, platform="macos", origin_kind="app")
    assert app.ingest.put_observations(other, [{"kind": "note", "text": "x", "observed_at": 1}]) == 0  # 其它来源行为不变：关着不写
    d = await imports.undo(app, r["import_id"])
    assert d["observations"] == 2 and imports.list_imports(app) == []


def test_no_unavailable_gate():
    assert not hasattr(imports, "Unavailable")


@pytest.mark.cfg(modules={"data_controls": True})
async def test_rpc_one_path_one_table(client, app, fake_llm, consolidations):  # noqa: F811
    """粘贴、ChatGPT 导入同一张表、同一种来源标记；列表只有一份；撤销后按来源遗忘找不到残留。"""
    fake_llm.responder = summarize_reply
    tok, w = await rpc(client, app)
    p = (await w.req("data.imports.paste", {"text": "- 我叫小林\n- 住在杭州"}))["result"]
    fid = await up(client, tok, (DATA / "chatgpt_conversations.json").read_bytes(), name="conversations.json")
    c = (await w.req("data.imports.chatgpt", {"file_id": fid}))["result"]
    await settle(app)
    for r in (p, c):
        assert r["source"] == f"import.{r['kind']}.{r['import_id']}"
        assert app.db.one("SELECT COUNT(*) AS n FROM memory_items WHERE source=?", (f"import:{r['source']}",))["n"] > 0
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_items WHERE source LIKE 'import:paste:%' OR source LIKE 'import:chatgpt:%'")["n"] == 0
    lst = (await w.req("data.imports.list", {}))["result"]["imports"]
    assert sorted(x["import_id"] for x in lst) == sorted([p["import_id"], c["import_id"]])
    assert (await w.req("data.imports.delete", {"import_id": p["import_id"]}))["result"]["observations"] == 2
    for tbl in ("observations", "memory_items"):
        col = "source"
        n = app.db.one(f"SELECT COUNT(*) AS n FROM {tbl} WHERE {col} IN (?, ?)", (p["source"], f"import:{p['source']}"))["n"]
        assert n == 0
    assert app.db.one("SELECT 1 AS x FROM ingest_sources WHERE source=?", (p["source"],)) is None


@pytest.mark.cfg(modules={"data_controls": True})
async def test_rpc_routes_to_upgrade(client, app, fake_llm, consolidations):  # noqa: F811
    fake_llm.responder = summarize_reply
    tok, w = await rpc(client, app)
    p = (await w.req("data.imports.paste", {"text": "- 我叫小林\n- 住在杭州", "provider": "豆包"}))["result"]
    assert p["kind"] == "paste" and p["items"] == 2 and p["source"].startswith("import.paste.") and p["consolidating"] is True
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as f:
        f.write(DATA / "claude_conversations.json", "conversations.json")
    fid = await up(client, tok, buf.getvalue(), name="claude-export.zip")
    c = (await w.req("data.imports.chatgpt", {"file_id": fid}))["result"]
    assert c["kind"] == "claude" and c["provider"] == "Claude" and c["conversations"] == 1 and app.uploads.get(fid) is None
    assert (app.ingest.raw_dir(c["source"]) / "claude-export.zip").is_file()
    bad = await up(client, tok, b'[{"x": 1}]', name="notes.json")
    assert (await w.req("data.imports.chatgpt", {"file_id": bad}))["error"]["code"] == "unsupported_archive" and app.uploads.get(bad)
    await settle(app)
    lst = (await w.req("data.imports.list", {}))["result"]["imports"]
    assert [x["kind"] for x in lst] == ["claude", "paste"] and lst[0]["items"] == 1 and lst[1]["provider"] == "豆包"
    d = (await w.req("data.imports.delete", {"import_id": c["import_id"]}))["result"]
    assert d["items"] == 1 and d["observations"] == 1
    assert [x["import_id"] for x in (await w.req("data.imports.list", {}))["result"]["imports"]] == [p["import_id"]]
    assert (await w.req("data.imports.delete", {"import_id": c["import_id"]}))["error"]["code"] == "not_found"


async def test_import_from_worker_thread_still_triggers(app, fake_llm, consolidations):
    fake_llm.responder = summarize_reply
    imports.import_paste(app, "- 在杭州")  # 主循环里见过一次
    await settle(app)
    r = await asyncio.to_thread(imports.import_file, app, DATA / "gemini_activity.json")
    await settle(app)
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_items WHERE source=?", (f"import:{r['source']}",))["n"] == 2


# ---------- 写到一半失败：这一批不留 ----------
def _fail_second_chunk(app, monkeypatch):
    real, calls = app.ingest.put_observations, {"n": 0}

    def flaky(source, items, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        return real(source, items, **kw)

    monkeypatch.setattr(app.ingest, "put_observations", flaky)
    return calls


def test_paste_failing_midway_leaves_no_half_batch(app, monkeypatch):
    """粘贴的清单分几块写，中间一块失败：报错的同时这一批整个清掉，不留只有一部分的批次（它会照常被摘进记忆、列在记忆页）。"""
    _fail_second_chunk(app, monkeypatch)
    text = "\n".join(f"用户记得第 {i} 件事" for i in range(450))
    with pytest.raises(OSError):
        imports.import_paste(app, text)
    assert imports.list_imports(app) == []
    assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE source LIKE 'import.%'")["n"] == 0


def test_successful_paste_still_listed(app):
    r = imports.import_paste(app, "\n".join(f"用户记得第 {i} 件事" for i in range(450)))
    assert r["observations"] == 450 and [x["import_id"] for x in imports.list_imports(app)] == [r["import_id"]]


def test_moved_export_goes_back_when_import_fails(app, monkeypatch, tmp_path):
    """用「移动」方式导入的导出文件，导入失败时原文件还回原处，不因为失败丢掉。"""
    (app.ws.root / "uploads").mkdir(exist_ok=True)
    src = app.ws.root / "uploads" / "conversations.json"  # 移动只许工作区内（C12-15）
    src.write_bytes((DATA / "chatgpt_conversations.json").read_bytes())
    real = app.ingest.put_observations
    monkeypatch.setattr(app.ingest, "put_observations", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        imports.import_file(app, src, move=True)
    assert src.is_file() and imports.list_imports(app) == []
    monkeypatch.setattr(app.ingest, "put_observations", real)
    assert imports.import_file(app, src, move=True)["conversations"] == 2 and not src.exists()
