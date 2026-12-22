# 「运维 / 日志 / 调试入口」是接口表里正式的一类（proto/CONTRACT.md「运维 / 日志 / 调试入口（内部）」）：
#   · 这一类和另外两个标内部的方法都必须在注册表里（别的包治理时不得当死代码清掉）；
#   · 标内部的方法端上不调用：五端源码里出现带引号的方法名就红；
#   · M26 确实删掉的接口不再注册。
# 名单暂放在这里；M06 的 proto/methods.json 合并后改读那张表里的 audience / category。
# 跑：cd core && uv run pytest tests/test_ops_entries.py -q
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from pam.entry.rpc import Rpc

# category == "ops"：C 类开发运维接口 23 个 + 灵感包制作工具用的 inspiration.demo.verify（get/prepare/run 因 N08 的「运行演示」开关已给端用，标 client） + 压测脚本在调的 ideas.generate + 浏览器任务页 5 个
OPS = (
    "proactive.card.inject", "proactive.enqueue_work", "proactive.replay", "proactive.trace", "proactive.triggers.run_now",
    "proactive.work.feedback", "proactive.work.get", "proactive.work.list", "proactive.work.reopen", "proactive.work.run", "proactive.work.runs",
    # enable / set / status 已转成端上可见（数据源页的只读扫描开关），不再属内部入口
    "agents.ingest.publish", "agents.ingest.scan",
    "sources.health", "sources.health.check", "sources.health.set", "sources.observations", "sources.sync",
    "usage.reconcile", "usage.stats",
    "inspiration.demo.verify",
    "ideas.generate",
    "browser.file.list", "browser.sessions", "browser_task.lease_info", "browser_task.remove", "browser_task.tab_list",
)
# 只标 audience: internal、不带 ops：后面的包要接到端上
INTERNAL_ONLY = ("llm.kinds.list", "llm.kinds.check", "chat.queue.list")
# 端上补上之前在「端上没处理」基线里，留着不许删（用户 11-17 15:38 ③）：browser.set_upload_files 已由 N11 的选文件卡接上，名单清空
CLIENT_PENDING: tuple[str, ...] = ()
# M26 删掉的：没有任何调用方（测试以外）
REMOVED = (
    "brief.dismiss", "inspiration.feedback", "inspiration.recommendations", "trash.purge", "files.get", "skills.get", "cards.registry",
    "data.confirm.status", "alignment.get", "pipeline.run", "memory.basics.get", "memory.basics.set", "memory.forget_topic", "phone.tasks.cards",
)

ROOT = Path(__file__).resolve().parents[2]
CLIENT_DIRS = ("web/src", "android/app/src/main", "macos/Sources", "windows", "ios")
CLIENT_EXT = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".kt", ".swift", ".html"}
SKIP = {"node_modules", "build", "dist", ".build", "Pods", "target"}


def _client_files():
    for d in CLIENT_DIRS:
        base = ROOT / d
        if not base.exists():
            continue
        for p in base.rglob("*"):
            if p.suffix in CLIENT_EXT and p.is_file() and not (SKIP & set(p.relative_to(base).parts)):
                yield p


@pytest.fixture
def methods(app):
    return set(Rpc(app, asyncio.create_task).route_names())


def test_ops_and_internal_methods_are_registered(methods):
    missing = [m for m in (*OPS, *INTERNAL_ONLY, *CLIENT_PENDING) if m not in methods]
    assert not missing, f"运维入口 / 标内部 / 待端上接的方法不在注册表里：{missing}"
    assert len(OPS) == len(set(OPS)) == 27  # 29 条里 agents.ingest.enable/set/status 已转端上可见（D5 数据源开关）


def test_removed_methods_are_gone(methods):
    assert not [m for m in REMOVED if m in methods]


def test_internal_methods_do_not_appear_in_client_sources():
    names = {m: (f'"{m}"', f"'{m}'", f"`{m}`") for m in (*OPS, *INTERNAL_ONLY)}
    hits: dict[str, list[str]] = {}
    for f in _client_files():
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for m, quoted in names.items():
            if any(q in text for q in quoted):
                hits.setdefault(m, []).append(str(f.relative_to(ROOT)))
    assert not hits, f"标内部的方法出现在端上源码里：{hits}"


def test_contract_lists_ops_section():
    text = (ROOT / "proto" / "CONTRACT.md").read_text(encoding="utf-8")
    assert "## 运维 / 日志 / 调试入口（内部）" in text and "这是正式的一类，不得当死代码清掉" in text
    section = text.split("## 运维 / 日志 / 调试入口（内部）", 1)[1].split("\n## ", 1)[0]
    assert all(f"`{m}`" in section for m in ("proactive.card.inject", "usage.stats", "ideas.generate", "browser_task.remove", "sources.health.check", "inspiration.demo.verify"))
