# ops/inject_proactive_card.py：默认 dry-run（不连 Core、不读令牌）；--apply 才调 proactive.card.inject；令牌只用于连接、不打印；旧 Core（unknown_method）不改任何东西。
# 用假的 RPC 端，不起 Core；Core 一侧的方法见 test_proactive_exit_cards.py 末尾 test_inject_card_*。
import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# ops/inject_proactive_card.py 不进开源仓；本文件从头到尾在验这个脚本的 dry-run / 令牌口径，缺席即整模块跳过。
if not (ROOT / "ops" / "inject_proactive_card.py").is_file():
    pytest.skip("ops 私有注入脚本不在开源仓（私有覆盖层注入）", allow_module_level=True)
sys.path.insert(0, str(ROOT / "ops"))
import inject_proactive_card as ic  # noqa: E402

SECRET = "pat_" + "s" * 43


class FakeRpc:
    calls: list = []
    fail: str | None = None

    def __init__(self, http, url, token, node_id):
        self.url, self.token, self.node_id = url, token, node_id
        FakeRpc.calls.append(("init", url, node_id))

    async def connect(self):
        FakeRpc.calls.append(("connect",))

    async def call(self, method, params, timeout=30):
        FakeRpc.calls.append((method, params))
        if FakeRpc.fail:
            raise RuntimeError(f"{method}: {FakeRpc.fail}")
        return {"item_id": "pci_1", "artifact_id": params.get("artifact_id", "art_x"), "message_id": "msg_1", "delivered": True, "held_reason": None}


@pytest.fixture(autouse=True)
def reset(tmp_path, monkeypatch):
    FakeRpc.calls, FakeRpc.fail = [], None
    monkeypatch.setattr(ic, "LOG_FILE", tmp_path / "default-log.jsonl")  # 不往真的 ~/.cache 写


@pytest.fixture
def token_dir(tmp_path):
    f = tmp_path / "token-28810-familiar-demo-drv"
    f.write_text(SECRET + "\n")
    return f


def args(*argv):
    return ic.parser().parse_args(list(argv))


def run(a, out, log=None):
    return asyncio.run(ic.run(a, rpc_factory=FakeRpc, out=out, log_path=log))


def test_dry_run_is_default_and_sends_nothing(token_dir):
    lines = []
    rc = run(args("--core-url", "http://127.0.0.1:1", "--text", "看到了：手机相册里多了 3 段视频\n做了：已经剪好一个 24 秒的竖屏版本，打开看一下", "--artifact-id", "art_1",
                  "--token-file", str(token_dir)), lines.append)
    assert rc == 0 and FakeRpc.calls == []
    shown = "\n".join(lines)
    assert "dry-run" in shown and "手机相册里多了 3 段视频" in shown and "24 秒" in shown and '"artifact_id": "art_1"' in shown and SECRET not in shown


def test_apply_calls_inject_with_card_fields_and_never_prints_token(token_dir):
    lines = []
    rc = run(args("--apply", "--core-url", "http://127.0.0.1:1", "--seen", "相册多了视频", "--did", "剪好了", "--artifact-path", "outputs/v3.mp4", "--title", "卡点竖屏版",
                  "--token-file", str(token_dir)), lines.append)
    assert rc == 0
    assert FakeRpc.calls[0] == ("init", "http://127.0.0.1:1", "familiar-demo-drv") and FakeRpc.calls[1] == ("connect",)
    method, params = FakeRpc.calls[2]
    assert method == "proactive.card.inject"
    assert params == {"seen": "相册多了视频", "did": "剪好了", "button": "打开", "source": "proactive", "artifact_path": "outputs/v3.mp4", "title": "卡点竖屏版"}
    assert SECRET not in "\n".join(lines)


def test_old_core_without_method_reports_and_exits_3(token_dir):
    FakeRpc.fail = "unknown_method 没有方法 proactive.card.inject"
    lines = []
    assert run(args("--apply", "--core-url", "http://x", "--did", "d", "--artifact-id", "a", "--token-file", str(token_dir)), lines.append) == 3
    assert "还没有 proactive.card.inject" in "\n".join(lines)


def test_text_split_and_validation(token_dir):
    assert ic.split_text("看到了：A\\n做了：B，C") == ("A", "B，C")
    assert ic.split_text("只有一句") == ("", "只有一句")
    with pytest.raises(SystemExit):
        ic.build_params(args("--did", "d"))  # 没给产物
    with pytest.raises(SystemExit):
        ic.build_params(args("--did", "d", "--artifact-id", "a", "--artifact-path", "p"))  # 两个都给
    with pytest.raises(SystemExit):
        ic.build_params(args("--artifact-id", "a"))  # 没有 did
    with pytest.raises(SystemExit):
        asyncio.run(ic.run(args("--apply", "--did", "d", "--artifact-id", "a"), rpc_factory=FakeRpc))  # --apply 没有 --core-url


def test_token_lookup_takes_node_id_from_file_name_and_rejects_non_access(tmp_path):
    (tmp_path / "token-1-old").write_text(SECRET)
    new = tmp_path / "token-28810-demo-b"
    new.write_text(SECRET)
    import os, time
    os.utime(tmp_path / "token-1-old", (time.time() - 100, time.time() - 100))
    assert ic.find_token(None, tmp_path) == (SECRET, "demo-b")
    bad = tmp_path / "token-2-x"
    bad.write_text("prt_refresh")
    with pytest.raises(SystemExit):
        ic.find_token(str(bad))


def test_apply_logs_message_id_and_rollback_uses_normal_delete(token_dir, tmp_path):
    import json
    log = tmp_path / "inject-log.jsonl"
    assert run(args("--apply", "--core-url", "http://c", "--did", "d", "--artifact-id", "a", "--token-file", str(token_dir)), lambda s: None, log) == 0
    rec = json.loads(log.read_text().splitlines()[0])
    assert rec["message_id"] == "msg_1" and rec["item_id"] == "pci_1" and rec["action"] == "apply" and SECRET not in log.read_text()
    FakeRpc.calls = []
    lines = []
    assert run(args("--rollback", "msg_1"), lines.append, log) == 0 and FakeRpc.calls == [] and "dry-run" in lines[0]  # 默认不删
    assert run(args("--rollback", "msg_1", "--apply", "--core-url", "http://c", "--token-file", str(token_dir)), lines.append, log) == 0
    assert ("messages.delete", {"message_id": "msg_1"}) in FakeRpc.calls
    assert json.loads(log.read_text().splitlines()[1])["action"] == "rollback"
