#!/usr/bin/env bash
# RC6 年度链路与业务契约分层入口。沿用 scripts/test_all.sh 跑 Core、ops/run_core_pytest.sh 跑全量。
#
# 业务层（每组可独立运行；contracts/all 依次跑完 T1–T9，并逐层报失败）：
#   T1 数据源与迁移          T2 采集解析去重项目身份   T3 账单定价缓存
#   T4 语义语言隐私渲染      T5 首屏年报触发           T6 产物生命周期分享访客查看器
#   T7 圈子关系图            T8 Android 连接跨端协议   T9 产品内部端到端
#
# 用法：
#   bash scripts/check_annual_followup.sh check
#       核对入口、渲染脚本的 7 个必需节点与 W14/R3 固定文件，并对每个业务层实际执行 pytest --collect-only（空收集/收集失败算失败）。
#       新测试未合并时明确列出缺失文件并退出非零；不会静默跳过。
#   bash scripts/check_annual_followup.sh T1 ... T9    # 可传任意多个层（如 T1 T9 / t1 t9），逐个执行并汇总失败层；
#                                                       # 也可小写 t1 ... t9；重复层、未知参数、空参数明确退出 2
#   bash scripts/check_annual_followup.sh contracts    # 统一跑 T1–T9（别名 all）
#   bash scripts/check_annual_followup.sh rendering    # 全部 7 个 W11/W12/W24/W26 Chromium 真实渲染节点，skip 不算通过
#   bash scripts/check_annual_followup.sh local        # compileall + T1–T9 + Web/Worker 专项 + Chromium 真实渲染；不跑全量 Core/Android
#   bash scripts/check_annual_followup.sh web|ratchets|android|full   # 旧阶段保留，仅在 daheng 执行
#
# 隔离：每个业务层单独建 run dir，并把 HOME/TMPDIR/XDG_*/PAM_HOME 指进去；pytest 自己的 tmp_path
# 与测试服务器临时端口各自独立，可并行执行不同层而不共用临时 DB、用户数据、日志和环境变量。
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO"
PY="${PY:-$REPO/core/.venv/bin/python}"
LAYER_IDS=(T1 T2 T3 T4 T5 T6 T7 T8 T9)

# W14 的跨端/查看器/Android 网络契约同属本轮统一门禁；未合入时由 check/local 明确报缺，不静默跳过。
# W32 预登记（合并后由 lead 按实际内容核对）：
#   web/test/rc6ReviewFirstScreen.test.ts -> W27 首屏
#   web/test/rc6ReviewShareViewer.test.ts -> W29/W30 分享/查看器
# R3 预登记（当前尚未合入，待 lead 合并后按实际文件确认）：
#   web/test/rc6ReviewR3ShareViewer.test.ts -> T6 分享/访客查看器
#   web/test/rc6ReviewR3FirstScreen.test.ts -> T5 首屏年报触发
WEB_TESTS=(firstScreen annualReportShare annualReportViewerProtocol widgetCards peopleGroups rc6AnnualContract rc6CrossPlatformContract)
SITE_TESTS=(site/test/worker.test.mjs site/test/rc6AnnualContract.test.mjs)
ANDROID_CROSS_TEST=android/app/src/test/java/dev/yoli/pam/net/Rc6NetContractTest.kt

# R2-32：真实 Chromium 入口必须恰好执行这 7 个已验证节点，缺失/多出/漂移均由 check 报错。
RENDER_REQUIRED_NODES=(
  "tests/annual_report/test_billing_contract.py::test_real_html_receipt_chart_accessible_and_chat_share_facts[zh-expected_labels0]"
  "tests/annual_report/test_billing_contract.py::test_real_html_receipt_chart_accessible_and_chat_share_facts[en-expected_labels1]"
  "tests/annual_report/test_billing_contract.py::test_partial_bill_is_explicitly_marked_in_real_render"
  "tests/annual_report/test_localization_contract.py::test_rendered_visible_copy_is_natural_chinese_and_regular_english"
  "tests/annual_report/test_localization_contract.py::test_model_copy_cannot_override_deterministic_numbers_or_project_facts"
  "tests/annual_report/test_rc6_review_language.py::test_w26_chromium_visible_screens_and_poster_svg_keep_quote_literally"
  "tests/annual_report/test_rc6_review_language.py::test_billing_template_consumes_known_subtotal_and_priced_usage_flags"
)

layer_name() {
  case "$1" in
    T1) echo "数据源与迁移" ;;
    T2) echo "采集解析去重项目身份" ;;
    T3) echo "账单定价缓存" ;;
    T4) echo "语义语言隐私实际渲染" ;;
    T5) echo "首屏年报触发" ;;
    T6) echo "产物生命周期分享访客查看器" ;;
    T7) echo "圈子关系图" ;;
    T8) echo "Android 连接跨端协议" ;;
    T9) echo "产品内部端到端" ;;
    *) return 1 ;;
  esac
}

# 设定全局 LAYER_NAME / LAYER_TESTS；路径均相对 core/，与旧入口传给 test_all.sh 的形态一致。
set_layer() {
  LAYER_TESTS=()
  case "$1" in
    T1)
      LAYER_TESTS=(
        tests/annual_report/test_census_guards_v5.py
        tests/annual_report/test_familiar_context_v5.py
        tests/annual_report/test_sqlite_v5.py
        tests/annual_report/test_scan_cache_v5.py
        tests/annual_report/test_census_version_v5.py
        tests/annual_report/test_cursor_source_policy.py
        # W32 预登记：W18 年报读取/缓存数据（合并后由 lead 核对归属）
        # R3 预登记（当前尚未合入，待 lead 合并后按实际归属确认）：W18 年报读取/缓存数据
      ) ;;
    T2)
      LAYER_TESTS=(
        tests/annual_report/test_project_identity_policy.py
        tests/annual_report/test_parsers.py
        tests/annual_report/test_parsers_extra.py
        tests/annual_report/test_claude_v5.py
        tests/annual_report/test_codex_v5.py
        tests/annual_report/test_dsh_antigravity_v5.py
        tests/annual_report/test_gemini_jsonl_v5.py
        tests/annual_report/test_familiar_parser_v5.py
        tests/annual_report/test_projects_v33.py
        tests/annual_report/test_project_naming.py
        tests/annual_report/test_naming_evidence_v5.py
        # R3 预登记（共享候选，待 lead 合并后确认是否保留在 T2）：T2 可与 T1 共用该文件
      ) ;;
    T3)
      LAYER_TESTS=(
        tests/annual_report/test_billing_contract.py
        tests/annual_report/test_pricing.py
        tests/annual_report/test_pricing_v33.py
        tests/annual_report/test_pricing_v5.py
        tests/annual_report/test_percall_v33.py
        tests/annual_report/test_annual_fixes_b3.py
        # W32 预登记：W24 账单
        # R3 预登记（当前尚未合入，待 lead 合并后按实际归属确认）：W24 账单
      ) ;;
    T4)
      LAYER_TESTS=(
        tests/annual_report/test_localization_contract.py
        tests/annual_report/test_semantics_themes_v5.py
        tests/annual_report/test_themes_v33.py
        tests/annual_report/test_themes_english.py
        tests/annual_report/test_angles_v33.py
        tests/annual_report/test_angles_english.py
        tests/annual_report/test_narrative_v33.py
        tests/annual_report/test_narrative_language.py
        tests/annual_report/test_render_v33.py
        tests/annual_report/test_privacy_v33.py
        tests/annual_report/test_privacy_failclosed.py
        tests/test_rc6_privacy_channels.py
        tests/annual_report/test_unnamed_display_v5.py
        # W32 预登记：W25/W26 语言 + W18–W20 隐私（合并后由 lead 核对归属）
        # R3 预登记（当前尚未合入，待 lead 合并后按实际归属确认）：T4 隐私 + 语言
      ) ;;
    T5)
      LAYER_TESTS=(
        tests/test_app_wiring.py
        tests/test_first_screen.py
        tests/test_first_screen_ideas.py
        tests/test_first_screen_doing.py
        tests/test_first_screen_trigger_flow.py
        tests/annual_report/test_confirmed_delivery.py
        # W32 预登记：W27 首屏触发
        # R3 预登记（当前尚未合入，待 lead 合并后按实际归属确认）：T5 首屏触发
      ) ;;
    T6)
      LAYER_TESTS=(
        tests/test_annual_view.py
        tests/test_annual_report_relay_share.py
        tests/test_artifact_shares.py
        tests/test_trash.py
        tests/test_entry_input_limits.py
        tests/test_widget_cards_contract.py
        tests/annual_report/test_inline_preview_v5.py
        tests/annual_report/test_rpc_v33.py
        tests/annual_report/test_rpc_jobs_v5.py
        # W32 预登记：W28/W29 发布分享
        # R3 预登记（当前尚未合入，待 lead 合并后按实际归属确认）：T6 发布分享
      ) ;;
    T7)
      LAYER_TESTS=(
        tests/test_people_graph.py
        tests/test_people_list.py
        tests/test_relationships.py
        tests/test_b17_relationships.py
        # W32 预登记：W31 关系合并/拒绝
        # R3 预登记（当前尚未合入，待 lead 合并后按实际归属确认）：T7 关系图
      ) ;;
    T8)
      LAYER_TESTS=(
        tests/test_conn_protocol.py
        tests/test_noise.py
        tests/test_hello_handshake_matrix.py
        tests/test_device_pairing.py
        tests/test_pair_qr.py
        tests/test_node_routing.py
        tests/test_ingest_android.py
        # R3 预登记（当前尚未合入，待 lead 合并后按实际归属确认）：T8 Android 连接
      ) ;;
    T9)
      LAYER_TESTS=(
        # W32 预登记：W21 E1 核对；门禁自检为本轮新增并实际存在
        # R3 预登记（当前尚未合入，待 lead 合并后按实际归属确认）：T9 产品内部端到端
      ) ;;
    *) return 1 ;;
  esac
  LAYER_NAME="$(layer_name "$1")"
}

normalize_layer() {
  case "$1" in
    t1|T1) echo T1 ;;
    t2|T2) echo T2 ;;
    t3|T3) echo T3 ;;
    t4|T4) echo T4 ;;
    t5|T5) echo T5 ;;
    t6|T6) echo T6 ;;
    t7|T7) echo T7 ;;
    t8|T8) echo T8 ;;
    t9|T9) echo T9 ;;
    *) return 1 ;;
  esac
}

check_static_entrypoints() {
  local file bad=0
  for file in scripts/test_all.sh ops/run_core_pytest.sh ops/ci/check_ratchets.sh web/test/run_all.sh scripts/run_rc6_rendering.sh android/gradlew; do
    if [ ! -x "$file" ]; then
      echo "✗ 入口不可执行：$file" >&2
      bad=1
      continue
    fi
    if ! bash -n "$file"; then
      echo "✗ 入口语法失败：$file" >&2
      bad=1
    fi
  done
  if ! node -e 'const s=require("./web/package.json").scripts; for(const k of ["test","build:zh","build:en"]) if(!s[k]) throw Error(k)'; then
    echo "✗ web/package.json 缺少 test/build:zh/build:en" >&2
    bad=1
  fi
  return "$bad"
}

check_rendering_nodes() {
  local render_script="$REPO/scripts/run_rc6_rendering.sh"
  local output="" node="" node_file="" found=0 bad=0 i j actual_count=0
  local actual_nodes=()
  if [ ! -x "$render_script" ]; then
    echo "✗ 渲染入口不可执行：$render_script" >&2
    return 1
  fi
  if ! output="$(bash "$render_script" --list 2>&1)"; then
    echo "✗ 渲染入口 --list 失败：${output}" >&2
    return 1
  fi
  while IFS= read -r node; do
    [ -n "$node" ] || continue
    actual_nodes[${#actual_nodes[@]}]="$node"
  done <<< "$output"
  actual_count="${#actual_nodes[@]}"
  if [ "$actual_count" -ne "${#RENDER_REQUIRED_NODES[@]}" ]; then
    echo "✗ 渲染入口节点数不符：期望 ${#RENDER_REQUIRED_NODES[@]}，实际 ${actual_count}" >&2
    bad=1
  fi
  for ((i = 0; i < ${#RENDER_REQUIRED_NODES[@]}; i++)); do
    node="${RENDER_REQUIRED_NODES[$i]}"
    found=0
    for ((j = 0; j < actual_count; j++)); do
      if [ "$node" = "${actual_nodes[$j]}" ]; then
        found=1
        break
      fi
    done
    if [ "$found" -ne 1 ]; then
      echo "✗ 渲染入口缺少节点：$node" >&2
      bad=1
    fi
  done
  for ((i = 0; i < actual_count; i++)); do
    node="${actual_nodes[$i]}"
    found=0
    for ((j = 0; j < ${#RENDER_REQUIRED_NODES[@]}; j++)); do
      if [ "$node" = "${RENDER_REQUIRED_NODES[$j]}" ]; then
        found=1
        break
      fi
    done
    if [ "$found" -ne 1 ]; then
      echo "✗ 渲染入口多出未知节点：$node" >&2
      bad=1
    fi
  done
  if ! grep -Eq '^EXPECTED_COUNT="\$\{#RENDERING_NODES\[@\]\}"$' "$render_script"; then
    echo "✗ 渲染入口 EXPECTED_COUNT 必须由 RENDERING_NODES 数量推导，禁止硬编码漂移" >&2
    bad=1
  fi
  for ((i = 0; i < actual_count; i++)); do
    node="${actual_nodes[$i]}"
    case "$node" in
      *::?*) ;;
      *)
        echo "✗ 渲染入口节点格式非法：$node" >&2
        bad=1
        continue
        ;;
    esac
    node_file="${node%%::*}"
    if [ ! -f "$REPO/core/$node_file" ]; then
      echo "✗ 渲染入口节点文件缺失：core/${node_file}（节点 ${node}）" >&2
      bad=1
    fi
  done
  if [ "$bad" -ne 0 ]; then
    return 1
  fi
  echo "✓ 渲染入口节点校验通过：${actual_count}/${#RENDER_REQUIRED_NODES[@]} 个必需节点，EXPECTED_COUNT 动态推导"
  return 0
}

check_cross_end_files() {
  local name file bad=0
  for name in "${WEB_TESTS[@]}"; do
    file="web/test/${name}.test.ts"
    if [ ! -f "$file" ]; then
      echo "✗ 缺跨端/查看器测试：$file" >&2
      bad=1
    fi
  done
  for file in "${SITE_TESTS[@]}" "$ANDROID_CROSS_TEST"; do
    if [ ! -f "$file" ]; then
      echo "✗ 缺跨端/查看器测试：$file" >&2
      bad=1
    fi
  done
  return "$bad"
}

# 在独立 run dir 里执行命令：HOME/TMPDIR/XDG/PAM_HOME 全隔离，调用结束即清理。
# 测试若起本地服务使用 OS 分配的临时端口，不共享固定端口。
with_run_env() {  # with_run_env <run_root> <command...>
  local run_root="$1"; shift
  mkdir -p "$run_root/home" "$run_root/tmp" "$run_root/xdg-config" "$run_root/xdg-data" "$run_root/xdg-cache" "$run_root/pam"
  (
    export HOME="$run_root/home"
    export TMPDIR="$run_root/tmp"
    export XDG_CONFIG_HOME="$run_root/xdg-config"
    export XDG_DATA_HOME="$run_root/xdg-data"
    export XDG_CACHE_HOME="$run_root/xdg-cache"
    export PAM_HOME="$run_root/pam"
    export PAM_RC6_RUN_ROOT="$run_root"
    cd "$REPO"
    exec "$@"
  )
}

validate_layer_file_bodies() {
  local layer="$1" file file_bad=""
  set_layer "$layer" || return 2
  for file in "${LAYER_TESTS[@]}"; do
    if ! grep -Eq '^[[:space:]]*(async[[:space:]]+)?def[[:space:]]+test_' "$REPO/core/$file"; then
      file_bad="${file_bad} 空文件:${file}"
    fi
  done
  if [ -n "$file_bad" ]; then
    echo "✗ 业务层 ${layer}（${LAYER_NAME}）存在未执行的正式回归：${file_bad}" >&2
    return 1
  fi
  return 0
}

validate_layer_collection() {
  local layer="$1" run_root="$2" log="$3" file count failed=""
  mkdir -p "$run_root/home" "$run_root/tmp" "$run_root/xdg-config" "$run_root/xdg-data" "$run_root/xdg-cache" "$run_root/pam"
  if ! (
    export HOME="$run_root/home" TMPDIR="$run_root/tmp"
    export XDG_CONFIG_HOME="$run_root/xdg-config" XDG_DATA_HOME="$run_root/xdg-data" XDG_CACHE_HOME="$run_root/xdg-cache"
    export PAM_HOME="$run_root/pam" PAM_RC6_RUN_ROOT="$run_root"
    cd "$REPO/core" || exit 2
    PYTHONPATH="$REPO/core/src${PYTHONPATH:+:$PYTHONPATH}" "$PY" -m pytest -q -p no:cacheprovider -o addopts='' --collect-only "${LAYER_TESTS[@]}"
  ) >"$log" 2>&1; then
    echo "✗ 业务层 ${layer}（${LAYER_NAME}）pytest --collect-only 失败；日志：$log" >&2
    tail -20 "$log" | sed 's/^/    /' >&2
    return 1
  fi
  for file in "${LAYER_TESTS[@]}"; do
    count="$(grep -c "^$file::" "$log" 2>/dev/null || true)"
    if [ "${count:-0}" -eq 0 ]; then failed="${failed} $file"; fi
  done
  if [ -n "$failed" ]; then
    echo "✗ 业务层 ${layer}（${LAYER_NAME}）以下登记文件实际收集为零：${failed}" >&2
    return 1
  fi
  return 0
}

run_layer() {
  local layer="$1"
  set_layer "$layer" || { echo "✗ 未知业务层：$layer" >&2; return 2; }
  local file missing=""
  for file in "${LAYER_TESTS[@]}"; do
    [ -f "$REPO/core/$file" ] || missing="${missing} core/${file}"
  done
  if [ -n "$missing" ]; then
    echo "✗ 业务层 ${layer}（${LAYER_NAME}）缺测试文件：${missing}" >&2
    return 1
  fi
  if ! validate_layer_file_bodies "$layer"; then
    return 1
  fi
  local run_root rc=0 rlog skip_bad
  run_root="$(mktemp -d "${TMPDIR:-/tmp}/pam-rc6-${layer}-XXXXXX")" || return 2
  rlog="$run_root/run.log"
  if command -v "$PY" >/dev/null 2>&1 && ! validate_layer_collection "$layer" "$run_root" "$run_root/precollect.log"; then
    rc=1
  fi
  local jxml="$run_root/junit.xml"
  if [ "$rc" -eq 0 ] && ! with_run_env "$run_root" env ULIMIT_N=8192 JOBS="${RC6_JOBS:-2}" bash "$REPO/scripts/test_all.sh" core "${LAYER_TESTS[@]}" "--junitxml=$jxml" >"$rlog" 2>&1; then
    rc=1
  fi
  if [ -f "$rlog" ]; then cat "$rlog"; fi
  if [ "$rc" -eq 0 ] && command -v "$PY" >/dev/null 2>&1; then
    local jbad=""
    if ! jbad="$("$PY" "$REPO/scripts/check_junit_file_pass.py" "$jxml" "${LAYER_TESTS[@]}" 2>&1)"; then
      echo "✗ 业务层 ${layer}（${LAYER_NAME}）JUnit 文件级通过校验失败：${jbad}" >&2
      rc=1
    fi
  fi
  if [ "$rc" -ne 0 ] && [ -f "$rlog" ]; then
    tail -20 "$rlog" | sed 's/^/    /' >&2
  fi
  rm -rf "$run_root"
  if [ "$rc" -eq 0 ]; then
    echo "✓ 业务层 ${layer}（${LAYER_NAME}）通过"
  else
    echo "✗ 业务层 ${layer}（${LAYER_NAME}）失败（rc=${rc}）" >&2
  fi
  return "$rc"
}

run_all_layers() {
  local layer failed="" passed=0
  for layer in "${LAYER_IDS[@]}"; do
    if run_layer "$layer"; then
      passed=$((passed + 1))
    else
      failed="${failed} ${layer}"
    fi
  done
  if [ -n "$failed" ]; then
    echo "✗ RC6 业务契约失败层：${failed# }" >&2
    return 1
  fi
  echo "✓ RC6 业务契约 T1–T9 全部通过（${passed} 层）"
}

run_selected_layers() {
  local layer failed="" passed=0
  for layer in "$@"; do
    if run_layer "$layer"; then
      passed=$((passed + 1))
    else
      failed="${failed} ${layer}"
    fi
  done
  if [ -n "$failed" ]; then
    echo "✗ RC6 指定业务层失败层：${failed# }" >&2
    return 1
  fi
  echo "✓ RC6 指定业务层全部通过（${passed} 层：$*）"
}

run_site_tests() {
  bash "$REPO/web/test/run_all.sh" --group site "${SITE_TESTS[@]}"
}

require_core_files() {
  local layer file missing=0
  for layer in "${LAYER_IDS[@]}"; do
    set_layer "$layer"
    for file in "${LAYER_TESTS[@]}"; do
      if [ ! -f "$REPO/core/$file" ]; then
        echo "✗ 业务层 ${layer}（${LAYER_NAME}）缺测试文件：core/${file}" >&2
        missing=1
      fi
    done
  done
  return "$missing"
}

collect_layer() {
  local layer="$1"
  set_layer "$layer" || { echo "✗ 未知业务层：$layer" >&2; return 2; }
  local file missing=""
  for file in "${LAYER_TESTS[@]}"; do
    [ -f "$REPO/core/$file" ] || missing="${missing} core/${file}"
  done
  if [ -n "$missing" ]; then
    echo "✗ 业务层 ${layer}（${LAYER_NAME}）缺失测试文件，pytest --collect-only 失败：${missing}" >&2
    return 1
  fi
  if ! validate_layer_file_bodies "$layer"; then
    return 1
  fi
  local run_root log rc=0 count
  run_root="$(mktemp -d "${TMPDIR:-/tmp}/pam-rc6-collect-${layer}-XXXXXX")" || return 2
  log="$run_root/collect.log"
  mkdir -p "$run_root/home" "$run_root/tmp" "$run_root/xdg-config" "$run_root/xdg-data" "$run_root/xdg-cache" "$run_root/pam"
  if ! (
    export HOME="$run_root/home" TMPDIR="$run_root/tmp"
    export XDG_CONFIG_HOME="$run_root/xdg-config" XDG_DATA_HOME="$run_root/xdg-data" XDG_CACHE_HOME="$run_root/xdg-cache"
    export PAM_HOME="$run_root/pam" PAM_RC6_RUN_ROOT="$run_root"
    cd "$REPO/core" || exit 2
    PYTHONPATH="$REPO/core/src${PYTHONPATH:+:$PYTHONPATH}" "$PY" -m pytest -q -p no:cacheprovider -o addopts='' --collect-only "${LAYER_TESTS[@]}"
  ) >"$log" 2>&1; then
    rc=1
  fi
  count="$(awk '/::/ {n++} END {print n+0}' "$log")"
  if [ "$rc" -eq 0 ] && [ "$count" -eq 0 ]; then
    echo "✗ 业务层 ${layer}（${LAYER_NAME}）pytest --collect-only 收集为空" >&2
    rc=1
  fi
  if [ "$rc" -eq 0 ]; then
    local zfile zcount zbad=""
    for zfile in "${LAYER_TESTS[@]}"; do
      zcount="$(grep -c "^$zfile::" "$log" 2>/dev/null || true)"
      if [ "${zcount:-0}" -eq 0 ]; then zbad="${zbad} $zfile"; fi
    done
    if [ -n "$zbad" ]; then
      echo "✗ 业务层 ${layer}（${LAYER_NAME}）以下登记文件实际收集为零：${zbad}" >&2
      rc=1
    fi
  fi
  if [ "$rc" -ne 0 ]; then
    echo "✗ 业务层 ${layer}（${LAYER_NAME}）pytest --collect-only 失败；日志：$log" >&2
    tail -20 "$log" | sed 's/^/    /' >&2
    return "$rc"
  fi
  COLLECT_TOTAL=$((COLLECT_TOTAL + count))
  echo "✓ 业务层 ${layer}（${LAYER_NAME}）pytest --collect-only：${count} 条"
  rm -rf "$run_root"
  return 0
}

collect_all_layers() {
  local layer failed="" passed=0
  COLLECT_TOTAL=0
  for layer in "${LAYER_IDS[@]}"; do
    if collect_layer "$layer"; then
      passed=$((passed + 1))
    else
      failed="${failed} ${layer}"
    fi
  done
  if [ -n "$failed" ]; then
    echo "✗ check 收集失败层：${failed# }" >&2
    return 1
  fi
  echo "✓ check 通过：T1–T9 共 ${passed} 层，pytest --collect-only 收集 ${COLLECT_TOTAL} 条（未运行测试）。"
}

compile_core() {
  if ! "$PY" -m compileall -q "$REPO/core/src/pam"; then
    echo "✗ Python compileall 失败（core/src/pam）" >&2
    return 1
  fi
  echo "✓ Python compileall（core/src/pam）"
}

if [ "$#" -eq 0 ]; then
  phase="check"
else
  phase="$1"
fi

# 多参数只接受 T1…T9（大小写均可）；先完整校验再执行，任何未知/空/重复参数都在启动测试前进
# 退出 2，绝不静默忽略后面的参数。其他阶段名只接受单参数。
if [ "$#" -gt 1 ]; then
  SELECTED_LAYERS=()
  SEEN_LAYERS=" "
  for arg in "$@"; do
    if [ -z "$arg" ]; then
      echo "✗ 业务层参数不能为空（支持 T1…T9 的任意多个参数）" >&2
      exit 2
    fi
    if ! layer="$(normalize_layer "$arg")"; then
      echo "✗ 未知参数或业务层：${arg}（多参数仅支持 T1…T9；check/local/rendering 等阶段只接受单个参数）" >&2
      exit 2
    fi
    case "$SEEN_LAYERS" in
      *" ${layer} "*)
        echo "✗ 重复业务层参数：${arg} -> ${layer}" >&2
        exit 2 ;;
    esac
    SEEN_LAYERS="${SEEN_LAYERS}${layer} "
    SELECTED_LAYERS[${#SELECTED_LAYERS[@]}]="$layer"
  done
  run_selected_layers "${SELECTED_LAYERS[@]}"
  exit $?
fi

case "$phase" in
  "")
    echo "✗ 参数不能为空；请选择 check / local / T1…T9 / contracts / rendering / web / ratchets / android / full" >&2
    exit 2 ;;
  check)
    entry_rc=0
    check_static_entrypoints || entry_rc=$?
    check_cross_end_files || entry_rc=$?
    render_rc=0
    check_rendering_nodes || render_rc=$?
    collect_rc=0
    collect_all_layers || collect_rc=$?
    if [ "$entry_rc" -ne 0 ] || [ "$render_rc" -ne 0 ] || [ "$collect_rc" -ne 0 ]; then
      echo "✗ check 未通过：入口/W14/R3 固定文件=${entry_rc}，渲染节点=${render_rc}，Core collect-only=${collect_rc}" >&2
      exit 1
    fi
    exit 0 ;;
  local)
    compile_core
    require_core_files
    check_cross_end_files
    run_all_layers
    if ! bash "$REPO/web/test/run_all.sh" "${WEB_TESTS[@]}"; then
      echo "✗ 业务层 Web 专项（T5/T6/T7/T8）失败" >&2
      exit 1
    fi
    if ! run_site_tests; then
      echo "✗ 业务层站点 Worker/年报查看器（T6）失败" >&2
      exit 1
    fi
    if ! bash "$REPO/scripts/run_rc6_rendering.sh"; then
      echo "✗ Chromium 真实渲染验收失败" >&2
      exit 1
    fi
    echo "✓ local 定向验证完成：compileall + T1–T9 + Web 专项 + Worker/查看器 + Chromium 真实渲染（未跑全量 Core/Android）"
    exit 0 ;;
  t[1-9]|T[1-9])
    layer="$(normalize_layer "$phase")"
    run_layer "$layer"
    exit $? ;;
  rendering|render|chromium)
    bash "$REPO/scripts/run_rc6_rendering.sh"
    exit $? ;;
  contracts|all)
    run_all_layers
    exit $? ;;
  web|ratchets|android|full)
    [[ $(hostname -s) == daheng ]] || { echo "${phase} 仅在 daheng 运行" >&2; exit 2; } ;;
  *)
    echo '请选择 check / local / T1…T9（可任意多个，如 T1 T9）/ contracts / rendering / web / ratchets / android / full' >&2
    exit 2 ;;
esac

case "$phase" in
  web)
    npm --prefix web test
    run_site_tests
    VITE_GROUP=0 npm --prefix web run build:zh
    VITE_GROUP=0 npm --prefix web run build:en ;;
  ratchets) bash ops/ci/check_ratchets.sh ;;
  android)
    stamp=$(git log -1 --format=%ct)
    export JAVA_HOME="$HOME/android-build/jdk-21" ANDROID_HOME="$HOME/android-build/sdk" GRADLE_USER_HOME="$HOME/android-build/gradle-home"
    export ANDROID_SDK_ROOT="$ANDROID_HOME" PATH="$JAVA_HOME/bin:$PATH"
    cd android
    ./gradlew --console=plain :app:testCnDebugUnitTest -PpamBuild="$(((stamp - 1767225600) / 60))" ;;
  full) ULIMIT_N=8192 bash ops/run_core_pytest.sh --full --jobs 12 ;;
esac
