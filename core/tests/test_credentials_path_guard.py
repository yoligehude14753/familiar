"""Regression tests for Fix #1: paths, source files, and kebab-case repo names must never be stashed as secrets."""
from __future__ import annotations

import json

from pam.guard import credentials, safety


def test_paths_source_files_and_repo_slugs_are_never_classified_as_secrets():
    samples = [
        "secret_path=/Users/yoligehude/Documents/personal-ai-muse",
        "key_file=guard/credpaths.py",
        "token_dir=~/Documents/personal-ai-muse",
        "api_key_env=OPENAI_API_KEY",
        "password_file=/etc/familiar/secret.txt",
        "token_path=./core/src/pam/guard/credentials.py",
        "key_root=C:\\Users\\alice\\Documents\\personal-ai-muse",
    ]
    for sample in samples:
        assert credentials.secret_spans(sample) == [], f"false-positive secret span in {sample!r}"
        assert credentials.redact_secrets(sample) == sample


def test_real_machine_secrets_remain_detected():
    real_cases = [
        ("API_KEY=sk-proj-AbCdEfGhIjKlMnOpQrStUv123456", "sk-proj-AbCdEfGhIjKlMnOpQrStUv123456"),
        ("aws_secret_access_key=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"),
        ("TOKEN=ghp_1234567890abcdef1234567890abcdef1234", "ghp_1234567890abcdef1234567890abcdef1234"),
        ("client_secret=dummy_secret_value_xyz", "dummy_secret_value_xyz"),
        ("DB_PASSWORD=hunter", "hunter"),
        ("authToken=AbCdEfGhIjKlMnOpQrSt", "AbCdEfGhIjKlMnOpQrSt"),
        # 强上下文赋值里的路径 / 连字符样式也必须是凭据，不能被路径/slug 过滤跳过
        ("DB_PASSWORD=correct-horse-battery-staple", "correct-horse-battery-staple"),
        ("API_KEY=/AbCdEfGhIjKlMnOpQrStUv", "/AbCdEfGhIjKlMnOpQrStUv"),
        ("SECRET=/Users/yoligehude/Documents/personal-ai-muse", "/Users/yoligehude/Documents/personal-ai-muse"),
        ("API_KEY=guard/credpaths.py", "guard/credpaths.py"),
        ("TOKEN=personal-ai-muse", "personal-ai-muse"),
        ('client_secret="personal-ai-muse"', "personal-ai-muse"),
        ("WEBHOOK_SECRET_URL=https://hooks.example.test/abcdefghij", "https://hooks.example.test/abcdefghij"),
        ("CLIENT_SECRET_ENDPOINT=https://api.example.test/secret-endpoint", "https://api.example.test/secret-endpoint"),
    ]
    for text, secret in real_cases:
        out = credentials.redact_secrets(text)
        assert secret not in out, f"missed real secret in {text!r}"


def test_legacy_polluted_vault_path_entries_do_not_spread_on_upgrade(app):
    """Even if an older pam.db already stashed workspace paths with spread=True, Redactor must not mask paths."""
    app.redactor._ref_for("/Users/yoligehude/Documents/personal-ai-muse", detected=True)
    app.redactor._ref_for("personal-ai-muse", detected=True)
    app.redactor._ref_for("guard/credpaths.py", detected=True)
    app.redactor._ref_for("realSecretToken987654", detected=True)

    path_text = "cwd=/Users/yoligehude/Documents/personal-ai-muse file=guard/credpaths.py repo=personal-ai-muse"
    assert app.redactor.mask_text(path_text) == path_text
    assert app.redactor.redact(path_text) == path_text

    # Real stashed secret MUST still be redacted everywhere.
    mixed = f"{path_text} leak=realSecretToken987654"
    masked = app.redactor.mask_text(mixed)
    assert "realSecretToken987654" not in masked
    assert "/Users/yoligehude/Documents/personal-ai-muse" in masked
    assert "guard/credpaths.py" in masked
    assert "personal-ai-muse" in masked
    # Verify vault still loads validly
    assert json.loads(app.db.kv_get(safety.VAULT_KV) or "{}")
