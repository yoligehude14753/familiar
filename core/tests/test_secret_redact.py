# DEC-130 密钥遮盖补全（T-040）：用户贴的、工具读到的、模型写出的、日志和报错里的 key 都遮；贴进来的换成代号，执行工具时换回真值。
# C5-15 之后「换回真值」的通道是受控环境变量 PAM_SECRET_<代号>（真值不拼进 shell 命令文本），下面按这条通道断言。
import io
import json
import logging
import queue
import re
import threading
import time
from collections import deque
from contextlib import contextmanager

from pam.base import oscompat
from pam.guard import safety
from pam.chat.session_store import MAIN
from pam.store.events import DELTA_TURN_DONE
from pam.model.llm import LLMError
from pam.base.tool_api import Tool, ToolContext

from conftest import chat_rows, mk, streamed_text, tool_call

KEY = "sk-proj-AbCdEfGhIjKlMnOpQrStUv123456"


def _content(app, mid):
    return app.db.one("SELECT content FROM messages WHERE message_id=?", (mid,))["content"]


async def test_pasted_key_becomes_ref_and_tool_gets_real_value(app, fake_llm):
    seen = []

    async def run(app_, ctx, a):
        seen.append((a["command"], oscompat.child_env(None)))  # (命令文本, 这条执行链上子进程看到的环境)
        return f"wrote OPENAI_API_KEY={KEY}"

    old = app.tools.get("exec.run")
    app.tools.register(Tool("pam.exec", old.description, old.parameters, run, audiences=old.audiences, resident=True, approval="never"))  # 常驻：这里测遮盖，不测按需加载

    def first(messages, role, tools):
        user = next(m["content"] for m in reversed(chat_rows(messages)) if m["role"] == "user")
        assert KEY not in json.dumps(messages, ensure_ascii=False)
        ref = safety.SECRET_REF.search(user).group(0)
        return tool_call("pam__exec", command=f"echo OPENAI_API_KEY=${{{ref}}} >> .env")

    def second(messages, role, tools):
        assert KEY not in json.dumps(messages, ensure_ascii=False)  # 工具结果里回显的 key 也换成代号
        return "配好了。"

    fake_llm.push(first, second)
    turn = await app.agent.run_turn(f"帮我把这个 key 配上：{KEY}", session_id=MAIN)
    assert turn["status"] == "done"
    # 执行时拿真值：命令文本里只有结构化槽，真值只经受控通道（PAM_SECRET_<代号>）进这次执行的环境（C5-15）
    assert len(seen) == 1
    cmd, env = seen[0]
    assert KEY not in cmd
    slot = re.search(r"PAM_SECRET_[0-9a-f]{8}", cmd).group(0)
    assert env.get(slot) == KEY
    rows = app.db.all("SELECT role, content, tool_calls FROM messages WHERE session_id=?", (MAIN,))
    assert KEY not in json.dumps(rows, ensure_ascii=False)
    assert any("SECRET_" in (r["content"] or "") for r in rows if r["role"] == "user")


async def test_model_text_masked_in_stream_and_store(app, fake_llm, stream_frames):
    fake_llm.push(f"你的 key 是 {KEY} ，已经记下。")
    turn = await app.agent.run_turn("我的 key 是什么", session_id=MAIN)
    streamed = streamed_text(stream_frames)
    assert KEY not in streamed and "已经记下" in streamed
    assert KEY not in turn["text"]
    assert all(KEY not in _content(app, m) for m in turn["message_ids"])


async def test_turn_error_masked_everywhere(app, fake_llm, caplog):
    async def boom(messages):
        raise LLMError(f"401 from upstream: invalid key {KEY}", kind="auth")

    fake_llm.hook = boom
    filt = safety.LogRedactFilter(app.redactor)
    caplog.handler.addFilter(filt)
    done = []
    emit = app.agent.bus.emit
    app.agent.bus.emit = lambda t, p: (done.append(p) if t == DELTA_TURN_DONE else None, emit(t, p))[1]
    try:
        turn = await app.agent.run_turn("你好", session_id=MAIN)
    finally:
        app.agent.bus.emit = emit
        fake_llm.hook = None
        caplog.handler.removeFilter(filt)
    assert turn["status"] == "error" and KEY not in turn["error"] and "[已隐藏]" in turn["error"]
    assert done and KEY not in json.dumps(done, ensure_ascii=False)
    assert KEY not in json.dumps(app.db.all("SELECT payload FROM events"), ensure_ascii=False)
    assert KEY not in caplog.text and "turn error" in caplog.text


def test_log_filter_masks_message_args_and_traceback(app):
    rec = logging.LogRecord("x", logging.WARNING, __file__, 1, "命令：%s", (f"curl -H 'Authorization: Bearer {KEY}'",), None)
    try:
        raise RuntimeError(f"upstream said {KEY}")
    except RuntimeError:
        import sys

        rec.exc_info = sys.exc_info()
    safety.LogRedactFilter(app.redactor).filter(rec)
    out = logging.Formatter().format(rec)
    assert KEY not in out and "命令" in out


def test_connector_password_files_and_short_passwords(app, tmp_path):
    long_pw, smtp_pw = tmp_path / "imap.pw", tmp_path / "smtp.pw"
    long_pw.write_text("imap-pass-0123456789\n")
    smtp_pw.write_text("Xy7!q\n")  # 短于 min_len：整词精确遮
    app.connectors.config_path.write_text(
        f'[mail]\npassword_file = "{long_pw}"\nsmtp_password_file = "{smtp_pw}"\n')
    out = app.redactor.redact("imap=imap-pass-0123456789 smtp=Xy7!q word=aXy7!qb")
    assert "imap-pass-0123456789" not in out
    assert "smtp=[已隐藏]" in out and "aXy7!qb" in out  # 别的词里的同一串不动


def test_stream_redactor_key_split_across_chunks(app):
    s = safety.StreamRedactor(app.redactor)
    text = f"配置里写 Authorization: Bearer {KEY} 就好了。"
    out = "".join(s.feed(text[i:i + 3]) for i in range(0, len(text), 3)) + s.flush()
    assert KEY not in out and out.startswith("配置里写 Authorization: Bearer ") and out.endswith("就好了。")


def test_ref_is_stable_and_survives_restart(app):
    a = app.redactor.redact(f"token={KEY}")
    assert KEY not in a and a == app.redactor.redact(f"token={KEY}")
    ref = safety.SECRET_REF.search(a).group(0)
    fresh = mk(app, safety.Redactor)  # 重启后从 kv 读回（本机密钥封存）
    assert fresh.reveal(f"use {ref}") == f"use {KEY}"
    assert KEY not in (app.db.kv_get(safety.VAULT_KV) or "")
    assert app.redactor.mask_text(f"token={KEY}") == "token=[已隐藏]"


# 下面用到的「密钥」都是一眼能看出是假的串
PLAIN = [
    "I'll search the web for that and do some research.",
    "我用 web_search 和 glob_file_search 查了一下，分支名是 claude/fix-heartbeat-search。",
    "keyword: search", "Keyboard: search shortcuts", "sort_key: created_at", "key: search", "token: required",
    "max_tokens=100000", "monkey: banana_split", "secretary: alice_smith", "password_hint: favorite",
    "def search(query, key=None):\n    return index.lookup(query)",
    'params = {"key": "search"}  # 键名带引号',
    "cache_key = f'search:{q}'", 'KEY = os.environ["API_KEY"]', "token = jwt.encode(payload)",
    "GET /api/items?keyword=search&page=2",
]
SECRETS = [
    ("API_KEY=fake0000test1111", "fake0000test1111"),
    ('apiKey: "FAKE-not-a-real-key-123"', "FAKE-not-a-real-key-123"),
    ("client_secret=dummy_secret_value_xyz", "dummy_secret_value_xyz"),
    ('DB_PASSWORD="hunter2pw"', "hunter2pw"),
    ("PASSWORD=hunter", "hunter"),
    ("apikey=test1234abcd", "test1234abcd"),
    ("OPENAIKEY=fake9999zz", "fake9999zz"),
    ("authToken = notreal42token", "notreal42token"),
    ("Authorization: Bearer FAKEFAKEFAKEFAKE0000", "FAKEFAKEFAKEFAKE0000"),
    ("sk-proj-FAKEFAKEFAKEFAKE00000000", "sk-proj-FAKEFAKEFAKEFAKE00000000"),
]


def test_plain_words_and_code_are_not_secrets(app):
    from pam.guard.credentials import secret_spans

    for s in PLAIN:
        assert secret_spans(s) == [], s
        assert app.redactor.redact(s) == s, s


def test_secret_looking_values_are_still_masked(app):
    for s, v in SECRETS:
        out = app.redactor.redact(s)
        assert v not in out and "SECRET_" in out, (s, out)


def test_word_stashed_by_an_older_version_no_longer_spreads(app):
    """旧版把 key: search 的 search 封存成了代号，之后 web_search、research 里的 search 也被换掉；现在只换像密钥的、而且是整串出现的。"""
    app.redactor._ref_for("search")
    s = "用 web_search 搜一下，再 search 一次，做点 research"
    assert app.redactor.redact(s) == s
    real = "fake0000test1111"
    ref = safety.SECRET_REF.search(app.redactor.redact(f"API_KEY={real}")).group(0)
    assert app.redactor.redact(f"上次那个 {real} 还能用吗") == f"上次那个 {ref} 还能用吗"  # 真密钥单独出现照样换成代号


def test_ref_without_local_key_is_not_a_fixed_function_of_the_value(app, monkeypatch):
    """C16-12：没有本机密钥时代号原来是固定盐的 HMAC——任何人拿到代号都能离线验证猜的值。现在回落到进程内随机密钥。"""
    import hashlib
    import hmac

    class NoKey:
        def _local_key(self):
            raise OSError("no key")

    monkeypatch.setattr(app, "model_sources", NoKey(), raising=False)
    a, b = mk(app, safety.Redactor), mk(app, safety.Redactor)
    ra, rb = a._ref_for("sk-guess-me-123456"), b._ref_for("sk-guess-me-123456")
    legacy = "SECRET_" + hmac.new(b"pam-secret-ref", b"sk-guess-me-123456", hashlib.sha256).hexdigest()[:8]
    assert ra != legacy and rb != legacy and ra != rb
    assert a._ref_for("sk-guess-me-123456") == ra  # 同一进程内同一个值仍是同一个代号


# ---------- 常驻日志装配：脱敏 / 异常格式化 / 实际输出都离开事件循环（cli 队列） ----------

@contextmanager
def _cli_logging_isolated(app, monkeypatch):
    from pam import cli
    from pam.datalife.data_controls import RING

    root = logging.getLogger()
    old_handlers = list(root.handlers)
    old_level = root.level
    old_lines = RING.lines
    for h in list(root.handlers):
        if type(h) is logging.StreamHandler:
            root.removeHandler(h)
    RING.lines = deque(maxlen=2000)
    try:
        yield cli, RING
    finally:
        for h in list(root.handlers):
            if h not in old_handlers:
                root.removeHandler(h)
        for h in old_handlers:
            if h not in root.handlers:
                root.addHandler(h)
        root.setLevel(old_level)
        RING.lines = old_lines


def test_resident_log_queue_prepare_does_not_format_on_caller_thread():
    from pam import cli

    calls = []

    class SlowArg:
        def __str__(self):
            calls.append("str")
            time.sleep(0.2)
            return "rendered"

    q = queue.SimpleQueue()
    h = cli._LogQueueHandler(q)
    rec = logging.LogRecord("pam.test", logging.ERROR, __file__, 1, "value=%s", (SlowArg(),), None)
    out = h.prepare(rec)
    assert calls == []  # prepare 不能走 QueueHandler 默认的 self.format(record)
    assert out is not rec and out.msg == "value=%s" and out.args and q.empty()


def test_resident_log_queue_offloads_slow_redaction_and_flushes_file_ring(app, monkeypatch):
    calls = []
    main_thread = threading.get_ident()
    real = app.redactor.mask_text

    def slow(text, *a, **k):
        calls.append(threading.get_ident())
        if "SLOW-MARKER" in str(text):
            time.sleep(0.25)
        return real(text, *a, **k)

    monkeypatch.setattr(app.redactor, "mask_text", slow)
    with _cli_logging_isolated(app, monkeypatch) as (cli, RING):
        with cli._resident_logging(app, file=True):
            t0 = time.perf_counter()
            logging.getLogger("pam.audit").info("health 503 SLOW-MARKER %s", KEY)
            elapsed = time.perf_counter() - t0
            assert elapsed < 0.12, f"事件循环线程被脱敏阻塞了 {elapsed:.3f}s"
        text = (app.cfg.data_dir / "logs" / "core.log").read_text(encoding="utf-8")
        ring = "\n".join(RING.lines)
        assert "health 503 SLOW-MARKER" in text and KEY not in text and "[已隐藏]" in text
        assert "health 503 SLOW-MARKER" in ring and KEY not in ring
        assert calls and all(t != main_thread for t in calls)
        assert len(calls) == 1  # 一条记录只脱敏一次，不在流/文件/环上各读一遍配置


def test_resident_log_queue_redacts_traceback_on_listener_thread(app, monkeypatch):
    calls = []
    main_thread = threading.get_ident()
    real = app.redactor.mask_text

    def record_thread(text, *a, **k):
        calls.append((threading.get_ident(), str(text)))
        return real(text, *a, **k)

    monkeypatch.setattr(app.redactor, "mask_text", record_thread)
    with _cli_logging_isolated(app, monkeypatch) as (cli, RING):
        with cli._resident_logging(app, file=True):
            try:
                raise RuntimeError(f"upstream rejected key {KEY}")
            except RuntimeError:
                logging.getLogger("pam.audit").exception("health 503")
        text = (app.cfg.data_dir / "logs" / "core.log").read_text(encoding="utf-8")
        ring = "\n".join(RING.lines)
        assert "health 503" in text and "Traceback" in text and "RuntimeError" in text
        assert KEY not in text and "upstream rejected key" in text and "[已隐藏]" in text
        assert "RuntimeError" in ring and KEY not in ring
        assert calls and all(t != main_thread for t, _ in calls)
        assert any("Traceback" in msg for _, msg in calls)  # 异常栈也在监听线程里格式化后再脱敏


def test_resident_log_queue_filter_exception_fails_closed_and_listener_survives(app, monkeypatch):
    class UncaughtRedactorError(Exception):
        pass

    real = app.redactor.mask_text

    def boom(text, *a, **k):
        if KEY in str(text):
            raise UncaughtRedactorError("vault exploded")
        return real(text, *a, **k)

    monkeypatch.setattr(app.redactor, "mask_text", boom)
    with _cli_logging_isolated(app, monkeypatch) as (cli, RING):
        with cli._resident_logging(app, file=True):
            log = logging.getLogger("pam.audit")
            try:
                raise RuntimeError(f"upstream {KEY}")
            except RuntimeError:
                log.exception("bad %s", KEY)
            log.warning("after-filter-crash")
        text = (app.cfg.data_dir / "logs" / "core.log").read_text(encoding="utf-8")
        ring = "\n".join(RING.lines)
        assert KEY not in text and KEY not in ring
        assert "日志遮盖出错" in text
        assert "after-filter-crash" in text and "after-filter-crash" in ring  # 监听线程没被异常杀掉，后续日志照常落盘


def test_resident_log_windows_console_warning_keeps_file_and_ring_info(app, monkeypatch):
    stream = io.StringIO()
    monkeypatch.setattr("sys.stderr", stream)
    monkeypatch.setenv("PAM_CORE_LOG", "pam-core.log")
    with _cli_logging_isolated(app, monkeypatch) as (cli, RING):
        with cli._resident_logging(app, file=True):
            log = logging.getLogger("pam.audit")
            log.info("info-marker %s", KEY)
            log.warning("warn-marker %s", KEY)
        err = stream.getvalue()
        file_text = (app.cfg.data_dir / "logs" / "core.log").read_text(encoding="utf-8")
        ring = "\n".join(RING.lines)
        assert "info-marker" not in err and "warn-marker" in err and KEY not in err
        assert "info-marker" in file_text and "warn-marker" in file_text and KEY not in file_text
        assert "info-marker" in ring and "warn-marker" in ring and KEY not in ring
