#!/usr/bin/env bash
# 干什么：ops/authorized_key_merge.sh 自测 + 静态闸门（运维脚本里不许再有覆盖写 authorized_keys 的写法）。只用临时目录里的假 authorized_keys，不碰任何真机器。
# 怎么跑：bash ops/test_authorized_key_merge.sh（全过 exit 0）
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
MERGE="$HERE/authorized_key_merge.sh"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
fail=0
check() {  # check <说明> <期望> <实际>
  if [[ "$2" == "$3" ]]; then echo "ok   $1"; else echo "FAIL $1：期望 [$2] 实际 [$3]"; fail=1; fi
}
# 假公钥（base64 段是随便写的，只要格式像）
KA1='AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA1'
KA2='AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA2'
KB='AAAAC3NzaC1lZDI1NTE5AAAAIBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB'
OPT_A='restrict,port-forwarding,permitlisten="127.0.0.1:18821",command="/bin/false"'
OPT_B='restrict,port-forwarding,permitlisten="127.0.0.1:22181",permitopen="127.0.0.1:1"'
LINE_A1="${OPT_A} ssh-ed25519 ${KA1} familiar-cn1"
LINE_A2="${OPT_A} ssh-ed25519 ${KA2} familiar-cn1"      # 同一个注释、换了钥匙（重新生成）
LINE_B="${OPT_B} ssh-ed25519 ${KB} familiar-tunnel-sunny"
merge() { bash "$MERGE" --file "$F" --tag familiar-cn1 --line "$1" >/dev/null 2>"$tmp/err"; }
mode() { stat -f %Lp "$1" 2>/dev/null || stat -c %a "$1"; }
cnt() { awk '!/^[[:space:]]*(#|$)/' "$1" | wc -l | tr -d ' '; }

# 1) 文件不存在 → 创建，600，只有自己那行
F="$tmp/d1/.ssh/authorized_keys"
merge "$LINE_A1"; check "文件不存在时创建（exit 0）" 0 "$?"
check "新文件只有自己那行" "$LINE_A1" "$(cat "$F")"
check "新文件权限 600" 600 "$(mode "$F")"
check "新建目录权限 700" 700 "$(mode "$tmp/d1/.ssh")"

# 2) 已有 A、B：只更新 A（换钥匙），B 保留；A 的旧钥匙不再出现
F="$tmp/d2/authorized_keys"; mkdir -p "$tmp/d2"
printf '%s\n%s\n' "$LINE_A1" "$LINE_B" > "$F"; chmod 644 "$F"
merge "$LINE_A2"; check "更新 A（exit 0）" 0 "$?"
check "B 那行原样保留" 1 "$(grep -cxF -- "$LINE_B" "$F")"
check "A 换成新钥匙" 1 "$(grep -cxF -- "$LINE_A2" "$F")"
check "A 的旧钥匙没了" 0 "$(grep -c -- "$KA1" "$F")"
check "键总数仍是 2" 2 "$(cnt "$F")"
check "权限被设成 600" 600 "$(mode "$F")"
check "改之前留了备份" 1 "$(ls "$tmp"/d2/authorized_keys.bak-* 2>/dev/null | wc -l | tr -d ' ')"
check "备份内容是改之前的" "$(printf '%s\n%s\n' "$LINE_A1" "$LINE_B")" "$(cat "$tmp"/d2/authorized_keys.bak-*)"

# 3) 重复执行幂等：文件内容不变、不再多出备份
before="$(cat "$F")"
merge "$LINE_A2"; check "重复执行 exit 0" 0 "$?"
check "重复执行内容不变" "$before" "$(cat "$F")"
check "重复执行不再备份" 1 "$(ls "$tmp"/d2/authorized_keys.bak-* | wc -l | tr -d ' ')"

# 4) 只有 B（A 丢了——11-12 的现场）：补回 A，B 保留
F="$tmp/d4/authorized_keys"; mkdir -p "$tmp/d4"; printf '%s\n' "$LINE_B" > "$F"
merge "$LINE_A1"; check "补回 A（exit 0）" 0 "$?"
check "A、B 都在" 2 "$(cnt "$F")"
check "B 原样" 1 "$(grep -cxF -- "$LINE_B" "$F")"

# 5) 其它行（空行、# 注释、没有尾换行的最后一行）原样保留；按公钥本体识别（注释不同也算自己）
F="$tmp/d5/authorized_keys"; mkdir -p "$tmp/d5"
printf '# 运维备注\n\n%s\n%s' "$LINE_B" "${OPT_A} ssh-ed25519 ${KA1} 旧注释" > "$F"
merge "$LINE_A1"; check "按本体识别旧行（exit 0）" 0 "$?"
check "注释行保留" 1 "$(grep -cxF -- '# 运维备注' "$F")"
check "B 保留" 1 "$(grep -cxF -- "$LINE_B" "$F")"
check "旧注释那行被换掉" 0 "$(grep -c -- '旧注释' "$F")"
check "键总数 2" 2 "$(cnt "$F")"

# 6) 校验失败 → 回滚并非零退出（AK_TEST_CORRUPT=1 故意把写出的文件弄坏）
F="$tmp/d6/authorized_keys"; mkdir -p "$tmp/d6"; printf '%s\n%s\n' "$LINE_A1" "$LINE_B" > "$F"
before="$(cat "$F")"
AK_TEST_CORRUPT=1 bash "$MERGE" --file "$F" --tag familiar-cn1 --line "$LINE_A2" >/dev/null 2>"$tmp/err"; rc=$?
check "校验失败退出 1" 1 "$rc"
check "校验失败后文件还原" "$before" "$(cat "$F")"
check "错误信息写明已还原" 1 "$(grep -c '已' "$tmp/err")"
F="$tmp/d6b/authorized_keys"; mkdir -p "$tmp/d6b"
AK_TEST_CORRUPT=1 bash "$MERGE" --file "$F" --tag familiar-cn1 --line "$LINE_A1" >/dev/null 2>&1; rc=$?
check "原本没文件、校验失败：退出 1" 1 "$rc"
check "原本没文件、校验失败：不留空文件" no "$([[ -e "$F" ]] && echo yes || echo no)"

# 7) 参数不对
bash "$MERGE" --file "$tmp/x" --line 'not a key' >/dev/null 2>&1; check "行里没有公钥 → exit 2" 2 "$?"
bash "$MERGE" --line "$LINE_A1" >/dev/null 2>&1; check "缺 --file → exit 2" 2 "$?"
check "参数不对不创建文件" no "$([[ -e "$tmp/x" ]] && echo yes || echo no)"

# 7b) --remove：只删自己，别人的留着；没有别的键时文件空（调用方据此删用户）；文件不存在无事可做
F="$tmp/d7/authorized_keys"; mkdir -p "$tmp/d7"; printf '%s\n%s\n' "$LINE_A1" "$LINE_B" > "$F"
bash "$MERGE" --file "$F" --tag familiar-cn1 --remove >/dev/null 2>&1; check "--remove exit 0" 0 "$?"
check "--remove 后只剩 B" "$LINE_B" "$(cat "$F")"
bash "$MERGE" --file "$F" --tag familiar-tunnel-sunny --remove >/dev/null 2>&1
check "--remove 最后一把后没有键" 0 "$(cnt "$F")"
bash "$MERGE" --file "$tmp/none/authorized_keys" --tag x --remove >/dev/null 2>&1; check "--remove 文件不存在 exit 0" 0 "$?"
bash "$MERGE" --file "$F" --remove >/dev/null 2>&1; check "--remove 不给 --tag/--line → exit 2" 2 "$?"

# 7c) 经 ssh 那样的「bash -s + printf %q」传参（行里有引号、逗号、等号）一字不差落盘
F="$tmp/d8/authorized_keys"; mkdir -p "$tmp/d8"
bash -c "bash -s -- --file '$F' --tag familiar-cn1 --line $(printf %q "$LINE_A1")" < "$MERGE" >/dev/null 2>&1; check "经 bash -s 传参 exit 0" 0 "$?"
check "经 bash -s 传参后行一字不差" "$LINE_A1" "$(cat "$F")"

# 8) 静态闸门：ops/ 下的脚本不许再用 tee（不带 -a）或 > 覆盖写 authorized_keys；写它都要走 authorized_key_merge.sh
bad=""
for f in "$HERE"/*.sh; do
  case "$f" in */authorized_key_merge.sh|*/test_authorized_key_merge.sh) continue ;; esac
  # tee（不带 -a）写到 authorized_keys，或 > 重定向到 authorized_keys；注释行不算
  hit="$(grep -nE 'authorized_keys' "$f" | grep -vE '^[0-9]+:[[:space:]]*#' | grep -E '(tee( +-[b-zA-Z]+)* +[^|]*authorized_keys)|((^|[^>])>[[:space:]]*[^[:space:]>&|]*authorized_keys)' | grep -vE 'tee +-a' || true)"
  [[ -z "$hit" ]] || bad+="${f##*/}: ${hit}"$'\n'
done
check "没有覆盖写 authorized_keys 的脚本" "" "$bad"
for s in public_cn_path.sh public_edge_path.sh egress_tunnel.sh; do
  [[ "$(grep -c 'authorized_key_merge\.sh' "$HERE/$s")" -ge 1 ]] && r=yes || r=no
  check "$s 用 authorized_key_merge.sh" yes "$r"
done
# 静态闸门自己能抓到坏写法（拿旧写法当样本）
sample="$tmp/sample.sh"; printf '%s\n' 'echo x | $SUDO tee /home/familiartun/.ssh/authorized_keys >/dev/null' > "$sample"
mkdir -p "$tmp/gate"; cp "$sample" "$tmp/gate/bad.sh"
hit="$(grep -nE 'authorized_keys' "$tmp/gate/bad.sh" | grep -E '(tee( +-[b-zA-Z]+)* +[^|]*authorized_keys)' | grep -vE 'tee +-a' || true)"
[[ -n "$hit" ]] && r=caught || r=missed; check "静态闸门能抓到旧的 tee 覆盖写" caught "$r"

[[ $fail == 0 ]] && echo "全部通过" || echo "有失败"
exit $fail
