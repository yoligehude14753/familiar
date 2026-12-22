# G1 陪伴层记忆（companion design §3、§6 #1–#4）：pam.memory_note 单写手、核对过就推进水位 + 并入失败 retry、到次数后留在条目库或转待整理、
# 抽取看近期 claims + 节标题、相似强化、valid_until/owed_by 默认、五节 + 边界必注入、到期与衰减、触发词提醒。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_memory_companion.py
from __future__ import annotations

from datetime import datetime, timedelta

from conftest import finish, step_of, tool_call

from pam.store.db import now
from pam.mem.memory import check_edits, ensure_sections


def sys_of(m) -> str:
    return m[0]["content"]


async def test_note_is_searchable_and_prefetched_at_once(app, fake_llm):
    fake_llm.push(tool_call("memory.note", text="他不吃香菜", kind="preference", quote="我不吃香菜", explicit=True), "记住了。")
    r = await app.agent.run_turn("记住，我不吃香菜", session_id="main")
    assert r["tool_calls"][0]["status"] == "ok"
    c = app.db.one("SELECT * FROM memory_claims")
    assert c["status"] == "accepted" and c["confidence"] == 1 and c["explicit"] == 1 and c["source_message_id"]
    assert "香菜" not in app.ws.read("MEMORY.md")  # 不直接写文件
    assert app.memory.search_many(["香菜"])[0]["ref"] == c["claim_id"]
    assert "他不吃香菜" in app.agent.prompt.memory_hits()
    # 模型自己判断的：pending；几乎一样的再记一次只强化
    res = await app.memory.note("他每天早上跑步五公里", kind="fact")
    assert res["status"] == "pending"
    again = await app.memory.note("他每天早上跑步五公里。", kind="fact")
    assert again == {"ok": True, "stored": True, "note_status": "stored", "reason_code": "reinforced", "status": "reinforced",
                    "claim_status": "reinforced", "claim_id": res["claim_id"]}
    assert app.db.one("SELECT salience FROM memory_claims WHERE claim_id=?", (res["claim_id"],))["salience"] == 3
    assert "error" in await app.memory.note("验证码是 384920", kind="fact")


async def test_note_keeps_given_valid_until_and_defaults_owed_by(app):
    s = await app.memory.note("他这周在出差", kind="state")
    e = await app.memory.note("他周四面试", kind="event", valid_until="2030-01-10")
    k = await app.memory.note("他要交周报", kind="commitment")
    row = {r["claim_id"]: r for r in app.db.all("SELECT * FROM memory_claims")}
    assert row[s["claim_id"]]["valid_until"] is None  # 没给到期日就不过期，程序不替它定天数
    assert app.memory.claim_line(row[e["claim_id"]]).startswith("他周四面试（到 2030-01-10）")  # 给了哪天就是哪天
    assert row[k["claim_id"]]["owed_by"] == "user"


async def test_chat_cannot_edit_memory_md(app, fake_llm):
    fake_llm.push(tool_call("file.write", path="MEMORY.md", content="# MEMORY\n乱写"), "好")
    r = await app.agent.run_turn("记一下", session_id="main")
    assert r["tool_calls"][0]["status"] == "error" and "memory.note" in r["tool_calls"][0]["content"]
    assert "乱写" not in app.ws.read("MEMORY.md")


def _responder(outcome_box: dict):
    def r(m, role, t):
        st = step_of(m)
        if st == "memory/extract":
            s = sys_of(m)
            outcome_box["extract_prompt"] = s
            return finish(claims=[{"kind": "event", "text": "他下周三去杭州出差", "source": "m1", "quote": "下周三去杭州出差", "valid_until": outcome_box["valid_until"]}])
        if st == "memory/verify_claims":
            return finish(verdicts=[{"index": 0, "verdict": "keep"}, {"index": 1, "verdict": "keep"}])
        if st == "memory/reconcile":
            outcome_box["reconcile_prompt"] = sys_of(m)
            return finish(edits=[{"op": "insert_after", "line": 7, "text": "- 下周三去杭州出差"}])
        if st == "memory/review":
            return finish(reviews=[{"index": 0, "approve": outcome_box.get("approve", False)}])
        raise AssertionError(st)
    return r


async def test_watermark_advances_once_verified_then_retry_then_settles(app, fake_llm):
    """核对过的进了条目库就算记住：水位马上推进，不等并进 MEMORY.md。并入一直失败时重试 retry_max 次（第 retry_max+1 次失败才收口）——
    非写不可的（这里是偏好）转待整理，其余的（这里是事件）留在条目库里，照样查得到。"""
    app.ws.write("MEMORY.md", ensure_sections("# MEMORY\n", "zh").replace("## 偏好\n", "## 偏好\n- 喜欢美式咖啡\n"))
    app.session_store.add_message("main", "user", "下周三去杭州出差")
    await app.memory.note("他不吃香菜", kind="preference", quote="不吃香菜")
    due = (datetime.now(app.memory.tz) + timedelta(days=10)).date().isoformat()
    box: dict = {"valid_until": due}
    fake_llm.responder = _responder(box)
    res = await app.memory.consolidate()
    assert res["outcome"] == "edits_rejected"
    assert float(app.db.kv_get("memory.watermark") or 0) > 0  # 没并进文件，但已经记在条目库里：水位推进，这段对话不用再读
    assert any(h["kind"] == "claim" for h in app.memory.search_many(["杭州"]))  # 当轮就查得到
    rows = app.db.all("SELECT text, status, retries FROM memory_claims ORDER BY created_at")
    assert [(r["status"], r["retries"]) for r in rows] == [("retry", 1), ("retry", 1)]
    p = box["extract_prompt"]
    assert "偏好" in p and "喜欢美式咖啡" not in p  # 节标题索引，不给全文
    assert "他不吃香菜" in p  # 近期 claims（含没整理完的）
    event = app.db.one("SELECT kind, text, valid_until FROM memory_claims WHERE kind='event'")
    assert datetime.fromtimestamp(event["valid_until"], app.memory.tz).date().isoformat() == due
    line = next(line for line in box["reconcile_prompt"].splitlines() if line.startswith(f"- [{event['kind']}]") and event["text"] in line)
    assert due in line
    # 第二次：窗口里没有新对话，不再调抽取；待并入的两条再并一次，仍被拒
    box.pop("extract_prompt")
    assert (await app.memory.consolidate())["outcome"] == "edits_rejected"
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims")["n"] == 2 and "extract_prompt" not in box
    assert {r["retries"] for r in app.db.all("SELECT retries FROM memory_claims")} == {2}
    # 第三次：retry_max（3）次重试里的最后一次，仍排着（M-07 边界：以前到这里就收口，只重试了 2 次）
    await app.memory.consolidate()
    assert {r["status"] for r in app.db.all("SELECT status FROM memory_claims")} == {"retry"}
    assert {r["retries"] for r in app.db.all("SELECT retries FROM memory_claims")} == {3}
    # 第四次：重试用完。偏好非写不可 → 待整理；事件 → 留在条目库（不进待整理）
    await app.memory.consolidate()
    assert {r["kind"]: r["status"] for r in app.db.all("SELECT kind, status FROM memory_claims")} == {"preference": "stuck", "event": "demoted"}
    assert [c["text"] for c in app.memory.pending_review()] == ["他不吃香菜"]
    assert any(h["kind"] == "claim" and "（待整理）" in h["text"] for h in app.memory.search_many(["香菜"]))
    trip = [h for h in app.memory.search_many(["杭州"]) if h["kind"] == "claim"]
    assert trip and "待整理" not in trip[0]["text"] and "记下）" in trip[0]["text"]


async def test_success_merges_and_advances(app, fake_llm):
    app.ws.write("MEMORY.md", ensure_sections("# MEMORY\n", "zh"))
    app.session_store.add_message("main", "user", "下周三去杭州出差")
    box = {"approve": True, "valid_until": (datetime.now(app.memory.tz) + timedelta(days=10)).date().isoformat()}
    fake_llm.responder = _responder(box)
    res = await app.memory.consolidate()
    assert res["outcome"] == "applied", res
    assert "- 下周三去杭州出差" in app.ws.read("MEMORY.md") and float(app.db.kv_get("memory.watermark")) > 0
    c = app.db.one("SELECT status, merged_at FROM memory_claims")
    assert c["status"] == "kept" and c["merged_at"]
    assert (await app.memory.consolidate())["outcome"] == "no_new_signal"


def test_fixed_sections_protected():
    lines = ensure_sections("# MEMORY\n", "zh").rstrip().splitlines()
    i = lines.index("## 边界") + 1
    ok, probs = check_edits(lines, [{"op": "delete", "line": i}, {"op": "insert_after", "line": 1, "text": "## 杂项"},
                                    {"op": "insert_after", "line": i, "text": "- 别提前任"}], 12000, sections=["近况", "偏好", "长期事实", "进行中", "边界"])
    assert [e["index"] for e in ok] == [2] and len(probs) == 2


async def test_upkeep_expires_but_does_not_move_lines_by_age(app):
    md = ensure_sections("# MEMORY\n", "zh").replace("## 近况\n", "## 近况\n- 在出差（到 2020-01-01）\n- 在学吉他（到 2099-01-01）\n")
    md = md.replace("## 长期事实\n", "## 长期事实\n- 小时候住过大连\n").replace("## 边界\n", "## 边界\n- 别提前任\n")
    app.ws.write("MEMORY.md", md)
    old = now() - 90 * 86400
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,created_at,salience,first_seen,reinforced_at,target) VALUES"
                  "('clm_a','fact','他小时候住过大连','kept',?,1,?,?,'memory')", (old, old, old))
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,created_at,valid_until,target) VALUES('clm_b','state','在出差','kept',?,?,'memory')", (old, old))
    up = app.memory.upkeep()
    assert up == {"expired_claims": 1, "expired_lines": 1}
    md = app.ws.read("MEMORY.md")
    assert "在出差" not in md and "在学吉他" in md and "大连" in md and "别提前任" in md  # 90 天没提的长期事实不按天数挪走
    diary = app.ws.read(f"memory/{app.memory.today()}.md")
    assert "近况到期移出" in diary and "从长期记忆移出" not in diary
    assert {r["claim_id"]: r["status"] for r in app.db.all("SELECT claim_id, status FROM memory_claims")} == {"clm_a": "kept", "clm_b": "expired"}


async def test_boundary_injected_with_long_memory(app):
    """常驻文件不设总上限：MEMORY.md 很长也照常注入，边界一节随它进系统提示，不再单独拆出 MEMORY.md#边界。"""
    app.ws.write("MEMORY.md", ensure_sections("# MEMORY\n", "zh").replace("## 边界\n", "## 边界\n- 别提前任\n") + "很长的记忆。" * 200)
    await app.memory.note("别给他推新闻", kind="boundary", quote="别推新闻")
    await app.memory.note("他周五去看牙", kind="event")
    s = app.agent.prompt.build_system("main", "好", None)
    assert '<file path="MEMORY.md">' in s and '<file path="MEMORY.md#边界">' not in s and "别提前任" in s
    assert "别给他推新闻" in s and "他周五去看牙" in s  # 短消息不预取，但边界和 7 天内的安排照给


async def test_explicit_note_not_written_is_retried(app):
    # 真模型验收：用户明说"记住"的条目，修订后文件里没有相近的行，不能标 kept（单写手不能静默丢）
    app.ws.write("MEMORY.md", ensure_sections("# MEMORY\n", "zh"))
    await app.memory.note("不吃香菜", kind="preference", quote="我不吃香菜", explicit=True)
    c = dict(app.db.one("SELECT * FROM memory_claims"))
    assert app.memory._explicit_missing([c], "MEMORY.md") == [c]
    app.ws.write("MEMORY.md", ensure_sections("# MEMORY\n\n## 偏好\n- 不吃香菜。\n", "zh"))
    assert app.memory._explicit_missing([c], "MEMORY.md") == []


async def test_preference_always_goes_to_memory_md(app):
    # 真模型验收：Qwen 把"不吃香菜"标成 target=user，USER.md 只收身份类，偏好要进 MEMORY.md「偏好」
    await app.memory.note("不吃香菜", kind="preference", quote="我不吃香菜", explicit=True, target="user")
    assert app.db.one("SELECT target FROM memory_claims")["target"] == "memory"


def test_dedup_ignores_subject_prefix():
    # 真模型验收：「用户不吃香菜。」和「他不吃香菜」没合并成一条
    from pam.mem.memory import _bare, text_similarity
    assert text_similarity(_bare("用户不吃香菜。"), _bare("他不吃香菜")) > 0.99


async def test_any_claim_not_written_is_retried(app):
    # 真模型验收：「搬到杭州」「别提前任」标成已并入，MEMORY.md 里却没有；换了说法的同义行算写进去了
    app.ws.write("MEMORY.md", ensure_sections("# MEMORY\n\n## 长期事实\n- 用户于2026年10月从上海搬到杭州居住。\n", "zh"))
    await app.memory.note("他住在杭州，上个月从上海搬过来", kind="correction", quote="我上个月搬到杭州了")
    await app.memory.note("不要主动提起他的前任", kind="boundary", quote="以后别跟我提我前任")
    rows = [dict(r) for r in app.db.all("SELECT * FROM memory_claims ORDER BY created_at")]
    missing = app.memory._explicit_missing(rows, "MEMORY.md")
    assert [c["kind"] for c in missing] == ["boundary"]


async def test_health_note_marked_sensitive_without_flag(app):
    # 真模型验收：写手没给"在吃抗抑郁药"标敏感，进了画像
    await app.memory.note("最近在服用抗抑郁药物", kind="state", quote="我最近在吃抗抑郁的药")
    assert app.db.one("SELECT sensitivity FROM memory_claims")["sensitivity"] == "sensitive"


async def test_boundary_moved_back_to_its_section(app):
    # 真模型验收："不要主动提起他的前任"被写进了「进行中」
    app.ws.write("MEMORY.md", ensure_sections("# MEMORY\n\n## 进行中\n- 不要主动提起他/她的前任话题。\n\n## 边界\n", "zh"))
    app.memory._place_boundaries([{"kind": "boundary", "text": "不要主动提起他的前任"}])
    md = app.ws.read("MEMORY.md")
    assert md.index("前任") > md.index("## 边界") and md.count("前任") == 1


async def test_explicit_restatement_supersedes_and_wins_until_merged(app):
    # MVP E11 / W2：明说“记住改成 Y”向量上和 X 很像，不能只强化 X；整理进 MEMORY.md 前每轮注入并以新说法为准
    old = await app.memory.note("他每周二和周四晚上去公司楼下的健身房练一个小时力量，教练姓王", kind="fact", explicit=True)
    new = await app.memory.note("他每周二和周四晚上去公司楼下的健身房练一个小时力量，教练姓李", kind="fact", explicit=True)
    assert new["claim_id"] != old["claim_id"] and new["status"] == "accepted"
    st = {r["claim_id"]: r["status"] for r in app.db.all("SELECT claim_id, status FROM memory_claims")}
    assert st[old["claim_id"]] == "superseded"
    hits = app.agent.prompt.memory_hits()
    assert f"[{new['claim_id']}]" in hits and "教练姓李" in hits
    assert f"[{old['claim_id']}]" not in hits and "教练姓王" not in hits
    same = await app.memory.note("他每周二和周四晚上去公司楼下的健身房练一个小时力量，教练姓李。", kind="fact", explicit=True)
    # 强化：stored=true（只有它才算记住），claim 自己的状态在 claim_status 上；旧的 status 值照旧给
    assert same == {"ok": True, "stored": True, "note_status": "stored", "reason_code": "reinforced", "status": "reinforced",
                    "claim_status": "reinforced", "claim_id": new["claim_id"]}
    with app.db.write() as cx:
        cx.execute("UPDATE memory_claims SET created_at=created_at-7201")
    assert new["claim_id"] not in app.agent.prompt.memory_hits()  # 过了 auto_hits.recent_explicit_window_secs 不再每轮给


async def test_model_judged_near_duplicate_still_only_reinforces(app):
    a = await app.memory.note("他每周二和周四晚上去公司楼下的健身房练一个小时力量，教练姓王", kind="fact")
    b = await app.memory.note("他每周二和周四晚上去公司楼下的健身房练一个小时力量，教练姓李", kind="fact")
    assert b == {"ok": True, "stored": True, "note_status": "stored", "reason_code": "reinforced", "status": "reinforced",
                "claim_status": "reinforced", "claim_id": a["claim_id"]}
