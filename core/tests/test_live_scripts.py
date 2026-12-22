# 真实模型冒烟脚本的「脚本自检」：scripts/smoke_live.sh、scripts/pipeline_quality_live.sh 引用的 CLI 子命令 / 参数、功能开关、SQL 表列与状态词，
# 必须跟当前产品一致。全程不调真模型（模型源指向一个不会被连的假地址），产品改名 / 删参数 / 换状态词时这里先红，脚本不再静默过期。
# 背景：11-19 实跑发现两个脚本同时有 5 处过期（proactive run --force 已删、状态词 ok→succeeded、grep outcome= 对不上 JSON、点子默认关……）。
from __future__ import annotations

import ast
import contextlib
import io
import os
import re
import shlex
import sqlite3
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]
SCRIPTS = CORE / "scripts"
SMOKE = SCRIPTS / "smoke_live.sh"
PQ = SCRIPTS / "pipeline_quality_live.sh"
BOTH = [SMOKE, PQ]
sys.path.insert(0, str(SCRIPTS))
# live_config 的拒绝名单不再写死在源码里（真实开发机地址属于本机资产，公开仓不能带），改由环境变量给。
# 测试用 RFC 5737 文档保留段地址证明「配置了就会被拒」，具体地址是什么不影响这条回归。
os.environ.setdefault("PAM_SMOKE_FORBIDDEN_HOSTS", "192.0.2.5 198.51.100.9 203.0.113.7")
import live_config  # noqa: E402

MARK = '"${PAM[@]}"'
OPS = {"|", "||", "&", "&&", ";", ")", "(", ">", ">>", "<", "<<", "<<<", ">&", "|&"}
LEGACY_STATUS = {"ok", "no_change", "retry_fallback"}  # workflow_steps 旧状态词：已并入 succeeded / failed + reason_code（db.py 迁移）


def invocations(script: Path) -> list[list[str]]:
    """脚本里所有 "${PAM[@]}" 开头的命令行，取到第一个 shell 运算符为止的参数（变量原样当字符串）。"""
    out = []
    for line in script.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("#"):
            continue
        start = 0
        while (i := line.find(MARK, start)) >= 0:
            lex = shlex.shlex(line[i + len(MARK):], posix=True, punctuation_chars=True)
            lex.whitespace_split = True
            lex.commenters = ""
            args, raw = [], []
            for tok in lex:
                if tok in OPS or re.fullmatch(r"[()<>|&;]+", tok):
                    if tok.startswith(">") and raw and raw[-1].isdigit():  # 2>/dev/null 的 2
                        args.pop()
                    break
                raw.append(tok)
                args.append("1" if re.fullmatch(r"\$\{?\w+\}?", tok) else tok)  # 单独的 $变量：运行时才有值，当成 1（int / str 参数都能过解析）
            out.append(args)
            start = i + len(MARK)
    return out


@pytest.mark.parametrize("script,minimum", [(SMOKE, 40), (PQ, 10)])
def test_cli_commands_exist_in_current_parser(script, minimum):
    """每条 pam 命令都能被当前的 argparse 解析（子命令、参数名、choices 都还在）。"""
    from pam.cli import build_parser

    calls = invocations(script)
    assert len(calls) >= minimum, f"只抽到 {len(calls)} 条命令，抽取规则坏了？"
    bad = []
    for args in calls:
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                build_parser().parse_args(args)
        except SystemExit:
            bad.append(f"pam {' '.join(args)[:90]}  →  {err.getvalue().strip().splitlines()[-1] if err.getvalue().strip() else '?'}")
    assert not bad, f"{script.name} 引用了当前 CLI 不认的命令：\n" + "\n".join(bad)


def test_proactive_run_has_no_force_and_scripts_do_not_use_it():
    from pam.cli import build_parser

    with contextlib.redirect_stderr(io.StringIO()), pytest.raises(SystemExit):
        build_parser().parse_args(["proactive", "run", "--force"])
    for s in BOTH:
        assert not any(a[:2] == ["proactive", "run"] and "--force" in a for a in invocations(s))


def test_run_helper_prints_outcome_line():
    """smoke_live 对 relationships / dream / studying / skills audit 抓 `outcome=`：确认 CLI 现在还打这一行。"""
    from pam import cli_muse

    class App:
        class db:
            @staticmethod
            def all(*a, **k):
                return []

    async def stream_any(app, coro):
        return await coro

    async def work():
        return {"run_id": "wf_x", "outcome": "no_change", "summary": "s"}

    import asyncio

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        asyncio.run(cli_muse._run(App, work(), stream_any))
    assert "outcome=no_change" in buf.getvalue()
    assert 'grep -q "outcome="' in SMOKE.read_text(encoding="utf-8")


def test_proactive_run_output_ends_with_json_dict_with_collected(tmp_path):
    """smoke_live 取 `proactive run` 输出末尾的 JSON、看有没有 collected：核对 tick 的返回形状和脚本的取法。"""
    import json
    import re as _re

    src = (CORE / "src/pam/initiative/proactive_triggers.py").read_text(encoding="utf-8")
    assert 'return {"collected": found' in src
    text = SMOKE.read_text(encoding="utf-8")
    assert "last_json" in text and '"collected" in d' in text
    # last_json 的实现：从脚本里抠出来，用一段「前面夹着流式文字」的输出真跑一遍
    fn = _re.search(r'^last_json\(\) \{.*?\$1"; \}', text, _re.S | _re.M).group(0)
    payload = "[工具] x\n正在处理\n" + json.dumps({"collected": 4, "posted": 3}, indent=2) + "\n"
    r = subprocess.run(["bash", "-c", fn + "\nlast_json 'print(d[\"collected\"])'"], input=payload, capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.strip() == "4", r.stderr
    r = subprocess.run(["bash", "-c", fn + "\nlast_json 'print(1)'"], input="没有 JSON\n", capture_output=True, text=True)
    assert r.returncode != 0


def test_modules_switched_on_cover_every_cli_guarded_module():
    """新数据目录里默认关的模块（点子……）会让对应命令只说一句「功能已关闭」就返回：脚本要打开的模块必须覆盖 CLI 里被模块开关拦的全部 id。"""
    from pam.modules import load_registry

    specs = {s.id: s for s in load_registry()}
    assert set(live_config.ENABLE_MODULES) <= set(specs), "ENABLE_MODULES 里有已经不存在的模块 id"
    guarded = set(re.findall(r'_module_off\(app, "(\w+)"\)', (CORE / "src/pam/cli.py").read_text(encoding="utf-8")))
    assert guarded, "cli.py 里找不到 _module_off，抽取规则坏了？"
    off = {m for m in guarded if m in specs and not specs[m].default}
    assert off <= set(live_config.ENABLE_MODULES), f"这些模块默认关、CLI 命令会被拦，但脚本没打开：{off - set(live_config.ENABLE_MODULES)}"
    assert "ideas" in live_config.ENABLE_MODULES


def test_live_config_roundtrips_through_real_load_config(tmp_path):
    """写出来的 config.toml 能被真正的 load_config 读回：provider、upstream 映射、并发、功能开关都在。"""
    from pam.conf import config

    assert live_config.ALIAS == config.QWEN
    home = tmp_path / "pam"
    home.mkdir()
    (home / "config.toml").write_text(live_config.apply(config.DEFAULT_TOML, "http://192.0.2.7:18099/v1/", "my-real-model", "", 2), encoding="utf-8")
    cfg = config.load_config(home, write_default=False)
    (p,) = cfg.providers
    assert p.base_url == "http://192.0.2.7:18099/v1" and p.concurrency == 2 and p.token_file is None
    assert cfg.upstream_of(config.QWEN) == "my-real-model"
    assert cfg.modules.get("ideas") is True
    again = live_config.apply((home / "config.toml").read_text(encoding="utf-8"), "http://192.0.2.7:18099/v1", "my-real-model")
    assert again == (home / "config.toml").read_text(encoding="utf-8"), "第二次应用要幂等"


@pytest.mark.parametrize("url", ["http://192.0.2.5:18792/v1", "http://127.0.0.1:18792/v1", "http://localhost:18790/v1", "http://198.51.100.9:1/v1", "ftp://x/v1", ""])
def test_live_config_refuses_heyi_and_garbage(url):
    with pytest.raises(live_config.ConfigError):
        live_config.check_base_url(url)


def _sql_blocks(script: Path) -> list[str]:
    return re.findall(r"<<'PY'\n(.*?)\nPY\n", script.read_text(encoding="utf-8"), re.S)


def _sql_strings(script: Path) -> list[str]:
    out = []
    for block in _sql_blocks(script):
        for n in ast.walk(ast.parse(block)):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and re.match(r"\s*(SELECT|INSERT|UPDATE|DELETE)\b", n.value):
                out.append(n.value)
    return out


@pytest.mark.parametrize("script", BOTH)
def test_embedded_sql_matches_current_schema(script, tmp_path):
    """脚本里内嵌的 SQL 对着当前真实库结构逐条 EXPLAIN：表名、列名对不上就红。状态词不许再用旧词。"""
    from pam.store.db import DB

    DB(tmp_path / "pam.db")
    con = sqlite3.connect(tmp_path / "pam.db")
    sqls = _sql_strings(script)
    assert sqls, "没抽到内嵌 SQL，抽取规则坏了？"
    for q in sqls:
        try:
            con.execute("EXPLAIN " + q, (None,) * q.count("?"))
        except sqlite3.Error as e:
            pytest.fail(f"{script.name} 的 SQL 对不上当前库：{e}\n{q[:200]}")
        for lit in re.findall(r"status\s*(?:=|!=|IN)\s*(\([^)]*\)|'[^']*')", q):
            assert not (set(re.findall(r"'([^']*)'", lit)) & LEGACY_STATUS), f"{script.name} 还在用旧状态词：{q[:160]}"
    for block in _sql_blocks(script):  # Python 侧对状态词的比较（status == "..."）也一样
        for n in ast.walk(ast.parse(block)):
            if isinstance(n, ast.Compare) and any(isinstance(x, ast.Name) and x.id == "status" for x in [n.left, *n.comparators]):
                lits = {c.value for c in [n.left, *n.comparators] if isinstance(c, ast.Constant) and isinstance(c.value, str)}
                assert not (lits & LEGACY_STATUS), f"{script.name} 的 Python 里还在比旧状态词：{lits}"


def test_pq_filters_use_succeeded_status():
    assert "status='succeeded'" in PQ.read_text(encoding="utf-8")
    assert "status='ok'" not in PQ.read_text(encoding="utf-8")


def test_scripts_never_point_at_heyi():
    for s in BOTH + [SCRIPTS / "live_config.py"]:
        text = s.read_text(encoding="utf-8")
        assert not re.search(r"^\s*export PAM_DEV_PROVIDERS=1", text, re.M), s.name
        if s.name != "live_config.py":
            for bad in live_config.FORBIDDEN_HOSTS:
                assert bad not in text, f"{s.name} 里出现了 heyi 地址 {bad}"
            assert "18792" not in text.replace("18792 / 18790", "")


@pytest.mark.parametrize("script", BOTH)
def test_missing_or_heyi_model_source_exits_before_creating_anything(script, tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("PAM_SMOKE") and k != "PAM_DEV_PROVIDERS"}
    env.update(FAMILIAR_TEST_STATE=str(tmp_path / "state"), FAMILIAR_TEST_TMP=str(tmp_path / "tmp"), PQ_DIR=str(tmp_path / "pq"))
    (tmp_path / "tmp").mkdir()
    r = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "PAM_SMOKE_BASE_URL" in r.stderr and "PAM_SMOKE_MODEL" in r.stderr
    r = subprocess.run(["bash", str(script)], env={**env, "PAM_SMOKE_BASE_URL": "http://127.0.0.1:18792/v1", "PAM_SMOKE_MODEL": "x"}, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "heyi" in r.stderr
    assert not (tmp_path / "pq").exists() and not list((tmp_path / "tmp").iterdir())


def test_smoke_tail_runs_end_to_end_without_a_model(tmp_path):
    """假模型源 + 空库：smoke_live 跳过所有真实步骤（SMOKE_FROM=99），只跑「写模型源 → 实际模型 / 重试统计 → events」这条尾巴，
    用真的 pam CLI 读写出来的 config.toml——模型源没写对、统计 SQL 过期、CLI 起不来都会在这里红。"""
    from pam.conf import config
    from pam.store.db import DB

    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text(config.DEFAULT_TOML, encoding="utf-8")
    DB(home / "pam.db")
    shim = tmp_path / "bin"
    shim.mkdir()
    pam = shim / "pam"
    pam.write_text(f'#!/bin/sh\nexec "{sys.executable}" -c "import sys; from pam.cli import main; sys.exit(main(sys.argv[1:]))" "$@"\n')
    pam.chmod(pam.stat().st_mode | stat.S_IXUSR)
    env = {**os.environ, "PAM_SMOKE_BASE_URL": "http://127.0.0.1:1/v1", "PAM_SMOKE_MODEL": "fake-model", "PAM_SMOKE_RUNNER": f"env PATH={shim}:{os.environ['PATH']}",
           "SMOKE_DIR": str(home), "SMOKE_FROM": "99", "FAMILIAR_TEST_STATE": str(tmp_path / "state"), "FAMILIAR_TEST_TMP": str(tmp_path / "tmp"),
           "FAMILIAR_TEST_HOST_LOG": str(tmp_path / "hosts.jsonl"), "PYTHONPATH": str(CORE / "src")}
    env.pop("PAM_DEV_PROVIDERS", None)
    (tmp_path / "tmp").mkdir()
    r = subprocess.run(["bash", str(SMOKE)], env=env, capture_output=True, text=True, timeout=180, cwd=CORE)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    assert "SMOKE OK" in r.stdout and "retry_fallback 按管线" in r.stdout
    cfg = config.load_config(home, write_default=False)
    assert cfg.providers[0].base_url == "http://127.0.0.1:1/v1" and cfg.upstream_of(config.QWEN) == "fake-model"


def test_smoke_script_does_not_depend_on_mail():
    """邮件模块在被隐藏：冒烟脚本不能再对 imap_mail 做断言。"""
    for s in BOTH:
        txt = s.read_text(encoding="utf-8")
        assert "imap_mail" not in txt and "caldav_calendar" not in txt  # 它们都在默认关的 accounts 模块里


def test_feed_react_uses_a_real_emoji():
    """feed react 的第二个参数现在必须是 emoji（旧版写 like，实跑报「不是一个表情」）。"""
    from pam.turn.reactions import normalize

    seen = [a for s in BOTH for a in invocations(s) if a[:2] == ["feed", "react"]]
    assert seen
    for a in seen:
        normalize(a[3])
