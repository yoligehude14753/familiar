# 数据层全量扫描（核心 7：store / datalife / conf）的 A 类修复回归：
#   S7-A1 自动备份写完要读得回来：坏备份不留、不放行换库 / 重置 / 按设备删除；备份空间不够按「空间不够」回。
#   S7-A2 备份说明 / 已忘名单 / 换库标记原子写：写到一半失败时旧文件原样留着。
#   S7-A3 环境变量 PAM_MIN_DISK_GB 写错不让 Core 起不来，也不当 0 / 负数用。
import json
import zipfile

import pytest

import pam.datalife.data_controls as dc
from pam.base import oscompat
from pam.conf.config import load_config
from test_data_controls import req_while_busy, rpc, seed
from test_gateway import client  # noqa: F401  （client 是夹具）

pytestmark = pytest.mark.cfg(modules={"data_controls": True})


@pytest.fixture(autouse=True)
def _module_on(app):
    app.modules.set("data_controls", True)


# ---------- S7-A1 ----------

def test_backup_is_read_back_and_kept(app):
    seed(app)
    b = dc.make_backup(app, "import")
    p = app.cfg.data_dir / "backups" / f"{b['backup_id']}.zip"
    dc.verify_backup(p)  # 好的备份通过
    assert p.is_file() and json.loads(p.with_suffix(".json").read_text(encoding="utf-8"))["backup_id"] == b["backup_id"]


def test_corrupt_backup_is_refused_and_not_kept(app, monkeypatch):
    """备份写出来是坏的（盘出错、压缩包被截）：不留下这份备份、也不留说明文件，让调用方知道没有回退点。"""
    seed(app)
    real = dc.build_archive

    def torn(a, out, formats=True):
        m = real(a, out, formats)
        data = out.read_bytes()
        out.write_bytes(data[: len(data) // 2])  # 压缩包被截断
        return m

    monkeypatch.setattr(dc, "build_archive", torn)
    with pytest.raises(dc.BackupBad):
        dc.make_backup(app, "reset")
    d = app.cfg.data_dir / "backups"
    assert not list(d.glob("bak_*.zip")) and not list(d.glob("bak_*.json"))


def test_backup_with_unhealthy_db_is_refused(tmp_path):
    z = tmp_path / "bak.zip"
    import sqlite3
    db = tmp_path / "pam.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE t(x)")
    c.commit()
    c.close()
    raw = bytearray(db.read_bytes())
    raw[100:140] = b"\xff" * 40  # 页头被写坏
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("pam.db", bytes(raw))
    with pytest.raises(dc.BackupBad):
        dc.verify_backup(z)


@pytest.mark.parametrize("language,settings", [("zh", "设置 › 备份与重置"), ("en", "Settings › Backup & reset")])
async def test_reset_does_not_touch_data_when_backup_is_bad(client, app, monkeypatch, language, settings):  # noqa: F811
    app.cfg.language = language
    seed(app)
    tok, w = await rpc(client, app)

    def bad(zpath):
        raise dc.BackupBad("测试 /tmp/backup-private")

    monkeypatch.setattr(dc, "verify_backup", bad)
    r = await req_while_busy(w, "data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app)})
    assert r["error"]["code"] == "backup_failed"
    assert settings in r["error"]["message"]
    assert all(word not in r["error"]["message"] for word in ("Core", "测试", "/tmp/backup-private"))
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")  # 一点没动
    assert not (app.cfg.data_dir / dc.MARK).exists()


# ---------- S7-A2 ----------

def test_expire_marks_survive_a_failed_write(app, monkeypatch):
    seed(app)
    b = dc.make_backup(app, "import")
    side = (app.cfg.data_dir / "backups" / f"{b['backup_id']}.json")
    before = side.read_text(encoding="utf-8")

    def boom(src, dst, *a, **k):
        raise OSError("disk")

    monkeypatch.setattr(oscompat, "replace", boom)
    with pytest.raises(OSError):
        dc.expire_backups(app, False)
    assert side.read_text(encoding="utf-8") == before  # 说明文件没变成半截 / 空的
    monkeypatch.undo()
    dc.expire_backups(app, False)
    assert json.loads(side.read_text(encoding="utf-8"))["expires_at"] > 0  # 正常路径照常标 30 天

# ---------- S7-A3 ----------

@pytest.mark.parametrize("v", ["abc", "-5", "99999", "nan"])
def test_bad_min_disk_env_falls_back_with_warning(tmp_path, monkeypatch, v):
    monkeypatch.setenv("PAM_MIN_DISK_GB", v)
    cfg = load_config(tmp_path)
    assert cfg.min_disk_gb == 20 and any("PAM_MIN_DISK_GB" in w for w in cfg.config_warnings)


def test_good_min_disk_env_and_file_value(tmp_path, monkeypatch):
    monkeypatch.setenv("PAM_MIN_DISK_GB", "35")
    assert load_config(tmp_path).min_disk_gb == 35
    monkeypatch.setenv("PAM_MIN_DISK_GB", "0")  # 0 = 不检查（测试夹具这样设），不是写错
    cfg = load_config(tmp_path)
    assert cfg.min_disk_gb == 0 and not any("PAM_MIN_DISK_GB" in w for w in cfg.config_warnings)
    monkeypatch.setenv("PAM_MIN_DISK_GB", "")  # systemd 空值：默认，不报
    cfg = load_config(tmp_path)
    assert cfg.min_disk_gb == 20 and not any("PAM_MIN_DISK_GB" in w for w in cfg.config_warnings)
    (tmp_path / "config.toml").write_text("[system]\nmin_disk_gb = 12\n")
    monkeypatch.setenv("PAM_MIN_DISK_GB", "abc")
    assert load_config(tmp_path).min_disk_gb == 12  # 文件里写了就以文件为准
