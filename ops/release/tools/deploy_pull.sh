#!/bin/bash
# 干什么：让 heyi 自己从 GitHub 拉指定 SHA 来部署 Core 和 web（不经 Mac 上传），替代 deploy_stage.sh 的 stage 阶段。
#         第一次运行会在 heyi 上 git clone（约 400MB，走 heyi 自己的网络，不经 Mac）；之后只 fetch 差异。
#         OTA 包（APK / Mac zip）仍由 Mac 传（Android / Mac 只在改了对应端时才传，第 8 条）；Windows exe 每轮都发：设了 PAM_WIN_REMOTE 时已在这台主机上打好、本机放进 dist，否则由 Mac 传；设了 PAM_APK_REMOTE 时 APK 同理。manifest 只在它列的包远端都在、字节数对得上时才换。
# 怎么跑：deploy_pull.sh <ssh主机> <SHA> [ota_dir]；release_now.sh 在部署前调用。
# 需要：远端 git；heyi 连不上 GitHub 时用 Mac 本机仓库 PAM_LOCAL_REPO（默认 ~/Documents/personal-ai-muse，再退当前目录）推过去；远端 ~/.local/bin/uv。
set -euo pipefail
HOST="${1:?用法: deploy_pull.sh <ssh主机> <SHA> [ota_dir]}"; SHA="${2:?缺 SHA}"; OTA_DIR="${3:-}"
REPO_URL="${PAM_REPO_URL:-https://github.com/yoligehude14753/personal-ai-muse.git}"
R_DIR="${PAM_REMOTE_DIR:-personal-ai-muse}"
R_HOME="${PAM_REMOTE_HOME:-.pam}"
R_SRC="${R_HOME}/src"   # 独立 clone，不碰线上的 ~/personal-ai-muse

# 1. 远端拿到 SHA 到 ~/.pam/src：本地已有就不连 GitHub；没有就 heyi 自己 fetch（首次 clone）；还拿不到就从 Mac 本机仓库 git push 过去（只传缺的对象）
#    PAM_NO_GITHUB=1（回滚用）：跳过 heyi 连 GitHub，直接走 Mac 推送
LOCAL_REPO="${PAM_LOCAL_REPO:-$HOME/Documents/personal-ai-muse}"
SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=15"
has_sha() { [[ "$(ssh $SSH_OPTS "$HOST" "git -C ~/$R_SRC cat-file -e $SHA^{commit} 2>/dev/null && echo yes" 2>/dev/null)" == yes ]]; }
if ! has_sha && [[ "${PAM_NO_GITHUB:-0}" != 1 ]]; then
  ssh $SSH_OPTS "$HOST" "
    if [ ! -d ~/$R_SRC/.git ]; then echo 'CLONE $REPO_URL → ~/$R_SRC'; git clone -q --no-checkout '$REPO_URL' ~/$R_SRC || exit 1; fi
    cd ~/$R_SRC
    # GitHub 常 SSL 超时，重试 3 次
    for w in 0 10 30; do sleep \$w; timeout 120 git fetch -q origin && exit 0; echo \"fetch 失败，\${w}s 后重试\" >&2; done; exit 1
  " || echo "heyi 连 GitHub 拿不到 ${SHA:0:8}，改从 Mac 推送" >&2
fi
if ! has_sha; then
  src="$LOCAL_REPO"; git -C "$src" cat-file -e "$SHA^{commit}" 2>/dev/null || src="$PWD"
  git -C "$src" cat-file -e "$SHA^{commit}" 2>/dev/null || { echo "✗ Mac 本机（${LOCAL_REPO}、${PWD}）也没有 ${SHA:0:8}" >&2; exit 1; }
  ssh $SSH_OPTS "$HOST" "[ -d ~/$R_SRC/.git ] || git init -q ~/$R_SRC" || { echo "✗ heyi 建仓库失败" >&2; exit 1; }
  GIT_SSH_COMMAND="ssh $SSH_OPTS" git -C "$src" push -q "$HOST:$R_SRC" "+$SHA:refs/pam/deploy" \
    || { echo "✗ Mac 推送 ${SHA:0:8} 到 $HOST 失败" >&2; exit 1; }
  echo "PUSH_OK ${SHA:0:8}（Mac → ${HOST}，未连 GitHub）"
fi
ssh $SSH_OPTS "$HOST" "set -e; cd ~/$R_SRC; git checkout -q --force $SHA; echo \"PULL_OK \$(git rev-parse --short HEAD)\"" \
  || { echo "✗ heyi 切到 ${SHA:0:8} 失败" >&2; exit 1; }

# 2. 从 ~/.pam/src 切换到线上目录（本机 rsync，几秒）
EXCL="--exclude .venv --exclude __pycache__ --exclude .pytest_cache --exclude node_modules --exclude build --exclude .git"
ssh -o BatchMode=yes "$HOST" "set -e
  rsync -a --delete $EXCL ~/$R_SRC/core/ ~/$R_DIR/core/
  [ -d ~/$R_SRC/diary ] && rsync -a --delete $EXCL ~/$R_SRC/diary/ ~/$R_DIR/diary/
  # web：先构建再切（heyi 上有 node/npm）
  if [ -d ~/$R_SRC/web ]; then
    cd ~/$R_SRC/web
    h=\$(sha256sum package-lock.json 2>/dev/null | cut -c1-16)
    [ -f node_modules/.lock-\$h ] || npm ci --no-audit --no-fund >/dev/null 2>&1
    touch node_modules/.lock-\$h
    npm run -s build >/dev/null 2>&1
    npm run -s build:en >/dev/null 2>&1 || true
    rsync -a --delete ~/$R_SRC/web/dist/ ~/$R_DIR/web/dist/
  fi
  echo 'SWITCH_OK'
" || { echo "✗ heyi 本机切换失败" >&2; exit 1; }

# 3. OTA 包：只传改了的（调用方已经过滤过了，这里只上传 ota_dir 里有的文件）
if [[ -n "$OTA_DIR" && -d "$OTA_DIR" ]]; then
  for f in "$OTA_DIR"/*.apk "$OTA_DIR"/*.zip "$OTA_DIR"/*.exe; do
    [[ -f "$f" ]] || continue; n="${f##*/}"; l="$(shasum -a 256 "$f" | awk '{print $1}')"
    r="$(ssh -o BatchMode=yes "$HOST" "shasum -a 256 ~/$R_HOME/dist/$n 2>/dev/null | awk '{print \$1}'" || true)"
    [[ "$l" == "$r" ]] && { echo "# $n 线上已是这一版"; continue; }
    rsync -a "$f" "$HOST:$R_HOME/dist/$n.uploading"
    ssh -o BatchMode=yes "$HOST" "mv ~/$R_HOME/dist/$n.uploading ~/$R_HOME/dist/$n"
    echo "# $n 已上传"
  done
  # PAM_WIN_REMOTE（windows.json）/ PAM_APK_REMOTE（android.json）：安装包 / APK 已在这台主机上打好，在它本机放进 dist
  # （先比字节数、一样再比 SHA256，一致就跳过；先 .uploading 再 mv），不经 Mac
  for rj in ${PAM_WIN_REMOTE:-} ${PAM_APK_REMOTE:-}; do
    wl="$(python3 -c 'import json, sys; j = json.load(open(sys.argv[1])); print(j["host"], j["dir"]); [print(e["file"], e["sha256"], e["size"]) for e in j["files"].values()]' "$rj")" || { echo "✗ 读不了 ${rj}" >&2; exit 1; }
    read -r wh wd <<< "$(head -1 <<< "$wl")"
    [[ "$wh" == "$HOST" ]] || { echo "✗ ${rj##*/} 的包在 ${wh}，不是部署主机 ${HOST}" >&2; exit 1; }
    while read -r n s z; do
      r="$(ssh -n -o BatchMode=yes "$HOST" "f=~/$R_HOME/dist/$n; [ \"\$(stat -c %s \$f 2>/dev/null)\" = $z ] && shasum -a 256 \$f | awk '{print \$1}'" || true)"
      [[ "$s" == "$r" ]] && { echo "# $n 线上已是这一版"; continue; }
      r="$(ssh -n -o BatchMode=yes "$HOST" "set -e; cp ~/$wd/$n ~/$R_HOME/dist/$n.uploading; [ \"\$(shasum -a 256 ~/$R_HOME/dist/$n.uploading | awk '{print \$1}')\" = $s ]; mv ~/$R_HOME/dist/$n.uploading ~/$R_HOME/dist/$n; echo ok")" || r=""
      [[ "$r" == ok ]] || { echo "✗ $n 在 $HOST 本机放进 dist 失败或 SHA256 不对" >&2; exit 1; }
      echo "# $n 已在 $HOST 本机放进 dist（不经 Mac 上传）"
    done < <(tail -n +2 <<< "$wl")
  done
  # manifest 最后换，且只在它列的每个包远端都在、字节数对得上时换（同 core/scripts/deploy_core.sh）：0.3.9.3 的 manifest 登记了 core-src.zip 而包不在
  if [[ -f "$OTA_DIR/ota-manifest.json" ]]; then
    want="$(python3 -c 'import json, sys; [print(v["size"], v["file"]) for v in json.load(open(sys.argv[1])).values()]' "$OTA_DIR/ota-manifest.json")"
    have="$(ssh -o BatchMode=yes "$HOST" "cd ~/$R_HOME/dist && wc -c $(printf '%s\n' "$want" | awk '{print $2}' | tr '\n' ' ') 2>/dev/null" | awk '$2 != "total" {print $1, $2}' || true)"
    missing="$(comm -23 <(printf '%s\n' "$want" | sort) <(printf '%s\n' "$have" | sort))"
    [[ -z "$missing" ]] || { echo "✗ $HOST:~/$R_HOME/dist 缺包或大小不对（大小 文件名），不换 manifest：${missing//$'\n'/；}" >&2; exit 1; }
    rsync -a "$OTA_DIR/ota-manifest.json" "$HOST:$R_HOME/dist/ota-manifest.json"
  fi
fi
echo "DEPLOY_PULL_OK $HOST $SHA"
