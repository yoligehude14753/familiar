"""W22 R3 静态契约守卫：R2-13 的在途 racer 作废路径与 R2-14 的跳过线路展示接线。

真实事件顺序回归在 android/app/src/test/java/dev/yoli/pam/net/Rc6ReviewR3ConnectionTest.kt；
这里只钉住所有展示入口都消费 tried / lanOnlySkipped 两份独立事实，以及迟到成功帧路径不再残留旧集合。
"""
from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ANDROID = ROOT / "android/app/src"


def read(rel: str) -> str:
    return (ANDROID / rel).read_text(encoding="utf-8")


def test_r2_14_every_conn_issue_surface_forwards_tried_and_skipped_separately():
    banner = read("main/java/dev/yoli/pam/ui/ConnBanner.kt")
    cover = read("main/java/dev/yoli/pam/ui/ConnectCover.kt")
    ui = read("main/java/dev/yoli/pam/ui/ConnIssueUi.kt")

    assert "val tried = connIssueTried(issue)" in banner
    assert "val skipped = connIssueSkipped(issue)" in banner
    assert "ConnIssueDialog(tried, skipped)" in banner
    assert "ConnIssue.Unreachable)?.tried" not in banner

    assert "val tried = connIssueTried(issue)" in cover
    assert "val skipped = connIssueSkipped(issue)" in cover
    assert "ConnIssueTried(tried, skipped = skipped)" in cover
    assert "ConnIssue.Unreachable)?.let { ConnIssueTried(it.tried)" not in cover

    dialog = ui.split("fun ConnIssueDialog(", 1)[1].split("/** 「查看网络路径」", 1)[0]
    assert "ConnIssueTried(tried, skipped = skipped)" in dialog
    network_path = ui.split("fun NetworkPathDialog(", 1)[1]
    assert "val tried = connIssueTried(issue)" in network_path
    assert "val skipped = connIssueSkipped(issue)" in network_path
    assert "ConnIssueTried(tried, skipped = skipped)" in network_path


def test_r2_14_all_skipped_still_renders_policy_skipped_without_tried_heading():
    ui = read("main/java/dev/yoli/pam/ui/ConnIssueUi.kt")
    body = ui.split("fun ConnIssueTried(", 1)[1].split("/** 「换一个入口」", 1)[0]
    assert "if (tried.isEmpty() && skipped.isEmpty()) return" in body
    tried_heading = body.index("tr(R.string.ci_tried_title)")
    tried_guard = body.index("if (tried.isNotEmpty()) {")
    skipped_loop = body.index("for (url in skipped")
    assert tried_guard < tried_heading < skipped_loop
    assert body[:skipped_loop].count("{") - body[:skipped_loop].count("}") == 2
    assert "skippedRouteLine(url)" in body[skipped_loop:]
    assert "tr(R.string.pw_step_skipped)" in ui


def test_r2_13_lan_only_retires_cancelled_racers_and_consumes_terminal_outcome():
    core = read("main/java/dev/yoli/pam/net/CoreClient.kt")
    assert "attemptSockets" not in core
    assert "racers.remove(r.socket)" in core
    assert "r.retire()" in core
    assert core.count("latchLanOnly(from)?.let { return it }") >= 2  # error 帧 + 4403 close
    assert "externalInvalidated || !candidateCurrent" in core  # 切网/重试/退休后的迟到策略事件不再重新上锁
    assert "fun preHelloFailed(from: WebSocket, out: Outcome.Dropped)" in core
    assert "attemptRacers.filter { !it.isRetired }" in core
    assert "if (!isCurrent(won) || !won.claim())" in core
    assert "policyEpoch.get() != epoch" in core
    assert "synchronized(policyLock)" in core
    assert "if (connectGen.get() == gen) attemptRacers = emptyList()" in core


def test_r2_13_scripted_suite_covers_event_orders_and_all_three_invalidations():
    suite = read("test/java/dev/yoli/pam/net/Rc6ReviewR3ConnectionTest.kt")
    for scenario in (
        "lanOnlyErrorBeforeQueuedHelloOkNeverLetsCancelledRacerWin",
        "helloOkBeforeLanOnlyErrorTearsDownPublicWinnerAndReconnectsOverLan",
        "close4403BeforeLateAlternateHelloOkRejectsBothCancelledPublicRacers",
        "networkChangedCancelsBothInFlightPublicRacersAndIgnoresLateHelloOk",
        "forceReconnectCancelsBothInFlightPublicRacersAndIgnoresLateHelloOk",
        "activeRetryCancelsBothInFlightPublicRacersAndIgnoresLateHelloOk",
    ):
        assert f"fun {scenario}(" in suite, scenario
    assert "Proxy.NO_PROXY" in read("test/java/dev/yoli/pam/net/Rc6ReviewConnectionTest.kt")
    assert "openPublicRace()" in suite
    assert 'root.closing(4403, "lan_only")' in suite
    assert "h.client.networkChanged()" in suite
    assert "h.client.forceReconnect()" in suite
    assert "h.client.reconnectNow(user = true)" in suite
