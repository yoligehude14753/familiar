#!/usr/bin/env bash
# 用途：检测本机推理引擎（在跑的端口 → 停着的 systemd 单元 → 停着的 docker 容器）和机器信息（GPU/系统/CPU/内存/磁盘），往 stdout 输出一份 JSON 给 install_core.sh 用；退出码永远是 0。停着的引擎 models 为空数组、base_url 只在 docker 端口映射能解析出宿主端口时才填（否则空串），同类引擎只列一个；每个引擎带 local_models（本机权重：HF 缓存 / 启动参数里的路径 / Ollama manifests / gguf）、selected_model、needs_choice；停着的还带 model_hint 和 auto_start（已有引擎在跑 → 没权重 → 多个模型让用户选 → 按所选模型大小 × AUTO_START_MEM_FACTOR 比空闲显存或内存）。顶层 resources 给每张卡的显存和 MemAvailable，guide 在没引擎或没权重时给引导。
# 用法：bash core/scripts/detect_engines.sh（不需要 root）。测试钩子：DETECT_PORTS="vllm:8000 ollama:11434"（替换默认探测端口；显式空串 = 不探测固定端口，测试隔离用）、DETECT_HOST、DETECT_OS_RELEASE、DETECT_MEMINFO、DETECT_UNAME_S / DETECT_CHIP（假装 Darwin / Apple 芯片）、DETECT_DRM_DIR（替换 /sys/class/drm，测 AMD / Intel Arc 扫描）、DETECT_INCLUDE_NON_CHAT=1（把 fastvideo / comfyui / whisper / tts / embedding / rerank 这类明显不是聊天补全服务的容器照旧报出来，排查用；默认排除）；HOME、HF_HOME、OLLAMA_MODELS 决定去哪找权重；AUTO_START_MEM_FACTOR（默认 1.2）。
# 依赖：只要 bash；curl/python3/ss/systemctl/docker/nvidia-smi/df/nproc 都可选，缺了或出错就跳过那一项；没有 curl/python3 时用 /dev/tcp 探测，没有 python3 时用纯 bash 拼 JSON。

shopt -s nocasematch

HOST="${DETECT_HOST:-127.0.0.1}"
TIMEOUT=3
# 用 - 而不是 :-：显式设成空串表示「一个固定端口都不探」（测试要完全隔离宿主机上碰巧在跑的服务），
# 只有变量没设时才用默认表。空串落到 scan_running 里自然一个都不循环。
PORTS="${DETECT_PORTS-strata:18099 strata:8095 vllm:8000 sglang:30000 lmstudio:1234 llamacpp:8080 llamacpp:9931 ollama:11434}"   # strata 的常见端口：Familiar 装的 18099、上游 serve 默认 8095、launch 默认 8080（8080 同时也是 llama.cpp 的，按 /health 的 Strata 特征认）；9931 是 llama.cpp 上游默认端口
OS_RELEASE="${DETECT_OS_RELEASE:-/etc/os-release}"
MEMINFO="${DETECT_MEMINFO:-/proc/meminfo}"
# 停着的引擎能不能直接拉起来（auto_start）：所选模型权重大小 × 这个系数（含 KV cache 余量）≤ 空闲显存之和（没卡时比 MemAvailable）
AUTO_START_MEM_FACTOR="${AUTO_START_MEM_FACTOR:-1.2}"
SEP=$'\x1f'   # 模型名之间的分隔符
FS=$'\x1e'    # 显卡字段之间的分隔符
TAB=$'\t'
US=$'\x1e'    # docker inspect 模板里多个键之间的分隔符（.Config.Cmd / .Args / .Config.Env 这些值里可能带空格，只能用不会出现在值里的字符隔开）

have() { command -v "$1" >/dev/null 2>&1; }
HAVE_PY=0
have python3 && python3 -c 'import json' >/dev/null 2>&1 && HAVE_PY=1

trim() {
  local s="$1"
  s="${s#"${s%%[![:space:]]*}"}"
  s="${s%"${s##*[![:space:]]}"}"
  printf '%s' "$s"
}

lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }

# 只匹配完整程序名、镜像仓库末段或服务端自报的 owned_by。项目名、标签和模型名不能证明引擎身份。
kind_from_name() {
  case "$1" in
    strata|strata-serve|strata-server) echo strata ;;
    sglang|sglang-server) echo sglang ;;
    vllm|vllm-openai|vllm-openai-cpu|vllm-openai-rocm) echo vllm ;;
    ollama) echo ollama ;;
    lmstudio|lm-studio|lm_studio|"lm studio") echo lmstudio ;;
    llama-server|llama.cpp|llama-cpp|llama_cpp|llamacpp) echo llamacpp ;;
    text-generation-inference|text-generation-launcher|text-generation-server|tgi) echo tgi ;;
  esac
}

kind_from_image() {
  local repo="${1##*/}"
  repo="${repo%%@*}"
  kind_from_name "${repo%%:*}"
}

# 只检查启动入口。返回 2 表示明确是客户端子命令，即便使用官方镜像也不算引擎。
kind_from_command() {
  local line="$1" exe rest module
  read -r exe rest <<< "$line"
  case "${exe##*/}" in
    vllm|ollama|sglang)
      case "${rest%% *}" in
        ''|serve|-*) kind_from_name "${exe##*/}" ;;
        *) return 2 ;;
      esac ;;
    python|python[0-9]|python[0-9].*)
      # 通过 Python shebang 启动的控制台程序，/proc 中第一个参数是入口脚本路径。
      case "$rest" in /*) kind_from_command "$rest"; return ;; esac
      module='^(-[uBOEIsS]+[[:space:]]+)*-m[[:space:]]+([^[:space:];]+)'
      [[ "$rest" =~ $module ]] || return
      case "${BASH_REMATCH[2]}" in
        vllm.entrypoints.openai.api_server|vllm.entrypoints.api_server|vllm.entrypoints.cli.main) echo vllm ;;
        sglang.launch_server|sglang.srt.entrypoints.http_server) echo sglang ;;
        llama_cpp.server) echo llamacpp ;;
      esac ;;
    sh|bash)
      [[ "$rest" == -c\ * || "$rest" == -lc\ * ]] && kind_from_command "${rest#* }" ;;
    env)
      while [[ "$rest" =~ ^[a-zA-Z_][a-zA-Z0-9_]*=[^[:space:]]*[[:space:]]+ ]]; do
        rest="${rest#"${BASH_REMATCH[0]}"}"
      done
      kind_from_command "$rest" ;;
    exec) kind_from_command "$rest" ;;
    *) kind_from_name "${exe##*/}" ;;
  esac
}

# 从启动参数里猜模型。顺序就是「谁更可能是权重真实位置」的顺序：
#   --model / --model-path / --model-id（显式给路径）> MODEL_ID= 等环境变量 > 位置参数 serve <模型> > *.gguf
# --served-model-name 名字听着最像，但它只是给客户端请求用的**显示名（别名）**，跟磁盘上有没有权重毫无关系，
# 所以放到最后只当没有别的线索时的兜底；要拿它做展示，用 alias_from_args 单独取（model_alias 字段）。
# （-m 不认：python3 -m sglang.launch_server 里是模块名；llama.cpp 的 -m x.gguf 由最后一条兜住）
hint_from_args() {
  local t=" $1 " re
  re='[ ](--model-path|--model_path|--model-id|--model)[= ]+([^ ;-][^ ;]*)'
  if [[ "$t" =~ $re ]]; then echo "${BASH_REMATCH[2]}"; return; fi
  re='[ ](MODEL_ID|MODEL_NAME|MODEL)=([^ ;]+)'
  if [[ "$t" =~ $re ]]; then echo "${BASH_REMATCH[2]}"; return; fi
  re='[ /]serve[ ]+([^ ;-][^ ;]*)'
  if [[ "$t" =~ $re ]]; then echo "${BASH_REMATCH[1]}"; return; fi
  re='[ ]--served-model-name[= ]+([^ ;]+)'
  if [[ "$t" =~ $re ]]; then echo "${BASH_REMATCH[1]}"; return; fi
  re='[ =]([^ ;=]+\.gguf)[ ;]'
  if [[ "$t" =~ $re ]]; then echo "${BASH_REMATCH[1]}"; fi
}

# --served-model-name 的值：只用于展示（model_alias），绝不参与「本机有没有权重」的判断
alias_from_args() {
  local t=" $1 " re
  re='[ ]--served-model-name[= ]+([^ ;]+)'
  [[ "$t" =~ $re ]] && printf '%s' "${BASH_REMATCH[1]}"
}

# "0.5" → 500、"16" → 16000（千分位整数，给 bash 做比较；不合法返回 1）
to_milli() {
  local re='^([0-9]*)(\.([0-9]*))?$' i f
  [[ "$1" =~ $re ]] || return 1
  i="${BASH_REMATCH[1]:-0}"; f="${BASH_REMATCH[3]}000"
  [ -n "${BASH_REMATCH[1]}${BASH_REMATCH[3]}" ] || return 1
  echo $(( 10#$i * 1000 + 10#${f:0:3} ))
}

# ---------- HTTP ----------

# 纯 bash 的 GET（只用于本机/内网地址；放在子 shell 里，连不上也不影响主流程）
http_get_devtcp() (
  local url="$1" rest hostport path h p line first=1 inbody=0 n=0
  rest="${url#http://}"
  hostport="${rest%%/*}"
  path="/${rest#*/}"
  h="${hostport%:*}"
  p="${hostport##*:}"
  exec 3<>"/dev/tcp/$h/$p" || exit 1
  printf 'GET %s HTTP/1.0\r\nHost: %s\r\nConnection: close\r\n\r\n' "$path" "$hostport" >&3 || exit 1
  while IFS= read -r -t "$TIMEOUT" line <&3 || [ -n "$line" ]; do
    n=$((n + 1))
    [ "$n" -gt 20000 ] && break
    line="${line%$'\r'}"
    if [ "$first" = 1 ]; then
      first=0
      [[ "$line" =~ ^HTTP/[0-9.]+\ 2 ]] || exit 1
      continue
    fi
    if [ "$inbody" = 0 ]; then
      [ -z "$line" ] && inbody=1
      continue
    fi
    printf '%s\n' "$line"
    line=""
  done
  [ "$inbody" = 1 ]
) 2>/dev/null

http_get() {
  local url="$1"
  if have curl; then
    curl -fsS --noproxy '*' --connect-timeout "$TIMEOUT" --max-time "$TIMEOUT" "$url" 2>/dev/null
    return
  fi
  if [ "$HAVE_PY" = 1 ]; then
    python3 - "$url" "$TIMEOUT" 2>/dev/null <<'PY'
import sys, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open(sys.argv[1], timeout=float(sys.argv[2])) as r:
    sys.stdout.write(r.read().decode("utf-8", "replace"))
PY
    return
  fi
  http_get_devtcp "$url"
}

# 解析模型列表：输出 "owned_by<TAB>模型1<SEP>模型2"；不是预期格式返回 1
parse_models() {
  local kind="$1" body="$2"
  if [ "$HAVE_PY" = 1 ]; then
    printf '%s' "$body" | python3 -c '
import sys, json
kind = sys.argv[1]
try:
    d = json.loads(sys.stdin.read())
except Exception:
    sys.exit(1)
if not isinstance(d, dict):
    sys.exit(1)
items, key = (d.get("models"), "name") if kind == "ollama" else (d.get("data"), "id")
if not isinstance(items, list):
    sys.exit(1)
clean = lambda s: s.replace("\t", " ").replace("\n", " ").replace("\x1f", " ")
names, owned = [], ""
for it in items:
    if not isinstance(it, dict):
        continue
    v = it.get(key) or (it.get("model") if kind == "ollama" else None)
    if isinstance(v, str) and v:
        names.append(clean(v))
    o = it.get("owned_by")
    if not owned and isinstance(o, str):
        owned = clean(o)
print(owned + "\t" + "\x1f".join(names))
' "$kind" 2>/dev/null
    return
  fi
  local key=id container='"data"' rest re names="" owned=""
  if [ "$kind" = ollama ]; then key=name; container='"models"'; fi
  [[ "$body" == *"$container"* ]] || return 1
  rest="$body"
  re="\"$key\"[[:space:]]*:[[:space:]]*\"([^\"]*)\""
  while [[ "$rest" =~ $re ]]; do
    [ -n "${BASH_REMATCH[1]}" ] && names="${names:+$names$SEP}${BASH_REMATCH[1]}"
    rest="${rest#*"${BASH_REMATCH[0]}"}"
  done
  re='"owned_by"[[:space:]]*:[[:space:]]*"([^"]*)"'
  [[ "$body" =~ $re ]] && owned="${BASH_REMATCH[1]}"
  printf '%s\t%s\n' "$owned" "$names"
}

# ---------- 结果收集 ----------

E_KIND=(); E_URL=(); E_MODELS=(); E_STATE=(); E_CMD=(); E_HINT=(); E_ALS=(); E_FRAC=(); E_ERR=()
RUNNING_URLS=" "
SEEN_KINDS=" "

# 状态三档（和 Core 的引擎状态机契约一致）：
#   running  端口已响应 /v1/models，models 是它真实报出来的；
#   starting 容器/进程已 Up 但端口还没响应（模型正在加载）——占着「本机已有一个大模型」的位置，busy 规则据此拦并发启动；
#   stopped  没在跑（systemd 单元 / 没起的容器），models 空数组。
# 在跑的按 base_url 去重；停着 / 加载中的同类引擎已经列过就不再列。
add_engine() {  # kind url models state start_cmd model_hint [model_alias] [mem_fraction] [start_error]
  local kind="${1:-unknown}" url="$2" models="$3" state="$4" cmd="$5" hint="$6" alias="${7:-}" frac="${8:-}" err="${9:-}"
  case "$state" in
    running|starting)
      # 同一类型可能有好几个在跑（占不同端口）：只有在跑 / 加载中按 base_url 去重，不按类型去重
      [[ -n "$url" && "$RUNNING_URLS" == *" $url "* ]] && return 0
      [ -n "$url" ] && RUNNING_URLS="$RUNNING_URLS$url " ;;
    *)
      [[ "$SEEN_KINDS" == *" $kind "* ]] && return 0
      [ -n "$url" ] && [[ "$RUNNING_URLS" == *" $url "* ]] && return 0
      models="" ;;
  esac
  SEEN_KINDS="$SEEN_KINDS$kind "
  E_KIND+=("$kind"); E_URL+=("$url"); E_MODELS+=("$models"); E_STATE+=("$state"); E_CMD+=("$cmd"); E_HINT+=("$hint"); E_ALS+=("$alias")
  E_FRAC+=("$frac"); E_ERR+=("$err")
}

# ---------- 第 1 层：在跑的引擎 ----------

SS_PORT=(); SS_ADDR=(); SS_TEXT=()

collect_ss() {
  have ss || return 0
  local out st rq sq local_ peer rest port addr name pid text a re
  out="$(ss -ltnp 2>/dev/null)" || return 0
  re='\(\("([^"]+)",pid=([0-9]+)'
  while read -r st rq sq local_ peer rest; do
    [ "$st" = LISTEN ] || continue
    port="${local_##*:}"
    [[ "$port" =~ ^[0-9]+$ ]] || continue
    addr="${local_%:*}"
    addr="${addr#[}"; addr="${addr%]}"; addr="${addr%%%*}"
    name=""; pid=""; text=""
    if [[ "$rest" =~ $re ]]; then
      name="${BASH_REMATCH[1]}"; pid="${BASH_REMATCH[2]}"
      text="$name"
      if [ -r "/proc/$pid/cmdline" ]; then
        text=""
        while IFS= read -r -d '' a; do text="${text:+$text }$a"; done 2>/dev/null < "/proc/$pid/cmdline"
        [ -n "$text" ] || text="$name"
      fi
    fi
    SS_PORT+=("$port"); SS_ADDR+=("$addr"); SS_TEXT+=("$text")
  done <<< "$out"
}

ss_text_for_port() {
  local i
  for i in "${!SS_PORT[@]}"; do
    if [ "${SS_PORT[$i]}" = "$1" ] && [ -n "${SS_TEXT[$i]}" ]; then
      printf '%s' "${SS_TEXT[$i]}"
      return
    fi
  done
}

probe() {  # 猜的kind 端口 [地址]
  local kind="$1" port="$2" host="${3:-$HOST}" k path body parsed owned models
  k="$(kind_from_command "$(ss_text_for_port "$port")")"
  [ -n "$k" ] && kind="$k"
  if [ "$kind" = ollama ]; then path=/api/tags; else path=/v1/models; fi
  body="$(http_get "http://$host:$port$path")" || return 0
  [ -n "$body" ] || return 0
  # 非 LLM 的网页 / WebUI（例如 8080 上的控制台返回 200 <html>…）：不是 OpenAI 兼容服务，直接当这里没有引擎
  case "$(trim "$body")" in
    \{*|\"*) ;;
    *) return 0 ;;
  esac
  parsed="$(parse_models "$kind" "$body")" || return 0
  owned="${parsed%%"$TAB"*}"
  models="${parsed#*"$TAB"}"
  if [ -z "$k" ]; then
    k="$(kind_from_name "$owned")"
    [ -n "$k" ] && kind="$k"
  fi
  add_engine "$kind" "http://$host:$port/v1" "$models" running ""
}

scan_running() {
  local item kind port probed=" " i addr host
  for item in $PORTS; do
    kind="${item%%:*}"; port="${item##*:}"
    [[ "$port" =~ ^[0-9]+$ ]] || continue
    probed="$probed$port "
    probe "$kind" "$port"
  done
  # ss 里能认出是引擎、但不在默认列表里的端口
  for i in "${!SS_PORT[@]}"; do
    port="${SS_PORT[$i]}"
    [[ "$probed" == *" $port "* ]] && continue
    kind="$(kind_from_command "${SS_TEXT[$i]}")"
    [ -n "$kind" ] || continue
    probed="$probed$port "
    addr="${SS_ADDR[$i]}"; host="$HOST"
    if [[ "$addr" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] && [ "$addr" != 0.0.0.0 ]; then host="$addr"; fi
    probe "$kind" "$port" "$host"
  done
}

# ---------- 第 2 层：停着的 systemd 单元 ----------

scan_systemd() {
  have systemctl || return 0
  local scope units line u seen kind st cmd hint starts
  for scope in user system; do
    local args=()
    [ "$scope" = user ] && args=(--user)
    units="$(systemctl "${args[@]}" list-unit-files --type=service --no-legend --no-pager 2>/dev/null
             systemctl "${args[@]}" list-units --all --type=service --no-legend --no-pager --plain 2>/dev/null)"
    seen=" "
    while IFS= read -r line; do
      line="${line#"${line%%[[:alnum:]]*}"}"
      u="${line%%[[:space:]]*}"
      [ -n "$u" ] || continue
      [[ "$u" == *.service ]] || continue
      [[ "$u" == *@.service ]] && continue
      [[ "$seen" == *" $u "* ]] && continue
      seen="$seen$u "
      # 单元名只用于减少 systemctl 调用；监控、代理等同名前缀必须再核实 ExecStart。
      case "$u" in
        *strata*|*sglang*|*vllm*|*llama*|*lmstudio*|*lm-studio*|*lm_studio*|*text-generation*|*tgi*) ;;
        *) continue ;;
      esac
      st="$(systemctl "${args[@]}" is-active "$u" 2>/dev/null)"
      st="$(trim "$st")"
      case "$st" in active|activating|reloading|refreshing) continue ;; esac
      if [ "$scope" = user ]; then
        cmd="systemctl --user start $u"
      elif [ "${EUID:-1}" = 0 ]; then
        cmd="systemctl start $u"
      else
        cmd="sudo systemctl start $u"
      fi
      starts="$(systemctl "${args[@]}" show -p ExecStart --value "$u" 2>/dev/null)"
      starts="${starts#*argv\[\]=}"
      kind="$(kind_from_command "$starts")"
      [ -n "$kind" ] || continue
      [[ "$SEEN_KINDS" == *" $kind "* ]] && continue
      if ! include_non_chat && not_chat_service "$starts"; then continue; fi
      hint="$(hint_from_args "$starts")"
      [ -n "$hint" ] || hint="$(hint_from_args "$(systemctl "${args[@]}" show -p Environment --value "$u" 2>/dev/null)")"
      add_engine "$kind" "" "" stopped "$cmd" "$hint" "$(alias_from_args "$starts")"
    done <<< "$units"
  done
}

# ---------- 第 3 层：停着的 docker 容器 ----------

json_field() {  # key 一行JSON
  local re="\"$1\"[[:space:]]*:[[:space:]]*\"([^\"]*)\""
  [[ "$2" =~ $re ]] && printf '%s' "${BASH_REMATCH[1]}"
}

# docker ps -a --no-trunc --format '{{json .}}' 的每一行。用非空白分隔符保留空 State / Ports 的位置。
# HAVE_PY=1 时整份交给 python3 解（一行一个 JSON，坏的跳过）：容器名里有逗号（多个名字）、Command / Labels / Mounts 里带转义引号、
# 字段顺序变了都不会把停着的容器漏掉；没有 python3 才退回上面的 json_field 正则。
docker_rows() {
  if [ "$HAVE_PY" = 1 ]; then
    printf '%s' "$1" | python3 -c '
import json, sys
clean = lambda s: str(s or "").replace("\t", " ").replace("\n", " ").replace("\r", " ").replace("\x1e", " ")
for raw in sys.stdin.read().split("\n"):
    raw = raw.strip()
    if not raw:
        continue
    try:
        d = json.loads(raw)
    except Exception:
        continue
    if not isinstance(d, dict):
        continue
    names = clean(d.get("Names"))
    print("\x1e".join((names.split(",")[0], clean(d.get("Image")), clean(d.get("State")), clean(d.get("Status")),
                       clean(d.get("Ports")), clean(d.get("Command")).strip("\""))))
' 2>/dev/null
    return 0
  fi
  local line name image state status ports
  while IFS= read -r line; do
    [ -n "$(trim "$line")" ] || continue
    name="$(json_field Names "$line")"; image="$(json_field Image "$line")"; state="$(json_field State "$line")"
    status="$(json_field Status "$line")"; ports="$(json_field Ports "$line")"
    printf '%s%s%s%s%s%s%s%s%s\n' "$name" "$US" "$image" "$US" "$state" "$US" "$status" "$US" "$ports"
  done <<< "$1"
}

# 停着的容器 docker ps 的 Ports 一般是空的，宿主端口从 docker inspect 的 HostConfig.PortBindings 拿（取第一个）
docker_host_port() {  # 容器名 Ports字段
  local re b
  re=':([0-9]+)->'
  if [[ "$2" =~ $re ]]; then echo "${BASH_REMATCH[1]}"; return; fi
  b="$(docker inspect -f '{{json .HostConfig.PortBindings}}' "$1" 2>/dev/null)" || return 0
  re='"HostPort"[[:space:]]*:[[:space:]]*"([0-9]+)"'
  [[ "$b" =~ $re ]] && echo "${BASH_REMATCH[1]}"
}

# 启动参数里的服务端口（vLLM / SGLang / llama.cpp 都用 --port；SGLang 的 host 网络容器 10814 就只在这里出现）。
# 只认 --port N / --port=N 这一种写法：--port 后面紧跟的必须是数字，别的形态（$PORT 变量、缺值）当没有。
arg_port() {  # 已解析的启动命令
  local t=" ${1:-} " re='[ ]--port[= ]+([0-9]{1,5})([^0-9]|$)'
  [[ "$t" =~ $re ]] && echo "${BASH_REMATCH[1]}"
}

# 显存占比参数：--gpu-memory-utilization 0.9（vLLM）/ --mem-fraction-static 0.90（SGLang）/ = 写法。
# 输出千分位整数（900 / 90），给引擎显存预检用；没有这个参数输出空（未知就是未知，不拿 0 冒充）。
arg_mem_fraction() {  # 已解析的启动命令
  local t=" ${1:-} " re='[ ]--(gpu-memory-utilization|mem-fraction-static|gpu_memory_utilization)[= ]+([0-9]*\.?[0-9]+)' v m
  if [[ "$t" =~ $re ]]; then
    v="${BASH_REMATCH[2]}"
    m="$(to_milli "$v")" && { echo "$m"; return; }
  fi
}

# 容器的宿主端口，三种来源按可靠性排序：
#   1) host 网络：容器内的 --port 就是宿主端口（heyi 上的 SGLang 10814 就是这种）；
#   2) PortBindings：容器端口 → 宿主端口，优先取和 --port 对得上的那条映射；
#   3) 都没有就取第一条宿主端口映射（老逻辑，docker ps 的 Ports 字段兜底）。
docker_engine_port() {  # 容器名 启动命令 Ports字段
  local name="$1" cmdline="$2" ports="${3:-}" mode inner b out
  mode="$(trim "$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$name" 2>/dev/null)")"
  inner="$(arg_port "$cmdline")"
  if [ "$mode" = host ] && [ -n "$inner" ]; then echo "$inner"; return; fi
  b="$(docker inspect -f '{{json .HostConfig.PortBindings}}' "$name" 2>/dev/null)"
  # PortBindings 是 {"8000/tcp":[{"HostIp":"","HostPort":"18000"}]}：交给 python3 解（一行一个映射、值里有空格也不怕）；
  # 有 --port 时优先认容器端口对得上的那条，否则取第一条宿主端口（和 docker ps 的 Ports 字段一个意思）。
  if [ "$HAVE_PY" = 1 ] && [ -n "$b" ] && [ "$b" != null ]; then
    out="$(printf '%s' "$b" | python3 -c '
import json, sys
inner = sys.argv[1]
try:
    d = json.load(sys.stdin)
except Exception:
    sys.exit(0)
if not isinstance(d, dict):
    sys.exit(0)
first = ""
for key, binds in d.items():
    for b in binds if isinstance(binds, list) else []:
        hp = str((b or {}).get("HostPort") or "") if isinstance(b, dict) else ""
        if not hp.isdigit():
            continue
        if not first:
            first = hp
        if inner and key.split("/")[0] == inner:
            print(hp)
            sys.exit(0)
if first:
    print(first)
' "$inner" 2>/dev/null)"
    [ -n "$out" ] && { echo "$out"; return; }
  fi
  docker_host_port "$name" "$ports"
}

# 已经退出的容器：docker logs --tail 30 里最后一条像报错的行 + 原始尾部 3 行，给 Core 的 start_error 用。
# 只在容器真的 Exited / Dead 时调用（在跑的容器日志是正常输出，抓了只会误导）；docker 读不到就输出空。
docker_last_error() {  # 容器名 State
  local name="$1" state="$2" logs line pick="" n=0 code rank best=9
  case "$state" in exited|dead) ;; *) return 0 ;; esac
  # 退出码 0 = 用户自己停的 / 正常结束，不当成「启动失败」报红
  code="$(trim "$(docker inspect -f '{{.State.ExitCode}}' "$name" 2>/dev/null)")"
  [ "$code" = 0 ] && return 0
  logs="$(docker logs --tail 30 "$name" 2>&1)" || return 0
  [ -n "$(trim "$logs")" ] || return 0
  while IFS= read -r line; do
    [ -n "$(trim "$line")" ] || continue
    n=$((n + 1))
    rank=9
    # 先留「一眼能对上原因」的那类（显存 / 端口 / CUDA / docker 本身），实在只有 Traceback 才退回泛化行：
    # 尾日志里最后一行常常是 “Engine core initialization failed. See root cause above.”，把它当原因等于什么也没说
    case "$line" in
      *"out of memory"*|*"OutOfMemory"*|*"Free memory"*|*"No available memory"*|*"not enough memory"*|*"Address already in use"*|*"port is already allocated"*|*"Cannot connect to the Docker daemon"*|*"CUDA error"*) rank=1 ;;
      *ValueError*|*RuntimeError*|*"Error:"*|*error:*|*ERROR*|*"not enough"*|*"Killed"*|*"Traceback"*) rank=2 ;;
    esac
    if [ "$rank" -le "$best" ]; then best="$rank"; pick="$line"; fi
  done <<< "$logs"
  # 尾 30 行里只有泛化行（"Engine core initialization failed. See root cause above."）时，真正的 OOM / 端口占用
  # 通常还在更前面：只在「已经确定有报错」的容器上多抓一次 200 行，专找带原因的强特征行（不扩大普通扫描的面）
  if [ "$best" -gt 1 ]; then
    logs="$(docker logs --tail 200 "$name" 2>&1)" || logs=""
    while IFS= read -r line; do
      case "$line" in
        *"out of memory"*|*"OutOfMemory"*|*"Free memory"*|*"No available memory"*|*"not enough memory"*|*"Address already in use"*|*"port is already allocated"*|*"Cannot connect to the Docker daemon"*|*"CUDA error"*) pick="$line"; best=1 ;;
      esac
    done <<< "$logs"
  fi
  [ -n "$pick" ] || return 0
  pick="$(printf '%s' "$pick" | tr -d '\r' | cut -c1-300)"
  printf '%s' "$pick"
}

# 一次 inspect 拿命令相关的四个键，键之间打 US（\x1e）：
#   Entrypoint 在最前、Cmd 在后 —— 这就是 docker 真实的拼接顺序；值里可能带空格，只有显式分隔符才分得开，
#   按空格猜边界会把「--model a b」这种参数和相邻的键粘在一起。
docker_cmd_raw() {  # 容器名
  local raw
  raw="$(docker inspect -f '{{json .Config.Entrypoint}}{{"\x1e"}}{{json .Config.Cmd}}{{"\x1e"}}{{json .Args}}{{"\x1e"}}{{json .Config.Env}}' "$1" 2>/dev/null)"
  # 万一某个老 docker 连模板里的字符串常量都不认（整条 inspect 直接报错回来是空的），退回老模板：
  # 至少不比改之前差（老模板只看 Cmd/Args/Env，缺 Entrypoint 时 hint 会少一截，但不会全丢）
  [ -n "$(trim "$raw")" ] || raw="$(docker inspect -f '{{json .Config.Cmd}} {{json .Args}} {{json .Config.Env}}' "$1" 2>/dev/null)"
  printf '%s' "$raw"
}

# JSON 数组 / 字符串 / null → 空格分隔的参数串（只喂给 hint_from_args 的正则，不做引号还原）
json_words() {
  local s="$1"
  case "$s" in ''|null|'[]'|'{}') return 0 ;; esac
  s="${s//\",\"/ }"        # 数组元素之间的逗号（docker 的 {{json}} 是紧凑写法）
  s="${s//\", \"/ }"       # 带空格的写法（json.dumps 默认分隔符就是 ", "，桩里常见）
  s="${s//[\[\]\"]/ }"     # 括号和引号
  printf '%s' "$(trim "$s")"
}

# 输出两段：实际启动命令、带环境变量的模型线索。仅第一段参与引擎识别。
docker_cmd_line() {  # 容器名
  local raw rest p n=0 p1="" p2="" p3="" p4="" entry="" cmd="" args="" env="" out=""
  raw="$(docker_cmd_raw "$1")"
  [ -n "$(trim "$raw")" ] || return 0
  case "$raw" in
    *"$US"*)
      rest="$raw"
      while : ; do
        p="${rest%%"$US"*}"
        n=$((n + 1))
        case "$n" in
          1) p1="$p" ;; 2) p2="$p" ;; 3) p3="$p" ;; 4) p4="$p" ;;
        esac
        [ "$p" = "$rest" ] && break
        [ "$n" -ge 4 ] && break
        rest="${rest#*"$US"}"
      done ;;
  esac
  if [ "$n" -ge 4 ]; then
    entry="$(json_words "$p1")"; cmd="$(json_words "$p2")"; args="$(json_words "$p3")"; env="$(json_words "$p4")"
  else
    # 没有分隔符（老版本桩 / 老 docker）：整段抹平。模板本来就是 Entrypoint 在前，顺序不会反。
    cmd="$(json_words "$raw")"
  fi
  out="$(trim "$entry $cmd")"
  # Docker 的 .Args 不含可执行文件 (.Path)，不能直接用它替换整条命令。
  if [ -n "$args" ]; then out="${out%% *} $args"; fi
  printf '%s%s%s' "$out" "$US" "$(trim "$out $env")"
}

# 真路径（解开符号链接、去掉尾斜杠）：readlink -f 优先；macOS 自带的 BSD readlink 老版本没有 -f，
# 退回 cd && pwd -P（bash 3.2 上必须能跑）。解析不了就原样返回 —— 调用方会把它当「可能不存在」的路径用。
real_path() {
  local p="$1" out head
  [ -n "$p" ] || return 0
  p="${p%/}"
  [ -n "$p" ] || p=/
  out="$(readlink -f "$p" 2>/dev/null)" && [ -n "$out" ] && { printf '%s' "$out"; return 0; }
  if [ -d "$p" ]; then
    ( cd "$p" 2>/dev/null && pwd -P ) && return 0
  elif [ -d "${p%/*}" ]; then
    head="$( cd "${p%/*}" 2>/dev/null && pwd -P )" || head=""
    [ -n "$head" ] && { printf '%s/%s' "$head" "${p##*/}"; return 0; }
  fi
  printf '%s' "$p"
}

DM_LOADED=""; DM_DEST=(); DM_SRC=()

# 读一次容器的 .Mounts（懒加载：只有 hint 看着像容器内路径时才花这次 docker 调用）
load_mounts() {  # 容器名
  local name="$1" raw rest head d s kd re_s
  [ "$DM_LOADED" = "$name" ] && return 0
  DM_LOADED="$name"; DM_DEST=(); DM_SRC=()
  raw="$(docker inspect -f '{{json .Mounts}}' "$name" 2>/dev/null)"
  [[ "$raw" == *'"Destination"'* ]] || return 0
  kd='"Destination"'
  re_s='"Source"[[:space:]]*:[[:space:]]*"([^"]*)"'
  rest="$raw"
  # 按 "Destination" 切开：同一段里最后一个 "Source" 就是这一项挂载的宿主机路径（docker 的 key 顺序是 Source 在前）
  while [[ "$rest" == *"$kd"* ]]; do
    head="${rest%%"$kd"*}"
    rest="${rest#*"$kd"}"
    s=""
    while [[ "$head" =~ $re_s ]]; do
      s="${BASH_REMATCH[1]}"
      head="${head#*"${BASH_REMATCH[0]}"}"
    done
    d=""
    [[ "$rest" =~ ^[[:space:]]*:[[:space:]]*\"([^\"]*)\" ]] && d="${BASH_REMATCH[1]}"
    [ -n "$d" ] && [ -n "$s" ] || continue
    DM_DEST+=("${d%/}"); DM_SRC+=("${s%/}")
  done
}

# 容器内路径 → 宿主机路径：按 .Mounts 做最长前缀匹配（容器内 /models/x 落在 Destination=/models 下 → Source/x）。
# 为什么必须映射：-v /DATA/Model:/models 这种映射只有 .Mounts 知道，直接拿容器内路径去算 hf_dir_bytes 永远读不到，
# 于是宿主机上明明有权重的容器被误判成「本机没有权重」。尾斜杠和符号链接都要处理（Source 常是链接，
# 按链接字面拼出来的路径照样能读，但算 configured / 比前缀时容易错，所以最后统一按真路径输出）。
# 映射不到输出空串，调用方退回原来「按容器内路径直接猜」的逻辑。
map_container_path() {  # 容器内路径 容器名
  local p="${1%/}" name="$2" i d suffix best="" best_len=0 out
  [ -n "$p" ] || return 0
  load_mounts "$name"
  [ "${#DM_DEST[@]}" -gt 0 ] || return 0
  for i in "${!DM_DEST[@]}"; do
    d="${DM_DEST[$i]}"
    [ -n "$d" ] || continue
    if [ "$p" = "$d" ]; then
      suffix=""
    else
      # 前缀判断用参数展开：它不受脚本顶部 nocasematch 影响（Linux 上路径区分大小写）。
      # 删完等于原文 → 压根不是前缀；删完不是 / 开头 → 是 /DATA 撞上 /DATAX 这种半截匹配，都不算。
      suffix="${p#"$d"}"
      [ "$suffix" = "$p" ] && continue
      [ -n "$suffix" ] && [ "${suffix#/}" = "$suffix" ] && continue
    fi
    if [ "${#d}" -gt "$best_len" ]; then best="$i"; best_len="${#d}"; fi
  done
  [ -n "$best" ] || return 0
  suffix="${p#"${DM_DEST[$best]}"}"
  out="$(real_path "${DM_SRC[$best]}$suffix")"
  [ -n "$out" ] || out="${DM_SRC[$best]}$suffix"
  printf '%s' "$out"
}

# 明显的「不是聊天补全服务」的模型容器：视频 / 图像 / 语音 / 嵌入 / 重排。
# 判据是能看到的真实命令（Entrypoint/Cmd/Args）加上镜像名，不看容器名 —— 容器名是用户随手起的，
# heyi-fasth3 这种从名字上根本看不出跑的是视频生成。临时要排查：DETECT_INCLUDE_NON_CHAT=1。
not_chat_service() {
  case "$1" in
    *fastvideo*|*comfyui*|*comfy-ui*|*whisper*|*faster-whisper*|*tts*|*text-to-speech*|*embedding*|*embed-*|*rerank*|*cross-encoder*|*stable-diffusion*|*sdxl*|*diffusers*|*text-to-image*|*image-to-video*) return 0 ;;
    *--task=embed*|*--task=rerank*) return 0 ;;                        # vllm / sglang 用同一个二进制做嵌入、重排：
    *--task[[:space:]]embed*|*--task[[:space:]]rerank*) return 0 ;;    # 任务名比目录名更准（不能写成 [= ]：那是排序字符类）
  esac
  return 1
}

include_non_chat() {
  case "${DETECT_INCLUDE_NON_CHAT:-}" in
    1|true|yes|on) return 0 ;;
  esac
  return 1
}

# 镜像名本身像模型（不是 vllm/ollama 这类引擎镜像）时才拿来当 hint
docker_model_hint() {  # 镜像 已解析的模型线索
  local h
  h="$(hint_from_args "$2")"
  if [ -z "$h" ] && [ -z "$(kind_from_image "$1")" ]; then h="$1"; fi
  printf '%s' "$h"
}

scan_docker() {
  have docker || return 0
  local out rows
  out="$(docker ps -a --no-trunc --format '{{json .}}' 2>/dev/null)" || return 0
  [ -n "$out" ] || return 0
  rows="$(docker_rows "$out")"
  [ -n "$rows" ] || return 0
  # 两遍扫：先把在跑 / 加载中的收下来（state=running/starting），再收停着的。
  # 顺序很重要：同一类型的崩溃容器和正在重新加载的容器同时存在时，占住「本机已有大模型」这个位置的必须是加载中的那个，
  # 不能让停着的先按类型把槽位占了（停着的按 SEEN_KINDS 去重，在跑的不按类型去重——占不同端口的同类引擎都要列出来）。
  docker_scan_pass "$rows" 1
  docker_scan_pass "$rows" 0
}

docker_scan_pass() {  # 容器行 1=只收在跑/加载中 0=只收停着的
  local rows="$1" want="$2" name image state status ports command kind launch port url hint alias cmdline clues mapped frac up body parsed models err path
  while IFS="$US" read -r name image state status ports command; do
    [ -n "$name" ] || continue
    up=0
    case "$state" in running) up=1 ;; "") case "$status" in Up*) up=1 ;; esac ;; esac
    [ "$up" = "$want" ] || continue
    # Compose 项目名会出现在整组容器上。只认引擎镜像或真正执行的服务端命令。
    # ps 没有完整命令时，从 inspect 还原；否则先排除无关容器，避免逐个 inspect。
    if [ -z "$command" ]; then
      IFS="$US" read -r cmdline clues <<< "$(docker_cmd_line "$name")"
    fi
    launch="$(kind_from_command "${command:-$cmdline}")" || { [ "$?" = 2 ] && continue; }
    kind="$(kind_from_image "$image")"
    kind="${kind:-$launch}"
    [ -n "$kind" ] || continue
    if [ -n "$command" ]; then
      IFS="$US" read -r cmdline clues <<< "$(docker_cmd_line "$name")"
    fi
    # 镜像名里带 sglang 不等于它在提供 /v1/chat/completions（sglang 的 fastvideo 这类变体是视频/多模态生成），
    # 所以按「能看到的真实命令」排除，而不是只看镜像名
    if ! include_non_chat && not_chat_service "$cmdline $command $image"; then
      continue
    fi
    # 在跑的容器不再跳过（原来这一步就是 P11 的病根：SGLang 的 10814 明明在提供 /v1/models，前端却什么都看不到）：
    # 端口按 host 网络 --port / PortBindings / Ports 三层解析，再真探一次 /v1/models。
    port="$(docker_engine_port "$name" "$cmdline" "$ports")"
    url=""
    [ -n "$port" ] && url="http://$HOST:$port/v1"
    hint="$(docker_model_hint "$image" "$clues")"
    alias="$(alias_from_args "$cmdline")"
    frac="$(arg_mem_fraction "$cmdline")"
    # hint 是容器内路径（/models/x）时先按 .Mounts 映射回宿主机，再用宿主机路径去算 hf_dir_bytes
    if [ -n "$hint" ] && [ "${hint#/}" != "$hint" ]; then
      mapped="$(map_container_path "$hint" "$name")"
      [ -n "$mapped" ] && hint="$mapped"
    fi
    if [ "$want" = 1 ]; then
      body=""; parsed=""; models=""
      if [ "$kind" = ollama ]; then path=/api/tags; else path=/v1/models; fi
      [ -n "$url" ] && body="$(http_get "${url%/v1}$path")"
      if [ -n "$body" ]; then
        parsed="$(parse_models "$kind" "$body")" && models="${parsed#*"$TAB"}"
      fi
      if [ -n "$models" ]; then
        add_engine "$kind" "$url" "$models" running "" "$hint" "$alias" "$frac"
      else
        # 容器 Up、端口还没响应（模型正在读进显存）：标 starting，占住「本机已有大模型」的位置，
        # 免得用户在这几分钟里又点一次启动、第二个大模型把显存挤爆
        add_engine "$kind" "$url" "" starting "" "$hint" "$alias" "$frac"
      fi
      continue
    fi
    # 不在这里按 SEEN_KINDS 截断（去重只在 add_engine 一处做）：先解析出宿主端口和 model_hint，停着的容器才不会被提前丢掉
    err="$(docker_last_error "$name" "$state")"
    add_engine "$kind" "$url" "" stopped "docker start $name" "$hint" "$alias" "$frac" "$err"
  done <<< "$rows"
}

# ---------- 机器信息 ----------

HAS_NVIDIA=0; GPU_INFO=""; OS_NAME=""; CPU_CORES=0; MEM_GB=0; DISK_FREE_GB=0
# has_gpu / gpu_vendor：Strata 支持的显卡（NVIDIA / AMD 的 RX、PRO、Instinct、Strix Halo / Intel Arc / Apple 芯片）；has_nvidia 保持原义，老客户端照常读
HAS_GPU=0; GPU_VENDOR=""; UNIFIED=0

GPU_IDX=(); GPU_NAME=(); GPU_TOTAL=(); GPU_FREE=(); MEM_AVAIL_KB=""

# gpu_info 和 install_core.sh 里的格式一致：同型号合并成「N× 型号 (显存)」，不同型号逗号隔开，显存四舍五入到 GB；
# 同时把每张卡的 index/总显存/空闲显存（MB）记下来给 resources.gpus 和 auto_start 用，读不到的数填空（输出 null）
detect_gpu() {
  have nvidia-smi || return 0
  local out l f rest idx name total free desc i found uniq=() cnt=() parts=""
  out="$(nvidia-smi --query-gpu=index,name,memory.total,memory.free --format=csv,noheader,nounits 2>/dev/null)" || return 0
  while IFS= read -r l; do
    [ -n "$(trim "$l")" ] || continue
    idx="$(trim "${l%%,*}")"; rest="${l#*,}"
    [[ "$l" == *,* ]] || rest=""
    free=""; total=""
    if [[ "$rest" == *,*,* ]]; then
      free="$(trim "${rest##*,}")"; rest="${rest%,*}"
      total="$(trim "${rest##*,}")"; rest="${rest%,*}"
    fi
    name="$(trim "$rest")"
    [[ "$idx" =~ ^[0-9]+$ ]] || idx=""
    [[ "$total" =~ ^[0-9]+$ ]] || total=""
    [[ "$free" =~ ^[0-9]+$ ]] || free=""
    [ -n "$name" ] || name="$(trim "$l")"
    GPU_IDX+=("$idx"); GPU_NAME+=("$name"); GPU_TOTAL+=("$total"); GPU_FREE+=("$free")
    if [ -n "$total" ]; then desc="$name ($(( (total + 512) / 1024 )) GB)"; else desc="$name"; fi
    found=0
    for i in "${!uniq[@]}"; do
      if [ "${uniq[$i]}" = "$desc" ]; then cnt[$i]=$(( cnt[i] + 1 )); found=1; break; fi
    done
    [ "$found" = 1 ] || { uniq+=("$desc"); cnt+=(1); }
  done <<< "$out"
  [ "${#uniq[@]}" -gt 0 ] || return 0
  for i in "${!uniq[@]}"; do
    if [ "${cnt[$i]}" -gt 1 ]; then desc="${cnt[$i]}× ${uniq[$i]}"; else desc="${uniq[$i]}"; fi
    parts="${parts:+$parts, }$desc"
  done
  HAS_NVIDIA=1; GPU_INFO="$parts"
}

# NVIDIA 之外的 GPU：Apple 芯片（统一内存）、Linux 上的 AMD / Intel Arc（读 /sys/class/drm；名称不在 Strata 支持清单里的不算）。要在 detect_mem 之后调用（Mac 的显存就是内存）
detect_gpu_extra() {
  local s a chip base d c v name bytes slot mb desc line
  if [ "$HAS_NVIDIA" = 1 ]; then HAS_GPU=1; GPU_VENDOR=nvidia; return 0; fi
  s="${DETECT_UNAME_S:-$(uname -s 2>/dev/null)}"
  if [ "$s" = Darwin ]; then
    chip="${DETECT_CHIP:-$(sysctl -n machdep.cpu.brand_string 2>/dev/null)}"
    if [[ "$chip" == Apple* ]]; then
      HAS_GPU=1; GPU_VENDOR=apple; UNIFIED=1
      GPU_INFO="${chip}（${MEM_GB} GB 统一内存）"
      GPU_IDX+=(0); GPU_NAME+=("$chip"); GPU_TOTAL+=("$(( MEM_GB * 1024 ))"); GPU_FREE+=("")
    fi
    return 0
  fi
  [ "$s" = Linux ] || return 0
  base="${DETECT_DRM_DIR:-/sys/class/drm}"
  for d in "$base"/card[0-9]*/device; do
    [ -r "$d/vendor" ] || continue
    c="${d%/device}"; c="${c##*/}"; case "$c" in card*-*) continue ;; esac
    v=""; read -r v < "$d/vendor" 2>/dev/null; v="$(trim "$v")"
    case "$v" in 0x1002|0x8086) ;; *) continue ;; esac
    name=""; [ -r "$d/product_name" ] && { IFS= read -r name < "$d/product_name" 2>/dev/null; name="$(trim "$name")"; }
    if [ -z "$name" ] && have lspci && [ -z "${DETECT_DRM_DIR:-}" ]; then
      slot="$(readlink -f "$d" 2>/dev/null)"; slot="${slot##*/}"
      [ -n "$slot" ] && name="$(trim "$(lspci -s "$slot" 2>/dev/null | head -1 | sed -e 's/^[^ ]* [^:]*: //' -e 's/ (rev .*//')")"
    fi
    [ -n "$name" ] || continue
    if [ "$v" = 0x1002 ]; then
      [[ "$name" =~ rx\ *[679][0-9][0-9][0-9]|radeon\ pro|ai\ pro|instinct|8060s|ryzen\ ai\ max|strix\ halo|r9700|w7[0-9][0-9][0-9] ]] || continue
      line=amd
    else
      [[ "$name" =~ arc|battlemage|alchemist|dg2|bmg ]] || continue
      line=intel
    fi
    [ -z "$GPU_VENDOR" ] || [ "$GPU_VENDOR" = "$line" ] || continue   # 混插时只报第一种
    bytes=""; [ -r "$d/mem_info_vram_total" ] && { read -r bytes < "$d/mem_info_vram_total" 2>/dev/null; bytes="$(trim "$bytes")"; }
    mb=""; [[ "$bytes" =~ ^[0-9]+$ ]] && mb=$(( bytes / 1048576 ))
    HAS_GPU=1; GPU_VENDOR="$line"
    GPU_IDX+=("${#GPU_IDX[@]}"); GPU_NAME+=("$name"); GPU_TOTAL+=("$mb"); GPU_FREE+=("")
    if [ -n "$mb" ]; then desc="$name ($(( (mb + 512) / 1024 )) GB)"; else desc="$name"; fi
    GPU_INFO="${GPU_INFO:+$GPU_INFO, }$desc"
  done
}

detect_os() {
  local k v n="" vid="" pn=""
  if [ -r "$OS_RELEASE" ]; then
    while IFS='=' read -r k v || [ -n "$k" ]; do
      v="${v%\"}"; v="${v#\"}"; v="${v%\'}"; v="${v#\'}"
      case "$k" in
        NAME) n="$v" ;;
        VERSION_ID) vid="$v" ;;
        PRETTY_NAME) pn="$v" ;;
      esac
    done 2>/dev/null < "$OS_RELEASE"
  fi
  OS_NAME="$pn"
  [ -n "$OS_NAME" ] || OS_NAME="$(trim "$n $vid")"
  if [ -z "$OS_NAME" ] && have sw_vers; then
    OS_NAME="$(trim "$(sw_vers -productName 2>/dev/null) $(sw_vers -productVersion 2>/dev/null)")"
  fi
  if [ -z "$OS_NAME" ] && have uname; then
    OS_NAME="$(trim "$(uname -sr 2>/dev/null)")"
  fi
  [ -n "$OS_NAME" ] || OS_NAME="unknown"
}

detect_cpu() {
  local v="" l c=0
  have nproc && v="$(nproc 2>/dev/null)"
  [[ "$v" =~ ^[0-9]+$ ]] || { have getconf && v="$(getconf _NPROCESSORS_ONLN 2>/dev/null)"; }
  if ! [[ "$v" =~ ^[0-9]+$ ]] && [ -r /proc/cpuinfo ]; then
    while IFS= read -r l; do [[ "$l" == processor* ]] && c=$((c + 1)); done 2>/dev/null < /proc/cpuinfo
    [ "$c" -gt 0 ] && v="$c"
  fi
  [[ "$v" =~ ^[0-9]+$ ]] || { have sysctl && v="$(sysctl -n hw.ncpu 2>/dev/null)"; }
  v="$(trim "$v")"
  [[ "$v" =~ ^[0-9]+$ ]] && CPU_CORES="$v"
}

detect_mem() {
  local k v rest b
  if [ -r "$MEMINFO" ]; then
    while read -r k v rest; do
      [[ "$v" =~ ^[0-9]+$ ]] || continue
      case "$k" in
        MemTotal:) MEM_GB=$(( (v + 524288) / 1048576 )) ;;
        MemAvailable:) MEM_AVAIL_KB="$v" ;;
      esac
    done 2>/dev/null < "$MEMINFO"
  fi
  if [ "$MEM_GB" = 0 ] && have sysctl; then
    b="$(trim "$(sysctl -n hw.memsize 2>/dev/null)")"
    [[ "$b" =~ ^[0-9]+$ ]] && MEM_GB=$(( (b + 536870912) / 1073741824 ))
  fi
}

detect_disk() {
  local out fs blocks used avail rest last=""
  have df || return 0
  out="$(df -Pk "${HOME:-/}" 2>/dev/null)" || return 0
  while IFS= read -r l; do [ -n "$l" ] && last="$l"; done <<< "$out"
  read -r fs blocks used avail rest <<< "$last"
  [[ "$avail" =~ ^[0-9]+$ ]] && DISK_FREE_GB=$(( (avail + 524288) / 1048576 ))
}

# ---------- 本机权重 ----------

RS=$'\x1d'    # local_models 记录之间的分隔符（记录内字段用 FS）

# 文件字节长度（跟随符号链接；GNU stat → BSD stat → wc -c），读不到输出空
file_size() {
  local s
  s="$(stat -L -c %s "$1" 2>/dev/null)" && [[ "$s" =~ ^[0-9]+$ ]] && { echo "$s"; return; }
  s="$(stat -L -f %z "$1" 2>/dev/null)" && [[ "$s" =~ ^[0-9]+$ ]] && { echo "$s"; return; }
  s="$(trim "$(wc -c < "$1" 2>/dev/null)")"
  [[ "$s" =~ ^[0-9]+$ ]] && echo "$s"
}

# HF 格式目录（config.json + *.safetensors/*.bin）的权重字节数；不是 HF 目录返回 1，有文件读不到大小输出空
hf_dir_bytes() {
  local d="${1%/}" f s total=0 any=0 unknown=0
  [ -f "$d/config.json" ] || return 1
  for f in "$d"/*.safetensors "$d"/*.bin; do
    [ -e "$f" ] || continue
    any=1
    s="$(file_size "$f")"
    if [ -n "$s" ]; then total=$(( total + s )); else unknown=1; fi
  done
  [ "$any" = 1 ] || return 1
  if [ "$unknown" = 1 ]; then echo ""; else echo "$total"; fi
}

# Ollama manifest 里 layers[].size 之和；不是 manifest 返回 1
manifest_bytes() {
  local t total=0 re='"size"[[:space:]]*:[[:space:]]*([0-9]+)'
  t="$(<"$1")" 2>/dev/null || return 1
  [[ "$t" == *'"layers"'* ]] || return 1
  t="${t#*\"layers\"}"
  while [[ "$t" =~ $re ]]; do
    total=$(( total + BASH_REMATCH[1] ))
    t="${t#*"${BASH_REMATCH[0]}"}"
  done
  echo "$total"
}

# 三类本机权重各扫一次：HF 缓存、Ollama manifests、LM Studio 的 gguf；每项 名字<FS>路径<FS>字节数
HF_LIST=(); OLLAMA_LIST=(); LMS_LIST=()

scan_weights() {
  local hub repo snap name b root f rest ns tag label seen=" "
  hub="${HF_HOME:-${HOME:-/nonexistent}/.cache/huggingface}/hub"
  if [ -d "$hub" ]; then
    for repo in "$hub"/models--*; do
      [ -d "$repo" ] || continue
      name="${repo##*/models--}"; name="${name/--//}"
      for snap in "$repo"/snapshots/*/; do
        [ -d "$snap" ] || continue
        b="$(hf_dir_bytes "$snap")" || continue
        HF_LIST+=("$name$FS${snap%/}$FS$b")
        break
      done
    done
  fi
  for root in "${OLLAMA_MODELS:-${HOME:-/nonexistent}/.ollama/models}" /usr/share/ollama/.ollama/models; do
    [ -d "$root/manifests/registry.ollama.ai" ] || continue
    for f in "$root"/manifests/registry.ollama.ai/*/*/*; do
      [ -f "$f" ] || continue
      tag="${f##*/}"; rest="${f%/*}"; name="${rest##*/}"; rest="${rest%/*}"; ns="${rest##*/}"
      if [ "$ns" = library ]; then label="$name:$tag"; else label="$ns/$name:$tag"; fi
      [[ "$seen" == *" $label "* ]] && continue
      b="$(manifest_bytes "$f")" || continue
      seen="$seen$label "
      OLLAMA_LIST+=("$label$FS$f$FS$b")
    done
  done
  for root in "${HOME:-/nonexistent}/.lmstudio/models" "${HOME:-/nonexistent}/.cache/lm-studio/models"; do
    [ -d "$root" ] || continue
    for f in "$root"/*/*/*.gguf "$root"/*/*.gguf; do
      [ -f "$f" ] || continue
      LMS_LIST+=("${f##*/}$FS$f$FS$(file_size "$f")")
    done
  done
}

# 本机权重是不是启动参数里配的那个：名字、路径或 basename 对得上（不分大小写）
is_configured() {  # hint 名字 路径
  local h="${1%/}" n="$2" p="${3%/}"
  [ -n "$h" ] || return 1
  [[ "$n" == "$h" || "$p" == "$h" || "${p##*/}" == "${h##*/}" || "${n##*/}" == "${h##*/}" ]]
}

# 明显不是聊天 / LLM 的权重：ASR（Whisper / Parakeet / SenseVoice）、TTS（CosyVoice / Kokoro）、
# 嵌入 / 重排（BERT / BGE / reranker）、视觉 / 音频编码器（CLIP / SigLIP / wav2vec / HuBERT）。
# 名字先过常见模式；HF 权重目录再读 config.json 顶层 model_type / architectures（嵌套的 vision_config 不算，
# 只看第一次出现的顶层字段）。显式配置（configured=1）的模型永远保留，不误杀用户指给引擎的权重。
non_chat_model() {  # 名字 路径
  local n p cfg raw t arch
  n="$(lower "$1")"; p="$2"
  case "$n" in
    *whisper*|*parakeet*|*sensevoice*|*cosyvoice*|*kokoro*|*bge-*|*bge_*|*reranker*|*rerank*|*embed*|*text-to-speech*|*tts*|*stable-diffusion*|*sdxl*|*diffusers*|*wav2vec*|*hubert*|*siglip*|*clip-vit*|*/clip/*|*openai/clip*|*sentence-transformers*) return 0 ;;
  esac
  cfg=""
  if [ -d "$p" ] && [ -f "$p/config.json" ]; then cfg="$p/config.json"
  elif [ -f "$p" ] && [ -f "${p%/*}/config.json" ]; then cfg="${p%/*}/config.json"
  fi
  [ -n "$cfg" ] && [ -r "$cfg" ] || return 1
  raw="$(tr -d '\n\r\t' < "$cfg" 2>/dev/null || true)"
  [ -n "$raw" ] || return 1
  t="$(printf '%s' "$raw" | grep -o '"model_type"[[:space:]]*:[[:space:]]*"[^"]*"' | head -1 || true)"
  arch="$(printf '%s' "$raw" | grep -o '"architectures"[[:space:]]*:[[:space:]]*\[[^]]*\]' | head -1 || true)"
  [ -n "$t$arch" ] || return 1
  t="$(lower "$t $arch")"
  case "$t" in
    *whisper*|*wav2vec*|*hubert*|*roberta*|*bert*|*clip*|*siglip*|*bge*|*rerank*|*parakeet*|*sensevoice*|*cosyvoice*|*kokoro*|*speecht5*) return 0 ;;
  esac
  return 1
}

# local_models_for kind hint → 记录用 RS 连起来，每条 名字<FS>路径<FS>字节数<FS>configured(1/0)
local_models_for() {
  local kind="$1" hint="$2" out="" item n p b c rest paths=" " f cands=()
  case "$kind" in
    strata|vllm|sglang|tgi)
      if [ -n "$hint" ] && [ -d "$hint" ]; then
        b="$(hf_dir_bytes "$hint")" && { n="${hint%/}"; cands+=("${n##*/}$FS$n$FS$b"); }
      fi
      cands+=("${HF_LIST[@]}") ;;
    llamacpp|lmstudio)
      if [ -n "$hint" ] && [ -f "$hint" ] && [[ "$hint" == *.gguf ]]; then
        cands+=("${hint##*/}$FS$hint$FS$(file_size "$hint")")
      elif [ -n "$hint" ] && [ -d "$hint" ]; then
        for f in "${hint%/}"/*.gguf; do [ -f "$f" ] && cands+=("${f##*/}$FS$f$FS$(file_size "$f")"); done
      fi
      [ "$kind" = lmstudio ] && cands+=("${LMS_LIST[@]}") ;;
    ollama) cands+=("${OLLAMA_LIST[@]}") ;;
  esac
  for item in "${cands[@]}"; do
    [ -n "$item" ] || continue
    n="${item%%"$FS"*}"; rest="${item#*"$FS"}"; p="${rest%%"$FS"*}"; b="${rest#*"$FS"}"
    [[ "$paths" == *" $p "* ]] && continue
    paths="$paths$p "
    if is_configured "$hint" "$n" "$p"; then c=1; else c=0; fi
    if [ "$c" != 1 ] && non_chat_model "$n" "$p"; then continue; fi
    out="${out:+$out$RS}$n$FS$p$FS$b$FS$c"
  done
  printf '%s' "$out"
}

# ---------- 停着的引擎能不能直接拉起来 ----------

display_name() {
  case "$1" in
    strata) echo Strata ;; vllm) echo vLLM ;; sglang) echo SGLang ;; ollama) echo Ollama ;;
    lmstudio) echo "LM Studio" ;; llamacpp) echo llama.cpp ;; tgi) echo TGI ;; *) echo 推理引擎 ;;
  esac
}

gb_tenths() { echo $(( ($1 * 10 + 536870912) / 1073741824 )); }   # 字节 → 0.1 GB 为单位（四舍五入）
fmt_tenths() { echo "$(( $1 / 10 )).$(( $1 % 10 ))"; }
mb_gb() { echo $(( ($1 + 512) / 1024 )); }                          # MB → GB（四舍五入）

# auto_check kind 模型名 字节数 → AS_OK / AS_REASON（只在已经选定一个本机模型时调用）
auto_check() {
  local kind="$1" model="$2" bytes="$3" factor need_mb free_mb=0 have_free=0 i size
  AS_OK=false
  if [ -z "$bytes" ]; then AS_REASON="读不到模型大小，先问你"; return; fi
  factor="$(to_milli "$AUTO_START_MEM_FACTOR")" || factor=1200
  need_mb=$(( bytes * factor / 1000 / 1048576 ))
  size="$(fmt_tenths "$(gb_tenths "$bytes")")"
  for i in "${!GPU_IDX[@]}"; do
    [ -n "${GPU_FREE[$i]}" ] || continue
    have_free=1; free_mb=$(( free_mb + GPU_FREE[i] ))
  done
  case "$kind" in
    strata|vllm|sglang|tgi)
      if [ "$have_free" = 0 ]; then
        if [ "${#GPU_IDX[@]}" -gt 0 ]; then AS_REASON="$(display_name "$kind") 需要显卡，读不到空闲显存"
        else AS_REASON="$(display_name "$kind") 需要显卡，没检测到 nvidia-smi"; fi
        return
      fi ;;
  esac
  if [ "$have_free" = 1 ]; then
    if [ "$need_mb" -gt "$free_mb" ]; then
      AS_REASON="需要约 $(fmt_tenths $(( (need_mb * 10 + 512) / 1024 ))) GB 显存，空闲 $(mb_gb "$free_mb") GB"; return
    fi
    AS_OK=true; AS_REASON="$model 约 $size GB，空闲显存 $(mb_gb "$free_mb") GB，足够"; return
  fi
  if [ -z "$MEM_AVAIL_KB" ]; then AS_REASON="读不到显存或内存，先问你"; return; fi
  if [ "$need_mb" -gt $(( MEM_AVAIL_KB / 1024 )) ]; then
    AS_REASON="需要约 $(fmt_tenths $(( (need_mb * 10 + 512) / 1024 ))) GB 内存，可用 $(( MEM_AVAIL_KB / 1048576 )) GB"; return
  fi
  AS_OK=true; AS_REASON="$model 约 $size GB，可用内存 $(( MEM_AVAIL_KB / 1048576 )) GB，足够"
}

# 每个引擎：local_models / selected_model / needs_choice；停着的再给 auto_start。判断顺序：
# 已有引擎在跑（含正在加载的）→ 本机没权重 → 多个模型让用户选 → 按所选模型大小 × AUTO_START_MEM_FACTOR 比空闲显存或内存
E_LM=(); E_SEL=(); E_CHOICE=(); E_AUTO=(); E_REASON=()
GUIDE_CASE=""; GUIDE_TEXT=""

fill_auto() {
  local i busy_name="" lm n cnt one rest b ok=0 hints="" name cfgsize
  for i in "${!E_KIND[@]}"; do
    # busy 的判据是「这台机器上已经有一个大模型占着」：端口已经在服务，或者容器刚起、模型正在读进显存（starting）
    case "${E_STATE[$i]}" in running|starting) busy_name="$(display_name "${E_KIND[$i]}")"; break ;; esac
  done
  for i in "${!E_KIND[@]}"; do
    E_SEL[$i]=""; E_CHOICE[$i]=false; E_LM[$i]=""; E_AUTO[$i]=""; E_REASON[$i]=""
    # 本机权重对每种状态都要扫：容器配了 --model-path 时，那个路径就是它的权重，
    # 不能因为机器上还躺着 whisper 这类小模型凑出「多个模型」就把权重大小降级成 null（vLLM 的 OOM 预检就是被这个绕过的）
    lm="$(local_models_for "${E_KIND[$i]}" "${E_HINT[$i]}")"
    E_LM[$i]="$lm"
    cnt=0
    if [ -n "$lm" ]; then
      local IFS="$RS"
      for one in $lm; do cnt=$((cnt + 1)); done
      unset IFS
      [ "$cnt" -gt 0 ] && ok=1
    fi
    cfgsize=""
    if [ "$cnt" -gt 0 ]; then
      # 配置的那个模型（configured=1）永远排最前（local_models_for 已经这么排了）：它就是容器真正在加载的权重
      one="${lm%%"$RS"*}"
      rest="${one#*"$FS"}"; rest="${rest#*"$FS"}"; cfgsize="${rest%%"$FS"*}"
      [ "${one##*"$FS"}" = 1 ] || cfgsize=""
    fi
    case "${E_STATE[$i]}" in
      running)
        cnt=0; one=""
        local IFS="$SEP"
        for n in ${E_MODELS[$i]}; do [ -n "$n" ] && { cnt=$((cnt + 1)); one="$n"; }; done
        unset IFS
        [ "$cnt" = 1 ] && E_SEL[$i]="$one"
        [ "$cnt" -gt 1 ] && E_CHOICE[$i]=true
        [ "$cnt" -gt 0 ] && ok=1   # 有引擎在服务、里面有能聊的模型：不再给「本机没有权重」的引导
        continue ;;
      starting)
        # 正在加载：不提供「自动拉起」，但要让界面和 busy 规则知道这台机器已经被占了
        E_AUTO[$i]=false
        E_REASON[$i]="$(display_name "${E_KIND[$i]}") 正在加载模型（端口还没就绪），等它起来再操作"
        continue ;;
    esac
    if [ "$cnt" = 1 ]; then E_SEL[$i]="${lm%%"$FS"*}"; fi
    [ "$cnt" -gt 1 ] && [ -n "$cfgsize" ] && E_SEL[$i]="${lm%%"$FS"*}"
    [ "$cnt" -gt 1 ] && [ -z "$cfgsize" ] && E_CHOICE[$i]=true
    if [ -n "$busy_name" ]; then
      AS_OK=false; AS_REASON="已经有 $busy_name 在运行（或正在加载），不自动再启动一个"
    elif [ "$cnt" = 0 ]; then
      AS_OK=false
      if [ -n "${E_HINT[$i]}" ]; then AS_REASON="配置的模型 ${E_HINT[$i]} 本机没有权重，需要先下载"
      else AS_REASON="本机没有找到 $(display_name "${E_KIND[$i]}") 能用的模型权重"; fi
    elif [ "$cnt" -gt 1 ]; then
      AS_OK=false; AS_REASON="本机有 $cnt 个模型，请选择要用哪个"
    else
      rest="${lm#*"$FS"}"; rest="${rest#*"$FS"}"; b="${rest%%"$FS"*}"
      auto_check "${E_KIND[$i]}" "${E_SEL[$i]}" "$b"
    fi
    E_AUTO[$i]="$AS_OK"; E_REASON[$i]="$AS_REASON"
  done
  [ "$ok" = 1 ] && return 0
  if [ "${#E_KIND[@]}" = 0 ]; then
    GUIDE_CASE=no_engine
    if [ "$HAS_NVIDIA" = 1 ]; then
      GUIDE_TEXT="这台机器有 NVIDIA 显卡，但没检测到推理引擎（Strata、vLLM、SGLang、Ollama、llama.cpp 等）。可以点「安装推理引擎」让 Familiar 装上 Strata 和合适的模型（要下载几十 GB，界面会写预计多久）；已经装在别处的引擎启动后点「重新检测」。等的这段时间可以先填 API key 或共享算力口令用着。"
    elif [ "$GPU_VENDOR" = amd ]; then
      GUIDE_TEXT="这台机器有 AMD 显卡，但没检测到推理引擎（Strata、vLLM、SGLang、Ollama、llama.cpp 等）。可以点「安装推理引擎」，Familiar 会先告诉你这张卡放不放得下 Strata 的模型、要下载多少；已经装在别处的引擎启动后点「重新检测」。等的这段时间可以先填 API key 或共享算力口令用着。"
    elif [ "$GPU_VENDOR" = apple ]; then
      GUIDE_TEXT="这台 Mac 是 Apple 芯片，但没检测到推理引擎（Strata、Ollama、LM Studio、llama.cpp 等）。可以点「安装推理引擎」，Familiar 会先按统一内存告诉你放不放得下 Strata 的模型、要下载多少（几十 GB）；放不下就填 API key 或朋友分享的算力链接用云端模型。已经装在别处的引擎启动后点「重新检测」。"
    elif [ "$GPU_VENDOR" = intel ]; then
      GUIDE_TEXT="这台机器有 Intel Arc 显卡，但没检测到推理引擎。Strata 在 Arc 上要你自己准备好 GGUF 权重文件夹再启动，Familiar 不能一键装；已经装好的引擎启动后点「重新检测」。先填 API key 或朋友分享的算力链接用着。"
    else
      GUIDE_TEXT="这台机器没有 NVIDIA 显卡，也没检测到推理引擎，跑不了本地大模型。填一个服务商的 API key 或朋友分享的共享算力口令就能开始；局域网里别的机器上有引擎的话，「让 Familiar 帮我配」会把它找出来。"
    fi
    return 0
  fi
  GUIDE_CASE=no_weights
  for i in "${!E_KIND[@]}"; do
    name="$(display_name "${E_KIND[$i]}")"
    case "${E_KIND[$i]}" in
      ollama) one="检测到 ${name}，但本机没有模型，先运行 ollama pull ${E_HINT[$i]:-qwen2.5:7b} 下载" ;;
      llamacpp|lmstudio)
        if [ -n "${E_HINT[$i]}" ]; then one="检测到 ${name}，配置的模型 ${E_HINT[$i]} 本机没有，先下载对应的 .gguf 文件放到这个路径"
        else one="检测到 ${name}，但本机没有 .gguf 模型文件，先下载一个（例如从 Hugging Face）并在启动参数里用 -m 指向它"; fi ;;
      *)
        if [ -n "${E_HINT[$i]}" ]; then one="检测到 ${name}，配置的模型 ${E_HINT[$i]} 本机没有权重，先用 huggingface-cli download <仓库名> 下载（${E_HINT[$i]} 对应的 Hugging Face 仓库）"
        else one="检测到 ${name}，但本机没有它能用的模型权重，先用 huggingface-cli download <仓库名> 下载，例如 Qwen/Qwen2.5-7B-Instruct"; fi ;;
    esac
    hints="${hints:+${hints}；}$one"
  done
  GUIDE_TEXT="${hints}。下载完重新检测。"
}

# ---------- 输出 ----------

emit_python() {
  local i
  {
    for i in "${!E_KIND[@]}"; do
      printf 'E\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "${E_KIND[$i]}" "${E_URL[$i]}" "${E_MODELS[$i]}" "${E_STATE[$i]}" \
        "${E_CMD[$i]}" "${E_HINT[$i]}" "${E_AUTO[$i]}" "${E_REASON[$i]}" "${E_LM[$i]}" "${E_SEL[$i]}" "${E_CHOICE[$i]}" "${E_ALS[$i]}" \
        "${E_FRAC[$i]}" "${E_ERR[$i]}"
    done
    for i in "${!GPU_IDX[@]}"; do
      printf 'G\t%s\t%s\t%s\t%s\n' "${GPU_IDX[$i]}" "${GPU_NAME[$i]}" "${GPU_TOTAL[$i]}" "${GPU_FREE[$i]}"
    done
  } | python3 -c '
import sys, json
def num(s, default=None):
    try:
        return int(s)
    except Exception:
        return default
engines, gpus = [], []
for line in sys.stdin.read().split("\n"):
    f = line.split("\t")
    if f[0] == "E":
        f = (f[1:] + [""] * 14)[:14]
        e = {"kind": f[0], "base_url": f[1], "models": [m for m in f[2].split("\x1f") if m], "state": f[3]}
        lm = []
        for r in f[8].split("\x1d"):
            r = (r.split("\x1e") + [""] * 4)[:4]
            if r[0]:
                b = num(r[2])
                lm.append({"name": r[0], "path": r[1], "size_gb": round(b / 1024 ** 3, 1) if b is not None else None,
                           "configured": r[3] == "1"})
        e["local_models"] = lm
        e["selected_model"] = f[9] or None
        e["needs_choice"] = f[10] == "true"
        mf = num(f[12])
        e["mem_fraction"] = round(mf / 1000, 3) if mf is not None else None
        if f[3] == "stopped":
            if f[4]:
                e["start_cmd"] = f[4]
            e["model_hint"] = f[5] or None
            e["model_alias"] = f[11] or None
            e["auto_start"] = f[6] == "true"
            e["auto_start_reason"] = f[7]
            e["start_error"] = f[13] or None
        elif f[3] == "starting":
            # 加载中：前端要能显示「正在加载哪个模型」，Core 的 busy 规则也读 state
            e["model_hint"] = f[5] or None
            e["model_alias"] = f[11] or None
            e["auto_start_reason"] = f[7]
        engines.append(e)
    elif f[0] == "G":
        f = (f[1:] + [""] * 4)[:4]
        gpus.append({"index": num(f[0], len(gpus)), "name": f[1], "mem_total_mb": num(f[2]), "mem_free_mb": num(f[3])})
a = sys.argv[1:]
print(json.dumps({"engines": engines, "has_nvidia": a[0] == "1", "has_gpu": a[9] == "1", "gpu_vendor": a[10] or None,
                  "unified_memory": a[11] == "1", "gpu_info": a[1] or None, "os": a[2],
                  "cpu_cores": num(a[3], 0), "mem_gb": num(a[4], 0), "disk_free_gb": num(a[5], 0),
                  "resources": {"gpus": gpus, "mem_available_gb": num(a[6])},
                  "guide": {"case": a[7], "text": a[8]} if a[7] else None}, ensure_ascii=False))
' "$HAS_NVIDIA" "$GPU_INFO" "$OS_NAME" "$CPU_CORES" "$MEM_GB" "$DISK_FREE_GB" "$MEM_AVAIL_GB" "$GUIDE_CASE" "$GUIDE_TEXT" "$HAS_GPU" "$GPU_VENDOR" "$UNIFIED" 2>/dev/null
}

json_str() {
  local s="$1"
  s="${s//\\/\\\\}"; s="${s//\"/\\\"}"
  s="${s//$'\n'/\\n}"; s="${s//$'\r'/\\r}"; s="${s//$'\t'/\\t}"
  printf '"%s"' "$s"
}

# local_models 记录 → JSON 数组内容；size_gb 保留 1 位小数（字节 / 1024³）
lm_json() {
  local r n rest p b c out="" sz
  [ -n "$1" ] || return 0
  local IFS="$RS"
  for r in $1; do
    n="${r%%"$FS"*}"; rest="${r#*"$FS"}"; p="${rest%%"$FS"*}"; rest="${rest#*"$FS"}"; b="${rest%%"$FS"*}"; c="${rest#*"$FS"}"
    if [ -n "$b" ]; then sz="$(fmt_tenths "$(gb_tenths "$b")")"; else sz=null; fi
    [ "$c" = 1 ] && c=true || c=false
    out="${out:+$out,}{\"name\":$(json_str "$n"),\"path\":$(json_str "$p"),\"size_gb\":$sz,\"configured\":$c}"
  done
  printf '%s' "$out"
}

emit_bash() {
  local i out="" e m models first
  for i in "${!E_KIND[@]}"; do
    models=""
    if [ -n "${E_MODELS[$i]}" ]; then
      first=1
      local IFS="$SEP"
      for m in ${E_MODELS[$i]}; do
        [ -n "$m" ] || continue
        [ "$first" = 1 ] || models="$models,"
        first=0
        models="$models$(json_str "$m")"
      done
      unset IFS
    fi
    e="{\"kind\":$(json_str "${E_KIND[$i]}"),\"base_url\":$(json_str "${E_URL[$i]}"),\"models\":[$models],\"state\":$(json_str "${E_STATE[$i]}")"
    e="$e,\"local_models\":[$(lm_json "${E_LM[$i]}")]"
    if [ -n "${E_SEL[$i]}" ]; then e="$e,\"selected_model\":$(json_str "${E_SEL[$i]}")"; else e="$e,\"selected_model\":null"; fi
    e="$e,\"needs_choice\":${E_CHOICE[$i]:-false}"
    if [ "${E_STATE[$i]}" = stopped ]; then
      [ -n "${E_CMD[$i]}" ] && e="$e,\"start_cmd\":$(json_str "${E_CMD[$i]}")"
      if [ -n "${E_HINT[$i]}" ]; then e="$e,\"model_hint\":$(json_str "${E_HINT[$i]}")"; else e="$e,\"model_hint\":null"; fi
      if [ -n "${E_ALS[$i]}" ]; then e="$e,\"model_alias\":$(json_str "${E_ALS[$i]}")"; else e="$e,\"model_alias\":null"; fi
      e="$e,\"auto_start\":${E_AUTO[$i]:-false},\"auto_start_reason\":$(json_str "${E_REASON[$i]}")"
    fi
    out="${out:+$out,}$e}"
  done
  local has=false gpu=null
  [ "$HAS_NVIDIA" = 1 ] && has=true
  [ -n "$GPU_INFO" ] && gpu="$(json_str "$GPU_INFO")"
  local gpus="" g n
  for i in "${!GPU_IDX[@]}"; do
    n() { if [ -n "$1" ]; then printf '%s' "$1"; else printf null; fi; }
    g="{\"index\":${GPU_IDX[$i]:-$i},\"name\":$(json_str "${GPU_NAME[$i]}"),\"mem_total_mb\":$(n "${GPU_TOTAL[$i]}"),\"mem_free_mb\":$(n "${GPU_FREE[$i]}")}"
    gpus="${gpus:+$gpus,}$g"
  done
  local guide=null
  [ -n "$GUIDE_CASE" ] && guide="{\"case\":$(json_str "$GUIDE_CASE"),\"text\":$(json_str "$GUIDE_TEXT")}"
  local hg=false um=false vend=null
  [ "$HAS_GPU" = 1 ] && hg=true
  [ "$UNIFIED" = 1 ] && um=true
  [ -n "$GPU_VENDOR" ] && vend="$(json_str "$GPU_VENDOR")"
  printf '{"engines":[%s],"has_nvidia":%s,"has_gpu":%s,"gpu_vendor":%s,"unified_memory":%s,"gpu_info":%s,"os":%s,"cpu_cores":%s,"mem_gb":%s,"disk_free_gb":%s,"resources":{"gpus":[%s],"mem_available_gb":%s},"guide":%s}\n' \
    "$out" "$has" "$hg" "$vend" "$um" "$gpu" "$(json_str "$OS_NAME")" "$CPU_CORES" "$MEM_GB" "$DISK_FREE_GB" "$gpus" "${MEM_AVAIL_GB:-null}" "$guide"
}

main() {
  collect_ss
  scan_running
  scan_systemd
  scan_docker
  detect_gpu
  detect_os
  detect_cpu
  detect_mem
  detect_gpu_extra
  detect_disk
  scan_weights
}

main >/dev/null 2>&1 || true
[[ "$MEM_AVAIL_KB" =~ ^[0-9]+$ ]] || MEM_AVAIL_KB=""
MEM_AVAIL_GB=""
[ -n "$MEM_AVAIL_KB" ] && MEM_AVAIL_GB=$(( MEM_AVAIL_KB / 1048576 ))
fill_auto >/dev/null 2>&1 || true
[[ "$CPU_CORES" =~ ^[0-9]+$ ]] || CPU_CORES=0
[[ "$MEM_GB" =~ ^[0-9]+$ ]] || MEM_GB=0
[[ "$DISK_FREE_GB" =~ ^[0-9]+$ ]] || DISK_FREE_GB=0
json=""
[ "$HAVE_PY" = 1 ] && json="$(emit_python)"
if [ -n "$json" ]; then printf '%s\n' "$json"; else emit_bash; fi
exit 0
