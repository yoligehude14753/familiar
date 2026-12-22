"""W32 测试门禁自检。

全部使用临时假仓库 / 假 worker / 假 Python / 假 rolldown，不读真实 HOME、不联网、不启动真实
Chromium；真实 Chromium 验收入口单独由 scripts/run_rc6_rendering.sh 运行。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CHECK_SCRIPT = REPO / "scripts/check_annual_followup.sh"
WEB_RUNNER = REPO / "web/test/run_all.sh"
RENDER_SCRIPT = REPO / "scripts/run_rc6_rendering.sh"

RENDER_NODES = [
    "tests/annual_report/test_billing_contract.py::test_real_html_receipt_chart_accessible_and_chat_share_facts[zh-expected_labels0]",
    "tests/annual_report/test_billing_contract.py::test_real_html_receipt_chart_accessible_and_chat_share_facts[en-expected_labels1]",
    "tests/annual_report/test_billing_contract.py::test_partial_bill_is_explicitly_marked_in_real_render",
    "tests/annual_report/test_localization_contract.py::test_rendered_visible_copy_is_natural_chinese_and_regular_english",
    "tests/annual_report/test_localization_contract.py::test_model_copy_cannot_override_deterministic_numbers_or_project_facts",
    "tests/annual_report/test_rc6_review_language.py::test_w26_chromium_visible_screens_and_poster_svg_keep_quote_literally",
    "tests/annual_report/test_rc6_review_language.py::test_billing_template_consumes_known_subtotal_and_priced_usage_flags",
]

R3_LAYER_FILES = {
    "T1": ["tests/annual_report/test_rc6_review_r3_annual_data.py"],
    "T2": ["tests/annual_report/test_rc6_review_r3_annual_data.py"],
    "T3": ["tests/annual_report/test_rc6_review_r3_billing.py"],
    "T4": [
        "tests/test_rc6_review_r3_privacy.py",
        "tests/annual_report/test_rc6_review_r3_language.py",
    ],
    "T5": ["tests/test_rc6_review_r3_first_screen.py"],
    "T6": ["tests/annual_report/test_rc6_review_r3_publish_share.py"],
    "T7": ["tests/test_rc6_review_r3_relationships.py"],
    "T8": ["tests/test_rc6_review_r3_android_conn.py"],
    "T9": ["tests/test_rc6_review_r3_e1_vet.py"],
}
R3_WEB_TESTS = ["rc6ReviewR3ShareViewer", "rc6ReviewR3FirstScreen"]
FAKE_COLLECT_SH = "#!/bin/sh\nfor a in \"$@\"; do case \"$a\" in *.py) printf '%s::test_ok\\n' \"$a\";; esac; done\nexit 0\n"


def _clean_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("RC6_") or key in {
            "PY", "PYTHONPATH", "PLAYWRIGHT_BROWSERS_PATH", "WEB_TEST_TMPDIR",
            "WEB_TEST_KEEP_TMP", "WEB_TEST_TIMEOUT", "WEB_TEST_TZ", "WEB_TEST_PORT",
        }:
            env.pop(key, None)
    home = tmp_path / "host-home"
    tmp = tmp_path / "host-tmp"
    home.mkdir(parents=True, exist_ok=True)
    tmp.mkdir(parents=True, exist_ok=True)
    env.update({
        "HOME": str(home),
        "TMPDIR": str(tmp),
        "XDG_CONFIG_HOME": str(tmp / "xdg-config"),
        "XDG_DATA_HOME": str(tmp / "xdg-data"),
        "XDG_CACHE_HOME": str(tmp / "xdg-cache"),
    })
    env.update(extra)
    return env


def _run(cmd: list[str], *, cwd: Path, env: dict[str, str], timeout: int = 90) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True, timeout=timeout)


def _layer_files(layer: str) -> list[str]:
    text = CHECK_SCRIPT.read_text(encoding="utf-8")
    match = re.search(rf"(?ms)^\s*{layer}\)\s*\n\s*LAYER_TESTS=\(\n(.*?)^\s*\) ;;", text)
    assert match, f"无法从 check_annual_followup.sh 解析 {layer} 测试列表"
    files = []
    for line in match.group(1).splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and stripped.endswith(".py"):
            files.append(stripped)
    assert files, f"{layer} 测试列表为空"
    return files


def _install_fake_check_repo(tmp_path: Path) -> tuple[Path, Path]:
    fake_repo = tmp_path / "check-repo"
    scripts = fake_repo / "scripts"
    scripts.mkdir(parents=True)
    dst = scripts / "check_annual_followup.sh"
    shutil.copy2(CHECK_SCRIPT, dst)
    dst.chmod(0o755)
    for layer in ("T1", "T9"):
        for rel in _layer_files(layer):
            path = fake_repo / "core" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("def test_stub():\n    pass\n", encoding="utf-8")
    worker_log = tmp_path / "worker.log"
    worker = scripts / "test_all.sh"
    worker.write_text(
        "#!/usr/bin/env bash\n"
        'printf \'%s\\n\' "$*" >> "${RC6_FAKE_WORKER_LOG:?}"\n'
        'fail="${RC6_FAKE_FAIL_LAYER:-}"\n'
        'if [ "$fail" = "T1" ]; then case " $* " in *test_census_guards_v5.py*) exit 11;; esac; fi\n'
        'if [ "$fail" = "T9" ]; then case " $* " in *test_rc6_annual_pipeline.py*) exit 12;; esac; fi\n'
        "exit 0\n",
        encoding="utf-8",
    )
    worker.chmod(0o755)
    return fake_repo, worker_log


def test_check_dispatches_all_requested_layers_and_reports_failed_layer(tmp_path: Path) -> None:
    fake_repo, worker_log = _install_fake_check_repo(tmp_path)
    script = fake_repo / "scripts/check_annual_followup.sh"
    env = _clean_env(tmp_path, RC6_FAKE_WORKER_LOG=str(worker_log))

    ok = _run(["bash", str(script), "T1", "T9"], cwd=fake_repo, env=env)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    lines = worker_log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2, lines
    assert lines[0].startswith("core ") and "test_census_guards_v5.py" in lines[0]
    assert lines[1].startswith("core ") and "test_rc6_annual_pipeline.py" in lines[1]
    assert "✓ 业务层 T1（数据源与迁移）通过" in ok.stdout
    assert "✓ 业务层 T9（产品内部端到端）通过" in ok.stdout
    assert "✓ RC6 指定业务层全部通过（2 层：T1 T9）" in ok.stdout

    worker_log.write_text("", encoding="utf-8")
    failed = _run(
        ["bash", str(script), "T1", "T9"],
        cwd=fake_repo,
        env=_clean_env(tmp_path, RC6_FAKE_WORKER_LOG=str(worker_log), RC6_FAKE_FAIL_LAYER="T9"),
    )
    assert failed.returncode != 0, failed.stdout + failed.stderr
    lines = worker_log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2, lines
    assert "test_census_guards_v5.py" in lines[0]
    assert "test_rc6_annual_pipeline.py" in lines[1]
    combined = failed.stdout + failed.stderr
    assert "✗ 业务层 T9（产品内部端到端）失败（rc=1）" in combined
    assert "失败层：T9" in combined
    assert "成功" not in failed.stdout or "全部通过" not in failed.stdout

    # 前面层失败也必须继续调度后面的层并列出失败层。
    worker_log.write_text("", encoding="utf-8")
    first_failed = _run(
        ["bash", str(script), "T1", "T9"],
        cwd=fake_repo,
        env=_clean_env(tmp_path, RC6_FAKE_WORKER_LOG=str(worker_log), RC6_FAKE_FAIL_LAYER="T1"),
    )
    assert first_failed.returncode != 0
    assert len(worker_log.read_text(encoding="utf-8").splitlines()) == 2
    assert "失败层：T1" in (first_failed.stdout + first_failed.stderr)


def test_check_rejects_duplicate_unknown_empty_and_mixed_extra_arguments(tmp_path: Path) -> None:
    fake_repo, worker_log = _install_fake_check_repo(tmp_path)
    script = fake_repo / "scripts/check_annual_followup.sh"
    cases = [
        (["T1", "T1"], "重复业务层"),
        (["T1", "t1"], "重复业务层"),
        (["T1", "T99"], "未知参数或业务层"),
        (["T1", "T9", "extra"], "未知参数或业务层"),
        (["T1", ""], "业务层参数不能为空"),
        ([""], "参数不能为空"),
        (["check", "T1"], "多参数仅支持"),
        (["contracts", "T1"], "多参数仅支持"),
        (["T1", "check"], "多参数仅支持"),
    ]
    for args, expected in cases:
        worker_log.write_text("", encoding="utf-8")
        result = _run(
            ["bash", str(script), *args],
            cwd=fake_repo,
            env=_clean_env(tmp_path, RC6_FAKE_WORKER_LOG=str(worker_log)),
        )
        combined = result.stdout + result.stderr
        assert result.returncode == 2, (args, result.returncode, combined)
        assert expected in combined, (args, combined)
        assert worker_log.read_text(encoding="utf-8") == "", (args, "非法参数不应启动任何 worker")


def _install_fake_check_all_layers(tmp_path: Path, fake_python_body: str) -> tuple[Path, Path]:
    fake_repo = tmp_path / "check-all-repo"
    scripts = fake_repo / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (fake_repo / "ops/ci").mkdir(parents=True)
    (fake_repo / "web/test").mkdir(parents=True)
    (fake_repo / "android").mkdir(parents=True)
    (fake_repo / "core").mkdir(parents=True)
    shutil.copy2(CHECK_SCRIPT, scripts / "check_annual_followup.sh")
    for rel in (
        "scripts/test_all.sh",
        "ops/run_core_pytest.sh",
        "ops/ci/check_ratchets.sh",
        "web/test/run_all.sh",
        "android/gradlew",
    ):
        path = fake_repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        path.chmod(0o755)
    shutil.copy2(RENDER_SCRIPT, scripts / "run_rc6_rendering.sh")
    (scripts / "run_rc6_rendering.sh").chmod(0o755)
    (fake_repo / "web/package.json").write_text(
        json.dumps({"scripts": {"test": "node --test", "build:zh": "true", "build:en": "true"}}),
        encoding="utf-8",
    )
    text = CHECK_SCRIPT.read_text(encoding="utf-8")
    web_match = re.search(r"(?ms)^WEB_TESTS=\(([^)]*)\)", text)
    assert web_match
    for name in web_match.group(1).split():
        path = fake_repo / "web/test" / f"{name}.test.ts"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("// stub\n", encoding="utf-8")
    site_match = re.search(r"(?ms)^SITE_TESTS=\(([^)]*)\)", text)
    assert site_match
    for rel in [item.strip() for item in site_match.group(1).split() if item.strip()]:
        path = fake_repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("// stub\n", encoding="utf-8")
    android_match = re.search(r"(?m)^ANDROID_CROSS_TEST=(\S+)", text)
    assert android_match
    android_test = fake_repo / android_match.group(1)
    android_test.parent.mkdir(parents=True, exist_ok=True)
    android_test.write_text("// stub\n", encoding="utf-8")
    for layer in [f"T{i}" for i in range(1, 10)]:
        for rel in _layer_files(layer):
            path = fake_repo / "core" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("def test_stub():\n    pass\n", encoding="utf-8")
    fake_python = tmp_path / "fake-python"
    fake_python.write_text(fake_python_body, encoding="utf-8")
    fake_python.chmod(0o755)
    return fake_repo, fake_python


def test_check_rejects_zero_node_collection_and_accepts_nonempty_collection(tmp_path: Path) -> None:
    empty_base = tmp_path / "empty-case"
    empty_base.mkdir()
    empty_repo, empty_py = _install_fake_check_all_layers(empty_base, "#!/bin/sh\nexit 0\n")
    empty = _run(
        ["bash", str(empty_repo / "scripts/check_annual_followup.sh"), "check"],
        cwd=empty_repo,
        env=_clean_env(empty_base, PY=str(empty_py)),
    )
    combined = empty.stdout + empty.stderr
    assert empty.returncode != 0, combined
    assert "pytest --collect-only 收集为空" in combined
    assert "check 收集失败层：T1 T2 T3 T4 T5 T6 T7 T8 T9" in combined

    good_base = tmp_path / "good-case"
    good_base.mkdir()
    good_repo, good_py = _install_fake_check_all_layers(
        good_base,
        FAKE_COLLECT_SH,
    )
    good = _run(
        ["bash", str(good_repo / "scripts/check_annual_followup.sh"), "check"],
        cwd=good_repo,
        env=_clean_env(good_base, PY=str(good_py)),
    )
    combined = good.stdout + good.stderr
    assert good.returncode == 0, combined
    assert "pytest --collect-only：" in combined
    assert "共 9 层" in combined and "pytest --collect-only 收集 " in combined


def test_check_registers_r3_core_and_web_regressions() -> None:
    for layer, expected_files in R3_LAYER_FILES.items():
        registered = set(_layer_files(layer))
        for rel in expected_files:
            assert rel in registered, (layer, rel, registered)
    text = CHECK_SCRIPT.read_text(encoding="utf-8")
    web_match = re.search(r"(?ms)^WEB_TESTS=\(([^)]*)\)", text)
    assert web_match
    web_names = web_match.group(1).split()
    for name in R3_WEB_TESTS:
        assert name in web_names, (name, web_names)


def test_check_reports_missing_r3_regression_files(tmp_path: Path) -> None:
    base = tmp_path / "missing-r3-case"
    base.mkdir()
    repo, fake_py = _install_fake_check_all_layers(
        base,
        FAKE_COLLECT_SH,
    )
    core_files = list(dict.fromkeys(rel for files in R3_LAYER_FILES.values() for rel in files))
    for rel in core_files:
        (repo / "core" / rel).unlink()
    for name in R3_WEB_TESTS:
        (repo / "web/test" / f"{name}.test.ts").unlink()
    result = _run(
        ["bash", str(repo / "scripts/check_annual_followup.sh"), "check"],
        cwd=repo,
        env=_clean_env(base, PY=str(fake_py)),
    )
    combined = result.stdout + result.stderr
    assert result.returncode != 0, combined
    assert "渲染入口节点校验通过：7/7" in combined
    for rel in core_files:
        assert f"core/{rel}" in combined, (rel, combined)
    for name in R3_WEB_TESTS:
        assert f"缺跨端/查看器测试：web/test/{name}.test.ts" in combined, (name, combined)
    assert "check 收集失败层：T1 T2 T3 T4 T5 T6 T7 T8 T9" in combined


def test_check_validates_rendering_entry_nodes_and_rejects_drift(tmp_path: Path) -> None:
    base = tmp_path / "render-check-case"
    base.mkdir()
    repo, fake_py = _install_fake_check_all_layers(
        base,
        FAKE_COLLECT_SH,
    )
    check_script = repo / "scripts/check_annual_followup.sh"
    render_script = repo / "scripts/run_rc6_rendering.sh"
    env = _clean_env(base, PY=str(fake_py))

    good = _run(["bash", str(check_script), "check"], cwd=repo, env=env)
    good_out = good.stdout + good.stderr
    assert good.returncode == 0, good_out
    assert "渲染入口节点校验通过：7/7 个必需节点，EXPECTED_COUNT 动态推导" in good_out

    source = render_script.read_text(encoding="utf-8")
    hardcoded = source.replace('EXPECTED_COUNT="${#RENDERING_NODES[@]}"', "EXPECTED_COUNT=7", 1)
    assert hardcoded != source
    render_script.write_text(hardcoded, encoding="utf-8")
    render_script.chmod(0o755)
    drift = _run(["bash", str(check_script), "check"], cwd=repo, env=env)
    drift_out = drift.stdout + drift.stderr
    assert drift.returncode != 0, drift_out
    assert "EXPECTED_COUNT 必须由 RENDERING_NODES 数量推导" in drift_out

    removed_line = f'  "{RENDER_NODES[-1]}"\n'
    assert removed_line in source
    missing = source.replace(removed_line, "", 1)
    render_script.write_text(missing, encoding="utf-8")
    render_script.chmod(0o755)
    missing_run = _run(["bash", str(check_script), "check"], cwd=repo, env=env)
    missing_out = missing_run.stdout + missing_run.stderr
    assert missing_run.returncode != 0, missing_out
    assert "渲染入口节点数不符：期望 7，实际 6" in missing_out
    assert f"渲染入口缺少节点：{RENDER_NODES[-1]}" in missing_out


def _install_fake_web_repo(tmp_path: Path) -> tuple[Path, Path]:
    fake_repo = tmp_path / "web-repo"
    runner = fake_repo / "web/test/run_all.sh"
    runner.parent.mkdir(parents=True)
    (fake_repo / "site/test").mkdir(parents=True)
    shutil.copy2(WEB_RUNNER, runner)
    runner.chmod(0o755)
    rolldown = fake_repo / "web/node_modules/.bin/rolldown"
    rolldown.parent.mkdir(parents=True)
    rolldown.write_text(
        "#!/usr/bin/env node\n"
        "const fs = require('node:fs');\n"
        "const a = process.argv.slice(2);\n"
        "const i = a.indexOf('--file');\n"
        "if (i < 0 || !a[0] || !a[i + 1]) process.exit(2);\n"
        "fs.copyFileSync(a[0], a[i + 1]);\n",
        encoding="utf-8",
    )
    rolldown.chmod(0o755)
    return fake_repo, runner


def _clear_tests(fake_repo: Path) -> None:
    for path in (fake_repo / "web/test").glob("*.test.ts"):
        path.unlink()
    for path in (fake_repo / "site/test").glob("*.test.mjs"):
        path.unlink()


def test_web_runner_rejects_empty_all_skip_and_todo_but_allows_partial_skip(tmp_path: Path) -> None:
    fake_repo, runner = _install_fake_web_repo(tmp_path)
    runner_tmp = tmp_path / "runner-tmp"
    runner_tmp.mkdir()
    env = _clean_env(tmp_path, WEB_TEST_TMPDIR=str(runner_tmp))

    def run_web(name: str, content: str, *args: str) -> subprocess.CompletedProcess[str]:
        _clear_tests(fake_repo)
        path = fake_repo / "web/test" / f"{name}.test.ts"
        path.write_text(content, encoding="utf-8")
        return _run(["bash", str(runner), *args], cwd=fake_repo, env=env)

    empty = run_web("empty", "// no test() here\n")
    assert empty.returncode != 0, empty.stdout + empty.stderr
    assert "FAIL [collect] empty" in empty.stdout
    assert "tests=0 pass=0 fail=0 skipped=0" in empty.stdout

    all_skip = run_web(
        "allskip",
        "import test from 'node:test';\ntest.skip('skipped one', () => {});\n",
    )
    assert all_skip.returncode != 0, all_skip.stdout + all_skip.stderr
    assert "FAIL [quality] allskip" in all_skip.stdout
    assert "全部跳过，pass=0" in all_skip.stdout
    assert "tests=1 pass=0 fail=0 skipped=1" in all_skip.stdout
    assert "OK   allskip" not in all_skip.stdout

    all_todo = run_web(
        "alltodo",
        "import test from 'node:test';\ntest.todo('todo one');\n",
    )
    assert all_todo.returncode != 0, all_todo.stdout + all_todo.stderr
    assert "FAIL [quality] alltodo" in all_todo.stdout
    assert "tests=1 pass=0 fail=0 skipped=0 cancelled=0 todo=1" in all_todo.stdout

    partial = run_web(
        "partial",
        "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
        "test('works', () => assert.equal(1, 1));\n"
        "test.skip('skipped one', () => {});\n",
    )
    assert partial.returncode == 0, partial.stdout + partial.stderr
    assert "OK   partial（tests=2 pass=1 fail=0 skipped=1" in partial.stdout
    assert "收集文件 1" in partial.stdout and "tests=2 pass=1 fail=0 skipped=1" in partial.stdout

    # Site worker 走同一个 runner/TAP 质量门禁。
    _clear_tests(fake_repo)
    site_tests = fake_repo / "site/test/worker.test.mjs"
    site_tests.write_text(
        "import test from 'node:test';\ntest.skip('site all skipped', () => {});\n",
        encoding="utf-8",
    )
    site_skip = _run(["bash", str(runner), "--group", "site"], cwd=fake_repo, env=env)
    assert site_skip.returncode != 0, site_skip.stdout + site_skip.stderr
    assert "FAIL [quality] site/worker" in site_skip.stdout
    assert "tests=1 pass=0 fail=0 skipped=1" in site_skip.stdout
    assert "收集文件 1" in site_skip.stdout

    site_tests.write_text(
        "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
        "test('site works', () => assert.equal(1, 1));\n"
        "test.skip('site partial skip', () => {});\n",
        encoding="utf-8",
    )
    site_partial = _run(["bash", str(runner), "--group", "site"], cwd=fake_repo, env=env)
    assert site_partial.returncode == 0, site_partial.stdout + site_partial.stderr
    assert "OK   site/worker（tests=2 pass=1 fail=0 skipped=1" in site_partial.stdout
    assert "收集文件 1" in site_partial.stdout

    # 旧的文件名/路径片段过滤与 --list 仍兼容。
    web_a = fake_repo / "web/test/alpha.test.ts"
    web_b = fake_repo / "web/test/beta.test.ts"
    web_a.write_text("import test from 'node:test';\ntest('a', () => {});\n", encoding="utf-8")
    web_b.write_text("import test from 'node:test';\ntest('b', () => {});\n", encoding="utf-8")
    listed = _run(["bash", str(runner), "--list", "beta"], cwd=fake_repo, env=env)
    assert listed.returncode == 0, listed.stdout + listed.stderr
    assert "web/test/beta.test.ts" in listed.stdout
    assert "web/test/alpha.test.ts" not in listed.stdout


def _install_fake_render_repo(tmp_path: Path, fake_python_body: str) -> tuple[Path, Path]:
    fake_repo = tmp_path / "render-repo"
    script = fake_repo / "scripts/run_rc6_rendering.sh"
    script.parent.mkdir(parents=True)
    shutil.copy2(RENDER_SCRIPT, script)
    script.chmod(0o755)
    for rel in (
        "core/tests/annual_report/test_billing_contract.py",
        "core/tests/annual_report/test_localization_contract.py",
        "core/tests/annual_report/test_rc6_review_language.py",
    ):
        path = fake_repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def test_stub():\n    pass\n", encoding="utf-8")
    fake_python = tmp_path / "fake-render-python"
    fake_python.write_text(fake_python_body, encoding="utf-8")
    fake_python.chmod(0o755)
    return fake_repo, fake_python


FAKE_RENDER_PY = '''#!/usr/bin/env python3
import json
import os
import sys
import xml.etree.ElementTree as ET

args = sys.argv[1:]
log = os.environ.get("RC6_FAKE_ARGS_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(args) + "\\n")
if args[:1] == ["-c"]:
    if os.environ.get("RC6_FAKE_NO_BROWSER") == "1":
        print("fake playwright missing", file=sys.stderr)
        raise SystemExit(3)
    print("BROWSER_DEFAULT_OK=fake")
    if os.environ.get("RC6_CHROMIUM"):
        print("BROWSER_EXPLICIT_OK=fake")
    raise SystemExit(0)
if args[:2] == ["-m", "pytest"]:
    junit = next((a.split("=", 1)[1] for a in args if a.startswith("--junitxml=")), "")
    nodes = [a for a in args if "::" in a]
    mode = os.environ.get("RC6_FAKE_RENDER_MODE", "pass")
    if mode == "collection_error":
        print("fake collection error: missing test", file=sys.stderr)
        raise SystemExit(2)
    selected = list(nodes)
    if mode == "missing":
        selected = selected[:-1]
    if mode == "duplicate" and selected:
        selected.append(selected[0])
    suite = ET.Element("testsuite", {
        "tests": str(len(selected)),
        "failures": "1" if mode == "fail" else "0",
        "errors": "0",
        "skipped": str(len(selected)) if mode == "skip" else "0",
    })
    for index, node in enumerate(selected):
        mod, name = node.split("::", 1)
        case = ET.SubElement(suite, "testcase", {
            "classname": mod[:-3].replace("/", "."),
            "name": name,
        })
        if mode == "skip":
            ET.SubElement(case, "skipped", {"message": "chromium unavailable"})
        elif mode == "fail" and index == 0:
            ET.SubElement(case, "failure", {"message": "fake render failure"})
    ET.ElementTree(suite).write(junit, encoding="utf-8", xml_declaration=True)
    raise SystemExit(1 if mode == "fail" else 0)
raise SystemExit(0)
'''


def test_rendering_entry_lists_exact_seven_nodes_without_runtime(tmp_path: Path) -> None:
    assert len(RENDER_NODES) == 7
    result = _run(
        ["bash", str(RENDER_SCRIPT), "--list"],
        cwd=REPO,
        env=_clean_env(
            tmp_path,
            PY=str(tmp_path / "missing-python"),
            RC6_HOST_BROWSERS_CACHE=str(tmp_path / "no-browser-cache"),
            RC6_PLAYWRIGHT_SRC=str(tmp_path / "no-playwright-pkg"),
        ),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == RENDER_NODES
    script_text = RENDER_SCRIPT.read_text(encoding="utf-8")
    assert 'EXPECTED_COUNT="${#RENDERING_NODES[@]}"' in script_text
    assert "五项" not in script_text


def test_rendering_entry_runs_exact_seven_nodes_and_rejects_incomplete_results(tmp_path: Path) -> None:
    fake_repo, fake_python = _install_fake_render_repo(tmp_path, FAKE_RENDER_PY)
    script = fake_repo / "scripts/run_rc6_rendering.sh"
    args_log = tmp_path / "render-args.log"
    render_log = tmp_path / "render.log"
    base_env = _clean_env(
        tmp_path,
        PY=str(fake_python),
        RC6_RENDER_LOG=str(render_log),
        RC6_FAKE_ARGS_LOG=str(args_log),
        RC6_HOST_BROWSERS_CACHE=str(tmp_path / "no-browser-cache"),
        RC6_PLAYWRIGHT_SRC=str(tmp_path / "no-playwright-pkg"),
    )

    passed = _run(["bash", str(script)], cwd=fake_repo, env={**base_env, "RC6_FAKE_RENDER_MODE": "pass"})
    combined = passed.stdout + passed.stderr
    assert passed.returncode == 0, combined
    assert "期望节点数=7" in combined
    assert "✓ RC6 Chromium 真实渲染验收通过" in combined
    assert "渲染结果：tests=7 passed=7 failed=0 errors=0 skipped=0" in combined
    lines = combined.splitlines()
    for node in RENDER_NODES:
        assert node in combined
        assert any("PASSED" in line and node in line and "SHA=" in line for line in lines), node
    calls = [json.loads(line) for line in args_log.read_text(encoding="utf-8").splitlines()]
    pytest_calls = [call for call in calls if call[:2] == ["-m", "pytest"]]
    assert len(pytest_calls) == 1, calls
    assert "-v" in pytest_calls[0]
    assert [arg for arg in pytest_calls[0] if "::" in arg] == RENDER_NODES

    args_log.write_text("", encoding="utf-8")
    skipped = _run(["bash", str(script)], cwd=fake_repo, env={**base_env, "RC6_FAKE_RENDER_MODE": "skip"})
    skipped_out = skipped.stdout + skipped.stderr
    assert skipped.returncode == 2, skipped_out
    assert "FAIL [render-env]" in skipped_out
    assert "真实 Chromium 渲染用例被跳过" in skipped_out
    assert "skipped=7" in skipped_out
    assert "✓ RC6 Chromium 真实渲染验收通过" not in skipped_out

    failed = _run(["bash", str(script)], cwd=fake_repo, env={**base_env, "RC6_FAKE_RENDER_MODE": "fail"})
    failed_out = failed.stdout + failed.stderr
    assert failed.returncode != 0, failed_out
    assert "渲染结果：tests=7 passed=6 failed=1" in failed_out
    assert "✓ RC6 Chromium 真实渲染验收通过" not in failed_out

    missing = _run(["bash", str(script)], cwd=fake_repo, env={**base_env, "RC6_FAKE_RENDER_MODE": "missing"})
    missing_out = missing.stdout + missing.stderr
    assert missing.returncode != 0, missing_out
    assert "渲染结果：tests=6 passed=6 failed=0 errors=0 skipped=0" in missing_out
    assert "节点数不符：期望 7，实际 6" in missing_out
    assert f"缺少节点：{RENDER_NODES[-1]}" in missing_out
    assert "✓ RC6 Chromium 真实渲染验收通过" not in missing_out

    collection_error = _run(
        ["bash", str(script)], cwd=fake_repo, env={**base_env, "RC6_FAKE_RENDER_MODE": "collection_error"},
    )
    collection_out = collection_error.stdout + collection_error.stderr
    assert collection_error.returncode != 0, collection_out
    assert "pytest 未生成 JUnit 结果" in collection_out
    assert "✓ RC6 Chromium 真实渲染验收通过" not in collection_out


def test_rendering_entry_rejects_expected_count_drift(tmp_path: Path) -> None:
    fake_repo, fake_python = _install_fake_render_repo(tmp_path, FAKE_RENDER_PY)
    script = fake_repo / "scripts/run_rc6_rendering.sh"
    source = RENDER_SCRIPT.read_text(encoding="utf-8")
    drifted = source.replace('EXPECTED_COUNT="${#RENDERING_NODES[@]}"', "EXPECTED_COUNT=5", 1)
    assert drifted != source
    script.write_text(drifted, encoding="utf-8")
    script.chmod(0o755)
    args_log = tmp_path / "render-drift-args.log"
    result = _run(
        ["bash", str(script)],
        cwd=fake_repo,
        env=_clean_env(
            tmp_path,
            PY=str(fake_python),
            RC6_RENDER_LOG=str(tmp_path / "render-drift.log"),
            RC6_FAKE_ARGS_LOG=str(args_log),
            RC6_HOST_BROWSERS_CACHE=str(tmp_path / "no-browser-cache"),
            RC6_PLAYWRIGHT_SRC=str(tmp_path / "no-playwright-pkg"),
        ),
    )
    combined = result.stdout + result.stderr
    assert result.returncode != 0, combined
    assert "EXPECTED_COUNT=5" in combined
    assert "不一致" in combined
    assert "✓ RC6 Chromium 真实渲染验收通过" not in combined
    assert not args_log.exists()


def test_rendering_entry_reports_missing_browser_as_environment_failure(tmp_path: Path) -> None:
    fake_repo, fake_python = _install_fake_render_repo(tmp_path, FAKE_RENDER_PY)
    script = fake_repo / "scripts/run_rc6_rendering.sh"
    args_log = tmp_path / "render-env-args.log"
    env = _clean_env(
        tmp_path,
        PY=str(fake_python),
        RC6_RENDER_LOG=str(tmp_path / "render-env.log"),
        RC6_FAKE_ARGS_LOG=str(args_log),
        RC6_FAKE_NO_BROWSER="1",
        RC6_HOST_BROWSERS_CACHE=str(tmp_path / "missing-cache"),
        RC6_PLAYWRIGHT_SRC=str(tmp_path / "missing-playwright-package"),
    )
    result = _run(["bash", str(script)], cwd=fake_repo, env=env)
    combined = result.stdout + result.stderr
    assert result.returncode == 2, combined
    assert "FAIL [render-env]" in combined
    assert "找不到回退包" in combined
    assert "skipped" not in combined.lower() or "skip 算作通过" in combined
    calls = [json.loads(line) for line in args_log.read_text(encoding="utf-8").splitlines()]
    assert not any(call[:2] == ["-m", "pytest"] for call in calls)


def test_all_rc6_formal_regressions_are_registered_in_common_gates(tmp_path: Path) -> None:
    """R6-09：仓库里的 RC6 正式回归必须自动可发现且进入日常 local/Web 入口，新增文件漏登记即失败。"""
    layers: set[str] = set()
    for layer in ("T1", "T2", "T3", "T4", "T5", "T6", "T7", "T8", "T9"):
        layers.update(_layer_files(layer))
    core_formal = {
        str(path.relative_to(REPO / "core"))
        for path in (REPO / "core/tests").rglob("test_rc6_review_*.py")
    }
    core_formal.add("tests/test_rc6_annual_pipeline.py")
    assert not sorted(core_formal - layers), "RC6 正式测试未接入 T1–T9"
    check_text = CHECK_SCRIPT.read_text(encoding="utf-8")
    web_match = re.search(r"(?ms)^WEB_TESTS=\(([^)]*)\)", check_text)
    assert web_match
    web_local = set(web_match.group(1).split())
    web_formal = sorted(path.name[:-len(".test.ts")] for path in (REPO / "web/test").glob("rc6Review*.test.ts"))
    assert web_formal, "未发现 RC6 Web 正式回归"
    assert not sorted(set(web_formal) - web_local), "RC6 Web 正式回归未进入 local WEB_TESTS"
    listed = _run(["bash", str(WEB_RUNNER), "--group", "rc6", "--list"], cwd=REPO, env=_clean_env(tmp_path), timeout=30)
    assert listed.returncode == 0, listed.stdout + listed.stderr
    for base in web_formal:
        assert base in listed.stdout, f"Web rc6 业务组未自动发现 {base}"
