# 同意分级（W2，根因见 docs/design/agent-execution-contract.md「同意分级」）：这一轮**他的话要的是什么**，最高允许到哪一级副作用。
# 现有的三道判定都以 ctx.origin（走哪条通道）为轴——authorize / withheld / sentinel 审批——没有一道看「他这句话要的是方案还是执行」，
# 于是「给个方案」这样的 chat 回合里，goal.create / cron.add / tracking.create 恒放行，副作用在判断轮就落库。
# 这里补的就是缺的那一维：判据是代码（关键词 + 结构 + 来源），不靠模型自觉；只读这一轮 / 并入这一轮的用户消息，不读模型的任何输出。
#
#   Intent / 级别：plan < prepare < commit < follow-up（prepare 只准备，commit 落库，follow-up 交给后台一直跟）
#   Consent.of(app, ctx)        这一轮他的话能到哪一级（证据 + 命中的规则一起带出来，卡上要给他看原话）
#   Consent.check(cname, args)  某一次工具调用：allow（照旧执行）| propose（不执行，改成提议）
#   judge(app, ctx) / check(...) / asked_for(...)  给调用方（tools.stage）的薄封装
#
# 三条硬约束（同意分级的语义边界）：
#   1. 不可判定即降级：没有他的话（后台轮次、投递回合、隐藏输入、消息行查不到、来源带外部文字）→ plan，只降不升。
#      代价是明确的：交回后台结果的那一轮（origin=handoff）建跟进任务也会先出一张卡（原来直接建）。方向选「多一张卡」而不是
#      「替他建了他没要的东西」——主动消息那一轮照旧由 PROACTIVE_WITHHELD 直接拒，连卡都不出。
#   2. 引号里的那段不算他的话：那是他在复述别人的话（客服说的、助手说的、条款里写的），命中关键词也不给权限。
#   3. 不能自我确认：证据只来自库里的用户消息、点卡回执、已经批准的那次审批。模型在同一轮里再说一遍、换个说法、多调几次都升不了级；
#      升级只走两条——他下一轮说「就按你说的建」（新消息 → 重判），或他点提议卡（intents.accept）。
#
# 词表外置在 prompts/policies/consent.toml（热改不发版）；这里只留一份兜底默认值，policy 读不到时用。
from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from ..base import design
from ..base.tool_api import DEFAULT_EFFECT, user_driven

if TYPE_CHECKING:
    from ..app import App
    from ..base.tool_api import ToolContext

log = logging.getLogger("pam.consent")

PLAN, PREPARE, COMMIT, FOLLOW_UP = "plan", "prepare", "commit", "follow-up"
# 这一轮他的话要的是哪一级（和 base/tool_api.Effect 是同一套字符串，这里只给 turn 层一个名字）
Intent = Literal["plan", "prepare", "commit", "follow-up"]
LEVELS = (PLAN, PREPARE, COMMIT, FOLLOW_UP)
ORDER = {PLAN: 0, PREPARE: 1, COMMIT: 2, FOLLOW_UP: 3}

ALLOW, PROPOSE = "allow", "propose"

# 引号里的那段话：他在复述（「客服说 11 号发货」），不是他此刻的要求
QUOTED = re.compile(r"「([^」]*)」|『([^』]*)』|“([^”]*)”|\"([^\"]*)\"|‘([^’]*)’")
# 他本人的一句「就这么办」：整条消息短、是肯定回应（点卡回执也是这么落地的一句）。结构判据，不是任意含「好」就行
ASSENT = re.compile(r"^(?:好|好的|好呀|好滴|行|可以|行吧|对|是的|嗯|恩|ok|okay|没问题|就这么办|就按你说的|就这个|开始吧|建吧|按这个来|接着做)[呀吧啊哦了呢了。！!，,~…\s]*$", re.I)

# policy 读不到时的兜底（与 prompts/policies/consent.toml 同义）
_FALLBACK = {
    "plan": ['给个(?:方案|建议|思路)', '出个?方案', '方案', '怎么安排', '怎么弄', '规划', '想听听', '想听你说说', '建议', '看看怎么', '评估', '可行性', '先聊聊', '先说说', '要不要', '再说', '先别', '别急', '先看看', '了解一下', '有什么办法'],
    "commit": ['提醒我', '叫我', '喊我', '通知我', '闹钟', '到点.{0,6}(?:提醒|告诉)', '每天', '每周', '每月', '每小时', '定期', '记下来', '记一下', '建.{0,4}(?:目标|任务|提醒)', '开个?(?:目标|任务|提醒)', '盯着', '跟到', '别让它跑了', '帮我跟', '就按你说的', '就按这个', '按这个来', '就这么办', '开始吧', '改个?名', '改一下', '改到', '改成', '换成', '停掉', '停了', '停一下', '关掉', '关一下', '开启', '打开', '恢复', '删掉', '删了', '删除', '放一放'],
    "want": ['我想', '我要', '我打算', '我准备', '帮我', '你来', '以后我?要', '从现在起', '试试帮我'],
    "status": ['到哪了', '到哪儿了', '怎么样了', '有消息了?吗', '发了没', '有没有动静', '进展', '什么状态', '还多久', '物流', '快递', '订单', '进度', '在等', '收到了吗'],
    "follow_up": ['有结果告诉我', '搞定告诉我', '跟着', '跟进', '不想跟说一声', '一有消息就说', '完了告诉我'],
    "decline": ['不用', '不要', '算了', '先不', '别建', '取消', '不必', '换个', '以后再说'],
    # 真的不要这件事了（比 decline 窄：点卡时的「换个 / 以后再说」不是否决整件事，多轮里那句也不算）
    "veto": ['不用', '不要', '算了', '先不', '别建', '不必', '取消', '不建了', '不要了', '不盯了', '不用了', '先不做'],
    "time": ['明天', '明早', '后天', '今天', '今晚', '下周', '下个?月', '月底', '周[一二三四五六日天]', '\\d{1,2}\\s*[点时:：]\\d{0,2}', '稍后', '过一?会', '\\d+\\s*(?:个)?(?:小时|分钟|天)后', '\\d{4}-\\d{1,2}-\\d{1,2}'],
}


def _policy():
    return design.policy("consent")


def patterns(group: str) -> list[str]:
    """consent.toml 里的一组正则；没登记、读坏了用兜底（policy 是热加载的，改了下一轮就生效）。"""
    got = _policy().get(f"{group}.patterns", None)
    if isinstance(got, list) and got:
        return [str(x) for x in got]
    return list(_FALLBACK.get(group, []))


def _hit(text: str, group: str) -> str:
    """text 里命中的第一条（返回**他原话里的片段**，不是正则本身：证据要能回放给他看）。"""
    for pat in patterns(group):
        try:
            m = re.search(pat, text, re.I)
        except re.error:  # 覆盖文件里写坏了一条正则：跳过它，不影响其它判据
            log.warning("consent.toml %s 里的正则写错了：%r", group, pat)
            continue
        if m:
            return m.group(0).strip()
    return ""


@dataclass(frozen=True)
class ConsentVerdict:
    """一次调用的判定：allow = 照旧执行；propose = 不执行，落一条提议。
    reason / evidence 会写进工具结果和提议卡（他看得见「我为什么先问一句」），rule 只给测试与日志用。"""
    verdict: str
    reason: str
    evidence: str = ""
    level: str = PLAN
    rule: str = ""

    @property
    def allowed(self) -> bool:
        return self.verdict == ALLOW

    @property
    def staged(self) -> bool:
        return self.verdict == PROPOSE

    def as_dict(self) -> dict:
        return {"verdict": self.verdict, "reason": self.reason, "evidence": self.evidence, "level": self.level, "rule": self.rule}


class Consent:
    """这一轮他的话最高允许到哪一级副作用，以及每次调用够不够这一级。
    level 是**这一轮**的（不是单次调用的）：同一句话里既说「给个方案」又说「提醒我」时按 plan 算（plan_wins），
    因为那句「提醒」是方案里的一行，不是派活。"""

    __slots__ = ("level", "evidence", "rule", "app", "ctx", "said")

    def __init__(self, level: str = PLAN, evidence: str = "", rule: str = "no_evidence", *, app: "App | None" = None,
                 ctx: "ToolContext | None" = None, said: str = ""):
        self.level = level if level in ORDER else PLAN
        self.evidence, self.rule, self.app, self.ctx, self.said = evidence, rule, app, ctx, said

    # ---------- 判定 ----------
    @classmethod
    def of(cls, app: "App", ctx: "ToolContext") -> "Consent":
        """这一轮的话能到哪一级。同一轮里复用（工具一次调用问一次，一轮十几次），并入的新消息 / 新回执会让缓存失效。"""
        key = _key(app, ctx)
        turn = ctx.turn if isinstance(ctx.turn, dict) else {}
        cached = turn.get("consent")
        if isinstance(cached, dict) and cached.get("key") == key and isinstance(cached.get("consent"), Consent):
            return cached["consent"]
        c = cls._judge(app, ctx)
        turn["consent"] = {"key": key, "consent": c}
        return c

    @staticmethod
    def _judge(app: "App", ctx: "ToolContext") -> "Consent":
        turn = ctx.turn if isinstance(ctx.turn, dict) else {}
        if turn.get("consent_receipt"):  # 他点了提议卡 / 选项：回执本身就是同意（intents.accept 写进来）
            return Consent(COMMIT, "", "receipt", app=app, ctx=ctx)
        if turn.get("resume_request_id"):  # 正在执行的就是他刚批过的那张卡：批过 = 同意，不再问第二遍
            return Consent(COMMIT, "", "approval", app=app, ctx=ctx)
        if not user_driven(ctx):  # 后台轮次、隐藏输入、带了外部来源文字的输入：没有他的话可读
            return Consent(PLAN, "", "no_evidence", app=app, ctx=ctx)
        msgs = his_messages(app, ctx)
        if not msgs:
            return Consent(PLAN, "", "no_evidence", app=app, ctx=ctx)
        said = " / ".join(str(m.get("content") or "").strip() for m in msgs if str(m.get("content") or "").strip())
        receipt = _receipt(msgs)
        if receipt:
            return Consent(COMMIT, receipt, "receipt", app=app, ctx=ctx, said=said)
        own, quoted = split_quotes(said)
        plan = _hit(own, "plan")
        commit = _hit(own, "commit")
        follow = _hit(own, "follow_up")
        plan_wins = bool(_policy().get("plan_wins", True))
        if plan and (plan_wins or not commit):
            return Consent(PLAN, plan, "plan_wins" if commit else "plan", app=app, ctx=ctx, said=said)
        if commit:
            return Consent(COMMIT, commit, "commit", app=app, ctx=ctx, said=said)
        if follow:
            return Consent(FOLLOW_UP, follow, "follow_up", app=app, ctx=ctx, said=said)
        if ASSENT.match(own):  # 「好」「可以」「就这么办」：他上一句被问了「要不要建」，这一句是同意
            return Consent(COMMIT, own[:40], "assent", app=app, ctx=ctx, said=said)
        if (when := _hit(own, "time")):  # 他给了一个具体时间点（明天 / 周一 9 点 / 两小时后）：这句是在排时间，不是在要方案
            return Consent(COMMIT, when, "time", app=app, ctx=ctx, said=said)
        if (want := _hit(own, "want")):  # 「我想…」「帮我…」：他把事交出来了，不是在问方案
            return Consent(COMMIT, want, "want", app=app, ctx=ctx, said=said)
        if (ask := _hit(own, "status")):  # 他在问一件还在等的事到哪了：读到还没结果的那一轮就地建跟进任务（recurring_work.md 的例外）
            return Consent(COMMIT, ask, "status_ask", app=app, ctx=ctx, said=said)
        if quoted and not own.strip():  # 整条都是引文：他在转述，不是他的要求
            return Consent(PLAN, quoted[:80], "quoted_only", app=app, ctx=ctx, said=said)
        if (carry := _carry_over(app, ctx, own, msgs)) is not None:  # 这一句只是补细节：照他前面那句要办的级别算
            return Consent(carry[0], carry[1], "carry", app=app, ctx=ctx, said=said)
        default = str(_policy().get("default", "plan") or "plan")
        level = COMMIT if default == COMMIT else PLAN
        return Consent(level, own.strip()[:80], "default" if level == COMMIT else "no_commit_word", app=app, ctx=ctx, said=said)

    # ---------- 够不够 ----------
    def allows(self, effect: str | None) -> bool:
        """这个级别的动作，这一轮的话够不够。prepare 及以下（只准备、不落库）永远够；commit / follow-up 要他那句话到同一级。"""
        need = ORDER.get(effect or DEFAULT_EFFECT, 1)
        return need <= 1 or ORDER.get(self.level, 0) >= need

    def check(self, tool_name: str, args: dict | None = None, *, effect: str | None = None) -> ConsentVerdict:
        """一次调用：allow | propose。effect 不给就按注册表里这个工具 / 动作声明的（默认 prepare，永不拦）。"""
        if effect is None:
            effect = declared_effect(self.app, tool_name, args)
        if self.allows(effect):
            return ConsentVerdict(ALLOW, _allow_reason(self), self.evidence, self.level, self.rule)
        return ConsentVerdict(PROPOSE, _propose_reason(self, effect), self.evidence, self.level, self.rule)

    def as_dict(self) -> dict:
        return {"level": self.level, "evidence": self.evidence, "rule": self.rule}


# ---------- 证据 ----------
def his_messages(app: "App", ctx: "ToolContext") -> list[dict]:
    """触发这一轮、或并入这一轮的用户消息（旧 → 新）。唯一来源是 tools.trigger_messages（只取 role='user'、本轮或并进来的原话），
    这里不自己查库，免得两处口径分叉。"""
    from ..tools import trigger_messages

    try:
        return trigger_messages(app, ctx)
    except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):  # best-effort: 查不到消息 = 没有证据（只降不升），不能把工具调用搞崩
        log.warning("consent 读不到这一轮的用户消息", exc_info=True)
        return []


def split_quotes(text: str) -> tuple[str, str]:
    """(去掉引文后的正文, 引文本身)。他复述别人的话时，引号里那段的词不算他的要求。"""
    quoted = " ".join(next(g for g in m.groups() if g is not None) for m in QUOTED.finditer(text or ""))
    return QUOTED.sub(" ", text or "").strip(), quoted.strip()


def _carry_over(app: "App", ctx: "ToolContext", own: str, msgs: list[dict]) -> tuple[str, str] | None:
    """他前一句明确要办同一件事，这一句只是补细节（补型号、补节奏、补界限）：照前一句的级别算，返回 (级别, 他的原话)。

    为什么要有这一条：`trigger_messages` 只取**这一轮**他的话，多轮里同一件事是分几轮说完的。第一轮「你帮我盯着点」是
    明确的派活，第二轮「就是那个便宜的型号」是补参数，可它的字面上没有任何「要办」的词，于是被压成 plan，
    本来当轮就该落库的定时任务 / 目标变成一张等他点的提议卡，第三、四轮再补节奏还是同一张卡。他要的东西没变，只是句子变短了。

    边界（方向仍然是只降不升）：
      * 这一句自己带了要方案的词或明确不要了的词（`plan` / `veto`）→ 不借；
      * 只往前看 `carry_hops` 条他的消息（默认 3），中途碰到要方案 / 不要了的那一句就停：那说明话题已经变了；
      * 往回找的那条离这一句超过 `carry_window_m` 分钟（默认 30）就不算同一件事，隔天再补一句不借；
      * 借来的级别只到 commit / follow-up（`follow_up` 那条也一样要后台真跟），不会自己升到更高的档；
      * 没有他的话（后台轮次、隐藏输入）走 `no_evidence`，根本不进这里。
    """
    pol = _policy()
    if not msgs or not bool(pol.get("carry_over", True)):
        return None
    if _hit(own, "plan") or _hit(own, "veto"):
        return None
    hops = max(1, int(pol.get("carry_hops", 3) or 3))
    window = float(pol.get("carry_window_m", 30) or 30) * 60
    try:
        cutoff = min(float(m["sent_at"]) for m in msgs) - window  # 只看这个窗口里的前几句
    except (KeyError, TypeError, ValueError):
        return None
    rows = app.db.all("SELECT content, meta, created_at FROM messages WHERE session_id=? AND role='user' AND created_at<?"
                      " ORDER BY created_at DESC LIMIT ?", (ctx.session_id, cutoff + window, hops))
    for row in rows:
        text = str(row.get("content") or "")
        clicked = _receipt([row])  # 他前几轮点过的那张卡：点过 = 要办
        if clicked:
            return COMMIT, clicked
        if float(row.get("created_at") or 0) < cutoff or _hit(text, "plan") or _hit(text, "veto"):
            return None  # 太久了，或者他前一句是在要方案 / 说不要了：不借
        own_prev, _quoted = split_quotes(text)
        for level, group in ((COMMIT, "commit"), (FOLLOW_UP, "follow_up"), (COMMIT, "want")):
            hit = _hit(own_prev, group)
            if hit:
                return level, hit
    return None


def _receipt(msgs: list[dict]) -> str:
    """点卡的回执：via=click 且 ref 带卡 / 审批就是「他亲手点了」。点的是拒绝类按钮（「不用」）不算同意，返回空串。"""
    from ..chat.user_input import of as input_of

    for m in msgs:
        src = input_of(m.get("meta"))
        if not src or src.get("via") != "click":
            continue
        text = str(m.get("content") or "").strip()
        if _hit(text, "decline") or (text and ASSENT.match(text) is None and not _hit(text, "commit")):
            continue  # 点的是「不用 / 换一个」这类：不是同意
        ref = src.get("ref") or {}
        if ref.get("approval_id") or ref.get("proposal_id") or ref.get("card") or ref.get("kind"):
            return text[:80]
    return ""


def _key(app: "App", ctx: "ToolContext") -> tuple:
    turn = ctx.turn if isinstance(ctx.turn, dict) else {}
    ids = tuple([turn.get("input_id") or "", *(turn.get("steered_ids") or [])])
    return (ctx.session_id, ctx.turn_id, ids, bool(turn.get("consent_receipt")), turn.get("resume_request_id") or "")


# ---------- 措辞 ----------
def _allow_reason(c: "Consent") -> str:
    if c.rule == "receipt":
        return "你刚点了卡上的确认"
    if c.rule == "approval":
        return "这是你刚批过的那张卡"
    if c.evidence:
        return f"你说了「{c.evidence}」"
    return "你这一轮的话就是要做这件事"


def _propose_reason(c: "Consent", effect: str) -> str:
    what = "建" if effect == COMMIT else "交给后台一直跟"
    if c.rule == "no_evidence":
        return f"这一轮没有你的话作依据，先不{what}：提一个放在这儿，你点了我才做"
    if c.rule in ("plan_wins", "plan"):
        return f"你说的是要方案（「{c.evidence}」），还没说要{what}，先提一个给你看"
    if c.rule == "quoted_only":
        return f"这句是你在转述别人的话（「{c.evidence}」），不是你要{what}，先提一个"
    return f"没看出你要{what}，先提一个：你点了我才做"


# ---------- 给调用方的薄封装（tools.stage 只用这几处；R2 §8.2 的接口名保持不变）----------
def judge(app: "App", ctx: "ToolContext") -> Consent:
    return Consent.of(app, ctx)


def allows(consent: Consent, effect: str | None) -> bool:
    return consent.allows(effect)


def check(app: "App", ctx: "ToolContext", tool_name: str, args: dict | None = None, *, effect: str | None = None) -> ConsentVerdict:
    return Consent.of(app, ctx).check(tool_name, args, effect=effect)


def asked_for(app: "App", ctx: "ToolContext", what: str = "") -> tuple[bool, str]:
    """他这一轮是不是明确要了「要落库的那件事」：返回 (是不是要了, 他原话里的依据)。给记账 / 其它判据取同一份证据用，
    不要各自再写一份「有没有他的话作依据」（tasking/goals_bookkeeping.py 的老判据就是这个意思）。"""
    c = Consent.of(app, ctx)
    if c.allows(COMMIT):
        return True, c.evidence or (f"你说了「{c.said[:80]}」" if c.said else "")
    return False, ""


def declared_effect(app: "App | None", tool_name: str, args: dict | None = None) -> str:
    """注册表里这个工具 / 动作声明的 effect（找不到 = prepare：保守方向是「不拦只准备的东西」）。"""
    reg = getattr(app, "tools", None)
    if reg is None:
        return DEFAULT_EFFECT
    try:
        tool = reg.get(tool_name, args)
    except Exception:  # noqa: BLE001  注册表不认识这个名字：交给下游的未知工具分支
        return DEFAULT_EFFECT
    return str(getattr(tool, "effect", DEFAULT_EFFECT) or DEFAULT_EFFECT)


__all__ = ["Intent", "Consent", "ConsentVerdict", "PLAN", "PREPARE", "COMMIT", "FOLLOW_UP", "LEVELS", "ALLOW", "PROPOSE",
           "judge", "allows", "check", "asked_for", "declared_effect", "his_messages", "split_quotes", "patterns"]
