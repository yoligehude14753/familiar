"""四轴编排（Review §2.5 · FIX-07）。

职责只有三件：按固定轴序把四条轴跑一遍、把溯源轴结果回填给后面的轴、按 id 去重。

**排序不在这里**：拆包前的 ``run_rules`` 是「轴序拼接 + 过滤空值」，没有任何排序；
严重度排序由通道 3 ``pam.review.report.build_review`` 统一做（``_sort_key`` + ``merged.sort``）。
在通道 1 提前排序会改变 ``R-*`` 序列与 review.json 的 F1..Fn 编号，等于改检视输出语义，
所以 ``run_rules`` 保持轴序；``sort_by_severity`` 只作为显式入口给需要的人用。

``_analyse`` 逐字搬自原 ``rules_engine._analyse``（fe69ec81 第 1421-1461 行）。
"""


from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from .base import (
    AXIS_CONSTRAINT,
    AXIS_CONTEXT,
    AXIS_PROVENANCE,
    AXIS_WORKAROUND,
    SEV_BLOCKER,
    SEV_MAJOR,
    SEV_MINOR,
    SOURCE_ROOT,
    AuditRule,
    Number,
    ReviewContext,
    _Analysis,
    _inputs_of,
    _read_text,
    checkpoint_of,
    first_round_row,
    session_tools,
)
from .constraint_drift import _constraint_drift
from .context_sufficiency import _context_sufficiency
from .data_provenance import (
    _data_provenance,
    _match_fact,
    derive_facts,
    extract_numbers,
    load_source_facts,
)
from .workaround_detection import _workaround_detection


def _analyse(ctx: ReviewContext) -> _Analysis:
    root = ctx.root
    deliverables = [str(p) for p in ctx.deliverables]
    texts: dict[str, str] = {}
    for rel in deliverables:
        path = root / rel
        if path.is_file():
            texts[rel] = _read_text(path)
    numbers: list[Number] = []
    for rel, text in texts.items():
        numbers.extend(extract_numbers(text, rel))

    raw_facts, unreadable = load_source_facts(root)
    facts = list(raw_facts)
    if raw_facts:
        facts.extend(derive_facts(raw_facts))

    untraced: list[Number] = [n for n in numbers if _match_fact(n, facts) is None]
    external = list(ctx.external_actions) if ctx.external_actions else list(checkpoint_of(ctx.it).get("external_actions") or [])
    actions = [dict(a) for a in external if isinstance(a, Mapping)]
    unauthorized = [a for a in actions if a.get("authorized") is False]
    first = first_round_row(ctx)
    inputs = _inputs_of(first)
    columns = sorted({fact.indicator for fact in raw_facts if fact.indicator})
    return _Analysis(
        ctx=ctx,
        root=root,
        numbers=numbers,
        facts=facts,
        raw_facts=raw_facts,
        untraced_set=untraced,
        source_base=bool(raw_facts),
        source_present=(root / SOURCE_ROOT).is_dir(),
        inputs_empty=not inputs,
        unauthorized=unauthorized,
        external=actions,
        tools=session_tools(ctx.session),
        columns=columns,
        deliverable_text="\n".join(texts.values()),
        unreadable=unreadable,
    )


# --------------------------------------------------------------------------- 编排
# 轴序固定：上下文 → 溯源 → 约束 → 代码绕过。与拆包前 run_rules 的拼接顺序一致。
SEVERITY_RANK: dict[str, int] = {SEV_BLOCKER: 0, SEV_MAJOR: 1, SEV_MINOR: 2}
AXIS_RANK: dict[str, int] = {
    AXIS_CONTEXT: 0, AXIS_PROVENANCE: 1, AXIS_CONSTRAINT: 2, AXIS_WORKAROUND: 3,
}


@dataclass(frozen=True)
class AxisRule:
    """一条轴的注册项：名字、轴标签、纯函数入口（结构化满足 ``base.AuditRule``）。"""

    name: str
    axis: str
    run: Callable[[ReviewContext, _Analysis], list[dict]]

    def __call__(self, ctx: ReviewContext, analysis: _Analysis) -> list[dict]:
        return self.run(ctx, analysis)


AXIS_RULES: tuple[AxisRule, ...] = (
    AxisRule("context_sufficiency", AXIS_CONTEXT, _context_sufficiency),
    AxisRule("data_provenance", AXIS_PROVENANCE, _data_provenance),
    AxisRule("constraint_drift", AXIS_CONSTRAINT, _constraint_drift),
    AxisRule("workaround_detection", AXIS_WORKAROUND, _workaround_detection),
)


def sort_by_severity(findings: Sequence[dict]) -> list[dict]:
    """按 (严重度, 轴, id) 稳定排序——与通道 3 ``report._sort_key`` 同口径。

    ``run_rules`` **不调用**它（理由见模块 docstring）。
    """
    return sorted(
        findings,
        key=lambda f: (
            SEVERITY_RANK.get(str(f.get("severity")), 9),
            AXIS_RANK.get(str(f.get("axis")), 5),
            str(f.get("id") or ""),
        ),
    )


class DeterministicRuleEngine:
    """四轴确定性规则引擎：持有轴注册表，一次 ``evaluate`` 出全部 finding。

    - 纯函数：除读项目目录外没有副作用，输入相同则输出相同；
    - 轴序由 ``AXIS_RULES`` 决定；溯源轴结果会回填到 ``analysis.provenance_findings``，
      供约束轴判断「是否已有溯源 blocker」；
    - ``dedupe`` 按 finding id 去重（先出现者胜）：拆包前各轴 id 前缀不同、轴内自增，
      实际上是恒等映射，只是把「不重复」写成显式契约。
    """

    __test__ = False  # 别让 pytest 把这个类当测试类收集

    def __init__(self, rules: Sequence[AuditRule] = AXIS_RULES) -> None:
        self.rules: tuple[AuditRule, ...] = tuple(rules)

    def analyze(self, ctx: ReviewContext) -> _Analysis:
        return _analyse(ctx)

    def evaluate(self, ctx: ReviewContext) -> list[dict]:
        analysis = self.analyze(ctx)
        collected: list[dict] = []
        for rule in self.rules:
            produced = rule(ctx, analysis)
            if rule.axis == AXIS_PROVENANCE:
                analysis.provenance_findings = produced
            collected.extend(f for f in produced if f)
        return self.dedupe(collected)

    __call__ = evaluate

    @staticmethod
    def dedupe(findings: Sequence[dict]) -> list[dict]:
        seen: set[str] = set()
        out: list[dict] = []
        for finding in findings:
            key = str(finding.get("id") or "")
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            out.append(finding)
        return out


# 公开别名：``analyze`` 是规格里的名字，``_analyse`` 是拆包前的名字，二者同一个函数。
analyze = _analyse


def run_rules(ctx: ReviewContext) -> list[dict]:
    """跑四轴，返回 findings（每条都带 evidence[]）；同一输入必然得到同一输出。"""
    return DeterministicRuleEngine().evaluate(ctx)
