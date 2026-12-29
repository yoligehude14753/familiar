#!/usr/bin/env bash
# 用途：测 core/scripts/detect_engines.sh：PATH 前面放假的 ss/systemctl/docker/nvidia-smi，用 python3 http.server 模拟引擎端点，逐个用例断言输出 JSON。
# 用法：bash core/tests/test_detect_engines.sh（全部通过退出 0，有失败退出 1）。
# 依赖：bash、python3（测试本身要用；被测脚本在“全都没有”的用例里不给它 python3）。

set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$HERE/../scripts/detect_engines.sh"
BASH_BIN="$(command -v bash)"
PY="$(command -v python3)"
TMP="$(mktemp -d)"
PIDS=()
PASS=0; FAIL=0

cleanup() {
  local p
  for p in "${PIDS[@]:-}"; do [ -n "$p" ] && kill "$p" 2>/dev/null; done
  rm -rf "$TMP"
}
trap cleanup EXIT

free_port() {
  "$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()'
}

# 起一个模拟端点：port path body
start_server() {
  local port="$1" path="$2" body="$3"
  "$PY" - "$port" "$path" "$body" >/dev/null 2>&1 <<'PY' &
import sys, http.server
port, path, body = int(sys.argv[1]), sys.argv[2], sys.argv[3].encode()
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == path:
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        else:
            self.send_response(404); self.end_headers()
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
PY
  PIDS+=("$!")
  local i
  for i in $(seq 1 50); do
    "$PY" -c "import socket,sys; socket.create_connection(('127.0.0.1',$port),0.2)" 2>/dev/null && return 0
    sleep 0.1
  done
  echo "模拟端点 $port 没起来" >&2
}

# 新建一个假命令目录；用 fake <dir> <命令名> <脚本内容>
fake() {
  mkdir -p "$1"
  printf '#!%s\n%s\n' "$BASH_BIN" "$3" > "$1/$2"
  chmod +x "$1/$2"
}

# 跑被测脚本：run <PATH> [环境变量...]，结果存在 OUT / RC
run() {
  local path="$1"; shift
  OUT="$(env -i HOME="$TMP/home" PATH="$path" \
    DETECT_OS_RELEASE="$TMP/os-release" DETECT_MEMINFO="$TMP/meminfo" DETECT_UNAME_S=Linux DETECT_DRM_DIR="$TMP/nodrm" \
    "$@" "$BASH_BIN" "$SCRIPT")"
  RC=$?
}

# 断言：check <用例名> <python 表达式，d 是解析后的 JSON>
check() {
  local name="$1" expr="$2"
  if printf '%s' "$OUT" | "$PY" -c '
import sys, json
d = json.loads(sys.stdin.read())
E = {e["base_url"]: e for e in d["engines"] if e["state"] == "running"}
K = {}
for e in d["engines"]:
    K.setdefault(e["kind"], e)
S = lambda e, url="": e["state"] == "stopped" and e["base_url"] == url and e["models"] == []
ok = eval(sys.argv[1])
sys.exit(0 if ok else 1)
' "$expr" 2>/dev/null; then
    PASS=$((PASS + 1)); echo "  ✓ $name"
  else
    FAIL=$((FAIL + 1)); echo "  ✗ $name"; echo "    表达式：$expr"; echo "    输出：$OUT"
  fi
}

check_rc() {
  if [ "$RC" = 0 ]; then PASS=$((PASS + 1)); echo "  ✓ 退出码 0"; else FAIL=$((FAIL + 1)); echo "  ✗ 退出码 $RC"; fi
}

# 公共的机器信息桩
mkdir -p "$TMP/home"
printf 'NAME="Ubuntu"\nVERSION_ID="22.04"\nPRETTY_NAME="Ubuntu 22.04.4 LTS"\n' > "$TMP/os-release"
meminfo() { printf 'MemTotal:       %s kB\nMemFree:         1000000 kB\nMemAvailable:   %s kB\n' "$2" "$3" > "$1"; }
meminfo "$TMP/meminfo" 65843232 52428800   # 63 GB 总、50 GB 可用
SYS="/usr/bin:/bin"   # df、nproc、curl 之类走系统自带的
PYDIR="$(dirname "$PY")"

fake_nvidia() {
  fake "$1" nvidia-smi 'echo "0, NVIDIA GeForce RTX 4090, 24564, 24000"; echo "1, NVIDIA GeForce RTX 4090, 24564, 1000"'
}

# ─────────────────────────────────────────────
echo "用例 1：vLLM 在跑（端口按 ss 修正、ss 额外端口、模型名）"
P_VLLM="$(free_port)"; P_STRATA="$(free_port)"; P_EXTRA="$(free_port)"
start_server "$P_VLLM" /v1/models '{"object":"list","data":[{"id":"Qwen/Qwen2.5-7B-Instruct","owned_by":"vllm"}]}'
start_server "$P_STRATA" /v1/models '{"data":[{"id":"qwen3-32b"},{"id":"qwen3-8b"}]}'
start_server "$P_EXTRA" /v1/models '{"data":[{"id":"extra-model","owned_by":"sglang"}]}'
B1="$TMP/bin1"
fake "$B1" ss "cat <<EOF
State  Recv-Q Send-Q Local Address:Port  Peer Address:Port Process
LISTEN 0      4096   0.0.0.0:$P_VLLM     0.0.0.0:*     users:((\"python3\",pid=111,fd=3))
LISTEN 0      4096   127.0.0.1:$P_STRATA 0.0.0.0:*     users:((\"strata-serve\",pid=222,fd=3))
LISTEN 0      4096   *:$P_EXTRA          *:*           users:((\"sglang\",pid=333,fd=5))
LISTEN 0      128    0.0.0.0:22          0.0.0.0:*     users:((\"sshd\",pid=1,fd=3))
EOF"
fake_nvidia "$B1"
run "$B1:$SYS:$PYDIR" DETECT_PORTS="vllm:$P_VLLM vllm:$P_STRATA"
check_rc
U_V="http://127.0.0.1:$P_VLLM/v1"; U_S="http://127.0.0.1:$P_STRATA/v1"; U_X="http://127.0.0.1:$P_EXTRA/v1"
check "vLLM running 且模型来自 data[].id" "E['$U_V']['kind']=='vllm' and E['$U_V']['state']=='running' and E['$U_V']['models']==['Qwen/Qwen2.5-7B-Instruct'] and 'start_cmd' not in E['$U_V']"
check "端口猜 vllm，ss 进程名改成 strata" "E['$U_S']['kind']=='strata' and E['$U_S']['models']==['qwen3-32b','qwen3-8b']"
check "ss 额外端口按进程名探到 sglang" "E['$U_X']['kind']=='sglang' and E['$U_X']['models']==['extra-model']"
check "sshd 的 22 端口不算引擎" "len(d['engines'])==3"
check "GPU 信息" "d['has_nvidia'] is True and d['gpu_info']=='2× NVIDIA GeForce RTX 4090 (24 GB)'"
check "resources.gpus 每张卡的显存、mem_available_gb" "d['resources']=={'gpus':[{'index':0,'name':'NVIDIA GeForce RTX 4090','mem_total_mb':24564,'mem_free_mb':24000},{'index':1,'name':'NVIDIA GeForce RTX 4090','mem_total_mb':24564,'mem_free_mb':1000}],'mem_available_gb':50}"
check "running 的引擎不带 auto_start/model_hint" "all('auto_start' not in e and 'model_hint' not in e for e in d['engines'])"
check "running：一个模型 selected_model 填上，两个模型 needs_choice，local_models=[]" "E['$U_V']['selected_model']=='Qwen/Qwen2.5-7B-Instruct' and E['$U_V']['needs_choice'] is False and E['$U_S']['selected_model'] is None and E['$U_S']['needs_choice'] is True and all(e['local_models']==[] for e in d['engines']) and d['guide'] is None"
check "机器信息" "d['os']=='Ubuntu 22.04.4 LTS' and d['mem_gb']==63 and isinstance(d['cpu_cores'],int) and d['cpu_cores']>0 and isinstance(d['disk_free_gb'],int)"

echo "用例 1b：同样的 vLLM，但没有 python3 也没有 curl（/dev/tcp 探测 + 纯 bash 拼 JSON）"
B1B="$TMP/bin1b"
fake "$B1B" ss "cat <<EOF
LISTEN 0 4096 0.0.0.0:$P_VLLM 0.0.0.0:* users:((\"python3\",pid=111,fd=3))
EOF"
fake "$B1B" nproc 'echo 16'
fake "$B1B" df 'printf "Filesystem 1024-blocks Used Available Capacity Mounted\n/dev/sda1 1000000000 400000000 524288000 44%% /\n"'
run "$B1B" DETECT_PORTS="vllm:$P_VLLM"
check_rc
check "纯 bash 也能拿到模型" "E['$U_V']['kind']=='vllm' and E['$U_V']['models']==['Qwen/Qwen2.5-7B-Instruct'] and E['$U_V']['state']=='running'"
check "纯 bash 机器信息" "d['cpu_cores']==16 and d['disk_free_gb']==500 and d['has_nvidia'] is False and d['gpu_info'] is None"

# ─────────────────────────────────────────────
echo "用例 2：systemd 单元停着（用户级 + 系统级；同类已在跑就不列）"
P_RUN="$(free_port)"
start_server "$P_RUN" /v1/models '{"data":[{"id":"running-model"}]}'
B2="$TMP/bin2"
fake "$B2" systemctl "
user=0; [ \"\$1\" = --user ] && { user=1; shift; }
case \"\$1\" in
  list-unit-files)
    if [ \$user = 1 ]; then
      echo 'strata.service              disabled enabled'
      echo 'my-vllm.service             disabled enabled'
      echo 'syncthing.service           enabled  enabled'
    else
      echo 'sglang-server.service       disabled enabled'
      echo 'vllm-dup.service            disabled enabled'
      echo 'tgi@.service                static   -'
    fi ;;
  list-units)
    if [ \$user = 1 ]; then
      echo '  strata.service   loaded inactive dead   Strata'
      echo '  ollama.service   loaded active   running Ollama'
    else
      echo '  sglang-server.service loaded failed failed SGLang'
    fi ;;
  is-active)
    case \"\$2\" in ollama.service) echo active ;; sglang-server.service) echo failed; exit 3 ;; *) echo inactive; exit 3 ;; esac ;;
  show)
    u=\"\${@: -1}\"
    case \"\$u\" in
      strata.service) echo '{ path=/opt/strata/bin/strata ; argv[]=/opt/strata/bin/strata serve --host 0.0.0.0 --port 18555 ; ignore_errors=no }' ;;
      my-vllm.service) echo '{ path=/usr/bin/vllm ; argv[]=/usr/bin/vllm serve Qwen/Qwen3-8B --served-model-name qwen3-8b ; }' ;;
      sglang-server.service) echo '{ argv[]=python3 -m sglang.launch_server --model-path /models/llama --port=30123 ; }' ;;
      vllm-dup.service) echo \"{ argv[]=vllm serve x --port $P_RUN ; }\" ;;
    esac ;;
esac
exit 0"
run "$B2:$SYS:$PYDIR" DETECT_PORTS="vllm:$P_RUN"
check_rc
check "用户级 strata 停着：base_url 空串、models 空数组" "S(K['strata']) and K['strata']['start_cmd']=='systemctl --user start strata.service'"
check "systemd 的 model_hint 从 ExecStart 解析（--model-path）" "K['sglang']['model_hint']=='/models/llama'"
check "ExecStart 里没有模型时 model_hint 是 null" "K['strata']['model_hint'] is None"
check "已有 vLLM 在跑：停着的一律 false" "all(e['auto_start'] is False and e['auto_start_reason']=='已经有 vLLM 在运行（或正在加载），不自动再启动一个' for e in d['engines'] if e['state']=='stopped')"
check "系统级 sglang 加 sudo" "S(K['sglang']) and K['sglang']['start_cmd']=='sudo systemctl start sglang-server.service'"
check "active 的 ollama 单元不列出" "'ollama' not in K"
check "vllm 已有 running，停着的 vllm 单元（用户级、系统级）都不列" "[e['state'] for e in d['engines'] if e['kind']=='vllm']==['running'] and E['http://127.0.0.1:$P_RUN/v1']['models']==['running-model']"
check "模板单元和无关单元不列" "len(d['engines'])==3"
check "没有 nvidia-smi 时" "d['has_nvidia'] is False and d['gpu_info'] is None"

# ─────────────────────────────────────────────
echo "用例 3：Ollama 在跑（/api/tags 取 models[].name）"
P_OLL="$(free_port)"
start_server "$P_OLL" /api/tags '{"models":[{"name":"llama3.1:8b","model":"llama3.1:8b"},{"name":"qwen2.5:14b"}]}'
B3="$TMP/bin3"
fake "$B3" ss 'echo "garbage"; exit 1'
fake "$B3" nvidia-smi 'echo "0, NVIDIA A100-SXM4-80GB, 81920, 80000"'
run "$B3:$SYS:$PYDIR" DETECT_PORTS="ollama:$P_OLL"
check_rc
U_O="http://127.0.0.1:$P_OLL/v1"
check "ollama running 且模型名" "E['$U_O']['kind']=='ollama' and E['$U_O']['state']=='running' and E['$U_O']['models']==['llama3.1:8b','qwen2.5:14b']"
check "单卡 GPU 信息" "d['gpu_info']=='NVIDIA A100-SXM4-80GB (80 GB)' and d['has_nvidia'] is True"

echo "用例 3b：Ollama 没有 python3/curl"
run "$TMP/bin3" DETECT_PORTS="ollama:$P_OLL"
check_rc
check "纯 bash 解析 /api/tags" "E['$U_O']['models']==['llama3.1:8b','qwen2.5:14b']"

# ─────────────────────────────────────────────
echo "用例 4：docker 容器停着"
B4="$TMP/bin4"
fake "$B4" curl 'exit 7'  # 容器已 Up，端口还没就绪；不访问宿主的 Ollama
fake "$B4" docker '
if [ "$1" = ps ]; then
  echo "{\"Command\":\"\\\"python3 -m vllm…\\\"\",\"Image\":\"vllm/vllm-openai:latest\",\"Names\":\"qwen-vllm\",\"Ports\":\"\",\"State\":\"exited\",\"Status\":\"Exited (0) 2 hours ago\"}"
  echo "{\"Image\":\"ghcr.io/huggingface/text-generation-inference:2.0\",\"Names\":\"tgi1\",\"Ports\":\"0.0.0.0:8081->80/tcp, :::8081->80/tcp\",\"State\":\"exited\",\"Status\":\"Exited (1) 3 days ago\"}"
  echo "{\"Image\":\"ollama/ollama\",\"Names\":\"ollama\",\"Ports\":\"0.0.0.0:11434->11434/tcp\",\"State\":\"running\",\"Status\":\"Up 3 hours\"}"
  echo "{\"Image\":\"postgres:16\",\"Names\":\"db\",\"Ports\":\"\",\"State\":\"exited\",\"Status\":\"Exited (0)\"}"
  echo "{\"Image\":\"my/strata:1\",\"Names\":\"brain\",\"Ports\":\"\",\"State\":\"created\",\"Status\":\"Created\"}"
  exit 0
fi
if [ "$1" = inspect ]; then
  case "$3$4" in
    *PortBindings*qwen-vllm) echo "{\"8000/tcp\":[{\"HostIp\":\"\",\"HostPort\":\"8002\"}]}" ;;
    *Args*qwen-vllm) echo "[\"--model\",\"Qwen/Qwen3-14B\",\"--port\",\"8000\"]" ;;
    *PortBindings*) echo "{}" ;;
    *Args*) echo "[]" ;;
  esac
  exit 0
fi
exit 1'
run "$B4:$SYS:$PYDIR" DETECT_PORTS=""
check_rc
check "vllm 容器停着，Ports 为空时宿主端口取自 PortBindings" "S(K['vllm'], 'http://127.0.0.1:8002/v1') and K['vllm']['start_cmd']=='docker start qwen-vllm'"
check "tgi 容器停着，宿主端口取自 Ports" "S(K['tgi'], 'http://127.0.0.1:8081/v1') and K['tgi']['start_cmd']=='docker start tgi1'"
check "strata 容器 created 状态也算停着，没有端口映射 base_url 为空串" "S(K['strata']) and K['strata']['start_cmd']=='docker start brain'"
check "Ollama 容器已启动但端口尚未就绪，无关容器不列" "len(d['engines'])==4 and set(K)=={'vllm','tgi','strata','ollama'} and K['ollama']['state']=='starting' and K['ollama']['base_url']=='http://127.0.0.1:11434/v1' and K['ollama']['models']==[]"
check "docker 的 model_hint 从 inspect 的 Args 解析" "K['vllm']['model_hint']=='Qwen/Qwen3-14B' and K['strata']['model_hint'] is None"

echo "用例 4b：docker 容器停着，没有 python3"
fake "$B4" python3 'exit 1'
run "$B4:$SYS" DETECT_PORTS=""
check_rc
check "纯 bash 输出同样三条停机和一条加载中的引擎" "K['vllm']['model_hint']=='Qwen/Qwen3-14B' and K['strata']['model_hint'] is None and len(d['engines'])==4 and K['ollama']['state']=='starting' and K['ollama']['base_url']=='http://127.0.0.1:11434/v1' and S(K['vllm'], 'http://127.0.0.1:8002/v1') and S(K['tgi'], 'http://127.0.0.1:8081/v1') and S(K['strata']) and K['tgi']['start_cmd']=='docker start tgi1'"

# ─────────────────────────────────────────────
echo "用例 4c：同类引擎停着的只列一个（systemd 先、docker 后）+ 多种型号显卡"
B4C="$TMP/bin4c"
fake "$B4C" systemctl '
[ "$1" = --user ] && shift
case "$1" in
  list-unit-files) echo "vllm-a.service disabled enabled"; echo "vllm-b.service disabled enabled" ;;
  is-active) echo inactive; exit 3 ;;
  show) echo "{ path=/usr/bin/vllm ; argv[]=/usr/bin/vllm serve --port 8000 ; }" ;;
esac
exit 0'
fake "$B4C" docker '[ "$1" = ps ] && echo "{\"Image\":\"vllm/vllm-openai\",\"Names\":\"v3\",\"State\":\"exited\"}"; exit 0'
fake "$B4C" nvidia-smi 'echo "0, NVIDIA H100 80GB HBM3, 81559, 1024"; echo "1, NVIDIA H100 80GB HBM3, 81559, 30000"; echo "2, NVIDIA L4, 23034, 23000"'
run "$B4C:$SYS:$PYDIR" DETECT_PORTS=""
check_rc
check "只有一个停着的 vllm，来自 systemd 用户级" "len(d['engines'])==1 and S(K['vllm']) and K['vllm']['start_cmd']=='systemctl --user start vllm-a.service'"
check "没权重：auto_start=false，guide=no_weights" "K['vllm']['auto_start'] is False and K['vllm']['local_models']==[] and d['guide']['case']=='no_weights'"
check "多种型号逗号隔开" "d['gpu_info']=='2× NVIDIA H100 80GB HBM3 (80 GB), NVIDIA L4 (22 GB)'"
run "$B4C:$SYS" DETECT_PORTS=""
check "纯 bash 同样的结果" "K['vllm']['auto_start'] is False and d['resources']['gpus'][2]=={'index':2,'name':'NVIDIA L4','mem_total_mb':23034,'mem_free_mb':23000} and len(d['engines'])==1 and K['vllm']['start_cmd']=='systemctl --user start vllm-a.service' and d['gpu_info']=='2× NVIDIA H100 80GB HBM3 (80 GB), NVIDIA L4 (22 GB)'"

# ─────────────────────────────────────────────
echo "用例 4d：docker 行里有转义引号 / 多个名字 / 坏行：停着的容器照样一个不漏（python3 解析与纯 bash 一致）"
B4D="$TMP/bin4d"; ROWS4D="$TMP/docker4d.jsonl"
cat > "$ROWS4D" <<'JSONL'
{"Command":"\"python3 -m vllm.entrypoints.openai.api_server --model Qwen/Qwen3-14B\"","Image":"vllm/vllm-openai:latest","Labels":"{\"com.docker.compose.project\":\"llm\",\"com.docker.compose.service\":\"vllm\"}","Mounts":"[{\"Type\":\"bind\",\"Source\":\"/data\",\"Destination\":\"/models\"}]","Names":"qwen-vllm,coder-vllm","Ports":"","State":"exited","Status":"Exited (0) 2 hours ago"}
不是 JSON 的一行（docker 升级提示之类）
{"Image":"ollama/ollama","Names":"oll","Ports":"0.0.0.0:11434->11434/tcp","State":"created","Status":"Created"}
JSONL
mkdir -p "$B4D"
cat > "$B4D/docker" <<EOF
#!$BASH_BIN
if [ "\$1" = ps ]; then cat "$ROWS4D"; exit 0; fi
if [ "\$1" = inspect ]; then
  case "\$3\$4" in
    *PortBindings*qwen-vllm) echo '{"8000/tcp":[{"HostIp":"","HostPort":"8012"}]}' ;;
    *Args*qwen-vllm) echo '["--model","Qwen/Qwen3-14B"]' ;;
    *PortBindings*) echo '{}' ;;
    *Args*) echo '[]' ;;
  esac
  exit 0
fi
exit 1
EOF
chmod +x "$B4D/docker"
run "$B4D:$SYS:$PYDIR" DETECT_PORTS="vllm:1"
check_rc
check "多个名字取第一个、转义引号不影响解析、坏行跳过" "S(K['vllm'], 'http://127.0.0.1:8012/v1') and K['vllm']['start_cmd']=='docker start qwen-vllm' and K['vllm']['model_hint']=='Qwen/Qwen3-14B' and S(K['ollama'], 'http://127.0.0.1:11434/v1') and len(d['engines'])==2"
run "$B4D:$SYS" DETECT_PORTS="vllm:1"
check "纯 bash（没有 python3）同样的两个容器" "S(K['vllm'], 'http://127.0.0.1:8012/v1') and K['vllm']['model_hint']=='Qwen/Qwen3-14B' and S(K['ollama'], 'http://127.0.0.1:11434/v1') and len(d['engines'])==2"

# ─────────────────────────────────────────────
echo "用例 6：本机权重 + 按模型大小算资源（HF 缓存、本机目录、Ollama、gguf、多模型让选、没权重、读不到）"
B6="$TMP/bin6"; H6="$TMP/home6"
# vllm 单元的 ExecStart 和 ollama 容器每个子用例里改；docker 的 model_hint 走 Config.Env
unit() { fake "$B6" systemctl "
[ \"\$1\" = --user ] && shift
case \"\$1\" in
  list-unit-files) echo '${2:-vllm}.service disabled enabled' ;;
  is-active) echo inactive; exit 3 ;;
  show) case \"\$*\" in *ExecStart*) echo '{ argv[]=$1 ; }' ;; esac ;;
esac
exit 0"; }
nodocker() { fake "$B6" docker 'exit 0'; }
nv() { fake "$B6" nvidia-smi "echo \"0, NVIDIA RTX A6000, 49140, $1\""; }
nv2() { fake "$B6" nvidia-smi "echo \"0, NVIDIA RTX 4090, 24564, $1\"; echo \"1, NVIDIA RTX 4090, 24564, $2\""; }
mi() { meminfo "$TMP/mem6" 65843232 "$1"; }
sparse() { mkdir -p "$(dirname "$1")"; "$PY" -c 'import sys; open(sys.argv[1],"wb").truncate(int(float(sys.argv[2])*1024**3))' "$1" "$2"; }
hf() {  # 根目录 org/name GiB：HF 缓存格式，snapshot 里是指向 blobs 的符号链接
  local repo="$1/hub/models--${2//\//--}"
  mkdir -p "$repo/snapshots/abc" "$repo/blobs"; echo '{}' > "$repo/snapshots/abc/config.json"
  sparse "$repo/blobs/w1" "$3"; ln -sf ../../blobs/w1 "$repo/snapshots/abc/model.safetensors"
}
oll() {  # 根目录 ns name tag 字节
  mkdir -p "$1/manifests/registry.ollama.ai/$2/$3"
  printf '{"schemaVersion":2,"layers":[{"size":%s},{"size":100}]}' "$5" > "$1/manifests/registry.ollama.ai/$2/$3/$4"
}
reset6() { rm -rf "$H6"; mkdir -p "$H6"; nodocker; rm -f "$B6/nvidia-smi"; mi 50331648; }   # 可用 48 GB
r6() { OUT="$(env -i HOME="$H6" PATH="$B6:$SYS:$PYDIR" DETECT_OS_RELEASE="$TMP/os-release" DETECT_MEMINFO="$TMP/mem6" DETECT_PORTS="" "$@" "$BASH_BIN" "$SCRIPT")"; RC=$?; }
r6b() { OUT="$(env -i HOME="$H6" PATH="$B6:$SYS" DETECT_OS_RELEASE="$TMP/os-release" DETECT_MEMINFO="$TMP/mem6" DETECT_PORTS="" "$@" "$BASH_BIN" "$SCRIPT")"; RC=$?; }

reset6; unit "/usr/bin/vllm serve Qwen/Qwen3-8B --port 8000"; nv 40000; hf "$H6/.cache/huggingface" Qwen/Qwen3-8B 16
r6; check_rc
check "HF 缓存一个模型：local_models、configured、size_gb、selected_model" "K['vllm']['local_models']==[{'name':'Qwen/Qwen3-8B','path':'$H6/.cache/huggingface/hub/models--Qwen--Qwen3-8B/snapshots/abc','size_gb':16.0,'configured':True}] and K['vllm']['selected_model']=='Qwen/Qwen3-8B' and K['vllm']['needs_choice'] is False"
check "16 GB × 1.2 ≤ 空闲 39 GB：auto_start=true，guide=null" "K['vllm']['auto_start'] is True and K['vllm']['auto_start_reason']=='Qwen/Qwen3-8B 约 16.0 GB，空闲显存 39 GB，足够' and d['guide'] is None"
r6b
check "纯 bash：同样的 local_models 和 auto_start" "K['vllm']['local_models'][0]['size_gb']==16.0 and K['vllm']['local_models'][0]['configured'] is True and K['vllm']['auto_start'] is True and d['guide'] is None"
r6 AUTO_START_MEM_FACTOR=3
check "AUTO_START_MEM_FACTOR=3：需要 48 GB > 空闲 39 GB" "K['vllm']['auto_start'] is False and K['vllm']['auto_start_reason']=='需要约 48.0 GB 显存，空闲 39 GB'"
nv 8192
r6
check "空闲 8 GB：显存不够" "K['vllm']['auto_start'] is False and K['vllm']['auto_start_reason']=='需要约 19.2 GB 显存，空闲 8 GB'"
nv2 10240 10240
r6
check "两张卡空闲加起来 20 GB 够 19.2 GB" "K['vllm']['auto_start'] is True and K['vllm']['auto_start_reason']=='Qwen/Qwen3-8B 约 16.0 GB，空闲显存 20 GB，足够'"
rm -f "$B6/nvidia-smi"
r6
check "vLLM 没有 nvidia-smi：false" "K['vllm']['auto_start'] is False and K['vllm']['auto_start_reason']=='vLLM 需要显卡，没检测到 nvidia-smi'"
fake "$B6" nvidia-smi 'echo "0, NVIDIA RTX A6000, [N/A], [N/A]"'
r6
check "显存读成 [N/A]：false，resources 里是 null" "K['vllm']['auto_start'] is False and K['vllm']['auto_start_reason']=='vLLM 需要显卡，读不到空闲显存' and d['resources']['gpus']==[{'index':0,'name':'NVIDIA RTX A6000','mem_total_mb':None,'mem_free_mb':None}]"

reset6; unit "/usr/bin/vllm serve Qwen/Qwen3-8B --port 8000"; nv 40000
hf "$H6/hf" Qwen/Qwen3-8B 16; hf "$H6/hf" meta-llama/Llama-3.1-8B 15
r6 HF_HOME="$H6/hf"
check "HF_HOME 下两个模型：都列出、只有配置的 configured" "sorted(m['name'] for m in K['vllm']['local_models'])==['Qwen/Qwen3-8B','meta-llama/Llama-3.1-8B'] and [m['name'] for m in K['vllm']['local_models'] if m['configured']]==['Qwen/Qwen3-8B']"
check "两个模型：needs_choice、不自动启动" "K['vllm']['needs_choice'] is True and K['vllm']['selected_model'] is None and K['vllm']['auto_start'] is False and K['vllm']['auto_start_reason']=='本机有 2 个模型，请选择要用哪个'"
r6b HF_HOME="$H6/hf"
check "纯 bash：两个模型让选" "K['vllm']['needs_choice'] is True and len(K['vllm']['local_models'])==2 and K['vllm']['auto_start_reason']=='本机有 2 个模型，请选择要用哪个'"

reset6; unit "/usr/bin/vllm serve qwen3-8b --port 8000"; nv 40000
r6
check "配了模型本机没有：local_models=[]，false" "K['vllm']['local_models']==[] and K['vllm']['selected_model'] is None and K['vllm']['auto_start'] is False and K['vllm']['auto_start_reason']=='配置的模型 qwen3-8b 本机没有权重，需要先下载'"
check "guide=no_weights，text 里有 qwen3-8b" "d['guide']['case']=='no_weights' and 'qwen3-8b' in d['guide']['text']"
r6b
check "纯 bash：guide=no_weights" "d['guide']['case']=='no_weights' and 'qwen3-8b' in d['guide']['text'] and K['vllm']['local_models']==[]"

reset6; mkdir -p "$H6/models/qwen-local"; echo '{}' > "$H6/models/qwen-local/config.json"; sparse "$H6/models/qwen-local/model-00001.safetensors" 7.5
unit "python3 -m sglang.launch_server --model-path $H6/models/qwen-local/ --port 30000" sglang; nv 40000
r6
check "--model-path 是本机目录：name 取目录名，configured" "K['sglang']['local_models']==[{'name':'qwen-local','path':'$H6/models/qwen-local','size_gb':7.5,'configured':True}] and K['sglang']['auto_start'] is True"

reset6; unit "/usr/local/bin/ollama serve" ollama
oll "$H6/.ollama/models" library llama3 8b 5046586573
r6
check "Ollama 一个 manifest、没显卡按内存：true" "K['ollama']['local_models']==[{'name':'llama3:8b','path':'$H6/.ollama/models/manifests/registry.ollama.ai/library/llama3/8b','size_gb':4.7,'configured':False}] and K['ollama']['selected_model']=='llama3:8b' and K['ollama']['auto_start'] is True and K['ollama']['auto_start_reason']=='llama3:8b 约 4.7 GB，可用内存 48 GB，足够'"
r6 AUTO_START_MEM_FACTOR=20
check "AUTO_START_MEM_FACTOR=20：内存不够" "K['ollama']['auto_start'] is False and K['ollama']['auto_start_reason']=='需要约 94.0 GB 内存，可用 48 GB'"
nv 2048
r6
check "有显卡时 Ollama 比空闲显存" "K['ollama']['auto_start'] is False and K['ollama']['auto_start_reason']=='需要约 5.6 GB 显存，空闲 2 GB'"
rm -f "$B6/nvidia-smi"; printf 'MemTotal: 65843232 kB\n' > "$TMP/mem6"
r6
check "没卡又读不到 MemAvailable：false" "K['ollama']['auto_start'] is False and K['ollama']['auto_start_reason']=='读不到显存或内存，先问你' and d['resources']['mem_available_gb'] is None"
mi 50331648
oll "$TMP/ollm" someone qwen3 4b 2600000000; oll "$TMP/ollm" library llama3 8b 5046586573
r6 OLLAMA_MODELS="$TMP/ollm"
check "OLLAMA_MODELS 两个：name 写法、让用户选" "sorted(m['name'] for m in K['ollama']['local_models'])==['llama3:8b','someone/qwen3:4b'] and K['ollama']['needs_choice'] is True and K['ollama']['auto_start'] is False"
r6b OLLAMA_MODELS="$TMP/ollm"
check "纯 bash：Ollama 两个" "sorted(m['name'] for m in K['ollama']['local_models'])==['llama3:8b','someone/qwen3:4b'] and K['ollama']['local_models'][0]['size_gb'] in (2.4, 4.7)"
rm -rf "$TMP/ollm"

reset6; sparse "$H6/gguf/qwen2.5-7b-q4.gguf" 4.4
unit "/opt/llama.cpp/llama-server -m $H6/gguf/qwen2.5-7b-q4.gguf --port 8080" llama-server
r6
check "llama.cpp -m x.gguf：local_models、按内存算" "K['llamacpp']['local_models']==[{'name':'qwen2.5-7b-q4.gguf','path':'$H6/gguf/qwen2.5-7b-q4.gguf','size_gb':4.4,'configured':True}] and K['llamacpp']['auto_start'] is True"

reset6; unit "/usr/bin/vllm serve --port 8000"; nv 40000
fake "$B6" docker '
case "$1" in
  ps) echo "{\"Image\":\"ollama/ollama:0.5\",\"Names\":\"oll\",\"Ports\":\"\",\"State\":\"exited\"}" ;;
  inspect) case "$3" in *Cmd*) echo "[\"serve\"] null [\"MODEL=qwen2.5:7b\",\"PATH=/bin\"]" ;; *) echo "{}" ;; esac ;;
esac
exit 0'
r6
check "model_hint：docker 从 Config.Env 的 MODEL=" "K['ollama']['model_hint']=='qwen2.5:7b'"
check "没配模型也没权重：理由和 guide" "K['vllm']['model_hint'] is None and K['vllm']['auto_start_reason']=='本机没有找到 vLLM 能用的模型权重' and K['ollama']['auto_start_reason']=='配置的模型 qwen2.5:7b 本机没有权重，需要先下载' and d['guide']['case']=='no_weights' and 'ollama pull qwen2.5:7b' in d['guide']['text']"

echo "用例 6b：一个在跑 + 一个停着，资源充足也不自动启动（daheng：Strata 在跑，vllm/ollama 停着）"
P_ST="$(free_port)"
start_server "$P_ST" /v1/models '{"data":[{"id":"qwen3-32b"}]}'
reset6; unit "/usr/bin/vllm serve Qwen/Qwen3-8B --port 8000"; nv 49000; hf "$H6/.cache/huggingface" Qwen/Qwen3-8B 16
fake "$B6" docker '[ "$1" = ps ] && echo "{\"Image\":\"ollama/ollama\",\"Names\":\"oll\",\"State\":\"exited\"}"; exit 0'
oll "$H6/.ollama/models" library llama3 8b 5046586573
fake "$B6" ss "echo 'LISTEN 0 4096 0.0.0.0:$P_ST 0.0.0.0:* users:((\"strata\",pid=9,fd=3))'"
r6 DETECT_PORTS="strata:$P_ST"
check "Strata 在用的模型与本机缓存分开列，guide=null" "E['http://127.0.0.1:$P_ST/v1']['kind']=='strata' and E['http://127.0.0.1:$P_ST/v1']['selected_model']=='qwen3-32b' and K['strata']['local_models']==[{'name':'Qwen/Qwen3-8B','path':'$H6/.cache/huggingface/hub/models--Qwen--Qwen3-8B/snapshots/abc','size_gb':16.0,'configured':False}] and d['guide'] is None"
check "停着的有权重：local_models 照样列出" "K['vllm']['selected_model']=='Qwen/Qwen3-8B' and K['ollama']['selected_model']=='llama3:8b'"
check "停着的 vllm、ollama 都是 false，理由点名 Strata" "K['vllm']['auto_start'] is False and K['ollama']['auto_start'] is False and K['vllm']['auto_start_reason']=='已经有 Strata 在运行（或正在加载），不自动再启动一个' and K['ollama']['auto_start_reason']=='已经有 Strata 在运行（或正在加载），不自动再启动一个'"
r6b DETECT_PORTS="strata:$P_ST"
check "纯 bash：同样是 false" "K['vllm']['auto_start'] is False and K['ollama']['auto_start_reason']=='已经有 Strata 在运行（或正在加载），不自动再启动一个'"
rm -f "$B6/ss"

# ─────────────────────────────────────────────
echo "用例 5：所有命令都不存在（PATH 是空目录，读不到 os-release/meminfo）"
mkdir -p "$TMP/empty"
OUT="$(env -i HOME="$TMP/home" PATH="$TMP/empty" DETECT_OS_RELEASE="$TMP/none" DETECT_MEMINFO="$TMP/none" DETECT_UNAME_S=Linux DETECT_DRM_DIR="$TMP/nodrm" \
  DETECT_PORTS="vllm:$(free_port)" "$BASH_BIN" "$SCRIPT")"
RC=$?
check_rc
check "合法 JSON 且字段齐全" "set(d)=={'engines','has_nvidia','has_gpu','gpu_vendor','unified_memory','gpu_info','os','cpu_cores','mem_gb','disk_free_gb','resources','guide'} and d['guide']['case']=='no_engine' and d['guide']['text'] and d['resources']=={'gpus':[],'mem_available_gb':None} and d['engines']==[] and d['has_nvidia'] is False and d['has_gpu'] is False and d['gpu_vendor'] is None and d['unified_memory'] is False and d['gpu_info'] is None and isinstance(d['os'],str) and d['os'] and d['mem_gb']==0 and d['disk_free_gb']==0 and all(type(d[k]) is int for k in ('cpu_cores','mem_gb','disk_free_gb'))"

echo "用例 5b：默认端口全部探一遍（真机环境，只要求不崩、JSON 合法）"
run "$TMP/empty"
check_rc
check "JSON 合法、数字都是整数" "isinstance(d['engines'], list) and all(type(d[k]) is int for k in ('cpu_cores','mem_gb','disk_free_gb'))"

# ─────────────────────────────────────────────
echo "用例 6：NVIDIA 之外的 GPU（Apple 芯片 / AMD / Intel Arc）"
printf 'MemTotal:       25165824 kB\nMemAvailable:   12582912 kB\n' > "$TMP/meminfo-24"
mkdir -p "$TMP/empty6"
run "$TMP/empty6" DETECT_MEMINFO="$TMP/meminfo-24" DETECT_UNAME_S=Darwin DETECT_CHIP="Apple M4" DETECT_PORTS="vllm:$(free_port)"
check_rc
check "Apple 芯片：has_gpu、gpu_vendor=apple、统一内存，has_nvidia 仍是 false" "d['has_gpu'] is True and d['gpu_vendor']=='apple' and d['unified_memory'] is True and d['has_nvidia'] is False and d['gpu_info']=='Apple M4（24 GB 统一内存）'"
check "resources.gpus 有一项：显存 = 统一内存" "d['resources']['gpus']==[{'index':0,'name':'Apple M4','mem_total_mb':24576,'mem_free_mb':None}]"
check "引导：Mac 文案，不再说「没有 NVIDIA 显卡」" "d['guide']['case']=='no_engine' and 'Apple 芯片' in d['guide']['text'] and '统一内存' in d['guide']['text'] and '没有 NVIDIA' not in d['guide']['text']"
run "$TMP/empty6" DETECT_MEMINFO="$TMP/meminfo-24" DETECT_UNAME_S=Darwin DETECT_CHIP="Intel(R) Core(TM) i7-9750H" DETECT_PORTS="vllm:$(free_port)"
check "Intel Mac：没有 GPU 可用，走原来「没有 NVIDIA 显卡」的引导" "d['has_gpu'] is False and d['gpu_vendor'] is None and d['gpu_info'] is None and '没有 NVIDIA' in d['guide']['text']"
drm="$TMP/drm6"; mkdir -p "$drm/card0/device" "$drm/card0-DP-1/device" "$drm/card1/device"
echo 0x1002 >"$drm/card0/device/vendor"; echo "Navi 31 [Radeon RX 7900 XT/7900 XTX]" >"$drm/card0/device/product_name"; echo $((24*1024*1024*1024)) >"$drm/card0/device/mem_info_vram_total"
echo 0x1002 >"$drm/card0-DP-1/device/vendor"; echo 0x8086 >"$drm/card1/device/vendor"; echo "Intel UHD Graphics 770" >"$drm/card1/device/product_name"
run "$TMP/empty6" DETECT_DRM_DIR="$drm" DETECT_PORTS="vllm:$(free_port)"
check "AMD RX 7900：has_gpu、gpu_vendor=amd、显存 24 GB，接口目录和 Intel 核显不算" "d['has_gpu'] is True and d['gpu_vendor']=='amd' and d['has_nvidia'] is False and d['gpu_info']=='Navi 31 [Radeon RX 7900 XT/7900 XTX] (24 GB)' and len(d['resources']['gpus'])==1 and d['resources']['gpus'][0]['mem_total_mb']==24576"
check "引导：AMD 文案" "'AMD 显卡' in d['guide']['text'] and '安装推理引擎' in d['guide']['text']"
drm2="$TMP/drm6b"; mkdir -p "$drm2/card0/device"
echo 0x8086 >"$drm2/card0/device/vendor"; echo "Intel Corporation Battlemage G21 [Arc Pro B60]" >"$drm2/card0/device/product_name"
run "$TMP/empty6" DETECT_DRM_DIR="$drm2" DETECT_PORTS="vllm:$(free_port)"
check "Intel Arc：gpu_vendor=intel，引导说要自己准备权重、不能一键装" "d['has_gpu'] is True and d['gpu_vendor']=='intel' and 'GGUF' in d['guide']['text'] and '不能一键装' in d['guide']['text']"
drm3="$TMP/drm6c"; mkdir -p "$drm3/card0/device"
echo 0x1002 >"$drm3/card0/device/vendor"; echo "Ellesmere [Radeon RX 580]" >"$drm3/card0/device/product_name"
run "$TMP/empty6" DETECT_DRM_DIR="$drm3" DETECT_PORTS="vllm:$(free_port)"
check "AMD 不在支持清单里的老卡（RX 580）不算 GPU" "d['has_gpu'] is False and d['gpu_info'] is None"
B6N="$TMP/b6n"; fake "$B6N" nvidia-smi 'echo "0, NVIDIA A100-SXM4-80GB, 81920, 81000"'
run "$B6N:$TMP/empty6" DETECT_DRM_DIR="$drm" DETECT_PORTS="vllm:$(free_port)"
check "有 NVIDIA 时 gpu_vendor=nvidia，且不再去扫 AMD" "d['has_gpu'] is True and d['gpu_vendor']=='nvidia' and d['has_nvidia'] is True and d['gpu_info']=='NVIDIA A100-SXM4-80GB (80 GB)'"

echo
echo "通过 ${PASS}，失败 ${FAIL}"
[ "$FAIL" = 0 ]
