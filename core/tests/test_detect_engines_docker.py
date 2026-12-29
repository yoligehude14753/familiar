"""detect_engines.sh 的 docker 层：三个真根因的回归。

① 只读 `.Config.Cmd` 会漏掉 `.Config.Entrypoint` 里的 `vllm serve /DATA/Model/x`：提示串里 `serve` 和那个
   位置参数路径都没了，于是模型不知道是哪个；
② `--served-model-name` 的别名被排在真实路径前面，而且容器内路径没按 `.Mounts` 映射回宿主机：宿主机上
   明明有权重的容器被误判成「本机没有权重」；
③ 只看镜像名里有没有 `sglang` 就认成聊天引擎：`fastvideo` 这类视频 / 语音 / 嵌入容器被当成聊天服务报出来。

桩的做法：脚本的引擎发现只走 PATH 上的可执行文件，这里放一个假 docker，
`docker ps -a --no-trunc --format '{{json .}}'` 直接吐 rows.jsonl，`docker inspect -f '<模板>' <容器>` 按**模板里键出现的
顺序**把夹具目录里的 JSON 拼回去（和真 docker 的 -f 行为一致）。模板顺序被真的尊重，所以脚本要是把
Entrypoint 和 Cmd 拼反了，拼出来的命令立刻对不上，model_hint 就掉成 None —— 断言能抓住。
宿主机隔离：脚本还会调 `ss` / `systemctl`，真 Linux 验收机上它们会把宿主机碰巧在跑的 Strata / 装过的
vllm 单元报进来，夹具断言就被宿主状态污染；这里同样把这两个命令桩成退出 1（发现面只剩假 docker），
并且 `DETECT_PORTS=""` 表示不探固定端口（脚本用 `${DETECT_PORTS-…}`，空串不回落默认表）。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
SCRIPT = CORE / "scripts" / "detect_engines.sh"
BASH = shutil.which("bash") or "/bin/bash"

# 假 docker：只实现 detect_engines.sh 用到的那两个调用。inspect 的模板是个极简模板引擎：
# 反复找「当前剩余模板里最早出现的键」，输出它前面的字面量 + 该键的值。{{"\x1e"}} 就是脚本打的分隔符。
DOCKER_STUB = r"""#!/bin/bash
D="${FAKE_DOCKER_DATA:?}"
if [ "$1" = ps ]; then cat "$D/rows.jsonl" 2>/dev/null; exit 0; fi
if [ "$1" != inspect ]; then exit 1; fi
name=""
for a in "$@"; do name="$a"; done
tpl="${3:-}"
val() {
  if [ -f "$D/$2/$1.json" ]; then cat "$D/$2/$1.json"; return 0; fi
  case "$1" in
    sep) printf '\036' ;;
    Mounts) printf '[]' ;;
    HostConfig.PortBindings) printf '{}' ;;
    *) printf 'null' ;;
  esac
}
rest="$tpl"; out=""
while [ -n "$rest" ]; do
  best=""; bidx=""
  for cand in sep Config.Entrypoint Config.Cmd Args Config.Env Mounts HostConfig.PortBindings; do
    if [ "$cand" = sep ]; then marker='{{"\x1e"}}'; else marker="{{json .$cand}}"; fi
    case "$rest" in *"$marker"*) ;; *) continue ;; esac
    head="${rest%%"$marker"*}"
    if [ -z "$bidx" ] || [ "${#head}" -lt "$bidx" ]; then bidx="${#head}"; best="$cand"; fi
  done
  [ -n "$best" ] || break
  if [ "$best" = sep ]; then marker='{{"\x1e"}}'; else marker="{{json .$best}}"; fi
  head="${rest%%"$marker"*}"
  rest="${rest#*"$marker"}"
  out="$out$head$(val "$best" "$name")"
done
printf '%s' "$out"
"""


def real(p: Path | str) -> str:
    """真路径：macOS 的 /tmp、/var 本身是符号链接，脚本会解开，断言也得跟着解。"""
    return os.path.realpath(str(p))


def hf_weights(d: Path, gib: float = 2.0) -> Path:
    """造一个 HF 格式权重目录（config.json + 一个稀疏 .safetensors）：hf_dir_bytes 只认这个形态。"""
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.json").write_text("{}")
    with (d / "model-00001-of-00001.safetensors").open("wb") as f:
        f.truncate(int(gib * 1024 ** 3))
    return d


def only(out: dict, kind: str) -> dict:
    rows = [e for e in out["engines"] if e["kind"] == kind]
    assert len(rows) == 1, out
    return rows[0]


class Docker:
    """一台机器的假环境：假 docker + 空 HOME（HF 缓存为空，权重只可能来自 .Mounts 映射到的宿主机目录）。"""

    def __init__(self, root: Path):
        self.root = root
        self.bin = root / "bin"
        self.data = root / "data"
        self.home = root / "home"
        self.nodrm = root / "nodrm"
        for d in (self.bin, self.data, self.home, self.nodrm):
            d.mkdir(parents=True, exist_ok=True)
        (self.bin / "docker").write_text(DOCKER_STUB)
        (self.bin / "docker").chmod(0o755)
        # 宿主机隔离：真机上的 ss / systemctl 会把宿主引擎报进来，桩成「查不到」（见文件头说明）。
        for cmd in ("ss", "systemctl"):
            (self.bin / cmd).write_text("#!/bin/bash\nexit 1\n")
            (self.bin / cmd).chmod(0o755)
        self.os_release = root / "os-release"
        self.os_release.write_text('NAME="Ubuntu"\nVERSION_ID="22.04"\nPRETTY_NAME="Ubuntu 22.04.4 LTS"\n')
        self.meminfo = root / "meminfo"
        # 63 GB 机器、50 GB 可用：够任何 auto_start 判断；这些用例只断言 hint / local_models
        self.meminfo.write_text("MemTotal:       65843232 kB\nMemAvailable:   52428800 kB\n")
        (self.data / "rows.jsonl").write_text("")

    def container(self, name: str, *, image: str = "vllm/vllm-openai:latest", state: str = "exited",
                  status: str = "Exited (0) 2 hours ago", entrypoint=None, cmd=None, args=None, env=None,
                  mounts=None, ports: str = "", portbindings=None) -> Path:
        d = self.data / name
        d.mkdir(parents=True, exist_ok=True)
        dump = lambda v, default: json.dumps(default if v is None else v)  # noqa: E731
        (d / "Config.Entrypoint.json").write_text(dump(entrypoint, None))
        (d / "Config.Cmd.json").write_text(dump(cmd, None))
        (d / "Args.json").write_text(dump(args, []))
        (d / "Config.Env.json").write_text(dump(env, []))
        (d / "Mounts.json").write_text(dump(mounts, []))
        (d / "HostConfig.PortBindings.json").write_text(json.dumps(portbindings or {}))
        command = " ".join((entrypoint or []) + (cmd or []))
        row = {"Names": name, "Image": image, "State": state, "Status": status, "Ports": ports,
               "Command": f'"{command}"'}
        with (self.data / "rows.jsonl").open("a") as f:
            f.write(json.dumps(row) + "\n")
        return d

    def no_python(self) -> None:
        """让脚本认不出 python3（走 emit_bash + 纯 bash 解析）：老机器上就只有这一条路。"""
        p = self.bin / "python3"
        p.write_text("#!/bin/bash\nexit 1\n")
        p.chmod(0o755)

    def run(self, *, include_non_chat: bool = False, extra_path: tuple[Path, ...] = ()) -> dict:
        env = {
            "PATH": os.pathsep.join([*[str(p) for p in extra_path], str(self.bin),
                                     "/usr/bin", "/bin", "/usr/sbin", "/sbin"]),
            "HOME": str(self.home),
            "DETECT_HOST": "127.0.0.1",
            "DETECT_PORTS": "",
            "DETECT_OS_RELEASE": str(self.os_release),
            "DETECT_MEMINFO": str(self.meminfo),
            "DETECT_UNAME_S": "Linux",
            "DETECT_DRM_DIR": str(self.nodrm),
            "FAKE_DOCKER_DATA": str(self.data),
        }
        if include_non_chat:
            env["DETECT_INCLUDE_NON_CHAT"] = "1"
        p = subprocess.run([BASH, str(SCRIPT)], env=env, capture_output=True, text=True, timeout=180)
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout)


# ─────────────────────────────────────────────
# ① Entrypoint 里的 serve + 位置参数路径，② .Mounts 反向映射


def test_entrypoint_serve_and_path_survive_and_mount_maps_to_host(tmp_path):
    c = Docker(tmp_path)
    host = tmp_path / "storage"
    model = hf_weights(host / "Model" / "x", 2.0)
    c.container("heyi-dsv4", entrypoint=["vllm", "serve"], cmd=["/DATA/Model/x", "--port", "8000"],
                mounts=[{"Type": "bind", "Source": str(host), "Destination": "/DATA"}])
    e = only(c.run(), "vllm")
    # 只读 Config.Cmd 时这里拿不到 serve 后面的路径，只会剩 "--port 8000" → None
    assert e["model_hint"] == real(model)
    # 容器内 /DATA/Model/x 按 .Mounts 映射回宿主机后，权重算得出来（映射不到就是 [])
    assert e["local_models"] == [{"name": "x", "path": real(model), "size_gb": 2.0, "configured": True}]
    assert e["start_cmd"] == "docker start heyi-dsv4"
    assert e["base_url"] == "" and e["models"] == [] and e["state"] == "stopped"


def test_entrypoint_flag_and_cmd_value_stay_adjacent(tmp_path):
    # Entrypoint 结尾是 --model、值在 Cmd 里：两个键必须按 Entrypoint→Cmd 拼才拼得回一条真命令
    c = Docker(tmp_path)
    host = tmp_path / "storage"
    model = hf_weights(host / "Model" / "y", 1.0)
    c.container("split-args", image="vllm/vllm-openai:latest",
                entrypoint=["python3", "-m", "vllm.entrypoints.openai.api_server", "--model"],
                cmd=["/DATA/Model/y"],
                mounts=[{"Type": "bind", "Source": str(host), "Destination": "/DATA"}])
    e = only(c.run(), "vllm")
    assert e["model_hint"] == real(model)


def test_served_model_name_is_alias_and_path_wins(tmp_path):
    c = Docker(tmp_path)
    host = tmp_path / "storage"
    model = hf_weights(host / "Model" / "real", 3.0)
    c.container("heyi-dsv4-flash", entrypoint=["vllm", "serve"],
                cmd=["/DATA/Model/real", "--served-model-name", "heyi-flash"],
                mounts=[{"Type": "bind", "Source": str(host), "Destination": "/DATA"}])
    e = only(c.run(), "vllm")
    # 路径优先：hint 是磁盘上的真实位置，不是别名；别名单独放 model_alias（只用于显示）
    assert e["model_hint"] == real(model)
    assert e["model_hint"] != "heyi-flash"
    assert e["model_alias"] == "heyi-flash"
    assert e["local_models"][0]["path"] == real(model)


def test_alias_and_path_without_python3(tmp_path):
    # 没有 python3 时走 emit_bash + 纯 bash 解析：新字段照样有，老字段一个不少
    c = Docker(tmp_path)
    c.no_python()
    host = tmp_path / "storage"
    model = hf_weights(host / "Model" / "real", 1.0)
    c.container("heyi-dsv4-flash", entrypoint=["vllm", "serve"],
                cmd=["/DATA/Model/real", "--served-model-name", "heyi-flash"],
                mounts=[{"Type": "bind", "Source": str(host), "Destination": "/DATA"}])
    e = only(c.run(), "vllm")
    assert e["model_hint"] == real(model) and e["model_alias"] == "heyi-flash"
    assert e["local_models"][0]["size_gb"] == 1.0
    for k in ("kind", "base_url", "models", "state", "start_cmd", "model_hint", "model_alias",
              "auto_start", "auto_start_reason", "local_models", "selected_model", "needs_choice"):
        assert k in e, (k, e)


def test_mount_source_symlink_is_resolved(tmp_path):
    c = Docker(tmp_path)
    storage = tmp_path / "storage"
    model = hf_weights(storage / "Model" / "x", 2.0)
    link = tmp_path / "link"
    link.symlink_to(storage)
    c.container("symlinked", entrypoint=["vllm", "serve"], cmd=["/DATA/Model/x"],
                mounts=[{"Type": "bind", "Source": str(link), "Destination": "/DATA"}])
    assert only(c.run(), "vllm")["model_hint"] == real(model)
    # macOS 自带的 BSD readlink 老版本没有 -f：假一个一定失败的 readlink，逼它走 cd && pwd -P
    broken = tmp_path / "noreadlink"
    broken.mkdir()
    (broken / "readlink").write_text("#!/bin/bash\nexit 1\n")
    (broken / "readlink").chmod(0o755)
    assert only(c.run(extra_path=(broken,)), "vllm")["model_hint"] == real(model)


def test_mount_prefix_is_longest_and_ignores_trailing_slash(tmp_path):
    c = Docker(tmp_path)
    outer = tmp_path / "outer"
    inner = tmp_path / "inner"
    (outer / "deep").mkdir(parents=True)
    model = hf_weights(inner / "Model", 1.0)
    c.container("nested", entrypoint=["vllm", "serve"], cmd=["/DATA/deep/Model/"],
                mounts=[{"Type": "bind", "Source": str(outer), "Destination": "/DATA"},
                        {"Type": "bind", "Source": str(inner), "Destination": "/DATA/deep/"}])
    # 两个 Destination 都能当前缀，取最长的那个（/DATA/deep → inner），否则会拼到 outer/deep/Model 上
    e = only(c.run(), "vllm")
    assert e["model_hint"] == real(model)
    assert e["local_models"][0]["size_gb"] == 1.0


def test_unmapped_container_path_keeps_old_behaviour(tmp_path):
    c = Docker(tmp_path)
    (tmp_path / "storage").mkdir()
    c.container("elsewhere", entrypoint=["vllm", "serve"], cmd=["/opt/weights/y"],
                mounts=[{"Type": "bind", "Source": str(tmp_path / "storage"), "Destination": "/DATA"}])
    e = only(c.run(), "vllm")
    # 映射不到就保持容器内路径（老行为），权重也确实读不到
    assert e["model_hint"] == "/opt/weights/y"
    assert e["local_models"] == []


def test_running_args_take_precedence(tmp_path):
    # 现实里 .Args 只有运行中的容器才有值；scan_docker 只列停着的容器，所以这里造一个「停着但带 Args」的桩，
    # 把「有 .Args 就优先用它」这条逻辑钉住：将来在跑的容器也接到这条路径上，优先级不会悄悄回退。
    c = Docker(tmp_path)
    host = tmp_path / "storage"
    model = hf_weights(host / "Model" / "fromargs", 1.0)
    c.container("half-up", image="vllm/vllm-openai:latest",
                entrypoint=["python3", "-m", "vllm.entrypoints.openai.api_server"],
                cmd=["--port", "8000"], args=["vllm", "serve", "/DATA/Model/fromargs", "--port", "9000"],
                mounts=[{"Type": "bind", "Source": str(host), "Destination": "/DATA"}])
    assert only(c.run(), "vllm")["model_hint"] == real(model)


# ─────────────────────────────────────────────
# ③ 非聊天容器过滤


def test_fastvideo_container_is_not_a_chat_engine(tmp_path):
    c = Docker(tmp_path)
    c.container("heyi-fasth3", image="lmsysorg/sglang:latest",
                entrypoint=["python3", "-m", "fastvideo.serve"], cmd=["--model", "/DATA/VideoGen/m"])
    assert c.run()["engines"] == []
    # 开关能放开（不是为了调试把路写死）：放开后它照旧按 sglang 报出来
    back = c.run(include_non_chat=True)["engines"]
    assert [e["kind"] for e in back] == ["sglang"]
    assert back[0]["start_cmd"] == "docker start heyi-fasth3"


def test_non_chat_judged_by_command_not_only_image(tmp_path):
    c = Docker(tmp_path)
    # 镜像都是「像聊天引擎」的（tgi / vllm / sglang），真实命令却是语音、嵌入、重排：按命令排除，不看镜像名
    c.container("asr", image="ghcr.io/huggingface/text-generation-inference:2.0",
                entrypoint=["python3"], cmd=["-m", "whisper.server", "--model", "large-v3"])
    c.container("emb", image="vllm/vllm-openai:latest", entrypoint=["vllm", "serve"], cmd=["/models/bge-embedding"])
    # 同一个二进制换任务：--task embed 比目录名更准（目录名看起来完全正常）
    c.container("emb2", image="lmsysorg/sglang:latest", entrypoint=["python3", "-m", "sglang.launch_server"],
                cmd=["--model-path", "/models/bge-large", "--task", "embed"])
    d = c.run()
    assert d["engines"] == []
    back = c.run(include_non_chat=True)["engines"]
    assert sorted(e["kind"] for e in back) == ["sglang", "tgi", "vllm"]   # 开关放开后三个都回来


def test_chat_container_still_reported(tmp_path):
    # 反例：正常的聊天容器一条都不能被误杀
    c = Docker(tmp_path)
    c.container("chat", image="vllm/vllm-openai:latest", entrypoint=["vllm", "serve"],
                cmd=["Qwen/Qwen3-8B", "--port", "8000"])
    e = only(c.run(), "vllm")
    assert e["model_hint"] == "Qwen/Qwen3-8B"
    assert e["model_alias"] is None


def test_old_docker_template_falls_back(tmp_path):
    # 老 docker 认不出模板里的字符串常量（inspect 整条失败）时退回老模板：hint 不至于全丢
    c = Docker(tmp_path)
    (c.bin / "docker").write_text(DOCKER_STUB.replace(
        'if [ "$1" != inspect ]; then exit 1; fi',
        'if [ "$1" != inspect ]; then exit 1; fi\ncase "$3" in *Config.Entrypoint*) exit 1 ;; esac'))
    c.container("old-docker", entrypoint=["vllm", "serve"], cmd=["--model", "/models/x", "--port", "8000"])
    e = only(c.run(), "vllm")
    assert e["model_hint"] == "/models/x"   # 老模板里只剩 Cmd，靠 --model 拿到路径
    assert e["start_cmd"] == "docker start old-docker"


def test_monitoring_and_clients_never_claim_engine_ports(tmp_path):
    c = Docker(tmp_path)
    # 端口、容器名、镜像标签、连接目标和环境变量都不是推理进程的身份证明。
    for name, image, exe in [
        ("vllm-prometheus-1", "prom/prometheus:latest", "/bin/prometheus"),
        ("vllm-grafana-1", "grafana/grafana:11", "/run.sh"),
        ("sglang-mysql", "mysql:8", "mysqld"),
        ("llama-clickhouse", "clickhouse/clickhouse-server:24", "/entrypoint.sh"),
        ("dify", "langgenius/dify-api:vllm", "/bin/bash"),
        ("ollama-langfuse", "langfuse/langfuse:3", "node"),
        ("webui", "ghcr.io/open-webui/open-webui:ollama", "bash"),
        ("metrics", "registry:5000/vllm/vllm-exporter:latest", "vllm-exporter"),
    ]:
        c.container(name, image=image, state="running", status="Up 3 days",
                    ports="0.0.0.0:8000->9090/tcp", entrypoint=[exe],
                    cmd=["--url", "http://vllm:8000", "--model", "meta-llama/Llama-3"],
                    env=["OLLAMA_HOST=http://ollama:11434", "CMD=vllm serve demo"])
    c.container("vllm", image="grafana/grafana", entrypoint=["/run.sh"])
    c.container("pull", image="ollama/ollama:latest", entrypoint=["/bin/ollama"], cmd=["pull", "muse"])
    c.container("bench", entrypoint=["vllm"], cmd=["bench", "serve", "--model", "muse"])
    c.container("chat-client", image="team/python", entrypoint=["vllm"], cmd=["chat", "muse"])
    curl = c.bin / "curl"
    curl.write_text('#!/bin/bash\ntouch "$FAKE_DOCKER_DATA/probed"\nexit 1\n')
    curl.chmod(0o755)
    for no_python in (False, True):
        if no_python:
            c.no_python()
        assert c.run()["engines"] == []
        assert not (c.data / "probed").exists()


def test_inference_images_and_custom_launch_commands_survive_mixed_scan(tmp_path):
    c = Docker(tmp_path)
    for name, image, port, entrypoint, args in [
        ("vllm-prometheus", "prom/prometheus", 9090, ["/bin/prometheus"], []),
        ("vllm-grafana", "grafana/grafana", 3000, ["/run.sh"], []),
        ("chat", "vllm/vllm-openai:latest", 18000, ["vllm"], ["serve", "Qwen"]),
        ("gpu", "lmsysorg/sglang:latest", 30000, ["python3"], ["-m", "sglang.launch_server"]),
        ("local", "ollama/ollama:latest", 11435, ["/bin/ollama"], ["serve"]),
        ("custom", "registry:5000/team/gpu:1", 18001, ["/opt/bin/vllm"], ["serve", "Model"]),
        ("custom2", "team/python:3", 30001, ["python3"], ["-m", "sglang.launch_server"]),
        ("venv", "team/python:3", 18888, ["/usr/bin/env"],
         ["CUDA_VISIBLE_DEVICES=0", "/venv/bin/python3", "/venv/bin/vllm", "serve", "Muse"]),
        ("cpp", "team/cuda:latest", 9931, ["/opt/llama-server"], ["-m", "q.gguf"]),
    ]:
        c.container(name, image=image, state="running", status="Up 5 seconds",
                    ports=f"0.0.0.0:{port}->{port}/tcp", entrypoint=entrypoint, cmd=args, args=args)
    curl = c.bin / "curl"
    curl.write_text('''#!/bin/bash
case "${@: -1}" in
  */api/tags) echo '{"models":[{"name":"muse"}]}' ;;
  *:18000/v1/models|*:30000/v1/models) echo '{"data":[{"id":"muse"}]}' ;;
  *) exit 1 ;;
esac
''')
    curl.chmod(0o755)
    for no_python in (False, True):
        if no_python:
            c.no_python()
        assert [(e["kind"], e["state"], e["base_url"], e["models"]) for e in c.run()["engines"]] == [
            ("vllm", "running", "http://127.0.0.1:18000/v1", ["muse"]),
            ("sglang", "running", "http://127.0.0.1:30000/v1", ["muse"]),
            ("ollama", "running", "http://127.0.0.1:11435/v1", ["muse"]),
            ("vllm", "starting", "http://127.0.0.1:18001/v1", []),
            ("sglang", "starting", "http://127.0.0.1:30001/v1", []),
            ("vllm", "starting", "http://127.0.0.1:18888/v1", []),
            ("llamacpp", "starting", "http://127.0.0.1:9931/v1", []),
        ]


def test_systemd_and_ss_require_an_engine_executable_or_server_module(tmp_path):
    c = Docker(tmp_path)
    (c.bin / "systemctl").write_text('''#!/bin/bash
[ "$1" = --user ] || exit 0
shift
case "$1" in
  list-unit-files) echo "vllm-prometheus.service enabled enabled"
                   echo "ollama-dashboard.service disabled enabled"
                   echo "sglang-worker.service disabled enabled"
                   echo "llama-exporter.service disabled enabled" ;;
  is-active) echo inactive; exit 3 ;;
  show) case "${@: -1}" in
    vllm-prometheus.service) echo '{ path=/bin/prometheus ; argv[]=/bin/prometheus --config.file=/etc/vllm.yml ; }' ;;
    ollama-dashboard.service) echo '{ argv[]=/usr/bin/node ui.js --url http://ollama:11434 ; }' ;;
    sglang-worker.service) echo '{ argv[]=/opt/bin/python3 -m sglang.launch_server --model-path Qwen ; }' ;;
    llama-exporter.service) echo '{ argv[]=/usr/bin/llama-exporter --model llama ; }' ;;
  esac ;;
esac
''')
    (c.bin / "ss").write_text('''#!/bin/bash
echo 'LISTEN 0 128 127.0.0.1:18181 0.0.0.0:* users:(("vllm-exporter",pid=99000001,fd=4))'
echo 'LISTEN 0 128 127.0.0.1:19931 0.0.0.0:* users:(("llama-server",pid=99000002,fd=4))'
''')
    curl = c.bin / "curl"
    curl.write_text("""#!/bin/bash
echo '{"data":[{"id":"Muse"}]}'
""")
    curl.chmod(0o755)
    engines = c.run()["engines"]
    assert [(e["kind"], e["state"]) for e in engines] == [("llamacpp", "running"), ("sglang", "stopped")]
    assert engines[1]["start_cmd"] == "systemctl --user start sglang-worker.service"
    assert engines[1]["model_hint"] == "Qwen"
