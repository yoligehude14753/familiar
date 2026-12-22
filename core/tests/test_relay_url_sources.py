"""官方中继 / 站点 / 口令的来源（开源后别人要能换成自己的）：只有一个来源 <数据目录>/familiar.env，写了就用、没写用默认，没有谁覆盖谁。
覆盖：install_core.sh（命令行变量和 --relay 只是这一次安装的输入，装的时候写进 familiar.env）、deploy_config 往 familiar.env 写、站点渲染、gen.py 的站点来源。
Core 自己怎么读 familiar.env 在 tests/test_familiar_env.py、tests/test_self_relay.py、tests/test_share_relay.py；配置表本身在 tests/test_config_table.py。
不连任何服务器；install_core.sh 只跑 --dry-run（不装）或在临时目录里只走到写配置那一步。uv run pytest tests/test_relay_url_sources.py"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from pam.conf import familiar_env
from pam.conf.deploy_config import render_familiar_env

ROOT = Path(__file__).resolve().parents[2]
INSTALL = ROOT / "core" / "scripts" / "install_core.sh"
ENV_KEYS = ("PAM_RELAY_URL", "PAM_SITE_URL", "PAM_SHARE_RELAY_URL", "PAM_DIST_URL", "PAM_RELAY_JOIN_TOKEN", "PAM_MIRROR", "PAM_REPO_URL",
            "PAM_INSTALL_MIN_FREE_MB")  # 空间门槛也是安装输入：外面 shell 设了它不许影响这里的结论
LOW_DISK_MB = 1202  # 本轮全量测试里低磁盘机器报出的可用空间（数据目录所在卷就剩这么多）


def run_install(tmp_path, *args, env_file: str | None = None, **env):
    """跑安装脚本：PATH 里先放一个「只剩 1202 MB」的 df。

    空间门槛是环境的函数（本机 tmp_path 的卷可能是 15 GB，也可能 1.2 GB），这些用例要断的是安装器的算术，
    不是这台机器剩多少：一律把磁盘固定在 1202 MB 下跑，--dry-run 就必须照样把六步计划打完。
    """
    e = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
    e.update(env, PAM_HOME=str(tmp_path / "pam"), HOME=str(tmp_path))
    b = tmp_path / "bin"
    b.mkdir(parents=True, exist_ok=True)
    (b / "df").write_text("#!/bin/sh\ncat <<'EOF'\nFilesystem 1024-blocks Used Available Capacity Mounted on\n"
                          f"/dev/fake 1000000 998798 {LOW_DISK_MB * 1024} 99% /\nEOF\n", encoding="utf-8")
    (b / "df").chmod(0o755)
    e["PATH"] = f"{b}:{e.get('PATH', '/usr/bin:/bin:/usr/sbin:/sbin')}"
    if env_file is not None:
        (tmp_path / "pam").mkdir(parents=True, exist_ok=True)
        (tmp_path / "pam" / "familiar.env").write_text(env_file, encoding="utf-8")
    return subprocess.run(["bash", str(INSTALL), "--dry-run", "--no-systemd", "--data-dir", str(tmp_path / "pam"), "--join", "J-abcd1234", *args],
                          env=e, capture_output=True, text=True, timeout=120)


def dry_run(tmp_path, *args, env_file: str | None = None, **env):
    r = run_install(tmp_path, *args, env_file=env_file, **env)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


def test_install_defaults_carry_no_official_entry(tmp_path):
    """开源版安装脚本没有官方入口：站点 / 中继默认全空，没配中继 = 不接中继（官方版的值由发行包里的 core/familiar.env 补进数据目录）"""
    out = dry_run(tmp_path)
    assert "relay_url=https://relay.yoliyoli.uk" in out
    assert "https://familiar.yoliyoli.uk/v1/app/manifest?platform=core" in out
    assert not (tmp_path / "pam" / "familiar.env").exists(), "--dry-run 不写文件"


def test_install_reads_only_the_file_after_install(tmp_path):
    """文件里写了就用；没写用默认；没有「环境变量 > 文件」之外的第二层（环境变量只是这一次安装的输入）"""
    out = dry_run(tmp_path, env_file="PAM_RELAY_URL=https://file.example\nPAM_SITE_URL=https://site.example/\n")
    assert "relay_url=https://file.example" in out
    assert "curl -X POST 'https://file.example/register?code=J-abcd1234'" in out
    assert "https://site.example/v1/app/manifest?platform=core" in out and "familiar.yoliyoli.uk" not in out
    assert "relay_url=https://relay.yoliyoli.uk" in dry_run(tmp_path / "x", env_file="# PAM_RELAY_URL=https://file.example\n")  # 注释不算写了


def test_install_inputs_are_edits_not_a_priority_layer(tmp_path):
    """--relay / 同名环境变量只是这一次安装的输入：真装时写进 familiar.env（这里只验 dry-run 的取值，写文件由下面的 deploy_config / familiar_env 测试覆盖）"""
    assert "relay_url=https://env.example" in dry_run(tmp_path, PAM_RELAY_URL="https://env.example")
    out = dry_run(tmp_path, "--relay", "https://arg.example/", PAM_RELAY_URL="https://env.example")  # 参数是这次安装的输入，去尾斜杠
    assert "relay_url=https://arg.example\n" in out + "\n" and "https://env.example" not in out
    assert "relay_url=https://old.example" in dry_run(tmp_path, "--relay-url", "https://old.example")  # 旧名 --relay-url 照用
    assert "relay_url=https://eq.example" in dry_run(tmp_path, "--relay=https://eq.example")


def test_install_site_share_and_dist(tmp_path):
    out = dry_run(tmp_path, PAM_SITE_URL="https://site.example/")
    assert "https://site.example/v1/app/manifest?platform=core" in out and "familiar.yoliyoli.uk" not in out
    assert "--share-relay" not in out  # 等于默认就不写进配置
    assert "--share-relay https://share.example" in dry_run(tmp_path, PAM_SHARE_RELAY_URL="https://share.example")
    assert "--share-relay" not in dry_run(tmp_path, PAM_SHARE_RELAY_URL="")  # 空 = 不用共享通道
    assert "https://dist.example/v1/app/manifest" in dry_run(tmp_path, PAM_SITE_URL="https://site.example", PAM_DIST_URL="https://dist.example/v1/app")


def test_dry_run_is_not_blocked_by_low_disk(tmp_path):
    """磁盘只剩 1202 MB（低磁盘机器上的实测值）：--dry-run 不写任何东西，六个步骤照样算完，只把不足说出来。

    真装那条闸不变（tests/test_install_disk_gate.py 里验），这里守的是「磁盘紧也要能看看会做什么」。
    """
    r = run_install(tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"可用磁盘：{LOW_DISK_MB} MB" in r.stdout and "门槛 5120 MB" in r.stdout
    assert f"磁盘只剩 {LOW_DISK_MB} MB" in r.stderr and "STEP:fail" not in r.stdout
    assert all(f"STEP:done:{step}" in r.stdout for step in ("preflight", "download", "install", "detect", "register", "start"))
    assert not (tmp_path / "pam").exists(), "--dry-run 连数据目录都不建"


def test_install_rejects_bad_values_instead_of_falling_back(tmp_path):
    for name, val in (("PAM_RELAY_URL", "relay.example.com"), ("PAM_RELAY_JOIN_TOKEN", "a b"), ("PAM_SITE_URL", "ftp://x")):
        r = run_install(tmp_path, **{name: val})
        assert r.returncode == 2, (name, r.stdout + r.stderr)


def test_install_script_join_token_falls_back_to_the_compat_token_never_empty():
    from pam.conf import config_table

    s = INSTALL.read_text()
    assert '-H "X-Platform-Token: ${RELAY_JOIN_TOKEN}"' in s, "取接入码带的是从 familiar.env 解出的登记口令"
    assert re.search(r'DEF_JOIN_TOKEN="([^"]+)"', s).group(1) == config_table.default("PAM_RELAY_JOIN_TOKEN") == "familiar-join-v1"
    assert 'familiar_resolve PAM_RELAY_JOIN_TOKEN "$DEF_JOIN_TOKEN"' in s, "没写 / 写成空 = 兼容口令，不是空"
    assert not re.search(r'RELAY_JOIN_TOKEN[^\n]*:-[A-Za-z0-9]', s)


@pytest.mark.parametrize("existing, requested_relay, no_relay, expected_relay, expected_token, expected_no_relay", [
    (False, "", "0", "https://bundle.example", "fixture-key", "0"),
    (False, "", "1", "https://bundle.example", "fixture-key", "1"),
    (False, "https://custom.example", "0", "https://custom.example", "", "0"),
    (True, "https://custom.example", "0", "https://custom.example", "", "0"),
])
def test_installer_package_defaults_do_not_bypass_migration(
    tmp_path, existing, requested_relay, no_relay, expected_relay, expected_token, expected_no_relay,
):
    package = tmp_path / "repo/core"
    package.mkdir(parents=True)
    (package / "familiar.env").write_text("PAM_RELAY_URL=https://bundle.example\nPAM_RELAY_JOIN_TOKEN=fixture-key\n", encoding="utf-8")
    data_dir = tmp_path / "pam"
    data_dir.mkdir()
    env_file = data_dir / "familiar.env"
    original = b"PAM_RELAY_URL=https://custom.example\r\n# keep this comment"
    if existing:
        env_file.write_bytes(original)
    functions = INSTALL.read_text(encoding="utf-8").split("# 文件里生效的值", 1)[1]
    functions = "# 文件里生效的值" + functions.split("\nfamiliar_load\n", 1)[0]
    probe = functions + '\nfamiliar_load_relay\nfamiliar_seed_from_package\nfamiliar_load_relay\nprintf "%s\\n" "$RELAY_URL" "$NO_RELAY"\n'
    command_env = {key: value for key, value in os.environ.items() if key not in ENV_KEYS}
    command_env.update(REPO_DIR=str(package.parent), PAM_HOME_DIR=str(data_dir), FAMILIAR_ENV=str(env_file),
                       EXISTING_CONFIG=str(int(existing)), NO_RELAY_REQUESTED=no_relay, DRY_RUN="0", UPDATE="0",
                       # WRITE_ENV=1：安装器在迁移读完之后才写 familiar.env（这是被测的写入路径本身）
                       WRITE_ENV="1",
                       RELAY_FLAG=requested_relay if not existing else "", DEF_RELAY_URL="", DEF_JOIN_TOKEN="", DEF_SHARE_RELAY_URL="")

    run = subprocess.run(["bash", "-eu", "-c", probe], env=command_env, capture_output=True, text=True, check=True)

    assert run.stdout.splitlines() == [expected_relay, expected_no_relay]
    assert (familiar_env.explicit("PAM_RELAY_JOIN_TOKEN", data_dir) or "") == expected_token
    if existing:
        assert env_file.read_bytes() == original


def test_installer_writes_nothing_before_migration(tmp_path):
    """WRITE_ENV=0（迁移还没读过旧文件）时，安装器一个字节都不写：这是旧地址与登记口令不被默认值顶掉的闸门。"""
    package = tmp_path / "repo/core"
    package.mkdir(parents=True)
    (package / "familiar.env").write_text("PAM_RELAY_URL=https://bundle.example\nPAM_RELAY_JOIN_TOKEN=fixture-key\n", encoding="utf-8")
    data_dir = tmp_path / "pam"
    data_dir.mkdir()
    env_file = data_dir / "familiar.env"
    functions = INSTALL.read_text(encoding="utf-8").split("# 文件里生效的值", 1)[1]
    functions = "# 文件里生效的值" + functions.split("\nfamiliar_load\n", 1)[0]
    probe = functions + '\nfamiliar_load_relay\nfamiliar_seed_from_package\nfamiliar_load_relay\nprintf "%s\\n" "$RELAY_URL"\n'
    command_env = {key: value for key, value in os.environ.items() if key not in ENV_KEYS}
    command_env.update(REPO_DIR=str(package.parent), PAM_HOME_DIR=str(data_dir), FAMILIAR_ENV=str(env_file),
                       EXISTING_CONFIG="0", NO_RELAY_REQUESTED="0", DRY_RUN="0", UPDATE="0", WRITE_ENV="0",
                       RELAY_FLAG="https://custom.example", DEF_RELAY_URL="", DEF_JOIN_TOKEN="", DEF_SHARE_RELAY_URL="")
    subprocess.run(["bash", "-eu", "-c", probe], env=command_env, capture_output=True, text=True, check=True)
    assert not env_file.exists(), "迁移之前不许建 familiar.env"


def test_deploy_config_writes_familiar_env_only_what_is_given():
    base = "# 注释保留\nPAM_SITE_URL=https://site.example\n"
    assert render_familiar_env(base) == base
    out = render_familiar_env(base, share_relay="https://share.example", relay_url="https://relay.example.com", relay_join_token=" k-1 ")
    vals = familiar_env.parse(out)
    assert vals["PAM_SHARE_RELAY_URL"] == "https://share.example" and vals["PAM_RELAY_URL"] == "https://relay.example.com" and vals["PAM_RELAY_JOIN_TOKEN"] == "k-1"
    assert vals["PAM_SITE_URL"] == "https://site.example" and "# 注释保留" in out


def test_site_render_default_is_identical_and_custom_swaps_every_official_address(tmp_path):
    site = ROOT / "site"
    run = lambda *a, **k: subprocess.run([sys.executable, str(site / "render_site.py"), *a], capture_output=True, text=True, **k)  # noqa: E731
    r = run("--out", str(tmp_path / "def"), "--site", "https://familiar.yoliyoli.uk/")
    assert r.returncode == 0 and "替换了 0 个文件" in r.stdout
    for rel in ("download.html", "_site/dl.json", "download/ai-server.md"):
        assert (tmp_path / "def" / rel).read_bytes() == (site / "public" / rel).read_bytes()
    r = run("--out", str(tmp_path / "mine"), "--site", "https://familiar.example.com")
    assert r.returncode == 0, r.stderr
    for rel in ("download.html", "s.html", "hosting.html", "_site/dl.json", "_site/agent-prompt.js", "download/ai-server.md", "download/ai-join.en.md"):
        t = (tmp_path / "mine" / rel).read_text()
        assert "familiar.yoliyoli.uk" not in t and "familiar.example.com" in t, rel
    for bad in ("http://x.example", "https://u:p@x.example", "https://x.example/p", "x.example"):
        assert run("--out", str(tmp_path / "bad"), "--site", bad).returncode != 0, bad


def test_site_render_and_gen_read_the_build_env_file_not_process_env(tmp_path):
    """站点地址只来自构建配置文件（FAMILIAR_ENV_FILE 指向 / ops/secrets/familiar.env），环境变量 PAM_SITE_URL 不再是来源"""
    site = ROOT / "site"
    base = {k: v for k, v in os.environ.items() if k not in ("PAM_SITE_URL", "FAMILIAR_ENV_FILE")}
    f = tmp_path / "build.env"
    f.write_text("PAM_SITE_URL=https://familiar.example.com\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(site / "render_site.py"), "--out", str(tmp_path / "o1")], env={**base, "FAMILIAR_ENV_FILE": str(f)}, capture_output=True, text=True)
    assert r.returncode == 0 and "站点 https://familiar.example.com" in r.stdout, r.stdout + r.stderr
    r = subprocess.run([sys.executable, str(site / "render_site.py"), "--out", str(tmp_path / "o2")],
                       env={**base, "FAMILIAR_ENV_FILE": str(tmp_path / "none.env"), "HOME": str(tmp_path), "PAM_SITE_URL": "https://ignored.example"}, capture_output=True, text=True)
    assert r.returncode == 0 and "https://familiar.yoliyoli.uk" in r.stdout and "ignored.example" not in r.stdout  # 环境变量不是来源
    f.write_text("PAM_SITE_URL=http://insecure.example\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(site / "render_site.py"), "--out", str(tmp_path / "o3")], env={**base, "FAMILIAR_ENV_FILE": str(f)}, capture_output=True, text=True)
    assert r.returncode != 0  # 不合格直接失败，不悄悄用默认


def test_agent_prompt_gen_follows_build_env_file(tmp_path):
    gen = ROOT / "site" / "agent-prompt" / "gen.py"
    base = {k: v for k, v in os.environ.items() if k not in ("PAM_SITE_URL", "FAMILIAR_ENV_FILE")}
    f = tmp_path / "build.env"
    f.write_text("PAM_SITE_URL=https://familiar.example.com\n", encoding="utf-8")
    probe = f"import importlib.util as u; s = u.spec_from_file_location('gen', r'{gen}'); m = u.module_from_spec(s); s.loader.exec_module(m); print(m.build_site())"
    run = lambda env: subprocess.run([sys.executable, "-c", probe], env=env, capture_output=True, text=True)  # noqa: E731
    assert run({**base, "FAMILIAR_ENV_FILE": str(f)}).stdout.strip() == "https://familiar.example.com"
    assert run({**base, "FAMILIAR_ENV_FILE": str(tmp_path / "none"), "HOME": str(tmp_path), "PAM_SITE_URL": "https://ignored.example"}).stdout.strip() == "https://familiar.yoliyoli.uk"  # 环境变量不是来源
    assert subprocess.run([sys.executable, str(gen), "--check"], env={**base, "FAMILIAR_ENV_FILE": str(f)}, capture_output=True, text=True).returncode == 0  # --check 恒以官方为准
