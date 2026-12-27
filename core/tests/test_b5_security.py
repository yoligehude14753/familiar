# 块 5（B5）：安全边界机制化重构的验收用例。
# 覆盖：子进程环境白名单（C5-11）、结构化 Secret 传递与审批规范哈希（C5-15）、出网 fail-closed（C5-10）、
# clip 标记成对（C5-04）、脱敏值域与已封存值二次遮盖（C5-01 / C5-03）、崩溃堆栈脱敏（C5-06）、
# 替换闸在远端转发之前（C5-14）、工具结果唯一出口写 business_status（X2-04）、旧配置 exec_ask_all 迁移（锁定决策 2A）、
# phone.use 网关授权闸（X2-01）。
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import shlex
import sys
from pathlib import Path

import pytest

from pam.base import oscompat, toolresult
from pam.base.tool_api import ALLOW_ALL, ToolContext
from pam.guard import credentials, safety, subproc
from pam.runtime import netpolicy

SRC = Path(__file__).resolve().parents[1] / "src" / "pam"
SECRET_VARS = ("TAVILY_API_KEY", "OPENAI_API_KEY", "AWS_SECRET_ACCESS_KEY", "GH_TOKEN", "MY_SERVICE_TOKEN")
PROBE = "import os,sys;sys.stdout.write('\\n'.join(sorted(os.environ)))"


# ---------------- 1. 子进程环境白名单（C5-11） ----------------
def _poison(monkeypatch) -> None:
    for k in SECRET_VARS:
        monkeypatch.setenv(k, "sk-live-" + "z" * 24)
    monkeypatch.setenv("PATH", os.environ.get("PATH") or "/usr/bin:/bin")


def _leaked(text: str | bytes) -> list[str]:
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    return [k for k in SECRET_VARS if k in text]


def test_child_env_is_a_whitelist_not_the_parent_environment(monkeypatch):
    _poison(monkeypatch)
    env = oscompat.child_env(None)
    assert isinstance(env, dict), "child_env(None) 必须给出一份白名单环境，不能是 None（None = 继承整份父环境）"
    assert env.get("PATH"), "安全基础变量要带上（否则子进程找不到命令）"
    assert not _leaked(json.dumps(env))
    assert env["PYTHONUTF8"] == "1" and env["PYTHONIOENCODING"] == "utf-8"


def test_child_env_allow_vars_and_explicit_env(monkeypatch):
    _poison(monkeypatch)
    monkeypatch.setenv("B5_BUILD_FLAG", "1")
    env = oscompat.child_env(None, allow_vars=("B5_BUILD_FLAG",))
    assert env["B5_BUILD_FLAG"] == "1"
    assert not _leaked(json.dumps(env)), "allow_vars 只放清单里那几个，别的密钥不能被顺带带出来"
    explicit = oscompat.child_env({"MY_SERVICE_TOKEN": "explicit-value"})
    assert explicit["MY_SERVICE_TOKEN"] == "explicit-value"  # 调用方显式给的照旧生效（不受白名单限制）


async def test_subproc_run_channel_does_not_leak_secrets(monkeypatch):
    _poison(monkeypatch)
    rc, out, _, _ = await subproc.run([sys.executable, "-c", PROBE], 60)
    assert rc == 0
    assert not _leaked(out), "subproc.run 起的子进程里还能看到父进程的密钥"


def test_subproc_run_sync_channel_does_not_leak_secrets(monkeypatch):
    _poison(monkeypatch)
    r = subproc.run_sync([sys.executable, "-c", PROBE], timeout=60, text=True)
    assert r.returncode == 0
    assert not _leaked(r.stdout or "")


async def test_subproc_start_channel_does_not_leak_secrets(monkeypatch):
    _poison(monkeypatch)
    h = await subproc.start([sys.executable, "-c", PROBE], stdout=subproc.PIPE, stderr=subproc.DEVNULL)
    out = await h.stdout.read()
    await h.wait()
    assert not _leaked(out), "subproc.start 起的长驻子进程里还能看到父进程的密钥"


def test_secret_env_scope_only_exposes_named_slots_inside_the_scope(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-not-this-one")
    assert "PAM_SECRET_abcd1234" not in oscompat.child_env(None)
    with oscompat.secret_env_scope({"PAM_SECRET_abcd1234": "the-real-value", "TAVILY_API_KEY": "still-not"}):
        env = oscompat.child_env(None)
        assert env["PAM_SECRET_abcd1234"] == "the-real-value"
        assert "TAVILY_API_KEY" not in env, "受控通道只认 PAM_SECRET_ 前缀，别的一律进不来"
    assert "PAM_SECRET_abcd1234" not in oscompat.child_env(None), "出了作用域就不再可见"


# ---------------- 2. 结构化 Secret 传递 + 审批规范哈希（C5-15） ----------------
class _Cfg:
    providers: list = []
    data_dir = None


class _App:
    connectors = None
    db = None
    model_sources = None


def _redactor() -> safety.Redactor:
    return safety.Redactor(_App(), _Cfg())


def test_shell_secret_never_enters_the_command_text():
    red = _redactor()
    value = "a; echo INJECTED"
    ref = red._ref_for(value)
    cmd = f"printf %s {ref}; echo END"
    bound = red.bind("exec.run", {"command": cmd, "cwd": "."})
    dumped = json.dumps(bound.args, ensure_ascii=False)
    assert value not in dumped and value not in bound.args["command"], "真值不能出现在要执行的命令文本里"
    assert "${PAM_SECRET_" in bound.args["command"], "命令里应当留结构化槽，真值走受控环境变量"
    assert bound.env["PAM_SECRET_" + ref[len("SECRET_"):]] == value
    assert bound.direct is False


def test_shell_metacharacters_do_not_change_the_command_ast():
    red = _redactor()
    value = "x; echo PWNED `id` $(id) | tee /tmp/b5"
    ref = red._ref_for(value)
    bound = red.bind("exec.run", {"command": f"printf %s {ref}; echo END"})
    tpl = bound.args["command"]
    neutral = re.sub(r'"\$\{PAM_SECRET_[0-9a-f]{8}\}"', "PLACEHOLDER", tpl)
    assert shlex.split(neutral) == shlex.split("printf %s PLACEHOLDER; echo END"), "槽换成常量之后分词结构必须完全一样"
    assert len(shlex.split(tpl)) == len(shlex.split(neutral)), "真值里的 ; ` $() | 没多切出任何词（AST 没被改）"
    # 真跑一遍：值只作为**一个**参数出现，不会被 shell 再解释一次
    with oscompat.secret_env_scope(bound.env):
        r = subproc.run_sync(["/bin/sh", "-c", tpl], timeout=30, text=True)
    assert r.returncode == 0
    assert r.stdout == value + "END\n"
    assert r.stdout.count("PWNED") == 1


def test_single_quoted_slot_is_flagged_instead_of_silently_losing_the_secret():
    red = _redactor()
    ref = red._ref_for("hunter2-value")
    bound = red.bind("exec.run", {"command": f"printf %s '{ref}'"})
    assert bound.unsafe, "单引号里的槽 shell 不会展开：必须明确标出来让调用方拒绝，而不是悄悄跑一条拿不到密钥的命令"


def test_digest_covers_tool_template_and_ref_set():
    red = _redactor()
    ref = red._ref_for("hunter2-value")
    args = {"command": f"echo {ref}", "cwd": "."}
    d = red.approval_digest("exec.run", args)
    assert d == red.approval_digest("exec.run", dict(args)), "同一份模板与引用集：哈希稳定"
    assert d != red.approval_digest("exec.file", args), "换了工具就不是同一份审批"
    assert d != red.approval_digest("exec.run", {"command": "echo nothing", "cwd": "."})
    # 真值换了（另一台机器的库 / 重新封存），模板与引用集没变 → 哈希不变（哈希里不含真值，才能安心存库 / 写日志）
    assert _redactor().approval_digest("exec.run", {"command": f"echo {ref}", "cwd": "."}) == d


def test_structured_tool_gets_value_in_the_slot_but_template_keeps_the_hash():
    red = _redactor()
    ref = red._ref_for("hunter2-value")
    args = {"text": f"token {ref}"}
    d = red.approval_digest("message.use", args)
    bound = red.bind("message.use", args)
    assert "hunter2-value" in bound.exec_args["text"], "结构化参数槽（不过 shell）里应当拿到真值"
    assert "hunter2-value" not in json.dumps(bound.args, ensure_ascii=False), "参数模板里只留槽"
    assert bound.env == {"PAM_SECRET_" + ref[len("SECRET_"):]: "hunter2-value"}
    assert red.approval_digest("message.use", bound.args) == d


def test_bind_flags_unknown_refs_instead_of_falling_back_to_plaintext():
    red = _redactor()
    bound = red.bind("exec.run", {"command": "echo ${SECRET_deadbeef}"})
    assert bound.missing == ("SECRET_deadbeef",)
    assert "deadbeef" in bound.args["command"]  # 不猜、不换成别的值：交给调用方拒绝执行


def test_approval_digest_verification_refuses_a_changed_template():
    """执行前强验一致（C5-15）：审批记录 / 卡上的那份模板与此刻要执行的不一样 → 拒执行。"""
    import types

    from pam.turn import turn_tools

    red = _redactor()
    args = {"command": "echo hello"}
    digest = red.approval_digest("exec.run", args)
    ex = object.__new__(turn_tools.ToolExecutor)
    ex.app = types.SimpleNamespace(redactor=red)
    ex.db = type("_Db", (), {"one": lambda self, sql, a: {
        "tool": "exec.run", "execution_tool": "exec.run", "execution_payload": json.dumps(self.stored),
        "payload": json.dumps(self.stored), "edited_payload": None, "card": json.dumps(self.card)}})()
    ex.db.stored, ex.db.card = args, {"sec_digest": digest}
    assert ex._approval_digest_problem("exec.run", args, "apr_1") is None
    assert ex._approval_digest_problem("exec.run", {"command": "echo bye"}, "apr_1"), "参数模板被换掉必须拒"
    ex.db.card = {"sec_digest": "0" * 64}
    assert ex._approval_digest_problem("exec.run", args, "apr_1"), "卡上的规范哈希对不上必须拒"


# ---------------- 3. 出网 fail-closed（C5-10） ----------------
async def test_resolver_returning_nothing_is_denied():
    async def empty(_name):
        return []

    ok, why = await netpolicy.public_target("evil.test", resolver=empty)
    assert ok is False and why


async def test_resolver_returning_invalid_addresses_is_denied():
    async def junk(_name):
        return ["not-an-ip"]

    assert (await netpolicy.public_target("evil.test", resolver=junk))[0] is False

    async def mixed(_name):
        return ["93.184.216.34", "not-an-ip"]

    assert (await netpolicy.public_target("evil.test", resolver=mixed))[0] is False, "解析结果里混了无效地址 = 这次解析不可信"


async def test_resolve_failure_and_timeout_default_to_deny():
    async def fail(_name):
        raise OSError("no dns")

    async def slow(_name):
        await asyncio.sleep(5)

    assert (await netpolicy.public_target("x.test", resolver=fail))[0] is False
    assert (await netpolicy.public_target("x.test", resolver=slow, timeout=0.02))[0] is False
    assert (await netpolicy.public_target("x.test", resolver=fail, on_resolve_fail="allow"))[0] is True


async def test_resolve_public_hands_back_the_pinned_addresses():
    async def good(_name):
        return ["93.184.216.34", "2606:4700:4700::1111"]

    ok, _, addrs = await netpolicy.resolve_public("a.example.com", resolver=good)
    assert ok is True and addrs == ["93.184.216.34", "2606:4700:4700::1111"]

    async def hops(_name):
        return ["10.1.2.3"]

    ok, why, addrs = await netpolicy.resolve_public("rebind.example.com", resolver=hops)
    assert ok is False and "10.1.2.3" in why and addrs == []


# ---------------- 4. clip 标记成对（C5-04） ----------------
def _pairing(text: str) -> tuple[list[str], list[str]]:
    ext = "外部内容"
    opens = re.findall(rf'<<<{ext} id="([^"\n]+)">>>', text)
    closes = re.findall(rf'<<<{ext}结束 id="([^"\n]+)">>>', text)
    return opens, closes


def test_clip_keeps_markers_paired_for_every_length():
    body = safety.wrap_external("正文" * 60, "网页")
    bad = []
    for n in range(1, len(body) + 1):
        out = safety.clip(body, n)
        opens, closes = _pairing(out)
        if sorted(opens) != sorted(closes):
            bad.append((n, sorted(opens), sorted(closes)))
        tail = out[out.rfind("<"):] if "<" in out else ""
        if tail and ">>>" not in tail:
            bad.append((n, "半截标记", tail))
    assert not bad, f"这些长度上标记不成对：{bad[:5]}"


def test_clip_drops_orphan_closers_and_keeps_plain_text_alone():
    ext = "外部内容"
    body = safety.wrap_external("正文" * 10, "网页")
    assert safety.clip(body, len(body)) == body, "没超长就原样返回"
    # 开标记被切掉了、闭标记还在：悬空闭标记必须去掉（否则分不清标记内外）
    orphan = "前置" + body[body.index(f"<<<{ext}结束"):] + "尾巴正文" * 8
    cut = safety.clip(orphan, orphan.index("尾巴正文") + 2)
    opens, closes = _pairing(cut)
    assert sorted(opens) == sorted(closes) == []
    # 尾部被切了一半的开标记也整段去掉，不会留下 `<<<外部内容 id="ab`
    half = safety.clip(body, body.index(f'<{ext}') + 12)
    assert half.rfind("<") == -1 or ">>>" in half[half.rfind("<"):]
    plain = safety.clip("没有标记的正文" * 10, 7)
    assert plain == "没有标记的正文…" and "<" not in plain, "没有标记的文本照旧截断，不会凭空长出标记"


# ---------------- 5. 脱敏值域（C5-01）与已封存值（C5-03） ----------------
@pytest.mark.parametrize("text", ["密码是 123456789", "密码是 hunterzzz", "登录密码是 abcdefgh", "my password is hunterzzz"])
def test_credentials_cover_nine_plus_digits_and_pure_letter_passwords(text):
    out, kinds = credentials.redact(text)
    assert kinds == ["password"], f"{text!r} 没被打码"
    assert out != text


@pytest.mark.parametrize("text", ["订单号 12345678", "取件码 1234", "密码要 6 位数字", "密码是 2023 年改的", "密码管理器", "password manager"])
def test_credentials_do_not_redact_non_credentials(text):
    out, kinds = credentials.redact(text)
    assert kinds == [] and out == text


def test_redactor_replaces_stored_secret_wherever_it_reappears():
    red = _redactor()
    first = red.redact("DB_PASSWORD=hunter")
    assert "SECRET_" in first
    again = red.redact("again hunter here")
    assert "SECRET_" in again and "hunter" not in again


# ---------------- 6. 崩溃堆栈脱敏（C5-06） ----------------
def test_excepthook_scrubs_the_traceback_before_it_reaches_the_log():
    stream = io.StringIO()
    hook = safety.install_excepthook(None, stream=stream)
    try:
        raise RuntimeError("GET https://api.example.com/v1?access_token=abcd1234efgh failed")
    except RuntimeError:
        hook(*sys.exc_info())
    written = stream.getvalue()
    assert "RuntimeError" in written
    assert "abcd1234efgh" not in written, "崩溃堆栈里的 token 明文落进了日志"
    assert "已隐去" in written


# ---------------- 7. 替换闸在远端转发之前（C5-14） ----------------
def test_substitution_gate_runs_before_remote_forwarding():
    src = (SRC / "turn" / "turn_tools.py").read_text(encoding="utf-8")
    assert src.count("substitution.check") == 1, "替换闸只该有一个判定点"
    assert src.index("substitution.check") < src.index("hybrid.execute"), "替换闸必须排在远端转发之前"
    assert "substitution.check(self.app, tool, args, ctx, cname) if scope_err is None" in src


# ---------------- 8. 工具结果唯一出口（X2-04） ----------------
def test_seal_marks_mac_exec_pipeline_swallowed_exit_as_failed():
    mac_result = {"device_id": "node-1", "lang": "shell", "exit_code": 0, "output": "connection failed\n"}
    sealed = toolresult.seal("exec.run", mac_result)
    assert sealed["business_status"] == "failed"
    assert toolresult.failed(sealed) is True
    assert sealed["exit_code"] == 0  # 原键不改，只加业务层信封


def test_seal_keeps_clean_success_untouched():
    # exec 是特例：即使成功且干净也必须带 effect（Evidence v5 的动作轴要读 executed），其余工具仍原样
    got = toolresult.seal("exec.run", {"exit_code": 0, "output": "hi\n"})
    assert got["exit_code"] == 0 and got["output"] == "hi\n" and got["effect"]["executed"] is True
    assert toolresult.seal("file.read", {"content": "hi"}) == {"content": "hi"}


# ---------------- 9. 旧配置 exec_ask_all 迁移（锁定决策 2A） ----------------
def test_exec_ask_all_migration_writes_true_for_old_config(tmp_path):
    from pam import cli

    p = tmp_path / "config.toml"
    p.write_text('[locale]\nlanguage = "zh"\n\n[permissions]\nshare_link_ask = true\n\n[gateway]\nport = 18811\n', encoding="utf-8")
    first = cli.migrate_exec_ask_all(p)
    assert first == {"present": False, "written": True, "error": None}
    import tomllib

    data = tomllib.loads(p.read_text(encoding="utf-8"))
    assert data["permissions"]["exec_ask_all"] is True
    assert data["gateway"]["port"] == 18811, "别的段落不能被迁移弄坏"
    again = cli.migrate_exec_ask_all(p)
    assert again["present"] is True and again["written"] is False, "迁移必须幂等"
    assert cli.EXEC_ASK_ALL_DEFAULT is True


def test_exec_ask_all_migration_keeps_explicit_false(tmp_path):
    from pam import cli

    p = tmp_path / "config.toml"
    p.write_text("[permissions]\nexec_ask_all = false\n", encoding="utf-8")
    assert cli.migrate_exec_ask_all(p) == {"present": True, "written": False, "error": None}
    assert "exec_ask_all = false" in p.read_text(encoding="utf-8")


def test_exec_ask_all_migration_adds_missing_section(tmp_path):
    from pam import cli

    p = tmp_path / "config.toml"
    p.write_text('[locale]\nlanguage = "en"\n', encoding="utf-8")
    assert cli.migrate_exec_ask_all(p)["written"] is True
    assert "[permissions]" in p.read_text(encoding="utf-8")


# ---------------- 10. phone.use 网关授权闸（X2-01） ----------------
def _ctx(turn: dict | None = None, origin: str = "chat", job_id: str | None = None) -> ToolContext:
    return ToolContext("s1", origin=origin, job_id=job_id, turn_id="t1", allow=ALLOW_ALL, turn=turn or {})


def test_phone_use_dispatch_requires_explicit_authorization(monkeypatch):
    from pam.phone import phone_use
    from pam.turn import consent as consent_mod

    # 主动消息那一轮 / 带外部来源那一轮：他没有说话、没点卡、没批过卡 → 不建 Run
    monkeypatch.setattr(consent_mod, "check", lambda *a, **k: consent_mod.ConsentVerdict(consent_mod.PROPOSE, "这一轮没有你的话作依据", level=consent_mod.PLAN))
    deny = phone_use._authorization(None, _ctx(origin="proactive"), {"action": "run", "goal": "看一下淘宝订单"})
    assert deny is not None
    assert deny["not_run"] is True and deny["code"] == "phone_authorization_required"
    assert "because" in deny

    # 用户本人这一轮的话到了「要你去办」这一级：放行
    monkeypatch.setattr(consent_mod, "check", lambda *a, **k: consent_mod.ConsentVerdict(consent_mod.ALLOW, "", "帮我看看", level=consent_mod.COMMIT))
    assert phone_use._authorization(None, _ctx(origin="handoff"), {"action": "run", "goal": "看一下淘宝订单"}) is None


def test_phone_use_dispatch_allows_task_runs_but_not_assistant_made_jobs():
    from pam.phone import phone_use

    assert phone_use._scheduled_by_user(None, _ctx(origin="proactive")) is False
    assert phone_use._scheduled_by_user(None, _ctx(origin="schedule")) is False, "查不到任务行 / 没有库：fail closed，不当成用户授权"

    class _Db:
        def __init__(self, by):
            self.by = by

        def one(self, sql, args):
            return {"created_by": self.by}

    class _App2:
        def __init__(self, by):
            self.db = _Db(by)

    assert phone_use._scheduled_by_user(_App2("user"), _ctx(origin="schedule", job_id="job_1")) is True
    assert phone_use._scheduled_by_user(_App2("assistant"), _ctx(origin="schedule", job_id="job_2")) is False, "助手自己建的定时任务没有他的原话"


def test_phone_use_dispatch_allows_the_user_own_turn_and_card_clicks(monkeypatch):
    from pam.phone import phone_use
    from pam.turn import consent as consent_mod

    def boom(*a, **k):
        raise RuntimeError("判据读不到")

    monkeypatch.setattr(consent_mod, "check", boom)
    user_turn = _ctx({"input_source": {"origin": "user"}}, origin="chat")
    assert phone_use._authorization(None, user_turn, {"action": "run", "goal": "x"}) is None, "用户本人这一轮：判据坏了也放行"
    clicked = _ctx({"consent_receipt": True}, origin="chat")
    assert phone_use._authorization(None, clicked, {"action": "run", "goal": "x"}) is None, "他在卡上点过确认：放行"
    tainted = _ctx({"input_source": {"origin": "user", "tainted": True}}, origin="handoff")
    denied = phone_use._authorization(None, tainted, {"action": "run", "goal": "x"})
    assert denied is not None and denied["not_run"] is True, "带外部来源文字的回合借不到他的授权"
