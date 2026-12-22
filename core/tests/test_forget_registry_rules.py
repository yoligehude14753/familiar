# 登记规则和遗忘执行器的能力必须一致：登记时就失败，不等遗忘运行时才抛 ValueError。
from __future__ import annotations

import pytest

from pam.mem import forget_run
from pam.store import tables as tables_registry


def test_every_registered_blank_expression_is_accepted_by_the_executor():
    for table_name, table in tables_registry.all_tables().items():
        for column, value in table.blank_vals:
            if isinstance(value, str) and value.startswith("="):
                forget_run.sql_sets({column: value})


def test_registering_an_expression_the_executor_rejects_fails_at_registration():
    unsupported_expression = "=CASE WHEN json_valid(ack) THEN json_remove(ack, '$.item') ELSE 'x' END"
    with pytest.raises(ValueError):
        tables_registry.Table("U19", "initiative.proactive_exits", "user", text_cols=("ack",), on_hit="blank",
                              blank_vals=(("ack", unsupported_expression),))


def test_registering_a_supported_expression_still_works():
    tables_registry.Table("U20", "feeds.feed_gen", "user", text_cols=("url",), on_hit="blank",
                          blank_vals=(("url", "='forgotten:'||item_id"),))


def test_request_acks_are_cleaned_by_the_owner_hook_not_by_a_sql_expression():
    table = tables_registry.TABLES["proactive_action_requests"]
    assert table.on_hit == "hook" and table.hook == "pam.initiative.proactive_exits:forget"
    assert not table.blank_vals
