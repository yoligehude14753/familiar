# 运行环境管理测试共用的夹具：rt_conf 精确控制 runtime.toml 里还留着的键（M60 删掉步骤开关后，只剩参数和 reconcile.reap / lease.reap / workflow.sandbox）。
# 用法：from runtime_support import rt_conf（带 noqa F401 导入夹具）；rt_conf("lease.reap") 把这个开关打开，rt_conf(browser_pool__max_windows=3) 改参数（点换成双下划线），rt_conf() 全部取默认。
from __future__ import annotations

import pytest

from pam.runtime import conf


@pytest.fixture
def rt_conf(monkeypatch):
    conf.reset()
    real_value = conf.value
    overrides: dict = {}
    monkeypatch.setattr(conf, "value", lambda key, default=None: overrides.get(key, real_value(key, default)))

    def turn(*names: str, **values) -> None:
        overrides.clear()
        overrides.update({n: True for n in names})
        overrides.update({k.replace("__", "."): v for k, v in values.items()})

    yield turn
    conf.reset()


def ev_reset(app) -> None:
    """清空任务登记里留的环境事件小环（runtime.events.emit 把事件交给 jobs.registry.on_env_event）；顺带把任务登记建出来。"""
    app.job_manager.registry.env_events = []


def ev_recent(app) -> list[dict]:
    """emit 出去的环境事件，还原成 {kind, owner, rt_id, ...原因等元数据}。"""
    reg = app.job_manager.peek()
    return [{**{k: v for k, v in e.items() if k not in ("event", "job_id", "at")}, "kind": e["event"], "owner": e["job_id"]} for e in (reg.env_events if reg else [])]
