#!/bin/bash
# 干什么：发版「先传后切」的前半段：把 core/、diary/、web/dist、OTA 包全部先传到 heyi 的暂存目录 ~/.pam/stage/（不碰线上），逐个校验 SHA256；
#         设了 PAM_WIN_REMOTE（windows.json）/ PAM_APK_REMOTE（android.json）时 Windows 安装包 / APK 已在部署主机上打好，在那台机器本机拷进暂存（不经 Mac 上传）。
#         全部到位后 `deploy_stage.sh <仓库> <主机> switch` 在 heyi 本机一次切换：core/web 从暂存 rsync 进线上目录（本机拷贝，1～2 秒），OTA 包 mv 到 ~/.pam/dist/（manifest 不动，留给 deploy_core 最后换）。
#         之后 deploy_core.sh 再跑时这些文件都已一致，几乎不传数据，只做 uv sync / 写配置 / 重启。传到一半失败：线上一个文件都没变，下一轮从断点续传（--partial）。
# 怎么跑：deploy_stage.sh <仓库目录> <ssh主机> stage|switch；release_now.sh 在部署前依次调 stage、switch。参数 PAM_REMOTE_DIR / PAM_REMOTE_HOME 与 deploy_core.sh 默认值一致。
# 需要：rsync（tools/bin 包装，带 --timeout/--partial/重试）、ssh；远端 shasum。
set -euo pipefail
REPO="${1:?用法: deploy_stage.sh <仓库目录> <ssh主机> stage|switch}"; HOST="${2:?缺主机}"; MODE="${3:?stage|switch}"
OTA_DIR="${PAM_OTA_DIR:-$REPO/build/ota}"
R_DIR="${PAM_REMOTE_DIR:-personal-ai-muse}"     # 相对远端 ~，同 deploy_core.sh
R_HOME="${PAM_REMOTE_HOME:-.pam}"
STAGE="$R_HOME/stage"
EXCL=(--exclude .venv --exclude __pycache__ --exclude .pytest_cache)

if [[ "$MODE" == stage ]]; then
  # 暂存目录第一次用时从线上目录硬链接一份当底，rsync 只传差异
  ssh -o BatchMode=yes "$HOST" "mkdir -p ~/$STAGE/ota; for d in core diary web/dist; do [ -d ~/$STAGE/\$d ] || { [ -d ~/$R_DIR/\$d ] && mkdir -p ~/$STAGE/\$(dirname \$d) && cp -al ~/$R_DIR/\$d ~/$STAGE/\$d; } || true; done"
  rsync -az --delete "${EXCL[@]}" "$REPO/core/" "$HOST:$STAGE/core/"
  [[ -d "$REPO/diary" ]] && rsync -az --delete "${EXCL[@]}" "$REPO/diary/" "$HOST:$STAGE/diary/"
  [[ -d "$REPO/web/dist" ]] && rsync -az --delete "$REPO/web/dist/" "$HOST:$STAGE/web/dist/"
  if [[ -d "$OTA_DIR" ]]; then
    for f in "$OTA_DIR"/*.apk "$OTA_DIR"/*.zip "$OTA_DIR"/*.exe; do
      [[ -f "$f" ]] || continue; n="${f##*/}"; l="$(shasum -a 256 "$f" | awk '{print $1}')"
      r="$(ssh -o BatchMode=yes "$HOST" "shasum -a 256 ~/$R_HOME/dist/$n 2>/dev/null | awk '{print \$1}'" || true)"
      [[ "$l" == "$r" ]] && { echo "# $n 线上已是这一版，不传"; continue; }
      rsync -a "$f" "$HOST:$STAGE/ota/$n"
      r="$(ssh -o BatchMode=yes "$HOST" "shasum -a 256 ~/$STAGE/ota/$n | awk '{print \$1}'")"
      [[ "$l" == "$r" ]] || { echo "✗ $n 暂存后 SHA256 不一致（本机 $l / 远端 ${r}）" >&2; exit 1; }
      echo "# $n 已暂存并校验"
    done
  fi
  # PAM_WIN_REMOTE（windows.json）/ PAM_APK_REMOTE（android.json）：安装包 / APK 已在这台主机上打好并校验过（release_daheng_build.sh build），在它本机拷进暂存，不经 Mac；
  # 先比线上字节数，一样再比 SHA256，都一致就不动；先拷成 ota-part/ 下的临时文件、校验后 mv 进 ota/，switch 再 mv 进 dist
  for rj in ${PAM_WIN_REMOTE:-} ${PAM_APK_REMOTE:-}; do
    wl="$(python3 -c 'import json, sys; j = json.load(open(sys.argv[1])); print(j["host"], j["dir"]); [print(e["file"], e["sha256"], e["size"]) for e in j["files"].values()]' "$rj")" || { echo "✗ 读不了 ${rj}" >&2; exit 1; }
    read -r wh wd <<< "$(head -1 <<< "$wl")"
    [[ "$wh" == "$HOST" ]] || { echo "✗ ${rj##*/} 的包在 ${wh}，不是部署主机 ${HOST}" >&2; exit 1; }
    while read -r n s z; do
      r="$(ssh -n -o BatchMode=yes "$HOST" "f=~/$R_HOME/dist/$n; [ \"\$(stat -c %s \$f 2>/dev/null)\" = $z ] && shasum -a 256 \$f | awk '{print \$1}'" || true)"
      [[ "$s" == "$r" ]] && { echo "# $n 线上已是这一版，不传"; continue; }
      r="$(ssh -n -o BatchMode=yes "$HOST" "set -e; mkdir -p ~/$STAGE/ota-part; cp ~/$wd/$n ~/$STAGE/ota-part/$n; mv ~/$STAGE/ota-part/$n ~/$STAGE/ota/$n; shasum -a 256 ~/$STAGE/ota/$n | awk '{print \$1}'")" || r=""
      [[ "$s" == "$r" ]] || { echo "✗ $n 在 $HOST 本机暂存后 SHA256 不一致（${rj##*/} $s / 暂存 ${r:-无}）" >&2; exit 1; }
      echo "# $n 已在 $HOST 本机暂存并校验（不经 Mac 上传）"
    done < <(tail -n +2 <<< "$wl")
  done
  echo "STAGED $HOST:~/$STAGE"
elif [[ "$MODE" == switch ]]; then
  # heyi 本机一次切换；manifest 不在这里换（deploy_core.sh 最后传，保证包先到位）
  ssh -o BatchMode=yes "$HOST" "set -e; cd ~
    rsync -a --delete ${EXCL[*]} $STAGE/core/ $R_DIR/core/
    [ -d $STAGE/diary ] && rsync -a --delete ${EXCL[*]} $STAGE/diary/ $R_DIR/diary/
    [ -d $STAGE/web/dist ] && mkdir -p $R_DIR/web/dist && rsync -a --delete $STAGE/web/dist/ $R_DIR/web/dist/
    mkdir -p $R_HOME/dist; for f in $STAGE/ota/*; do [ -f \"\$f\" ] && mv -f \"\$f\" $R_HOME/dist/; done; true"
  echo "SWITCHED ${HOST}（core/web/包已到线上，等 deploy_core 换 manifest + 重启）"
else echo "未知模式 $MODE" >&2; exit 2; fi
