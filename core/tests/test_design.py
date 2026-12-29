# 设计单元注册表与加载器（F31）：注册表完整、覆盖优先、按 mtime 热加载（下一轮对话生效）、文件缺失或读坏时回退、CLI 与 RPC 只读接口。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_design.py。加了 prompt / policy 文件或改了 prompts.LAYOUTS 都要跑一次。
from __future__ import annotations

import os
from pathlib import Path

import pytest

from pam.base import design
from pam import prompts
from pam.entry.rpc import Rpc

FAKE_REGISTRY = '''
[[unit]]
id = "demo.policy"
kind = "policy"
path = "policies/demo.toml"
used_by = ["demo.py"]
source = "自定"
notes = "测试用参数"

[[unit]]
id = "demo.locked"
kind = "prompt_block"
path = "blocks/locked.md"
used_by = []
source = "自定"
editable = false
notes = "结构槽位"
'''


@pytest.fixture(autouse=True)
def _restore_design_state():
    saved = dict(design._state)
    yield
    design._state.update(saved)


@pytest.fixture
def pkg(tmp_path, monkeypatch):
    """假的包内默认目录：REGISTRY.toml + 一个 policy + 一个 editable=false 的块。"""
    root = tmp_path / "prompts"
    (root / "policies").mkdir(parents=True)
    (root / "blocks").mkdir()
    (root / "REGISTRY.toml").write_text(FAKE_REGISTRY)
    (root / "policies" / "demo.toml").write_text('daily_cap = 3\nratio = 0.5\n[quiet]\nstart = "23:00"\nend = "08:00"\n')
    (root / "blocks" / "locked.md").write_text("包内槽位")
    monkeypatch.setattr(design, "PROMPTS_DIR", root)
    return root


def chat_system(fake_llm) -> str:
    """最近一次主聊天调用的系统提示（跳过记忆等后台调用）。"""
    return next(c["messages"][0]["content"] for c in reversed(fake_llm.calls) if "# 你是谁" in c["messages"][0]["content"])


def touch_later(p: Path) -> None:
    """把 mtime 往后拨，免得同一时钟刻度里写两次被当成没改。"""
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))


def test_registry_complete():
    assert design.check() == []  # 字段齐全、id 不重复、路径存在、包内文件和人设模板都登记了、used_by 与 LAYOUTS 一致
    ids = {u["id"] for u in design.registry()}
    assert {"reply.style", "persona.soul", "persona.identity", "proactive.heartbeat", "proactive.preferences", "design.index", "design.decisions", "memory.design"} <= ids
    doc_paths = {u["id"]: u["path"] for u in design.registry() if u["kind"] == "doc"}
    assert doc_paths["design.index"] == "docs/design/README.md"
    assert doc_paths["design.decisions"] == "docs/design/DECISIONS_AND_BOUNDARIES.md"
    assert doc_paths["memory.design"] == "docs/design/memory.md"
    assert {"orchestration.policy", "runtime.supervisor_snapshot"} <= ids
    assert {"user_chat", "side_chat"} == set(next(u for u in design.registry() if u["id"] == "runtime.supervisor_snapshot")["used_by"])
    paths = {u["path"] for u in design.registry()}
    assert all(f"blocks/{b}.md" in paths for bs in prompts.LAYOUTS.values() for b in bs)


def test_override_wins_and_hot_reloads(tmp_path):
    dd = tmp_path / "design"
    design.configure(dd)
    default = design.prompt("reply.style")
    assert design.where("reply.style")["effective"] == "default"
    o = dd / "blocks" / "shared" / "writing_style.md"
    o.parent.mkdir(parents=True)
    o.write_text("# 写作风格\n覆盖版一")
    assert design.prompt("reply.style") == "# 写作风格\n覆盖版一"
    assert "覆盖版一" in prompts.assemble("user_chat", {})  # 拼提示走同一个加载器
    w = design.where("reply.style")
    assert w["effective"] == "override" and w["active_path"] == str(o) and w["error"] is None
    o.write_text("# 写作风格\n覆盖版二，长一点")
    touch_later(o)
    assert design.prompt("reply.style").endswith("覆盖版二，长一点")  # 不重启，下一次读就是新内容
    o.unlink()
    assert design.prompt("reply.style") == default  # 删掉覆盖文件回到默认值


async def test_override_applies_next_turn(app, fake_llm):
    o = app.cfg.data_dir / "design" / "blocks" / "shared" / "writing_style.md"
    fake_llm.push("好", "好")
    await app.agent.run_turn("你好", session_id="main")
    assert "热加载标记" not in chat_system(fake_llm)
    o.parent.mkdir(parents=True)
    o.write_text("# 写作风格\n热加载标记")
    await app.agent.run_turn("再来", session_id="main")
    assert "热加载标记" in chat_system(fake_llm)


def test_policy_override_merges_by_key(pkg, tmp_path):
    dd = tmp_path / "design"
    design.configure(dd)
    pol = design.policy("demo")
    assert pol.get("daily_cap", 1) == 3 and pol.get("quiet.start", "x") == "23:00" and pol.get("nope", 7) == 7
    o = dd / "policies" / "demo.toml"
    o.parent.mkdir(parents=True)
    o.write_text('daily_cap = 5\n[quiet]\nstart = "22:00"\n')
    pol = design.policy("demo")
    assert pol.get("daily_cap", 1) == 5 and pol.get("quiet.start", "x") == "22:00"
    assert pol.get("quiet.end", "x") == "08:00" and pol.get("ratio", 0.1) == 0.5  # 覆盖文件没写的键仍取包内默认
    assert pol.sources == [str(pkg / "policies" / "demo.toml"), str(o)]
    assert design.where("demo.policy")["effective"] == "override"
    o.write_text('daily_cap = "很多"\nratio = 1\n')
    touch_later(o)
    pol = design.policy("demo")
    assert pol.get("daily_cap", 1) == 1  # 类型不符回退到调用方给的默认值
    assert pol.get("ratio", 0.1) == 1  # int 可以当 float 用
    pol.as_dict()["quiet"]["start"] = "改坏缓存"
    assert design.policy("demo").get("quiet.start", "x") == "23:00"  # 返回的是副本


def test_policy_cached_until_files_change(pkg, tmp_path):
    """文件没变时 policy() 复用合好的结果（列表接口一次要取几千次）；取出来的表改了不串，文件一改、换覆盖目录都拿到新的。"""
    dd = tmp_path / "design"
    design.configure(dd)
    assert design.policy("demo") is design.policy("demo")
    design.policy("demo").get("quiet", {})["start"] = "改坏缓存"
    assert design.policy("demo").get("quiet.start", "x") == "23:00"
    o = dd / "policies" / "demo.toml"
    o.parent.mkdir(parents=True)
    o.write_text("daily_cap = 9\n")
    assert design.policy("demo").get("daily_cap", 1) == 9
    o.write_text("daily_cap = 8\n")
    touch_later(o)
    assert design.policy("demo").get("daily_cap", 1) == 8
    other = tmp_path / "design2"
    design.configure(other)
    assert design.policy("demo").get("daily_cap", 1) == 3
    reg = pkg / "REGISTRY.toml"
    design.configure(dd)
    reg.write_text(FAKE_REGISTRY.replace('kind = "policy"\npath = "policies/demo.toml"', 'kind = "policy"\npath = "policies/demo.toml"\neditable = false'))
    touch_later(reg)
    assert design.policy("demo").get("daily_cap", 1) == 8  # 同一进程里的包内注册表保持不变
    design.forget(reg)  # 显式重新加载后仍须执行 editable 限制
    assert design.policy("demo").get("daily_cap", 1) == 3  # 注册表改成不可覆盖：覆盖文件不再生效


def test_package_stat_only_once_while_override_reloads(pkg, tmp_path, monkeypatch):
    dd = tmp_path / "design"
    design.configure(dd)
    calls = []
    stat = Path.stat

    def count(path, *args, **kwargs):
        if path.is_relative_to(pkg):
            calls.append(path)
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", count)
    for cap in (7, 12, 101):
        override = dd / "policies/demo.toml"
        override.parent.mkdir(parents=True, exist_ok=True)
        override.write_text(f"daily_cap = {cap}\n", encoding="utf-8")
        assert design.policy("demo").get("daily_cap") == cap
        assert design.text("blocks/locked.md") == "包内槽位"
    assert calls == [pkg / "REGISTRY.toml", pkg / "policies/demo.toml", pkg / "blocks/locked.md"]


def test_missing_and_broken_files_fall_back(pkg, tmp_path):
    design.configure(None)  # 没配置覆盖目录：只用包内默认值
    assert design.policy("demo").get("daily_cap", 1) == 3
    assert design.policy("absent").get("daily_cap", 1) == 1 and design.policy("absent").sources == []
    with pytest.raises(ValueError):
        design.policy("../etc")
    dd = tmp_path / "design"
    design.configure(dd)  # 目录不存在也一样
    assert design.text("blocks/locked.md") == "包内槽位"
    with pytest.raises(FileNotFoundError):
        design.text("blocks/absent.md")
    with pytest.raises(KeyError):
        design.prompt("demo.absent")
    (dd / "policies").mkdir(parents=True)
    (dd / "policies" / "demo.toml").write_text("daily_cap = = 5")  # TOML 语法错：整份忽略
    assert design.policy("demo").get("daily_cap", 1) == 3
    assert "语法错误" in design.where("demo.policy")["error"]
    (dd / "blocks").mkdir()
    (dd / "blocks" / "locked.md").write_text("想改槽位")  # editable = false：覆盖不生效
    assert design.text("blocks/locked.md") == "包内槽位"
    assert "editable = false" in design.where("demo.locked")["error"]
    (dd / "blocks" / "typo.md").write_text("路径写错")
    stray = {Path(s["path"]).name: s["reason"] for s in design.stray_overrides()}
    assert set(stray) == {"locked.md", "typo.md"}


def test_bad_text_override_and_persona_fallback(tmp_path):
    dd, ws = tmp_path / "design", tmp_path / "workspace"
    design.configure(dd, ws)
    o = dd / "blocks" / "shared" / "writing_style.md"
    o.parent.mkdir(parents=True)
    o.write_bytes(b"\xff\xfe not utf-8")
    assert design.prompt("reply.style").startswith("# 写作风格")  # 读不了就回退默认值
    assert design.where("reply.style")["effective"] == "default" and design.where("reply.style")["error"]
    assert design.prompt("persona.soul").startswith("# SOUL") and design.where("persona.soul")["effective"] == "template"
    ws.mkdir()
    (ws / "SOUL.md").write_text("# SOUL\n工作区版本")
    assert design.prompt("persona.soul") == "# SOUL\n工作区版本" and design.where("persona.soul")["effective"] == "workspace"
    assert prompts.pipeline_map("no_such_workflow") == ""  # 缺管线图照旧返回空


def test_cli_design_readonly(tmp_path, capsys):
    from pam.cli import main

    data = str(tmp_path / "pam")
    assert main(["--data-dir", data, "design", "where", "reply.style"]) == 0
    o = capsys.readouterr().out
    assert "effective      default" in o and "blocks/shared/writing_style.md" in o
    assert main(["--data-dir", data, "design", "show", "reply.style"]) == 0
    assert capsys.readouterr().out.startswith("# 写作风格")
    assert main(["--data-dir", data, "design", "list"]) == 0
    o = capsys.readouterr().out
    assert "reply.style" in o and "persona.soul" in o and "注册表问题" not in o
    assert main(["--data-dir", data, "design", "show", "no.such"]) == 1


async def test_rpc_design_list(app):
    rpc = Rpc(app, background=lambda c: None)
    r = await rpc.call("design.list", {})
    assert r["design_dir"] == str(app.cfg.data_dir / "design") and r["stray_overrides"] == []
    by = {u["id"]: u for u in r["units"]}
    assert by["reply.style"]["effective"] == "default" and by["persona.soul"]["effective"] == "workspace"


def test_read_stats_a_file_at_most_once_per_ttl(tmp_path, monkeypatch):
    """热路径上一轮读成千上万次 policy / prompt：每次都 stat 在 Windows 杀软 / 慢盘上一慢就是秒级，全压在事件循环线程（sunny 2026-11-19，栈在 design._read → pathlib.stat）。
    TTL 内同一个文件只 stat 一次；过了 TTL 文件改了照样热加载。"""
    import tomllib

    f = tmp_path / "x.toml"
    f.write_text("a = 1\n", encoding="utf-8")
    monkeypatch.setattr(design, "STAT_TTL_S", 60.0)
    design._cache.pop(f, None), design._checked.pop(f, None)
    calls = []
    real = Path.stat

    def counting(self, *a, **k):
        if self == f:
            calls.append(1)
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "stat", counting)
    for _ in range(500):
        assert design._read(f, tomllib.loads, strict=True) == {"a": 1}
    assert len(calls) == 1
    f.write_text("a = 22\n", encoding="utf-8")
    assert design._read(f, tomllib.loads, strict=True) == {"a": 1}  # TTL 内：还是旧值
    design._checked[f] -= 61  # 过了 TTL
    assert design._read(f, tomllib.loads, strict=True) == {"a": 22}


def test_missing_policy_override_shares_stat_window(pkg, tmp_path, monkeypatch):
    """默认没有覆盖文件。连续取策略只查一次磁盘，外部修改按窗口生效，设置页写入立即生效。"""
    dd = tmp_path / "design"
    design.configure(dd)
    target = dd / "policies" / "demo.toml"
    monkeypatch.setattr(design, "STAT_TTL_S", 1.0)
    real_stat = Path.stat
    calls = 0

    def count_stat(path, *args, **kwargs):
        nonlocal calls
        if path == target:
            calls += 1
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", count_stat)
    for _ in range(500):
        assert design.policy("demo").get("daily_cap") == 3
        assert not design.overridden("demo", "daily_cap")
        assert design.policy_error("demo") is None
    assert calls == 1

    target.parent.mkdir(parents=True)
    target.write_text("daily_cap = 7\n")
    design._checked[target] -= 1
    assert design.policy("demo").get("daily_cap") == 7
    target.unlink()
    design._checked[target] -= 1
    assert design.policy("demo").get("daily_cap") == 3
    design.write_override("policies/demo.toml", "daily_cap = 9\n")
    assert design.policy("demo").get("daily_cap") == 9
