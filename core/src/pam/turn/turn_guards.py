# 回复守卫（X24 从 agent.py 拆出）：模型回复写好之后、发给用户之前的那一组检查（不许空回合、看屏核实、事实核对 chat.vet）。
# M45：不再用正则 / 词表扫用户的话或模型的回复；手机在线与否、引的原文对不对都进 chat.vet 的事实表，由模型核对。
# 这里留下的 regexes 只匹配 shell 命令（local.verify_command_patterns，命令格式，不是自然语言）。
from __future__ import annotations

import asyncio

import json
import logging
import re
from typing import TYPE_CHECKING

from ..base import design
from . import honest
from ..mem import memory_ops, memory_source
from . import grounding, outcome, reply, vet
from ..store.events import MESSAGE_DELETED
from ..base.tool_api import ToolContext

if TYPE_CHECKING:
    from .agent import Agent
    from ..app import App

log = logging.getLogger("pam.turn_guards")


class ReplyGuards:
    def __init__(self, app: "App", agent: "Agent"):
        self.app = app
        self.db = agent.db
        self.bus = agent.bus
        self.agent = agent

    @staticmethod
    def regexes(key: str) -> list[re.Pattern]:
        out = []
        for x in design.policy("tools").get(key, []) or []:
            try:
                out.append(re.compile(str(x), re.I))
            except re.error as e:
                log.warning("%s 有坏正则：%r", key, e)
        return out

    def no_silent_turn(self, sid: str, state: dict, ctx: ToolContext) -> None:
        """主聊天 / 旁聊回合正常结束，却一个字没写、没挂卡、这一轮也没点成任何表情（补过一步还是空，或点的表情被频率闸门挡了）：
        代码给他那条点一个 reply.empty_fallback_emoji，不留"已读不回"（真模型验收："haha thanks, you're fun"整轮什么都没有）。代码不写兜底的话。"""
        if state.get("status") != "done" or ctx.audience not in ("chat", "side") or not ctx.turn.get("input_id"):
            return
        if (state.get("text") or "").strip() or state.get("presentations") or ctx.turn.get("reacted"):
            return  # 写了字、挂了卡、或这一轮点过表情（哪怕点在别的消息上、或"收到"被收尾撤回）都不算没回
        mid = ctx.turn["input_id"]
        if self.db.one("SELECT 1 FROM message_reactions WHERE message_id=? AND by='assistant' AND emoji IS NOT NULL", (mid,)):
            return
        e = design.policy("reply").get("empty_fallback_emoji", "🙂")
        if e:
            self.app.reactions.set(mid, "assistant", e, sid)

    def local_work(self, state: dict) -> tuple[bool, bool]:
        """(本轮在用户的 Mac 上干过活没有, 最后一次改动之后看过界面没有)（policies/tools.toml [local]）。带 device_id 的 exec.run / file.write / file.edit
        算改动，读屏命令（verify_command_patterns）除外；computer 的 verify_actions 和读屏命令算看过；computer 的点击、输入不算改动也不算看过。"""
        looks = set(design.policy("tools").get("local.verify_actions", []) or [])
        vcmd = self.regexes("local.verify_command_patterns")
        worked, changed, looked = False, -1, -1
        for i, c in enumerate(state.get("tool_calls") or []):
            a = c.get("args") if isinstance(c.get("args"), dict) else {}
            if c.get("status") != "ok":
                continue
            if c.get("name") in ("computer", "computer.use"):
                worked = True
                if a.get("action") in looks:
                    looked = i
            elif c.get("name") in ("exec.run", "file.write", "file.edit") and a.get("device_id"):
                worked = True
                if c.get("name") == "exec.run" and any(p.search(str(a.get("command") or "")) for p in vcmd):
                    looked = i
                else:
                    changed = i
        return worked, worked and looked > changed

    def _cant_look(self, sid: str, state: dict) -> bool:
        """这一轮用到的 Mac 读屏、截图两项权限都没开，而且本会话里 computer 已经回过一次 permission_missing（他已经被引导过去开）：
        再补一步「用 computer 看一眼」只会多出一条「还是看不了」（T5 连跑：每轮都多一条）。权限开了（节点上报 granted）就照常补。"""
        ids = {str((c.get("args") or {}).get("device_id")) for c in state.get("tool_calls") or []
               if isinstance(c.get("args"), dict) and (c.get("args") or {}).get("device_id")}
        if not ids:
            return False
        for nid in ids:
            row = self.db.one("SELECT permissions FROM nodes WHERE node_id=?", (nid,))
            try:
                perms = json.loads((row["permissions"] if row else "") or "{}")
            except ValueError:
                perms = {}
            keys = [k for k in perms if k.startswith(("accessibility", "screen_recording"))]
            if not keys or any(perms[k] == "granted" for k in keys):
                return False
        return bool(self.db.one("SELECT 1 AS x FROM messages WHERE session_id=? AND role='tool' AND name LIKE 'computer%' AND content LIKE '%permission_missing%' LIMIT 1", (sid,)))

    def retract(self, sid: str, segs: list[tuple[str, str]], mid: str, model: str, rq: dict) -> list[tuple[str, str]]:
        """把这一轮各段正文整条撤下（改库）：最后一段的空文随调用方的 message_done 发（rq["text"]），前面几段补发一次带空文的 message_done；
        撤下后是空的前几段从库里删掉、发 message.deleted。"""
        out = []
        for smid, stext in segs:
            if not stext:
                out.append((smid, stext))
                continue
            if smid != mid:
                self.app.session_store.message_delete([smid], no_tool_calls=True)
                self.bus.emit(MESSAGE_DELETED, {"session_id": sid, "message_id": smid})
                continue
            self.app.session_store.message_patch(smid, content="")
            rq["text"] = ""
            out.append((smid, ""))
        return out or [(mid, "")]

    def replace_reply(self, sid: str, segs: list[tuple[str, str]], mid: str, model: str, rq: dict, text: str) -> list[tuple[str, str]]:
        """回复整条换成 text（核对模型给的修正全文）：旧的各段撤下，最后一段写新文，改库。"""
        segs = self.retract(sid, segs, mid, model, rq)
        smid = segs[-1][0]
        self.app.session_store.message_patch(smid, content=text)
        if smid == mid:
            rq["text"] = text
        else:
            self.agent.message_done({"session_id": sid, "message_id": smid, "status": "complete", "summary": text[:120], "notify_body": self.agent.reply_notify_body(text), "model": model, "text": text})
        return segs[:-1] + [(smid, text)]

    # ---------- 回复口径的量表（warn-only 接入，本轮只量不拦）----------
    def reply_warnings(self, sid: str, segs: list[tuple[str, str]], ctx: ToolContext, state: dict) -> None:
        """回复落库前量一次**篇幅**（guard.reply_length）和**结论位**（guard.reply_claims），只写日志/事件：
        不改写、不重试、不阻断、不改回复一个字，也绝不因此重跑模型。
        一次跑批就能拿到「按产品口径有多少回复超篇幅、多少把旧值当成要做的事、多少量没有出处」的真实分布，
        下一轮再决定要不要真拦（这一轮不制造行为变更）。
        篇幅上限：主动投递回合按 policies/proactive.toml 的 card.message_max_sentences；其余回合没有逐条上限（None = 按档位）。
        结论位的 sources 就是这一轮真读到的材料原文（工具回包），不额外检索、不猜。任一 guard 抛错都吞掉。"""
        text = "\n\n".join(t for _, t in segs if str(t or "").strip()).strip()
        if not text:
            return
        over, findings, note = [], [], ""
        try:
            from ..guard import reply_length
            cap = 0
            if ctx.audience == "delivery":
                from ..initiative import proactive_settings
                cap = int(proactive_settings.pol().get("card.message_max_sentences", 3) or 0)
            got = reply_length.check(text, max_sentences=cap or None)
            over = list(got.get("over") or [])
        except Exception:  # 量不出来不影响发消息
            log.exception("reply_length 量不出来（不影响这一轮）")
            note = "length:error"
        try:
            from ..guard import reply_claims
            sources = "\n".join(str(c.get("content") or "") for c in (state.get("tool_calls") or ()))
            got = reply_claims.check(text, sources=sources)
            findings = list(got.get("findings") or [])
        except Exception:
            log.exception("reply_claims 量不出来（不影响这一轮）")
            note = (note + " claims:error").strip()
        log.info("reply_guard length_over=%s claims=%s sid=%s audience=%s%s",
                 over, [f.get("kind") for f in findings], sid, ctx.audience, f" ({note})" if note else "")
        if findings:
            try:
                from ..guard import reply_claims
                for line in reply_claims.explain(findings)[:4]:
                    log.info("reply_guard detail: %s", line)
            except Exception:
                log.exception("reply_claims.explain 失败（不影响这一轮）")

    # ---------- 证据落地（CORE-EVIDENCE-LAND）----------
    def land_evidence(self, sid: str, segs: list[tuple[str, str]], mid: str, rq: dict, ctx: ToolContext, state: dict) -> list[tuple[str, str]]:
        """这一轮**读到了、回复里没写**的硬事实，在最后一段末尾补一句（带来源标签）。

        只追加：不改写、不替换、不删模型写的字，也不因此重跑模型。最多一句 / [evidence].max_extra_chars 字 / max_items 条；
        问事实的回合才补（闲聊、情绪、纯建议不补）；句数按 [length] 同一把尺（主动投递回合仍按 card.message_max_sentences）。
            开关在 policies/reply.toml [evidence]，关掉后这里与接入前逐字一致。任何异常都吞掉：回复照常落库。"""
        try:
            from . import evidence

            cap = 0
            if ctx.audience == "delivery":
                from ..initiative import proactive_settings

                cap = int(proactive_settings.pol().get("card.message_max_sentences", 3) or 0)
            pol = design.policy("reply")
            trace: dict = {}
            # 出卡回执中的日期是扫描、取价等元数据。只排除这些来源，保留同轮查询和屏幕原文。
            deliveries = {"annual_report.generate", "annual_report.reangle", "annual_report.restyle", "annual_report.latest"}
            reads = [call for call in state.get("tool_calls") or ()
                     if isinstance(call, dict) and call.get("name") not in deliveries]
            out = evidence.apply_segments(segs, ctx=ctx, state={**state, "tool_calls": reads},
                                          pol=pol, max_sentences=cap or 0, trace=trace)
            if out == segs:
                return segs
            smid, text = out[-1]
            self.app.session_store.message_patch(smid, content=text)  # 文本已经在 _land_reply 落过库，这里只换最后一段
            if smid == mid:
                rq["text"] = text  # 与 replace_reply 同一条路：message_done 带全文，客户端替换已流出的文本
            # added 按「补写前文本 ↔ 补写后文本」的**真 diff** 算：旧写法假设补在末尾（`text[len(before):]`），
            # 落点在开头时切出来的是 `[[widget:…]]`（9M core.log 11 行如此），虚高得离谱。
            diff = evidence.diff_insert("\n\n".join(t for _, t in segs), "\n\n".join(t for _, t in out))
            added = diff["added"]
            log.info("evidence land sid=%s audience=%s chars=%s added=%s landed_at=%s atom_kind=%s target_hit=%s",
                     sid, ctx.audience, evidence.reply_length.chars(added), added[:80], diff["landed_at"],
                     trace.get("atom_kind") or "-", trace.get("target_hit", 0))
            return out
        except Exception:  # 补不进去不影响发消息（第 6 条边界）
            log.exception("evidence land 跳过（不影响这一轮）")
            return segs

    def _vet_on(self, sid: str, ctx: ToolContext) -> bool:
        """chat.vet 管哪些回合：用户看得到回复的聊天 / 旁聊 / 主动投递，和定时任务会话；子 agent 的报告交给父会话，不核对。"""
        from ..chat.session_store import VISIBLE_KINDS
        return ctx.audience in ("chat", "side", "delivery") or self.app.session_store.session(sid)["kind"] in VISIBLE_KINDS + ("task",)

    def _vet_facts(self, sid: str, ctx: ToolContext, state: dict) -> dict:
        """这一轮的事实表（vet.build_facts）：调过哪些有后果的工具、成败、挂了哪些卡、结果未知的设备命令、本机改动后看没看过界面。"""
        local = self.local_work(state)
        return vet.build_facts(state.get("tool_calls") or [], state.get("presentations") or [], acting=lambda n: honest.acting(self.app.tools, n),
                               unknown=outcome.pending(ctx), local=local, cant_look=bool(local[0] and not local[1] and self._cant_look(sid, state)),
                               origin=ctx.origin, hidden_input=bool(ctx.turn.get("hidden_input")), conf=vet.cfg(self.app),
                               phone_usable=bool((v := ctx.turn.get("venue")) is not None and v.phone_usable and not ctx.turn.get("phone_used")),
                               background=list(ctx.turn.get("phone_facts") or []), handed_back=str(ctx.turn.get("handed_back") or ""))

    async def vet(self, sid: str, segs: list[tuple[str, str]], mid: str, model: str, rq: dict, ctx: ToolContext, state: dict) -> list[tuple[str, str]]:
        """kind=chat.vet（UNIFY-SPEC §3，vet.py）：这一轮最终回复写好之后，把事实表和回复交给模型自己核对「说的和实际做的对不对」。
        一致 → 原样不动；不一致 → 用模型给的修正全文替换这条回复（旧的整条撤下，改库，message_done 带全文）。每轮一次；问不到模型就不改。
        代码不在回复里找词、不删句、流式也不扣句；是否值得核对只看事实表（vet.needed）。"""
        conf = vet.cfg(self.app)
        if ctx.turn.get("vetted") or not conf.get("enabled", True) or not self._vet_on(sid, ctx):
            return segs
        original = "\n\n".join(t for _, t in segs if t.strip()).strip()
        if not original or honest.hollow(original):
            return segs
        facts = self._vet_facts(sid, ctx, state)
        how = vet.plan(facts, when=str(conf.get("when", "acted")))
        if how == "skip":
            return segs
        ctx.turn["vetted"] = True
        asked = "" if ctx.turn.get("hidden_input") else str(ctx.turn.get("user_text") or "")
        if how == "scope":  # 只有常驻事实（手机在线、读到过原文）：先用一次很轻的调用问回复谈没谈到它们，谈到了才带着那几项做完整核对
            keys = await vet.scope(self.app, sid, ctx, original, facts)
            if not keys:
                return segs
            facts = vet.only(facts, keys)
        try:
            verdict = await vet.check(self.app, sid, ctx, original, facts, asked)
        except asyncio.CancelledError:
            raise
        except Exception:  # 核对自身异常等于问不到：保留已流出的原文，让回合正常收口
            log.exception("chat.vet check failed; keep original reply")
            return segs
        if verdict.consistent:
            return segs
        fixed = self.agent._enforce(sid, reply.strip_emotion_notes(reply.strip_breaks(verdict.reply)).strip())
        if not fixed:
            return segs
        ctx.turn["vet_corrected"] = True  # 记忆整理不读这一轮（mark_unknown），派生的记忆撤回
        log.info("chat.vet 改了回复：%s", "; ".join(verdict.issues)[:300])
        if state.get("_reply_staged"):
            # 最终消息还没交终态：只更新这一轮将提交的正文，由 agent 的 finish_message 一次写库并带最终通知，不先撤旧段/补空文。
            return [(mid, fixed)]
        return self.replace_reply(sid, segs, mid, model, rq, fixed)

    async def mark_unknown(self, state: dict, ctx: ToolContext) -> None:
        """这一轮有结果未知的设备命令，或被回复核对改过：本轮助手消息打 meta.outcome_unknown，记忆整理不读（M15）；
        被判编造时，这一轮派生的记忆（他自己的原话除外）连带撤回（MC1，可在记忆页恢复）。"""
        why = "vet_corrected" if ctx.turn.get("vet_corrected") else None
        if not ctx.turn.get("unknown_calls") and not why:
            return
        ids = [m for m in state.get("message_ids") or [] if m]
        if ids:
            self.app.session_store.message_meta_set(ids, {outcome.MARK: 1}, role="assistant")
        if why and ctx.turn.get("input_id"):
            try:
                await memory_ops.run(self.app, memory_source.retract_turn, self.app, ctx.turn["input_id"], why)  # 撤回要等版本库提交、重建索引：放记忆操作线程，不占事件循环
            except Exception:  # 撤回失败不挡回复
                log.exception("retract_turn")

    def _in_quiet(self) -> bool:
        """现在是不是安静时段（主动触达的 Tier 3 边界用）；读不出来按不在安静时段（宁可多一条卡，也不永远静音）。"""
        try:
            from ..initiative import quiet_hours

            return bool(quiet_hours.in_quiet(quiet_hours.now_local(self.app)))
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
            log.exception("quiet_hours")
            return False

    def check_grounding(self, sid: str, state: dict, ctx: ToolContext) -> list[dict]:
        """Tool-Trace Grounding Check（CORE-ARCH-4）：回复说做成了、这一轮却没有对应的成功工具记录时，记结构化告警。
        只告警：回复正文一个字都不动、不拦执行、不给用户加任何提示；告警按类型写进这一轮最后一条助手消息的 meta
        （键名就是告警类型，值是同一条结构化记录），复盘 / 评测按记录读同一份事实。返回这一轮的告警列表（空 = 没问题）。"""
        out = grounding.check(state, audience=str(ctx.audience or ""), quiet=bool(ctx.audience == "delivery" and self._in_quiet()),
                              hard_node=bool(ctx.turn.get("hard_node")), blocked=bool(ctx.turn.get("blocked_decision")),
                              dnd=bool(ctx.turn.get("do_not_disturb")), closed=bool(ctx.turn.get("conversation_closed")))
        if not out:
            return []
        for w in out:
            log.warning("grounding %s session=%s family=%s reason=%s claim=%s", w["kind"], sid, w.get("family") or "-",
                        w.get("reason") or "-", str(w.get("claim") or "")[:120])
        state["grounding_warnings"] = out
        mid = (state.get("message_ids") or [None])[-1]
        if mid:
            try:
                self.app.session_store.message_meta_set([mid], {w["kind"]: {k: v for k, v in w.items() if k != "kind"} for w in out},
                                                        role="assistant")
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 记不上只影响复盘侧的读取，不挡这一轮
                log.exception("grounding meta")
        return out
