# 用户 11-12：动态不要「早报 / 午报 / 晚报」这种固定时间分期，有新内容就更新；卡片字少，只放标题和一两句要点，核对提示收进详情。
# 后台一个 interval 作业查能不能看（feed.refresh_due）：夜里、前台在用、刚看过先不看；值不值得写由选题那一步看事实判断（HARD-RULES D-01）；
# 卡片要点 summary = 正文开头一两句（policies/feed.toml card.*），模型漏写的候选编号 [c12] 不给用户看。
import asyncio
from datetime import datetime

import pytest

from conftest import finish, step_of
from pam.store.db import new_id
from pam.feeds import feed_card
from pam.entry.rpc import Rpc


def _at(app, hour: int, minute: int = 0) -> float:
    return datetime.now(app.tasks.tz).replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp()


def _clock(monkeypatch, t: float) -> None:
    monkeypatch.setattr("pam.feeds.feed.now", lambda: t)
    monkeypatch.setattr("time.time", lambda: t)


def _edition(app, at: float, kind: str = "update") -> str:
    p = app.feed.ensure_default_prompt()
    eid = new_id("ed")
    day = datetime.fromtimestamp(at, app.tasks.tz).strftime("%Y-%m-%d")
    with app.db.write() as c:
        c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,title,trigger,generated_at) VALUES(?,?,?,?,?,?,?)", (eid, p["prompt_id"], kind, day, "t", "test", at))
        c.execute("UPDATE feed_prompts SET created_at=?, updated_at=?", (at - 60, at - 60))  # 指令是这一期之前写的，不算新信号
    return eid


def _quiet_fg(app, monkeypatch, busy: bool = False) -> None:
    monkeypatch.setattr(app.background, "foreground", lambda *_a, **_k: busy)


async def test_no_fixed_time_feed_jobs_left(app):
    with app.db.write() as c:  # 老库里留着的三个固定时刻作业：启动时删掉
        for k in ("morning", "midday", "evening"):
            c.execute("INSERT OR IGNORE INTO tasks(job_id,title,prompt,schedule_key,kind,is_heartbeat,enabled,created_at,updated_at) VALUES(?,?,?,?,?,1,1,1,1)",
                      (f"heartbeat-feed-{k}", k, k, "daily@08:00", "feed"))
    app.tasks.ensure_builtin()
    feed_jobs = app.db.all("SELECT job_id, schedule_key, prompt FROM tasks WHERE kind='feed'")
    assert [(j["job_id"], j["prompt"]) for j in feed_jobs] == [("heartbeat-feed-refresh", "refresh")]
    assert feed_jobs[0]["schedule_key"].startswith("interval@")


async def test_first_edition_written_when_idle_daytime(app, monkeypatch):
    _clock(monkeypatch, _at(app, 14))
    _quiet_fg(app, monkeypatch)
    assert app.feed.refresh_due() is None


async def test_quiet_hours_and_foreground_wait(app, monkeypatch):
    _quiet_fg(app, monkeypatch)
    _clock(monkeypatch, _at(app, 23, 30))
    assert app.feed.refresh_due() == "quiet_hours"
    _clock(monkeypatch, _at(app, 6, 59))
    assert app.feed.refresh_due() == "quiet_hours"
    _clock(monkeypatch, _at(app, 9))
    _quiet_fg(app, monkeypatch, busy=True)
    assert app.feed.refresh_due() == "foreground"


async def test_model_decides_whether_to_write(app, fake_llm, monkeypatch):
    # 程序不再按「隔了多久、新增几条」定写不写：把上一期的时间和之后新增了什么交给选题，它交空选题就不写
    _quiet_fg(app, monkeypatch)
    t = _at(app, 15)
    _edition(app, t - 4 * 3600)
    _clock(monkeypatch, t)
    assert app.feed.refresh_due() is None  # 4 小时前写过、之后没有新信号：照样可以去看
    seen = []

    def r(messages, role, tools):
        if step_of(messages) == "feed/plan":
            seen.append(messages[0]["content"])
            return finish(beats=[])
        return "好的。"
    fake_llm.responder = r
    assert await app.feed.refresh() == {"skipped": "nothing_new"}
    assert app.db.one("SELECT COUNT(*) AS n FROM editions")["n"] == 1  # 没写新的一期
    last = datetime.fromtimestamp(t - 4 * 3600, app.tasks.tz).strftime("%Y-%m-%d %H:%M")
    assert f"上一期写于 {last}" in seen[0] and "（没有）" in seen[0]
    assert app.feed.refresh_due() == "too_soon"  # 刚看过：防抖，不每次检查都调模型
    _clock(monkeypatch, t + 61 * 60)
    app.feed.set_prompt("多写 AI agent 的新进展")
    assert app.feed.refresh_due() is None
    await app.feed.refresh()
    assert "多写 AI agent 的新进展" in seen[1]
    assert app.db.one("SELECT updated_at FROM feed_prompts")["updated_at"] > t


async def test_debounce_after_an_edition_and_old_keys_ignored(app, monkeypatch):
    _quiet_fg(app, monkeypatch)
    t = _at(app, 16)
    _edition(app, t - 30 * 60)
    _clock(monkeypatch, t)
    assert app.feed.refresh_due() == "too_soon"  # 半小时前刚写过
    with app.db.write() as c:
        c.execute("UPDATE editions SET generated_at=?", (t - 61 * 60,))
    assert app.feed.refresh_due() is None
    d = app.cfg.data_dir / "design" / "policies"  # 线上覆盖里留着已删的键：不报错、不起作用
    d.mkdir(parents=True, exist_ok=True)
    (d / "feed.toml").write_text("[refresh]\nmax_gap_minutes = 720\nmin_new_signals = 5\n", encoding="utf-8")
    assert app.feed.refresh_due() is None


async def test_manual_generate_always_plans(app, fake_llm):
    seen = []

    def r(messages, role, tools):
        if step_of(messages) == "feed/plan":
            seen.append(messages[0]["content"])
        return "好的。"
    fake_llm.responder = r
    with pytest.raises(Exception):
        await app.feed.generate()
    assert seen and "后台自己来看" not in seen[0]  # 他自己点的：不带「可以不写」那一段


async def test_refresh_skips_without_model_call(app, fake_llm, monkeypatch):
    _clock(monkeypatch, _at(app, 23, 30))
    _quiet_fg(app, monkeypatch)
    assert await app.feed.refresh() == {"skipped": "quiet_hours"}
    assert app.db.one("SELECT COUNT(*) AS n FROM editions")["n"] == 0


@pytest.mark.parametrize("body, want", [
    ("新增 **handoff**、并行 guardrails 和内置 tracing；Python 与 TypeScript 同步发布。\n\n- 第三句很长很长", "新增 handoff、并行 guardrails 和内置 tracing；"),
    ("第一句。第二句。第三句不要。", "第一句。第二句。"),
])
def test_old_unit_summary_takes_first_sentences(app, body, want):
    s = feed_card.present({"body_md": body})["summary"]  # 旧帖没有一句结论：读的时候取全文开头的整句（详见 tests/test_feed_card.py）
    assert s.startswith(want) and "第三句" not in s


def test_old_unit_summary_caps_length_on_a_boundary(app):
    s = feed_card.present({"body_md": "这" * 200})["summary"]
    assert len(s) == 60 and s.endswith("…")
    assert feed_card.present({"body_md": "看 [原文](https://x.y) 和 `code` ![图](a.png)"})["summary"] == "看 原文 和 code"


def test_internal_candidate_ids_hidden():
    assert feed_card.strip_cites("引用 [c12] 显示内存占用为 3.4MB，引用 [c10, c9] 显示为单个二进制") == "内存占用为 3.4MB，为单个二进制"
    assert feed_card.strip_cites("出发前以临近实时预报为准。") == "出发前以临近实时预报为准。"


async def test_feed_list_units_carry_summary(app):
    eid = _edition(app, _at(app, 10))
    with app.db.write() as c:
        c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,kicker,title,body_md,sources,why_did_i_see_this,verify_hint,category,origin,created_at)"
                  " SELECT 'unit_s', edition_id, prompt_id, 0, '', '标题', '第一句要点。第二句补充。第三句细节。', '[]', '', '引用 [c3] 显示价格待核实', '', 'generated', 1 FROM editions WHERE edition_id=?", (eid,))
    out = await Rpc(app, lambda c: asyncio.ensure_future(c)).call("feed.list", {}, None)
    u = next(x for e in out["editions"] for x in e["units"] if x["unit_id"] == "unit_s")
    assert u["summary"] == "第一句要点。第二句补充。"
    assert u["verify_hint"] == "价格待核实"
