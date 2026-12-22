"""T-124：统一敏感闸（L1 路径 / L2 正文 / L3 工具参数）的用例。

验收口径对齐 §4.2 T-124 与 §5.3「隐私硬隔离」：
- L1/L2 命中 → `verdict() == "block"`，回执里带得出文件 + 规则 + 行号（调用方据此降级 private 并写审计）；
- L3 命中 → 只替换成 `hsurr:` 替身，不阻断（归档器 T-121 靠这条把工具参数脱敏后落盘）；
- `.env` / `AKIA` / `sk-live-` / 内网 IP 各有一例；
- 白名单放行要留审计（谁被放过、按哪条、为什么）；
- 回执里的 quote 不能把原文密钥抄出去。

跑：cd core && .venv/bin/python -m pytest tests/group/test_sensitive_gate.py -q
"""
from __future__ import annotations

import pytest

from pam.share_sync import Hit, SensitiveGate
from pam.share_sync.sensitive_gate import SURROGATE, scan_tree

SK_LIVE = "sk-live-abcdefgh12345678"
AKIA = "AKIAIOSFODNN7EXAMPLE"


# ---------------------------------------------------------------------------
# L1：路径即凭据
# ---------------------------------------------------------------------------


def test_l1_env_path_blocks_and_receipt_names_the_file() -> None:
    gate = SensitiveGate()
    hit = gate.scan_path("deploy/prod.env")
    assert isinstance(hit, Hit)
    assert (hit.layer, hit.rule, hit.path, hit.line) == ("L1", "env_file", "deploy/prod.env", 0)
    assert gate.verdict() == "block"
    receipt = gate.receipt()
    assert receipt["verdict"] == "block"
    assert receipt["files"] == [{"path": "deploy/prod.env", "rule": "env_file", "line": 0, "layer": "L1"}]


@pytest.mark.parametrize(
    "path, rule",
    [
        (".env", "env_file"),
        ("config/prod.env", "env_file"),
        ("keys/id_rsa.pub", "ssh_private_key"),
        ("docs/api-credentials.md", "credential_file"),
        ("build/.npmrc", "dot_secret_file"),
        (".aws/config", "aws_dir"),
        (".ssh/known_hosts", "ssh_dir"),
        ("certs/server.pem", "private_key_file"),
        (".git-credentials", "dot_secret_file"),
    ],
)
def test_l1_path_rules_cover_the_usual_credential_locations(path: str, rule: str) -> None:
    gate = SensitiveGate()
    hit = gate.scan_path(path)
    assert hit is not None and (hit.layer, hit.rule) == ("L1", rule)
    assert gate.verdict() == "block"


def test_l1_clean_path_is_not_a_hit() -> None:
    gate = SensitiveGate()
    assert gate.scan_path("交付物/反馈意见_v2.docx") is None
    assert gate.verdict() == "clean"


# ---------------------------------------------------------------------------
# L2：正文特征（带行号）
# ---------------------------------------------------------------------------


def test_l2_aws_key_blocks_with_line_number() -> None:
    gate = SensitiveGate()
    text = "line one\nAWS_ACCESS_KEY_ID=" + AKIA + "\nline three\n"
    hits = gate.scan_text(text, path="src/upload.js")
    assert [(h.layer, h.rule, h.line) for h in hits] == [("L2", "aws_access_key", 2)]
    assert gate.verdict() == "block"


def test_l2_openai_key_blocks_and_quote_does_not_leak_it() -> None:
    gate = SensitiveGate()
    hits = gate.scan_text(f'const key = "{SK_LIVE}";', path="src/llm.js")
    assert [h.rule for h in hits] == ["openai_key"]
    assert SK_LIVE not in hits[0].quote
    assert SURROGATE + "openai_key" in hits[0].quote


def test_l2_private_key_block_and_github_token_and_slack_token() -> None:
    gate = SensitiveGate()
    text = "\n".join([
        "-----BEGIN PRIVATE KEY-----",
        "MIIEvQIBADANBg",
        "-----END PRIVATE KEY-----",
        "token = ghp_0123456789abcdefghijABCDEFGHIJ",
        "slack = xoxb-123456789012-abcdefghijkl",
    ])
    hits = gate.scan_text(text, path="notes.txt")
    assert [h.rule for h in hits] == ["private_key_block", "github_token", "token_assignment", "slack_token"]
    assert [h.line for h in hits] == [1, 4, 4, 5]  # 同一行两条规则各记一条（审计要看全）


@pytest.mark.parametrize("addr", ["10.0.0.5", "192.168.1.20", "172.16.3.4", "169.254.169.254"])
def test_l2_internal_ip_blocks(addr: str) -> None:
    gate = SensitiveGate()
    hits = gate.scan_text(f"db_host={addr}", path=".familiar/sessions/sess_01.jsonl")
    assert [h.rule for h in hits] == ["internal_ip"]
    assert gate.verdict() == "block"


@pytest.mark.parametrize("addr", ["8.8.8.8", "127.0.0.1", "172.32.0.1"])
def test_l2_public_and_loopback_addresses_are_not_hits(addr: str) -> None:
    gate = SensitiveGate()
    assert gate.scan_text(f"server={addr}", path="README.md") == []
    assert gate.verdict() == "clean"


@pytest.mark.parametrize("text, rule", [
    ("password = hunter2", "password_assignment"),
    ("DB_PASSWORD: s3cret", "password_assignment"),
    ("access_token=abcdef123456", "token_assignment"),
    ("api_key: zzzzzz", "token_assignment"),
])
def test_l2_password_and_token_assignment_blocks(text: str, rule: str) -> None:
    gate = SensitiveGate()
    hits = gate.scan_text(text, path=".env.example.generated")
    assert [h.rule for h in hits] == [rule]
    assert gate.verdict() == "block"


def test_l2_multiple_lines_are_all_reported_in_order() -> None:
    gate = SensitiveGate()
    text = "ok\nkey=sk-live-zzzzzzzzzzzzzzzz\nok\npassword=pw\n"
    hits = gate.scan_text(text, path="a.txt")
    assert [(h.rule, h.line) for h in hits] == [("openai_key", 2), ("password_assignment", 4)]


# ---------------------------------------------------------------------------
# L3：工具参数（替换替身，不阻断）
# ---------------------------------------------------------------------------


def test_l3_redact_args_replaces_secrets_with_hsurr_and_does_not_block() -> None:
    gate = SensitiveGate()
    out = gate.redact_args({"api_key": SK_LIVE, "model": "deepseek-chat", "nested": {"token": "abc123456"}})
    assert out["api_key"] == SURROGATE + "arg_api_key"
    assert out["model"] == "deepseek-chat"
    assert out["nested"]["token"].startswith(SURROGATE)
    assert gate.verdict() == "redact"
    assert not gate.blocked


def test_l3_url_credentials_go_through_egress_redact() -> None:
    gate = SensitiveGate()
    out = gate.redact_args({"proxy": "socks5h://user:pass@8.8.4.4:1080"})
    assert "user:pass" not in out["proxy"]
    assert out["proxy"].startswith("socks5h://…@")
    assert [h.rule for h in gate.hits] == ["url_credentials"]


def test_l3_keeps_lists_and_non_strings_intact() -> None:
    gate = SensitiveGate()
    out = gate.redact_args({"args": ["plain", 3, True, {"authorization": "Bearer abc"}], "timeout": 5})
    assert out["args"][0] == "plain" and out["args"][1] == 3 and out["args"][3]["authorization"].startswith(SURROGATE)
    assert out["timeout"] == 5


def test_l3_hit_path_points_at_the_parameter() -> None:
    gate = SensitiveGate()
    gate.redact_args({"headers": {"Authorization": "Bearer xyz"}}, path="tool.params")
    hit = gate.hits[0]
    assert (hit.layer, hit.path) == ("L3", "tool.params.headers.Authorization")


# ---------------------------------------------------------------------------
# 白名单与自定义规则
# ---------------------------------------------------------------------------


def test_whitelist_allows_and_leaves_an_audit_trail() -> None:
    gate = SensitiveGate(rules={"whitelist": [{"pattern": "*.env.example", "why": "模板里没有真实密钥"}]})
    assert gate.scan_path(".env.example") is None
    assert gate.verdict() == "clean"
    assert gate.audit == [{"path": ".env.example", "layer": "L1", "rule": "env_file",
                           "why": "模板里没有真实密钥", "pattern": "*.env.example"}]
    assert gate.receipt()["allowed"][0]["path"] == ".env.example"


def test_whitelist_is_layer_scoped() -> None:
    gate = SensitiveGate(rules={"whitelist": [{"pattern": "docs/*.md", "why": "示例文档", "layer": "L2"}]})
    assert gate.scan_text("password = demo", path="docs/guide.md") == []   # L2 放行
    assert gate.scan_path("docs/.env") is not None                          # L1 不在放行范围


def test_custom_rules_extend_the_defaults() -> None:
    gate = SensitiveGate(rules={"text": [{"rule": "internal_host", "pattern": r"internal\.corp"}]})
    hits = gate.scan_text("goto internal.corp now", path="run.sh")
    assert [h.rule for h in hits] == ["internal_host"]
    assert gate.scan_text("token=abc", path="run.sh")  # 默认规则还在


# ---------------------------------------------------------------------------
# 文件级扫描与审计事件
# ---------------------------------------------------------------------------


def test_scan_file_skips_binary_and_oversized(tmp_path) -> None:
    binary = tmp_path / "blob.bin"
    binary.write_bytes(b"\x00\x01sk-live-" + b"a" * 32)
    big = tmp_path / "huge.log"
    big.write_bytes(b"x" * 64)
    gate = SensitiveGate(max_scan_bytes=32)
    assert gate.scan_file(binary, "blob.bin") == []
    assert gate.scan_file(big, "huge.log") == []
    text = tmp_path / "note.md"
    text.write_text("AKIA" + AKIA[4:] + "\n", "utf-8")
    assert [h.rule for h in gate.scan_file(text, "note.md")] == ["aws_access_key"]


def test_scan_tree_walks_paths_and_contents(tmp_path) -> None:
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "prod.env").write_text("A=1\n", "utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "x.py").write_text("KEY = '" + SK_LIVE + "'\n", "utf-8")
    _, hits = scan_tree(tmp_path)
    assert sorted(h.rule for h in hits) == ["env_file", "openai_key"]


def test_audit_event_records_the_downgrade() -> None:
    gate = SensitiveGate()
    gate.scan_text("password=hunter2", path=".familiar/sessions/sess_02.jsonl")
    event = gate.to_audit_event(project_id="prj_7f3c1a", session_id="sess_02", member_id="mem_owner")
    assert event["kind"] == "sensitive.blocked"
    assert event["verdict"] == "block"
    assert event["session_id"] == "sess_02"
    assert event["files"][0] == {"path": ".familiar/sessions/sess_02.jsonl", "rule": "password_assignment",
                                 "line": 1, "layer": "L2"}


def test_reset_clears_hits_and_verdict() -> None:
    gate = SensitiveGate()
    gate.scan_path(".env")
    assert gate.verdict() == "block"
    gate.reset()
    assert gate.verdict() == "clean" and gate.receipt()["hits"] == []
