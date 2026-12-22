# 整主题遗忘（Forget.topic）：多说法拆开匹配；原始观察、摘出的条目、推出的 claim、日记、后台流水一并删；屏蔽后不再入库、不再摘要；
# exclude 里的说法不算命中；什么都没删到时 forget 的回复照实说 0 条。
from __future__ import annotations

from pam.store.db import dumps, now
from pam.mem.forget import Forget
from pam.entry.rpc import Rpc


def seed(app):
    app.ingest.register_source("android.sms", platform="android", origin_kind="message")
    app.ingest.register_source("mac.chrome_history", platform="macos", origin_kind="browser")
    app.ingest.put_observations("android.sms", [
        {"kind": "sms", "text": "【某某招聘】诚邀你参加面试，面试时间 周五 14:00"},
        {"kind": "sms", "text": "【快递】您的包裹已到驿站"},
    ])
    app.ingest.put_observations("mac.chrome_history", [
        {"kind": "browser.visit", "text": "Senior Engineer | example.com/jobs/123", "raw_ref": "https://example.com/jobs/123"},
        {"kind": "browser.visit", "text": "关于我们 | 腾讯招聘 | 客服中心", "raw_ref": "https://example.org/about"},
    ])
    ids = {r["text"][:6]: r["id"] for r in app.db.all("SELECT id, text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id")}
    job_sms = next(v for k, v in ids.items() if "招聘" in k)
    with app.db.write() as c:
        c.execute("INSERT INTO memory_items(item_id, text, source, created_at, source_ref) VALUES('mem_a','10 月收到一条视频邀约短信','message:android.sms',?,?)",
                  (now(), f"obs:{job_sms}"))
        c.execute("INSERT INTO memory_items(item_id, text, source, created_at, source_ref) VALUES('mem_b','收到快递到站短信','message:android.sms',?,'')", (now(),))
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at,evidence) VALUES('c_job','state','他最近在看新机会','x','','kept','r',?,?)",
                  (now(), dumps([{"kind": "external", "item": "mem_a"}])))
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at) VALUES('c_cat','fact','养了一只橘猫','x','','kept','r',?)", (now(),))
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at,topic) VALUES('c_old','state','','x','','forgotten','r',?,'求职面试')", (now(),))
        c.execute("INSERT INTO workflow_runs(run_id, workflow, trigger, status, started_at) VALUES('wf1','summarize','t','succeeded',?)", (now(),))
        c.execute("INSERT INTO workflow_steps(run_id, step, kind, status, output, started_at) VALUES('wf1','digest_sms','llm','succeeded',?,?)",
                  (dumps({"rows": [{"text": "收到面试邀请短信"}]}), now()))
    app.ws.write("MEMORY.md", "# MEMORY\n\n## 近况\n- 他在准备面试\n- 养了一只橘猫\n")
    app.ws.write("memory/2026-11-11.md", "# 2026-11-11\n\n- 收到求职平台的简历推荐\n- 去买了猫粮\n")
    return Rpc(app, background=lambda c: None)


def test_terms_split():
    assert Forget._terms(["求职 找工作、面试", "open to work", "简历,招聘"]) == ["求职", "找工作", "面试", "open to work", "简历", "招聘"]


async def test_forget_topic_all_layers_and_block(app):
    rpc = seed(app)
    r = app.forget.topic(["求职 面试、简历", "招聘", "/jobs"], ["腾讯招聘"])
    assert r["layers"]["observations"] == 2 and r["layers"]["derived_items"] == 1 and r["layers"]["workflow_steps"] == 1
    left = [x["text"] for x in app.db.all("SELECT text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id")]
    assert sorted(left) == sorted(["【快递】您的包裹已到驿站", "关于我们 | 腾讯招聘 | 客服中心"])  # exclude 的页脚不算
    assert [x["item_id"] for x in app.db.all("SELECT item_id FROM memory_items")] == ["mem_b"]
    st = {x["claim_id"]: (x["status"], x["text"]) for x in app.db.all("SELECT claim_id, status, text FROM memory_claims")}
    assert st["c_job"] == ("forgotten", "") and st["c_cat"][0] == "kept"  # 由被删条目推出的 claim 一并撤
    assert app.db.one("SELECT topic FROM memory_claims WHERE claim_id='c_old'")["topic"] is None and r["layers"]["claim_labels"] == 1
    assert "面试" not in app.ws.read("MEMORY.md") and "橘猫" in app.ws.read("MEMORY.md")
    assert "简历" not in app.ws.read("memory/2026-11-11.md") and "猫粮" in app.ws.read("memory/2026-11-11.md")
    assert "面试" not in (app.db.one("SELECT output FROM workflow_steps")["output"])
    assert r["deleted"] > 0 and "求职" in r["blocked"]

    # 屏蔽后入库不按话题拦（不再记由写记忆的模型按 {{no_record}} 遵守），话题进了那一句
    n = app.ingest.put_observations("android.sms", [{"kind": "sms", "text": "【某某招聘】邀请你参加二面"}, {"kind": "sms", "text": "【银行】入账 100 元"}])
    assert n == 2 and "求职" in app.forget.no_record()
    assert (await rpc.call("memory.topics.blocked", {}, None))["terms"][:3] == ["求职", "面试", "简历"]
    u = await rpc.call("memory.topics.unblock", {"terms": ["求职", "面试", "简历", "招聘", "/jobs"]}, None)
    assert u == {"terms": [], "exclude": []}
    assert app.ingest.put_observations("android.sms", [{"kind": "sms", "text": "【某某招聘】邀请你参加三面"}]) == 1


def test_execute_reports_zero(app):
    r = app.forget.execute(["完全不存在的说法"])
    assert r["deleted"] == 0 and r["verified_clean"] is False and "一条都没删掉" in r["note"]
