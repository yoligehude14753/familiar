#!/bin/bash
# P6 回归（launchd bootout → bootstrap 17 ms 竞态）：install_core.py 里两个收敛原语的单元测试。
# 不碰真的 launchd（print / bootstrap 都是注入的可调用对象），也不碰 ~/Library；纯函数级，几百毫秒跑完。
# 覆盖：
#   ① wait_unloaded：label 还在（print 回 0）时继续等，直到它真的从域里消失才返回 True；
#   ② wait_unloaded：等满上限还没消失 → False（不让安装无限挂着）；
#   ③ wait_unloaded：bootout 之前就已经不在（print 立刻非 0）→ 一次就返回，不白等；
#   ④ bootstrap_with_retry：先撞 5（Input/output error）、再撞 37（Operation already in progress）、第三次成功；
#   ⑤ bootstrap_with_retry：非瞬态退出码（121 = plist 坏）立刻失败、只试一次（重试一万次也不会好）；
#   ⑥ bootstrap_with_retry：一直 5 → 把退避序列用完后失败，并把最后一次的真原因带出来。
# 用法：bash macos/scripts/test_install_core_p6.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
REAL_PY="$(command -v python3)"
"$REAL_PY" -I - "$ROOT/macos/scripts/install_core.py" <<'PY'
import importlib.util, pathlib, sys

src = pathlib.Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("install_core", src)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

failed = 0
def check(name, ok):
    global failed
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        failed += 1

slept = []
def sleep(s): slept.append(s)

# 只传给注入的 run()，不落盘：用真实安装位置的形状（~/Library/LaunchAgents/<label>.plist），不写死 /tmp。
PLIST = pathlib.Path("/Users/me/Library/LaunchAgents/uk.yoliyoli.pam-solo.plist")

# wait_unloaded 用 install_core 里的 time.monotonic() 判上限；真 sleep 10 秒没必要，这里把时钟换成假的
class Clock:
    def __init__(self): self.now = 0.0
    def monotonic(self): return self.now
    def advance(self, s): self.now += s
real_time = m.time
clock = Clock()
m.time = clock
def tick(s):
    slept.append(s)
    clock.advance(s)

# ① 前三次还在域里，第四次不见了
seq = [0, 0, 0, 1]
def print_rc():
    return seq.pop(0) if seq else 1
check("① 还在退出中：继续等，直到 print 查不到才返回 True",
      m.wait_unloaded(print_rc, sleep=tick) is True and len(slept) == 3)
check("① 每次等 100 ms（不是死循环，也不是固定 sleep 一整秒）", set(slept) == {m.BOOTOUT_POLL_S} and m.BOOTOUT_POLL_S == 0.1)

# ② 一直不消失：到上限就放弃（不无限挂）
slept.clear()
started = clock.now
ok = m.wait_unloaded(lambda: 0, sleep=tick)
check("② 等满 10 s 还没消失：返回 False（不无限挂）",
      ok is False and abs((clock.now - started) - m.BOOTOUT_WAIT_S) < 0.2
      and abs(len(slept) - int(m.BOOTOUT_WAIT_S / m.BOOTOUT_POLL_S)) <= 1)  # 浮点累加可能多探一轮

m.time = real_time   # 后面的 bootstrap 重试只看注入的退避序列，不需要假时钟

# ③ 本来就不在：一次就返回
slept.clear()
check("③ bootout 前就已经卸载：不白等", m.wait_unloaded(lambda: 1, sleep=sleep) is True and slept == [])

# ④ 瞬态 5 / 37 退避重试后成功
calls = []
codes = [5, 37, 0]
def run_ok(*a):
    calls.append(a)
    return codes.pop(0), "transient"
slept.clear()
ok, why = m.bootstrap_with_retry(run_ok, "gui/501", PLIST, sleep=sleep)
check("④ 5 → 37 → 0：退避重试后成功", ok and why == "" and len(calls) == 3)
check("④ 参数形状：bootstrap <domain> <plist>", calls[0] == ("bootstrap", "gui/501", str(PLIST)))
check("④ 退避是递增的（0.2 → 0.4）", slept[:2] == [0.2, 0.4])

# ⑤ 非瞬态退出码：只试一次
calls.clear()
def run_bad(*a):
    calls.append(a)
    return 121, "Bad request"
ok, why = m.bootstrap_with_retry(run_bad, "gui/501", PLIST, sleep=sleep)
check("⑤ 非瞬态（121）：立刻失败、不重试", (not ok) and len(calls) == 1 and "Bad request" in why)

# ⑥ 一直 5：退避用完就失败，带出真原因
calls.clear()
def run_always(*a):
    calls.append(a)
    return 5, "Input/output error"
ok, why = m.bootstrap_with_retry(run_always, "gui/501", PLIST, sleep=sleep)
check("⑥ 一直 5：退避序列用完后失败", (not ok) and len(calls) == len(m.BOOTSTRAP_BACKOFF_S) + 1)
check("⑥ 失败原因带出来（不吞成一句「装不上」）", "Input/output error" in why)

# ⑦ 常量口径：瞬态就是 launchctl 那两个
check("⑦ 瞬态退出码 = 5 / 37", m.TRANSIENT_EXIT_CODES == (5, 37))
sys.exit(1 if failed else 0)
PY
