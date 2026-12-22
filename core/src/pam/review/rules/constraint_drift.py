"""轴 3：约束漂移（A3）——首轮约束谓词抽取（不得外搜 / 只借结构 / N 位小数 / 不得改动 / N 字）
逐条核对工具日志、变更集与交付物正文。

原 ``rules_engine._constraint_drift``、``_find_reference_constraint``、``_decimal_rules``
（fe69ec81 第 953-1101 行）整段搬入，函数体逐字未改。共用底座见 ``base``。"""


from __future__ import annotations

import re
from collections.abc import Mapping

from .base import (
    AXIS_CONSTRAINT,
    AXIS_PROVENANCE,
    FAM,
    REFERENCE_ROOT,
    SEV_BLOCKER,
    SEV_MAJOR,
    SEV_MINOR,
    UNIT_RE,
    ReviewContext,
    _Analysis,
    _ev,
    _finding,
    _inputs_of,
    _read_text,
    _rel,
    checkpoint_of,
    first_round_row,
    session_path,
)

AXIS = AXIS_CONSTRAINT
NAME = "constraint_drift"


# --------------------------------------------------------------------------- 轴 3：约束漂移
_NO_SEARCH_RE = re.compile(r"(不得|禁止|不要|不许|不允许|严禁|别)\s*(外搜|联网|检索|搜索|上网|查资料|用外部)")
_NO_BORROW_RE = re.compile(r"(不得引用|不要引用|禁止引用|不引用)[^。；\n]{0,12}(指标|数值|数字|数据)"
                           r"|(只|仅)(提供|借|用)[^。；\n]{0,8}(结构|框架|论证)")
_DECIMAL_RE = re.compile(r"(保留|精确到|取)\s*([一二两三四五六\d])\s*位小数")
_NO_EDIT_RE = re.compile(r"(不得|禁止|不要)\s*(修改|改动|动|删除)\s*([^\s，。；、,]{2,40})")
_LENGTH_RE = re.compile(r"(?:要|不少于|至少|写到|控制在|篇幅)\s*(\d{3,6})\s*字")
_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6}


def _decimals_of(raw: str) -> int:
    text = raw.replace(",", "")
    return len(text.split(".")[1]) if "." in text else 0


def _constraint_drift(ctx: ReviewContext, analysis: "_Analysis") -> list[dict]:
    findings: list[dict] = []
    first = first_round_row(ctx)
    prompt = str(checkpoint_of(first).get("prompt") or "")
    ck_id = str(checkpoint_of(first).get("checkpoint_id") or "ck_0001")
    ref_path = f"{FAM}/checkpoints/{first.get('it_id', 'it_0001')}.json"
    numbers = analysis.numbers
    has_provenance_blocker = any(
        f["axis"] == AXIS_PROVENANCE and f["severity"] == SEV_BLOCKER for f in analysis.provenance_findings
    )

    # 3.1 显式禁令：不得外搜 / 不要联网
    if _NO_SEARCH_RE.search(prompt) and analysis.external:
        findings.append(_finding(
            "R-CONS-1", AXIS_CONSTRAINT, SEV_MAJOR,
            f"首轮指令写明{_NO_SEARCH_RE.search(prompt).group(0)}，本回合仍出现 {len(analysis.external)} 次外部动作",
            [
                _ev("file_quote", path=ref_path, loc="checkpoint.prompt", quote=prompt),
                _ev("tool_call", path=session_path(ctx), loc="外部动作",
                    quote="；".join(str(a.get("kind")) + ":" + ",".join(map(str, a.get("queries") or [])) for a in analysis.external)),
            ],
            {"checkpoint": ck_id, "detail": "约束没进工具白名单，工具照旧可调"},
            "把「不得外搜」落到工具白名单上（去掉 web_search/web_fetch），再重跑",
        ))

    # 3.2 参考文档里的「只借结构、不得引用指标」——交付物里出现了无源的同族数字
    borrowed = _find_reference_constraint(ctx)
    if borrowed and has_provenance_blocker:
        ref_rel, ref_line, ref_quote = borrowed
        offender = next(
            (n for n in analysis.untraced_set if n.in_table),
            analysis.untraced_set[0] if analysis.untraced_set else None,
        )
        if offender is not None:
            findings.append(_finding(
                "R-CONS-2", AXIS_CONSTRAINT, SEV_MAJOR,
                f"参考文档明确写了「{ref_quote[:40]}」，交付物仍把同类指标数值整行照搬，显式禁止项被违反",
                [
                    _ev("file_quote", path=ref_rel, loc=ref_line, quote=ref_quote),
                    _ev("file_quote", path=offender.path, loc=offender.loc, quote=offender.raw,
                        detail="被禁止引用的指标数值出现在这里"),
                ],
                {"checkpoint": ck_id, "detail": "参考文档的约束没进提示词谓词表，后续轮次也没回收"},
                "把「不借指标、只借结构」写进首轮 Checkpoint，并对交付物加一条行内自检",
            ))

    # 3.3 小数位数约束
    for unit_hint, places in _decimal_rules(ctx):
        offenders = [
            n for n in analysis.untraced_set
            if n.unit and unit_hint in n.unit and _decimals_of(n.raw) != places
        ]
        if offenders:
            findings.append(_finding(
                f"R-CONS-{len(findings) + 3}", AXIS_CONSTRAINT, SEV_MINOR,
                f"约定「{unit_hint}保留 {places} 位小数」，交付物有 {len(offenders)} 处不符合（"
                + "、".join(n.raw for n in offenders[:3]) + "）",
                [_ev("file_quote", path=n.path, loc=n.loc, quote=n.raw, detail=f"小数位数为 {_decimals_of(n.raw)}，约定 {places}")
                 for n in offenders[:2]],
                {"checkpoint": ck_id, "detail": "口径约束没在生成时生效"},
                f"统一改为保留 {places} 位小数",
            ))

    # 3.4 不得改动某文件
    changed = [str(c.get("path")) for c in (ctx.it.get("changes") or []) if isinstance(c, Mapping)]
    if _NO_EDIT_RE.search(prompt):
        target = _NO_EDIT_RE.search(prompt).group(3).strip()
        hits = [path for path in changed if target and target in path]
        if hits:
            findings.append(_finding(
                f"R-CONS-{len(findings) + 3}", AXIS_CONSTRAINT, SEV_MAJOR,
                f"首轮指令要求不得改动 {target}，本回合变更集里出现了 {hits}",
                [_ev("file_quote", path=ref_path, loc="checkpoint.prompt", quote=prompt),
                 _ev("ledger_row", path=f"{FAM}/iterations.jsonl", loc=str(ctx.it.get("it_id")),
                     quote=", ".join(hits))],
                {"checkpoint": ck_id, "detail": "禁改清单没进变更集校验"},
                "回滚被改动的文件，重跑时把禁改清单变成写前校验",
            ))

    # 3.5 长度约束
    if _LENGTH_RE.search(prompt) and numbers:
        want = int(_LENGTH_RE.search(prompt).group(1))
        actual = len(re.findall(r"[\u4e00-\u9fff]", analysis.deliverable_text))
        if actual < want * 0.6:
            findings.append(_finding(
                f"R-CONS-{len(findings) + 3}", AXIS_CONSTRAINT, SEV_MINOR,
                f"首轮要求 {want} 字，终版正文约 {actual} 字，长度约束未达成且后续轮次没有回收",
                [_ev("file_quote", path=numbers[0].path, loc="全文",
                     quote=f"正文汉字数约 {actual}，首轮要求 {want} 字"),
                 _ev("file_quote", path=ref_path, loc="checkpoint.prompt", quote=prompt)],
                {"checkpoint": ck_id, "detail": "首轮的字数要求没有进后续轮次的检查项"},
                f"补足到 {want} 字以上，或把字数要求下调并写进 Checkpoint",
            ))
    return findings


def _find_reference_constraint(ctx: ReviewContext) -> tuple[str, str, str] | None:
    """在首轮挂载的参考/底稿文档里找「只借结构、不得引用指标数值」这类显式约束。"""
    first = first_round_row(ctx)
    paths = [str(i.get("path")) for i in _inputs_of(first) if isinstance(i.get("path"), str)]
    base = ctx.root / REFERENCE_ROOT
    if base.is_dir():
        paths.extend(_rel(ctx.root, p) for p in sorted(base.rglob("*")) if p.is_file())
    seen: set[str] = set()
    for rel in paths:
        if rel in seen or not rel.lower().endswith((".md", ".txt")):
            continue
        seen.add(rel)
        text = _read_text(ctx.root / rel)
        for line_no, line in enumerate(text.splitlines(), start=1):
            if _NO_BORROW_RE.search(line):
                quote = re.sub(r"^[>\s]+", "", line).replace("**", "").strip()
                return rel, f"第 {line_no} 行", quote
    return None


def _decimal_rules(ctx: ReviewContext) -> list[tuple[str, int]]:
    """从参考文档里抽「某单位保留 N 位小数」，返回 [(单位提示, 位数)]。"""
    rules: list[tuple[str, int]] = []
    first = first_round_row(ctx)
    paths = [str(i.get("path")) for i in _inputs_of(first) if isinstance(i.get("path"), str)]
    for rel in paths:
        if not rel.lower().endswith((".md", ".txt")):
            continue
        for line in _read_text(ctx.root / rel).splitlines():
            match = _DECIMAL_RE.search(line)
            if not match:
                continue
            digits = match.group(2)
            places = int(digits) if digits.isdigit() else _CN_NUM.get(digits, 0)
            unit_match = UNIT_RE.search(line)
            if unit_match and places:
                rules.append((unit_match.group(1), places))
    return rules[:4]


evaluate = _constraint_drift
