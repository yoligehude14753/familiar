#!/usr/bin/env bash
# 干什么：把一个 sherpa-onnx 流式模型目录放进 Core 的 <PAM_HOME>/dist/asr/，供 Android 语音输入下载（GET /v1/app/asr-models/<名字>，docs/design/voice-input.md）。
#   平铺拷成 <id>-encoder-<sha8>.onnx / <id>-decoder-<sha8>.onnx / <id>-joiner-<sha8>.onnx / <id>-tokens-<sha8>.txt（CTC 模型是 <id>-model-<sha8>.onnx），再写清单 <id>.json（各文件 size、sha256）。
#   文件名带内容摘要（同 core/src/pam/voice/asr_dist.py）：换模型不覆盖手机正在下的旧文件，清单换好后再删旧的。
#   Core 自己那份默认模型用到时才下（有端要 Core 识别、或有录音 / 视频待转，voice/asr_dist.py）；这个脚本只在要换成别的模型、或 Core 连不上外网（内网部署）时用。
# 怎么跑：bash ops/asr_model_stage.sh <模型目录> [id，默认 zh-multi-int8] [PAM_HOME，默认 ~/.pam]
#   模型目录里按文件名认：encoder*.onnx / decoder*.onnx / joiner*.onnx（流式 transducer），或 model*.onnx（流式 zipformer2 CTC）；都要 tokens.txt。同名多份时优先 .int8.onnx。
# 需要：python3。只在本机目录里拷贝，不上传任何服务器；放到哪台 Core 由部署侧自己决定。
set -euo pipefail
SRC="${1:?用法：asr_model_stage.sh <模型目录> [id] [PAM_HOME]}"
ID="${2:-zh-multi-int8}"
HOME_DIR="${3:-${PAM_HOME:-$HOME/.pam}}"
[[ "$ID" =~ ^[a-z0-9][a-z0-9._-]{0,60}$ ]] || { echo "✗ id 只能是小写字母数字和 . _ -：$ID" >&2; exit 1; }
OUT="$HOME_DIR/dist/asr"
mkdir -p "$OUT"
python3 - "$SRC" "$ID" "$OUT" <<'PY'
import glob, hashlib, json, os, re, shutil, sys
src, mid, out = sys.argv[1:4]

def pick(pat):
    c = sorted(glob.glob(os.path.join(src, pat)))
    c.sort(key=lambda p: (".int8." not in p, p))
    return c[0] if c else None

roles = {r: pick(f"{r}*.onnx") for r in ("encoder", "decoder", "joiner")}
if all(roles.values()):
    kind = "transducer"
else:
    kind, roles = "ctc", {"model": pick("model*.onnx")}
roles["tokens"] = os.path.join(src, "tokens.txt") if os.path.isfile(os.path.join(src, "tokens.txt")) else None
miss = [r for r, p in roles.items() if not p]
if miss:
    sys.exit(f"✗ {src} 缺 {', '.join(miss)}")
def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()

files = []
for role, p in roles.items():
    digest = sha(p)
    name = f"{mid}-{role}-{digest[:8]}" + (".txt" if role == "tokens" else ".onnx")
    dst = os.path.join(out, name)
    if not (os.path.isfile(dst) and sha(dst) == digest):
        shutil.copyfile(p, dst + ".tmp")
        os.replace(dst + ".tmp", dst)
    files.append({"role": role, "name": name, "size": os.path.getsize(dst), "sha256": digest})
m = {"id": mid, "version": os.path.basename(os.path.normpath(src)), "kind": kind, "files": files}
tmp = os.path.join(out, mid + ".json.tmp")
with open(tmp, "w") as f:
    json.dump(m, f, ensure_ascii=False, indent=1)
os.replace(tmp, os.path.join(out, mid + ".json"))  # 清单最后换：端上看到清单时文件都已就位
keep = {x["name"] for x in files} | {mid + ".json"}
for n in os.listdir(out):  # 换了模型留下的旧文件（手机下到一半会重取清单）
    own = re.fullmatch(re.escape(mid) + r"-(encoder|decoder|joiner|model|tokens)(-[0-9a-f]{8})?\.(onnx|txt)", n)  # 不误删 id 以它开头的别的模型
    if own and n not in keep and os.path.isfile(os.path.join(out, n)):
        os.remove(os.path.join(out, n))
print(f"✓ {out}/{mid}.json  {kind}  {sum(x['size'] for x in files) / 1048576:.1f} MB")
PY
