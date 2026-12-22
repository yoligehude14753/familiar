"""W22 Android 连接链路整改的静态契约守卫（行为回归在 android/.../Rc6ReviewConnectionTest.kt）。"""
from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ANDROID = ROOT / "android/app/src"


def read(rel: str) -> str:
    return (ANDROID / rel).read_text(encoding="utf-8")


def test_public_plain_exception_is_only_tagged_noise_upgrade_and_pin_check_remains():
    lan_only = read("main/java/dev/yoli/pam/net/LanOnly.kt")
    noise = read("main/java/dev/yoli/pam/net/Noise.kt")
    assert "class PinnedNoise private constructor" in lan_only
    for guard in (
        'req.tag(PinnedNoise::class.java)',
        'req.method != "GET"',
        "u.encodedPath != NOISE_PATH",
        "u.querySize != 0",
        "carriesCredentials(req)",
        'req.header("Upgrade")',
        'req.header("Connection")',
        'req.header("Sec-WebSocket-Key")',
        'req.header("Sec-WebSocket-Version")',
    ):
        assert guard in lan_only, guard
    assert "!isAnonymousProbe(req) && !isPinnedNoiseUpgrade(req)" in lan_only
    assert "tag(LanOnly.PinnedNoise::class.java, LanOnly.PinnedNoise.of(pin))" in noise
    assert "hs.rs?.contentEquals(pin)" in noise
    assert "pinRejected = true" in noise
    assert "up.onClosed(this, NoiseXX.PIN_MISMATCH" in noise


def test_route_policy_is_shared_by_selection_resume_alternate_switch_and_diagnostics():
    lan_only = read("main/java/dev/yoli/pam/net/LanOnly.kt")
    app = read("main/java/dev/yoli/pam/App.kt")
    core = read("main/java/dev/yoli/pam/net/CoreClient.kt")
    for symbol in (
        "object RoutePolicy",
        "fun collect(",
        "suspend fun choose(",
        "fun withAlternate(",
        "fun canResume(",
        "fun canSwitch(",
        "fun issue(",
        "!LanOnly.allowed(n)",
    ):
        assert symbol in lan_only, symbol
    assert "RoutePolicy.collect(s.roster" in app
    assert "RoutePolicy.choose(" in app
    assert "RoutePolicy.canResume(r, plan)" in app
    assert "RoutePolicy.withAlternate(c, cands, kinds, AuthApi.stats, client.lanOnly)" in app
    assert "EntryRace.alternate" not in app  # 备用入口只经 RoutePolicy 过滤
    assert "RoutePolicy.collect(s.roster, emptyList(), s.coreUrl, noise, client.lanOnly)" in app
    assert "RoutePolicy.canSwitch(it, lanOnly)" in core
    assert "RoutePolicy.canSwitch(target, lanOnly)" in core
    assert "private fun markLanOnly()" in core
    assert "if (!allowed(a))" in core
    assert "fun latchLanOnly(from: WebSocket)" in core and core.count("latchLanOnly(from)?.let") >= 2  # error 帧 + 4403 close，锁内校验是否已作废
    assert "resumeBase = sw ?: base?.takeIf {" in core


def test_skipped_routes_never_enter_tried_and_ui_reads_them_separately():
    app = read("main/java/dev/yoli/pam/App.kt")
    ui = read("main/java/dev/yoli/pam/ui/ConnIssueUi.kt")
    test = read("test/java/dev/yoli/pam/net/ConnIssueTest.kt")
    assert "noRoute(RoutePolicy.issue(tried, lanOnlySkipped))" in app
    assert "noRoute(d.issue)" in app
    assert "tried + skipped" not in app
    assert "ConnIssue.Unreachable(tried + skipped" not in app
    assert "fun connIssueTried(issue: ConnIssue?)" in ui
    assert "fun connIssueSkipped(issue: ConnIssue?)" in ui
    assert "ConnIssueTried(tried, skipped = skipped)" in ui
    assert "RoutePolicy.issue(tried" in test
    assert "val issue = ConnIssue.Unreachable(tried, listOf(custom))" not in test


def test_real_client_behavior_suite_covers_w22_scenarios():
    suite = read("test/java/dev/yoli/pam/net/Rc6ReviewConnectionTest.kt")
    for scenario in (
        "publicPlainNoiseEntryProbeEncryptedHandshakeAndEncryptedRequest",
        "rawPublicNoiseUpgradeAndOrdinaryPlainRequestsStayRefused",
        "publicNoiseStillVerifiesPinnedKeyBeforeSendingHello",
        "slowLanStillBeatsFastPublicInsideLanWaitWindow",
        "lanOnlySkipsPublicProbeAndSeparatesTriedFromSkipped",
        "publicDropResumesSameRouteWithoutReProbe",
        "lanOnly4403ReconnectUsesLanAndThenNetworkChangeCanUsePublicAgain",
        "activeRetryAfter4403ClearsLanOnlyAndReallowsPublic",
        "stalePublicAlternateIsNotStartedAfterInFlightLanOnly",
    ):
        assert scenario in suite, scenario
    assert "MockWebServer" in suite and "NoiseWebSocket" in suite and "CoreClient" in suite
