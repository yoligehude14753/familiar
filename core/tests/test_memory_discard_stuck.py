# 整批丢弃「待整理」里某一类来源的条目（pam.memory_source.discard_stuck，命令行 pam memory discard-stuck）：
# 只动这一类、先留底、不留「不再记」的标记（遗忘围栏、纠正）、不连带别的条目、不恢复旧条、不动文件和日记，可以重复跑。
# 带 diary 时把当初为这些条目写进日记的那一行也留底并删掉：只删整行就是那条条目（可带它自己那句引文）的行，默认不删，丢弃过的也能补删。样例全是编的。
# 跑：uv run pytest tests/test_memory_discard_stuck.py
from __future__ import annotations

import argparse
import json
import stat

from pam import cli
from pam.mem import memory
from pam.mem.memory_source import discard_stuck
from test_memory_infer import add_claim

OLD = "agent_runtime:agent.codex"
MEMORY_MD = "# MEMORY\n\n## 近况\n\n## 偏好\n- 他喜欢把结账页做成一步\n\n## 长期事实\n\n## 进行中\n\n## 边界\n"


def seed(app) -> dict[str, str]:
    """两条旧会话来的「待整理」（一条取代过一条旧的），加上不该动的：聊天里来的「待整理」、同来源已并入的、来源名只是开头像的、被取代的旧条。"""
    add_claim(app, "clm_old_base", "他在 demo-shop 项目里用旧的结账页", origin=OLD, status="superseded")
    add_claim(app, "clm_old_1", "他在 demo-shop 项目里把结账页做成一步", origin=OLD, status="stuck")
    add_claim(app, "clm_old_2", "他在 demo-blog 项目里加了订阅", origin="agent_runtime:agent.cursor", status="stuck")
    add_claim(app, "clm_chat", "他说结账页要做成一步", origin="chat", status="stuck", kind="preference")
    add_claim(app, "clm_kept", "他在 demo-shop 项目里改过登录页", origin=OLD, status="kept")
    add_claim(app, "clm_alike", "他在 demo-notes 项目里写笔记", origin="agent_runtime_x:agent.codex", status="stuck")
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET supersedes_claim_id='clm_old_base' WHERE claim_id='clm_old_1'")
    app.ws.write("MEMORY.md", MEMORY_MD, commit_msg="seed")
    app.memory.append_diary(["- 他在 demo-shop 项目里把结账页做成一步"], "记一笔")
    app.session_store.add_message("main", "user", "我在 demo-shop 项目里把结账页做成一步了")  # 字面和要丢的那条重合：忘掉的路径会把它放进围栏
    return {r["claim_id"]: r["status"] for r in app.db.all("SELECT claim_id, status FROM memory_claims")}


def state(app) -> dict:
    return {"status": {r["claim_id"]: r["status"] for r in app.db.all("SELECT claim_id, status FROM memory_claims")},
            "corrections": app.db.one("SELECT COUNT(*) AS n FROM memory_corrections")["n"],
            "memory_md": app.ws.read("MEMORY.md"), "diary": app.ws.read(f"memory/{app.memory.today()}.md"),
            "texts": {r["claim_id"]: r["text"] for r in app.db.all("SELECT claim_id, text FROM memory_claims")}}


def backups(app) -> list:
    d = app.cfg.data_dir / "backups"
    return sorted(d.glob("memory_stuck_*.jsonl")) if d.exists() else []


async def test_dry_run_counts_only(app):
    seed(app)
    before = state(app)
    out = discard_stuck(app, "agent_runtime")
    assert out["matched"] == 2 and out["stuck"] == 4 and out["discarded"] == 0 and out["backup"] == ""
    assert state(app) == before and backups(app) == []


async def test_discards_only_that_origin_and_leaves_no_marker(app):
    seed(app)
    app.memory.reindex()
    found = lambda: [h for h in app.memory.search("demo-blog 订阅", top_k=8) if "clm_old_2" in str(h.get("ref"))]  # noqa: E731
    assert found()  # 「待整理」的条目本来查得到
    before = state(app)
    out = discard_stuck(app, "agent_runtime:", apply=True)  # 带不带冒号一样
    assert out["matched"] == 2 and out["discarded"] == 2 and out["stuck"] == 2
    after = state(app)
    changed = {k for k in before["status"] if before["status"][k] != after["status"][k]}
    assert changed == {"clm_old_1", "clm_old_2"} and {after["status"][k] for k in changed} == {"dropped"}
    assert "dropped" not in memory.ACTIVE  # 丢弃的不挡以后再记同样的事
    assert after["status"]["clm_old_base"] == "superseded"  # 它取代过的旧条没有被放回来
    assert after["corrections"] == before["corrections"] == 0  # 没留「不再记」的标记
    assert after["memory_md"] == before["memory_md"] and after["diary"] == before["diary"] and after["texts"] == before["texts"]
    assert {r["claim_id"] for r in app.memory.pending_review()} == {"clm_chat", "clm_alike"}  # 「待整理」里只剩不是这一类的
    assert not found()  # 不再被检索读回
    [bak] = backups(app)
    assert str(bak) == out["backup"] and stat.S_IMODE(bak.stat().st_mode) == 0o600
    rows = [json.loads(ln) for ln in bak.read_text(encoding="utf-8").splitlines()]
    assert [r["claim_id"] for r in rows] == ["clm_old_1", "clm_old_2"] and all(r["status"] == "stuck" and r["text"] for r in rows)  # 留底是动手前的原样


async def test_rerun_is_a_noop(app):
    seed(app)
    discard_stuck(app, "agent_runtime", apply=True)
    once = state(app)
    out = discard_stuck(app, "agent_runtime", apply=True)
    assert out["matched"] == 0 and out["discarded"] == 0 and out["backup"] == ""
    assert state(app) == once and len(backups(app)) == 1


async def test_cli_prints_counts_not_text(app, capsys):
    seed(app)
    await cli.cmd_memory(app, argparse.Namespace(op="discard-stuck", origin="agent_runtime", apply=True, diary=True))
    printed = capsys.readouterr().out
    out = json.loads(printed)
    assert out["discarded"] == 2 and out["backup"].endswith(".jsonl") and "demo-shop" not in printed
    assert out["diary_removed"] == 1 and out["diary_backup"].endswith("_diary.jsonl")


# ---------- 日记里对应的行（diary=True） ----------
MINE = "- 他在 demo-shop 项目里把结账页做成一步"
FIX = "- 更正：他在 demo-blog 项目里加了订阅（取代：他在 demo-blog 项目里没有订阅）"
QUOTED = "- 他在 demo-wiki 项目里整理了目录（“把 demo-wiki 的目录整理一下”）"  # 整理时写进日记的行后面带那条的引文
STAY = ["- 他说结账页要做成一步",  # 聊天里来的那条「待整理」
        "- 他在 demo-wiki 项目里整理了目录（“另一句话”）",  # 引文不是那条的
        "- 他在 demo-shop 项目里把结账页做成一步，还加了优惠码",  # 只是像，不是逐字相同
        "- 他在 demo-notes 项目里记了周报"]  # 要丢的条目里有一条也是这句话，但聊天里记下的另一条还在


def seed_diary(app) -> str:
    seed(app)  # 日记里已有 MINE 那一行
    add_claim(app, "clm_old_3", "他在 demo-notes 项目里记了周报", origin=OLD, status="stuck")
    add_claim(app, "clm_same", "他在 demo-notes 项目里记了周报", origin="chat", status="kept")
    add_claim(app, "clm_old_4", "他在 demo-wiki 项目里整理了目录", origin=OLD, status="stuck")
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET quote='把 demo-wiki 的目录整理一下' WHERE claim_id='clm_old_4'")
    app.memory.append_diary([FIX, QUOTED, *STAY], "再记几笔")
    return f"memory/{app.memory.today()}.md"


async def test_diary_untouched_by_default_and_dry_run_only_counts(app):
    rel = seed_diary(app)
    before = app.ws.read(rel)
    out = discard_stuck(app, "agent_runtime", diary=True)  # 只数
    assert out["matched"] == 4 and out["diary_lines"] == 3 and out["diary_removed"] == 0 and out["diary_backup"] == ""
    assert app.ws.read(rel) == before and backups(app) == []
    out = discard_stuck(app, "agent_runtime", apply=True)  # 不带 diary：日记不动，结果里也没有日记那几项
    assert out["discarded"] == 4 and "diary_lines" not in out and app.ws.read(rel) == before


async def test_diary_lines_removed_with_backup_and_rerun_is_a_noop(app):
    rel = seed_diary(app)
    md = app.ws.read("MEMORY.md")
    out = discard_stuck(app, "agent_runtime", apply=True, diary=True)
    assert out["discarded"] == 4 and out["diary_lines"] == 3 and out["diary_removed"] == 3
    left = app.ws.read(rel).splitlines()
    assert not {MINE, FIX, QUOTED} & set(left) and all(ln in left for ln in STAY)
    assert left[0].startswith("# ") and any(ln.startswith("## ") for ln in left)  # 日期标题和小节标题还在
    assert app.ws.read("MEMORY.md") == md
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_corrections")["n"] == 0
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='clm_same'")["status"] == "kept"
    bak = [p for p in backups(app) if p.name.endswith("_diary.jsonl")]
    assert len(bak) == 1 and str(bak[0]) == out["diary_backup"] and stat.S_IMODE(bak[0].stat().st_mode) == 0o600
    rows = [json.loads(ln) for ln in bak[0].read_text(encoding="utf-8").splitlines()]
    assert sorted(r["text"] for r in rows) == sorted([MINE, FIX, QUOTED]) and all(r["file"] == rel and r["line"] > 0 for r in rows)  # 留底是删之前的原行
    assert not [h for h in app.memory.search("demo-blog 订阅", top_k=20) if "订阅" in h["text"]]  # 条目和日记行都不再被检索读回
    once, n = app.ws.read(rel), len(backups(app))
    out = discard_stuck(app, "agent_runtime", apply=True, diary=True)
    assert out["matched"] == 0 and out["diary_lines"] == 0 and out["backup"] == "" and out["diary_backup"] == ""
    assert app.ws.read(rel) == once and len(backups(app)) == n


async def test_diary_lines_of_an_earlier_discard_can_be_removed_later(app):
    rel = seed_diary(app)
    discard_stuck(app, "agent_runtime", apply=True)  # 先只丢条目
    assert MINE in app.ws.read(rel)
    out = discard_stuck(app, "agent_runtime", apply=True, diary=True)  # 之后补删日记行
    assert out["matched"] == 0 and out["discarded"] == 0 and out["backup"] == "" and out["diary_removed"] == 3
    left = app.ws.read(rel).splitlines()
    assert not {MINE, FIX, QUOTED} & set(left) and all(ln in left for ln in STAY)
    assert len(backups(app)) == 2
