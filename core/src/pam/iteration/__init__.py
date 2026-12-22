# Iteration 域模块（Group §4.2 / B0）：账本 = 真相，MD = 纯函数视图。
#
# 只在这里导出「对外稳定」的几个名字；`pipeline.py` / `fork.py` 是后续批次（T-120/T-122）的地盘，
# 本包先落 B0 的两块关键路径：
#   ledger    —— `iterations.jsonl` 单写者追加器（asyncio.Lock + fcntl.flock + fsync + 坏行容忍）
#   renderer  —— `ITERATION.md` 纯函数渲染 + 原子替换 + 根目录软链 + 漂移指纹
#
# 用法：
#   from pam.iteration import append_events, read_events, fold
#   from pam.iteration import render_iteration_md, write_md_atomic, md_digest, render_digest
#   await append_events(".familiar/iterations.jsonl", [event])
#   events, bad = read_events(".familiar/iterations.jsonl")
#   write_md_atomic(".familiar/ITERATION.md", render_iteration_md(fold(events), meta))
#   assert md_digest(...) == render_digest(fold(events), meta)      # doctor 漂移检测
from __future__ import annotations

from pam.iteration.ledger import (
    OPS,
    SUMMARY_MAX,
    append_events,
    append_events_sync,
    fold,
    read_events,
)
from pam.iteration.renderer import (
    LEDGER_SOURCE,
    MD_NAME,
    RENDERER_VERSION,
    ensure_root_symlink,
    md_digest,
    render_block,
    render_digest,
    render_iteration_md,
    scrub,
    write_md_atomic,
)

__all__ = [
    "LEDGER_SOURCE",
    "MD_NAME",
    "OPS",
    "RENDERER_VERSION",
    "SUMMARY_MAX",
    "append_events",
    "append_events_sync",
    "ensure_root_symlink",
    "fold",
    "md_digest",
    "read_events",
    "render_block",
    "render_digest",
    "render_iteration_md",
    "scrub",
    "write_md_atomic",
]
