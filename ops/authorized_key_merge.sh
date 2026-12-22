#!/bin/bash
# 干什么：往一个 authorized_keys 里「合并」写进一行，或只删一行——只动自己那一把键，别人的键原样留着。
#   为什么：public_cn_path.sh / public_edge_path.sh 以前用 `tee` 整个文件覆盖（--remove 还会 userdel 整个 familiartun），同一台云主机上 familiartun 还挂着别的通道的键
#   （如 sunny）时，谁后跑谁把对方的键顶掉；11-12 阿里云 familiartun 的 familiar-cn1 键就这样丢了，隧道断了两天没人知道。
# 怎么跑（本机或 ssh 远端都行，纯 bash + awk，不依赖别的）：
#   bash ops/authorized_key_merge.sh --file <authorized_keys 路径> --tag <自己那把键的注释> --line '<完整一行：选项 + 公钥 + 注释>' [--owner user:group]
#   bash ops/authorized_key_merge.sh --file <路径> --tag <注释> --remove      只删自己那一行（其余不动；删完剩几把键打印出来，由调用方决定要不要删用户）
#   远端：ssh host "sudo bash -s -- --file … --tag … --line $(printf %q "$LINE")" < ops/authorized_key_merge.sh
# 规则：
#   1. 识别「自己那一行」：公钥本体（base64 段）和 --line 里的相同，或注释（公钥后面的文字）等于 --tag；这样的旧行换成新行，其它行（含空行、# 注释）一字不动、顺序不变。
#   2. 改之前先备份成 <文件>.bak-<时间戳>（文件内容不变就不改、不备份）；写临时文件再 mv，权限 600，--owner 给了就 chown。
#   3. 写完校验：自己那行在且只出现一次（--remove 则一行不剩）、其它行与写之前逐行一致、键数量没少；不满足就用备份还原（原来没有这个文件就删掉），退出 1。
#   4. 文件不存在就创建（目录 700）；可重复执行，第二次起不改文件。
# 退出码：0 成功（含「无需改动」）；1 校验失败已回滚；2 参数不对。
# 自测：bash ops/test_authorized_key_merge.sh（AK_TEST_CORRUPT=1 只给自测用，故意把写出的文件弄坏以演示回滚）。
set -euo pipefail

FILE="" TAG="" LINE="" OWNER="" REMOVE=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --file) FILE="${2:-}"; shift 2 ;;
    --tag) TAG="${2:-}"; shift 2 ;;
    --line) LINE="${2:-}"; shift 2 ;;
    --owner) OWNER="${2:-}"; shift 2 ;;
    --remove) REMOVE=1; shift ;;
    -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
    *) echo "未知参数 $1" >&2; exit 2 ;;
  esac
done
[[ -n "$FILE" ]] || { echo "要给 --file" >&2; exit 2; }
[[ "$LINE" != *$'\n'* ]] || { echo "--line 只能是一行" >&2; exit 2; }

# 从一行里取公钥本体（blob）和注释（c）：第一个以 ssh- / ecdsa- / sk- 开头的字段是类型，下一个字段是本体，其余是注释（前面的是选项）
AWKLIB='function info(  i, j) { blob = ""; c = ""
  for (i = 1; i < NF; i++) if ($i ~ /^(ssh-|ecdsa-|sk-)/) { blob = $(i + 1); for (j = i + 2; j <= NF; j++) c = c (c == "" ? "" : " ") $j; break } }'
NEW_BLOB=""
if [[ -n "$LINE" ]]; then
  NEW_BLOB="$(printf '%s\n' "$LINE" | awk "$AWKLIB"' { info(); print blob }')"
  [[ -n "$NEW_BLOB" ]] || { echo "--line 里找不到公钥（要有 ssh-ed25519 / ssh-rsa / ecdsa-… 加一段 base64）" >&2; exit 2; }
  [[ -n "$TAG" ]] || TAG="$(printf '%s\n' "$LINE" | awk "$AWKLIB"' { info(); print c }')"
fi
if [[ $REMOVE == 1 ]]; then
  [[ -n "$TAG$NEW_BLOB" ]] || { echo "--remove 要给 --tag 或 --line，不然不知道删哪一行" >&2; exit 2; }
else
  [[ -n "$LINE" ]] || { echo "要给 --line（或用 --remove --tag）" >&2; exit 2; }
fi

# 其它行：不是键的行（空行、# 开头）原样输出；是键的行，本体或注释和「自己」相同的算自己（own=1），其余原样输出
others_of() { awk -v nb="$NEW_BLOB" -v tag="$TAG" "$AWKLIB"'
  /^[[:space:]]*(#|$)/ { print; next }
  { info(); own = 0
    if (blob != "" && blob == nb) own = 1
    if (tag != "" && c == tag) own = 1
    if (!own) print }' "$1"; }
own_count() { awk -v nb="$NEW_BLOB" -v tag="$TAG" "$AWKLIB"'
  /^[[:space:]]*(#|$)/ { next }
  { info(); if ((blob != "" && blob == nb) || (tag != "" && c == tag)) n++ }
  END { print n + 0 }' "$1"; }
nkeys() { awk '!/^[[:space:]]*(#|$)/' "$1" | wc -l | tr -d ' '; }

DIR="$(dirname "$FILE")"
[[ -d "$DIR" ]] || { mkdir -p "$DIR" && chmod 700 "$DIR"; [[ -z "$OWNER" ]] || chown "$OWNER" "$DIR"; }
WORK="$(mktemp -d "${DIR}/.akm.XXXXXX")"; trap 'rm -rf "$WORK"' EXIT
OLD="$WORK/old"; OTHERS="$WORK/others"; NEW="$WORK/new"
if [[ -f "$FILE" ]]; then cp "$FILE" "$OLD"; else : > "$OLD"; fi
others_of "$OLD" > "$OTHERS"
if [[ $REMOVE == 1 ]]; then cp "$OTHERS" "$NEW"; else { cat "$OTHERS"; printf '%s\n' "$LINE"; } > "$NEW"; fi

if [[ -f "$FILE" ]] && cmp -s "$FILE" "$NEW"; then
  echo "authorized_keys 已是目标内容，不改：${FILE}（剩 $(nkeys "$FILE") 把键）"
  [[ -z "$OWNER" ]] || chown "$OWNER" "$FILE"; chmod 600 "$FILE"; exit 0
fi
if [[ $REMOVE == 1 && ! -f "$FILE" ]]; then echo "没有 ${FILE}，无事可做"; exit 0; fi

BACKUP=""
if [[ -f "$FILE" ]]; then BACKUP="${FILE}.bak-$(date +%Y%m%d-%H%M%S)"; cp -p "$FILE" "$BACKUP"; fi
chmod 600 "$NEW"; [[ -z "$OWNER" ]] || chown "$OWNER" "$NEW"
mv "$NEW" "$FILE"
[[ "${AK_TEST_CORRUPT:-}" != 1 ]] || : > "$FILE"

# 校验：自己那行在且只一次（--remove：一行不剩）；剔掉自己之后剩下的行与写之前的「其它行」逐行一致；键总数 = 其它键 + 自己
verify() {
  local want=1; [[ $REMOVE == 1 ]] && want=0
  [[ -f "$FILE" ]] || return 1
  [[ "$(own_count "$FILE")" == "$want" ]] || return 1
  [[ $REMOVE == 1 || "$(awk -v l="$LINE" '$0 == l' "$FILE" | wc -l | tr -d ' ')" == 1 ]] || return 1
  others_of "$FILE" | cmp -s - "$OTHERS" || return 1
  [[ "$(nkeys "$FILE")" == "$(( $(nkeys "$OTHERS") + want ))" ]] || return 1
}
if ! verify; then
  if [[ -n "$BACKUP" ]]; then cp -p "$BACKUP" "$FILE"; else rm -f "$FILE"; fi
  echo "✗ 写入后校验没过（自己那行不对 / 别人的键数量或内容变了），已${BACKUP:+用 ${BACKUP} }还原：${FILE}" >&2
  exit 1
fi
if [[ $REMOVE == 1 ]]; then echo "authorized_keys 已删掉 ${TAG:-自己那行}：${FILE}（剩 $(nkeys "$FILE") 把键；备份 ${BACKUP}）"
else echo "authorized_keys 已合并：${FILE}（保留别的键 $(nkeys "$OTHERS") 把，写入 / 更新 ${TAG:-本机键} 1 把${BACKUP:+；备份 ${BACKUP}}）"; fi
