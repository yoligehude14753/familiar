# 手机任务过程文件的留存（B1 拍板）：默认只留最近 5 次、3 天，值在配置表（PAM_PHONE_RUN_KEEP / PAM_PHONE_RUN_KEEP_S）；
# 付款类任务做完就删最后一屏截图（删失败不影响任务）。付款类的判定跑在 test_phone_pay.py（intent=buy / 出过付款卡 / 只看不买）。
# 跑：PYTHONPATH=<worktree>/core/src:<worktree>/diary/src ../.venv/bin/python -m pytest tests/test_phone_run_retention.py
import os

from pam.conf import config_table
from pam.datalife import cascade

NOW = 1_800_000_000.0


def _mk(app, rid, age_days):
    d = cascade.phone_run_dir(app, rid)
    d.mkdir(parents=True, exist_ok=True)
    (d / "trace.json").write_text("{}")
    t = NOW - age_days * 86400
    os.utime(d, (t, t))
    return d


def test_default_policy_is_five_runs_three_days(app):
    assert cascade.run_policy(app) == (5, 3 * 86400)
    assert config_table.var("PAM_PHONE_RUN_KEEP")["default"] == "5" and config_table.var("PAM_PHONE_RUN_KEEP_S")["default"] == "3d"


def test_keeps_newest_five_and_drops_older_than_three_days(app):
    for i in range(8):
        _mk(app, f"prun_{i}", i * 0.3)  # 0–2.1 天
    stale = _mk(app, "prun_stale", 4)
    gone = cascade.prune_phone_runs(app, at=NOW)
    left = sorted(p.name for p in (app.cfg.data_dir / cascade.PHONE_RUNS_DIR).iterdir())
    assert left == [f"prun_{i}" for i in range(5)] and "prun_stale" in gone and not stale.exists()


def test_policy_follows_the_config_table(app):
    (app.cfg.data_dir / "familiar.env").write_text("PAM_PHONE_RUN_KEEP=2\nPAM_PHONE_RUN_KEEP_S=1d\n", encoding="utf-8")
    assert cascade.run_policy(app) == (2, 86400.0)
    for i in range(4):
        _mk(app, f"prun_{i}", i * 0.1)
    _mk(app, "prun_old", 2)
    assert len(cascade.prune_phone_runs(app, at=NOW)) == 3


def test_scrub_removes_only_the_image(app):
    d = _mk(app, "prun_pay", 0)
    (d / "last_screen.jpg").write_bytes(b"x")
    assert cascade.scrub_phone_run(app, "prun_pay") is True
    assert not (d / "last_screen.jpg").exists() and (d / "trace.json").exists()
    assert cascade.scrub_phone_run(app, "prun_pay") is True  # 没有图也不报错


def test_scrub_failure_is_logged_not_raised(app, monkeypatch, caplog):
    from pathlib import Path

    d = _mk(app, "prun_stuck", 0)
    (d / "last_screen.jpg").write_bytes(b"x")

    def boom(self, missing_ok=False):
        raise PermissionError("busy")

    monkeypatch.setattr(Path, "unlink", boom)
    assert cascade.scrub_phone_run(app, "prun_stuck") is False
    assert "没删掉" in caplog.text
    assert cascade.scrub_phone_run(app, "../escape") is False  # 非法 run_id 不碰任何文件
