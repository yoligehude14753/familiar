# 回合恢复：重启 / 主备接管后被打断的回合接着做还是问用户、交回（子任务 / 后台命令 / 手机任务办完后开一轮把结果交回对话）、清单续跑。
# 外部在用的名字不带下划线。hybrid_inputs 的直写归输入队列那一单元管（turn_queue.py）。
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime
from typing import TYPE_CHECKING

from ..base import design, handoff, jsonx, locale as i18n, tail as tailshape
from .. import prompts
from ..model import model_gate
from ..jobs import origins, bg
from ..initiative import proactive_settings
from ..runtime import shutdown
from ..store.db import now
from .turn_registry import is_active, is_resolved
from .turn_prompt import ORIGIN_SPECS
from ..store.events import DELTA_MESSAGE_START, DELTA_TURN_DONE
from ..chat.sessions import meta_of

if TYPE_CHECKING:
    from .agent import Agent
    from ..app import App

log = logging.getLogger("pam.turn_recovery")

RESUME_WITHIN_S = 7200.0  # 被重启打断的回合多久内自动接着做（R3-17；policies/reply.toml recover.auto_within_s）
RESTART_SCAN_BATCH = 50  # 重启决策往回查本轮动作时每批读多少行（按 created_at,rowid 逆序，分批查）
HANDOFF_RETRY_S = (30.0, 120.0, 600.0)  # 交回回合出错后隔多久再试（G-D21-05），试完这几次还不行就等用户下次开口
HANDOFF_STALE_S = 600.0  # 交回的结果比这更旧：给模型标明是什么时候的
DELEGATED = ("phone", "subagent")  # 交出去的事有自己的账本、重启后自己接回 / 交回，回合停在它们上面不算「对外动作结果不明」


def _malformed_call(call) -> bool:
    """工具调用项结构畸形（null / 非对象 / function 非对象）：按未决调用处理，不猜只读。"""
    return not isinstance(call, dict) or not isinstance(call.get("function"), dict)


class TurnRecovery:
    def __init__(self, app: "App", agent: "Agent"):
        self.app = app
        self.cfg = agent.cfg
        self.db = agent.db
        self.bus = agent.bus
        self.agent = agent
        self._restart: dict[str, str] = {}  # recover_turns 看到的被打断会话 → auto（接着做）/ ask（已问他）/ quiet（不用补）；resume_after_restart 按它起
        self._restart_bg: dict[str, dict] = {}  # 被打断的后台回合（交回 / 待办续跑）的账：resume_after_restart 重来
        self._handoff_tries: dict[str, int] = {}

    def in_flight(self, mid: str) -> bool:
        """这条消息属于还在跑的回合（输入、已落库的各步、正在流式的那段）：messages.delete 回 streaming。"""
        for sid, (inp, st) in list(self.agent.turns.inputs().items()):
            if not self.agent.busy(sid):
                continue
            cur = st.get("_cur") or {}
            if mid == inp or mid in st["all_ids"] or mid == cur.get("mid") or any(m == mid for m, _ in cur.get("parts") or []):
                return True
        return False

    def recover_turns(self, reason: str = "restart") -> list[str]:
        """启动恢复 / 主备接管（reason=failover）：上个进程在回合中途被杀，或正常关停时（shutdown.stopping）回合被打断没收尾，
        表里这个会话最后一条 delta.message_start 之后没有 delta.turn_done，端上会一直等。补发 delta.turn_done{status:interrupted}
        （不是 cancelled：不是他按的停止，端上不写「已停止」）；正在跑的、已不存在的会话不补。补发后最后一条就是 turn_done，再调不会重复。
        历史尾巴停在半路（tail.classify）的记 kv resume:<sid>，下一轮给模型一次续跑说明。聊天回合按 R3-17 / DEC-07 定去向（_resume_plan）：
        2 小时内、没有结果不明的对外动作 → 记下，网关起来后自动接着做（resume_after_restart）；否则补一条说明问他「接着做 / 不用了」。
        混合执行的本机 Core 自己接回的会话（hybrid._recover_interrupted）不走这里，只走那一条。返回补发了的会话。
        另外：被打断的后台回合（交回结果 / 待办续跑，静音、不发 message_start）按 kv bg_turn:<sid> 的账收拾，交回的结果退回未交回。"""
        q = f"SELECT {jsonx.sql_meta('payload', '$.session_id')} AS sid, MAX(seq) AS seq FROM events WHERE type=? GROUP BY sid"  # 半截 payload 的行 sid 为 NULL，下面按「不是这个会话」跳过
        done = {r["sid"]: r["seq"] for r in self.db.all(q, (DELTA_TURN_DONE,))}
        out = []
        for r in self.db.all(q, (DELTA_MESSAGE_START,)):
            sid = r["sid"]
            if not sid or r["seq"] <= (done.get(sid) or 0) or self.agent.busy(sid) or not self.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,)):
                continue
            ev = self.db.one("SELECT payload, ts FROM events WHERE seq=?", (r["seq"],))
            last = jsonx.loads_obj(ev["payload"], {})
            origin = last.get("origin") or "chat"
            self.bus.emit(DELTA_TURN_DONE, {"session_id": sid, "status": "interrupted", "error": None, "origin": origin})
            out.append(sid)
            if self._concluded(sid, float(ev.get("ts") or 0.0)):
                self.db.kv_del(f"resume:{sid}")  # 上一轮被停过 / 已收尾：不写续跑说明，下一轮不许带着「接着做」重来
                continue
            if last.get("role") == "user" and (q_row := self.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (last.get("message_id"),))) \
                    and q_row["status"] == "succeeded" and not last.get("steer"):
                continue  # 他说的这句排队行已是 delivered（已有人接走）：不是没回完的一轮（N-C7-02）。并进这一轮的话（steer）不在此列：那一轮没做完，下面照尾巴判
            rows = self.app.session_store.history(sid, limit=50)
            shape = tailshape.classify(rows)
            if not tailshape.interrupted(shape):
                continue
            self.db.kv_set(f"resume:{sid}", shape)
            if not self._recoverable(origin) or self._hybrid_owns(sid) or self.app.session_store.archived(sid):
                continue
            acted, has_user = self._scan_since_user(sid)
            plan = self._resume_plan(rows, shape, acted=acted)
            self._restart[sid] = "auto" if plan == "auto" else "ask"
            try:
                self._interrupted_notice(sid, rows, reason, plan, has_user=has_user)
            except Exception:  # 说明写不出不影响启动
                log.exception("interrupted notice %s", sid)
        self.recover_bg_turns()
        if out:
            log.warning("recovered %d unfinished turn(s) after %s: %s", len(out), reason, out)
        return out

    def last_turn(self, sid: str, before: float | None = None) -> dict | None:
        """这个会话最近一轮在账本里长什么样（turns 表）：{turn_id, status, stop_how, created_at, settled_at}；查不到返回 None。
        before：只看开始得比它早的最近一行（这次「没了下文」的那一轮的起点），免得拿上一轮留下的行去判这一轮。
        重启恢复只读这一张表——事件表只说明「端上还挂着」，回合有没有结论以账本为准。"""
        q = "SELECT turn_id, status, stop_how, created_at, settled_at FROM turns WHERE session_id=?"
        if before is None:
            return self.db.one(q + " ORDER BY created_at DESC, rowid DESC LIMIT 1", (sid,))
        return self.db.one(q + " AND created_at<=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (sid, before))

    @staticmethod
    def _recoverable(origin: str) -> bool:
        """这种来源的回合重启后要不要接着做：声明在 turn_prompt.ORIGIN_SPECS 的 recoverable（唯一一处），这里不再列来源名字。
        投递 / 交回 / 清单续跑 / 定时 / 子任务 / 工作流各有各的账本，自己接回；灵感库这类系统自跑的不接着做。"""
        spec = ORIGIN_SPECS.get(origin)
        return bool(spec and spec.recoverable)

    def _concluded(self, sid: str, at: float) -> bool:
        """这一轮（最后一条 message_start 落在 at 的那一轮）已经有结论，重启后不许自动接着做（C1-11）。
        认哪一行账：开始得比 at 早的最近一行——上一轮留下的行有它自己的收尾时刻，下面的时间条件把它排除掉。
        ① 他按过停止 —— stop_how 在按下的那一刻就落库，进程随后被杀也留得住；被否掉的活不能自己又跑一遍。
           还没走完收尾的行（settled_at 为空）光看 stop_how 不够：库里任意一条历史「按了停止但没走完收尾」的行都会把此后
           每一轮判成已结论（零续跑），所以还要证明它确实是这一轮留下的行（_row_is_this_turn）。
        ② 这一轮其实跑到了自己的结论、收尾也确实走完了（is_resolved 且 settled_at 在 at 之后）—— turn_done 只是丢了，重做一遍就是重复动作。
        被中断的（关停 / 主备切换：stop_how 为空、状态 cancelled / interrupted，或收尾根本没走）不算结论，照 R3-17 接着做。"""
        row = self.last_turn(sid, before=at + 1.0)
        if row is None:
            return False
        settled = row.get("settled_at")
        stopped = bool(row.get("stop_how"))
        if settled is None:
            return stopped and is_active(row.get("status")) and self._row_is_this_turn(sid, row, at)
        return (stopped or is_resolved(row.get("status"))) and settled >= at

    def _row_is_this_turn(self, sid: str, row: dict, at: float) -> bool:
        """这张「按了停止、收尾没走完」的账本行是不是最后一条 message_start 落在 at 的那一轮留下的：
        先看它还在不在活态——finish 一次写终态与 settled_at，只有终态没有 settled_at 的行是半截遗留，不是这一轮；
        再比较这一轮的话：这一轮的最后一条用户消息（并进这一轮 steer 的那句除外）若比这一行还新，这一行就是上一轮的。
        找不到他的话（隐藏回合 / 输入已删）不能证明它属于这一轮，按「没有结论」处理——接着做与否交给后面的尾巴判断。"""
        if not is_active(row.get("status")):
            return False
        said = self.db.one("SELECT created_at FROM messages WHERE session_id=? AND role='user' AND created_at<=?"
                           f" AND (meta IS NULL OR {jsonx.sql_meta('meta', '$.steer')} IS NULL)"
                           " ORDER BY created_at DESC, rowid DESC LIMIT 1", (sid, at))
        return said is not None and float(row.get("created_at") or 0.0) + 1e-6 >= float(said["created_at"] or 0.0)

    def _hybrid_owns(self, sid: str) -> bool:
        """混合执行的本机 Core：这个会话的那一轮由 hybrid._recover_interrupted 自己接回（G-C7-10：只走一条恢复路）。"""
        hybrid = getattr(self.app, "hybrid", None)
        if hybrid is None or not (hybrid.enabled and hybrid.local and self.cfg.core_role == "hybrid"):
            return False
        return bool(self.db.one("SELECT 1 AS x FROM hybrid_turns WHERE session_id=? AND state='running'", (sid,)))

    def _resume_plan(self, rows: list[dict], shape: str, *, acted: bool | None = None) -> str:
        """被重启打断的聊天回合怎么接（R3-17、DEC-07）：auto = 自动接着做；late = 打断超过 2 小时或本轮做过写入 / 发送类动作，问一句；
        unsure = 停在一个对外动作上、没拿到结果（发送、付款、提交这类），问一句。只读的、交出去有自己账本的（手机任务、子任务）不算。"""
        pol = design.policy("reply")
        if not pol.get("recover.auto", True):
            return "late"
        t_last = max((float(r.get("created_at") or 0) for r in rows), default=0.0)
        if t_last and now() - t_last > float(pol.get("recover.auto_within_s", RESUME_WITHIN_S)):
            return "late"
        if shape == tailshape.ASSISTANT_TOOL_USE:
            answered = {r.get("tool_call_id") for r in rows if r.get("role") == "tool"}
            last = next((r for r in reversed(rows) if r.get("role") == "assistant" and r.get("tool_calls")), None)
            raw = (last or {}).get("tool_calls")
            calls = jsonx.loads_obj(raw, []) if isinstance(raw, str) else raw
            if not isinstance(calls, list):
                calls = [calls] if calls else []
            for c in calls:
                if _malformed_call(c):
                    return "unsure"
                if c.get("id") not in answered and self._outward(c):
                    return "unsure"
        if acted is None:
            acted = self._acted_since_user(rows)
        if acted:  # D-PRO-21：只有只读的回合自动接着做；做过写入 / 发送类动作的，续跑前先问
            return "late"
        return "auto"

    def _real_user(self, row: dict) -> bool:
        """往回找本轮起点时的「真实用户消息」：跳过轮内隐藏行、压缩摘要、并进这一轮的同轮 steer，以及仍排着队（queued）的下一轮输入。"""
        if row.get("role") != "user":
            return False
        meta = meta_of(row)
        if meta.get("hidden") or meta.get("compaction") or tailshape.turn_steered(meta):
            return False
        mid = row.get("message_id")
        return not (mid and self.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE message_id=? AND status='queued'", (mid,)))

    def _scan_since_user(self, sid: str) -> tuple[bool, bool]:
        """重启续跑判断：这一轮（最近真实用户边界之后）有没有做过写入 / 发送类动作或 tool_calls 解析异常，以及有没有找到真实用户边界。
        按 (created_at, rowid) 逆序分批只读本会话 user / 带 tool_calls 的 assistant 的必需列（不读正文），从 chat_clear.cut 之后查；
        保留同轮已压缩的原动作；跳过 hidden / compaction / 同轮 steer / 排队的下一轮输入，直到最近真实用户边界。"""
        from ..chat.chat_clear import cut

        at = cut(self.db, sid)
        acted = False
        before: tuple[float, int] | None = None
        while True:
            sql = ("SELECT rowid AS rid, message_id, created_at, role, meta, tool_calls FROM messages WHERE session_id=?"
                   " AND (role='user' OR (role='assistant' AND tool_calls IS NOT NULL))")
            args: list = [sid]
            if at:
                sql += " AND created_at>?"
                args.append(at)
            if before is not None:
                sql += " AND (created_at, rowid) < (?, ?)"
                args.extend(before)
            sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
            args.append(RESTART_SCAN_BATCH)
            rows = self.db.all(sql, tuple(args))
            if not rows:
                break
            for r in rows:
                if r.get("role") == "user":
                    if self._real_user(r):
                        return acted, True
                    continue
                if acted:
                    continue
                raw = r.get("tool_calls")
                try:
                    calls = json.loads(raw) if isinstance(raw, str) else raw
                except (ValueError, TypeError):
                    acted = True
                    continue
                if not isinstance(calls, list) or any(_malformed_call(c) for c in calls):
                    acted = True
                    continue
                if any(self._outward(c) for c in calls):
                    acted = True
            if len(rows) < RESTART_SCAN_BATCH:
                break
            last = rows[-1]
            before = (last["created_at"], last["rid"])
        return acted, False

    def _acted_since_user(self, rows: list[dict]) -> bool:
        """只给出消息行时，检查最近真实用户输入后的写入 / 发送类动作。"""
        users = [i for i, r in enumerate(rows) if self._real_user(r)]
        for r in rows[(users[-1] + 1) if users else 0:]:
            if r.get("role") != "assistant" or not r.get("tool_calls"):
                continue
            try:
                calls = json.loads(r["tool_calls"]) if isinstance(r["tool_calls"], str) else r["tool_calls"]
            except ValueError:
                return True
            if not isinstance(calls, list) or any(_malformed_call(c) for c in calls):
                return True
            if any(self._outward(c) for c in calls):
                return True
        return False

    def _outward(self, call: dict) -> bool:
        """这次工具调用是不是对外动作（不是只读的，也不是交出去有自己账本的手机任务 / 子任务）；畸形调用按对外未决处理。"""
        if _malformed_call(call):
            return True
        fn = call["function"]
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except ValueError:
            args = {}
        name = self.app.tools.display(fn.get("name") or "", args if isinstance(args, dict) else {})
        return not self.app.tools.trait(name, "read_only", args if isinstance(args, dict) else {}) and name.split(".")[0] not in DELEGATED

    def acted(self, sid: str) -> bool:
        """这个会话里做过对外动作没有（工作流步骤、后台回合重启后能不能自动重做，T-083）。"""
        for r in self.db.all("SELECT tool_calls FROM messages WHERE session_id=? AND role='assistant' AND tool_calls IS NOT NULL", (sid,)):
            try:
                calls = json.loads(r["tool_calls"] or "[]")
            except ValueError:
                return True
            if not isinstance(calls, list) or any(_malformed_call(c) for c in calls):
                return True
            if any(self._outward(c) for c in calls):
                return True
        return False

    def _interrupted_notice(self, sid: str, rows: list[dict], reason: str, plan: str, *, has_user: bool) -> str | None:
        """bugs-0.3.9.2 N4：他开口的那一轮被重启 / 主备切换打断，聊天停在半句「先看看有没有在线的 Mac：」，什么提示都没有。
        在那个会话里补一条说明，说法统一（shutdown.RESTARTED）：plan=auto 说「接着做」，随后 resume_after_restart 自动续；
        late / unsure 问他要不要接着做（一键选项「接着做 / 不用了」），他点「接着做」时下一轮带着 resume 续跑说明。policies/reply.toml recover.notice。
        has_user 由重启决策扫描提供，即使用户输入已在最后 50 行之外也补一次说明。"""
        if not has_user or not design.policy("reply").get("recover.notice", True) or self.app.session_store.session(sid)["kind"] not in ("main", "side"):
            return None
        after_user = next((i + 1 for i in reversed(range(len(rows))) if self._real_user(rows[i])), 0)
        said = [r.get("content") or "" for r in rows[after_user:] if r.get("role") == "assistant" and (r.get("content") or "").strip()]
        tail = re.sub(r"\s+", " ", said[-1]).strip()[-40:] if said else ""
        zh = i18n.effective(self.app) == "zh"
        why = ({"failover": "服务刚切换到备用机"}.get(reason, shutdown.RESTARTED["zh"]) if zh else
               {"failover": "The service just failed over"}.get(reason, shutdown.RESTARTED["en"]))
        if zh:
            text = f"{why}，这条回复被打断了，没做完" + (f"（停在「…{tail}」）" if tail else "")
            text += {"auto": "。我接着做。", "unsure": "。中途有一步对外的操作没拿到结果，不确定做没做成。要我接着做吗？"}.get(plan, "。要我接着做吗？")
            opts = ["接着做", "不用了"]
        else:
            text = f"{why}, so this reply was cut off before it finished" + (f' (it stopped at "…{tail}")' if tail else "")
            text += {"auto": ". Picking it up now.", "unsure": ". One outside action didn't report back, so I'm not sure it went through. Want me to pick it up?"}.get(
                plan, ". Want me to pick it up?")
            opts = ["Pick it up", "No need"]
        meta = {"interrupted_notice": True, "source": "system"}
        if plan == "auto":
            return self.app.session_store.post_agent_message(sid, text, meta={**meta, "auto_resume": True})
        from ..chat.presentations import token

        card = self.app.presentations.create("option", {"prompt": "", "options": [{"text": o} for o in opts]}, sid)  # 系统发的固定按钮：点了 = 他说了这句话，和别的选项一样进会话
        return self.app.session_store.post_agent_message(sid, f"{text}\n\n{token(card['presentation_id'])}", meta=meta)

    def recover_bg_turns(self) -> None:
        """上个进程在交回结果 / 待办续跑的后台回合里被杀：交回的结果退回未交回，半截的隐藏输入和输出移出上下文（不发给端，端上本来就没看到）；
        记进 _restart_bg，网关起来后重来（resume_after_restart）。正常关停时这几步在回合收尾里已经做了，这里只剩被硬杀的。"""
        for row in self.db.all("SELECT key, value FROM kv WHERE key LIKE 'bg_turn:%'"):
            sid = row["key"].split(":", 1)[1]
            self.db.kv_del("bg_turn:" + sid)
            try:
                led = json.loads(row["value"] or "{}")
            except ValueError:
                continue
            if not isinstance(led, dict):
                continue  # 存的不是对象（被截断成半截 / 别的东西）：当没有这笔账
            if self.agent.busy(sid) or not self.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,)):
                continue
            if self._concluded(sid, float(led.get("t") or 0.0)):  # 他停掉的 / 已经收了尾：结果退回未交回，不自己再跑一遍
                handoff.undo(self.app, led)
                continue
            handoff.undo(self.app, led)
            self.app.session_store.messages_compact_since(sid, float(led.get("t") or now()))
            self._restart_bg[sid] = led

    def resume_after_restart(self) -> dict:
        """pam serve 起来后调一次（要在事件循环里）：按 recover_turns 记下的接着做（R3-17、DEC-07、N-D30-02）。
        - 排着没回的话：跑到一半的（running）属于被打断的那一轮就算并进去了（delivered），否则改回排队（pending）；有排队的会话起一次取队。
        - 2 小时内的聊天回合：起一轮接着做（隐藏输入 + resume 续跑说明）；起之前调用 recover_for_resume：
          只把明确并进被打断那一轮的补充（steer_turn == 被打断回合号）随续跑轮消费，普通排队消息原样留着、续跑轮结束后再按顺序取。
          ask 会话的排队行一行不碰、不自动取队。
        - 被打断的交回回合重来；待办续跑清掉「提醒过」的签名再续一次。
        混合执行的本机 Core 排队和续跑都由 hybrid 自己接（hybrid.start、_recover_interrupted），这里不碰。返回 {resumed, queued, background}。"""
        out: dict = {"resumed": [], "queued": [], "background": []}
        hybrid = getattr(self.app, "hybrid", None)
        if hybrid is not None and hybrid.enabled and hybrid.local and self.cfg.core_role == "hybrid":
            return out
        self.agent.queue.settle_running(set(self._restart))
        ask = {sid for sid, plan in self._restart.items() if plan != "auto"}
        for sid, plan in list(self._restart.items()):
            if plan != "auto":
                continue
            if not self.agent.busy(sid):
                turn = self.last_turn(sid)
                self.agent.queue.recover_for_resume(sid, turn.get("turn_id") if turn else None)
            bg.spawn(self.run_restart_resume(sid), name="agent.run_restart_resume")
            out["resumed"].append(sid)
        self._restart.clear()
        for r in self.db.all("SELECT DISTINCT session_id AS sid FROM hybrid_inputs WHERE status='queued'"):
            if r["sid"] in ask:
                continue  # 已问他要不要接着做：下一句仍排着不丢，不自动取队绕过确认
            if r["sid"] not in out["resumed"] and self.agent.queue.open(r["sid"]) is not None:
                out["queued"].append(r["sid"])
        for sid, led in list(self._restart_bg.items()):
            if led.get("origin") == "todo":
                self.db.kv_del(f"todo_nudged:{sid}")
                bg.spawn(self.run_todo_continue(sid), name="agent.run_todo_continue")
            else:
                self.handoff_ready(sid)
            out["background"].append(sid)
        self._restart_bg.clear()
        if any(out.values()):
            log.warning("重启后接着做：%s", out)
        return out

    async def run_restart_resume(self, sid: str) -> dict | None:
        """被重启打断的那一轮，自动接着做（亮工作状态，同他开口的回合）：隐藏输入只说「接着做」，续跑说明由 kv resume:<sid> 给（build_system）。
        档位照被打断的那一轮（resume_tier）：来源仍记 chat（审批、在不在场照旧），模型门不因「接着做」这句隐藏输入把系统的活抬成当面。"""
        if self.app.session_store.archived(sid):
            return None
        turn = await self.agent.queue.submit(prompts.load("blocks/runtime/restart_resume").strip(), session_id=sid, origin="chat", hidden_input=True,
                                   input_meta={"restart_resume": True}, tier=self.resume_tier(sid), llm_kind="chat.main", front=True)
        if turn["status"] == "done" and turn["text"].strip() and turn["message_ids"]:
            self.app.session_store.emit_bot_message(sid, turn["message_ids"][-1], self.app.persona.identity()["name"], turn["text"], source="reply", origin="chat")
        return turn

    def resume_tier(self, sid: str) -> int:
        """替被打断 / 交接过来的那一轮接着做时排哪档（用户 11-13：用户发起的永远 1、2 档，系统发起的永远不超过 3 档）。
        从新到旧看这个会话的输入消息（role=user、meta 带 origin，_loop 入库时写）：
          - 记了 tier 的（_loop 记的这一轮实际档位）→ 照它；接续回合自己也记，接连被打断也一直沿用；
          - 没记 tier、他自己说的话（不隐藏）→ 按它的来源（chat… 当面）；
          - 没记 tier 的隐藏输入（工作流交回通知这类插进来的）只当备选，接着往前找；都没有 → 备选的来源，再没有按交办。
        子任务来源按交办（子任务那一轮跟着发起它的，旧数据没记档位时不往下降）。"""
        fallback: str | None = None
        for r in self.db.all("SELECT meta FROM messages WHERE session_id=? AND role='user' ORDER BY created_at DESC, rowid DESC LIMIT 50", (sid,)):
            m = meta_of(r)
            if isinstance(m.get("tier"), int):
                return m["tier"]
            if m.get("compaction"):
                continue
            if m.get("hidden"):
                fallback = fallback or m.get("origin")
                continue
            return self._origin_tier(m.get("origin") or "chat")
        return self._origin_tier(fallback) if fallback else model_gate.DELEGATED

    @staticmethod
    def _origin_tier(origin: str) -> int:
        return model_gate.DELEGATED if origin in origins.INHERIT else origins.tier(origin)

    # ---------- 父轮结束后才交回的结果（A:chat-status S12-3） ----------
    def handoff_ready(self, sid: str) -> None:
        """子 agent / 后台命令跑完、父会话这时没在跑：可见会话起一轮隐藏 handoff 回合，由主 agent 决定要不要告诉用户；
        其他会话（子 agent 的父会话是子 agent）照旧把结果作为隐藏消息放进去，等下一轮。"""
        if shutdown.stopping() or self.agent.queue.draining():
            return  # 关停 / 排空中不再起交回回合（结果留着未交回，下次启动照常交回）
        try:
            s = self.app.session_store.session(sid)
        except KeyError:
            return
        from ..chat.session_store import VISIBLE_KINDS

        kind = s["kind"]
        if kind in VISIBLE_KINDS:
            if self.agent.busy(sid) or self.agent.queue.waiting_ids(sid):
                return  # 父会话正忙或已有排队回合：由在途回合的 _deliver_handoffs / 下一轮开头读最新状态，不把瞬时状态冻结进队列
            bg.spawn(self.run_handoff(sid), name="agent.handoff")
            return
        # 定时任务的一次运行 / 目标 loop 的一圈派的手机任务（T-034）：交给 tasks / loops 接着这次运行做，不塞成隐藏消息干等下一轮
        owned = handoff.owned(self.app, sid, s)  # 有别人自己接的来源（手机任务的 tasks / loops）不塞成隐藏消息
        for e in handoff.pending(self.app, sid, skip=owned):
            self.app.session_store.add_message(sid, "user", self._aged(e.text, e.finished_at), meta={"hidden": True, "handoff": e.id})
            e.source.mark(e.id)

    def _aged(self, text: str, ts: float | None) -> str:
        """交回的结果已经放了一阵（重启、出错重试、等他下次开口才读到）：标明是什么时候的，模型照「那时候」说，不当成刚出的（G-D21-05）。"""
        if not ts or now() - float(ts) < HANDOFF_STALE_S:
            return text
        when = datetime.fromtimestamp(float(ts), proactive_settings.tz(self.app)).strftime("%m-%d %H:%M")
        mins = int((now() - float(ts)) // 60)
        ago = f"{mins // 60} 小时 {mins % 60} 分钟" if mins >= 60 else f"{mins} 分钟"
        return f"（这条结果是 {when} 出来的，到现在过了 {ago}；告诉他时说明是那时候的情况，要紧的先核对现在怎样。）\n{text}"

    async def run_handoff(self, sid: str) -> dict | None:
        """隐藏回合（origin=handoff，块集同投递回合，可 pam.nothing_to_do）：不亮工作状态，真发消息时整条出现并发 bot_message{source:reply}。
        用户开口打断（preempt_delivery）或出错：结果改回未交回，用户这一轮或下一轮照常收到。"""
        if shutdown.stopping() or self.agent.queue.draining() or self.agent.busy(sid):
            return None  # 关停 / 排空 / 会话正忙时不再冻结新交回回合
        if self.app.session_store.archived(sid):
            return None  # 归档的对话不起回合，结果留着没交回
        entries = handoff.pending(self.app, sid)
        if not entries:
            return None
        parts = [self._aged(e.text, e.finished_at) for e in entries]
        ids = [e.id for e in entries]
        # 交回的账（G-C7-04 / N-D21-06）：结果先标已交回（这一轮的下一步不再重复读进来），这一轮真说出去了（或判定不用说）才算数；
        # 出错、被他开口打断、被关停打断都退回未交回；进程被硬杀时账还在，下次启动 recover_bg_turns 退回并重来。账的格式 handed = {来源名: [id…]}
        led = {"origin": "handoff", "t": now(), "handed": handoff.ledger(entries)}
        self.db.kv_set(f"bg_turn:{sid}", json.dumps(led))
        handoff.mark_all(entries)  # 没人等着收的结果（排队后才开始的手机任务、要你选 / 要你批 / 做完了、Core 重启时中断的…）
        text = "\n\n".join(parts) + "\n\n" + prompts.load("blocks/runtime/background_handoff").strip()
        # 同一会话还有别的在途（T3：两趟浏览器任务，先回来的一趟交回时模型说「票和住宿都没查到」，40 秒后另一趟回来又改口）：
        # 交回的只是一部分，把还在跑的如实列给模型，没回来的不许说成没查到
        going = [f"- {x}" for x in self.app.subagents.in_flight_lines(sid)]
        going += [f"- 后台命令：{self.app.redactor.redact(i['command'][:80], i18n.effective(self.app))}" for i in self.app.procs.list(sid) if i["status"] == "running"]
        if going:
            text += "\n\n" + prompts.render("blocks/runtime/handoff_in_flight", items="\n".join(going)).strip()
        try:
            turn = await self.agent.queue.submit(text, session_id=sid, origin="handoff", layout="proactive_delivery", hidden_input=True,
                                       input_meta={"handoff": ",".join(ids), "auto": "handoff"}, role="chat", llm_kind="chat.handoff", buffered=True,
                                       tier=self.handoff_tier(entries))  # 谁派的跟谁：用户 / 交办派的交办，系统派的第 3 档
        except asyncio.CancelledError:
            handoff.undo(self.app, led)
            if not shutdown.stopping():  # 关停打断的留着账：下次启动重来这一轮交回
                self.db.kv_del(f"bg_turn:{sid}")
            raise
        except Exception:
            # run_turn 自己抛了错（不是返回 error 状态）：结果已标成已交回，不退回的话这批结果永远不会再交给用户；账也要收掉，不然下次启动白重来一轮
            handoff.undo(self.app, led)
            self.db.kv_del(f"bg_turn:{sid}")
            self._retry_handoff(sid)
            raise
        if turn["status"] != "interrupted":
            self.db.kv_del(f"bg_turn:{sid}")
        if turn["status"] in ("cancelled", "error", "interrupted"):
            handoff.undo(self.app, led)
            if turn["status"] == "error":
                self._retry_handoff(sid)
        else:
            self._handoff_tries.pop(sid, None)
            if turn["status"] == "done" and turn["text"].strip() and turn["message_ids"]:
                # 交回的事里有他说过「做完告诉我」的：这条回复按「你要的提醒」推
                tell = self.agent._tell_kw(self.agent._handed_refs(entries) + list(turn.get("handed") or []), turn["text"])
                self.app.session_store.emit_bot_message(sid, turn["message_ids"][-1], self.app.persona.identity()["name"], turn["text"], source="reply", **tell)
        return turn

    def handoff_tier(self, entries: list) -> int:
        """交回回合的档（用户 11-13 拍板「谁派的跟谁」，origins.handoff_tier）：每件结果派出时的档（各来源自己的 tier）；没记的按交办。"""
        return origins.handoff_tier([e.tier for e in entries])

    def sub_tier(self, row: dict) -> int | None:
        sid = row.get("session_id")
        if not sid:
            return None
        r = self.db.one(f"SELECT {jsonx.sql_meta('meta', '$.tier')} AS t FROM messages WHERE session_id=? AND role='user' "
                        f"AND {jsonx.sql_meta('meta', '$.tier')} IS NOT NULL ORDER BY created_at DESC, rowid DESC LIMIT 1", (sid,))
        return int(r["t"]) if r and r["t"] is not None else None

    def _retry_handoff(self, sid: str) -> None:
        """交回回合出错（模型连不上、超时…）：隔一会儿再试，不等他下次开口（G-D21-05）；HANDOFF_RETRY_S 用完还不行就留着，他开口时那一轮照常读到。"""
        n = self._handoff_tries.get(sid, 0)
        if n >= len(HANDOFF_RETRY_S) or shutdown.stopping():
            self._handoff_tries.pop(sid, None)
            return
        self._handoff_tries[sid] = n + 1

        async def later() -> None:
            await asyncio.sleep(HANDOFF_RETRY_S[n])
            if not self.agent.busy(sid):
                self.handoff_ready(sid)

        bg.spawn(later(), name="agent.later")

    # ---------- todo 续跑（B:goals-tasks-prompts P2-4，policies/goals.toml todo.continue_*） ----------
    def open_todo(self, sid: str) -> list[dict]:
        r = self.db.one("SELECT items FROM todos WHERE session_id=?", (sid,))
        return [i for i in jsonx.loads_obj(r["items"] if r else "[]", []) if i.get("status") in ("pending", "in_progress")]  # items 读坏 = 没有未完成项

    def todo_sig(self, items: list[dict]) -> str:
        return json.dumps([[i.get("text"), i.get("status")] for i in items], ensure_ascii=False)

    def auto_depth(self, sid: str) -> int:
        """这个会话最后一条用户自己说的话之后，系统自己起了几轮（清单续跑、交回）：从数据里数，不靠一轮轮传参数（04 根因 C，SH-F3）。
        中间夹一轮交回也接着数，不会重新从 0 算。只数开轮时带 auto 标记的输入（回合中途塞进来的交回结果、停止说明、压缩摘要不算轮）。只看最近 50 条输入，量不大。"""
        n = 0
        for r in self.db.all("SELECT meta FROM messages WHERE session_id=? AND role='user' ORDER BY created_at DESC, rowid DESC LIMIT 50", (sid,)):
            meta = meta_of(r)
            if not meta.get("hidden"):
                break
            if meta.get("auto"):
                n += 1
        return n

    def maybe_continue_todo(self, sid: str, asked: bool = False) -> None:
        """回合正常结束、清单里还有 pending / in_progress 项：起一轮隐藏续跑（buffered，不亮状态，写出正文才整条出现）。
        同一份没变的未完成项只提醒一次，变了才再提醒；用户没开口时最多连着 continue_max_chain 轮。
        「是不是在等他回答」不再看回复是不是问号结尾，由模型自己表态（UNIFY-SPEC §1）：这一轮放了选项卡（asked）就是在等他答，不续跑，也不记签名
        （他答了之后清单还没做完照常提醒）；没放卡的开放提问，模型按提示词把等他答复的项标 blocked，续跑的那一轮读到 blocked 就静默收口，不白说话。"""
        pol = design.policy("goals")
        if not pol.get("todo.continue_unfinished", True) or self.auto_depth(sid) >= int(pol.get("todo.continue_max_chain", 3)):
            return
        items = self.open_todo(sid)
        if not items:
            self.db.kv_del(f"todo_nudged:{sid}")  # 清单做完或都卡住了：下一份未完成清单照常提醒
            return
        if asked or self.db.kv_get(f"todo_nudged:{sid}") == self.todo_sig(items):
            return
        bg.spawn(self.run_todo_continue(sid), name="agent.todo_continue")

    async def run_todo_continue(self, sid: str) -> dict | None:
        """隐藏续跑回合：模型接着做并交付；等别人、缺东西的项标 blocked——之前没跟用户说过缺什么就说一句，说过了就不写正文
        （不写正文按不发处理，整轮移出上下文）。用户开口会抢占。会话正忙时入队等待，轮到后再开轮。"""
        if self.app.session_store.archived(sid):
            return None
        items = self.open_todo(sid)  # 排队期间清单可能变了：按现在的算
        if not items:
            return None
        self.db.kv_set(f"todo_nudged:{sid}", self.todo_sig(items))  # 真起跑才记：同一份清单只提醒一次
        mark = {"pending": "○", "in_progress": "◐"}
        text = prompts.render("blocks/runtime/todo_continue", open_items="\n".join(f"{mark.get(i['status'], '-')} {i['text']}" for i in items)).strip()
        self.db.kv_set(f"bg_turn:{sid}", json.dumps({"origin": "todo", "t": now()}))  # 被重启打断：下次启动清掉签名再续一次（G-D10-11）
        try:
            turn = await self.agent.queue.submit(text, session_id=sid, origin="todo", hidden_input=True, input_meta={"auto": "todo"}, role="chat", llm_kind="chat.todo", buffered=True)
        except asyncio.CancelledError:
            if shutdown.stopping():
                self.db.kv_del(f"todo_nudged:{sid}")
            else:
                self.db.kv_del(f"bg_turn:{sid}")
            raise
        except Exception:  # run_turn 自己抛了错：账和「已提醒」记号都收掉，别让下次启动白重来、也别让这份清单从此不再续
            self.db.kv_del(f"bg_turn:{sid}")
            self.db.kv_del(f"todo_nudged:{sid}")
            raise
        if turn["status"] == "interrupted":
            self.db.kv_del(f"todo_nudged:{sid}")
            return turn
        self.db.kv_del(f"bg_turn:{sid}")
        if turn["status"] == "done" and turn["text"].strip() and turn["message_ids"]:
            self.app.session_store.emit_bot_message(sid, turn["message_ids"][-1], self.app.persona.identity()["name"], turn["text"], source="reply")
        return turn


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("turn.recover_turns", "U13-agent-turn", "recover", "agent.recovery.recover_turns", recover_only=True)]
