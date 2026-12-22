# 步 11 · 整理管线里调模型的步骤登记成 job（docs/design/task-system.md 第 11 步、§15 Q6 推荐项 A）
# 和「选项补充」的登记（同属本文件的小件）。
#   · 管线（pipeline.Workflow）里调模型的那一步（wf.model）开始前向任务闸门要一张票（kind=pipeline_step，key=pipe:<run_id>），做完还票：
#     计入在办总数、总数满了就在这里等（档位：用户点的 manual 按交办计数不排队，压缩前冲洗跟着那一轮不排队，其余整理排最后一级）；
#     纯脚本步骤（wf.code：读文件、切块、去重、建索引）不进，不过闸门、不占总数；
#   · 这一步已经在某个有票的任务名下跑（定时任务的一次运行、摄入批、工单……，model_gate.TASK 指向它）：不另开票——那一份已经算在总数里，再要一张只会自己等自己；
#   · 录音转文字（media_text）移出管理器（§15 Q6 A）：不开票、不登记、不占总数，仍只受它自己的 busy_ahead 管（有人在等的事就不转）。
#   · 选项补充（option_agent）：每次单独补选项开一张 option_completion 的票（key=opt:<消息>），计数、永不排队，模型调用走用户当面档。
from __future__ import annotations
from . import gate_of, origins

import logging
from typing import TYPE_CHECKING

from ..model import model_gate

if TYPE_CHECKING:
    from ..app import App
    from .pipeline import Workflow

log = logging.getLogger("pam.jobs")
STEP_KIND = "pipeline_step"
OPTION_KIND = "option_completion"


def step_key(wf: "Workflow") -> str:
    return f"pipe:{wf.run_id}"


async def enter(app: "App", wf: "Workflow", step: str) -> str | None:
    """wf.model 开始前：要一张票（排上了才返回票的 key）；这一步不需要票（已在有票的任务名下）返回 None。被取消时抛 CancelledError（同闸门的 admit）。"""
    gate = gate_of(app)
    owner = model_gate.current_task()
    if owner and owner in getattr(gate, "tickets", {}):
        return None  # 已在一张票名下：不重复占
    tier = wf.tier()
    # 压缩前的冲洗（trigger=compaction）在用户那一轮里跑：模型门上按闲时档排队（不抢当面那句的首字），
    # 但闸门的「用户在等就让后台到 0」不能照它算——那一轮正卡在这里等它，让路就是自己等自己。
    rank = "delegated" if (tier <= model_gate.DELEGATED or wf.trigger == "compaction") else None  # 用户点的 / 跟着用户那一轮的：计数、不排队；其余按 admission.rank.pipeline_step
    key = step_key(wf)
    await gate.admit(STEP_KIND, key, f"{wf.workflow}/{step}"[:60], rank=rank)
    return key


def leave(app: "App", key: str | None) -> None:
    if key is None:
        return
    gate_of(app).release(key)


def option_enter(app: "App", sid: str | None, mid: str | None) -> str:
    """选项补充开始前：开一张票（计数、永不排队）。"""
    gate = gate_of(app)
    key = f"opt:{mid or sid or 'x'}"
    gate.request(OPTION_KIND, key, "补选项", rank=gate.rank_of(OPTION_KIND), session_id=sid or "")
    return key


def option_tier(tier: int | None = None) -> int:
    """选项补充的模型调用按用户当面档（优先级最高）；主动投递明确传了投递回合的档时守它（最高第 3 档，不比它高）。"""
    return origins.USER if tier is None else tier
