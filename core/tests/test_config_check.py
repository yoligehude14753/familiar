# 配置写错时把关（pam.config_check）：甲类不启动并点名键、乙类用默认并警告、丙类忽略并警告、现读段改坏用上次读到的值。
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pam.conf import config_check
from pam.conf.config import load_config
from pam.conf.config_check import ConfigError, policy_num, policy_schedule, read_section


def write(d: Path, body: str) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.toml").write_text(body, encoding="utf-8")
    return d


def test_switch_words_are_not_treated_as_mistakes(tmp_path):
    """开关写成 "no" / "off" / 0 是认得出的写法：按关生效、不警告；认不出的不回落默认的「开」，Core 不启动并点名。"""
    cfg = load_config(write(tmp_path, '[auth]\nauto_login = "no"\n[agent]\nstrip_meta_preamble = "off"\n[feed]\ninclude_machine_status = 0\n'))
    assert cfg.auto_login is False and cfg.strip_meta_preamble is False and cfg.include_machine_status is False
    assert not cfg.config_warnings
    with pytest.raises(ValueError, match="strip_meta_preamble"):
        load_config(write(tmp_path, '[agent]\nstrip_meta_preamble = "nope"\n'))


def test_soft_errors_use_default_and_name_the_key(tmp_path):
    cfg = load_config(write(tmp_path, '[schedule]\ntick_s = 0\ntimezone = "Mars/Base"\nmemory = "dayly@7"\n'
                                      '[agent]\nmax_steps = 64.9\n[search]\nmax_results = 0\n[models.effort]\nchat = "max"\n'))
    assert cfg.tick_s == 15 and cfg.timezone == "" and cfg.memory_schedule == "hourly@05" and cfg.max_steps == 64
    assert cfg.search_max_results == 8 and cfg.effort_for("chat") is None
    w = "\n".join(cfg.config_warnings)
    for bit in ("[schedule] tick_s = 0", "[schedule] timezone = 'Mars/Base'", "[schedule] memory = 'dayly@7'", "[agent] max_steps = 64.9",
                "[search] max_results = 0", "[models.effort] chat = 'max'"):
        assert bit in w, bit
    assert "已按默认值 15" in w


def test_unknown_section_key_module_and_env_warn(tmp_path):
    env = {"PAM__AGNET__MAX_STEPS": "3", "PAM__AGENT__TOP_K": "3", "PAM__AGENT__MAX_STEPS": "abc"}
    raw = {"agnet": {"x": 1}, "agent": {"max_stpes": 3, "top_k": 3, "max_steps": "abc"}, "modules": {"no_such_module": True}}
    out, warns = config_check.validate(raw, {"agent": {"max_steps": 64}}, env)
    w = "\n".join(warns)
    assert "[agnet] 不是 Familiar 认识的配置段" in w and "config.toml [agent] max_stpes 不是 Familiar 认识的配置项" in w
    assert "[modules] no_such_module 不是已登记的功能模块" in w
    assert "环境变量 PAM__AGNET__MAX_STEPS 不对应任何配置项" in w and "环境变量 PAM__AGENT__TOP_K 不对应任何配置项" in w
    assert "[agent] top_k 不是" not in w  # 环境变量拼错只报一次
    assert "环境变量 PAM__AGENT__MAX_STEPS = 'abc' 写错了" in w and "max_steps" not in out["agent"]
    assert raw["agent"]["max_steps"] == "abc"  # 不改传入的


def test_relations_reset_both_keys(tmp_path):
    cfg = load_config(write(tmp_path, "[relay]\nread_timeout_s = 200\ntotal_timeout_s = 100\n[search]\nbing_timeout_s = 100\n"
                                      "[agent]\ntool_timeout_s = 90\n"))
    assert (cfg.read_timeout_s, cfg.total_timeout_s) == (120, 300)
    assert cfg.search_bing_timeout_s == 12 and cfg.tool_timeout_s == 180
    assert any("[search] bing_timeout_s = 100 要小于 [agent] tool_timeout_s = 90" in w for w in cfg.config_warnings)


def test_provider_concurrency_zero_or_text_falls_back(tmp_path):
    cfg = load_config(write(tmp_path, '[[providers]]\nname = "a"\nbase_url = "http://x/v1"\nconcurrency = "abc"\n'
                                      '[[providers]]\nname = "b"\nbase_url = "http://y/v1"\nconcurrency = 0\n'
                                      '[[providers]]\nname = "c"\nbase_url = "http://z/v1"\nconcurrency = 3\n'))
    assert [p.concurrency for p in cfg.providers] == [None, None, 3]
    assert sum("concurrency" in w for w in cfg.config_warnings) == 2


@pytest.mark.parametrize("body,bit", [
    ("[agent]\napproval_timeout_s = -5\n", "[agent] approval_timeout_s = -5"),
    ("[gateway]\nport = 80\n", "[gateway] port = 80"),
    ('[[providers]]\nname = "a"\n', "[[providers]]（a）的 base_url 没写"),
    ("[agent\nmax_steps = 3\n", "config.toml"),
])
def test_hard_errors_refuse_start_and_name_the_key(tmp_path, body, bit):
    with pytest.raises(ConfigError) as e:
        load_config(write(tmp_path, body))
    assert bit in str(e.value) and str(e.value).startswith("配置写错了")


@pytest.mark.parametrize("body,bits", [
    ('[search]\nstrategy = "race"\n', ("[search] strategy", "已移除")),
    ("[search]\nduckduckgo_timeout_s = 10\n", ("[search] duckduckgo_timeout_s", "已移除")),
    ("[search]\ntavily_timeout_s = 12\n", ("[search] tavily_timeout_s", "已移除")),
    ("[proactive]\nwaking_hours = \"09:00-21:00\"\n", ("[proactive] waking_hours", "已移除", "quiet_hours")),
    ("[schedule]\nheartbeat_hours = \"08:00-23:00\"\n", ("[schedule] heartbeat_hours", "已移除")),
    ("[features]\ndiaries = true\n", ("[features] diaries", "[modules] diaries")),
])
def test_retired_keys_start_with_one_warning_and_are_ignored(tmp_path, body, bits):
    # 升级后旧 config.toml 里还留着已移除的键：不拒绝启动（用户没法先改），警告一次说怎么改
    cfg = load_config(write(tmp_path, body))
    hits = [w for w in cfg.config_warnings if bits[0] in w]
    assert len(hits) == 1 and all(b in hits[0] for b in bits), cfg.config_warnings


@pytest.mark.parametrize("body,bits", [
    ('[gateway]\nrelay_suggest = "https://x.example"\n', ("[gateway] relay_suggest", "PAM_RELAY_URL")),
    ('[gateway]\nrelay_join_token = "k"\n', ("[gateway] relay_join_token", "PAM_RELAY_JOIN_TOKEN")),
])
def test_moved_keys_start_with_one_warning_so_the_old_value_can_migrate(tmp_path, body, bits):
    cfg = load_config(write(tmp_path, body))
    hits = [w for w in cfg.config_warnings if bits[0] in w]
    assert len(hits) == 1 and bits[1] in hits[0] and not any("不是 Familiar 认识" in w for w in cfg.config_warnings)


@pytest.mark.parametrize("value", ["24000", "0", '"abc"'])
def test_standing_context_chars_is_retired_with_one_warning(tmp_path, value):
    """线上旧 config.toml 还带 [agent] standing_context_chars：常驻文件已不设总上限，读到时警告一次并忽略，写成什么都不拒绝启动。"""
    cfg = load_config(write(tmp_path, f"[agent]\nstanding_context_chars = {value}\nmax_steps = 32\n"))
    hits = [w for w in cfg.config_warnings if "[agent] standing_context_chars" in w]
    assert len(hits) == 1 and "已移除" in hits[0], cfg.config_warnings
    assert not any("不是 Familiar 认识" in w or "写错了" in w for w in cfg.config_warnings)
    assert cfg.max_steps == 32 and not hasattr(cfg, "standing_context_chars")


def test_retired_key_from_env_override_names_the_env_var():
    out, w = config_check.validate({"search": {"strategy": "race"}}, {}, {"PAM__SEARCH__STRATEGY": "race"})
    assert any("环境变量 PAM__SEARCH__STRATEGY" in x for x in w) and "strategy" not in out["search"]


def test_cli_prints_one_line_and_exits_78(tmp_path):
    write(tmp_path, "[agent]\napproval_timeout_s = -1\n")
    p = subprocess.run([sys.executable, "-m", "pam.cli", "--data-dir", str(tmp_path), "doctor"], capture_output=True, text=True, timeout=60,
                       env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
    assert p.returncode == 78, p.stderr
    assert "Traceback" not in p.stderr and "[agent] approval_timeout_s = -1" in p.stderr


def test_live_section_keeps_last_good_when_file_breaks(tmp_path):
    f = write(tmp_path, '[workflows]\nhub_url = "http://a"\n') / "config.toml"
    assert read_section(tmp_path, "workflows") == {"hub_url": "http://a"}
    f.write_text('[workflows\nhub_url = "http://b"\n')
    assert read_section(tmp_path, "workflows") == {"hub_url": "http://a"}
    assert any("[workflows] 继续用上一次读到的设置" in w for w in config_check.RUNTIME)
    f.write_text('[workflows]\nhub_url = "http://c"\n')
    assert read_section(tmp_path, "workflows") == {"hub_url": "http://c"}


def test_runtime_warning_is_not_swallowed_by_validate_running_in_another_thread(tmp_path):
    """U-15：另一个线程正在 validate 时，这边读坏的现读段发出的警告仍进 RUNTIME（以前收集清单是模块全局，被那个线程的清单吞掉）。"""
    import threading

    inside, go = threading.Event(), threading.Event()
    real = config_check._validate

    def slow(raw, default, env):
        inside.set()
        go.wait(5)
        return real(raw, default, env)

    f = write(tmp_path, '[workflows]\nhub_url = "http://a"\n') / "config.toml"
    assert read_section(tmp_path, "workflows") == {"hub_url": "http://a"}
    config_check.RUNTIME.clear()
    config_check._validate = slow
    try:
        other = threading.Thread(target=lambda: config_check.validate({}, {}), daemon=True)
        other.start()
        assert inside.wait(5)  # 那个线程停在 validate 里面
        f.write_text('[workflows\nhub_url = "http://b"\n')
        assert read_section(tmp_path, "workflows") == {"hub_url": "http://a"}
        assert any("[workflows] 继续用上一次读到的设置" in w for w in config_check.RUNTIME)
    finally:
        go.set()
        config_check._validate = real
        other.join(5)


def test_same_size_rewrite_with_same_timestamp_is_not_served_from_cache(tmp_path):
    """文件系统时间戳粗（或两次写落在同一跳）时，同样大小的新内容也要读到：不依赖真实时钟，直接把 mtime 钉成一样。"""
    f = write(tmp_path, '[workflows]\nhub_url = "http://a"\n') / "config.toml"
    st = f.stat()
    assert read_section(tmp_path, "workflows") == {"hub_url": "http://a"}
    for body, want in (('[workflows]\nhub_url = "http://b"\n', "http://b"), ('[workflows]\nhub_url = "http://c"\n', "http://c")):
        f.write_text(body)
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))  # mtime 和大小都和上一次读到的一样
        assert f.stat().st_size == st.st_size and f.stat().st_mtime_ns == st.st_mtime_ns
        assert read_section(tmp_path, "workflows") == {"hub_url": want}


def test_old_unchanged_file_is_cached_but_young_one_is_not(tmp_path, monkeypatch):
    """放了很久没动的文件才走缓存（不重复解析）；刚写完的（离读它不到 RACY_NS）每次重读。"""
    parsed: list = []
    real = config_check.tomllib.loads
    monkeypatch.setattr(config_check.tomllib, "loads", lambda t: parsed.append(1) or real(t))
    f = write(tmp_path, '[workflows]\nhub_url = "http://a"\n') / "config.toml"
    read_section(tmp_path, "workflows")
    read_section(tmp_path, "workflows")
    assert len(parsed) == 2                                  # 刚写完：不信缓存
    old = f.stat().st_mtime_ns - 3600 * 10**9
    os.utime(f, ns=(old, old))
    read_section(tmp_path, "workflows")
    read_section(tmp_path, "workflows")
    read_section(tmp_path, "workflows")
    assert len(parsed) == 3                                  # 够老：解析一次后都走缓存


def test_replaced_file_with_new_inode_is_reread(tmp_path):
    """编辑器「写临时文件再改名」换了 inode：即使 mtime 和大小都一样，也读新内容。"""
    f = write(tmp_path, '[workflows]\nhub_url = "http://a"\n') / "config.toml"
    st = f.stat()
    old = st.st_mtime_ns - 3600 * 10**9
    os.utime(f, ns=(old, old))
    assert read_section(tmp_path, "workflows") == {"hub_url": "http://a"}
    tmp = tmp_path / "config.toml.new"
    tmp.write_text('[workflows]\nhub_url = "http://b"\n')
    os.utime(tmp, ns=(old, old))
    keep = f.stat().st_ino
    os.replace(tmp, f)
    if f.stat().st_ino == keep:  # 个别文件系统会复用 inode：这条检查没意义，跳过
        pytest.skip("文件系统复用了 inode")
    assert read_section(tmp_path, "workflows") == {"hub_url": "http://b"}


def test_policy_values_checked_like_ui():
    assert policy_schedule("dayly@1", "interval@20m", "policies/memory.toml review.schedule") == "interval@20m"
    assert policy_schedule("interval@10m", "interval@20m", "x") == "interval@10m"
    assert policy_num(-3, 600, "policies/approvals.toml timeout_s") == 600 and policy_num(42, 600, "x") == 42
    assert any("review.schedule = 'dayly@1'" in w for w in config_check.RUNTIME)


def test_default_config_has_no_warnings(tmp_path):
    assert load_config(tmp_path).config_warnings == []


def test_bad_policy_schedule_does_not_stop_core(app, tmp_path):
    over = app.cfg.data_dir / "design" / "policies" / "memory.toml"
    over.parent.mkdir(parents=True, exist_ok=True)
    over.write_text('[review]\nschedule = "every 20 minutes"\n')
    app.tasks.ensure_builtin()
    row = app.db.one("SELECT schedule_key FROM tasks WHERE job_id='heartbeat-memory-review'")
    assert row["schedule_key"] == "interval@20m"


def test_background_zero_is_a_named_pause_and_phone_min_one(app, monkeypatch):
    from pam.phone import phone_center
    from pam.jobs import run_center

    real = run_center.limit
    monkeypatch.setattr(run_center, "limit", lambda k, d=None: 0 if k in ("runs.background", "phone.default_max", "phone.max", "phone.max_live") else real(k, d))
    assert "runs.background 设成了 0" in app.background.blocked() and app.background.overview()["blocked"]
    assert phone_center.default_max() == phone_center.hard_max() == phone_center.max_live() == 1


def test_model_limits_policy_bad_values_are_reported_and_treated_as_unlimited(monkeypatch):
    from types import SimpleNamespace

    from pam.base import design

    monkeypatch.setattr(design, "policy", lambda d: SimpleNamespace(data={"a": {"rpm": -3, "tpm": "x"}, "b": {"rpm": 4}}))
    warns = []
    monkeypatch.setattr(config_check, "warn", warns.append)
    assert config_check.rate_limits("a") == (0, 0) and config_check.rate_limits("b") == (4, 0)
    assert len(warns) == 2 and "model_limits.toml [a] rpm = -3" in warns[0]


def test_removed_channels_section_is_named():
    out, warns = config_check.validate({"channels": {"hub_url": "http://a"}}, {}, {})
    w = "\n".join(warns)
    assert "[channels] 已不再生效：消息频道已移除，删掉 config.toml 里的 [channels] 这一段" in w
    assert "不是 Familiar 认识的配置段" not in w


def test_provider_resource_id_shared_across_aliases(tmp_path):
    """同一物理引擎的多个别名共享 resource_id 与合计硬并发上限；不碰 concurrency 软值。"""
    cfg = load_config(write(tmp_path, '[[providers]]\nname = "alias-a"\nbase_url = "http://127.0.0.1:8000/v1"\n'
                                      'models = ["m1"]\nresource_id = "engine-a"\nmax_inflight = 4\nconcurrency = 2\n'
                                      '[[providers]]\nname = "alias-b"\nbase_url = "http://127.0.0.1:8000/v1"\n'
                                      'models = ["m2"]\nresource_id = "engine-a"\nmax_inflight = 4\n'))
    assert [(p.resource.resource_id, p.resource.max_inflight) for p in cfg.providers] == [("engine-a", 4), ("engine-a", 4)]
    assert cfg.providers[0].concurrency == 2 and cfg.providers[1].concurrency is None
    assert cfg.config_warnings == []


def test_provider_resource_independent_resources_allow_bounds(tmp_path):
    cfg = load_config(write(tmp_path, '[[providers]]\nname = "a"\nbase_url = "http://x/v1"\nresource_id = "engine-a"\nmax_inflight = 1\n'
                                      '[[providers]]\nname = "b"\nbase_url = "http://y/v1"\nresource_id = "engine-b"\nmax_inflight = 64\n'))
    assert [(p.resource.resource_id, p.resource.max_inflight) for p in cfg.providers] == [("engine-a", 1), ("engine-b", 64)]
    assert cfg.config_warnings == []


def test_provider_resource_legacy_config_leaves_new_fields_none(tmp_path):
    cfg = load_config(write(tmp_path, '[[providers]]\nname = "legacy"\nbase_url = "http://x/v1"\nconcurrency = 3\n'))
    p = cfg.providers[0]
    assert p.resource is None and p.concurrency == 3
    assert cfg.config_warnings == []


@pytest.mark.parametrize("fields,bits", [
    ('resource_id = ""\nmax_inflight = 2\n', ("resource_id", "[[providers]]")),
    ('resource_id = " engine-a"\nmax_inflight = 2\n', ("resource_id",)),
    ('resource_id = "engine-a "\nmax_inflight = 2\n', ("resource_id",)),
    ('resource_id = 7\nmax_inflight = 2\n', ("resource_id",)),
    ('resource_id = "engine-a"\n', ("max_inflight",)),
    ('max_inflight = 2\n', ("resource_id",)),
    ('resource_id = "engine-a"\nmax_inflight = 2.5\n', ("max_inflight",)),
    ('resource_id = "engine-a"\nmax_inflight = 2.0\n', ("max_inflight",)),
    ('resource_id = "engine-a"\nmax_inflight = true\n', ("max_inflight",)),
    ('resource_id = "engine-a"\nmax_inflight = false\n', ("max_inflight",)),
    ('resource_id = "engine-a"\nmax_inflight = 0\n', ("max_inflight",)),
    ('resource_id = "engine-a"\nmax_inflight = 65\n', ("max_inflight",)),
    ('resource_id = "engine-a"\nmax_inflight = -1\n', ("max_inflight",)),
])
def test_provider_resource_invalid_fields_refuse_start(tmp_path, fields, bits):
    body = f'[[providers]]\nname = "a"\nbase_url = "http://x/v1"\n{fields}'
    with pytest.raises(ConfigError) as e:
        load_config(write(tmp_path, body))
    msg = str(e.value)
    assert msg.startswith("配置写错了") and all(b in msg for b in bits)


def test_provider_resource_same_id_conflicting_max_inflight_refuses_start(tmp_path):
    body = ('[[providers]]\nname = "a"\nbase_url = "http://x/v1"\nresource_id = "engine-a"\nmax_inflight = 2\n'
            '[[providers]]\nname = "b"\nbase_url = "http://x/v1"\nresource_id = "engine-a"\nmax_inflight = 3\n')
    with pytest.raises(ConfigError) as e:
        load_config(write(tmp_path, body))
    msg = str(e.value)
    assert "resource_id" in msg and "max_inflight" in msg and "engine-a" in msg


def test_provider_duplicate_name_with_explicit_resource_conflict_refuses_start(tmp_path):
    body = ('[[providers]]\nname = "dup"\nbase_url = "http://x/v1"\nresource_id = "engine-a"\nmax_inflight = 2\n'
            '[[providers]]\nname = "dup"\nbase_url = "http://y/v1"\nresource_id = "engine-b"\nmax_inflight = 2\n')
    with pytest.raises(ConfigError) as e:
        load_config(write(tmp_path, body))
    assert "dup" in str(e.value)
