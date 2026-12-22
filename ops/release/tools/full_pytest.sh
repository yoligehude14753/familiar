#!/bin/bash
# 干什么：发版前跑一次 Core 全量 pytest（约 1820 个）。优先远端构建机 CPU（主机来自 release_env.sh 的 PAM_BUILD_HOST）：调 remote_test.sh core（直连同步差异文件，32 worker，约 60 秒），
#         连不上再在本机跑（锁 /tmp/pam-verify-full.lock，本机同时只跑一个）。远端跳过的 7 个真浏览器用例在本机补跑。同一个 SHA 通过过就不再跑。
# 怎么跑：bash ~/Documents/pam-muse-ref/tools/full_pytest.sh <仓库目录>；release_now.sh 在构建前调用，失败即 RELEASE_BLOCKED。
#         FULL_PYTEST_WHERE=local|daheng 强制一边——值 daheng 只表示「远端构建机」（名字保留，实际是哪台由 PAM_BUILD_PROFILE 决定，外部调用方还按旧值传）。
#         合并员已对同一 SHA 跑过全量、记录完整时（status/verified/<sha>.json，标准见 verified_ok）不再跑全量，只跑哨兵（merge_gate.sh 的 CORE_CONTRACT_TESTS；先在 daheng 跑，不通再本机），
#         日志 = 合并员那份全量日志 + 哨兵结果；记录缺或不完整就照常跑全量。FULL_PYTEST_REUSE=0 关掉复用。
# 需要：remote_test.sh 及其依赖（ssh 到 PAM_BUILD_HOST、构建机上有 uv）；本机 uv。失败用例单独重跑一次，通过记 flaky 不拦（FULL_PYTEST_RERUN=0 关）。
# ssh 代理：默认尊重 ~/.ssh/config；确需强制直连（跳过 ProxyJump / ControlMaster）时设 PAM_SSH_DIRECT=1（才加 -o ProxyCommand=none -o ProxyJump=none）。
set -uo pipefail
[[ "${PAM_SSH_DIRECT:-}" == 1 ]] && _PAM_DIRECT="-o ProxyCommand=none -o ProxyJump=none" || _PAM_DIRECT=""
# 远端主机默认只有这一个来源；只拿 profile，不改本进程 PATH / ERR trap。
# 降级：单文件拷走时旁边没有 release_env.sh，退回迁移前的默认主机（legacy-default），脚本照常能跑。
_release_env="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/release_env.sh"
if [[ -f "$_release_env" ]]; then PAM_ENV_PROFILE_ONLY=1 source "$_release_env"; fi

# ---- 参数 ----
REPO="${1:?用法: full_pytest.sh <仓库目录>}"
TOOLS="$HOME/Documents/pam-muse-ref/tools"
export REMOTE_HOST="${REMOTE_HOST:-${PAM_BUILD_HOST:-ai@192.168.199.118}}"   # 尾值 legacy-default
export REMOTE_SCOPE=all
if [[ "$REMOTE_HOST" == "${PAM_BUILD_HOST:-ai@192.168.199.118}" ]]; then   # 尾值 legacy-default
  export PAM_SSH_OPTIONS="-o BatchMode=yes -o ConnectTimeout=15 -o ControlMaster=no -o ControlPath=none $_PAM_DIRECT"
  export RSYNC_RSH="/usr/bin/ssh $PAM_SSH_OPTIONS"
  ssh() { command /usr/bin/ssh $PAM_SSH_OPTIONS "$@"; }
  export -f ssh
fi
LOCK="${VERIFY_FULL_LOCK:-/tmp/pam-verify-full.lock}"
PASSED="${PASSED:-$HOME/Documents/pam-muse-ref/status/.full_pytest_all_passed}"
LOG_DIR="$REPO/build/verify"
PYTEST_ARGS=(-q -rA -p no:cacheprovider -n auto --dist loadfile)   # -rA：逐条列出结果，MVP 核心集汇总（e2e/mvp/run_core.py --from-log）要用
export PAM_TEST_LAT_SCALE="${PAM_TEST_LAT_SCALE:-4}"

KEEP="${FULL_PYTEST_LOG_KEEP:-$(dirname "$PASSED")/.full_pytest_logs}"   # 通过的那次日志按 SHA 留一份：同 SHA 跳过时拿它给 MVP 核心集汇总
SHA="$(git -C "$REPO" rev-parse HEAD)"
mkdir -p "$LOG_DIR"; OUT="$LOG_DIR/core-pytest-full.log"; : > "$OUT"
if [[ "$(cat "$PASSED" 2>/dev/null)" == "$SHA" ]]; then
  if [[ -s "$KEEP/$SHA.log" ]]; then
    { echo "# 复用 ${SHA} 上次全量 pytest 的日志（$(date -r "$KEEP/$SHA.log" '+%F %T')），本次未重跑"; cat "$KEEP/$SHA.log"; } > "$OUT"
    echo "full pytest: ${SHA} 已通过过，跳过（日志复用 $KEEP/$SHA.log）"
  else
    echo "full pytest: ${SHA} 已通过过，跳过（没有留存的日志）"
  fi
  exit 0
fi

# 合并员的全量记录 status/verified/<sha>.json：{sha, at, by, scope, where, clean, passed, skipped, failed[], rerun_passed[], log}；
# 「完整」= sha 逐字相同、clean=true（跑的工作区就是这个提交）、scope=all、failed 每条都在 tools/known_flaky.txt、passed ≥ 3000、
# log 存在且末尾汇总行的 passed 数与 json 一致、at 在 24 小时内。打印一行原因；不完整返回非零
VERIFIED="${PAM_VERIFIED_DIR:-$(dirname "$PASSED")/verified}/$SHA.json"
verified_ok() {
  [[ "${FULL_PYTEST_REUSE:-1}" == 1 && -f "$VERIFIED" ]] || return 1
  python3 - "$VERIFIED" "$SHA" "$TOOLS/known_flaky.txt" <<'PY'
import json, re, sys, time
from pathlib import Path
p, sha, flaky_p = sys.argv[1:4]
try: j = json.load(open(p))
except Exception as e: sys.exit(f"· {p} 读不了（{e}），照常跑全量")
flaky = {l.strip() for l in Path(flaky_p).read_text().splitlines() if l.strip() and not l.startswith("#")} if Path(flaky_p).exists() else set()
bad = []
if j.get("sha") != sha: bad.append(f"sha={j.get('sha')!r}")
if j.get("clean") is not True: bad.append("clean 不是 true")
if j.get("scope") != "all": bad.append(f"scope={j.get('scope')!r}")
extra = [f for f in j.get("failed", []) if f not in flaky]
if extra: bad.append(f"failed 不在 known_flaky.txt：{extra}")
passed = j.get("passed")
if not isinstance(passed, int) or passed < 3000: bad.append(f"passed={passed!r}")
try: age = time.time() - time.mktime(time.strptime(j.get("at", ""), "%Y-%m-%d %H:%M:%S"))
except Exception: age = None
if age is None or not -300 < age < 86400: bad.append(f"at={j.get('at')!r} 不在 24 小时内")
log = Path(j.get("log") or "/nonexistent")
if not log.is_file(): bad.append(f"log={str(log)!r} 不存在")
else:
    tail = [l for l in log.read_text(errors="replace").splitlines() if re.search(r"\b\d+ passed\b", l)]
    n = int(re.search(r"\b(\d+) passed\b", tail[-1]).group(1)) if tail else None
    if n != passed: bad.append(f"log 末尾汇总 passed={n} ≠ json {passed}")
if bad: sys.exit(f"· 合并员记录 {p} 不完整（" + "；".join(bad) + "），照常跑全量")
print(f"复用合并员 {sha} 全量（{j['at']}，{j.get('by', '?')}@{j.get('where', '?')}，{passed} passed，已知不稳定 {len(j.get('failed', []))} 条）")
PY
}

run_local() {   # run_local [pytest 参数...]：排队等锁时每分钟 touch 日志，免得发版的「无进展」判定把等锁当成卡住
  lockf -s -t 0 "$LOCK" true || { echo "· 等本机全量锁 ${LOCK} …"; ( while ! lockf -s -t 0 "$LOCK" true; do touch "$OUT"; sleep 60; done ) & }
  (cd "$REPO/core" && lockf "$LOCK" uv run pytest "$@")
}

t0=$SECONDS; WHERE="${FULL_PYTEST_WHERE:-daheng}"; rc=0
# 合并员记录完整：只跑哨兵（本机，CORE_CONTRACT_TESTS 里这个提交没有的文件跳过），过了才记 PASSED；哨兵失败照常拦发版
if REUSE="$(verified_ok)"; then
  SENT="$(sed -n 's/^CORE_CONTRACT_TESTS="\([^"]*\)".*/\1/p' "$TOOLS/merge_gate.sh" | head -1)"
  files=""; for f in $SENT; do [[ -f "$REPO/core/$f" ]] && files="$files $f"; done
  [[ -n "$files" ]] || { echo "✗ merge_gate.sh 里读不到哨兵 CORE_CONTRACT_TESTS"; exit 1; }
  echo "▶ ${REUSE}；只跑哨兵：${files# }"
  { echo "# ${REUSE}；本次只跑哨兵${files}"; cat "$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["log"])' "$VERIFIED")"; echo "# ---- 哨兵 ----"; } > "$OUT"
  # 先在远端构建机跑（REMOTE_PYTEST_FILES 只跑这几个文件），远端不通（没跑出 pytest 日志）再在本机跑
  if [[ "${FULL_PYTEST_WHERE:-}" != local ]]; then
    : > "$LOG_DIR/sentinel-remote.log"
    (cd "$REPO" && REMOTE_PYTEST_FILES="${files# }" bash "$TOOLS/remote_test.sh" core) >> "$LOG_DIR/sentinel-remote.log" 2>&1 || rc=$?
    LAST="$(grep -a '^REMOTE_TEST ' "$LOG_DIR/sentinel-remote.log" | tail -1)"; RDIR="$(awk '{print $4}' <<< "$LAST")"
    echo "· 哨兵 @${REMOTE_HOST}：${LAST:-remote_test 没有结论行}"
    if [[ -s "$RDIR/core-pytest.log" ]]; then cat "$RDIR/core-pytest.log" >> "$OUT"
    else [[ "${FULL_PYTEST_WHERE:-}" == daheng ]] && { echo "✗ FULL_PYTEST_WHERE=daheng 但远端 ${REMOTE_HOST} 不可用"; exit 1; }; WHERE=local; rc=0; fi
  else WHERE=local; fi
  # shellcheck disable=SC2086
  [[ $WHERE == local ]] && { echo "· 哨兵在本机跑"; run_local -q -rA -p no:cacheprovider $files >> "$OUT" 2>&1 || rc=$?; }
  if [[ $rc != 0 && "${FULL_PYTEST_RERUN:-1}" == 1 ]]; then
    FAILED_IDS="$(sed -n '/^# ---- 哨兵 ----$/,$p' "$OUT" | grep -aE '^(FAILED|ERROR) tests/' | awk '{print $2}' | sort -u)"
    # shellcheck disable=SC2086
    [[ -n "$FAILED_IDS" ]] && (cd "$REPO/core" && uv run pytest -q -p no:cacheprovider $FAILED_IDS) >> "$OUT" 2>&1 \
      && { echo "⚠ 哨兵 flaky（重跑通过，不拦发版）：$(tr '\n' ' ' <<< "$FAILED_IDS")"; rc=0; }
  fi
  [[ $rc == 0 ]] || { echo "✗ 哨兵未通过（$((SECONDS - t0))s，日志 ${OUT}）：$(sed -n '/^# ---- 哨兵 ----$/,$p' "$OUT" | grep -am1 -E '^(FAILED|ERROR) tests/' || tail -1 "$OUT")"; exit 1; }
  echo "$SHA" > "$PASSED"
  mkdir -p "$KEEP" && cp "$OUT" "$KEEP/$SHA.log"
  echo "✓ 哨兵 @${WHERE} 通过（$((SECONDS - t0))s）：$(sed -n '/^# ---- 哨兵 ----$/,$p' "$OUT" | grep -aE '[0-9]+ passed' | tail -1 | sed -E 's/^=* *//; s/ in [0-9.]+s.*//')；全量复用合并员记录"
  exit 0
else [[ -n "$REUSE" ]] && echo "$REUSE"; fi
if [[ "${FULL_PYTEST_WHERE:-}" != local ]]; then
  echo "▶ full pytest @${REMOTE_HOST}（${SHA}，主机 profile ${PAM_BUILD_PROFILE}）"
  (cd "$REPO" && bash "$TOOLS/remote_test.sh" core) >> "$OUT" 2>&1 || rc=$?
  LAST="$(grep -a '^REMOTE_TEST ' "$OUT" | tail -1)"; echo "· ${LAST:-remote_test 没有结论行}"
  RDIR="$(awk '{print $4}' <<< "$LAST")"
  # 结论行之前就挂了（ssh 不通、同步断了）或 pytest 根本没跑：改在本机跑；pytest 跑了但有失败就是真失败
  if [[ $rc != 0 && ! -s "$RDIR/core-pytest.log" ]]; then
    [[ "${FULL_PYTEST_WHERE:-}" == daheng ]] && { echo "✗ FULL_PYTEST_WHERE=daheng 但远端 ${REMOTE_HOST} 不可用"; exit 1; }
    echo "· 远端 ${REMOTE_HOST} 不可用，改在本机跑"; WHERE=local; rc=0
  elif [[ -s "$RDIR/core-pytest.log" ]]; then cat "$RDIR/core-pytest.log" >> "$OUT"; fi
  # 远端跳过的真浏览器用例在本机补跑（名单与 remote_test.sh 的 REMOTE_DESELECT 同一份）
  if [[ $WHERE == daheng ]]; then   # 远端有失败也补跑：失败的稍后统一重跑，浏览器用例不能因此漏掉
    DESEL="$(sed -n 's/^REMOTE_DESELECT="\${REMOTE_DESELECT:-\(.*\)}"$/\1/p' "$TOOLS/remote_test.sh")"
    if [[ -n "$DESEL" ]]; then
      echo "▶ 本机补跑真浏览器用例 $(wc -w <<< "$DESEL" | tr -d ' ') 个"
      # shellcheck disable=SC2086
      run_local -q -p no:cacheprovider $DESEL >> "$OUT" 2>&1 || rc=1
    fi
  fi
fi
if [[ $WHERE == local ]]; then echo "▶ full pytest @本机（${SHA}）"; run_local "${PYTEST_ARGS[@]}" >> "$OUT" 2>&1 || rc=$?; fi

# 失败的用例单独串行再跑一次：负载下的计时用例常偶发失败（11-06 实测 3 个，单跑 3 秒全过）。重跑通过 → 记 flaky 不拦发版；FULL_PYTEST_RERUN=0 关掉
if [[ $rc != 0 && "${FULL_PYTEST_RERUN:-1}" == 1 ]]; then
  FAILED_IDS="$(grep -aE '^(FAILED|ERROR) tests/' "$OUT" | awk '{print $2}' | sort -u)"
  if [[ -n "$FAILED_IDS" && $(wc -l <<< "$FAILED_IDS") -le 10 ]]; then
    echo "· 有 $(wc -l <<< "$FAILED_IDS" | tr -d ' ') 个失败，本机单独重跑一次：$(tr '\n' ' ' <<< "$FAILED_IDS")"
    # shellcheck disable=SC2086
    if (cd "$REPO/core" && uv run pytest -q -p no:cacheprovider $FAILED_IDS) >> "$OUT" 2>&1; then
      echo "⚠ flaky（重跑通过，不拦发版）：$(tr '\n' ' ' <<< "$FAILED_IDS")"
      { echo "$(date '+%F %T') ${SHA} @${WHERE}"; echo "$FAILED_IDS"; } >> "$HOME/.pam/logs/flaky-tests.log"; rc=0
    fi
  fi
fi
if [[ $rc != 0 ]]; then
  echo "✗ full pytest @${WHERE} 未通过（$((SECONDS - t0))s，日志 ${OUT}）：$(grep -am1 -E '^(FAILED|ERROR) tests/' "$OUT" || tail -1 "$OUT")"
  exit 1
fi
echo "$SHA" > "$PASSED"
mkdir -p "$KEEP" && cp "$OUT" "$KEEP/$SHA.log" && ls -t "$KEEP"/*.log 2>/dev/null | tail -n +11 | xargs rm -f   # 只留最近 10 个 SHA
echo "✓ full pytest @${WHERE}（$((SECONDS - t0))s）：$(grep -aE '^[0-9]+ (passed|failed)|^=* *[0-9]+ (passed|failed)' "$OUT" | sed -E 's/^=* *//; s/ in [0-9.]+s.*//' | sort -u | paste -sd'|' - | sed 's/|/ ｜ /g')"
