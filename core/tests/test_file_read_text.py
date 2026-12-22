# T-152 模型读文件：GBK 等非 UTF-8 按端上预览同样回落、旧版 Office 走转换、大文件按行流式读、超过 2000 行 / 50KB 截断时写明截在哪和还剩多少。
# 用法：cd core && uv run pytest tests/test_file_read_text.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import os
import stat
import sys
from pathlib import Path

from pam.base import textread
from pam.base.tool_api import ToolContext


def _read(app, **a):
    t = app.tools.get("file.read", a)
    return t.handler(app, ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)


async def test_gbk_text_falls_back_like_preview(app):
    app.ws.path("uploads/2026-11-12").mkdir(parents=True)
    app.ws.path("uploads/2026-11-12/f1-账单.txt").write_bytes("第一行：房租\n第二行：水电\n".encode("gbk"))
    r = await _read(app, path="uploads/2026-11-12/f1-账单.txt")
    assert "error" not in r
    assert r["content"] == "第一行：房租\n第二行：水电" and r["lines"] == "1-2/2"
    assert r["encoding"] == "gb18030" and "truncated" not in r
    assert app.ws.read("uploads/2026-11-12/f1-账单.txt").startswith("第一行")  # 工作区读也回落


async def test_binary_file_is_reported_not_garbled(app):
    app.ws.path("blob.bin").write_bytes(b"\x00\x01\x02" * 100)
    r = await _read(app, path="blob.bin")
    assert "二进制" in r["error"]


async def test_large_file_streams_and_tells_whats_left(app, monkeypatch):
    p = app.ws.path("big.log")
    with open(p, "w") as f:
        for i in range(1, 50001):
            f.write(f"line {i}\n")
    monkeypatch.setattr(Path, "read_bytes", lambda self: (_ for _ in ()).throw(AssertionError("整份读进内存了")))
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(AssertionError("整份读进内存了")))
    r = await _read(app, path="big.log", offset=100, limit=10)
    assert r["content"].splitlines() == [f"line {i}" for i in range(100, 110)]
    assert r["lines"] == "100-109/50000"
    assert r["truncated"] and r["next_offset"] == 110 and "后面还有 49891 行" in r["note"]


async def test_byte_cap_cut_is_marked(app):
    rows = ["字" * 300 for _ in range(100)]  # 每行 900 字节、共约 88KB：50KB 减去说明余量，放下前 54 个整行
    app.ws.path("long.md").write_text("\n".join(rows) + "\n")
    r = await _read(app, path="long.md")
    assert r["content"].splitlines() == rows[:54]  # 只给整行，不切半行
    assert len(r["content"].encode("utf-8")) <= 51200
    assert r["truncated"] and r["next_offset"] == 55
    assert r["lines"] == "1-54/100"
    assert "49152 字节上限" in r["note"] and "后面还有 46 行" in r["note"] and "offset=55" in r["note"]
    nxt = await _read(app, path="long.md", offset=r["next_offset"])
    assert nxt["content"].startswith("字" * 300) and "truncated" not in nxt and nxt["lines"] == "55-100/100"


async def test_single_huge_line_skips_ahead(app):
    app.ws.path("one.json").write_text("x" * 200000 + "\nafter\n")
    r = await _read(app, path="one.json")
    assert len(r["content"].encode("utf-8")) == 49152
    assert r["next_offset"] == 2 and "第 1 行太长" in r["note"]
    assert (await _read(app, path="one.json", offset=2))["content"] == "after"


async def test_single_huge_multibyte_line_not_split_mid_char(app):
    app.ws.path("cn.txt").write_text("字" * 30000 + "\n")
    r = await _read(app, path="cn.txt")
    assert r["content"] == "字" * (49152 // 3)  # 按序列化字节预算留整字
    assert r["next_offset"] == 2 and "第 1 行太长" in r["note"]


def test_limit_never_exceeds_result_max_lines():
    r = textread.read_lines("\n".join(f"r{i}" for i in range(1, 5001)), 1, 5000)
    assert r["lines"] == "1-2000/5000" and r["next_offset"] == 2001 and "offset=2001" in r["note"]


def test_device_text_gets_same_marks():
    r = textread.read_lines("\n".join(f"r{i}" for i in range(1, 1001)), 1, 400)
    assert r["lines"] == "1-400/1000" and r["next_offset"] == 401 and "后面还有 600 行" in r["note"]


async def test_legacy_office_without_converter(app, monkeypatch):
    import shutil

    app.ws.path("old.doc").write_bytes(b"\xd0\xcf\x11\xe0" + b"\x00" * 64)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    r = await _read(app, path="old.doc")
    assert "旧版 Office" in r["error"] and ".docx" in r["error"]


async def test_legacy_office_converted_then_outlined(app, tmp_path, monkeypatch):
    from docx import Document

    made = tmp_path / "made.docx"
    d = Document()
    d.add_heading("季度汇报", 1)
    d.add_paragraph("收入同比增长")
    d.save(made)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "soffice"  # 假 LibreOffice：把准备好的 docx 放进 --outdir
    fake.write_text(f"#!{sys.executable}\nimport shutil, sys\na = sys.argv\nout = a[a.index('--outdir') + 1]\n"
                    f"src = a[-1].rsplit('/', 1)[-1].rsplit('.', 1)[0]\nshutil.copy({str(made)!r}, out + '/' + src + '.docx')\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    app.ws.path("old.doc").write_bytes(b"\xd0\xcf\x11\xe0" + b"\x00" * 64)
    r = await _read(app, path="old.doc")
    assert "error" not in r, r
    assert "收入同比增长" in r["text"] and r["headings"][0]["text"] == "季度汇报" and "旧版 Office" in r["note"]


async def test_legacy_office_conversion_is_killed_when_the_turn_is_cancelled(app, tmp_path, monkeypatch):
    """R-11：转换中途用户停止（取消），soffice 不能留成孤儿；以前只有超时才 kill。"""
    import asyncio

    bindir = tmp_path / "bin"
    bindir.mkdir()
    pidfile = tmp_path / "soffice.pid"
    fake = bindir / "soffice"  # 假 LibreOffice：记下自己的 pid，然后一直睡
    fake.write_text(f"#!{sys.executable}\nimport os, time\nopen({str(pidfile)!r}, 'w').write(str(os.getpid()))\ntime.sleep(120)\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    app.ws.path("old.doc").write_bytes(b"\xd0\xcf\x11\xe0" + b"\x00" * 64)
    task = asyncio.ensure_future(_read(app, path="old.doc"))
    for _ in range(200):
        if pidfile.exists() and pidfile.read_text():
            break
        await asyncio.sleep(0.05)
    pid = int(pidfile.read_text())
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    for _ in range(100):  # kill 之后进程已被 wait 回收；给系统一点时间
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.05)
    else:
        os.kill(pid, 9)
        raise AssertionError(f"取消后转换程序 {pid} 还活着")
