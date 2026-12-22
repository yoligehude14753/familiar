# 环境变量覆盖单个设置项（config.env_overrides）：PAM__<SECTION>__<KEY>，按原值类型解析，不碰数组表、不和 PAM_BROWSER_MODE 这类已有变量撞名。
from pam.conf.config import env_overrides, load_config


def test_env_overrides_types():
    raw = {"agent": {"max_steps": 30, "strip_meta_preamble": True}, "schedule": {"timezone": "Asia/Shanghai"}, "providers": [{"name": "p"}]}
    out = env_overrides(raw, {"search": {"backends": ["grok"]}}, {
        "PAM__AGENT__MAX_STEPS": "5", "PAM__AGENT__STRIP_META_PREAMBLE": "false", "PAM__SCHEDULE__TIMEZONE": "123",
        "PAM__SEARCH__BACKENDS": '["bing"]', "PAM__PROVIDERS__NAME": "x", "PAM_BROWSER_MODE": "local", "PAM__AGENT": "x",
        "PAM__FEED__AHA_RADAR_URL": "http://a/b"})
    assert out["agent"] == {"max_steps": 5, "strip_meta_preamble": False}
    assert out["schedule"]["timezone"] == "123"  # 原值是字符串就按字符串
    assert out["search"]["backends"] == ["bing"] and out["feed"]["aha_radar_url"] == "http://a/b"  # 解析不了的字面量当字符串
    assert out["providers"] == [{"name": "p"}] and "browser" not in out
    assert raw["agent"]["max_steps"] == 30  # 不改传入的 dict


def test_load_config_reads_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PAM__AGENT__MAX_STEPS", "7")
    monkeypatch.setenv("PAM__SCHEDULE__TIMEZONE", "Europe/Berlin")
    cfg = load_config(tmp_path)
    assert cfg.max_steps == 7 and cfg.timezone == "Europe/Berlin"
    monkeypatch.delenv("PAM__AGENT__MAX_STEPS")
    assert load_config(tmp_path).max_steps != 7  # 文件里没写进去


def test_switches_false_words_mean_off(tmp_path, monkeypatch):
    """开关项写成 "false"、False、no 都按关；免登录 auto_login 尤其不能被字符串 "false" 打开。"""
    (tmp_path / "config.toml").write_text('[auth]\nauto_login = "false"\n[agent]\nstrip_meta_preamble = "no"\n'
                                          '[feed]\ninclude_machine_status = "off"\n[ideas]\nweb_discovery = "true"\n'
                                          '[modules]\ndiaries = "false"\nfeed = "no"\n[modules.tools]\n"file.write" = "false"\n')
    cfg = load_config(tmp_path)
    assert cfg.auto_login is False and cfg.strip_meta_preamble is False and cfg.include_machine_status is False
    assert cfg.ideas_web_discovery is True
    assert cfg.modules == {"diaries": False, "feed": False} and cfg.tool_switches == {"file.write": False}
    (tmp_path / "config.toml").write_text("")
    for v in ("False", "no", "false", "0"):
        monkeypatch.setenv("PAM__AUTH__AUTO_LOGIN", v)
        assert load_config(tmp_path).auto_login is False, v
    monkeypatch.setenv("PAM__AUTH__AUTO_LOGIN", "yes")
    assert load_config(tmp_path).auto_login is True


def test_switch_unknown_value_errors(tmp_path, monkeypatch):
    import pytest

    (tmp_path / "config.toml").write_text('[auth]\nauto_login = "maybe"\n')
    with pytest.raises(ValueError, match="auto_login"):
        load_config(tmp_path)
    (tmp_path / "config.toml").write_text('[modules]\nfeed = "sure"\n')
    with pytest.raises(ValueError, match="feed"):
        load_config(tmp_path)
    (tmp_path / "config.toml").write_text("")
    monkeypatch.setenv("PAM__AUTH__AUTO_LOGIN", "nope")
    with pytest.raises(ValueError, match="auto_login"):
        load_config(tmp_path)
