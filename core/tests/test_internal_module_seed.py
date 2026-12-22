from pam.conf.config import load_config
from test_profile_seed import point_at


LEGACY_MODULES = ("relationships", "computer_use", "im_patrol")


def test_internal_seed_pins_legacy_modules_on_first_install(tmp_path, monkeypatch):
    point_at(monkeypatch, tmp_path, "internal")
    config = load_config(tmp_path / "fresh")
    for module_id in LEGACY_MODULES:
        assert config.modules[module_id] is True


def test_internal_seed_preserves_existing_opt_outs(tmp_path, monkeypatch):
    point_at(monkeypatch, tmp_path, "internal")
    config_path = tmp_path / "config.toml"
    original = b"[modules]\nrelationships = false\ncomputer_use = false\nim_patrol = false\n"
    config_path.write_bytes(original)

    config = load_config(tmp_path)
    for module_id in LEGACY_MODULES:
        assert config.modules[module_id] is False
    assert config_path.read_bytes() == original
