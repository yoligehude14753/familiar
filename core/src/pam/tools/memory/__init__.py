# memory 工具：检索、读原文、记下、关掉、解释一条记忆的来历。（X35 拆分，纯搬家）
from __future__ import annotations

from typing import TYPE_CHECKING

from ...base import design, locale as i18n
from ...guard.safety import iso_local
from ...base.textclip import tool_result_limits
from ...base import textread
from ...base.tool_api import Action, action_tool, as_list
from ...jobs import bg
from .. import ToolRegistry
from .._schema import INT, STR, STRS, USER_FACING

if TYPE_CHECKING:
    from ...app import App


async def memory_search(app, ctx, a):
    """M-SRC-12：条数、query 个数、片段长度读 policies/memory.toml [retrieval]。"""
    mp = design.policy("memory")
    qs = as_list(a.get("queries")) or as_list(a.get("query"))
    qs = [q for q in qs if isinstance(q, str) and q.strip()][: max(1, mp.get("retrieval.max_queries", 3))]
    # snippet / top_k 按当前模型窗口的召回预算一起收放（num_audit1：memory_recall_budget = clamp(W*0.03, 256, 4000)）；
    # 显式给了 top_k 就只按它重算片段长度，不把模型指定的条数改掉。
    raw_top = a.get("top_k")
    top_k = int(raw_top) if raw_top is not None and str(raw_top).strip() not in ("", "None") else None
    top_k, n = app.memory.recall_limits(top_k=top_k)
    hits = await bg.current().thread(app.memory.search_many, qs, top_k, kind="history_read", name="memory_search")
    return {"hits": [{**h, "text": h["text"][:n]} for h in hits]}


async def _memory_note(app, ctx, a):
    """companion design §3.2：同步写 claims 表，立刻能被检索和预取命中；只有 stored=True 才可以说“记住了”（agent-execution-contract §2.4）。
    先判依据（memory_source.note_evidence，MC1）：只有模型自己的说法（没有他的原话、没有本轮工具的真实输出）不记；
    明说“记住”（explicit）只认他自己的话。判不成立时把「哪句原文能当 quote」一起交回去——判定不放宽，但模型一次重试就能记对。"""
    from ...mem.memory import REJECTED, note_result
    from ...mem.memory_provenance import normalize_about
    from ...mem.memory_source import note_evidence

    try:
        normalize_about(a.get("about"))
    except ValueError:
        zh = i18n.effective(app) != "en"
        return note_result(REJECTED, "bad_about", reason="about 不认识" if zh else "unknown about",
                           error="about 只能是 self / other / unsure" if zh else "about must be self, other or unsure")

    text, quote, kind = str(a.get("text") or ""), str(a.get("quote") or ""), a.get("kind") or "fact"
    src, diag = note_evidence(app, ctx, text, quote, kind)
    if src is None:
        return _unsourced(app, diag)
    return await app.memory.note(text, kind=kind, quote=quote, valid_until=a.get("valid_until"),
                                 explicit=bool(a.get("explicit")) and src["basis"] == "user", target=a.get("target") or "memory", owed_by=a.get("owed_by"),
                                 sensitivity=a.get("sensitivity") or "normal", source_message_id=ctx.turn.get("input_id"),
                                 supersedes=a.get("supersedes"), about=a.get("about"), topic=a.get("topic"),
                                 basis=src["basis"], evidence=src["evidence"], turn_ref=src["turn_ref"])


def _unsourced(app, diag: dict) -> dict:
    """这条找不到依据：rejected（stored=False、ok=False），并给出为什么 + 能直接回填的原文候选。
    旧文案只说「他没这么说过」，正文里提到 Familiar 时更是连方向都没有——模型只好放弃，或干脆编一个 ref 圆回来。
    status 仍是历史取值 unsourced（历史提示词、评测按它认），新口径看 note_status / reason_code / stored。"""
    from ...mem.memory import REJECTED, note_result

    zh = i18n.effective(app) != "en"
    cands = diag.get("candidates") or []
    quote = cands[0]["span"] if cands else ""
    why = diag.get("why") or "no_turn_output"
    if cands:
        lead = ("这条正文说了 Familiar 做的事，他的话撑不起这部分。要记就带上他的原话：" if why == "self_claim" else
                "这条找不到依据——他说过的话里没有、这一轮的工具结果里也没有。要记就带上他的原话：") if zh else \
               ("This says what Familiar did; his words don't cover that. To keep it, pass his own words in quote: " if why == "self_claim" else
                "Nothing backs this up: not in what he said, not in this turn's tool output. To keep it, pass his own words in quote: ")
        error = f'{lead}quote="{quote}"'
        hint = ("带上这句原话重调一次 memory.note 就行，别跟他说“记住了”" if zh else
                "Call memory.note again with that quote; don't tell him it is remembered")
    else:
        error = ("没记：这条找不到依据——他没这么说过，这一轮的工具结果里也没有。要记就在 quote 里带上他的原话，或这一轮工具真实输出里的原文；"
                 "别跟他说“记住了”。") if zh else \
                ("Not saved: nothing backs this up — he never said it and no tool output this turn shows it. Put his own words or the exact tool "
                 "output in quote; don't tell him it's remembered.")
        hint = "先 search 看有没有对得上的原话；没有就不记，照实说没记住" if zh else "search first for words of his that fit; if none, don't record it and say so"
    return note_result(REJECTED, "no_evidence", reason=error, error=error, hint=hint, status_label="unsourced",
                       why=why, candidates=cands, quote_suggestion=quote)


def ref_warning(raw, why: str = "") -> dict:
    """不像 ref 的写法：一条 warning（code + 原文 + hint）。给 warning 而不是静默当成不存在——静默会教模型去猜 ref。"""
    return {"code": "ref_not_found", "ref": str(raw or "").strip(), **({"hint": why} if why else {})}


def norm_ref(raw: str) -> tuple[str, dict | None]:
    """ref 的写法归一：'[clm_x]' / '[[clm_x]]' / 'mem:clm_x' / 'claim:clm_x' / 'clm_x' → 'clm_x'；
    'MEMORY.md#L12'、'memory/2026-12-05.md#L3-L4'、日记路径原样交回；老库里不是 clm_ 开头的编号也照原样试（存在与否由记忆模块判，这里不猜）。
    认不出的（空的、一长串话）返回 ("", warning)：给 warning 不静默丢——每轮注入的记忆行是「- [{claim_id}] …」，模型照抄就带方括号，
    旧实现只有 close 剥方括号、get / explain 不剥，真实存在的条目被判「没找到」，模型只好自己拼一个 ref。"""
    from ...mem.memory import _claim_ref

    bare = _claim_ref(str(raw or "").strip())
    if not bare:
        return "", ref_warning(raw, "ref 是空的：先用 memory.search 拿一个")
    if len(bare) > 120:
        return "", ref_warning(raw, "ref 不像编号：记忆的 ref 只有三种——memory.search 结果里的 ref、MEMORY.md#L12 这类文件行号、clm_ 编号")
    return bare, None


def _ref_miss(ref: str, warn: dict | None = None) -> dict:
    """ref 归一了但没找到：rejected + reason_code，另外带上怎么拿到对的 ref。"""
    return {"ok": False, "status": "rejected", "reason_code": "ref_not_found", "ref": ref,
            "error": f"没找到 {ref}", "hint": "先 memory.search 拿 ref；每轮注入里的 [clm_x] 去掉方括号也能用",
            **({"warnings": [warn]} if warn else {})}


async def memory_close(app, ctx, a):
    """他说记着的某件事不用了、已经了结：把那几条关掉（memory_source.close：正文留着、记忆页「已撤回」里能恢复，不进遗忘围栏，不新记一条）。
    边界不在这里关（那是他不让提的事，走记忆页）；已经不在的照实报回去。
    claim_ids 走的和 get / explain 是同一个 norm_ref：「[clm_x]」「mem:clm_x」「clm_x」都认；认不出的不静默吞，进 warnings。"""
    from ...mem.memory_files import HIDDEN_STATUS
    from ...mem.memory_source import close

    ids, warnings, ordered = [], [], []
    for raw in as_list(a.get("claim_ids")):
        if not str(raw).strip():
            continue
        ref, warn = norm_ref(str(raw))
        ordered.append((ref, warn, str(raw).strip()))
        if warn:
            warnings.append(warn)
        if ref and ref not in ids:
            ids.append(ref)
    rows = {r["claim_id"]: r for r in app.db.all(f"SELECT claim_id, kind, status FROM memory_claims WHERE claim_id IN ({','.join('?' * len(ids))})", tuple(ids))} if ids else {}
    ok = [i for i in dict.fromkeys(ids) if i in rows and rows[i]["status"] not in HIDDEN_STATUS and rows[i]["kind"] != "boundary"]
    skipped = list(dict.fromkeys(raw if not ref else ref for ref, _, raw in ordered if not ref or ref not in ok))  # 照他给的顺序报没关成的
    warnings += [ref_warning(ref, "记忆里没有这个编号（可能是拼出来的）：claim_ids 填检索或预取结果里方括号中的 clm_ 编号")
                 for ref in dict.fromkeys(ids) if ref not in rows]  # 编出来的编号给 warning，不当成「已经关了」静默吞掉
    from ...mem import memory_ops

    n = await memory_ops.run(app, close, app, ok) if ok else 0  # 同记忆页撤回：等版本库提交、重建索引，不占事件循环
    out = {"ok": n > 0, "closed": n}
    if skipped:
        zh = i18n.effective(app) != "en"
        out["skipped"] = skipped
        out["note"] = ("这几条没关：编号不对、已经不在记着的里面，或者是边界（边界请他在记忆页里改）。没关成的别说成关了。" if zh else
                       "These were not closed: wrong id, no longer kept, or a boundary (he changes boundaries on the Memory page). Don't say they were closed.")
    if warnings:
        out["warnings"] = warnings
    return out


async def _memory_get(app, ctx, a):
    ref, warn = norm_ref(a.get("ref"))
    found = app.memory.read(ref) if ref else None
    if not found:
        return _ref_miss(ref or str(a.get("ref") or "").strip(), warn)
    if found["kind"] != "file":
        return {"ref": ref, "text": found["text"]}
    path, first_line = found["path"], found["first_line"] or 1
    max_lines = tool_result_limits()["max_lines"]
    limit = max(1, found["last_line"] - first_line + 1) if found["last_line"] else max_lines
    page = textread.read_lines(found["text"], first_line, limit)
    content = page.pop("content")
    next_ref = None
    if (offset := page["next_offset"]) is not None and offset <= page["total_lines"]:
        end = min(page["total_lines"], offset + min(limit, max_lines) - 1)
        next_ref = f"{path}#L{offset}-L{end}"
        page["note"] = page["note"].replace(f"用 offset={offset} 接着读", f"用 memory.get（ref={next_ref}）接着读")
    return {"ref": ref, "text": content, **page, "next_ref": next_ref}


async def _memory_explain(app: "App", ctx, a):
    """一条记忆从哪来、被什么取代（H1）。ref 可以是 claim id（带不带 [ ] / mem: 前缀都认）、MEMORY.md#L<行>、日记路径或检索结果 ref。"""
    from ...mem.memory import display_brand

    ref, warn = norm_ref(a.get("ref"))
    if not ref:
        return _ref_miss(str(a.get("ref") or "").strip(), warn)
    c = app.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (ref,))
    if c:
        if not app.memory.visible_claims([c]):
            return _ref_miss(ref, warn)
        # 遇到不可见的旧条即停止，不能沿它继续找更早的原文。
        chain, cur, seen = [], c, {ref}
        while (prev := cur.get("supersedes_claim_id")) and prev not in seen:
            seen.add(prev)
            cur = app.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (prev,))
            if not cur or not app.memory.visible_claims([cur]):
                break
            chain.append({"claim_id": cur["claim_id"], "text": display_brand(cur["text"]), "status": cur["status"]})
        successors = app.db.all("SELECT claim_id, text, status, source, quote FROM memory_claims WHERE supersedes_claim_id=?", (ref,))
        later = [{"claim_id": row["claim_id"], "text": display_brand(row["text"]), "status": row["status"]}
                 for row in app.memory.visible_claims(successors) if row["claim_id"] not in seen]
        return {"claim_id": ref, "kind": c["kind"], "text": display_brand(c["text"]), "status": c["status"], "source": c["source"], "quote": display_brand(c["quote"]),
                "run_id": c["run_id"], "recorded_at": iso_local(app, c["created_at"]),
                "replaces": chain, "replaced_by": later}
    found = app.memory.read(ref)
    text = app.memory.get(ref) or ""
    if not found or not text:
        return _ref_miss(ref, warn)
    recent = app.db.all("SELECT claim_id, kind, text, source, quote, status FROM memory_claims ORDER BY created_at DESC LIMIT 200")
    near = [{**x, "text": shown, "quote": display_brand(x["quote"])} for x in app.memory.visible_claims(recent)
            if _overlap(shown := display_brand(x["text"]), text) >= 0.3][:5]
    path = found["path"]
    hist: list[str] = []
    if path and app.ws.has_git():
        from ...mem.forget_block import rules, term_hit

        app.ws.flush()
        blocked, exclude = rules(app.db)
        history = app.ws._git("log", "-5", "--format=%h %ad %s", "--date=short", "--", path, check=False).stdout.splitlines()
        hist = [display_brand(line) for line in history if not term_hit(line, blocked, exclude)]
    return {"ref": ref, "text": text[:2000], "supporting_claims": near, "file_history": hist,
            "note": "supporting_claims 是记忆整理时抽出、带原话出处的条目；file_history 是这个文件最近的改动记录。"}


def _overlap(a: str, b: str) -> float:
    from ...feeds.ideas import trigrams

    x, y = trigrams(a), trigrams(b)
    return len(x & y) / max(1, len(x)) if x and y else 0.0


def register(reg: ToolRegistry) -> None:
    T = reg.register
    U = USER_FACING
    # T24 memory
    from ...mem.memory import NOTE_KINDS

    T(action_tool("memory", "长期记忆：检索、读原文、记下新的事、关掉不用再记着的事、解释一条记忆的来历。", {
        "search": Action(memory_search, {"queries": STRS, "top_k": INT}, ["queries"],
                         "检索长期记忆（MEMORY.md、近期日记、人物页、刚记下和待整理的条目、主聊天和旁聊的匹配片段）。queries 给 2–3 个不同说法：一个贴近用户原话，"
                         "一个用另一种语言，标识符单独一条；用正文里会出现的名词（机构、金额、单号、日期），同一件事给 2–3 个说法，别用问句。结果可能落后于刚写的文件。"
                         "结果里 kind=item 的是当时看到 / 读到的原始观察（截图、通知、文件），没有条目那种日期与来源；带 status=superseded / expired 的是"
                         "被取代或已过期的旧说法，别当现状，按同一条的 replaced_by 说"),
        "get": Action(_memory_get, {"ref": STR}, ["ref"], "按出处读记忆原文：ref 可以是检索结果的 ref、日记路径 memory/YYYY-MM-DD.md 或 claim id；文件用 #L起-L止 按连续整行分页，按 next_ref 续读。结果超单条上限会报错，需缩小范围"),
        "note": Action(_memory_note, {"text": STR, "kind": {"type": "string", "enum": NOTE_KINDS}, "quote": STR, "valid_until": STR, "explicit": {"type": "boolean"},
                                      "supersedes": STR, "owed_by": {"type": "string", "enum": ["familiar", "user"]}, "target": {"type": "string", "enum": ["memory", "user"]},
                                      "about": {"type": "string", "enum": ["self", "other", "unsure"]}, "topic": STR,
                                      "sensitivity": {"type": "string", "enum": ["normal", "sensitive"]}}, ["text", "kind"],
                       "记下一条关于用户的事（写进记忆，立刻能被检索到；整理管线稍后并进长期记忆）。text：一句第三人称短陈述；quote：用户原话；"
                       "kind：fact/preference/event/state/commitment/boundary/person/correction/action（action=你替他做成的事或他确认的结果，要有工具结果或他的确认）；"
                       "about：这句话说的是谁（self=他本人，other=别人/别人给的，unsure=不确定；决定来源分级）；topic：这件事的主题词（如 酒店预订，也进检索入口）；"
                       "会过期的近况和带日期的事给 valid_until（YYYY-MM-DD）；用户明确说“记住”时 explicit=true；commitment 填 owed_by（familiar=你答应的，user=他要做的）；"
                       "名字、称呼、时区 target=user。事情变了、被纠正时 kind=correction，supersedes 填检索或预取结果里旧条方括号中的 clm_ 编号。"
                       "返回只有三态：stored=true 才算记住（可以对他说记住了）；skipped（stored=false）是明确没记——测试对话、测试内容、磁盘不够；"
                       "rejected（stored=false，带 error）是判定不成立——找不到依据、像密钥、空文本。skipped 和 rejected 都照实说没记，别说成记住了", audiences=U),
        "close": Action(memory_close, {"claim_ids": STRS}, ["claim_ids"],
                        "他说记着的某件事不用了、不办了、已经了结：把那几条关掉，不另记一条。claim_ids 填检索或预取结果里方括号中的 clm_ 编号，没有编号先 search。"
                        "关掉的不再被想起，他能在记忆页的「已撤回」里恢复；他要彻底忘掉的走 forget。返回 closed 是关掉的条数，0 就照实说没关成", audiences=U),
        "explain": Action(_memory_explain, {"ref": STR}, ["ref"],
                          "解释一条记忆从哪来、被什么取代：ref 给 claim id、MEMORY.md#L<行号>、日记路径或检索结果 ref。用户问\"你怎么知道的\"或要核对、纠正记忆时用"),
    }, resident=True, no_consequence=True, read_only=("search", "get", "explain"), approval="never"))
