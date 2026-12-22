# M-08 密钥兜底漏面：修复前是「一个个写入面自己记得调 looks_secret」的白名单式做法，新加一个写入面就自动漏
# （memory.files.put、diary.db、换库恢复都漏过），正则也漏 sk_live_ / JWT / 19 位账号。
# 现在：① 写入面集中登记在 mem/memory_guard.py 的 SWEEP_SURFACES，下面表驱动地把真实入口逐个对上表（漏一个就红）；
# ② claim / item 落库只有一个口子（memory_source._insert），前面哪层漏了这里还不写；③ 正则补上三类；④ dry_run 清单只给脱敏样例。
# 全部假模型 / 直接构造数据。
# 跑：cd core && uv run pytest tests/test_memory_secret_surfaces.py
from __future__ import annotations

import importlib
import inspect
from pathlib import Path

import pytest

from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc
from pam.mem import forget_block
from pam.mem import memory as mem
from pam.mem import memory_source
from pam.mem.memory import ensure_sections, secret_hits
from pam.mem.memory_files import REPORT_ONLY, routes
from pam.mem.memory_guard import SWEEP_SURFACES, SURFACES_BY_ID, dry_run_report, new_hits, scrub_text, secret_sweep

PAM = Path(__file__).resolve().parents[1] / "src/pam"
JUDGMENT = ("secret_sweep(", "new_hits(", "scrub_text(", "sweep_workspace(", "looks_secret(", "redact_secrets(")
STRIPE = "sk_live_51H8xYzAbCdEfGhIjKlMnOp"  # 构造样本，不是真 key
RK = "rk_live_9ZzYyXxWwVvUuTtSsRrQq"  # 构造样本
JWT = ("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4ifQ"
       ".dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1gFWFOEjXk")  # 构造样本
ACCT = "6222020200000000000"


def rpc_of(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


# ---------- ① 登记表：真实写入入口逐个对上表，漏一个就红 ----------
def _writes(app) -> list[str]:
    """记忆页的 RPC 写入入口（routes 里 kind=write 的那些）：新增一个写入入口就必须在 SWEEP_SURFACES 里登记。"""
    return sorted(r.name for r in routes(app) if getattr(r, "kind", "") == "write")


def test_every_memory_write_route_is_registered(app):
    unregistered = [n for n in _writes(app) if n not in SURFACES_BY_ID]
    assert unregistered == [], f"这些写入入口没登记进 SWEEP_SURFACES（mem/memory_guard.py）：{unregistered}"


def test_report_only_entries_are_registered_as_report(app):
    """只减不增的入口（不写新正文）也必须登记，并且如实标成 report：不假装拦过。"""
    for sid in REPORT_ONLY:
        assert sid in SURFACES_BY_ID and SURFACES_BY_ID[sid].guard == "report", sid
        assert SURFACES_BY_ID[sid].note, f"{sid} 要说清为什么不拦"
    assert set(REPORT_ONLY) <= set(_writes(app))


def test_every_surface_resolves_and_really_reads_the_judgment():
    """每条登记的 where 都指得到真函数；要拦的（deny / drop / scrub / funnel）那段源码里真的读了判定——
    登记了却没接上（改了名、逻辑被删）在这里就红。"""
    for s in SWEEP_SURFACES:
        fn = _resolve(s.where)
        assert callable(fn), s.where
        if s.guard in ("deny", "drop", "scrub", "funnel"):
            src = inspect.getsource(fn)
            assert any(k in src for k in JUDGMENT), f"{s.id} 登记的 {s.where} 里没有读密钥判定"


def _resolve(dotted: str):
    module, _, qual = dotted.partition(":")
    obj = importlib.import_module(module)
    for part in qual.split("."):
        obj = getattr(obj, part)
    return obj


def test_surface_ids_are_named_in_the_code():
    """记忆自己这半边：登记的名字必须在代码里出现（调用处写着 surface="…"）：光在表里加一行、代码没接，等于没拦。
    另外几个面在别的单元里（ingest / agent_ingest / chat.intro）：它们调的是同一份 looks_secret / redact_secrets，
    正则升级自动覆盖，但名字没法在它们的文件里写——那几条只核 where 那段真的读了判定（见上一个用例），残余风险写在报告里。"""
    code = "\n".join(p.read_text(encoding="utf-8") for p in PAM.rglob("*.py") if p.name != "memory_guard.py")
    missing = [s.id for s in SWEEP_SURFACES if s.where.startswith("pam.mem.") and f'"{s.id}"' not in code]
    assert missing == [], f"这些登记的名字在代码里找不到（没接上）：{missing}"


def test_claims_and_items_only_land_through_the_funnel():
    """memory_claims / memory_items 的 INSERT 只许出现在 memory_source（那一层是密钥兜底的最后一层）。
    别的文件自己拼 INSERT 就绕过了兜底——新加一个那样的写入面，这里红。"""
    bad = []
    for p in PAM.rglob("*.py"):
        src = p.read_text(encoding="utf-8")
        if ("INSERT INTO memory_claims" in src or "INSERT INTO memory_items" in src) and p.name != "memory_source.py":
            bad.append(str(p.relative_to(PAM)))
    assert bad == [], f"这些文件绕过了 memory_source 的写入口：{bad}"


# ---------- ② 正则：漏掉的三类补上，别误伤 ----------
@pytest.mark.parametrize("text,kind", [
    (f"他把 stripe key {STRIPE} 贴在群里了", "stripe"),
    (f"限制 key 是 {RK}", "stripe"),
    (f"Authorization: Bearer {JWT}", "jwt"),
    (f"账号 {ACCT}", "account"),
    ("卡号 6222 0202 0000 0000 000", "account"),
    ("sk-abcdefgh12345678", "key"),
    ("密码是 482913", "password"),
])
def test_new_patterns_hit(text, kind):
    assert kind in [h["kind"] for h in secret_hits(text)]


@pytest.mark.parametrize("text", [
    "他今年 30 岁，住在杭州",  # 普通句子
    "订单号 1767225600123",  # 13 位、不过 Luhn
    "时间戳 1754572800123456789",  # 19 位纳秒时间戳：不是账号
    "他在 2026-12-07 去杭州",  # 日期
    "token 这个说法本身不算",  # 提到 token 这个词，没给值
])
def test_patterns_do_not_overreach(text):
    assert secret_hits(text) == []


# ---------- ③ dry_run 清单：构造样本被列出来，且原值不落任何地方 ----------
def test_dry_run_lists_the_sample_and_keeps_the_raw_value_out(app):
    """验收：一条含 sk_live_ 与 JWT 的构造样本在 dry_run 下被列出来（种类 + 脱敏样例），原值不进返回值、不落库、不落盘。"""
    sample = f"他让我记一下：{STRIPE} 和 {JWT}"
    before = _state(app)
    rep = dry_run_report([{"name": "构造样本", "text": sample}], surface="memory.note")
    assert rep["dry_run"] is True and rep["hit_samples"] == 1
    hits = rep["items"][0]["hits"]
    assert {h["kind"] for h in hits} == {"stripe", "jwt"}
    assert [h["label"] for h in hits] == ["Stripe 密钥", "JWT"]
    blob = repr(rep)
    assert STRIPE not in blob and JWT not in blob  # 原值不出现
    assert hits[0]["sample"].startswith("sk_") and "***" in hits[0]["sample"]  # 只给个形状
    assert _state(app) == before  # dry_run 什么都不写


def _state(app) -> dict:
    return {"claims": app.db.one("SELECT COUNT(*) AS n FROM memory_claims")["n"],
            "items": app.db.one("SELECT COUNT(*) AS n FROM memory_items")["n"],
            "events": app.db.one("SELECT COUNT(*) AS n FROM events")["n"],
            "files": {rel: app.ws.read(rel) for rel in ("MEMORY.md", "USER.md")},
            "diary": app.ws.read(f"memory/{app.memory.today()}.md")}


# ---------- ④ 各个漏过的写入面现在都拦得住 ----------
async def test_memory_files_put_rejects_a_new_secret_line(app):
    """memory.files.put（以前唯一没过判定的写文件入口）：新加进来的行里有密钥 → secret_rejected，整份不写。"""
    base = ensure_sections("# MEMORY\n", "zh")
    app.ws.write("MEMORY.md", base)
    rpc = rpc_of(app)
    with pytest.raises(RpcError) as e:
        await rpc.call("memory.files.put", {"name": "MEMORY", "content": base + f"\n## 偏好\n- 他的 key 是 {STRIPE}\n"}, None)
    assert e.value.code == "secret_rejected"
    assert STRIPE not in app.ws.read("MEMORY.md")


async def test_memory_files_put_still_saves_when_the_line_was_already_there(app):
    """文件里本来就有一行（升级前写下的）不挡他保存：只拦这次新加进来的行，否则这份文件以后谁都存不下去。"""
    old = ensure_sections("# MEMORY\n", "zh") + f"\n## 偏好\n- 旧的 {STRIPE}\n"
    app.ws.write("MEMORY.md", old)
    new = old + "- 他喜欢美式咖啡\n"
    await rpc_of(app).call("memory.files.put", {"name": "MEMORY", "content": new}, None)
    assert "他喜欢美式咖啡" in app.ws.read("MEMORY.md")


def test_new_hits_only_counts_the_added_lines():
    have = "## 偏好\n- 旧的 sk_live_51H8xYzAbCdEfGhIjKlMnOp\n"
    assert new_hits(have, have + "- 他喜欢美式咖啡\n") == []
    got = new_hits(have, have + f"- 新加的一行 {JWT}\n")
    assert [h["kind"] for h in got] == ["jwt"] and JWT in got[0]["line"]


def test_note_rejects_stripe_and_jwt(app):
    """聊天里记一笔：以前 sk_live_ / JWT 认得出来吗？认不出来就整条进库了。"""
    r = secret_sweep((f"他的 stripe {STRIPE}",), surface="memory.note")
    assert r["hit"] is True and r["hits"][0]["kind"] == "stripe"


async def test_note_tool_rejects_the_sample(app):
    res = await app.memory.note(f"他的 stripe key 是 {STRIPE}", kind="fact")
    assert res["note_status"] == "rejected" and res["reason_code"] == "secret"
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims")["n"] == 0


def test_funnel_refuses_a_claim_that_skipped_every_check(app):
    """底下的口子（memory_source._insert）：前面的面漏了，这里还不写——返回 False（没写），一行都不落库。"""
    assert memory_source.add_claim(app.db, {"claim_id": "clm_x", "kind": "fact", "text": f"key {STRIPE}"}) is False
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims")["n"] == 0
    assert memory_source.put_item(app.db, {"item_id": "mem_x", "text": f"token {JWT}", "source": "x", "created_at": 0}) is False
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_items")["n"] == 0


def test_diary_settle_masks_the_value_before_it_reaches_diary_db(app):
    """diary.db（模型写的那篇日记）：值换成占位，说话的部分留着；换不出正文的那天当没写成。"""
    app.diary.gen.refresh_names()
    mask = app.diary.gen.secret_mask
    title, body = app.diary.gen.settle("密钥", f"他今天把 {STRIPE} 发给我了，说以后再问他要。")
    assert STRIPE not in body and "发给我了" in body and mask in body
    title, body = app.diary.gen.settle("密钥", f"{STRIPE}")
    assert body.strip() in ("", mask)


def test_restore_sweeps_the_memory_files(app):
    """换库恢复（forget_block.reapply）：包里带回来的记忆文件同样过一遍，值换成占位。"""
    md = ensure_sections("# MEMORY\n", "zh") + f"\n## 偏好\n- 他用 {STRIPE}\n"
    app.ws.write("MEMORY.md", md)
    forget_block.reapply(app)
    got = app.ws.read("MEMORY.md")
    assert STRIPE not in got and "他用" in got


def test_scrub_text_keeps_everything_but_the_value():
    text = f"他给了 {STRIPE} 和账号 {ACCT}，别的没变"
    out, n = scrub_text(text)
    assert n == 2 and STRIPE not in out and ACCT not in out
    assert out.startswith("他给了 ") and out.endswith("，别的没变")
