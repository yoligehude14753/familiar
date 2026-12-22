# 删除的连带（docs/design/forget-cascade.md）：删消息、删会话、删定时任务、删目标线程时一起处理的东西。
#   附件（DEC-27）：被删消息带的、上传时记在这些会话名下的，没被别的消息（含排队的话）用到就连文件、登记、缩略图一起删，发 files.deleted 让端上清缓存。
#   记忆（DEC-05）：从这些消息记下的记忆、人物信息，由模型判断哪些一并忘掉；忘掉的走「已撤回」（能看、能恢复）。模型用不了时，来源全在被删消息里的一律撤回。
#   在忙的（T-095）：先作废排着的话、显式停掉名下的手机任务、作废待批卡，再停回合，等到「没有在跑、也没有排队」才删；停不下来就不删，回 busy。
#   手机任务过程（T-096）：截图、逐步轨迹、卡片存数据目录 phone-runs/<run_id>/（不在工作区、不进版本历史），只留最近 5 次且不超过 3 天（配置表可调），付款类任务做完就删最后一屏截图（scrub_phone_run）；删会话时一起删，发 phone.runs.deleted 让手机删自己那份。
# 用法：await halt(app, sids)；drop_files(app, fids)；remember_forget(app, rows)；busy_lines(app, sids=…, mids=…)；prune_phone_runs(app)
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ..base import oscompat
from .. import prompts
from ..jobs import bg
from ..base import locale as i18n

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.cascade")

HALT_WAIT_S = 20.0
RUN_KEEP = 5  # 默认值；运行时的值读配置表 PAM_PHONE_RUN_KEEP / PAM_PHONE_RUN_KEEP_S（见 run_policy），手机端本机那份固定同一组默认值（PhoneTrace.KEEP / MAX_AGE_MS）
RUN_MAX_AGE_S = 3 * 86400
RAW_SCREEN_FILES = ("screens.json", "last_screen.jpg")  # 屏幕原文 / 原图：比轨迹和卡片短命
RAW_SCREEN_MAX_AGE_S = 3 * 86400
PHONE_RUNS_DIR = "phone-runs"
RETRACT_REASON = "deleted_chat"
JUDGE_CHARS = 12000
PEOPLE_LINES = 60
PENDING: set[asyncio.Task] = set()  # 删除后在后台判断连带忘掉的那一步（测试用 settle() 等它做完）


def _meta(m) -> dict:
    if isinstance(m, dict):
        return m
    try:
        return json.loads(m or "{}") or {}
    except ValueError:
        return {}


# ---------- 附件 ----------
def attachment_ids(rows: list[dict]) -> set[str]:
    out = set()
    for r in rows:
        for a in _meta(r.get("meta")).get("attachments") or []:
            if isinstance(a, dict) and a.get("file_id"):
                out.add(str(a["file_id"]))
    return out


# ---------- 记忆：由模型判断哪些一并忘掉 ----------
def _claims_from(app: "App", ids: set[str]) -> list[dict]:
    from ..mem.memory_files import claim_cols

    cols = claim_cols(app)
    extra = [c for c in ("turn_ref", "evidence") if c in cols]
    rows = app.db.all(f"SELECT claim_id, kind, text, source_message_id{''.join(', ' + c for c in extra)} FROM memory_claims"
                      " WHERE status NOT IN ('forgotten','retracted') AND text!=''")
    out = []
    for r in rows:
        if r.get("source_message_id") in ids or r.get("turn_ref") in ids:
            out.append(r)
            continue
        ev = r.get("evidence") or ""
        if ev and any(i in ev for i in ids if i):
            mids = {e.get("message_id") for e in _list(ev) if isinstance(e, dict)}
            if mids & ids:
                out.append(r)
    return out


def _list(s: str) -> list:
    try:
        v = json.loads(s or "[]")
    except ValueError:
        return []
    return v if isinstance(v, list) else []


def _people_lines(app: "App", text: str) -> list[dict]:
    """被删的话里提到的人：他们页上的条目行（不含 frontmatter、标题）。"""
    rs = getattr(app, "relationships", None)
    if rs is None or not text:
        return []
    out = []
    for r in rs.roster():
        names = [n for n in (r["display_name"], r["nickname"], r["first_name"]) if n and len(n) >= 2]
        if not any(n in text for n in names):
            continue
        rel = f"{'memory/people' if r['kind'] == 'person' else 'memory/groups'}/{r['slug']}.md"
        rows = app.ws.read(rel).splitlines()
        skip = app.forget._frontmatter(rows)
        for i, ln in enumerate(rows, 1):
            if i > skip and ln.lstrip().startswith(("- ", "* ")) and len(ln.strip()) > 3:
                out.append({"file": rel, "line": i, "text": ln.strip().lstrip("-* ").strip(), "who": r["display_name"]})
    return out[:PEOPLE_LINES]


def snapshot(app: "App", rows: list[dict]) -> dict | None:
    """删之前记下判断要用的：被删消息里他和助理说的话、从这些消息记下的记忆、话里提到的人的条目。没有可判的返回 None。"""
    from ..store.session_tags import is_tagged_session

    tagged_ids = {session_id for session_id in {row.get("session_id") for row in rows}
                  if is_tagged_session(app.db, session_id)}
    rows = [row for row in rows if row.get("session_id") not in tagged_ids]
    ids = {r["message_id"] for r in rows if r.get("message_id")}
    if not ids:
        return None
    claims = _claims_from(app, ids)
    said = [r for r in rows if r.get("role") in ("user", "assistant") and (r.get("content") or "").strip() and not _meta(r.get("meta")).get("hidden")]
    zh = i18n.effective(app) != "en"
    who = {"user": "用户" if zh else "user", "assistant": "助理" if zh else "assistant"}
    text = "\n".join(f"{who[r['role']]}：{r['content']}" for r in said)[-JUDGE_CHARS:]
    people = _people_lines(app, text)
    if not claims and not people:
        return None
    return {"ids": sorted(ids), "text": text, "claims": claims, "people": people}


def remember_forget(app: "App", rows: list[dict]) -> asyncio.Task | None:
    """删消息 / 会话前调：记下快照，删完在后台判断并撤回。不在事件循环里（命令行）就同步走不经模型的那条。"""
    snap = snapshot(app, rows)
    if snap is None:
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        apply_forget(app, snap, None)
        return None
    t = loop.create_task(judge_forget(app, snap))
    PENDING.add(t)
    t.add_done_callback(PENDING.discard)
    return t


async def settle() -> None:
    while PENDING:
        await asyncio.gather(*list(PENDING), return_exceptions=True)


KV_FORGET_SKIPPED = "forget_judge.skipped"  # 模型没给出合规判断、这次一条都没忘的累计次数


def _valid_pick(got) -> bool:
    """memory.forget_judge 的输出契约（steps/delete_forget）：{"forget": [数字…], "people": ["p2"…]}。forget 必须是列表；people 可缺，有就必须是列表。
    只收这个形状：键名不对 / 类型不对都不当成「没有要忘的」。"""
    return isinstance(got, dict) and isinstance(got.get("forget"), list) and isinstance(got.get("people", []), list)


async def judge_forget(app: "App", snap: dict) -> dict:
    """模型用不了、或给的不是上面那个形状：一条记忆、一行人物条目都不动（不是全忘，也不是当成「没有要忘的」），记一行日志和一次计数。"""
    claims = "\n".join(f"[{i}] {c['text']}" for i, c in enumerate(snap["claims"], 1)) or "（无）"
    people = "\n".join(f"[p{i}] {p['who']}：{p['text']}" for i, p in enumerate(snap["people"], 1)) or "（无）"
    picked = None
    why = ""
    try:
        task = prompts.render("steps/delete_forget", messages=snap["text"] or "（只有附件）", claims=claims, people=people)
        from ..model import kind_call
        from ..model.llm_kinds import kind_cfg

        cfg = kind_cfg(app, "memory.forget_judge")  # temperature 0.1 / max_tokens 800 等现状值在 llm_kinds 的登记里
        res = await kind_call.chat(app.llm, cfg, [{"role": "system", "content": task + "\n\n" + i18n.lang_instruction(i18n.effective(app))}],
                                   role="memory_judge")
        from ..model import llm_json

        got = llm_json.extract(res.text)
        if _valid_pick(got):
            picked = got
        else:
            why = "输出不合规"
    except Exception as e:  # noqa: BLE001  模型用不了
        why = f"模型没回（{type(e).__name__}）"
    if picked is None:
        n = app.db.kv_incr(KV_FORGET_SKIPPED)
        log.warning("删除连带忘掉：%s，这次不忘任何记忆（累计 %d 次）", why, n)
        return {"claims": 0, "people": 0, "judged": False}
    from ..mem import memory_ops

    return await memory_ops.run(app, apply_forget, app, snap, picked)  # 撤回要等版本库提交、重建索引：放记忆操作线程，不占事件循环


def _nums(v, prefix: str = "") -> set[int]:
    out = set()
    for x in v if isinstance(v, list) else []:
        s = str(x).strip().lower()
        if prefix and s.startswith(prefix):
            s = s[len(prefix):]
        if s.isdigit():
            out.add(int(s))
    return out


def apply_forget(app: "App", snap: dict, picked: dict | None) -> dict:
    """picked=None（模型用不了）：从被删消息记下的记忆全部撤回，人物条目不动。撤回的都能在记忆页「已撤回」里恢复。"""
    from ..mem.memory_source import retract

    if picked is None:
        ids = [c["claim_id"] for c in snap["claims"]]
        lines: list[dict] = []
    else:
        ids = [snap["claims"][i - 1]["claim_id"] for i in sorted(_nums(picked.get("forget"))) if 0 < i <= len(snap["claims"])]
        lines = [snap["people"][i - 1] for i in sorted(_nums(picked.get("people"), "p")) if 0 < i <= len(snap["people"])]
    n = retract(app, ids, RETRACT_REASON) if ids else 0
    m = _retract_people(app, lines) if lines else 0
    return {"claims": n, "people": m, "judged": picked is not None}


def _retract_people(app: "App", lines: list[dict]) -> int:
    """人物页上的条目没有单独的记录：删行，同时记成一条「已撤回」的记忆（恢复后由整理并回记忆，人物页下次照它补上）。"""
    from ..mem.memory_source import insert_retracted

    by: dict[str, set[int]] = {}
    insert_retracted(app, [f"{x['who']}：{x['text']}" for x in lines], "people_page", RETRACT_REASON)  # 记忆表只由 memory_source 写
    for x in lines:
        by.setdefault(x["file"], set()).add(x["line"])
    from ..mem import memory_commit as mc

    with mc.batch(app) as ver:  # 人物页删行 + 关系索引：一段攒完按字节记一版，段外不再读盘（读的时候下一笔可能已经落盘）
        for rel, nums in by.items():
            app.forget._scrub_file(rel, nums)
        rs = getattr(app, "relationships", None)
        if rs is not None:
            rs.render_indexes(commit=False)
        ver.record("memory: forget with deleted chat")
    app.memory.reindex()
    from ..store.events import MEMORY_UPDATED, PEOPLE_UPDATED

    app.bus.emit(PEOPLE_UPDATED, {"forgotten": len(lines)})
    app.bus.emit(MEMORY_UPDATED, {"retracted": len(lines), "reason": RETRACT_REASON})
    return len(lines)


# ---------- 在忙的：先停下、作废，再删 ----------
def _queued(app: "App", sids: list[str]) -> int:
    q = ",".join("?" * len(sids))
    try:
        r = app.db.one(f"SELECT COUNT(*) AS n FROM hybrid_inputs WHERE status='queued' AND session_id IN ({q})", tuple(sids))
    except Exception:  # noqa: BLE001
        return 0
    return int(r["n"] or 0) if r else 0


def drop_queued(app: "App", sids: list[str]) -> int:
    """这些会话排着没回的话作废：被停的那一轮收尾时不会再接着起。（排队表归输入队列 agent.queue，这里只调它。）"""
    return app.agent.queue.drop_pending(sids)


def void_approvals(app: "App", sids: list[str] | None = None, mids: list[str] | None = None) -> int:
    where, args = [], []
    if sids:
        where.append(f"session_id IN ({','.join('?' * len(sids))})")
        args += sids
    if mids:
        where.append(f"message_id IN ({','.join('?' * len(mids))})")
        args += mids
    if not where:
        return 0
    n = 0
    for a in app.db.all(f"SELECT approval_id FROM approvals WHERE status='pending' AND ({' OR '.join(where)})", tuple(args)):
        try:
            app.sentinel.decide(a["approval_id"], "deny")
            n += 1
        except Exception:  # 结案失败不挡删除
            log.exception("approval %s", a["approval_id"])
    return n


def phone_runs_of(sids: list[str] | None = None, mids: list[str] | None = None) -> list:
    from ..phone import phone_use

    mids = set(mids or [])
    return [r for r in phone_use.active(queued=True)
            if (sids and r.session_id in sids) or (mids and (r.message_id in mids or (r.card and r.card[0] in mids)))]


def stop_phone_runs(app: "App", runs: list, why: str) -> int:
    """显式停掉这些手机任务（排着队的直接取消），名下待批的卡当场作废；不靠聊天里的「停止」顺带。"""
    from ..phone import phone_use

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return 0
    n = 0
    for r in runs:
        if r.stopping:
            continue
        r.stopped_by = r.stopped_by or "user"
        phone_use._void_cards(app, r)
        bg.spawn(phone_use.stop(app, r, why), name="phone_use.stop")
        n += 1
    return n


def _idle(app: "App", sids: list[str]) -> bool:
    ag = app.agent
    return not any(ag.busy(s) or s in ag.turns.inputs() for s in sids) and not _queued(app, sids)


async def halt(app: "App", sids: list[str], timeout_s: float | None = None) -> bool:
    """删会话（含子会话）前：排着的话作废 → 名下的手机任务停掉、待批卡作废 → 停回合；等到没有在跑、也没有排队。返回是否停稳。"""
    sids = list(dict.fromkeys(s for s in sids if s))
    if not sids:
        return True
    timeout_s = HALT_WAIT_S if timeout_s is None else timeout_s
    why = "对话已删除" if i18n.effective(app) != "en" else "the chat was deleted"
    drop_queued(app, sids)
    stop_phone_runs(app, phone_runs_of(sids=sids), why)
    void_approvals(app, sids=sids)
    t0 = time.monotonic()
    if not await app.agent.stop_and_wait(sids, timeout_s):  # 停回合并等 run_turn 收尾落库，免得收尾写回已删的会话
        return False
    while not _idle(app, sids) and time.monotonic() - t0 < timeout_s:
        drop_queued(app, sids)
        await asyncio.sleep(0.02)
    return _idle(app, sids)


def goal_sessions(app: "App", goal_id: str) -> list[str]:
    """删目标要先停的：讨论线程及子会话，加上 loop 正在跑的那一圈的内部会话（那一圈派出的手机任务、待批卡也要显式停）。"""
    from ..chat.sessions import sub_sessions

    g = app.goals._row(goal_id)
    out = []
    if sid := g.get("thread_session_id"):
        out += [sid, *sub_sessions(app, sid)]
    loops = getattr(app, "loops", None)
    rnd = loops.rounds.get(goal_id) if loops is not None else None
    if rnd is not None and rnd.session_id:
        out += [rnd.session_id, *sub_sessions(app, rnd.session_id)]
    return out


def task_sessions(app: "App", job_id: str, keep: str | None = None) -> list[str]:
    """删定时任务要先停的：历次运行的内部会话及子会话（发起删除的那条自己除外）。"""
    from ..chat.sessions import sub_sessions

    return [x for s in app.tasks.run_sessions(job_id) if s != keep for x in (s, *sub_sessions(app, s))]


def busy_lines(app: "App", sids: list[str] | None = None, mids: list[str] | None = None) -> list[str]:
    """删除确认框里「还在做：…」那一行的各项（只说还在做的事，不报数字之外的内部名）。"""
    zh = i18n.effective(app) != "en"
    out = []
    sids = list(sids or [])
    if sids and any(app.agent.busy(s) for s in sids):
        out.append("正在回复" if zh else "replying")
    if sids and (n := _queued(app, sids)):
        out.append(f"还有 {n} 句没回" if zh else f"{n} message(s) not answered yet")
    for r in phone_runs_of(sids=sids, mids=mids):
        goal = re.sub(r"\s+", " ", r.goal or "").strip()[:24]
        out.append((f"手机上在做「{goal}」" if goal else "手机上的任务") if zh else (f'phone task "{goal}"' if goal else "a phone task"))
    where, args = [], []
    if sids:
        where.append(f"session_id IN ({','.join('?' * len(sids))})")
        args += sids
    if mids:
        where.append(f"message_id IN ({','.join('?' * len(mids))})")
        args += list(mids)
    if where:
        r = app.db.one(f"SELECT COUNT(*) AS n FROM approvals WHERE status='pending' AND ({' OR '.join(where)})", tuple(args))
        if r and r["n"]:
            out.append(f"{r['n']} 张卡等你批" if zh else f"{r['n']} card(s) waiting for approval")
    if sids:
        subs = sum(1 for s in sids for x in app.db.all("SELECT status FROM subagents WHERE parent_session_id=?", (s,)) if x["status"] in ("running", "queued"))
        if subs:
            out.append(f"{subs} 个子任务" if zh else f"{subs} subtask(s)")
    return out


# ---------- 手机任务过程：截图、轨迹、卡片 ----------
def phone_run_dir(app: "App", run_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id or ""):
        raise ValueError(run_id)
    return app.cfg.data_dir / PHONE_RUNS_DIR / run_id


def run_policy(app: "App | None") -> tuple[int, float]:
    """手机任务过程文件的留存：(最多几次, 最多多少秒)。配置表 PAM_PHONE_RUN_KEEP / PAM_PHONE_RUN_KEEP_S，读不到用默认。"""
    try:
        from ..runtime import vars as v

        return int(v.resolve("PAM_PHONE_RUN_KEEP", app=app) or RUN_KEEP), float(v.resolve("PAM_PHONE_RUN_KEEP_S", app=app) or RUN_MAX_AGE_S)
    except Exception:  # noqa: BLE001  配置读不了就按默认，不挡清理
        return RUN_KEEP, float(RUN_MAX_AGE_S)


def scrub_phone_run(app: "App", run_id: str) -> bool:
    """付款类任务做完：删最后一屏截图（last_screen.jpg），轨迹、卡片和脱敏截断后的节点树证据照留。
    删不掉不影响任务结果，记日志；返回这张图是否已经没有了。"""
    try:
        (phone_run_dir(app, run_id) / "last_screen.jpg").unlink(missing_ok=True)
        return True
    except (OSError, ValueError) as e:
        log.warning("phone %s 付款类任务的最后一屏没删掉：%s", run_id, e)
        return False


def prune_phone_runs(app: "App", keep: int | None = None, max_age_s: float | None = None, at: float | None = None,
                     raw_max_age_s: float = RAW_SCREEN_MAX_AGE_S) -> list[str]:
    """只留最近 keep 次、且不超过 max_age_s 的（不传 = 配置表的值，见 run_policy）；返回删掉的 run_id。留下的任务里，屏幕原文和原图超过 raw_max_age_s 的单独删（轨迹、卡片照留）。"""
    pk, pa = run_policy(app)
    keep = pk if keep is None else keep
    max_age_s = pa if max_age_s is None else max_age_s
    root = app.cfg.data_dir / PHONE_RUNS_DIR
    if not root.is_dir():
        return []
    t = at if at is not None else time.time()
    dirs = sorted((d for d in root.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime, reverse=True)
    gone = [d for i, d in enumerate(dirs) if i >= keep or t - d.stat().st_mtime > max_age_s]
    for d in gone:
        oscompat.rmtree(d, ignore_errors=True)
    for d in dirs:
        if d in gone:
            continue
        for name in RAW_SCREEN_FILES:
            f = d / name
            try:
                if t - f.stat().st_mtime > raw_max_age_s:
                    f.unlink()
            except OSError:
                pass
    return [d.name for d in gone]

