"""familiar.env：地址与口令的唯一来源（core/src/pam/conf/familiar_env.py）。
覆盖：解析、写了就用 / 没写用默认 / 空值规则、没有任何优先级（进程环境变量不是来源）、${NAME} 默认值、改写保留注释并 0600、
安装包默认文件落到数据目录（seed）、登记口令默认是兼容口令、旧版 kv / config.toml 的值迁一次且迁完不会被旧值迁回来。
不连网。uv run pytest tests/test_familiar_env.py"""
import stat

import pytest

from pam.conf import config_table, familiar_env


def test_parse_comments_quotes_export_and_last_wins():
    text = '# c\nPAM_A=1\nexport PAM_B="x y"\n  PAM_C = \'z\'\nPAM_D=\nPAM_A=2\nbad line\n9X=1\n'
    assert familiar_env.parse(text) == {"PAM_A": "2", "PAM_B": "x y", "PAM_C": "z", "PAM_D": ""}


def test_written_value_wins_unwritten_is_default_and_env_is_not_a_source(tmp_path, monkeypatch):
    monkeypatch.setenv("PAM_RELAY_URL", "https://from-process-env.example")  # 进程环境变量不再是来源
    monkeypatch.setenv("HA_RELAY_URL", "https://old-name.example")
    assert familiar_env.get("PAM_RELAY_URL", tmp_path) == config_table.default("PAM_RELAY_URL")
    assert familiar_env.source("PAM_RELAY_URL", tmp_path) == "default"
    (tmp_path / "familiar.env").write_text("PAM_RELAY_URL=https://mine.example\n", encoding="utf-8")
    assert familiar_env.get("PAM_RELAY_URL", tmp_path) == "https://mine.example"
    assert familiar_env.source("PAM_RELAY_URL", tmp_path) == "file"
    (tmp_path / "familiar.env").write_text("# PAM_RELAY_URL=https://mine.example\n", encoding="utf-8")  # 注释不算写了
    assert familiar_env.source("PAM_RELAY_URL", tmp_path) == "default"


def test_blank_rule_default_vs_empty(tmp_path):
    (tmp_path / "familiar.env").write_text("PAM_RELAY_URL=\nPAM_SHARE_RELAY_URL=\n", encoding="utf-8")
    assert familiar_env.get("PAM_RELAY_URL", tmp_path) == config_table.default("PAM_RELAY_URL"), "多数变量：写成空 = 当没写"
    assert familiar_env.source("PAM_RELAY_URL", tmp_path) == "default"
    assert familiar_env.get("PAM_SHARE_RELAY_URL", tmp_path) == "" and familiar_env.source("PAM_SHARE_RELAY_URL", tmp_path) == "file", "共享通道：写成空 = 明确不用"


def test_default_references_follow_the_written_site(tmp_path):
    assert familiar_env.get("PAM_DIST_URL", tmp_path).startswith(config_table.default("PAM_SITE_URL") + "/v1/app")
    (tmp_path / "familiar.env").write_text("PAM_SITE_URL=https://site.example\n", encoding="utf-8")
    assert familiar_env.get("PAM_DIST_URL", tmp_path).startswith("https://site.example/v1/app"), "没写的 PAM_DIST_URL 跟着站点变"


def test_join_token_defaults_to_the_compat_token_when_missing_unwritten_or_blank(tmp_path):
    compat = config_table.var("PAM_RELAY_JOIN_TOKEN")["default"]
    assert compat == "familiar-join-v1" and config_table.var("PAM_RELAY_JOIN_TOKEN")["public_default"] is True
    assert familiar_env.get("PAM_RELAY_JOIN_TOKEN", tmp_path) == compat, "没有 familiar.env"
    (tmp_path / "familiar.env").write_text("PAM_SITE_URL=https://site.example\n# PAM_RELAY_JOIN_TOKEN=whatever\n", encoding="utf-8")
    assert familiar_env.get("PAM_RELAY_JOIN_TOKEN", tmp_path) == compat, "没写 / 注释着"
    (tmp_path / "familiar.env").write_text("PAM_RELAY_JOIN_TOKEN=\n", encoding="utf-8")
    assert familiar_env.get("PAM_RELAY_JOIN_TOKEN", tmp_path) == compat, "写成空 = 当没写，不会发出空口令"
    (tmp_path / "familiar.env").write_text("PAM_RELAY_JOIN_TOKEN=mine-1\n", encoding="utf-8")
    assert familiar_env.get("PAM_RELAY_JOIN_TOKEN", tmp_path) == "mine-1"


def test_update_keeps_comments_is_atomic_and_private(tmp_path):
    familiar_env.update(tmp_path, {"PAM_RELAY_URL": "https://mine.example", "PAM_RELAY_JOIN_TOKEN": "tok-1"})
    p = tmp_path / "familiar.env"
    text = p.read_text(encoding="utf-8")
    assert "# PAM_SITE_URL=" in text, "第一次写从全部注释的模板起头"
    assert stat.S_IMODE(p.stat().st_mode) == 0o600 and not list(tmp_path.glob("*.tmp"))
    familiar_env.update(tmp_path, {"PAM_RELAY_URL": "https://two.example"})
    assert familiar_env.get("PAM_RELAY_URL", tmp_path) == "https://two.example"
    assert familiar_env.get("PAM_RELAY_JOIN_TOKEN", tmp_path) == "tok-1", "没提到的变量不动"
    familiar_env.update(tmp_path, {"PAM_RELAY_URL": None})  # None = 删掉这行，回默认
    assert familiar_env.source("PAM_RELAY_URL", tmp_path) == "default"
    assert text.count("PAM_RELAY_URL=https://mine.example") == 1
    with pytest.raises(ValueError):
        familiar_env.update(tmp_path, {"PAM_RELAY_URL": "a\nb"})


def test_seed_copies_the_package_default_once_and_never_overwrites(tmp_path):
    pkg = tmp_path / "pkg.env"
    pkg.write_text("PAM_RELAY_JOIN_TOKEN=pkg-token\n", encoding="utf-8")
    data = tmp_path / "data"
    assert familiar_env.seed(data, package=pkg) is True
    assert familiar_env.get("PAM_RELAY_JOIN_TOKEN", data) == "pkg-token"
    (data / "familiar.env").write_text("PAM_RELAY_URL=https://mine.example\n", encoding="utf-8")
    assert familiar_env.seed(data, package=pkg) is False, "已有文件（用户改过的）不能被换掉"
    assert familiar_env.get("PAM_RELAY_JOIN_TOKEN", data) == config_table.default("PAM_RELAY_JOIN_TOKEN"), "不会把包里的默认再合进来（只在第一次）"
    other = tmp_path / "other"
    assert familiar_env.seed(other, package=tmp_path / "missing.env") is True, "没有包默认文件 = 全部注释的模板"
    assert not [k for k in familiar_env.read(other)]


class KV(dict):
    def get_(self, k):
        return self.get(k)

    def set_(self, k, v):
        if v is None:
            self.pop(k, None)
        else:
            self[k] = v


@pytest.mark.parametrize("old_token_line", [b"", b"# PAM_RELAY_JOIN_TOKEN=example\r\n", b'export PAM_RELAY_JOIN_TOKEN = ""\r\n'])
def test_packaged_join_token_backfill_preserves_existing_bytes_and_mode(tmp_path, caplog, old_token_line):
    package = tmp_path / "package.env"
    package.write_text("PAM_RELAY_URL=https://relay.example\nPAM_RELAY_JOIN_TOKEN=fixture-key\n", encoding="utf-8")
    env_file = familiar_env.path(tmp_path)
    original = b"PAM_RELAY_URL=https://relay.example/\r\n" + old_token_line + b"# Keep this last line"
    env_file.write_bytes(original)
    env_file.chmod(0o640)
    kv = KV()

    with caplog.at_level("INFO", logger="pam.familiar_env"):
        assert familiar_env.migrate_packaged_join_token(tmp_path, kv.get_, kv.set_, package=package)
    assert env_file.read_bytes() == original + b"\r\nPAM_RELAY_JOIN_TOKEN=fixture-key\r\n"
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o640
    assert "fixture-key" not in caplog.text
    assert kv[familiar_env.JOIN_TOKEN_MIGRATED] == "1"

    env_file.write_bytes(original)
    assert not familiar_env.migrate_packaged_join_token(tmp_path, kv.get_, kv.set_, package=package)
    assert env_file.read_bytes() == original


@pytest.mark.parametrize("relay, existing_token, bundled_token, marked", [
    ("https://relay.example", "my-key", "fixture-key", True),
    ("https://another.example", "", "fixture-key", False),
    ("https://relay.example", "", "", False),
    ("https://relay.example", "", "invalid fixture key", False),
])
def test_packaged_join_token_backfill_skips_ineligible_config(tmp_path, relay, existing_token, bundled_token, marked):
    package = tmp_path / "package.env"
    package.write_text(f"PAM_RELAY_URL=https://relay.example\nPAM_RELAY_JOIN_TOKEN={bundled_token}\n", encoding="utf-8")
    env_file = familiar_env.path(tmp_path)
    original = f"PAM_RELAY_URL={relay}\nPAM_RELAY_JOIN_TOKEN={existing_token}\n"
    env_file.write_text(original, encoding="utf-8")
    kv = KV()

    assert not familiar_env.migrate_packaged_join_token(tmp_path, kv.get_, kv.set_, package=package)
    assert env_file.read_text(encoding="utf-8") == original
    assert (familiar_env.JOIN_TOKEN_MIGRATED in kv) is marked


def test_startup_preserves_custom_relay_from_legacy_configuration(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from pam.datalife.base_services import seed_familiar_env

    class CoreStub:
        def __init__(self, kv):
            self.cfg = SimpleNamespace(data_dir=tmp_path)
            self.db = SimpleNamespace(kv_get=kv.get_, kv_set=kv.set_)

    kv = KV({"relay.custom_url": "https://custom.example"})
    core = CoreStub(kv)
    package = tmp_path / "package.env"
    package.write_text("PAM_RELAY_URL=https://relay.example\nPAM_RELAY_JOIN_TOKEN=fixture-key\n", encoding="utf-8")
    monkeypatch.setattr(familiar_env, "package_default", lambda: package)

    seed_familiar_env(core, None)

    assert familiar_env.get("PAM_RELAY_URL", tmp_path) == "https://custom.example"
    assert familiar_env.explicit("PAM_RELAY_JOIN_TOKEN", tmp_path) is None


def test_selfupdate_sites_come_from_familiar_env_dist_url(tmp_path):
    """Core 自己查新版的公开站点 = familiar.env 的 PAM_DIST_URL（和安装脚本同一个变量），不再有 update.toml 里的另一份"""
    from types import SimpleNamespace

    from pam.datalife import selfupdate

    app = SimpleNamespace(cfg=SimpleNamespace(data_dir=str(tmp_path)))
    default = selfupdate.bases(app)
    assert default[0] == config_table.default("PAM_SITE_URL") + "/v1/app" and len(default) == 1 and all(b.startswith("https://") for b in default)
    familiar_env.update(tmp_path, {"PAM_SITE_URL": "https://site.example/"})
    assert selfupdate.bases(app)[0] == "https://site.example/v1/app", "改了站点，没写的 PAM_DIST_URL 跟着变"
    familiar_env.update(tmp_path, {"PAM_DIST_URL": "https://dist.example/v1/app http://insecure.example/v1/app"})
    assert selfupdate.bases(app) == ["https://dist.example/v1/app"], "只收 https"
    assert "public" not in selfupdate.design.policy("update").data, "update.toml 里不再有另一份下载站"


def test_migrate_legacy_moves_old_places_once_and_not_back(tmp_path):
    (tmp_path / "config.toml").write_text('[gateway]\nrelay_suggest = "https://toml.example"\nrelay_join_token = "toml-key"\n[compute_share]\nrelay_url = "https://toml-share.example"\n', encoding="utf-8")
    kv = KV({"relay.custom_url": "https://settings.example", "relay.custom_key": "ui-key"})
    moved = familiar_env.migrate_legacy(tmp_path, kv.get_, kv.set_)
    assert set(moved) == {"PAM_RELAY_URL", "PAM_RELAY_JOIN_TOKEN", "PAM_SHARE_RELAY_URL"}
    assert familiar_env.get("PAM_RELAY_URL", tmp_path) == "https://settings.example", "设置页存的优先于 config.toml（同旧版顺序）"
    assert familiar_env.get("PAM_RELAY_JOIN_TOKEN", tmp_path) == "ui-key"
    assert familiar_env.get("PAM_SHARE_RELAY_URL", tmp_path) == "https://toml-share.example"
    assert "relay.custom_url" not in kv and kv[familiar_env.MIGRATED] == "1"
    familiar_env.update(tmp_path, {"PAM_RELAY_URL": None})
    kv["relay.custom_url"] = "https://stale.example"
    assert familiar_env.migrate_legacy(tmp_path, kv.get_, kv.set_) == []
    assert familiar_env.source("PAM_RELAY_URL", tmp_path) == "default", "迁过一次之后不会被旧值迁回来"


def test_migrate_legacy_skips_bad_old_values_and_keeps_written_ones(tmp_path):
    familiar_env.update(tmp_path, {"PAM_RELAY_URL": "https://already.example"})
    kv = KV({"relay.custom_url": "https://old.example", "share.relay_url": "not a url"})
    assert familiar_env.migrate_legacy(tmp_path, kv.get_, kv.set_) == []
    assert familiar_env.get("PAM_RELAY_URL", tmp_path) == "https://already.example", "familiar.env 里已经写了的不被旧值盖"
    assert familiar_env.source("PAM_SHARE_RELAY_URL", tmp_path) == "default", "不合格的旧值不迁"


def test_upgrade_drill_old_data_dir_migrates_once_and_loses_neither_address_nor_token(app):
    d = app.cfg.data_dir
    (d / "familiar.env").unlink(missing_ok=True)
    (d / "config.toml").write_text('[gateway]\nrelay_suggest = "https://old-relay.example"\nrelay_join_token = "old-toml-key"\n', encoding="utf-8")
    app.db.kv_set("relay.custom_key", "old-ui-key")
    app.db.kv_set(familiar_env.MIGRATED, None)
    familiar_env.seed(d)
    assert set(familiar_env.migrate_legacy(d, app.db.kv_get, app.db.kv_set)) == {"PAM_RELAY_URL", "PAM_RELAY_JOIN_TOKEN"}
    from pam.mesh.self_relay import join_token

    assert familiar_env.get("PAM_RELAY_URL", d) == "https://old-relay.example" and join_token(app) == "old-ui-key"
    assert app.db.kv_get("relay.custom_key") is None and app.db.kv_get(familiar_env.MIGRATED) == "1"
    before = familiar_env.path(d).read_text(encoding="utf-8")
    assert familiar_env.migrate_legacy(d, app.db.kv_get, app.db.kv_set) == [] and familiar_env.path(d).read_text(encoding="utf-8") == before, "第二次启动不再迁、不改文件"
    from pam.conf.config import load_config

    cfg = load_config(d)
    assert sum("relay_suggest" in w for w in cfg.config_warnings) == 1, "config.toml 里的旧行不再读取，只提示一次，启动不报错"


def test_upgrade_with_no_old_token_anywhere_keeps_sending_the_compat_token(app):
    d = app.cfg.data_dir
    (d / "familiar.env").unlink(missing_ok=True)
    familiar_env.seed(d)
    app.db.kv_set(familiar_env.MIGRATED, None)
    assert familiar_env.migrate_legacy(d, app.db.kv_get, app.db.kv_set) == []
    from pam.mesh.self_relay import join_token

    assert join_token(app) == "familiar-join-v1"
