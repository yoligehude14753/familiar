# 主动判断看材料正文（不是前 160 字摘要）：proactive_triggers.detail 里每条材料只有 160 字（_digest），判断那一步又没有工具、追不了问，
# 录音的关键诉求句落在 160 字之后时 judge 只能按摘要判 → 误判 quiet（实测三段 1454/1536/756 字的录音各只进去 157 字，
# 「可能需要你这边帮助的就是…」在 index 258，落在窗外）。现在按触发的 refs 回读 observation_bodies.text，现取现拼进「信号」，
# 研究工作单看的是同一份；预算走 policy triggers.material_full_chars，遗忘清掉的就如实少给。
# 运行：cd core && uv run pytest tests/test_judge_fulltext.py -q
from __future__ import annotations

import json
import time

import pytest
from conftest import finish, prompt_of, step_of
from test_mac_fs_read_chunks import _mac
from test_proactive_triggers import BASE, obs, policy

KEY = "可能需要你这边帮助的就是我们先调研好这份清单，然后把结论发回群里。"
FILLER = "今天这个会我们主要过一下排期，还有几个供应商的报价要对比，"  # 每条 30 字，拼够 12 分钟会议的量


def recording_body(rounds: int = 12, key: str = KEY) -> str:
    """一段 12 分钟会议的转写（compose 的形状：一行说明 + 「说的话：」+ 正文）。"""
    said = FILLER * rounds
    return f"录音「周会-2026-12-14.m4a」，录于 2026-12-14 10:00，时长 12 分 05 秒。\n说的话：{said}{key}{said}"


def trig_of(app, origin: str = "ingest:macos.voice_notes") -> dict:
    return app.db.one("SELECT * FROM proactive_triggers WHERE origin=? ORDER BY created_at DESC LIMIT 1", (origin,))


async def judged_prompt(app, fake_llm) -> str:
    """跑一轮 tick，把 judge 那一步真正发给模型的提示词拿回来。"""
    seen: dict[str, str] = {}

    async def hook(messages):
        if step_of(messages) == "proactive/judge":
            seen.setdefault("prompt", prompt_of(messages))

    fake_llm.hook = hook
    fake_llm.responder = lambda m, *_: finish(exit="quiet", weight="none", reason="没什么要做的", topic="会议录音")
    await app.proactive.tick()
    return seen.get("prompt", "")


def publish_file(app, path: str, body: str, *, deep="true", extra="", device="mac1", ref=None):
    policy(app, BASE)
    app.ingest.register_source("mac.fs", platform="macos", origin_kind="file", permission="granted")
    app.ingest.set_switches("mac.fs", read_enabled=True, sync_enabled=True)
    meta = (f"~/{path.split('/', 3)[-1]}\n[meta] deep={deep}; ext=txt; mtime={int(time.time() * 1000)}; "
            f"name={path.rsplit('/', 1)[1]}; path={path}; size={len(body.encode())}{extra}")
    assert app.ingest.put_observations("mac.fs", [{"kind": "file.meta", "text": meta, "observed_at": time.time(),
                                                  "raw_ref": ref or f"file://{path}"}], device_id=device) == 1
    app.proactive.collect()
    return trig_of(app, "ingest:mac.fs")


async def test_authorized_mac_file_body_is_read_on_its_own_node_for_judge_and_research(app, fake_llm):
    path = "/Users/me/Documents/新记录.txt"
    body = f"{FILLER * 12}\n{KEY}\n验证码是 472193\n"
    calls = _mac(app, {path: body.encode()})
    row = publish_file(app, path, body)
    assert not calls and KEY not in row["detail"]
    prompt = await judged_prompt(app, fake_llm)
    assert KEY in prompt and "472193" not in prompt and path in prompt
    assert [c["path"] for c in calls if c["command"] == "fs.read"] == [path]
    assert KEY not in app.db.one("SELECT text FROM observation_bodies WHERE obs_id=?", (json.loads(row["refs"])[0][4:],))["text"]
    w = {"trigger": {**row, "summary": row["title"]}, "brief": {}, "claims": []}
    research = await app.proactive_work._live_material_text(w)
    assert KEY in research and "472193" not in research
    assert research.count("<<<外部内容 id=") == 1


async def test_mac_file_excerpts_share_the_signal_budget(app, fake_llm):
    paths = [f"/Users/me/Documents/记录{i}.txt" for i in (1, 2)]
    files = {path: f"开头{i}{FILLER * 60}结尾{i}".encode() for i, path in enumerate(paths)}
    calls = _mac(app, files)
    for path in paths:
        publish_file(app, path, files[path].decode())
    policy(app, BASE + "material_full_chars = 700\n")
    prompt = await judged_prompt(app, fake_llm)
    assert len(calls) == 2
    assert all(f"开头{i}" in prompt and f"结尾{i}" in prompt for i in range(2))
    assert "中间省略" in prompt and FILLER * 30 not in prompt


async def test_mac_file_revoked_during_read_is_not_sent_to_the_model(app, fake_llm, monkeypatch):
    path = "/Users/me/Documents/report.txt"
    calls = _mac(app, {path: KEY.encode()})
    publish_file(app, path, KEY)
    execute = app.tools.execute

    async def revoke(*args):
        out = await execute(*args)
        app.ingest.set_device_switch("mac.fs", "mac1", False)
        return out

    monkeypatch.setattr(app.tools, "execute", revoke)
    prompt = await judged_prompt(app, fake_llm)
    assert calls and prompt and KEY not in prompt


@pytest.mark.parametrize("case", ["metadata_only", "secret", "wrong_ref", "missing_device", "disabled_source", "disabled_device",
                                  "denied", "outside_roots", "expired", "forgotten", "stale", "offline", "credential", "oversize"])
async def test_file_meta_does_not_grant_read_access(app, fake_llm, case):
    app.cfg.execution_mode = "workspace"
    path = "/Users/me/private/report.txt" if case == "outside_roots" else "/Users/me/Documents/report.txt"
    if case == "credential":
        path = "/Users/me/Documents/id_rsa.txt"
    calls = _mac(app, {path: KEY.encode()})
    row = publish_file(app, path, KEY, deep="false" if case == "metadata_only" else "true",
                       extra="; secret_like=true" if case == "secret" else "", device=None if case == "missing_device" else "mac1",
                       ref="file:///Users/me/Documents/other.txt" if case == "wrong_ref" else None)
    oid = json.loads(row["refs"])[0][4:]
    if case == "disabled_source":
        app.ingest.set_switches("mac.fs", read_enabled=False)
    elif case == "disabled_device":
        app.ingest.set_device_switch("mac.fs", "mac1", False)
    elif case == "denied":
        app.ingest.register_source("mac.fs", platform="macos", origin_kind="file", permission="denied")
    elif case == "offline":
        app.nodes.detach("mac1")
    elif case == "oversize":
        policy(app, BASE + "fs_head_max_bytes = 8\n")
    elif case in ("expired", "stale", "forgotten"):
        with app.db.write() as c:
            if case == "forgotten":
                c.execute("DELETE FROM observation_bodies WHERE obs_id=?", (oid,))
            else:
                field = "ttl_until" if case == "expired" else "observed_at"
                c.execute(f"UPDATE observations SET {field}=? WHERE id=?", (time.time() - 86400, oid))
    prompt = await judged_prompt(app, fake_llm)
    assert prompt and KEY not in prompt
    assert calls == []


async def test_judge_sees_the_whole_recording_not_just_the_first_160_chars(app, fake_llm):
    """判据：正文整段进「信号」，index 258 的诉求句也在；detail 仍是 160 字摘要（没把正文塞进表）。"""
    policy(app, BASE)
    body = recording_body()
    obs(app, "o_rec1", "macos.voice_notes", "audio", body)
    assert 160 < body.index(KEY)  # 关键句在摘要窗外
    assert app.proactive.collect() == 1
    row = trig_of(app)
    assert len(row["detail"]) <= 2000 and KEY not in row["detail"]  # 正文不进 detail（表有 2000 字上限）
    assert row["refs"] == '["obs:o_rec1"]'

    p = await judged_prompt(app, fake_llm)
    assert "每条材料的正文" in p and KEY in p, "关键诉求句没有进判断"
    assert FILLER * 12 in p, "说的话要整段原样进来，不是抽样、不是头中尾拼接"
    assert "说的话：" in p  # 正文自己的行（含说明行里的名字 / 时长）原样带过来
    assert "（这段正文还有" not in p  # 默认预算装得下一场 12 分钟会议：正文不该被截


async def test_merged_material_shows_every_observation_not_only_the_first_six(app, fake_llm):
    """一条触发并了多条材料时，detail 只列前 6 条摘要，正文按 refs 全给（这里 25 条，超过 _norm_trigger 的 20 条上限）。"""
    policy(app, BASE)
    t = time.time()
    for i in range(25):
        obs(app, f"o_m{i:02d}", "mac.fs", "file.meta", f"~/Documents/材料-{i:02d}.md\n正文第 {i} 条：报价单里写的是含税价。", created_at=t + i)
    assert app.proactive.collect() == 1
    row = trig_of(app, "ingest:mac.fs")
    assert len(json.loads(row["refs"])) == 25 and len(row["detail"].split("\n")) == 6  # 摘要仍只列前 6 条
    p = await judged_prompt(app, fake_llm)
    assert "正文第 24 条" in p, "refs 里第 25 条的正文也要给到"


async def test_budget_cuts_at_the_boundary_with_a_note_instead_of_sampling(app):
    """预算是长度上限：超了按条在边界处截短并注明还剩多少字，后面的条不再拼——不抽样、不挑头中尾。
    这条钉的是旧分配口径（v1）：material_budget_v2 现在是默认开的新口径（时间正序 + 每条保底 + 单条留头尾 + 缺料尾注），
    所以这里显式关掉灰度，把它留成 v1 的回归测试；v2 的行为由 tests/test_signal_bodies_budget.py 钉住。"""
    policy(app, "[triggers]\ndebounce_seconds = -1\nmaterial_full_chars = 300\nmaterial_budget_v2 = false\n")
    body = recording_body()
    assert len(body) > 300
    obs(app, "o_b1", "macos.voice_notes", "audio", body)
    obs(app, "o_b2", "macos.voice_notes", "audio", body.replace(KEY, "第二段录音的诉求句。"))
    app.proactive.collect()
    row = trig_of(app)
    got = app.proactive.signal_bodies(row)
    assert got.startswith("录音「周会-2026-12-14.m4a」"), "第一条从开头给起"
    assert "超出这一步的输入预算" in got and "第二段录音的诉求句" not in got
    shown = got.split("\n（这段正文还有")[0]
    assert shown == body[:300], "正好在预算边界截断，没有跳过任何内容"


async def test_forgotten_body_is_absent_not_invented(app):
    """遗忘（TTL 清掉正文只留出处）之后如实少给：过期留痕不拼，不补造。"""
    policy(app, BASE)
    obs(app, "o_f1", "macos.voice_notes", "audio", recording_body())
    app.proactive.collect()
    row = trig_of(app)
    with app.db.write() as c:  # 和 ingest.purge_expired 一样：正文换成 expired_stub
        from pam.ingest import expired_stub

        c.execute("UPDATE observation_bodies SET text=? WHERE obs_id=?", (expired_stub("macos.voice_notes", time.time()), "o_f1"))
    assert app.proactive.signal_bodies(row) == ""


async def test_work_research_step_reads_the_same_bodies(app):
    """研究工作单的「材料」段和判断看同一份正文（判断看过全文、做活只看摘要 = 两件事）。"""
    policy(app, BASE)
    obs(app, "o_w1", "macos.voice_notes", "audio", recording_body())
    app.proactive.collect()
    row = trig_of(app)
    w = {"trigger": {"kind": "material", "summary": row["title"], "ref": "obs:o_w1", "trigger_id": row["trigger_id"],
                     "refs": json.loads(row["refs"])}, "brief": {}, "claims": []}
    text = app.proactive_work._material_text(w, wrap=False)
    assert KEY in text and "每条材料的正文" in text
    assert text.split("每条材料的正文")[0].find(KEY) == -1, "摘要段里没有全文"
