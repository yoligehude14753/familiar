"""Windows 编码：Core 启动时统一设好 UTF-8（标准流、日志 handler 的流、子进程环境）。
逻辑用 monkeypatch 在任何系统上都能测；真的按 GBK 重定向的那条只在 Windows 上跑。"""
from __future__ import annotations

import io
import logging
import os
import subprocess
import sys

import pytest

from pam.base import oscompat
from pam.guard import subproc


def gbk_stream():
    return io.TextIOWrapper(io.BytesIO(), encoding="gbk", errors="strict")


def test_utf8_stdio_reconfigures_all_three(monkeypatch):
    i, o, e = gbk_stream(), gbk_stream(), gbk_stream()
    monkeypatch.setattr(sys, "stdin", i)
    monkeypatch.setattr(sys, "stdout", o)
    monkeypatch.setattr(sys, "stderr", e)
    oscompat.utf8_stdio()
    for s in (i, o, e):
        assert s.encoding.lower().replace("-", "") == "utf8"
    o.write("中文 🙂")  # GBK 下表情会抛 UnicodeEncodeError
    o.flush()
    assert o.buffer.getvalue().decode("utf-8") == "中文 🙂"


def test_utf8_logging_fixes_stream_handler_bound_before(monkeypatch):
    s = gbk_stream()
    lg = logging.getLogger("pam.test.utf8")
    h = logging.StreamHandler(s)
    lg.addHandler(h)
    try:
        oscompat.utf8_logging(lg)
        lg.warning("日志里的中文 🙂")
        h.flush()
        assert "日志里的中文 🙂" in s.buffer.getvalue().decode("utf-8")
    finally:
        lg.removeHandler(h)


def test_utf8_runtime_sets_environment_without_overriding(monkeypatch):
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    monkeypatch.setenv("PYTHONIOENCODING", "latin-1")
    oscompat.utf8_runtime()
    assert os.environ["PYTHONUTF8"] == "1"
    assert os.environ["PYTHONIOENCODING"] == "latin-1"  # 用户显式设的不覆盖
    monkeypatch.delenv("PYTHONUTF8", raising=False)  # 不让 setdefault 的结果漏到别的用例


def test_child_env_adds_utf8_but_keeps_explicit_and_none(monkeypatch):
    # B5 / C5-11：child_env(None) 不再是「继承整份环境」（那是密钥继承的入口），而是安全基础变量白名单
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-should-not-leak")
    base = oscompat.child_env(None)
    assert isinstance(base, dict) and "TAVILY_API_KEY" not in base
    assert base["PYTHONUTF8"] == "1" and base["PYTHONIOENCODING"] == "utf-8"
    e = oscompat.child_env({"A": "1"})
    assert e["PYTHONUTF8"] == "1" and e["PYTHONIOENCODING"] == "utf-8" and e["A"] == "1"
    assert oscompat.child_env({"PYTHONUTF8": "0"})["PYTHONUTF8"] == "0"


def test_subproc_run_sync_passes_utf8_env_to_python_child(monkeypatch):
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    code = "import os,sys;sys.stdout.write(os.environ.get('PYTHONUTF8','')+os.environ.get('PYTHONIOENCODING',''))"
    r = subproc.run_sync([sys.executable, "-c", code], timeout=30, env={k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}, text=True)
    assert r.stdout == "1utf-8"


async def test_subproc_run_passes_utf8_env(monkeypatch):
    code = "import os,sys;sys.stdout.write(os.environ.get('PYTHONUTF8',''))"
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    rc, out, _, _ = await subproc.run([sys.executable, "-c", code], 30, env=env)
    assert rc == 0 and out == b"1"


@pytest.mark.skipif(sys.platform != "win32", reason="只有 Windows 默认本地代码页")
def test_windows_redirected_child_writes_utf8_after_runtime():
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    code = "from pam import oscompat;oscompat.utf8_runtime();print('中文 🙂')"
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, timeout=60)
    assert r.stdout.decode("utf-8").strip() == "中文 🙂"


# ---- 入口不是 UTF-8 模式（console script `pam` / python -m pam.cli 没带 -X utf8）：不再重起，靠所有文本读写显式 encoding（N19）----
# 显式编码的两处落点：exec_powershell 的命令头 PS_HEAD 把写文件 cmdlet 默认成 UTF-8；deploy_config 读写都显式 utf-8
def test_exec_powershell_writes_files_as_utf8():
    from pam.runtime import procs

    for cmdlet in ("Out-File", "Set-Content", "Add-Content", "Export-Csv"):
        assert cmdlet in procs.PS_HEAD
    assert "PSDefaultParameterValues" in procs.PS_HEAD and "utf8" in procs.PS_HEAD


def test_deploy_config_reads_and_writes_utf8(tmp_path, monkeypatch):
    from pathlib import Path

    from pam.conf import deploy_config

    seen = []
    rd, wr = Path.read_text, Path.write_text
    monkeypatch.setattr(Path, "read_text", lambda self, encoding=None, errors=None: (seen.append(encoding), rd(self, encoding="utf-8", errors=errors))[1])
    monkeypatch.setattr(Path, "write_text", lambda self, data, encoding=None, errors=None, newline=None: (seen.append(encoding), wr(self, data, encoding="utf-8", errors=errors, newline=newline))[1])
    cfg = tmp_path / "config.toml"
    cfg.write_text("# 中文注释 ›\n", encoding="utf-8")
    seen.clear()
    deploy_config.main(["win-solo", "--config", str(cfg), "--port", "18899"])
    assert seen and all(e == "utf-8" for e in seen)  # 不写 encoding 在 GBK 的 Windows 上读 / 写含 › 的配置会抛错
