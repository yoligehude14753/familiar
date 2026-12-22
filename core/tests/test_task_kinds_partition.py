# B25 I-09：作业 kind 分「用户可见」与「内部管线」两组，两组都显式列出、互不相交、并起来正好是 KINDS。
# 跑：uv run pytest tests/test_task_kinds_partition.py
from pam.tasking import tasks


def test_kinds_are_partitioned_explicitly():
    assert set(tasks.USER_FACING_KINDS).isdisjoint(tasks.INTERNAL_KINDS)
    assert set(tasks.USER_FACING_KINDS) | set(tasks.INTERNAL_KINDS) == set(tasks.KINDS)
    assert set(tasks.USER_FACING_KINDS) <= set(tasks.KINDS)


def test_builtin_jobs_stay_internal():
    for k in ("trash_purge", "self_update", "ingest", "diary", "memory"):
        assert k in tasks.INTERNAL_KINDS
    for k in ("agent", "heartbeat"):
        assert k not in tasks.INTERNAL_KINDS
