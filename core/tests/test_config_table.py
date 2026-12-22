"""配置表（core/src/pam/data/config_table.json → docs/config-table.md）：地址与口令变量的唯一清单。
覆盖：清单自洽、docs/config-table.md 是最新生成的、全仓的 PAM_* / HA_* / FAMILIAR_* 名字要么在表里要么在附录里（没登记的地址变量不允许出现）、
表里「谁读」的每一项在对应端的源码里真有读取、为「资源上限」预留的空分组、构建配置文件的校验、Node / Python 两份默认 familiar.env 生成结果逐字相同、命令行入口。
不连网。uv run pytest tests/test_config_table.py"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pam.conf import config_table

ROOT = Path(__file__).resolve().parents[2]
SKIP_DIRS = {".git", "node_modules", "dist", "build", ".venv", "__pycache__", ".gradle", ".xj-cursor", ".pytest_cache", "release", "out", "DerivedData", "dist-en", "tmp", "docs"}
SUFFIX = {".py", ".sh", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".json", ".jsonc", ".kt", ".kts", ".swift", ".xml", ".toml", ".html", ".plist", ".yml", ".yaml", ".cfg", ".txt", ".gradle", ".properties", ".example", ".nsh"}
NAME = re.compile(r"\b(?:PAM|HA|FAMILIAR)_[A-Z][A-Z0-9_]*[A-Z0-9]\b")
# 生成物：账目按定义就列着全仓扫到的变量名（含测试夹具里的假名字），它不是配置来源
SKIP_FILES = {"ops/ci/rename_ledger.json"}

# 打包生成器有两份：ops/lib（私有，额外认 ops/secrets 与主工作区）与 scripts/lib（导出仓保留的那份，
# web / windows 的构建脚本读的就是它）。私有那份在就用它；ops/ 不在时退到 scripts/lib —— 同一份输入
# 两份给出同一份默认 familiar.env，断言口径不变，导出仓里「两端默认配置不许漂」这条照样真跑。
BUILD_ENV_LIB = (ROOT / "ops" / "lib") if (ROOT / "ops" / "lib" / "build_env.mjs").is_file() else (ROOT / "scripts" / "lib")


def test_table_is_self_consistent():
    assert config_table.problems() == []


def test_markdown_is_fresh():
    assert (ROOT / "docs/config-table.md").read_text(encoding="utf-8") == config_table.render_md(), "docs/config-table.md 不是最新：cd core/src && python3 -m pam.conf.config_table md --write"


def test_resources_group_holds_the_user_tunable_limits():
    """步 5：「资源上限」分组装用户会改的上限 / 时长 / 磁盘线（运行环境管理 §6）；不再是预留的空分组。"""
    groups = {g["id"]: g for g in config_table.load()["groups"]}
    names = {x["name"] for x in groups["resources"]["vars"]}
    assert {"PAM_BG_COMMANDS_MAX", "PAM_BROWSER_WINDOWS_MAX", "PAM_EXEC_MEMORY_MAX", "PAM_BROWSER_MEMORY_MAX", "PAM_DISK_LOW", "PAM_BROWSER_LEASE_S"} <= names


def _tracked() -> list[Path]:
    """只扫**已跟踪**文件：未跟踪的 WIP（eval/、e2e/journey 等）不是仓库内容，不该让这条守卫红。"""
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, check=True).stdout
        return [ROOT / x for x in out.decode().split("\0") if x]
    except (OSError, subprocess.CalledProcessError):
        return [p for p in ROOT.rglob("*") if p.is_file()]


def _scan() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for p in _tracked():
        if not p.is_file() or p.suffix not in SUFFIX:
            continue
        rel = p.relative_to(ROOT)
        if rel.as_posix() in SKIP_FILES or SKIP_DIRS & set(rel.parts[:-1]):
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for n in NAME.findall(text):
            found.setdefault(n, set()).add(rel.as_posix())
    return found


def test_every_env_like_name_in_the_repo_is_in_the_table_or_the_appendix():
    t = config_table.load()
    known = set(config_table.names()) | {n for g in t["internal"] for n in g.get("names", [])}
    prefixes = tuple(p for g in t["internal"] for p in g.get("prefixes", []))
    unknown = {n: sorted(f)[:3] for n, f in _scan().items() if n not in known and not n.startswith(prefixes)}
    assert not unknown, "这些变量名没有登记（进表，或在 config_table.json 的 internal 附录里归类并写明为什么不进表）：\n  " + "\n  ".join(f"{n}  {f}" for n, f in sorted(unknown.items()))


def test_appendix_names_do_not_overlap_the_table_and_are_real():
    t = config_table.load()
    appendix = [n for g in t["internal"] for n in g.get("names", [])]
    assert len(appendix) == len(set(appendix)), "附录里有重复的名字"
    assert not set(appendix) & set(config_table.names())


READERS = {
    "core": ["core/src/pam"], "install": ["core/scripts/install_core.sh"], "cli": ["cli/lib", "cli/bin"], "mac": ["macos/Sources", "macos/scripts"],
    "windows": ["windows/src", "windows/scripts"], "web": ["web/src", "web/vite.config.ts"], "android": ["android/app/build.gradle.kts", "android/app/src/main"],
    "site": ["site/render_site.py", "site/agent-prompt/gen.py"], "ops": ["ops"],
}


def _mentions(paths: list[str], name: str) -> bool:
    for rel in paths:
        base = ROOT / rel
        files = [base] if base.is_file() else [f for f in base.rglob("*") if f.is_file() and f.suffix in SUFFIX]
        for f in files:
            parts = set(f.relative_to(ROOT).parts)
            if "node_modules" in parts or "tests" in parts or f.name == "config_table.json":
                continue
            try:
                if name in f.read_text(encoding="utf-8"):
                    return True
            except (UnicodeDecodeError, OSError):
                continue
    return False


def test_each_declared_reader_really_reads_the_variable():
    """表里写的「谁读」不能是空头支票：对应端的源码里要真有这个变量名"""
    # 开源仓导出时不带 site/ 与 ops/：那两端的源码不在这份树里，「读不到」不是空头支票而是压根没有这一端。
    # 只对源码真在的端判（私有树里所有端都在 → 判据与以前一字不差）。
    live = {r for r, paths in READERS.items() if any((ROOT / p).exists() for p in paths)}
    bad = [f"{v['name']} ← {r}" for v in config_table.all_vars() for r in v["readers"]
           if r in live and not _mentions(READERS[r], v["name"])]
    assert not bad, "表里声明了读取方，但那一端的源码里找不到：\n  " + "\n  ".join(bad)


def test_validate_value_rules():
    ok = config_table.validate_value
    assert ok("PAM_RELAY_URL", "https://relay.example.com") is None
    assert ok("PAM_RELAY_URL", "http://127.0.0.1:8787") is None
    for bad in ("http://relay.example.com", "relay.example.com", "https://u:p@x.example", "https://x.example/path", "https://x.example?a=1", "ftp://x"):
        assert ok("PAM_RELAY_URL", bad), bad
    assert ok("PAM_DIST_URL", "https://a.example/v1/app https://b.example/v1/app") is None
    assert ok("PAM_RELAY_JOIN_TOKEN", "my-key_1.2") is None and ok("PAM_RELAY_JOIN_TOKEN", "a b")
    assert ok("PAM_MIRROR", "cn") is None and ok("PAM_MIRROR", "nope")


def test_render_env_comments_defaults_and_uncomments_what_is_written():
    from pam.conf import familiar_env

    text = config_table.render_env({"PAM_RELAY_URL": "https://mine.example"})
    vals = familiar_env.parse(text)
    assert vals == {"PAM_RELAY_URL": "https://mine.example"}
    assert f"# PAM_SITE_URL={config_table.default('PAM_SITE_URL')}" in text
    assert "PAM_BOOTSTRAP" not in text, "构建选项（option）不进 familiar.env"
    assert f"# PAM_RELAY_JOIN_TOKEN={config_table.default('PAM_RELAY_JOIN_TOKEN')}" in text, "兼容口令作为注释着的默认值出现，不是生效行"


def _cli(*args: str, env: dict | None = None, cwd: Path = ROOT / "core/src") -> subprocess.CompletedProcess:
    e = {k: v for k, v in os.environ.items() if k not in ("FAMILIAR_ENV_FILE",)}
    e.update(env or {})
    return subprocess.run([sys.executable, "-m", "pam.conf.config_table", *args], cwd=cwd, env={**e, "PYTHONPATH": str(ROOT / "core/src")}, capture_output=True, text=True, timeout=60)


def test_cli_check_get_env(tmp_path):
    assert _cli("check").returncode == 0
    f = tmp_path / "b.env"
    f.write_text("PAM_SITE_URL=https://site.example\nPAM_RELAY_JOIN_TOKEN=tok-1\n", encoding="utf-8")
    r = _cli("get", "PAM_DIST_URL", "--from", str(f))
    assert r.returncode == 0 and r.stdout.startswith("https://site.example/v1/app"), r.stderr
    assert _cli("get", "PAM_RELAY_JOIN_TOKEN", "--from", str(f)).stdout == "tok-1"
    assert _cli("get", "PAM_RELAY_JOIN_TOKEN").stdout == config_table.default("PAM_RELAY_JOIN_TOKEN")
    out = _cli("env", "--from", str(f)).stdout
    assert "PAM_RELAY_JOIN_TOKEN=tok-1" in out and "\nPAM_SITE_URL=https://site.example\n" in out
    bad = tmp_path / "bad.env"
    for line in ("PAM_RELAY_URL=http://x.example", "NOT_IN_TABLE=1", "PAM_RELAY_JOIN_TOKEN=a b"):
        bad.write_text(line + "\n", encoding="utf-8")
        assert _cli("env", "--from", str(bad)).returncode == 2, line


def test_build_get_reads_the_build_file_and_rejects_bad_values(tmp_path, monkeypatch):
    f = tmp_path / "b.env"
    monkeypatch.setenv("FAMILIAR_ENV_FILE", str(f))
    f.write_text("PAM_SITE_URL=https://site.example\n", encoding="utf-8")
    assert config_table.build_get("PAM_SITE_URL") == "https://site.example"
    assert config_table.build_get("PAM_PUBLIC_BASE") == "https://site.example/v1/app"
    monkeypatch.setenv("PAM_SITE_URL", "https://ignored.example")  # 环境变量不是来源
    assert config_table.build_get("PAM_SITE_URL") == "https://site.example"
    f.write_text("PAM_SITE_URL=http://bad.example\n", encoding="utf-8")
    with pytest.raises(ValueError):
        config_table.build_get("PAM_SITE_URL")
    with pytest.raises(ValueError):
        config_table.build_get("NOT_IN_TABLE")


@pytest.mark.skipif(shutil.which("node") is None, reason="没有 node")
def test_node_and_python_default_env_are_byte_identical(tmp_path):
    """打包用的两份生成器（ops/lib/build_env.mjs 给 Windows / 网页，config_table.py 给 Mac / 安装包）输出必须逐字相同，不然两个端的默认配置会漂"""
    f = tmp_path / "b.env"
    f.write_text("PAM_SITE_URL=https://site.example\nPAM_RELAY_URL=https://relay.example.com\nPAM_RELAY_JOIN_TOKEN=tok-1\n", encoding="utf-8")
    js = f"import('./{BUILD_ENV_LIB.relative_to(ROOT).as_posix()}/build_env.mjs').then(m => process.stdout.write(m.buildEnv().defaultEnvText()))"
    for env_file in (f, tmp_path / "none.env"):
        node = subprocess.run(["node", "-e", js], cwd=ROOT, env={**os.environ, "FAMILIAR_ENV_FILE": str(env_file), "HOME": str(tmp_path)}, capture_output=True, text=True, timeout=60)
        py = _cli("env", *(["--from", str(env_file)] if env_file.exists() else []))
        assert node.returncode == 0 and node.stdout == py.stdout, node.stderr


def test_shell_build_env_uses_the_same_rules(tmp_path):
    f = tmp_path / "b.env"
    f.write_text("PAM_SITE_URL=https://site.example\n", encoding="utf-8")
    run = lambda name, env_file: subprocess.run(  # noqa: E731
        ["bash", "-c", f'source "{BUILD_ENV_LIB}/build_env.sh"; familiar_build_get {name}'], env={**os.environ, "FAMILIAR_ENV_FILE": str(env_file), "HOME": str(tmp_path)}, capture_output=True, text=True)
    assert run("PAM_PUBLIC_BASE", f).stdout == "https://site.example/v1/app"
    assert run("PAM_PUBLIC_BASE", tmp_path / "none.env").stdout == config_table.default("PAM_PUBLIC_BASE").replace("${PAM_SITE_URL}", config_table.default("PAM_SITE_URL"))
    f.write_text("PAM_SITE_URL=http://bad.example\n", encoding="utf-8")
    assert run("PAM_SITE_URL", f).returncode != 0


def test_table_json_is_valid_and_secret_defaults_are_registered_public():
    t = json.loads((ROOT / "core/src/pam/data/config_table.json").read_text(encoding="utf-8"))
    secrets = [v for g in t["groups"] for v in g["vars"] if v.get("secret")]
    assert [v["name"] for v in secrets] == ["PAM_RELAY_JOIN_TOKEN"]
    assert all(not v.get("default") or v.get("public_default") for v in secrets), "口令默认值只允许登记为 public_default（公开的历史口令）"


def test_referenced_address_has_no_double_slash(tmp_path, monkeypatch):
    """站点写了末尾带 / ：引用它的默认值（下载前缀等）不拼出 //"""
    f = tmp_path / "b.env"
    f.write_text("PAM_SITE_URL=https://site.example/\n", encoding="utf-8")
    monkeypatch.setenv("FAMILIAR_ENV_FILE", str(f))
    assert config_table.build_get("PAM_PUBLIC_BASE") == config_table.default("PAM_PUBLIC_BASE", {"PAM_SITE_URL": "https://site.example/"}) == "https://site.example/v1/app"
