#!/usr/bin/env bash
# RC6 W11/W12/W24/W26 真实 Chromium 渲染验收入口（全部必需节点，当前 7 个）。
#
# 用法：
#   bash scripts/run_rc6_rendering.sh
#   bash scripts/run_rc6_rendering.sh --list   # 列出全部必需节点；不探测或启动浏览器
#   bash scripts/check_annual_followup.sh rendering
#
# 隔离：HOME/TMPDIR/XDG/PAM_HOME 与临时 Playwright 包/浏览器映射都在 mktemp 目录，退出即清理；
# 不改 core/.venv，也不读取真实用户数据。外部覆盖：
#   RC6_CHROMIUM=/path/to/chromium       指定显式浏览器可执行文件
#   PLAYWRIGHT_BROWSERS_PATH=/path/cache 指定已有 Playwright 浏览器缓存
#   RC6_HOST_HOME=/path                 指定查找 ~/Library/Caches/ms-playwright 的宿主 HOME
#   RC6_HOST_BROWSERS_CACHE=/path       直接指定宿主 ms-playwright 缓存根
#   RC6_PLAYWRIGHT_SRC=/path/playwright 指定回退的 Python Playwright 包路径
#   RC6_RENDER_LOG=/path/log            指定完整 pytest -v / SHA 结果日志
# 退出码：0 全部必需节点 PASSED；1 渲染失败、缺失/多出节点或期望数漂移；2 环境缺 Playwright/Chromium/解释器。
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PY:-$REPO/core/.venv/bin/python}"
RENDERING_NODES=(
  "tests/annual_report/test_billing_contract.py::test_real_html_receipt_chart_accessible_and_chat_share_facts[zh-expected_labels0]"
  "tests/annual_report/test_billing_contract.py::test_real_html_receipt_chart_accessible_and_chat_share_facts[en-expected_labels1]"
  "tests/annual_report/test_billing_contract.py::test_partial_bill_is_explicitly_marked_in_real_render"
  "tests/annual_report/test_localization_contract.py::test_rendered_visible_copy_is_natural_chinese_and_regular_english"
  "tests/annual_report/test_localization_contract.py::test_model_copy_cannot_override_deterministic_numbers_or_project_facts"
  "tests/annual_report/test_rc6_review_language.py::test_w26_chromium_visible_screens_and_poster_svg_keep_quote_literally"
  "tests/annual_report/test_rc6_review_language.py::test_billing_template_consumes_known_subtotal_and_priced_usage_flags"
)
EXPECTED_COUNT="${#RENDERING_NODES[@]}"
if [ "$EXPECTED_COUNT" -ne "${#RENDERING_NODES[@]}" ] || [ "$EXPECTED_COUNT" -le 0 ]; then
  echo "FAIL [render-result] EXPECTED_COUNT=${EXPECTED_COUNT} 与 RENDERING_NODES 实际节点数 ${#RENDERING_NODES[@]} 不一致" >&2
  exit 1
fi

usage() {
  cat <<'EOF'
用法：bash scripts/run_rc6_rendering.sh [--list]
  --list  每行输出一个必需的 pytest 节点，不启动 Python/Chromium，也不创建临时环境
  -h, --help  显示本帮助
EOF
}

case "${1:-}" in
  --list)
    if [ "$#" -ne 1 ]; then
      usage >&2
      exit 2
    fi
    printf '%s\n' "${RENDERING_NODES[@]}"
    exit 0
    ;;
  -h|--help)
    usage
    exit 0
    ;;
  "")
    ;;
  *)
    echo "FAIL [collect] 未知参数：$*" >&2
    usage >&2
    exit 2
    ;;
esac

if git -C "$REPO" rev-parse HEAD >/dev/null 2>&1; then
  SHA="$(git -C "$REPO" rev-parse HEAD)"
  if [ -z "$(git -C "$REPO" status --porcelain 2>/dev/null)" ]; then
    WORKTREE="clean"
  else
    WORKTREE="dirty"
  fi
else
  SHA="unknown"
  WORKTREE="unknown"
fi
SHORT_SHA="${SHA:0:12}"

if [ -n "${RC6_RENDER_LOG:-}" ]; then
  LOG="$RC6_RENDER_LOG"
  mkdir -p "$(dirname "$LOG")"
  : > "$LOG"
else
  LOG="$(mktemp "${TMPDIR:-/tmp}/rc6-rendering-${SHORT_SHA}-XXXXXX")"
fi

say() {
  printf '%s\n' "$*" | tee -a "$LOG"
}
say_err() {
  printf '%s\n' "$*" | tee -a "$LOG" >&2
}
env_fail() {
  say_err "FAIL [render-env] $*"
  say_err "渲染验收环境失败（SHA=${SHA}）；未把 skip 算作通过。日志：${LOG}"
  exit 2
}

RUN_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/pam-rc6-render-${SHORT_SHA}-XXXXXX")" || {
  say_err "FAIL [render-env] 无法创建临时目录（SHA=${SHA}）"
  exit 2
}
cleanup() {
  rm -rf "$RUN_ROOT"
}
trap cleanup EXIT

mkdir -p "$RUN_ROOT/home" "$RUN_ROOT/tmp" "$RUN_ROOT/xdg-config" "$RUN_ROOT/xdg-data" \
  "$RUN_ROOT/xdg-cache" "$RUN_ROOT/pam" "$RUN_ROOT/vendor"

say "RC6 Chromium 真实渲染验收"
say "SHA=${SHA}"
say "WORKTREE=${WORKTREE}"
say "LOG=${LOG}"
say "PY=${PY}"
say "期望节点数=${EXPECTED_COUNT}（全部必需节点必须 PASSED，skipped=0）"

if [ ! -x "$PY" ]; then
  env_fail "Python 解释器不可执行：${PY}"
fi
for required in \
  "$REPO/core/tests/annual_report/test_billing_contract.py" \
  "$REPO/core/tests/annual_report/test_localization_contract.py" \
  "$REPO/core/tests/annual_report/test_rc6_review_language.py"; do
  if [ ! -f "$required" ]; then
    env_fail "缺少渲染测试文件：${required}"
  fi
done
if ! command -v python3 >/dev/null 2>&1; then
  env_fail "找不到 python3 用于解析 pytest JUnit 结果"
fi

HOST_HOME="${RC6_HOST_HOME:-${HOME:-}}"
HOST_CACHE="${RC6_HOST_BROWSERS_CACHE:-$HOST_HOME/Library/Caches/ms-playwright}"
EXTERNAL_BROWSERS="${PLAYWRIGHT_BROWSERS_PATH:-}"
CORE_BROWSERS="$RUN_ROOT/pw-browsers"
mkdir -p "$CORE_BROWSERS"
if [ -n "$EXTERNAL_BROWSERS" ]; then
  CORE_BROWSERS="$EXTERNAL_BROWSERS"
  say "浏览器缓存来源：外部 PLAYWRIGHT_BROWSERS_PATH=${CORE_BROWSERS}"
else
  if [ -d "$HOST_CACHE" ]; then
    for src in "$HOST_CACHE"/chromium-* "$HOST_CACHE"/chromium_headless_shell-* "$HOST_CACHE"/ffmpeg-*; do
      [ -e "$src" ] || continue
      base="$(basename "$src")"
      [ -e "$CORE_BROWSERS/$base" ] || ln -s "$src" "$CORE_BROWSERS/$base"
    done
    say "浏览器缓存来源：宿主缓存临时映射 ${HOST_CACHE} -> ${CORE_BROWSERS}"
  else
    say "浏览器缓存来源：宿主缓存不存在（${HOST_CACHE}）"
  fi
fi

PROBE_CODE='from playwright.sync_api import sync_playwright
import os, sys
with sync_playwright() as p:
    default = p.chromium.launch(headless=True)
    print("BROWSER_DEFAULT_OK=" + default.version)
    default.close()
    exe = os.environ.get("RC6_CHROMIUM", "")
    if exe:
        if not (os.path.isfile(exe) and os.access(exe, os.X_OK)):
            raise SystemExit("RC6_CHROMIUM 不可执行: " + exe)
        explicit = p.chromium.launch(headless=True, executable_path=exe)
        print("BROWSER_EXPLICIT_OK=" + explicit.version)
        explicit.close()
'

probe_runtime() { # pythonpath, browsers_path, log
  local py_path="$1" browsers_path="$2" log="$3"
  (
    export HOME="$RUN_ROOT/home" TMPDIR="$RUN_ROOT/tmp"
    export XDG_CONFIG_HOME="$RUN_ROOT/xdg-config" XDG_DATA_HOME="$RUN_ROOT/xdg-data" XDG_CACHE_HOME="$RUN_ROOT/xdg-cache"
    export PAM_HOME="$RUN_ROOT/pam" PAM_RC6_RUN_ROOT="$RUN_ROOT"
    export PYTHONPATH="$py_path" PLAYWRIGHT_BROWSERS_PATH="$browsers_path"
    export PYTHONDONTWRITEBYTECODE=1
    "$PY" -c "$PROBE_CODE"
  ) >"$log" 2>&1
}

SELECTED_PYTHONPATH=""
SELECTED_BROWSERS=""
RUNTIME_LABEL=""
CORE_PROBE_LOG="$RUN_ROOT/probe-core.log"
if probe_runtime "$REPO/core/src" "$CORE_BROWSERS" "$CORE_PROBE_LOG"; then
  SELECTED_PYTHONPATH="$REPO/core/src"
  SELECTED_BROWSERS="$CORE_BROWSERS"
  RUNTIME_LABEL="core-venv Playwright + 映射 Chromium"
  say "✓ 渲染运行时探测通过：${RUNTIME_LABEL}"
  grep -E 'BROWSER_(DEFAULT|EXPLICIT)_OK=' "$CORE_PROBE_LOG" | sed 's/^/    /' | tee -a "$LOG" || true
else
  say "… Core venv 的 Playwright/Chromium 探测未通过，日志：${CORE_PROBE_LOG}"
  tail -20 "$CORE_PROBE_LOG" | sed 's/^/    /' | tee -a "$LOG" || true

  FALLBACK_SRC="${RC6_PLAYWRIGHT_SRC:-/opt/homebrew/lib/python3.11/site-packages/playwright}"
  FALLBACK_PKG_SOURCE=""
  if [ -f "$FALLBACK_SRC/__init__.py" ]; then
    FALLBACK_PKG_SOURCE="$FALLBACK_SRC"
  elif [ -f "$FALLBACK_SRC/playwright/__init__.py" ]; then
    FALLBACK_PKG_SOURCE="$FALLBACK_SRC/playwright"
  fi
  if [ -z "$FALLBACK_PKG_SOURCE" ]; then
    env_fail "Core venv 无可用 Playwright/Chromium，且找不到回退包：${FALLBACK_SRC}"
  fi

  cp -R "$FALLBACK_PKG_SOURCE" "$RUN_ROOT/vendor/playwright"
  FALLBACK_PYTHONPATH="$RUN_ROOT/vendor:$REPO/core/src"
  if [ -n "$EXTERNAL_BROWSERS" ]; then
    EXTERNAL_PROBE_LOG="$RUN_ROOT/probe-fallback-external.log"
    if probe_runtime "$FALLBACK_PYTHONPATH" "$EXTERNAL_BROWSERS" "$EXTERNAL_PROBE_LOG"; then
      SELECTED_PYTHONPATH="$FALLBACK_PYTHONPATH"
      SELECTED_BROWSERS="$EXTERNAL_BROWSERS"
      RUNTIME_LABEL="隔离复制的系统 Playwright + 外部 PLAYWRIGHT_BROWSERS_PATH"
      say "✓ 渲染运行时探测通过：${RUNTIME_LABEL}"
      grep -E 'BROWSER_(DEFAULT|EXPLICIT)_OK=' "$EXTERNAL_PROBE_LOG" | sed 's/^/    /' | tee -a "$LOG" || true
    fi
  fi
fi

if [ -z "$SELECTED_PYTHONPATH" ]; then
  BROWSERS_JSON="$RUN_ROOT/vendor/playwright/driver/package/browsers.json"
  REV="$(python3 - "$BROWSERS_JSON" <<'PY'
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    raise SystemExit(1)
for item in data.get("browsers", []):
    if item.get("name") == "chromium-headless-shell":
        print(item.get("revision") or "")
        raise SystemExit(0)
raise SystemExit(1)
PY
)" || REV=""
  if [ -z "$REV" ]; then
    env_fail "回退 Playwright 包缺少 chromium-headless-shell 版本信息：${FALLBACK_PKG_SOURCE}"
  fi

  SRC_EXE=""
  if [ -n "${RC6_CHROMIUM:-}" ] && [ -x "${RC6_CHROMIUM:-}" ]; then
    SRC_EXE="$RC6_CHROMIUM"
  else
    for cand in \
      "$HOST_CACHE"/chromium_headless_shell-*/chrome-headless-shell-mac-*/chrome-headless-shell \
      "$HOST_CACHE"/chromium_headless_shell-*/chrome-mac/headless_shell; do
      if [ -x "$cand" ]; then
        SRC_EXE="$cand"
        break
      fi
    done
  fi
  if [ -z "$SRC_EXE" ]; then
    env_fail "找不到可执行的 Chromium headless shell（宿主缓存：${HOST_CACHE}；期望回退版本：${REV}）"
  fi

  FALLBACK_BROWSERS="$RUN_ROOT/pw-browsers-fallback"
  DST_REV="$FALLBACK_BROWSERS/chromium_headless_shell-${REV}"
  SRC_DATA_DIR="$(dirname "$SRC_EXE")"
  SRC_REV_DIR="$(dirname "$SRC_DATA_DIR")"
  SRC_EXE_BASE="$(basename "$SRC_EXE")"
  mkdir -p "$DST_REV/chrome-mac"
  for marker in INSTALLATION_COMPLETE DEPENDENCIES_VALIDATED; do
    if [ -e "$SRC_REV_DIR/$marker" ]; then
      ln -s "$SRC_REV_DIR/$marker" "$DST_REV/$marker"
    fi
  done
  for entry in "$SRC_DATA_DIR"/*; do
    [ -e "$entry" ] || continue
    base="$(basename "$entry")"
    if [ "$base" = "$SRC_EXE_BASE" ] || [ "$base" = "headless_shell" ]; then
      dest="headless_shell"
    else
      dest="$base"
    fi
    if [ -e "$DST_REV/chrome-mac/$dest" ] || [ -L "$DST_REV/chrome-mac/$dest" ]; then
      continue
    fi
    ln -s "$entry" "$DST_REV/chrome-mac/$dest"
  done
  say "回退运行时：临时复制 Playwright 包，${SRC_EXE} -> ${DST_REV}/chrome-mac/headless_shell"

  FALLBACK_PROBE_LOG="$RUN_ROOT/probe-fallback.log"
  if probe_runtime "$FALLBACK_PYTHONPATH" "$FALLBACK_BROWSERS" "$FALLBACK_PROBE_LOG"; then
    SELECTED_PYTHONPATH="$FALLBACK_PYTHONPATH"
    SELECTED_BROWSERS="$FALLBACK_BROWSERS"
    RUNTIME_LABEL="隔离复制的系统 Playwright + 缓存 Chromium 映射"
    say "✓ 渲染运行时探测通过：${RUNTIME_LABEL}"
    grep -E 'BROWSER_(DEFAULT|EXPLICIT)_OK=' "$FALLBACK_PROBE_LOG" | sed 's/^/    /' | tee -a "$LOG" || true
  else
    tail -20 "$FALLBACK_PROBE_LOG" | sed 's/^/    /' | tee -a "$LOG" >&2 || true
    env_fail "Core venv 与回退 Playwright 均无法启动 Chromium（缓存：${HOST_CACHE}，期望版本：${REV}）"
  fi
fi

JUNIT="$RUN_ROOT/junit.xml"
PYTEST_LOG="$RUN_ROOT/pytest.log"
say "运行 pytest -v："
for node in "${RENDERING_NODES[@]}"; do
  say "  - ${node}"
done

set +e
(
  cd "$REPO/core" || exit 2
  export HOME="$RUN_ROOT/home" TMPDIR="$RUN_ROOT/tmp"
  export XDG_CONFIG_HOME="$RUN_ROOT/xdg-config" XDG_DATA_HOME="$RUN_ROOT/xdg-data" XDG_CACHE_HOME="$RUN_ROOT/xdg-cache"
  export PAM_HOME="$RUN_ROOT/pam" PAM_RC6_RUN_ROOT="$RUN_ROOT"
  export PYTHONPATH="$SELECTED_PYTHONPATH" PLAYWRIGHT_BROWSERS_PATH="$SELECTED_BROWSERS"
  export PYTHONDONTWRITEBYTECODE=1
  exec "$PY" -m pytest -v -rA -p no:cacheprovider -o addopts='' --tb=short --color=no \
    --junitxml="$JUNIT" "${RENDERING_NODES[@]}"
) >"$PYTEST_LOG" 2>&1
PYTEST_RC=$?
set -e

cat "$PYTEST_LOG" | tee -a "$LOG"
if [ ! -s "$JUNIT" ]; then
  say_err "✗ Chromium 真实渲染验收失败：pytest 未生成 JUnit 结果（pytest_rc=${PYTEST_RC}，SHA=${SHA}）"
  [ "$PYTEST_RC" -eq 0 ] && exit 1
  exit 1
fi

set +e
python3 - "$JUNIT" "$SHA" "$EXPECTED_COUNT" "${RENDERING_NODES[@]}" <<'PY' > "$RUN_ROOT/result-summary.log" 2>&1
import sys
import xml.etree.ElementTree as ET

junit_path = sys.argv[1]
sha = sys.argv[2]
try:
    expected_count = int(sys.argv[3])
except ValueError:
    print(f"FAIL [render-result] EXPECTED_COUNT 非整数：{sys.argv[3]!r}")
    raise SystemExit(1)
expected_nodes = sys.argv[4:]
expected = set(expected_nodes)
try:
    root = ET.parse(junit_path).getroot()
except Exception as exc:
    print(f"FAIL [render-result] 读取 JUnit 失败：{exc}")
    raise SystemExit(1)

cases = list(root.iter("testcase"))
seen = {}
issues = []
passed = failed = errors = skipped = 0
if expected_count != len(expected_nodes):
    issues.append(f"期望节点数漂移：EXPECTED_COUNT={expected_count}，实际声明 {len(expected_nodes)} 个")
if len(expected) != len(expected_nodes):
    issues.append(f"期望节点列表存在重复：共 {len(expected_nodes)} 项，去重后 {len(expected)} 个")
for tc in cases:
    cls = tc.attrib.get("classname", "")
    name = tc.attrib.get("name", "")
    module = cls[:-3] if cls.endswith(".py") else cls.replace(".", "/") + ".py"
    node = f"{module}::{name}"
    failure = tc.find("failure")
    error = tc.find("error")
    skip = tc.find("skipped")
    if failure is not None:
        status = "FAILED"
        failed += 1
        detail = (failure.attrib.get("message") or failure.text or "").strip().splitlines()[:1]
    elif error is not None:
        status = "ERROR"
        errors += 1
        detail = (error.attrib.get("message") or error.text or "").strip().splitlines()[:1]
    elif skip is not None:
        status = "SKIPPED"
        skipped += 1
        detail = [(skip.attrib.get("message") or skip.attrib.get("type") or "skipped").strip()]
    else:
        status = "PASSED"
        passed += 1
        detail = []
    if node in seen:
        issues.append(f"重复节点：{node}")
    seen[node] = status
    suffix = f" ({detail[0]})" if detail else ""
    print(f"  {status:<7} {node}{suffix}  SHA={sha}")

print(
    f"渲染结果：tests={len(cases)} passed={passed} failed={failed} errors={errors} skipped={skipped}"
    f" expected={expected_count} sha={sha}"
)
missing = sorted(expected - set(seen))
extra = sorted(set(seen) - expected)
if len(cases) != expected_count:
    issues.append(f"节点数不符：期望 {expected_count}，实际 {len(cases)}")
if missing:
    issues.append("缺少节点：" + ", ".join(missing))
if extra:
    issues.append("多出节点：" + ", ".join(extra))
for node, status in seen.items():
    if node in expected and status != "PASSED":
        issues.append(f"{node} 为 {status}")

if issues:
    print("FAIL [render-result] " + "；".join(issues))
    if skipped > 0 and failed == 0 and errors == 0 and not missing and not extra:
        print("FAIL [render-env] 真实 Chromium 渲染用例被跳过；skip 不算通过")
        raise SystemExit(2)
    raise SystemExit(1)
if passed != expected_count or len(expected) != expected_count or failed or errors or skipped:
    print(f"FAIL [render-result] {expected_count} 个真实 Chromium 渲染节点必须全部 PASSED 且 skipped=0")
    raise SystemExit(1)
print(f"✓ 渲染验收通过：{passed}/{expected_count} PASSED，failed=0 errors=0 skipped=0，SHA={sha}")
PY
RESULT_RC=$?
set -e

cat "$RUN_ROOT/result-summary.log" | tee -a "$LOG"

if [ "$PYTEST_RC" -eq 0 ] && [ "$RESULT_RC" -eq 0 ]; then
  say "✓ RC6 Chromium 真实渲染验收通过（SHA=${SHA}；tests=${EXPECTED_COUNT} pass=${EXPECTED_COUNT} fail=0 skipped=0；日志=${LOG}）"
  exit 0
fi
say_err "✗ RC6 Chromium 真实渲染验收失败（SHA=${SHA}；pytest_rc=${PYTEST_RC} result_rc=${RESULT_RC}；日志=${LOG}）"
if [ "$PYTEST_RC" -eq 0 ] && [ "$RESULT_RC" -eq 2 ]; then
  exit 2
fi
exit 1
