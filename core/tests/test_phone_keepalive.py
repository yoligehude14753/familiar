# ops/phone_keepalive.sh 与 ops/phone_wait.sh：假 adb / ssh / curl / lsof，不碰真机和网络。
import os
import subprocess
import time
from pathlib import Path

import pytest

OPS = Path(__file__).resolve().parents[2] / "ops"


@pytest.fixture
def env(tmp_path):
    f = tmp_path / "fake"; f.mkdir()
    (f / "adb").write_text(r'''#!/bin/bash
D="$FAKE"; echo "adb $*" >> "$D/calls.log"
if [ "$1" = -s ]; then S="$2"; shift 2; fi
case "$1" in
  get-state) if [ "$S" = "$SERIAL" ]; then c=$(cat "$D/usb" 2>/dev/null); [ "$c" = device ] && echo device || { echo "error: device not found" >&2; exit 1; }
             else [ -f "$D/connected" ] && echo device || { echo "error: no" >&2; exit 1; }; fi ;;
  devices) echo "List of devices attached"; c=$(cat "$D/usb" 2>/dev/null); [ "$c" = device ] && printf '%s\tdevice\n' "$SERIAL"; [ -f "$D/connected" ] && printf '10.0.0.5:37000\tdevice\n'; true ;;
  mdns) [ -f "$D/mdns" ] && cat "$D/mdns"; true ;;
  connect) touch "$D/connected"; echo connected ;;
  reverse) if [ "$2" = --list ]; then cat "$D/rev_${S}" 2>/dev/null; else echo "UsbFfs $2 $3" > "$D/rev_${S}"; fi ;;
  reconnect) true ;; start-server) true ;;
  shell) c="$2"
    case "$c" in
      pidof*) [ -f "$D/helper" ] && echo 4242; true ;;
      "[ -f "*) [ -f "$D/nopkg" ] && exit 1; true ;;
      "sh /sdcard/"*) if [ -f "$D/needs_wake" ] && [ ! -f "$D/woken" ]; then echo "Familiar helper is not running. Open Familiar once"; exit 1; fi; touch "$D/helper"; echo started ;;
      "content query"*) touch "$D/woken" ;;
    esac ;;
esac
''')
    (f / "ssh").write_text('#!/bin/bash\necho "ssh $*" >> "$FAKE/calls.log"\nsleep 30\n')
    (f / "curl").write_text('#!/bin/bash\n[ -f "$FAKE/health" ] && printf 200 || printf 000\n')
    (f / "lsof").write_text('#!/bin/bash\n# 按端口查：listener 文件（旧，任意端口）或 listener_<端口>\nfor a in "$@"; do case "$a" in -iTCP:*) P="${a#-iTCP:}";; esac; done\n[ -f "$FAKE/listener_$P" ] && { cat "$FAKE/listener_$P"; exit 0; }\n[ -f "$FAKE/listener" ] && cat "$FAKE/listener"; true\n')
    for n in ("adb", "ssh", "curl", "lsof"):
        (f / n).chmod(0o755)
    e = dict(os.environ, FAKE=str(f), SERIAL="SER1", PAM_PHONE_SERIAL="SER1", PAM_PHONE_PORTS="18870", PAM_KA_DIR=str(tmp_path / "ka"),
             ADB=str(f / "adb"), SSH=str(f / "ssh"), CURL=str(f / "curl"), LSOF=str(f / "lsof"), PAM_KA_INTERVAL="1")
    yield e, f, tmp_path
    for p in (tmp_path / "ka").glob("*.pid"):
        try:
            os.kill(int(p.read_text()), 15)
        except Exception:
            pass


def sh(e, *a, timeout=60):
    return subprocess.run(["bash", *map(str, a)], env=e, capture_output=True, text=True, encoding="utf-8", timeout=timeout)


def calls(f):
    return (f / "calls.log").read_text().splitlines() if (f / "calls.log").exists() else []


def test_tick_restores_reverse_and_starts_tunnel_once(env):
    e, f, t = env
    (f / "usb").write_text("device")
    sh(e, OPS / "phone_keepalive.sh", "once")
    c = calls(f)
    assert any("reverse tcp:18870 tcp:18870" in x for x in c)
    assert sum(x.startswith("ssh ") and "-L 127.0.0.1:18870:127.0.0.1:18870" in x for x in c) == 1
    # 第二轮：隧道已在监听（pid 为自己记录的）→ 不再起 ssh
    time.sleep(0.5)
    pid = (t / "ka" / "ssh.18870.pid").read_text().strip()
    (f / "listener").write_text(pid); (f / "health").write_text("1")
    sh(e, OPS / "phone_keepalive.sh", "once")
    assert sum(x.startswith("ssh ") for x in calls(f)) == 1


def test_foreign_listener_is_not_duplicated_or_killed(env):
    e, f, t = env
    (f / "usb").write_text("device")
    other = subprocess.Popen(["sleep", "30"])
    try:
        (f / "listener").write_text(str(other.pid))
        sh(e, OPS / "phone_keepalive.sh", "once")
        assert not any(x.startswith("ssh ") for x in calls(f))
        assert other.poll() is None
    finally:
        other.kill()


def test_usb_gone_falls_back_to_wireless_and_restores_reverse_there(env):
    e, f, t = env
    (f / "usb").write_text("none")
    (f / "mdns").write_text("adb-SER1-abc\t_adb-tls-connect._tcp\t10.0.0.5:37000\n")
    sh(e, OPS / "phone_keepalive.sh", "once")
    c = calls(f)
    assert "adb connect 10.0.0.5:37000" in c
    assert any(x.startswith("adb -s 10.0.0.5:37000 reverse tcp:18870") for x in c)
    assert (t / "ka" / "wifi_endpoint").read_text().strip() == "10.0.0.5:37000"


def test_nothing_online_does_not_crash_or_touch_reverse(env):
    e, f, t = env
    (f / "usb").write_text("none")
    r = sh(e, OPS / "phone_keepalive.sh", "once")
    assert r.returncode == 0 and not any("reverse tcp" in x for x in calls(f))


def test_daemon_is_singleton_and_stop_works(env):
    e, f, t = env
    (f / "usb").write_text("device")
    a = sh(e, OPS / "phone_keepalive.sh", "start").stdout
    b = sh(e, OPS / "phone_keepalive.sh", "start").stdout
    assert "已启动" in a and "已在运行" in b
    time.sleep(1.5)
    pid = int((t / "ka" / "daemon.pid").read_text())
    os.kill(pid, 0)
    assert "已停守护" in sh(e, OPS / "phone_keepalive.sh", "stop").stdout
    time.sleep(1.5)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_no_broad_kill_and_no_gov_leftovers():
    # 不得出现宽泛 pkill；gov 变体已退役，守护里不留 gov 路径/端口/接管逻辑
    for n in ("phone_keepalive.sh", "phone_wait.sh"):
        src = (OPS / n).read_text(encoding="utf-8")
        code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
        assert "pkill" not in code and "killall" not in code
        assert "gov" not in code and "18870" not in code and "18880" not in code and "takeover" not in code


@pytest.mark.parametrize("name", ["phone_keepalive.sh", "phone_wait.sh", "gov_build.sh"])
def test_no_bare_var_before_cjk(name):
    # macOS 自带 bash 3.2 会把 $var 后紧跟的全角标点吞进变量名（set -u 下直接报 unbound variable）；必须写 ${var}
    import re
    src = (OPS / name).read_text(encoding="utf-8")
    assert not re.findall(r"\$[A-Za-z_][A-Za-z_0-9]*[^\x00-\x7f]", src)


def test_wait_ready_runs_command_and_times_out(env):
    e, f, t = env
    e = dict(e, ADB=str(f / "adb"))
    (f / "usb").write_text("device"); (f / "rev_SER1").write_text("UsbFfs tcp:18870 tcp:18870\n")
    r = sh(e, OPS / "phone_wait.sh", "-t", "5", "--", "echo", "hi")
    assert r.returncode == 0 and "hi" in r.stdout
    (f / "usb").write_text("none")
    t0 = time.time()
    r = sh(e, OPS / "phone_wait.sh", "-t", "3", "-i", "1")
    assert r.returncode == 3 and "不是任务失败" in r.stderr and time.time() - t0 < 10


def test_wait_resumes_when_phone_comes_back(env):
    e, f, t = env
    (f / "usb").write_text("none"); (f / "rev_SER1").write_text("UsbFfs tcp:18870 tcp:18870\n")
    p = subprocess.Popen(["bash", str(OPS / "phone_wait.sh"), "-t", "20", "-i", "1"], env=e, stderr=subprocess.PIPE, text=True, encoding="utf-8")
    time.sleep(2)
    (f / "usb").write_text("device")
    assert p.wait(timeout=15) == 0


@pytest.mark.parametrize("interval, expected", [(1, 1), (90, 90), (900, 90)])
def test_wait_caps_sleep_interval(env, interval, expected):
    e, f, _ = env
    (f / "usb").write_text("none")
    sleeper = f / "sleep"
    sleeper.write_text('''#!/bin/bash
if [ "$1" = 8 ]; then exec /bin/sleep 1; fi
printf '%s\n' "$1" >> "$FAKE/sleeps.log"
printf device > "$FAKE/usb"
''')
    sleeper.chmod(0o755)
    e = dict(e, PATH=str(f) + os.pathsep + e["PATH"], PAM_PHONE_PORTS="")
    result = sh(e, OPS / "phone_wait.sh", "-t", "1000", "-i", str(interval), timeout=10)
    assert result.returncode == 0, result.stderr
    intervals = [int(s) for s in (f / "sleeps.log").read_text().splitlines()]
    assert intervals == [expected] and all(0 < s <= 90 for s in intervals)


def test_tunnel_still_connecting_is_not_respawned_every_tick(env):
    # 回归：ssh 刚起、还没监听时，下一轮不得再起第二个（09:44/09:51 实测连发 4~6 个）
    e, f, t = env
    (f / "usb").write_text("device")
    for _ in range(3):
        sh(e, OPS / "phone_keepalive.sh", "once")
    assert sum(x.startswith("ssh ") for x in calls(f)) == 1


def test_helper_missing_is_started_via_usb_start_and_not_when_running(env):
    e, f, t = env
    (f / "usb").write_text("device")
    sh(e, OPS / "phone_keepalive.sh", "once")
    c = calls(f)
    assert any("usb-start.sh" in x and "/Android/data/dev.yoli.pam/files" in x for x in c)
    assert (f / "helper").exists() and not any("content query" in x for x in c)
    # 助手在跑：只查 pidof，不再跑脚本
    n = sum("shell sh /sdcard" in x for x in calls(f))
    sh(e, OPS / "phone_keepalive.sh", "once")
    assert sum("shell sh /sdcard" in x for x in calls(f)) == n


def test_helper_start_wakes_familiar_process_when_script_asks_to_open_familiar(env):
    e, f, t = env
    (f / "usb").write_text("device"); (f / "needs_wake").write_text("1")
    sh(e, OPS / "phone_keepalive.sh", "once")
    c = calls(f)
    assert any("content query --uri content://dev.yoli.pam.helper" in x for x in c)
    assert (f / "helper").exists()
    assert sum("shell sh /sdcard" in x for x in c) == 2


def test_helper_retries_are_rate_limited_and_uninstalled_pkg_is_ignored(env):
    e, f, t = env
    (f / "usb").write_text("device"); (f / "nopkg").write_text("1")
    sh(e, OPS / "phone_keepalive.sh", "once")
    assert not any("usb-start.sh" in x and "sh /sdcard" in x for x in calls(f))
    (f / "nopkg").unlink(); (f / "needs_wake").write_text("1")
    e2 = dict(e, PAM_KA_HELPER_GAP="600")
    (t / "ka").mkdir(exist_ok=True); (t / "ka" / ".helper_try").write_text(str(int(time.time())))
    sh(e2, OPS / "phone_keepalive.sh", "once")
    assert not any("sh /sdcard" in x for x in calls(f))   # 刚试过，冷却内不再拉


def test_helper_check_can_be_disabled_and_never_touches_screen(env):
    e, f, t = env
    (f / "usb").write_text("device")
    sh(dict(e, PAM_KA_HELPER="0"), OPS / "phone_keepalive.sh", "once")
    assert not any(" shell " in x for x in calls(f))
    src = (OPS / "phone_keepalive.sh").read_text(encoding="utf-8")
    code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
    assert "input tap" not in code and "input swipe" not in code and "am start" not in code


@pytest.fixture
def env2(env):
    # 显式设两个端口（可选能力：默认不管 reverse/隧道）
    e, f, t = env
    e = dict(e, PAM_PHONE_PORTS="18870 18880")
    return e, f, t


def ssh_ports(f):
    return sorted(x.split("-L 127.0.0.1:")[1].split(":")[0] for x in calls(f) if x.startswith("ssh ") and "-L 127.0.0.1:" in x)


def test_default_manages_both_ports_reverse_and_tunnel(env2):
    e, f, t = env2
    (f / "usb").write_text("device")
    sh(e, OPS / "phone_keepalive.sh", "once")
    c = calls(f)
    assert any("reverse tcp:18870 tcp:18870" in x for x in c) and any("reverse tcp:18880 tcp:18880" in x for x in c)
    assert ssh_ports(f) == ["18870", "18880"]
    # 再来两轮：不并存第二份（建链中 / 已有 pid）
    for _ in range(2):
        sh(e, OPS / "phone_keepalive.sh", "once")
    assert ssh_ports(f) == ["18870", "18880"]


def test_foreign_tunnel_on_one_port_does_not_block_the_other_and_is_not_killed(env2):
    e, f, t = env2
    (f / "usb").write_text("device")
    other = subprocess.Popen(["sleep", "30"])
    try:
        (f / "listener_18870").write_text(str(other.pid))
        sh(e, OPS / "phone_keepalive.sh", "once")
        assert ssh_ports(f) == ["18880"]
        assert other.poll() is None
    finally:
        other.kill()


def test_stop_kills_only_own_tunnels_of_both_ports(env2):
    e, f, t = env2
    (f / "usb").write_text("device")
    sh(e, OPS / "phone_keepalive.sh", "once")
    other = subprocess.Popen(["sleep", "30"])
    try:
        out = sh(e, OPS / "phone_keepalive.sh", "stop").stdout
        assert other.poll() is None
        assert "18870" not in out or "已停自起隧道" in out
    finally:
        other.kill()


def test_single_port_env_still_supported(env):
    e, f, t = env   # fixture 设了 PAM_PHONE_PORTS=18870
    (f / "usb").write_text("device")
    sh(e, OPS / "phone_keepalive.sh", "once")
    assert ssh_ports(f) == ["18870"]


def test_wait_requires_all_managed_ports(env2):
    e, f, t = env2
    (f / "usb").write_text("device"); (f / "rev_SER1").write_text("UsbFfs tcp:18870 tcp:18870\n")
    r = sh(e, OPS / "phone_wait.sh", "-t", "2", "-i", "1")
    assert r.returncode == 3 and "18880" in r.stderr
    (f / "rev_SER1").write_text("UsbFfs tcp:18870 tcp:18870\nUsbFfs tcp:18880 tcp:18880\n")
    assert sh(e, OPS / "phone_wait.sh", "-t", "5").returncode == 0


@pytest.fixture
def env_default(env):
    e, f, t = env
    e = {k: v for k, v in e.items() if k != "PAM_PHONE_PORTS"}
    return e, f, t


def test_default_manages_no_reverse_or_tunnel_but_keeps_adb_and_helper(env_default):
    # gov 退役后的默认口径：不维护 18870/18880 reverse 与隧道；adb 重连与日常包助手拉起照旧
    e, f, t = env_default
    (f / "usb").write_text("none")
    (f / "mdns").write_text("adb-SER1-abc\t_adb-tls-connect._tcp\t10.0.0.5:37000\n")
    sh(e, OPS / "phone_keepalive.sh", "once")
    c = calls(f)
    assert "adb connect 10.0.0.5:37000" in c            # 无线回退仍在
    assert not any("reverse tcp" in x for x in c) and not any(x.startswith("ssh ") for x in c)
    assert any("usb-start.sh" in x and "/Android/data/dev.yoli.pam/files" in x for x in c)
    assert (f / "helper").exists()


def test_default_wait_only_needs_device_online(env_default):
    e, f, t = env_default
    (f / "usb").write_text("device")                    # 没有任何 reverse 也算就绪
    assert sh(e, OPS / "phone_wait.sh", "-t", "5").returncode == 0
