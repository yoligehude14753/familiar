"""薄壳（FIX-07）：四轴确定性规则引擎的实现已拆到 ``pam.review.rules`` 包，本模块只做 re-export。

拆包前这里是 1482 行单体（基线 fe69ec81），现在按 Review §2.5 的目录切开：

- ``rules/base.py``                 公共底座 + ``AuditRule`` / ``RuleContext`` / ``RuleFinding``
- ``rules/context_sufficiency.py``  A1
- ``rules/data_provenance.py``      A2
- ``rules/constraint_drift.py``     A3
- ``rules/workaround_detection.py`` A4
- ``rules/engine.py``               ``DeterministicRuleEngine`` / ``run_rules`` / ``analyze``

**所有历史 import 路径保持可用**（一个都没断）::

    from pam.review.rules_engine import ReviewContext, run_rules
    from pam.review.rules_engine import AXIS_CONTEXT, extract_numbers, load_source_facts
    from pam.review import rules_engine          # 模块属性访问同样可用
    rules_engine.ReviewContext(...) / rules_engine.run_rules(ctx)

输出语义零变化：轴序（上下文 → 溯源 → 约束 → 代码绕过）、finding/evidence 去重、
严重度字段与证据构造都与拆包前逐字节一致；排序仍由通道 3 ``pam.review.report.build_review`` 负责。
"""

from __future__ import annotations

from .rules import *  # noqa: F403  —— 公开 API，见 ``pam.review.rules.__all__``
from .rules import __all__ as _RULES_ALL

# 历史私有名/内部名：拆包前 `rules_engine._x` 能解析的，现在仍然能解析（薄壳不留白）。
from .rules import (  # noqa: F401
    _CN_NUM,
    _DECIMAL_RE,
    _EXCEPT_INLINE_RE,
    _KINDS_MERGEABLE,
    _LENGTH_RE,
    _NO_BORROW_RE,
    _NO_EDIT_RE,
    _NO_SEARCH_RE,
    _SKIP_RE,
    _SWALLOW_BODY_RE,
    _TAUTOLOGY_RES,
    _absence_evidence,
    _added_lines,
    _analyse,
    _Analysis,
    _assert_stats,
    _cell_number,
    _cells_of,
    _constraint_drift,
    _context_sufficiency,
    _data_provenance,
    _decimal_rules,
    _decimals_of,
    _dedupe_evidence,
    _diff_text,
    _ev,
    _facts_from_rows,
    _facts_from_text,
    _family_present,
    _finding,
    _find_reference_constraint,
    _hunks_for,
    _in_iso_date,
    _inputs_of,
    _is_material_input,
    _is_table_row,
    _is_table_sep,
    _is_year,
    _match_fact,
    _overlaps_queries,
    _previous_text,
    _previous_version,
    _read_text,
    _rel,
    _same_path,
    _session_records,
    _swallow_hits,
    _test_files,
    _test_run_log,
    _to_float,
    _tol,
    _tool_call_evidence,
    _unit_in,
    _vfmt,
    _workaround_detection,
    analysis_tools_of,
    BRACKET_RE,
    COMPARE_HINTS,
    DELIVERABLE_ROOT,
    FAM,
    FAMILY_KEYWORDS,
    ISO_DATE_RE,
    NUM_RE,
    REFERENCE_ROOT,
    session_path,
    SOURCE_ROOT,
    UNIT_ALTS,
    UNIT_RE,
)

__all__ = list(_RULES_ALL)
del _RULES_ALL
