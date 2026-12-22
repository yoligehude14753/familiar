# ops/entry_spec.py：SMOKE_ENTRIES 的统一解析（ops/smoke_entries.py 与 e2e/test_smoke.py 共用）。0.3.6 发版时两边各解各的——smoke_entries 把
# "cf=https://…" 整串当 URL 报 InvalidUrlClientError 误判部署失败；0.3.7 e2e 只有 cf 入口、没口令，用空口令在公网入口登录 401 误报。
# 这里锁住：两种写法都认、{host} 替换、局域网入口判定；以及 e2e 的基准入口选择（口令 > 局域网免口令 > skip 说明原因）。
import importlib.util
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# ops/entry_spec.py 是 smoke / e2e 入口解析的私有件，不进开源仓；本文件验的就是它的解析口径，缺席即整模块跳过。
if not (ROOT / "ops" / "entry_spec.py").is_file():
    pytest.skip("ops 入口解析不在开源仓（私有覆盖层注入）", allow_module_level=True)
sys.path.insert(0, str(ROOT / "ops"))
from entry_spec import is_lan_url, parse_entries  # noqa: E402


def test_parse_name_eq_url_space_or_comma():
    want = [("lan", "http://192.168.199.118:18810"), ("cf", "https://familiar.yoliyoli.uk")]
    assert parse_entries("lan=http://192.168.199.118:18810 cf=https://familiar.yoliyoli.uk") == want
    assert parse_entries("lan=http://192.168.199.118:18810,cf=https://familiar.yoliyoli.uk/") == want  # 逗号、末尾 / 都行
    assert parse_entries("  lan=http://192.168.199.118:18810 ,\n cf=https://familiar.yoliyoli.uk ") == want


def test_parse_plain_urls_keep_url_as_name():
    # smoke_entries.py 原来的「逗号分隔纯 URL」继续可用，名字就是地址（打印不变）
    assert parse_entries("http://192.168.199.118:18810,https://familiar.yoliyoli.uk") == [
        ("http://192.168.199.118:18810", "http://192.168.199.118:18810"), ("https://familiar.yoliyoli.uk", "https://familiar.yoliyoli.uk")]
    # 混用也行；查询串里的 = 不当成「名=」
    assert parse_entries("x=https://a.example/?q=1=2 https://b.example/?a=b") == [("x", "https://a.example/?q=1=2"), ("https://b.example/?a=b", "https://b.example/?a=b")]


def test_parse_host_placeholder_empty_and_dup():
    assert parse_entries("http://{host}:18810 relay=https://r.example/h/abc/", "h1") == [("http://h1:18810", "http://h1:18810"), ("relay", "https://r.example/h/abc")]
    assert parse_entries("") == [] and parse_entries(None) == [] and parse_entries(" , ") == []
    assert parse_entries("a=http://x a=http://y") == [("a", "http://y")]  # 同名后者覆盖，位置按首次出现


def test_is_lan():
    assert is_lan_url("http://192.168.199.118:18810") and is_lan_url("http://10.10.11.198:18810") and is_lan_url("http://172.31.0.2") and is_lan_url("http://localhost:1")
    assert not is_lan_url("https://192.168.1.1") and not is_lan_url("http://100.87.251.9:18810") and not is_lan_url("https://familiar.yoliyoli.uk") and not is_lan_url("http://172.32.0.1")


@pytest.fixture
def smoke(monkeypatch, tmp_path):
    """按给定 SMOKE_ENTRIES / 口令文件加载 e2e/test_smoke.py（连同它的 conftest），只拿 _login_entry，不收集里面的用例。"""
    def load(entries: str, passphrase: str | None):
        pf = tmp_path / "pass"
        pf.write_text(passphrase or "")
        monkeypatch.setenv("SMOKE_ENTRIES", entries)
        monkeypatch.setenv("E2E_PASS_FILE", str(pf))
        saved = sys.modules.get("conftest")
        try:
            cf = importlib.util.spec_from_file_location("conftest", ROOT / "e2e/conftest.py")
            conftest = importlib.util.module_from_spec(cf)
            sys.modules["conftest"] = conftest
            cf.loader.exec_module(conftest)
            sp = importlib.util.spec_from_file_location("e2e_test_smoke", ROOT / "e2e/test_smoke.py")
            m = importlib.util.module_from_spec(sp)
            sp.loader.exec_module(m)
        finally:
            if saved is not None:
                sys.modules["conftest"] = saved
            else:
                sys.modules.pop("conftest", None)
        return m
    return load


def test_login_entry_prefers_passphrase_then_loopback(smoke):
    m = smoke("cf=https://familiar.yoliyoli.uk lan=http://192.168.199.118:18810", "secret")
    assert m._login_entry() == ("cf", "https://familiar.yoliyoli.uk")  # 有口令：第一条就能登录
    m = smoke("cf=https://familiar.yoliyoli.uk lan=http://192.168.199.118:18810 me=http://127.0.0.1:18810", None)
    assert m._login_entry() == ("me", "http://127.0.0.1:18810")  # 没口令：只认 Core 本机回环（局域网 internal 免口令会 401）
    assert m.ENTRIES[0] == ("cf", "https://familiar.yoliyoli.uk")  # 基准比对（S1/S4）仍是第一条


def test_login_entry_falls_back_to_tunnelled_url(smoke, monkeypatch):
    monkeypatch.setenv("E2E_URL", "http://127.0.0.1:40123")  # E2E_SSH 隧道开好后 conftest 的 URL 就是这样的本机地址
    m = smoke("cf=https://familiar.yoliyoli.uk lan=http://192.168.199.118:18810", None)
    assert m._login_entry() == ("本机", "http://127.0.0.1:40123")


@pytest.mark.parametrize("entries", ["cf=https://familiar.yoliyoli.uk", "cf=https://familiar.yoliyoli.uk lan=http://192.168.199.118:18810"])
def test_login_entry_skips_without_passphrase_or_loopback(smoke, monkeypatch, entries):
    monkeypatch.setenv("E2E_URL", "http://192.168.199.118:18810")
    m = smoke(entries, None)
    with pytest.raises(pytest.skip.Exception) as e:
        m._login_entry()
    assert "cf" in str(e.value) and "E2E_PASS_FILE" in str(e.value) and "E2E_SSH" in str(e.value)


def test_default_entries_when_unset(smoke, monkeypatch):
    m = smoke("", "p")
    assert m.ENTRIES == [("core", os.environ.get("E2E_URL", "http://127.0.0.1:18840"))]
