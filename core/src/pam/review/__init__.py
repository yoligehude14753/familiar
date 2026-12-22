"""``pam.review``：并发只读检视（Group §2.2 抽象 4）。

三条通道各就各位：

- 通道 1 ``rules_engine``：不调模型，纯代码出四轴确定性事实（``run_rules(ctx)``）；
- 通道 2 是 ``reviewer`` 子代理（T-141，不在本包内）；
- 通道 3 ``report``：引用强制 + 规则事实优先 + ``review.json`` / ``report.md`` 同源渲染。

用法::

    from pam.review import ReviewContext, run_rules, build_review, render_report_md

    findings = run_rules(ReviewContext(project_root=root, it=row, session=sess,
                                       deliverables=("交付物/x.md",), external_actions=acts))
    review = build_review("prj_1", "it_0001", "default_reviewer", {"id": "m_default"},
                          rule_findings=findings, scope={"sessions": ["sess_01"]})
    md = render_report_md(review)          # 与 review 同源
"""

from __future__ import annotations

from .report import (
    CitationSchemaGate,
    SEVERITY_LABEL,
    VERDICT_LABEL,
    build_review,
    render_report_md,
    score_for,
    write_review_files,
)
from .rules_engine import (
    AXIS_CONSTRAINT,
    AXIS_CONTEXT,
    AXIS_PROVENANCE,
    AXIS_WORKAROUND,
    SEV_BLOCKER,
    SEV_MAJOR,
    SEV_MINOR,
    Fact,
    Number,
    ReviewContext,
    derive_facts,
    extract_numbers,
    families_of,
    first_round_row,
    load_source_facts,
    round_label,
    run_rules,
    session_tools,
    unit_kind,
)

__all__ = [
    "AXIS_CONSTRAINT", "AXIS_CONTEXT", "AXIS_PROVENANCE", "AXIS_WORKAROUND",
    "CitationSchemaGate", "Fact", "Number", "ReviewContext", "SEV_BLOCKER", "SEV_MAJOR", "SEV_MINOR",
    "SEVERITY_LABEL", "VERDICT_LABEL", "build_review", "derive_facts", "extract_numbers",
    "families_of", "first_round_row", "load_source_facts", "render_report_md", "round_label",
    "run_rules", "score_for", "session_tools", "unit_kind", "write_review_files",
]
