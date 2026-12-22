# kill_match 的归属判据：命令行里有某个子串 ≠ 这个进程是我们的。三条判据（core-tree / data-dir / caffeinate-of-own-pid）
# 各一个正例 + 一个反例，全部用真进程、真 pgrep / ps（不 mock 判据本身，否则测的是假的）。
# 反例是「别人的 sleep 被伪装成 Resources/Core/run-core」「别人的 caffeinate」「用着别人数据目录的进程」——这些一条都不许杀。
# Node 版执行器（cli/lib/uninstall.mjs）是同一套判据：对拍用例在 cli/test/uninstall.test.mjs。
import os
import json
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pam.datalife import uninstall_exec

PLATFORM = "darwin" if sys.platform == "darwin" else "linux"
KILL_ID = "mac-kill" if PLATFORM == "darwin" else "linux-kill"


def token(name: str) -> str:
    """每个用例一个独有的词：pgrep -f 只命中这次起的进程"""
    return f"{name}-{os.getpid()}-{int(time.time() * 1000) % 100000}"


def data_dir_proc(tag: str, data_dir: str):
    """一个命令行里带着数据目录的进程。`-c 'sleep 300; :'`：末尾多一条命令，sh 才不会把自己 exec 掉
    （exec 之后命令行只剩 "sleep 300"，那个词就没了，测的就不是这条判据了）"""
    return ["/bin/sh", "-c", "sleep 300; :", tag, data_dir]


@pytest.fixture
def box(tmp_path):
    """本产品的 App 目录 + 数据目录（kill_match 的归属根就从这两个目录推）"""
    app = tmp_path / "apps" / "Familiar.app"
    core = app / "Contents" / "Resources" / "Core"
    core.mkdir(parents=True)
    data_dir = tmp_path / "home" / ".pam-own"
    data_dir.mkdir(parents=True)
    home = tmp_path / "home"
    return {"app": app, "core": core, "data_dir": data_dir, "home": home, "procs": []}


@pytest.fixture
def spawn(box):
    def _spawn(argv, **kw):
        p = subprocess.Popen(argv, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
        box["procs"].append(p)
        return p

    yield _spawn
    for p in box["procs"]:
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
        except OSError:
            pass
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover - 收尾兜底
            pass


def own_binary(box, name: str) -> Path:
    """假装本产品的 run-core：一个真的可执行文件，放在 <App>/Contents/Resources/Core/ 下。
    用真的二进制而不是 shell 脚本：shebang 脚本的 argv[0] 是解释器（ps 显示 /bin/sh /path/script），
    那就测不到「argv[0] 在 App 目录下」这条判据了。"""
    f = box["core"] / name
    shutil.copyfile("/bin/sleep", f)  # copyfile：copy2 会在副本上 chflags，macOS 上对 Mach-O 副本会 EPERM
    f.chmod(0o755)
    return f


def wait_visible(*patterns: str, timeout: float = 5.0):
    """等这次起的进程真的出现在 pgrep 里（Popen 返回到 exec 完成之间有个窗口，ps 还看不到它）"""
    end = time.monotonic() + timeout
    pending = list(patterns)
    while pending and time.monotonic() < end:
        code, out, _ = uninstall_exec._run(["pgrep", "-f", pending[0]])
        if code == 0 and out.split():
            pending.pop(0)
        else:
            time.sleep(0.05)
    assert not pending, f"测试进程没起来：{pending}"


def kill_records(box, patterns):
    """按清单里 mac-kill / linux-kill 的形状跑一步：App 目录 / 数据目录那两步只是给归属判据提供根，不执行（平台不匹配）"""
    steps = [
        {"id": "mac-app", "group": "program", "op": "path_remove", "platforms": ["none"], "paths": [str(box["app"])]},
        {"id": "data-dirs", "group": "data", "op": "path_remove", "platforms": ["none"], "paths": [str(box["data_dir"])]},
        {"id": KILL_ID, "group": "service", "op": "kill_match", "platforms": [PLATFORM], "patterns": patterns},
    ]
    env = {"HOME": str(box["home"]), "USERPROFILE": str(box["home"]), "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    return uninstall_exec.run_steps(steps, env=env, platform=PLATFORM)


def stopped(p: subprocess.Popen, timeout: float = 5.0) -> bool:
    """被结束了没有：等进程真的收掉（os.kill(pid, 0) 对僵尸进程也返回成功，不能再拿它当判据）"""
    try:
        p.wait(timeout=timeout)
        return True
    except subprocess.TimeoutExpired:
        return False


def still_running(p: subprocess.Popen, settle: float = 1.0) -> bool:
    """没被动过：给它 settle 秒，还活着就算活着"""
    time.sleep(settle)
    return p.poll() is None


# ───────── core-tree：可执行路径 / argv[0] 在本产品 App 目录或数据目录下 ─────────


def test_core_tree_kills_our_own_launcher(box, spawn):
    """自家 App 目录里的 run-core 要杀（argv[0] 是 <App>/Contents/Resources/Core/run-core）"""
    tag = token("run-core")
    exe = own_binary(box, tag)
    p = spawn([str(exe), "300"])
    wait_visible(tag)
    rs = [r for r in kill_records(box, [{"args": tag, "own": "core-tree"}]) if r["id"] == KILL_ID]
    assert [r["status"] for r in rs] == ["removed"], rs
    assert rs[0]["detail"] == "pid-count:1"
    assert stopped(p), "自家的 run-core 应该被结束"


def test_core_tree_keeps_a_foreign_process_with_a_forged_argv0(box, spawn):
    """别人的 sleep 把 argv[0] 叫成 Resources/Core/run-core：命令行子串命中，但它不在我们的目录下 → 不杀，记 skipped"""
    tag = token("forged")
    p = spawn([f"Resources/Core/{tag}", "300"], executable="/bin/sleep")
    wait_visible(tag)
    rs = [r for r in kill_records(box, [{"args": tag, "own": "core-tree"}]) if r["id"] == KILL_ID]
    assert [r["status"] for r in rs] == ["skipped"], rs
    # macOS 拿不到可执行路径（没有 /proc，argv[0] 是相对名字）；Linux 有 /proc/<pid>/exe，看得出是 /bin/sleep
    assert rs[0]["detail"] in ("no-executable-path", "not-under-product-roots"), rs
    assert still_running(p), "别人的进程一个都不许杀"


# ───────── data-dir：命令行里必须有本产品的数据目录 ─────────


def test_data_dir_kills_the_process_using_this_data_dir(box, spawn):
    tag = token("sleep")
    p = spawn(data_dir_proc(tag, str(box["data_dir"])))
    wait_visible(tag)
    rs = [r for r in kill_records(box, [{"args": tag, "own": "data-dir"}]) if r["id"] == KILL_ID]
    assert [r["status"] for r in rs] == ["removed"], rs
    assert stopped(p)


def test_data_dir_keeps_a_process_using_another_data_dir(box, spawn, tmp_path):
    tag = token("sleep")
    p = spawn(data_dir_proc(tag, str(tmp_path / "someone-elses")))
    wait_visible(tag)
    rs = [r for r in kill_records(box, [{"args": tag, "own": "data-dir"}]) if r["id"] == KILL_ID]
    assert [r["status"] for r in rs] == ["skipped"], rs
    assert rs[0]["detail"] == "no-data-dir-in-cmdline"
    assert still_running(p)


# ───────── caffeinate-of-own-pid：caffeinate -i -w <pid> 等的必须是本产品的进程 ─────────


@pytest.mark.skipif(sys.platform != "darwin", reason="caffeinate 是 macOS 的")
def test_caffeinate_waiting_on_our_pid_is_killed(box, spawn):
    tag = token("run-core")
    exe = own_binary(box, tag)
    mine = spawn([str(exe), "300"])
    caf = spawn(["/usr/bin/caffeinate", "-i", "-w", str(mine.pid)])
    wait_visible(tag, f"caffeinate -i -w {mine.pid}")
    rs = [r for r in kill_records(box, [{"args": f"caffeinate -i -w {mine.pid}", "own": "caffeinate-of-own-pid"}]) if r["id"] == KILL_ID]
    assert [r["status"] for r in rs] == ["removed"], rs
    assert stopped(caf), "攥着我们进程唤醒锁的 caffeinate 要收掉"
    assert still_running(mine), "caffeinate 那条 pattern 只结束 caffeinate 自己"


@pytest.mark.skipif(sys.platform != "darwin", reason="caffeinate 是 macOS 的")
def test_caffeinate_waiting_on_a_foreign_pid_is_kept(box, spawn):
    foreign = spawn(["/bin/sleep", "300"])
    caf = spawn(["/usr/bin/caffeinate", "-i", "-w", str(foreign.pid)])
    wait_visible(f"caffeinate -i -w {foreign.pid}")
    rs = [r for r in kill_records(box, [{"args": f"caffeinate -i -w {foreign.pid}", "own": "caffeinate-of-own-pid"}]) if r["id"] == KILL_ID]
    assert [r["status"] for r in rs] == ["skipped"], rs
    assert rs[0]["detail"] == "not-product-process"
    assert still_running(caf), "别人起的 caffeinate 不动"


# ───────── 判不出来就不杀：没有归属判据的老形状 / 没有根 ─────────


def test_pattern_without_an_ownership_rule_is_skipped_not_killed(box, spawn):
    """裸字符串 pattern 且步骤没有 match_data_dir：判不出归属 → skipped + 原因，不静默、也不杀"""
    tag = token("run-core")
    exe = own_binary(box, tag)
    p = spawn([str(exe), "300"])
    wait_visible(tag)
    rs = [r for r in kill_records(box, [tag]) if r["id"] == KILL_ID]
    assert [r["status"] for r in rs] == ["skipped"], rs
    assert rs[0]["detail"] == "no-ownership-rule"
    assert still_running(p)


def test_roots_from_the_kill_step_itself_judge_the_core_helper_path(box, spawn):
    """machine.uninstall 的清理进程只拿得到 kill 这一步（没有 mac-app / data-dirs）：
    根由步骤自己带的 own_roots 提供，判据照样成立——自家 run-core 还是要杀"""
    tag = token("run-core")
    exe = own_binary(box, tag)
    p = spawn([str(exe), "300"])
    wait_visible(tag)
    steps = [{"id": KILL_ID, "group": "service", "op": "kill_match", "platforms": [PLATFORM],
              "own_roots": [str(box["app"])], "patterns": [{"args": tag, "own": "core-tree"}]}]
    env = {"HOME": str(box["home"]), "USERPROFILE": str(box["home"]), "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    rs = [r for r in uninstall_exec.run_steps(steps, env=env, platform=PLATFORM) if r["id"] == KILL_ID]
    assert [r["status"] for r in rs] == ["removed"], rs
    assert stopped(p)


# ───────── caffeinate-of-own-pid 的第一条正判据：产品自己记着的本机核 pid ─────────
# 有 pid 文件就不用猜：<数据目录>/core.json 是 CoreLock 写的持有者（pid / role / port），
# macos/scripts/run_core.sh 的 keep_awake 起的正是 `caffeinate -i -w $$`，而 $$ 之后 exec 成 Core，pid 不变。
# 它只是「多一条正判据」：Core 正常退出时 core.json 会被删，判 caffeinate 时本机核往往也已经被前一条 pattern 结束了。


def test_core_json_pid_is_the_first_criterion_for_caffeinate(box):
    (box["data_dir"] / "core.json").write_text(json.dumps({"pid": 4242, "role": "serve"}), encoding="utf-8")
    env = {"HOME": str(box["home"]), "USERPROFILE": str(box["home"])}
    steps = [{"id": "data-dirs", "group": "data", "op": "path_remove", "platforms": ["none"], "paths": [str(box["data_dir"])]}]
    ctx = uninstall_exec._own_context(steps, env, str(box["home"]))
    assert ctx["core_pids"] == {4242}
    # 判据不查 caffeinate 自己的 pid，只比 `-w` 后面那个：-w 4242 命中 core.json 记的 pid（不用去 ps 可执行路径）
    assert uninstall_exec._own_process("caffeinate-of-own-pid", ctx["roots"], ctx["data_dirs"], 999999, "caffeinate -i -w 4242", None,
                                       ctx["core_pids"]) == (True, "")
    # 等的不是记着的那个 pid、可执行路径也看不出来 → 不杀
    assert uninstall_exec._own_process("caffeinate-of-own-pid", ctx["roots"], ctx["data_dirs"], 999999, "caffeinate -i -w 4243", None,
                                       ctx["core_pids"]) == (False, "not-product-process")


def test_core_pids_reads_both_files_the_product_writes(box):
    """core.json（macOS / Linux 的 CoreLock）和 pam-core.pid（Windows 壳的 PAM_PID_FILE）都是产品既有的，不新造状态；
    core.lock 只是 flock 锁文件，里面没有 pid，所以不读它。"""
    (box["data_dir"] / "core.json").write_text(json.dumps({"pid": 4242}), encoding="utf-8")
    (box["data_dir"] / "pam-core.pid").write_text("4244\n", encoding="utf-8")
    assert uninstall_exec._core_pids([str(box["data_dir"])]) == {4242, 4244}
    (box["data_dir"] / "core.json").write_text("{ 不是 json", encoding="utf-8")
    assert uninstall_exec._core_pids([str(box["data_dir"]), str(box["data_dir"] / "nope")]) == {4244}
