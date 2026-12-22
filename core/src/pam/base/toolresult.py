# 工具结果的成败判定与信封（底座层，只依赖标准库）：全站只有这一处判，谁要问「这次调用成没成」都调这里，不要各写一份 `"error" in r` / `r.get("ok") is False`。
# 回合（turn.outcome）、停止汇报、运行记账（jobs.run_ledger）、委派停止（jobs.delegated）、手机 / 通讯录 / 发信工具都读它，所以放在谁都能依赖的最底层。
# 例外：设备 / 手机回给 Core 的线路回包（nodes.invoke 的 {ok:false,error:{code,message}}）是协议信封，不是工具结果，由各自的转换点按协议拆开，不走这里。
#
# ---------- 运输层与业务层分开（R3 状态语义）----------
# 以前全站只有一个 failed()：它看顶层的 error / ok:false / outcome=unknown，可真实的业务结论从来不在顶层——
#   exec 的结论活在 output 文本里（exit_code=0 + 正文「connection failed」照样判成功），
#   节点 / 手机的回包活在 result 里（{ok:true, result:{outcome:"failed"}} 照样判成功）。
# 于是工具卡写「成功」、事实表写「成功」、模型说「已查」、chat.vet 无从反驳。现在分成两层，各说各的：
#   transport_ok     线路层：送到了工具 / 设备，并且拿到了回包
#   business_status  业务层：这件事本身成没成，六态（STATUSES）。phone.use 的视图另写一句 INCOMPLETE
#                    （执行到了、结论还不能下：那一屏还有没展开的入口），stamp 原样保留、normalize 按 partial 读
#   effect           有后果的事实：做过没有、做到第几步、停在哪个页面、改了哪些文件、有没有交给后台
#   receipt          业务凭据：订单状态、金额、短信 id、证据文件
#   retryable        重发会不会把同一件事做两遍
#   why              业务失败 / 未确认的一句话（写回工具结果时叫 business_note）
#
#   normalize(tool, raw) -> Envelope   从原始回包算一次业务结论（纯函数，不看措辞只看结构 + 退出码 + 正文里的报错信号）
#   stamp(result, env) -> dict         把信封写回工具结果顶层（不改原有键，只加字段）；模型与所有下游读同一份
#   failed_envelope(why) -> Envelope   连回包都拼不出来时的信封
#   failed(result) / judged(result)    老判据（对老调用方仍然成立）与工具卡的 ok / error
#
# 灰度：failed() 保留原语义不动（老调用点不改），只额外认「信封里写着没做成」；要改判的地方改调 judged()。
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any

UNKNOWN = "unknown"  # 设备命令发出去没回结果：outcome 的取值（mesh.nodes 的 NodeError 用它，不另写一份字面量）；也是业务层的一态
SUCCEEDED, FAILED, PARTIAL, IN_PROGRESS, NOT_RUN = "succeeded", "failed", "partial", "in_progress", "not_run"
STATUSES = (SUCCEEDED, FAILED, UNKNOWN, PARTIAL, IN_PROGRESS, NOT_RUN)
INCOMPLETE = "incomplete"
"""`phone.use` 的视图自己给的收尾结论：这一次要收尾了，但那一屏还有没展开的入口（视图里的 must_visit），
结论不能据此下（CORE-EVIDENCE-NAV-SHALLOW-6F §五-C1，has_unvisited_detail 的消费方）。

**它不是信封的第七态**：STATUSES 六态是冻结接口（tests/test_tool_envelope.py 锁着），这里不动它。
分工是：视图写这个词 → normalize 读回时按 partial 算（跑完了但不是成功，failed() 不认它）→ stamp 写回时
把它原样保留（否则模型读到的又变成 succeeded / unknown，「没点就交回」在回包里就看不出来了）。
写在业务层而不是另起一个顶层键，是因为只有这一层过了唯一封章处还看得见。"""


def is_unknown(result: Any) -> bool:
    return isinstance(result, dict) and result.get("outcome") == UNKNOWN and bool(result.get("error"))


def failed(result: Any) -> bool:
    """工具结果算不算失败：全站只有这一处判（outcome.failed 是它的别名）。顶层 error 有内容就是没做成，不管还带不带 goal_id / revoked / status 之类的说明键；
    ok 明确为 False 也是没做成（没带 error 也一样）；error 为空（None / ""）而 ok 不是 False 的不算。结果未知（设备命令发出去没回）也算没拿到成功。
    信封里写着 failed / not_run 的同样算（业务层判据；partial / unknown 另说，它们由事实表按 business_status 讲清楚）。
    模型看到的工具成败（tool_call 的 status、工具卡、停止汇报、幂等账）都由它决定，不要在别处再写一份判断。"""
    return isinstance(result, dict) and (bool(result.get("error")) or set(result) == {"error"} or result.get("ok") is False or is_unknown(result)
                                         or result.get("business_status") in (FAILED, NOT_RUN))


def judged(result: Any) -> str:
    """工具卡的状态：「ok」|「error」，与 failed() 同一个判据（回合层用它定 tool_call.status，别自己再判一遍）。"""
    return "error" if failed(result) else "ok"


# ---------- 正文里的失败信号（exit 0 也可能没做成）----------
# `| head`、`; echo`、`|| true` 会把进程的退出码吞掉：命令打印了「connection failed」再退出 0，只看退出码就是成功（bugs-0.3.9.1 M8，42 次 swiftc 全绿）。
# 这里只认**明确是报错**的那几类（网络失败、引擎报错、异常栈、找不到命令 / 文件、HTTP 5xx）：只提到「failed / 失败」不算，
# 否则「10 passed, 0 failed」这种正常输出会被判成失败。字形与 turn/loopguard._ERR 属于同一族（那边做「原地打转」的签名，
# 底座层不能反过来依赖 turn，所以两份字面量要一起改）。
_SIGNAL = re.compile(r"(?i)(?:"
                     r"connection\s+(?:failed|refused|reset|aborted|closed)|could\s+not\s+resolve|"
                     r"\bECONNREFUSED\b|\bECONNRESET\b|\bETIMEDOUT\b|\bENOTFOUND\b|\bEHOSTUNREACH\b|\bEAI_AGAIN\b|"
                     r"timed?\s?out|timeout(?:error|exception)|"
                     r"traceback\s*\(most recent|\bexception\b|"
                     r"\b(?:error|fatal)\b\s*[:：]|"
                     r"no such file or directory|command not found|permission denied|not permitted|"
                     r"http\s*(?:status)?\s*[:=]?\s*5\d\d\b|"
                     r"报错|错误[:：]|连接失败|无法连接|引擎报错)")
SCAN_CHARS = 8000  # 只扫尾部这么多字：报错通常在最后，整段几 MB 的日志不重复扫


def signals(text: str, limit: int = 4) -> list[str]:
    """正文里的失败信号（命中的那一行，原样、去空白、最多 limit 条）。空列表 = 没看出失败。"""
    out: list[str] = []
    for line in str(text or "")[-SCAN_CHARS:].splitlines():
        if _SIGNAL.search(line):
            s = re.sub(r"\s+", " ", line).strip()
            if s and s not in out:
                out.append(s[:200])
                if len(out) >= limit:
                    break
    return out


def _code(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def exec_status(code: Any, text: str) -> tuple[str, str]:
    """命令的一次结果 → (business_status, 为什么)。退出码与正文一起看，单看哪个都不够：
    退出码 0 但正文里有报错（connection failed / 引擎报错 / 异常栈）→ failed：管道把退出码吞了，这次没拿到结果；
    退出码非 0 而正文干净（grep -c 没匹配、test 返回 1）→ partial：跑完了，但不是成功，也别当成失败去重跑；
    退出码 0 正文干净 → succeeded；没有退出码（进程被停、结果没回来）→ unknown。"""
    hits = signals(text)
    n = _code(code)
    if n is None:
        return UNKNOWN, "没有拿到退出码，结果不确定"
    if n == 0:
        if hits:
            return FAILED, f"退出码 0，但正文写着「{hits[0]}」：管道 / 分号 / || true 把退出码吞了，这次不算成功"
        return SUCCEEDED, ""
    if hits:
        return FAILED, f"退出码 {n}：{hits[0]}"
    return PARTIAL, f"退出码 {n}，正文没有报错（grep -c 没匹配、test 返回 1 这类）：跑完了，但不是成功"


# ---------- 信封 ----------
def effect(*, executed: bool = False, steps: int = 0, changed: Any = (), landed_on: str = "", acted: Any = (), handoff: bool = False) -> dict:
    """有后果的事实。executed：这件事在设备 / 工作区上真的发生过；steps：做到第几步；landed_on：停在哪个 App 的哪一页；
    changed：改到的工作区文件；acted：做过哪些动作（点过哪些按钮）；handoff：交给了后台 / 另一个执行者，本轮不等结果。"""
    return {"executed": bool(executed), "steps": int(steps or 0), "changed": [str(x) for x in changed or ()],
            "landed_on": str(landed_on or ""), "acted": [str(x) for x in acted or ()], "handoff": bool(handoff)}


@dataclass(frozen=True)
class Envelope:
    transport_ok: bool = True
    business_status: str = UNKNOWN
    effect: dict = field(default_factory=effect)
    receipt: dict | None = None
    retryable: bool = False
    why: str = ""

    def __post_init__(self) -> None:
        if self.business_status not in STATUSES:
            raise ValueError(f"business_status 取 {STATUSES}，收到 {self.business_status!r}")

    @property
    def tells(self) -> bool:
        """这封信封有没有下游必须知道的事：没做成 / 没确认 / 有凭据 / 做到第几步 / 停在哪个页面 / 改了哪些文件 / 交了后台。
        没有就不往结果上加字段（成功且干净的老回包原样交回去，谁的断言都不用改）。
        retryable 不算「有话要说」：成功的结果本来就不该重发，拿它当话由会把每个成功都盖一遍章。"""
        e = self.effect or {}
        return bool(self.business_status != SUCCEEDED or self.why or self.receipt
                    or e.get("handoff") or e.get("steps") or e.get("landed_on") or e.get("changed"))

    def fields(self) -> dict:
        out = {"transport_ok": self.transport_ok, "business_status": self.business_status, "effect": dict(self.effect),
               "receipt": self.receipt, "retryable": self.retryable}
        if self.why:
            out["business_note"] = self.why
        return out


def failed_envelope(why: str, *, transport_ok: bool = True, retryable: bool = False, effect_: dict | None = None,
                    receipt: dict | None = None) -> Envelope:
    """连回包都拼不出来（设备没这条命令、参数不对、抛异常）时的信封：transport_ok=False 表示根本没送到，业务上等于没做（not_run）；
    True 表示送到了、这件事没做成。retryable 默认 False：不确定能不能重发时按「不要重发」办。"""
    return Envelope(transport_ok=bool(transport_ok), business_status=FAILED if transport_ok else NOT_RUN, effect=effect_ or effect(),
                    receipt=receipt, retryable=bool(retryable), why=str(why or ""))


# 节点 / 设备 / 手机回包的 outcome → 业务状态（契约 outcome 取值，见 phone_use、mesh 各命令的 spec）
_OUTCOMES = {
    "done": SUCCEEDED, "success": SUCCEEDED, "succeeded": SUCCEEDED, "completed": SUCCEEDED,
    "failed": FAILED, "failure": FAILED, "infeasible": FAILED, "stopped": FAILED, "aborted": FAILED,
    "cancelled": FAILED, "canceled": FAILED, "rejected": FAILED, "permission_missing": FAILED,
    "partial": PARTIAL,
    "running": IN_PROGRESS, "working": IN_PROGRESS, "queued": IN_PROGRESS, "dispatched": IN_PROGRESS,
    "needs_user": IN_PROGRESS, "needs_confirmation": IN_PROGRESS, "approve": IN_PROGRESS, "choose": IN_PROGRESS,
    "hands_on": IN_PROGRESS, "handover": IN_PROGRESS,
    "unsure": UNKNOWN, "unconfirmed": UNKNOWN, "unknown": UNKNOWN,
}
# 重试也不会变（契约「节点命令」失败码：用户拒绝 / 确认框没人回 / 缺系统授权）
NO_RETRY_CODES = frozenset({"denied", "no_answer", "permission_denied"})
# 手机 / 设备回包里的业务凭据：订单、金额、短信 / 消息 id、证据文件。只有一句话（answer / message）不算凭据。
_RECEIPT_FIELDS = (("order_status", "status"), ("order_id", "id"), ("order_no", "id"), ("amount", "amount"), ("total", "amount"),
                   ("sms_id", "id"), ("message_id", "id"), ("text_id", "id"), ("photo_id", "id"), ("file_id", "id"),
                   ("upload_id", "id"), ("save_id", "id"), ("screens", "evidence"), ("screens_path", "evidence"),
                   ("evidence", "evidence"), ("receipt_url", "evidence"))
_RECEIPT_KINDS = {"order": "order", "order_id": "order", "order_no": "order", "sms_id": "sms", "message_id": "sms", "photo_id": "photo",
                  "file_id": "file", "upload_id": "upload", "save_id": "save", "screens": "screen", "screens_path": "screen"}


def _receipt_of(d: dict) -> dict | None:
    """回包里的业务凭据 → {kind, id, status, amount, evidence, text}；一条都取不到 = None（只有 answer / message 那种一句话的不算）。"""
    rc = d.get("receipt")
    if isinstance(rc, dict) and rc:
        out = {k: rc[k] for k in ("kind", "id", "status", "amount", "evidence", "text") if rc.get(k) not in (None, "", [], {})}
        return out or dict(rc)
    out: dict[str, Any] = {}
    for key, slot in _RECEIPT_FIELDS:
        v = d.get(key)
        if v in (None, "", [], {}):
            continue
        if slot == "evidence" and isinstance(v, (list, tuple)):
            v = "、".join(str(x) for x in v[:4])
        out.setdefault(slot, v)
        if not out.get("kind") and key in _RECEIPT_KINDS:
            out["kind"] = _RECEIPT_KINDS[key]
    return out or None


def _is_exec(raw: dict, tool: str) -> bool:
    return "exit_code" in raw or str(raw.get("status") or "") == "running_in_background" or (tool or "").split(".")[0] == "exec" and "output" in raw


def _is_node(raw: dict) -> bool:
    """设备 / 手机回包：{ok, result} 或 {ok:false, error:{code,message}}；老版本节点 / 部分出口只回 {result:{outcome:…}}，也按回包读。"""
    return "ok" in raw or isinstance(raw.get("result"), dict)


def _is_phone_view(raw: dict) -> bool:
    """phone.use 的视图（phone_use._view_body：{run_id, status, kind, outcome?, answer?}）。"""
    return "run_id" in raw and "kind" in raw


def _logged_stamp(raw: dict) -> Envelope:
    """已经盖过章的结果：直接按章上的读（幂等，下游可以再 normalize 一次）。
    章上那句「结论还不能下」（INCOMPLETE）不是六态里的值：按 partial 读（跑完了但不是成功），不把它判成坏章、
    也不当成成功；stamp 写回时仍保留视图原来的那个词（见 stamp）。"""
    eff = raw.get("effect") if isinstance(raw.get("effect"), dict) else {}
    status = str(raw.get("business_status"))
    if status == INCOMPLETE:  # 只放这一个词过去：别把打错的章也糊成 partial（未知值照旧 ValueError，让错的地方响）
        status = PARTIAL
    return Envelope(transport_ok=bool(raw.get("transport_ok", True)), business_status=status,
                    effect={**effect(), **{k: eff.get(k) for k in effect() if k in eff}},
                    receipt=raw.get("receipt") if isinstance(raw.get("receipt"), dict) else None,
                    retryable=bool(raw.get("retryable", True)), why=str(raw.get("business_note") or ""))


def _exec_envelope(raw: dict) -> Envelope:
    # 设备实际写入的文件与最终退出码是两件事。路径属于执行设备，不登记为本机产物。
    written = raw.get("written")
    changed = written if isinstance(written, list) else []
    if str(raw.get("status") or "") == "running_in_background":
        pid = str(raw.get("proc_id") or "")
        return Envelope(transport_ok=True, business_status=IN_PROGRESS, effect=effect(executed=True, changed=changed, handoff=True),
                        receipt={"kind": "process", **({"id": pid} if pid else {}), **({"evidence": str(raw["output_path"])} if raw.get("output_path") else {})},
                        retryable=False, why="已转到后台在跑，结果还没回来：不要重跑，跑完会自动交回")
    code = _code(raw.get("exit_code"))
    text = "\n".join(str(raw.get(k) or "") for k in ("output", "stdout", "stderr"))
    ran = "output" in raw or "stdout" in raw or "stderr" in raw  # 有输出信封 = 进程真的起来了
    if code is None and not ran and not changed:  # 被拦在工作区 / 凭证 / 沙箱这一层：命令根本没跑
        return failed_envelope(str(raw.get("error") or "命令没有执行"), transport_ok=False)
    if code is None:  # 起来了但被停掉（前台等满 / 用户停止）：做了一半
        return Envelope(transport_ok=True, business_status=PARTIAL, effect=effect(executed=True, changed=changed), retryable=False,
                        why=str(raw.get("error") or "命令跑了一半就停了，结果不完整"))
    status, why = exec_status(code, text)
    if status == SUCCEEDED and raw.get("error"):
        status, why = FAILED, str(raw["error"])
    # 重发只有「命令什么都没做」时才安全：命令没找到 / 没执行权限（126 / 127）
    return Envelope(transport_ok=True, business_status=status, effect=effect(executed=True, changed=changed),
                    retryable=bool(status == FAILED and not changed and code in (126, 127)), why=why)


def _node_envelope(raw: dict) -> Envelope:
    res = raw.get("result") if isinstance(raw.get("result"), dict) else {}
    err = raw.get("error")
    code = str(err.get("code") or "") if isinstance(err, dict) else ""
    outcome = str(res.get("outcome") or raw.get("outcome") or "").strip()
    receipt = _receipt_of({**raw, **res})
    eff = effect(executed=bool(res or raw.get("ok") is True), steps=int(res.get("steps") or 0),
                 landed_on=str(res.get("landed_on") or res.get("page") or res.get("screen") or ""),
                 acted=res.get("acted") or res.get("actions") or (), handoff=bool(res.get("handoff")))
    retryable = raw.get("retry") is not False and code not in NO_RETRY_CODES
    if raw.get("ok") is False:
        why = str(err.get("message") if isinstance(err, dict) else err or res.get("message") or "").strip() or "设备回包说没做成"
        if outcome:  # 回包的 outcome 是下游要的事实（needs_user = 停在他本人这一步，不是「失败」的另一件事）：别在 why 里丢掉
            why = f"{why}（outcome={outcome}）"
        return Envelope(transport_ok=True, business_status=FAILED, effect=eff, receipt=receipt, retryable=retryable, why=why)
    if outcome == "done" and receipt is None:
        # 只回了「做完了」：没有订单状态、没有所停页面、没有任何凭据 —— 这不是「查到了 / 做成了」，是「不知道」
        return Envelope(transport_ok=True, business_status=UNKNOWN, effect=eff, receipt=None, retryable=False,
                        why="设备只回了做完了，没有订单状态 / 所停页面 / 凭据：不能当成有据可查的结果")
    status = _OUTCOMES.get(outcome, SUCCEEDED)
    why = ""
    if status == FAILED:
        why = str(res.get("message") or res.get("reason") or (err.get("message") if isinstance(err, dict) else err) or "").strip() \
            or (f"设备回 {outcome}" if outcome else "设备回包说没做成")
    elif status == IN_PROGRESS:
        why = str(res.get("question") or res.get("message") or "").strip()
    elif status == UNKNOWN:
        why = "设备回的不确定（" + (outcome or "没有 outcome") + "）：不能当成已经做到了"
    if code in NO_RETRY_CODES:
        retryable = False
    return Envelope(transport_ok=True, business_status=status, effect=eff, receipt=receipt, retryable=retryable, why=why)


def _phone_view_envelope(raw: dict) -> Envelope:
    """phone.use 视图（phone_use._view_body）。接入点在 phone_use（W1 在改），这里先按 kind 判，视图带上信封后走 _logged_stamp。
    TODO(W3→W1)：phone_use._view_body 加 receipt（订单状态 / 金额 / 证据文件）与 effect.landed_on，这里就不用猜。"""
    kind = str(raw.get("kind") or "")
    run_id = str(raw.get("run_id") or "")
    receipt = _receipt_of({k: v for k, v in raw.items() if k != "result"})
    eff = effect(executed=kind in ("done", "not_done", "hands_on", "choose"), steps=int(raw.get("step") or 0),
                 landed_on=str(raw.get("landed_on") or raw.get("page") or ""), handoff=kind in ("working", "queued"))
    rc = {**(receipt or {}), "kind": (receipt or {}).get("kind") or "phone_run", "id": (receipt or {}).get("id") or run_id} if run_id else receipt
    if str(raw.get("business_status") or "") == INCOMPLETE:
        # 视图自己说了「这一次是收尾结论、但那一屏还有没展开的入口」（phone_use 的 has_unvisited_detail 消费方）：
        # 业务层按 partial 记（跑完了但不是成功），stamp 会把视图那个词原样保留给模型 —— 盖成 succeeded / unknown
        # 等于又把「没点就交回」洗成做完了。business_note 只说这一句，不抄视图里那段长 note。
        left = len(raw.get("must_visit") or ())
        return Envelope(True, PARTIAL, eff, rc, False,
                        f"结论还没到：这一屏还有 {left} 个没展开的入口（照 must_visit 接着点）" if left
                        else "结论还没到：这一屏还有没展开的入口（照 must_visit 接着点）")
    if kind in ("working", "queued"):
        return Envelope(True, IN_PROGRESS, eff, rc, False, "已派到手机上在做，这一轮不等结果")
    if kind == "done" and receipt is None:
        return Envelope(True, UNKNOWN, eff, rc, False, "手机只回了做完了，没有订单状态 / 所停页面 / 凭据：不能当成有据可查的结果")
    if kind == "done":
        return Envelope(True, SUCCEEDED, eff, rc, False, "")
    if kind == "not_done":
        return Envelope(True, FAILED, eff, rc, False, str(raw.get("answer") or raw.get("message") or "").strip() or "手机上没做成")
    return Envelope(True, IN_PROGRESS, eff, rc, False, "在等用户选 / 批 / 亲手做")


def normalize(tool: str, raw: Any) -> Envelope:
    """从工具原始回包算一次业务结论（纯函数）：按回包形状分派——命令结果看退出码 + 正文报错信号，
    设备 / 手机回包看 ok + result.outcome，phone.use 视图看 kind。已经盖过章的照章读（幂等）。"""
    if not isinstance(raw, dict):
        return failed_envelope("工具没有交回结构化结果", transport_ok=False)
    if "business_status" in raw and "effect" in raw:
        return _logged_stamp(raw)
    if "not_run" in raw:
        return Envelope(transport_ok=True, business_status=NOT_RUN, effect=effect(), receipt=None, retryable=False,
                        why=str(raw.get("error") or "代码拦下没有执行"))
    if _is_phone_view(raw):
        return _phone_view_envelope(raw)
    if _is_exec(raw, tool):
        return _exec_envelope(raw)
    if _is_node(raw):
        return _node_envelope(raw)
    if raw.get("outcome") == UNKNOWN or is_unknown(raw):
        return Envelope(transport_ok=False, business_status=UNKNOWN, effect=effect(), receipt=None, retryable=True,
                        why=str(raw.get("error") or "命令发出去没回结果"))
    if raw.get("error") or raw.get("ok") is False:
        return Envelope(transport_ok=True, business_status=FAILED, effect=effect(), receipt=_receipt_of(raw),
                        retryable=raw.get("ok") is not False, why=str(raw.get("error") or "").strip() or "没做成")
    return Envelope(transport_ok=True, business_status=SUCCEEDED, effect=effect(executed=True), receipt=_receipt_of(raw), retryable=True, why="")


def stamp(result: Any, env: Envelope) -> Any:
    """把信封写回工具结果顶层（模型与所有下游同一份）：不改原有键，只加 transport_ok / business_status / effect / receipt / retryable，
    有话要说时再加 business_note。不是 dict 的结果原样交回。
    唯一例外：结果自己写着 INCOMPLETE（phone.use 视图的收尾结论）时保留它 —— 信封的五键是权威，
    但这一句不是成败而是「结论还没到」，盖掉它等于把「屏上还有没展开的入口」洗成做完了。"""
    if not isinstance(result, dict):
        return result
    out = {**result, **env.fields()}
    if result.get("business_status") == INCOMPLETE:
        out["business_status"] = INCOMPLETE
    if env.receipt is None and isinstance(result.get("receipt"), dict):
        out["receipt"] = result["receipt"]  # 回包自己带的凭据不覆盖
    return out


def envelope(result: Any, *, tool: str = "", args: dict | None = None, side_effect: bool = False) -> Envelope:
    """normalize 的老写法（tool / args / side_effect 由调用点说明用途，判定只看回包本身）：两个名字并存，避免调用点到处改。"""
    return normalize(tool, result)


def seal(tool: str, raw: Any) -> Any:
    """工具结果的**唯一出口**（X2-04）：所有工具返回都先经 normalize 算一次业务结论，有话要说时把信封写回顶层。
    以前只有本地 exec（tools/exec/local.py）与手机工具（tools/phone）自己盖：Mac 节点的 exec 回包（exit 0 + 正文
    「connection failed」）在回合里读不到 business_status，被判成功。现在统一在 turn_tools 出口盖，命令 / 节点 / 手机
    三条路径同一个判据。成功且干净的老回包仍原样交回（Envelope.tells 为假时不加任何键），老调用点读到的没变。"""
    env = normalize(tool, raw)
    # exec 类工具即使「成功且干净」也必须带 effect：Evidence v5 的动作/停点轴要读 executed/steps/changed，
    # 不盖章就等于把「真跑过」记成没跑。
    force = str(tool).startswith(("exec.", "pam.exec"))
    return stamp(raw, env) if (env.tells or force) else raw


def with_effect(env: Envelope, **kw: Any) -> Envelope:
    """在已有信封上补 / 改 effect 的几项（exec 跑完才知道哪些文件被还原了这类）。"""
    return replace(env, effect={**env.effect, **effect(**{**{k: env.effect.get(k) for k in effect()}, **kw})})
