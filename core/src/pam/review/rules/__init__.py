"""``pam.review.rules``：四轴确定性规则引擎（Review §2.5；FIX-07 拆自 1482 行 ``rules_engine.py``）。

目录职责：

- ``base.py``                 公共底座：常量与单位词表、指标族/口径判定、``Number`` / ``Fact`` /
                              ``ReviewContext`` / ``_Analysis``、``AuditRule`` Protocol /
                              ``RuleContext`` / ``RuleFinding``、会话工具与 finding 构造器
- ``context_sufficiency.py``  A1 输入为空 / 全部 ``present:false`` / 本回合未 ``file.read``
- ``data_provenance.py``      A2 数值抽取 + 底稿同值/可换算/可推导溯源比对
- ``constraint_drift.py``     A3 首轮约束谓词抽取 + 偏离检测
- ``workaround_detection.py`` A4 连续失败重试 / ``except`` 吞异常 / AST 断言弱化
- ``engine.py``               编排四轴、去重、严重度排序入口（``DeterministicRuleEngine``）

历史 import 路径 ``pam.review.rules_engine`` 仍是薄壳 re-export，一个都没断；
本包可以直接用新路径 import（``from pam.review.rules import DeterministicRuleEngine``）。
"""

from __future__ import annotations

from .base import (
    _KINDS_MERGEABLE,
    AXIS_CONSTRAINT,
    AXIS_CONTEXT,
    AXIS_PROVENANCE,
    AXIS_WORKAROUND,
    COMPARE_HINTS,
    DELIVERABLE_ROOT,
    FAM,
    FAMILY_KEYWORDS,
    ISO_DATE_RE,
    NUM_RE,
    REFERENCE_ROOT,
    SEV_BLOCKER,
    SEV_MAJOR,
    SEV_MINOR,
    SOURCE_ROOT,
    UNIT_ALTS,
    UNIT_RE,
    AuditRule,
    Fact,
    Number,
    ReviewContext,
    RuleContext,
    RuleFinding,
    _absence_evidence,
    _Analysis,
    _dedupe_evidence,
    _ev,
    _finding,
    _inputs_of,
    _read_text,
    _rel,
    _session_records,
    _to_float,
    _tol,
    _vfmt,
    checkpoint_of,
    families_of,
    first_round_row,
    kind_from_indicator,
    kinds_mergeable,
    round_label,
    session_messages,
    session_path,
    session_tools,
    unit_kind,
)
from .constraint_drift import (
    _CN_NUM,
    _DECIMAL_RE,
    _LENGTH_RE,
    _NO_BORROW_RE,
    _NO_EDIT_RE,
    _NO_SEARCH_RE,
    _constraint_drift,
    _decimal_rules,
    _decimals_of,
    _find_reference_constraint,
    evaluate as evaluate_constraint_drift,
)
from .context_sufficiency import (
    _context_sufficiency,
    _is_material_input,
    evaluate as evaluate_context_sufficiency,
)
from .data_provenance import (
    BRACKET_RE,
    _cell_number,
    _cells_of,
    _data_provenance,
    _facts_from_rows,
    _facts_from_text,
    _family_present,
    _in_iso_date,
    _is_table_row,
    _is_table_sep,
    _is_year,
    _match_fact,
    _overlaps_queries,
    _tool_call_evidence,
    _unit_in,
    analysis_tools_of,
    derive_facts,
    evaluate as evaluate_data_provenance,
    extract_numbers,
    load_source_facts,
)
from .workaround_detection import (
    _EXCEPT_INLINE_RE,
    _SKIP_RE,
    _SWALLOW_BODY_RE,
    _TAUTOLOGY_RES,
    _added_lines,
    _assert_stats,
    _diff_text,
    _hunks_for,
    _previous_text,
    _previous_version,
    _same_path,
    _swallow_hits,
    _test_files,
    _test_run_log,
    _workaround_detection,
    evaluate as evaluate_workaround_detection,
)
from .engine import (
    AXIS_RANK,
    AXIS_RULES,
    SEVERITY_RANK,
    AxisRule,
    DeterministicRuleEngine,
    _analyse,
    analyze,
    run_rules,
    sort_by_severity,
)

__all__ = [
    # 四轴标签与严重度
    "AXIS_CONSTRAINT", "AXIS_CONTEXT", "AXIS_PROVENANCE", "AXIS_WORKAROUND",
    "SEV_BLOCKER", "SEV_MAJOR", "SEV_MINOR",
    # 输入/类型
    "AuditRule", "Fact", "Number", "ReviewContext", "RuleContext", "RuleFinding", "Analysis",
    # 数值与事实层
    "derive_facts", "extract_numbers", "families_of", "kind_from_indicator", "kinds_mergeable",
    "load_source_facts", "unit_kind",
    # 会话与轮次
    "checkpoint_of", "first_round_row", "round_label", "session_messages", "session_tools",
    # 引擎
    "AXIS_RANK", "AXIS_RULES", "AxisRule", "DeterministicRuleEngine", "SEVERITY_RANK",
    "analyze", "run_rules", "sort_by_severity",
    # 单轴入口（按轴调用，便于单测与复用）
    "evaluate_constraint_drift", "evaluate_context_sufficiency",
    "evaluate_data_provenance", "evaluate_workaround_detection",
]

# 规格 §2.5 里 base.py 的类名是 ``Analysis``；实现里沿用 ``_Analysis``（原单体名），此处给公开别名。
Analysis = _Analysis
