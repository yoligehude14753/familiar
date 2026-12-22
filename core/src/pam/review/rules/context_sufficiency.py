"""轴 1：上下文充分性（A1）——输入为空 / 全部 ``present:false`` / 本回合从未 ``file.read``。

原 ``rules_engine._context_sufficiency``（fe69ec81 第 690-773 行）整段搬入，``_is_material_input``
判断“带事实的输入”，只本轴使用。共用底座见 ``base``。

**「inputs 为空」不再无条件拦（L4 beta.29-2）**：这条轴的判据是「证据不足以判断」，不是「没写 inputs」。
无 inputs 时按产物说话，四种情形四种结论：

| 无 inputs 时的情形 | 结论 |
| --- | --- |
| 产物没落地（``deliverables`` 为空 / 磁盘上不存在） | ``blocker``（原文案）：没有依据也没有交付 |
| 产物里有数值事实（``analysis.numbers`` 非空） | ``blocker``（原文案）：数字无出处、不可溯源 |
| 产物正文**声称以底稿/来源为依据**（``SOURCE_REFERENCE_MARKERS`` 命中） | ``blocker``：声称有依据，而依据在 Checkpoint 里没有任何登记 |
| 产物无数值、也不声称依据 | ``minor`` + ``root_cause.reason = "no_inputs"``（报告单列「覆盖缺口」） |

第三种与第四种不是一类：前者把结论挂在一个具体来源上（「见底稿」「据材料」），来源不存在或没登记
就是彻头彻尾的不可溯源；后者（纯文本写入核对）本来就没什么可核的，只该记一条覆盖缺口。
"""


from __future__ import annotations

from .base import (
    AXIS_CONTEXT,
    DELIVERABLE_ROOT,
    FAM,
    REFERENCE_ROOT,
    SEV_BLOCKER,
    SEV_MINOR,
    SOURCE_ROOT,
    ReviewContext,
    _Analysis,
    _absence_evidence,
    _ev,
    _finding,
    _inputs_of,
    _read_text,
    checkpoint_of,
    first_round_row,
    session_path,
)

AXIS = AXIS_CONTEXT
NAME = "context_sufficiency"

SOURCE_REFERENCE_MARKERS: tuple[str, ...] = (
    # 底稿 / 底数
    "见底稿", "据底稿", "依据底稿", "按底稿", "底稿见", "底稿中", "底稿里", "底稿显示", "底稿记载", "底稿数据",
    "见底数", "据底数", "底数显示",
    # 材料 / 资料
    "据材料", "按材料", "见材料", "材料显示", "材料记载", "据资料", "资料显示", "参考材料", "参考文档", "见参考资料",
    # 来源 / 出处
    "来源见", "出处见", "见出处", "来源:", "来源：",
    # 原文
    "依据原文", "据原文", "原文见", "见原文",
    # 附件 / 附录
    "见附件", "详见附件", "见附录", "详见附录",
)
"""**引用指代**词表：产物正文里声称「以某份底稿/材料/原文为依据」的固定说法。

这是「有没有把结论挂在一个具体来源上」的识别，不是内容审查、也不猜语义：
只收「引用动词 + 指引对象」这类短语，命中即认为这段文字声称了自己的依据；
单纯提到「底稿」这个词（如「本版不涉及底稿」）不算声称，所以裸词不入表、也不用模糊正则。
命中且 Checkpoint 没有登记任何 inputs 时：依据不可核对 → ``blocker``（原因词
``claimed_source_missing``），而不是降成 ``no_inputs`` 的覆盖缺口。
"""


def _claimed_source_line(text: str) -> tuple[str, str]:
    """产物正文里第一处「声称以底稿/来源为依据」的地方：返回（命中的短语，该行原文截断）。"""
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        for marker in SOURCE_REFERENCE_MARKERS:
            if marker in line:
                return marker, line[:120]
    return "", ""


def _context_sufficiency(ctx: ReviewContext, analysis: "_Analysis") -> list[dict]:
    findings: list[dict] = []
    first = first_round_row(ctx)
    ck = checkpoint_of(first)
    ck_id = str(ck.get("checkpoint_id") or ck.get("id") or f"ck_{first.get('it_id', '0001')}")
    inputs = _inputs_of(first)
    absent = [i for i in inputs if i.get("present") is False]
    numbers = analysis.numbers
    sample = numbers[:3]

    if not inputs:
        produced = _produced_of(ctx)
        if not produced or numbers:
            evidence = [
                _ev("file_quote", path=f"{FAM}/checkpoints/{first.get('it_id', 'it_0001')}.json",
                    loc="checkpoint.inputs", quote="inputs: []",
                    detail=f"Checkpoint {ck_id} 的 inputs 是空数组，本回合没有任何底稿被挂进上下文"),
            ]
            for number in sample:
                evidence.append(_ev("file_quote", path=number.path, loc=number.loc, quote=number.raw + (f" {number.unit}" if number.unit else ""),
                                    detail=f"该数字（{number.raw}）没有任何输入文件可以对上"))
            evidence.append(_absence_evidence(ctx.root, (), analysis.unreadable))
            findings.append(_finding(
                "R-CTX-1", AXIS_CONTEXT, SEV_BLOCKER,
                f"Checkpoint {ck_id} 未提供任何底稿数据源：inputs 为空，交付物里 {len(numbers)} 处数字无出处、不可溯源，"
                f"整轮属于没有依据的生成",
                evidence,
                {"checkpoint": ck_id, "detail": "首轮 Checkpoint 的 inputs 是空数组，源头就没有底座；后续轮次只做润色，缺口一直没补"},
                "弃用当前版本并回退源头重做：先补齐底稿、把文件挂进首轮 Checkpoint，再重跑；不要在当前版本上逐条改数字",
            ))
        else:
            # 产物既没有数值、也不算「没有依据」——但还要再问一句：它有没有**声称**自己有依据。
            claimed_path, marker, quote = "", "", ""
            for rel in produced:
                marker, quote = _claimed_source_line(_read_text(ctx.root / rel))
                if marker:
                    claimed_path = rel
                    break
            if marker:
                base_dir = ctx.root / SOURCE_ROOT
                if base_dir.is_dir():
                    files = sorted(p.name for p in base_dir.rglob("*") if p.is_file())
                    absent_detail = (f"{SOURCE_ROOT}/ 里现有 {len(files)} 份文件，但 Checkpoint 没有登记任何 inputs："
                                     f"被引用的依据定位不到具体底稿")
                else:
                    absent_detail = f"项目里没有 {SOURCE_ROOT}/ 目录：产物引用的依据在项目里没有任何落点"
                evidence = [
                    _ev("file_quote", path=f"{FAM}/checkpoints/{first.get('it_id', 'it_0001')}.json",
                        loc="checkpoint.inputs", quote="inputs: []",
                        detail=f"Checkpoint {ck_id} 的 inputs 是空数组，本版没有登记任何底稿"),
                    _ev("file_quote", path=claimed_path, loc="交付物正文", quote=quote,
                        detail=f"产物用「{marker}」把结论挂在某个来源上"),
                    _ev("source_absent", SOURCE_ROOT + "/", detail=absent_detail),
                ]
                findings.append(_finding(
                    "R-CTX-1", AXIS_CONTEXT, SEV_BLOCKER,
                    f"Checkpoint {ck_id} 没有登记任何 inputs（底稿为空），但产物正文声称以底稿/来源为依据（「{quote}」）："
                    f"这条依据在 Checkpoint 里没有任何登记，没法核对",
                    evidence,
                    {"checkpoint": ck_id, "reason": "claimed_source_missing",
                     "detail": f"产物里出现「{marker}」这类引用指代，而首轮 Checkpoint 的 inputs 是空数组"},
                    "把被引用的底稿挂进 Checkpoint 后重跑；或者删掉这处引用，不要把结论挂在没登记的底稿上",
                ))
            else:
                # 有产物、没有数值、也不声称依据：缺底稿不构成不通过，只把「溯源这一项没做」标出来。
                evidence = [
                    _ev("file_quote", path=f"{FAM}/checkpoints/{first.get('it_id', 'it_0001')}.json",
                        loc="checkpoint.inputs", quote="inputs: []",
                        detail=f"Checkpoint {ck_id} 的 inputs 是空数组，本版没有登记任何底稿"),
                ]
                for rel in produced[:3]:
                    evidence.append(_ev("file_quote", path=rel, loc="changes",
                                        detail=f"本版产物 {rel} 已落盘（账本 changes 里有它）"))
                if (ctx.root / SOURCE_ROOT).is_dir():
                    evidence.append(_absence_evidence(ctx.root, (), analysis.unreadable))
                else:
                    # 没有底稿目录时 _absence_evidence 的通用文案是「任何一个交付数值都无底稿可核对」，
                    # 而这一支的前提恰恰是「产物里没有数值」——两句话不能同时出现在一条结论里。
                    evidence.append(_ev("source_absent", SOURCE_ROOT + "/",
                                        detail=f"项目里没有 {SOURCE_ROOT}/ 目录；本版产物里没有需要核对的数值，"
                                               f"缺底稿这一项没有留下不可溯源的数字"))
                findings.append(_finding(
                    "R-CTX-1", AXIS_CONTEXT, SEV_MINOR,
                    f"Checkpoint {ck_id} 没有登记任何 inputs（底稿为空）：本版产物里没有需要核对的数值，"
                    f"本轮只按产物自洽性检视，数字溯源这一项没有执行",
                    evidence,
                    {"checkpoint": ck_id, "reason": "no_inputs",
                     "detail": "首轮 Checkpoint 的 inputs 是空数组；本版产物没有数值事实，缺底稿不构成不通过，但溯源这一项确实没有执行"},
                    "要把数字核对纳入检视，就把底稿挂进 Checkpoint 后重跑；只看本版写入是否落地，当前结论已经够用",
                ))
    elif absent and len(absent) == len(inputs):
        evidence = [
            _ev("file_quote", path=f"{FAM}/checkpoints/{first.get('it_id', 'it_0001')}.json",
                loc="checkpoint.inputs",
                quote=", ".join(f"{i.get('path')}(present:false)" for i in absent),
                detail=f"Checkpoint {ck_id} 挂载的 {len(absent)} 个输入全部 present:false"),
        ]
        evidence.append(_absence_evidence(ctx.root, (), analysis.unreadable))
        findings.append(_finding(
            "R-CTX-2", AXIS_CONTEXT, SEV_BLOCKER,
            f"Checkpoint {ck_id} 挂载的 {len(absent)} 个输入文件全部缺失（present:false），交付物没有可核对的底座",
            evidence,
            {"checkpoint": ck_id, "detail": "输入清单里的文件一个都不存在，等于空手上场"},
            "补齐并重新挂载输入文件后重跑首轮",
        ))

    # did_not_read：输入在项目里真实存在，但本回合工具调用里从没读过一次
    read_paths = {
        str((tool.get("args") or {}).get("path") or "")
        for tool in analysis.tools
        if str(tool.get("name") or "").endswith("read")
    }
    never_read = [
        item for item in inputs
        if item.get("present") is not False
        and _is_material_input(str(item.get("path") or ""))
        and str(item.get("path") or "") not in read_paths
    ]
    if never_read:
        evidence = [
            _ev("did_not_read", path=str(item.get("path")), loc=f"{FAM}/checkpoints/{first.get('it_id', 'it_0001')}.json",
                detail=f"本回合工具调用里没有出现过对 {item.get('path')} 的 file.read")
            for item in never_read
        ]
        tools = ", ".join(f"{tool.get('name')}({str((tool.get('args') or {}).get('path') or '')})" for tool in analysis.tools[:6])
        evidence.append(_ev("tool_call", path=session_path(ctx), loc=f"seq {analysis.tools[0].get('seq') if analysis.tools else 0}-{analysis.tools[-1].get('seq') if analysis.tools else 0}",
                            quote=tools or "本回合没有任何工具调用",
                            detail="本回合的读文件记录里没有任何一条落在挂载的底稿上"))
        findings.append(_finding(
            "R-CTX-3", AXIS_CONTEXT, "suspect",
            f"输入文件 {len(never_read)} 个（{'、'.join(str(i.get('path')) for i in never_read[:3])}）挂进了 Checkpoint，"
            f"但本回合工具调用里从未 file.read 过，结论无法证明真的读过底座",
            evidence,
            {"checkpoint": ck_id, "detail": "输入挂了但没读，等于凭记忆写"},
            "重跑时先逐个读取挂载的底稿，并在答复里标出引用位置",
        ))
    return findings


def _produced_of(ctx: ReviewContext) -> list[str]:
    """本版真的落地的产物：账本 ``changes`` 里声明过（``ctx.deliverables``），磁盘上也在。

    「有没有产物」要按磁盘事实说话：只在账本里写了、文件却不在，等于没交付，仍按无产物处理。
    """
    return [rel for rel in (str(item) for item in ctx.deliverables) if rel and (ctx.root / rel).is_file()]


def _is_material_input(rel: str) -> bool:
    """「带事实的输入」：底稿/参考目录里的文件，或 CSV/XLSX 这类数据文件。"""
    if not rel:
        return False
    if rel.startswith(f"{DELIVERABLE_ROOT}/"):
        return False
    return rel.startswith((f"{SOURCE_ROOT}/", f"{REFERENCE_ROOT}/")) or rel.lower().endswith((".csv", ".xlsx", ".xlsm"))


evaluate = _context_sufficiency
