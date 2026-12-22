# 首次打开引导的接口（proto/CONTRACT.md「首次打开引导」；2026-12-15 起 v2 三步导览）：
#   onboarding.state     无参数 = 读状态（端上可以放心重试）；带 {version:2, answer:"<步 id>", value?} = 记这一步看过了（幂等）
#   onboarding.complete  收尾（幂等；completed=true，不删 answered，completed_at 多端以最早的为准）
#   onboarding.reopen    设置里「重新看一遍」：completed 置回 false、completed_at 清掉，answered 原样保留（幂等）。
#                        它**有副作用**，不进端上的「幂等可重放」白名单（Web lib/net.ts 的白名单只收 state 那条读+幂等写）。
# 读写同门（2026-12-13 与 Web 对齐，e1d547ff）：Web 把「答完一屏」也发在 onboarding.state 上，Core 不能把它当未知参数拒掉，
# 否则端上静默失败。带 answer 的那条调用写的是「已看过」这一条幂等记录（同一步重复写不报错、不加第二遍、不发第二个事件），
# 所以端上对 read 的自动重试仍然是安全的；不带 answer 的调用一个字节都不写（tests/test_rpc_read_pure.py 逐条核对）。
# 步 id 的键名两个都收：answer 是规范名（Web 在用），step 是 Android 53f5f703（OnboardingApi.answered）已经在发的写法，
# 语义完全一样，端上改名要重发版，Core 这里两个键名都收——两条同时带上时以 answer 为准（answer 是契约里的名字）。
# 状态一变发 onboarding.updated（payload = 整份 state + change），另一端收到自己收起 —— 这就是多端并发时「以最早 completed_at 为准」的落地。
# v2 把 v1 的「第 1 屏复用 naming.get / naming.set」整条删掉：称呼不再属于引导（配置归 ModelGate / 设置）。
from __future__ import annotations

from typing import TYPE_CHECKING, Mapping

from ..base.rpc_base import Route
from . import state as st

if TYPE_CHECKING:
    from ..app import App

OWNER = "U14-session-persona"
# 放行的 version：2 = 现行（v2 三步导览）；1 = 合流期还没重发的老构建（只读它要的字段；answer 会撞下面
# 「步 id 不认识」而拿到 bad_request —— 这是对的，旧端的五屏判定表本来就不适用 v2 状态）。
# 端上约定：Core 回 version:1（或 bad_request）时**静默不挂导览**，不许白屏、不许报错弹窗。
ACCEPTED_VERSIONS = (1, st.VERSION)


def _state_payload(s: dict) -> dict:
    """回包字段固定这四个：静态扫描（contract_export）靠这个字面量读 returns，不在这里改成 **s 或包一层。"""
    return {"version": s["version"], "answered": s["answered"], "completed": s["completed"], "completed_at": s["completed_at"]}


def _check_version(p: Mapping) -> None:
    """version 缺省按当前版本算；写了就必须在 ACCEPTED_VERSIONS 里（2 现行、1 = 合流期还没重发的老构建），别的一律明确报错，不猜。"""
    from ..base.rpc_base import RpcError

    v = p.get("version", st.VERSION)
    if isinstance(v, bool) or not isinstance(v, int) or v not in ACCEPTED_VERSIONS:
        raise RpcError("bad_request", "version 只能是 " + " 或 ".join(str(x) for x in ACCEPTED_VERSIONS))


def routes(app: "App") -> "list[Route]":
    from ..base.rpc_base import RpcError

    async def state(p, conn):
        p = p or {}
        if "answer" not in p and "step" not in p:
            _check_version(p)  # 纯读也校验版本，它不落盘，端上重试照样安全
            return _state_payload(st.view(app))  # 纯读路径：没有 answer 就什么都不写
        _check_version(p)
        _ = p.get("value")  # value 收下但不用（写进 params 契约，端上带着它不算多余键）：导览不收集答案，只记看过没有
        step = p.get("answer")  # 规范名（Web）
        if step is None:
            step = p.get("step")  # Android 的旧写法，等价
        try:
            return _state_payload(st.answer(app, step))
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None

    async def complete(p, conn):
        _check_version(p or {})
        return _state_payload(st.complete(app))

    async def reopen(p, conn):
        _check_version(p or {})
        return _state_payload(st.reopen(app))

    return [
        Route("onboarding.state", state, owner=OWNER, kind="read"),
        Route("onboarding.complete", complete, owner=OWNER, kind="write"),
        Route("onboarding.reopen", reopen, owner=OWNER, kind="write"),
    ]
