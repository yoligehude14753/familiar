#!/bin/bash
# Familiar「用自己的机器当 Core」引擎检测（detect_engines.sh）测试
# 怎么跑：bash e2e/own_machine/test_detect.sh
#   KEEP=1 ...              保留临时目录（看日志/假命令）
# 各用例独立、隔离临时目录、trap 清理。detect_engines.sh 未合入时全量 SKIP，
# 但每个用例的 mock 端点自检仍会跑，合入后 merge own-machine-detect 分支再重跑。
#
# 依赖：python3、lsof、bash。不需要 node/uv/中继。
#
# 要测的情况：
#   1. 非 Strata 引擎在运行：假 ss 输出 vllm 进程在 8000；mock /v1/models → mistral-7b。
#      期望 kind=vllm, state=running。
#   2. systemd 单元停着：假 ss 无 Strata 进程；假 systemctl list-units 输出
#      pam-strata.service inactive。期望 kind=strata, state=stopped,
#      start_cmd 包含 systemctl。
#   3. Ollama 格式：假 ss 输出 ollama 在 11434；mock /api/tags → llama3:8b。
#      期望 kind=ollama, state=running, models=["llama3:8b"]。
#   4. 最小环境：PATH 里没有 ss、systemctl、docker、nvidia-smi，脚本仍正常输出 JSON
#      （不报错）。期望合法 JSON（kind/state 等字段可为 null）。
#   5. 停着的 docker 容器：假 docker ps -a 给已退出的 ollama 容器（Ports 空），inspect 的
#      PortBindings 11434→18300。期望 kind=ollama, state=stopped, start_cmd 含 docker start,
#      base_url=http://127.0.0.1:18300/v1。
#   6–16. A 情况（引擎 + 本机权重，规格见共享笔记 detect-local-weights-spec.md）：
#      模型以本机权重为准（HF 缓存 / --model 目录 / Ollama manifests），配了但没下载的不算；
#      多个模型 needs_choice=true、不替用户挑；资源按所选模型 size×AUTO_START_MEM_FACTOR 比空闲显存/内存；
#      没引擎或没权重时顶层 guide 给引导；已有引擎在跑时停着的不自动启动。

set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DETECT_SCRIPT="$ROOT/core/scripts/detect_engines.sh"

TMP="$(mktemp -d)"
PIDS=()
RESULTS=()
SKIP_REASONS=()
EXIT_CODE=0

_cleanup() {
  for pid in "${PIDS[@]:-}"; do
    kill "$pid" 2>/dev/null || true
  done
  if [[ -n "${KEEP:-}" ]]; then
    echo "日志目录：$TMP"
  else
    rm -rf "$TMP"
  fi
}
trap _cleanup EXIT

_pass() { echo "  ✓ $1"; RESULTS+=("✓ $1"); }
_fail() { echo "  ✗ $1"; RESULTS+=("✗ $1"); EXIT_CODE=1; }
_skip() { echo "  ⊘ SKIP $1  （原因：$2）"; RESULTS+=("⊘ SKIP $1"); SKIP_REASONS+=("$2"); }

echo "════════════════════════════════════════════════════════════"
echo " Familiar own-machine 引擎检测 E2E"
echo "════════════════════════════════════════════════════════════"
echo

if [[ -x "$DETECT_SCRIPT" ]]; then
  echo "detect_engines.sh: ${DETECT_SCRIPT}（已就绪）"
else
  echo "detect_engines.sh: 未找到（${DETECT_SCRIPT}）→ detect 用例将 SKIP，等 own-machine-detect 分支合入后重跑"
fi
echo

# ── mock 端点（OpenAI/Ollama 兼容）────────────────────────────────────────────
# 用法: start_mock <mode:openai|ollama> <port> <logfile>
# 返回: 0（PID 追加到 PIDS 数组）；端口被占返回 1
start_mock() {
  local mode="$1" port="$2" logf="$3"
  if lsof -tiTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "skip" >&2
    return 1
  fi
  python3 -I "$TMP/mock_server.py" "$mode" "$port" >"$logf" 2>&1 &
  PIDS+=($!)
}

# ── 假命令生成 ────────────────────────────────────────────────────────────────
# make_fake_ss <dir> <canned...>：假 ss 忽略参数，输出给定内容
make_fake_ss() {
  local dir="$1"; shift
  cat > "$dir/ss" <<'EOF'
#!/bin/bash
# 假 ss：忽略所有参数，输出预设的监听进程表
EOF
  printf '%s\n' "$@" >> "$dir/ss"
  chmod +x "$dir/ss"
}

# make_fake_systemctl <dir> <has_strata:0|1>
#   list-units / list-unit-files：输出单元列表（has_strata=1 时含 pam-strata.service inactive）
#   is-active / is-enabled：inactive / disabled
#   status：含 Active: inactive 的状态块（has_strata=1）或 Unit not found（has_strata=0）
make_fake_systemctl() {
  local dir="$1" has_strata="$2"
  cat > "$dir/systemctl" <<EOF
#!/bin/bash
# 假 systemctl：根据子命令返回预设结果
args="\$*"
case "\$args" in
  *list-units*|*list-unit-files*)
    echo "UNIT                       LOAD   ACTIVE   SUB     DESCRIPTION"
EOF
  if [[ "$has_strata" == "1" ]]; then
    cat >> "$dir/systemctl" <<'EOF'
    echo "pam-strata.service          loaded inactive dead    Familiar Strata core"
EOF
  fi
  cat >> "$dir/systemctl" <<'EOF'
    ;;
  *is-active*)
    echo "inactive"
    ;;
  *is-enabled*)
    echo "disabled"
    ;;
  *status*)
EOF
  if [[ "$has_strata" == "1" ]]; then
    cat >> "$dir/systemctl" <<'EOF'
    echo "● pam-strata.service - Familiar Strata core"
    echo "   Loaded: loaded"
    echo "   Active: inactive (dead)"
EOF
  else
    cat >> "$dir/systemctl" <<'EOF'
    echo "Unit pam-strata.service could not be found."
    exit 4
EOF
  fi
  cat >> "$dir/systemctl" <<'EOF'
    ;;
  *)
    exit 0
    ;;
esac
EOF
  chmod +x "$dir/systemctl"
}

# ── 从输出文本抽第一个 JSON 对象 ─────────────────────────────────────────────
extract_json() {
  python3 - "$1" <<'PY'
import sys, json
raw = open(sys.argv[1]).read()
i = raw.find("{")
if i < 0:
    sys.exit("no json object found")
obj, _ = json.JSONDecoder().raw_decode(raw[i:])
print(json.dumps(obj, ensure_ascii=False))
PY
}

# ── 等待 mock 端点就绪 ────────────────────────────────────────────────────────
wait_mock() {
  local port="$1" path="$2"
  for i in $(seq 30); do
    if curl -sf -m 2 "http://127.0.0.1:${port}${path}" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.3
  done
  return 1
}

# ═════════════════════════════════════════════════════════════════════════════
# 用例 1：非 Strata 引擎（vLLM）在运行
# ═════════════════════════════════════════════════════════════════════════════
test_vllm_running() {
  echo "── 1. 非 Strata 引擎在运行（vLLM @ 8000）"
  local d="$TMP/case1"; mkdir -p "$d/fake_bin"
  local SAVED_PATH="$PATH"
  trap "export PATH=\"$SAVED_PATH\"" RETURN
  export PATH="$d/fake_bin:$SAVED_PATH"

  make_fake_ss "$d/fake_bin" \
    "Netid State  Recv-Q Send-Q Local Address:Port  Peer Address:Port Process" \
    "tcp   LISTEN 0      128    127.0.0.1:8000      0.0.0.0:*         users:((\"vllm\",pid=1234,fd=5))"
  make_fake_systemctl "$d/fake_bin" 0

  local logf="$TMP/case1_mock.log"
  if ! start_mock openai 8000 "$logf" 2>/dev/null; then
    _skip "vLLM 用例" "8000 端口已被占用（可能有真实 vLLM 在跑）"
    return
  fi
  if ! wait_mock 8000 "/v1/models"; then
    _fail "mock /v1/models 端点未就绪（见 ${logf}）"
    return
  fi
  _pass "mock /v1/models 就绪"

  if [[ ! -x "$DETECT_SCRIPT" ]]; then
    _skip "vLLM detect：kind=vllm, state=running" "detect_engines.sh 未合入（own-machine-detect 分支）"
    return
  fi

  local out="$TMP/case1_detect.out"
  if ! bash "$DETECT_SCRIPT" >"$out" 2>&1; then
    _fail "vLLM detect 退出非零（见 ${out}）"
    return
  fi
  local json
  json="$(extract_json "$out")" || { _fail "vLLM detect 输出无 JSON（见 ${out}）"; return; }
  echo "  detect 输出: $json"
  python3 -c '
import sys, json
o = json.loads(sys.argv[1])
engines = o.get("engines", [])
vllm = [e for e in engines if e.get("kind") == "vllm"]
ok = len(vllm) > 0 and vllm[0].get("state") == "running"
sys.exit(0 if ok else 1)
' "$json" \
    && _pass "kind=vllm, state=running" \
    || _fail "vLLM detect 期望 engines 含 kind=vllm/state=running，实际: $json"
}

# ═════════════════════════════════════════════════════════════════════════════
# 用例 2：systemd 单元停着（Strata）
# ═════════════════════════════════════════════════════════════════════════════
test_strata_stopped() {
  echo "── 2. systemd 单元停着（pam-strata.service inactive）"
  local d="$TMP/case2"; mkdir -p "$d/fake_bin"
  local SAVED_PATH="$PATH"
  trap "export PATH=\"$SAVED_PATH\"" RETURN
  export PATH="$d/fake_bin:$SAVED_PATH"

  # 假 ss：无任何监听进程（Strata 没跑）
  make_fake_ss "$d/fake_bin" \
    "Netid State  Recv-Q Send-Q Local Address:Port  Peer Address:Port Process"
  make_fake_systemctl "$d/fake_bin" 1   # 含 pam-strata.service inactive

  if [[ ! -x "$DETECT_SCRIPT" ]]; then
    _skip "Strata detect：kind=strata, state=stopped" "detect_engines.sh 未合入（own-machine-detect 分支）"
    return
  fi

  local out="$TMP/case2_detect.out"
  if ! bash "$DETECT_SCRIPT" >"$out" 2>&1; then
    _fail "Strata detect 退出非零（见 ${out}）"
    return
  fi
  local json
  json="$(extract_json "$out")" || { _fail "Strata detect 输出无 JSON（见 ${out}）"; return; }
  echo "  detect 输出: $json"
  python3 -c '
import sys, json
o = json.loads(sys.argv[1])
engines = o.get("engines", [])
strata = [e for e in engines if e.get("kind") == "strata"]
ok = (len(strata) > 0 and strata[0].get("state") == "stopped"
      and "systemctl" in str(strata[0].get("start_cmd", "")))
sys.exit(0 if ok else 1)
' "$json" \
    && _pass "kind=strata, state=stopped, start_cmd 含 systemctl" \
    || _fail "Strata detect 期望 engines 含 kind=strata/state=stopped/start_cmd 含 systemctl，实际: $json"
}

# ═════════════════════════════════════════════════════════════════════════════
# 用例 3：Ollama 在运行
# ═════════════════════════════════════════════════════════════════════════════
test_ollama_running() {
  echo "── 3. Ollama 在运行（@ 11434）"
  local d="$TMP/case3"; mkdir -p "$d/fake_bin"
  local SAVED_PATH="$PATH"
  trap "export PATH=\"$SAVED_PATH\"" RETURN
  export PATH="$d/fake_bin:$SAVED_PATH"

  make_fake_ss "$d/fake_bin" \
    "Netid State  Recv-Q Send-Q Local Address:Port  Peer Address:Port Process" \
    "tcp   LISTEN 0      128    127.0.0.1:11434     0.0.0.0:*         users:((\"ollama\",pid=1234,fd=5))"
  make_fake_systemctl "$d/fake_bin" 0

  local logf="$TMP/case3_mock.log"
  if ! start_mock ollama 11434 "$logf" 2>/dev/null; then
    _skip "Ollama 用例" "11434 端口已被占用（可能有真实 Ollama 在跑）"
    return
  fi
  if ! wait_mock 11434 "/api/tags"; then
    _fail "mock /api/tags 端点未就绪（见 ${logf}）"
    return
  fi
  _pass "mock /api/tags 就绪"

  if [[ ! -x "$DETECT_SCRIPT" ]]; then
    _skip "Ollama detect：kind=ollama, state=running, models=[llama3:8b]" "detect_engines.sh 未合入（own-machine-detect 分支）"
    return
  fi

  local out="$TMP/case3_detect.out"
  if ! bash "$DETECT_SCRIPT" >"$out" 2>&1; then
    _fail "Ollama detect 退出非零（见 ${out}）"
    return
  fi
  local json
  json="$(extract_json "$out")" || { _fail "Ollama detect 输出无 JSON（见 ${out}）"; return; }
  echo "  detect 输出: $json"
  python3 -c '
import sys, json
o = json.loads(sys.argv[1])
engines = o.get("engines", [])
ollama = [e for e in engines if e.get("kind") == "ollama"]
ok = (len(ollama) > 0 and ollama[0].get("state") == "running"
      and "llama3:8b" in ollama[0].get("models", []))
sys.exit(0 if ok else 1)
' "$json" \
    && _pass "kind=ollama, state=running, models=[llama3:8b]" \
    || _fail "Ollama detect 期望 engines 含 kind=ollama/state=running/models 含 llama3:8b，实际: $json"
}

# ═════════════════════════════════════════════════════════════════════════════
# 用例 4：最小环境（PATH 里没有 ss/systemctl/docker/nvidia-smi）
# ═════════════════════════════════════════════════════════════════════════════
test_minimal_env() {
  echo "── 4. 最小环境（PATH 里无 ss/systemctl/docker/nvidia-smi）"
  local d="$TMP/case4"; mkdir -p "$d/minimal_bin"
  local SAVED_PATH="$PATH"
  trap "export PATH=\"$SAVED_PATH\"" RETURN

  # 只保留 bash、python3、curl（软链到系统命令）
  ln -sf "$(which bash)" "$d/minimal_bin/bash"
  ln -sf "$(which python3)" "$d/minimal_bin/python3"
  ln -sf "$(which curl)" "$d/minimal_bin/curl" 2>/dev/null || true
  export PATH="$d/minimal_bin"

  if [[ ! -x "$DETECT_SCRIPT" ]]; then
    _skip "最小环境 detect：输出合法 JSON" "detect_engines.sh 未合入（own-machine-detect 分支）"
    return
  fi

  local out="$TMP/case4_detect.out"
  if ! bash "$DETECT_SCRIPT" >"$out" 2>&1; then
    _fail "最小环境 detect 退出非零（见 ${out}）"
    return
  fi
  local json
  json="$(extract_json "$out")" || { _fail "最小环境 detect 输出无 JSON（见 ${out}）"; return; }
  echo "  detect 输出: $json"
  # 只要能解析成 JSON 就算过
  python3 -c 'import sys,json; json.loads(sys.argv[1])' "$json" \
    && _pass "最小环境输出合法 JSON" \
    || _fail "最小环境 detect 输出无效 JSON: $json"
}

# ═════════════════════════════════════════════════════════════════════════════
# 用例 5：停着的 docker 容器（ollama），Ports 为空，宿主端口靠 inspect 的 PortBindings
# ═════════════════════════════════════════════════════════════════════════════
test_docker_stopped() {
  echo "── 5. 停着的 docker 容器（ollama，PortBindings 11434→18300）"
  local d="$TMP/case5"; mkdir -p "$d/fake_bin"
  local SAVED_PATH="$PATH"
  trap "export PATH=\"$SAVED_PATH\"" RETURN
  export PATH="$d/fake_bin:$SAVED_PATH"

  make_fake_ss "$d/fake_bin" \
    "Netid State  Recv-Q Send-Q Local Address:Port  Peer Address:Port Process"
  make_fake_systemctl "$d/fake_bin" 0
  # 假 docker：ps -a 给一个已退出的 ollama 容器（Ports 空），inspect 给 PortBindings
  cat > "$d/fake_bin/docker" <<'EOF'
#!/bin/bash
case "$1" in
  ps)
    echo '{"Command":"\"/bin/ollama serve\"","ID":"abc123","Image":"ollama/ollama:latest","Names":"my-ollama","Ports":"","State":"exited","Status":"Exited (0) 2 hours ago"}'
    ;;
  inspect)
    echo '{"11434/tcp":[{"HostIp":"","HostPort":"18300"}]}'
    ;;
  *) exit 0 ;;
esac
EOF
  chmod +x "$d/fake_bin/docker"

  if [[ ! -x "$DETECT_SCRIPT" ]]; then
    _skip "docker detect：kind=ollama, state=stopped" "detect_engines.sh 未合入（own-machine-detect 分支）"
    return
  fi

  local out="$TMP/case5_detect.out"
  if ! bash "$DETECT_SCRIPT" >"$out" 2>&1; then
    _fail "docker detect 退出非零（见 ${out}）"
    return
  fi
  local json
  json="$(extract_json "$out")" || { _fail "docker detect 输出无 JSON（见 ${out}）"; return; }
  echo "  detect 输出: $json"
  python3 -c '
import sys, json
o = json.loads(sys.argv[1])
ol = [e for e in o.get("engines", []) if e.get("kind") == "ollama"]
ok = (len(ol) == 1 and ol[0].get("state") == "stopped"
      and "docker start" in str(ol[0].get("start_cmd", ""))
      and ol[0].get("base_url") == "http://127.0.0.1:18300/v1"
      and ol[0].get("models") == [])
sys.exit(0 if ok else 1)
' "$json" \
    && _pass "kind=ollama, state=stopped, start_cmd 含 docker start, base_url=http://127.0.0.1:18300/v1" \
    || _fail "docker detect 期望 ollama/stopped/docker start/base_url=http://127.0.0.1:18300/v1，实际: $json"
}

# ═════════════════════════════════════════════════════════════════════════════
# 用例 6–16：A 情况（引擎 + 本机权重）——模型以本机权重为准、多个让用户选、资源按模型大小算
#   规格：共享笔记 detect-local-weights-spec.md。HOME 指到临时目录，权重用稀疏文件造（不占磁盘）。
#   detect 还没输出 local_models 时整组 SKIP。
# ═════════════════════════════════════════════════════════════════════════════

# make_fake_unit_systemctl <dir> <unit> <ExecStart 命令行>
#   list-units/list-unit-files 列出该单元，is-active 返回 inactive，show -p ExecStart --value 返回命令行
make_fake_unit_systemctl() {
  local dir="$1" unit="$2" exec="$3"
  cat > "$dir/systemctl" <<EOF
#!/bin/bash
args="\$*"
case "\$args" in
  *list-units*|*list-unit-files*) echo "$unit loaded inactive dead inference server" ;;
  *is-active*) echo inactive; exit 3 ;;
  *is-enabled*) echo disabled ;;
  *show*-p\ ExecStart*--value*) echo "$exec" ;;
  *show*--value*) echo "" ;;
  *cat*) printf '[Service]\nExecStart=%s\n' "$exec" ;;
esac
exit 0
EOF
  chmod +x "$dir/systemctl"
}

# make_fake_nvidia_smi <dir> <free MiB> [total MiB]：detect 查 index,name,memory.total,memory.free 四列
make_fake_nvidia_smi() {
  local dir="$1" free="$2" total="${3:-81920}"
  cat > "$dir/nvidia-smi" <<EOF
#!/bin/bash
case "\$*" in
  *--query-gpu=*) echo "0, NVIDIA A100-SXM4-80GB, $total, $free" ;;
  *) echo "NVIDIA-SMI 550.54  Driver Version: 550.54" ;;
esac
EOF
  chmod +x "$dir/nvidia-smi"
}

# mk_sparse <文件> <GiB>：稀疏文件，stat 长度是 GiB×1024³，不占磁盘
mk_sparse() {
  mkdir -p "$(dirname "$1")"
  python3 -c 'import sys; f=open(sys.argv[1],"wb"); f.truncate(int(float(sys.argv[2])*1024**3)); f.close()' "$1" "$2"
}

# mk_hf <HOME> <org/name> <GiB>：HF 缓存格式（snapshot 里的权重是指向 blobs 的符号链接）
mk_hf() {
  local repo="$1/.cache/huggingface/hub/models--${2//\//--}"
  mkdir -p "$repo/snapshots/abc123" "$repo/blobs"
  echo '{"architectures":["Qwen3ForCausalLM"]}' > "$repo/snapshots/abc123/config.json"
  mk_sparse "$repo/blobs/sha256-weights" "$3"
  ln -sf ../../blobs/sha256-weights "$repo/snapshots/abc123/model.safetensors"
}

# mk_hf_dir <目录> <GiB>：普通目录格式（--model /path/to/dir）
mk_hf_dir() {
  mkdir -p "$1"
  echo '{"architectures":["Qwen3ForCausalLM"]}' > "$1/config.json"
  mk_sparse "$1/model-00001-of-00001.safetensors" "$2"
}

# mk_ollama <HOME> <ns> <name> <tag> <bytes>：Ollama manifest（size 取 layers[].size 之和）
mk_ollama() {
  local m="$1/.ollama/models/manifests/registry.ollama.ai/$2/$3"
  mkdir -p "$m"
  printf '{"schemaVersion":2,"layers":[{"mediaType":"application/vnd.ollama.image.model","digest":"sha256:aa","size":%s},{"mediaType":"application/vnd.ollama.image.params","digest":"sha256:bb","size":100}]}' "$5" > "$m/$4"
}

# wd_setup <case>：建 fake_bin（空 ss、空 docker）、meminfo（总 64 GB / 可用 48 GB）、HOME；输出用例目录
wd_setup() {
  local d="$TMP/$1"; mkdir -p "$d/fake_bin" "$d/home"
  make_fake_ss "$d/fake_bin" "Netid State  Recv-Q Send-Q Local Address:Port  Peer Address:Port Process"
  printf '#!/bin/bash\nexit 0\n' > "$d/fake_bin/docker"; chmod +x "$d/fake_bin/docker"   # 本机真 docker 不掺进来
  printf 'MemTotal:       67108864 kB\nMemFree:        40000000 kB\nMemAvailable:   50331648 kB\n' > "$d/meminfo"
  echo "$d"
}

# wd_run <用例目录> <引擎 kind> [env...]：跑 detect，WD_JSON=整份输出，WD_ENGINE=该 kind 的第一个条目
WD_JSON=""; WD_ENGINE=""
wd_run() {
  local d="$1" kind="$2"; shift 2
  WD_JSON=""; WD_ENGINE=""
  PATH="$d/fake_bin:$PATH" env -u HF_HOME -u OLLAMA_MODELS HOME="$d/home" DETECT_MEMINFO="$d/meminfo" \
    DETECT_PORTS="vllm:18999" "$@" bash "$DETECT_SCRIPT" >"$d/detect.out" 2>&1 || true
  WD_JSON="$(extract_json "$d/detect.out" 2>/dev/null)" || WD_JSON=""
  WD_ENGINE="$(python3 -c '
import sys, json
o = json.loads(sys.argv[1]) if sys.argv[1] else {}
v = [e for e in o.get("engines", []) if e.get("kind") == sys.argv[2]]
print(json.dumps(v[0], ensure_ascii=False) if v else "")
' "$WD_JSON" "$kind")"
}

# wd_check <描述> <python 布尔表达式>：可用 o（整份）、e（引擎条目）、lm（local_models）、names（lm 的 name 列表）
wd_check() {
  if python3 -c '
import sys, json
o = json.loads(sys.argv[2]) if sys.argv[2] else {}
e = json.loads(sys.argv[3]) if sys.argv[3] else {}
lm = e.get("local_models") or []
names = [m.get("name") for m in lm]
sys.exit(0 if eval(sys.argv[1]) else 1)
' "$2" "$WD_JSON" "$WD_ENGINE" 2>/dev/null; then
    _pass "$1"
  else
    _fail "$1，实际: ${WD_ENGINE:-$WD_JSON}"
  fi
}

reason_of() { python3 -c 'import sys,json; print((json.loads(sys.argv[1]) if sys.argv[1] else {}).get("auto_start_reason") or "")' "$WD_ENGINE"; }

test_local_weights() {
  echo "── 6–16. A 情况：本机权重、多模型让用户选、资源按模型大小算"
  if [[ ! -x "$DETECT_SCRIPT" ]]; then
    _skip "A 情况检测 11 项" "detect_engines.sh 未合入（own-machine-detect 分支）"
    return
  fi
  local d
  d="$(wd_setup case_wd_probe)"
  make_fake_unit_systemctl "$d/fake_bin" vllm.service "/opt/vllm/bin/vllm serve --model Qwen/Qwen3-8B --port 8000"
  make_fake_nvidia_smi "$d/fake_bin" 72000
  wd_run "$d" vllm
  if [[ -z "$WD_ENGINE" ]]; then
    _fail "A 情况：停着的 vllm.service 没被检测到，实际: ${WD_JSON}"
    return
  fi
  if ! python3 -c 'import sys,json; sys.exit(0 if "local_models" in json.loads(sys.argv[1]) else 1)' "$WD_ENGINE"; then
    _skip "A 情况检测 11 项" "detect_engines.sh 还没输出 local_models（等 detect 会话按 detect-local-weights-spec.md 实现），当前 vllm 条目: ${WD_ENGINE}"
    return
  fi

  # 6. 一个本机权重（HF 缓存 Qwen/Qwen3-8B 16 GB，就是配置的那个），空闲显存 70 GB → 选中它、自动启动
  d="$(wd_setup case6)"
  make_fake_unit_systemctl "$d/fake_bin" vllm.service "/opt/vllm/bin/vllm serve --model Qwen/Qwen3-8B --port 8000"
  make_fake_nvidia_smi "$d/fake_bin" 72000
  mk_hf "$d/home" Qwen/Qwen3-8B 16
  wd_run "$d" vllm
  echo "  [6] vllm 条目: ${WD_ENGINE}"
  wd_check "[6] 一个本机权重：local_models=[Qwen/Qwen3-8B 16 GB, configured]，selected_model 是它" \
    'names == ["Qwen/Qwen3-8B"] and lm[0].get("configured") is True and abs(lm[0].get("size_gb", 0) - 16) < 0.2 and e.get("selected_model") == "Qwen/Qwen3-8B" and e.get("needs_choice") is False'
  wd_check "[6] 16 GB×1.2 < 空闲 70 GB：auto_start=true，guide=null" \
    'e.get("auto_start") is True and o.get("guide") is None'

  # 7. 同一个 16 GB 模型，空闲显存只有 8 GB → 不够
  d="$(wd_setup case7)"
  make_fake_unit_systemctl "$d/fake_bin" vllm.service "/opt/vllm/bin/vllm serve --model Qwen/Qwen3-8B --port 8000"
  make_fake_nvidia_smi "$d/fake_bin" 8192
  mk_hf "$d/home" Qwen/Qwen3-8B 16
  wd_run "$d" vllm
  echo "  [7] vllm 条目: ${WD_ENGINE}"
  wd_check "[7] 16 GB 模型、空闲 8 GB：auto_start=false，reason 含「显存」（$(reason_of)）" \
    'e.get("auto_start") is False and "显存" in (e.get("auto_start_reason") or "")'

  # 8. 同一张卡空闲 70 GB，换成 140 GB 的 70B → 不够（和 [6] 对比：判断跟着模型大小走）
  d="$(wd_setup case8)"
  make_fake_unit_systemctl "$d/fake_bin" vllm.service "/opt/vllm/bin/vllm serve --model meta-llama/Llama-3.1-70B --port 8000"
  make_fake_nvidia_smi "$d/fake_bin" 72000
  mk_hf "$d/home" meta-llama/Llama-3.1-70B 140
  wd_run "$d" vllm
  echo "  [8] vllm 条目: ${WD_ENGINE}"
  wd_check "[8] 140 GB 模型、空闲 70 GB：auto_start=false，reason 含「显存」（$(reason_of)）" \
    'e.get("auto_start") is False and "显存" in (e.get("auto_start_reason") or "")'

  # 9. vllm 有权重但没有 nvidia-smi → 不自动启动
  d="$(wd_setup case9)"
  make_fake_unit_systemctl "$d/fake_bin" vllm.service "/opt/vllm/bin/vllm serve --model Qwen/Qwen3-8B --port 8000"
  mk_hf "$d/home" Qwen/Qwen3-8B 16
  wd_run "$d" vllm
  echo "  [9] vllm 条目: ${WD_ENGINE}"
  wd_check "[9] vLLM 没有 nvidia-smi：auto_start=false（$(reason_of)）" \
    'e.get("auto_start") is False and ("显卡" in (e.get("auto_start_reason") or "") or "nvidia" in (e.get("auto_start_reason") or ""))'

  # 10. 本机两个权重 → 列出来让用户选，不替用户挑
  d="$(wd_setup case10)"
  make_fake_unit_systemctl "$d/fake_bin" vllm.service "/opt/vllm/bin/vllm serve --model Qwen/Qwen3-8B --port 8000"
  make_fake_nvidia_smi "$d/fake_bin" 72000
  mk_hf "$d/home" Qwen/Qwen3-8B 16
  mk_hf "$d/home" meta-llama/Llama-3.1-8B 15
  wd_run "$d" vllm
  echo "  [10] vllm 条目: ${WD_ENGINE}"
  wd_check "[10] 两个本机权重：local_models 两项都在，只有配置的那个 configured=true" \
    'sorted(names) == ["Qwen/Qwen3-8B", "meta-llama/Llama-3.1-8B"] and [m["name"] for m in lm if m.get("configured")] == ["Qwen/Qwen3-8B"]'
  wd_check "[10] 两个本机权重：needs_choice=true，selected_model=null，auto_start=false，reason 含「选择」（$(reason_of)）" \
    'e.get("needs_choice") is True and e.get("selected_model") is None and e.get("auto_start") is False and "选择" in (e.get("auto_start_reason") or "")'

  # 11. 配了 --model qwen3-8b 但本机没有权重 → 不算可用，guide=no_weights
  d="$(wd_setup case11)"
  make_fake_unit_systemctl "$d/fake_bin" vllm.service "/opt/vllm/bin/vllm serve --model qwen3-8b --port 8000"
  make_fake_nvidia_smi "$d/fake_bin" 72000
  wd_run "$d" vllm
  echo "  [11] vllm 条目: ${WD_ENGINE}"
  echo "  [11] guide: $(python3 -c 'import sys,json; print(json.dumps(json.loads(sys.argv[1]).get("guide"), ensure_ascii=False))' "$WD_JSON" 2>/dev/null)"
  wd_check "[11] 配了模型但本机没权重：local_models=[]，auto_start=false，reason 提到下载或没有权重（$(reason_of)）" \
    'lm == [] and e.get("selected_model") is None and e.get("auto_start") is False and ("下载" in (e.get("auto_start_reason") or "") or "权重" in (e.get("auto_start_reason") or ""))'
  wd_check "[11] guide.case=no_weights，text 里有配置的模型名 qwen3-8b" \
    'isinstance(o.get("guide"), dict) and o["guide"].get("case") == "no_weights" and "qwen3-8b" in (o["guide"].get("text") or "")'

  # 12. --model 指向本机目录（config.json + safetensors）→ name 取目录名，path 对得上
  d="$(wd_setup case12)"
  mk_hf_dir "$d/models/qwen3-8b-instruct" 16
  make_fake_unit_systemctl "$d/fake_bin" vllm.service "/opt/vllm/bin/vllm serve --model $d/models/qwen3-8b-instruct --port 8000"
  make_fake_nvidia_smi "$d/fake_bin" 72000
  wd_run "$d" vllm
  echo "  [12] vllm 条目: ${WD_ENGINE}"
  wd_check "[12] --model 是本机目录：name=qwen3-8b-instruct，path 指向它，configured=true，auto_start=true" \
    'names == ["qwen3-8b-instruct"] and lm[0].get("path", "").rstrip("/").endswith("/models/qwen3-8b-instruct") and lm[0].get("configured") is True and e.get("auto_start") is True'

  # 13. 停着的 Ollama，本机一个 manifest（library/llama3:8b 4.7 GB），没有显卡 → 跟可用内存 48 GB 比
  d="$(wd_setup case13)"
  make_fake_unit_systemctl "$d/fake_bin" ollama.service "/usr/local/bin/ollama serve"
  mk_ollama "$d/home" library llama3 8b 5046586573
  wd_run "$d" ollama DETECT_PORTS="ollama:18998"
  echo "  [13] ollama 条目: ${WD_ENGINE}"
  wd_check "[13] Ollama 一个 manifest：local_models=[llama3:8b ≈4.7 GB]，selected_model=llama3:8b，没显卡按内存够 → auto_start=true" \
    'names == ["llama3:8b"] and abs(lm[0].get("size_gb", 0) - 4.7) < 0.2 and e.get("selected_model") == "llama3:8b" and e.get("auto_start") is True'
  #     同样环境把系数调到 20（4.7×20=94 GB > 48 GB）→ 内存不够
  wd_run "$d" ollama DETECT_PORTS="ollama:18998" AUTO_START_MEM_FACTOR=20
  wd_check "[13] AUTO_START_MEM_FACTOR=20：auto_start=false，reason 含「内存」（$(reason_of)）" \
    'e.get("auto_start") is False and "内存" in (e.get("auto_start_reason") or "")'

  # 14. Ollama 两个 manifest（含非 library 命名空间）→ 让用户选；name 写法 llama3:8b、someone/qwen3:4b
  d="$(wd_setup case14)"
  make_fake_unit_systemctl "$d/fake_bin" ollama.service "/usr/local/bin/ollama serve"
  mk_ollama "$d/home" library llama3 8b 5046586573
  mk_ollama "$d/home" someone qwen3 4b 2600000000
  wd_run "$d" ollama DETECT_PORTS="ollama:18998"
  echo "  [14] ollama 条目: ${WD_ENGINE}"
  wd_check "[14] Ollama 两个 manifest：names=[llama3:8b, someone/qwen3:4b]，needs_choice=true，auto_start=false" \
    'sorted(names) == ["llama3:8b", "someone/qwen3:4b"] and e.get("needs_choice") is True and e.get("selected_model") is None and e.get("auto_start") is False'

  # 15. 一个引擎都没有 → guide.case=no_engine，有引导文本
  d="$(wd_setup case15)"
  make_fake_systemctl "$d/fake_bin" 0
  wd_run "$d" none
  echo "  [15] guide: $(python3 -c 'import sys,json; print(json.dumps(json.loads(sys.argv[1]).get("guide"), ensure_ascii=False))' "$WD_JSON" 2>/dev/null)"
  wd_check "[15] 没有引擎：engines=[]，guide.case=no_engine，text 非空且不含终端命令" \
    'o.get("engines") == [] and isinstance(o.get("guide"), dict) and o["guide"].get("case") == "no_engine" and len(o["guide"].get("text") or "") > 0 and not any(c in o["guide"]["text"] for c in ("curl ", "pip install", "huggingface-cli", "ollama pull"))'

  # 16. 在跑的 vLLM 接口报两个模型 → 让用户选；同时停着的 Ollama 有权重也不自动启动
  d="$(wd_setup case16)"
  make_fake_unit_systemctl "$d/fake_bin" ollama.service "/usr/local/bin/ollama serve"
  mk_ollama "$d/home" library llama3 8b 5046586573
  if start_mock openai2 18997 "$d/mock.log" 2>/dev/null && wait_mock 18997 "/v1/models"; then
    wd_run "$d" vllm DETECT_PORTS="vllm:18997 ollama:18998"
    echo "  [16] vllm 条目: ${WD_ENGINE}"
    wd_check "[16] 在跑的 vLLM 有两个模型：needs_choice=true，selected_model=null，guide=null" \
      'e.get("state") == "running" and sorted(e.get("models") or []) == ["Qwen/Qwen3-8B", "mistral-7b"] and e.get("needs_choice") is True and e.get("selected_model") is None and o.get("guide") is None'
    wd_run "$d" ollama DETECT_PORTS="vllm:18997 ollama:18998"
    echo "  [16] ollama 条目: ${WD_ENGINE}"
    wd_check "[16] 已有 vLLM 在跑：停着的 Ollama 有权重也 auto_start=false（$(reason_of)）" \
      'e.get("state") == "stopped" and e.get("auto_start") is False and "已经有" in (e.get("auto_start_reason") or "") and "在运行" in (e.get("auto_start_reason") or "")'
  else
    _skip "[16] 在跑的引擎多模型" "18997 端口被占用或 mock 没起来"
  fi
}

# ── mock server 脚本（写到 TMP 一次）─────────────────────────────────────────
cat > "$TMP/mock_server.py" <<'PY'
import sys, json, http.server, socketserver
mode, port = sys.argv[1], int(sys.argv[2])
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if mode == "openai" and self.path.startswith("/v1/models"):
            body = json.dumps({"data": [{"id": "mistral-7b"}]}).encode()
        elif mode == "openai2" and self.path.startswith("/v1/models"):
            body = json.dumps({"data": [{"id": "mistral-7b"}, {"id": "Qwen/Qwen3-8B"}]}).encode()
        elif mode == "ollama" and self.path.startswith("/api/tags"):
            body = json.dumps({"models": [{"name": "llama3:8b"}]}).encode()
        else:
            self.send_response(404); self.end_headers(); return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
socketserver.TCPServer.allow_reuse_address = True  # 前一个用例同端口的连接还在 TIME_WAIT
socketserver.TCPServer(("127.0.0.1", port), H).serve_forever()
PY

# 每个用例结束杀掉自己起的 mock，下个用例看不到残留引擎
stop_mocks() {
  for pid in "${PIDS[@]:-}"; do kill "$pid" 2>/dev/null || true; done
  PIDS=()
  sleep 0.3
}

test_vllm_running;   stop_mocks
echo
test_strata_stopped; stop_mocks
echo
test_ollama_running; stop_mocks
echo
test_minimal_env;    stop_mocks
echo
test_docker_stopped; stop_mocks
echo
test_local_weights;  stop_mocks

# ── 汇总 ────────────────────────────────────────────────────────────────────────
echo
echo "════════════════════════════════════════════════════════════"
echo " 结果汇总"
echo "════════════════════════════════════════════════════════════"
for r in "${RESULTS[@]}"; do
  echo "  $r"
done
if [[ ${#SKIP_REASONS[@]} -gt 0 ]]; then
  echo
  echo " 跳过原因："
  for sr in "${SKIP_REASONS[@]}"; do
    echo "  • $sr"
  done
fi
echo
if [[ $EXIT_CODE -eq 0 ]]; then
  if [[ ${#SKIP_REASONS[@]} -gt 0 ]]; then
    echo " E2E OK（有 SKIP 项，detect_engines.sh 合入后重跑）"
  else
    echo " E2E OK"
  fi
else
  echo " E2E FAILED"
fi
exit $EXIT_CODE
