#!/usr/bin/env bash
# 切换 daheng 已准备好的 Familiar147 检出，保留旧单元和数据目录。旧路径回退用 rollback。
# 在本机运行 bash ops/deploy/activate_daheng.sh test|prod <完整提交号|rollback>。先切测试，再切生产。
# 依赖 daheng.env、SSH、远端 systemd 用户服务、独立的 uv 环境及同一提交构建的 web/dist。
set -euo pipefail
DEPLOY_ROOT="$(cd "$(dirname "$0")" && pwd)"
. "$DEPLOY_ROOT/lib/common.sh"
. "$DEPLOY_ROOT/lib/profile.sh"
load_profile daheng
guard_test_only "$SERVICE" "$PAM_HOME" "$PORT" "$REPO_PATH" "$LIVE_SERVICE" "$LIVE_PORT" "$LIVE_PAM_HOME" "$LIVE_REPO_PATH"
case "${1:-}" in
  test) unit=$SERVICE; repo=$REPO_PATH; other=$LIVE_REPO_PATH; port=$PORT; data=$PAM_HOME; node=daheng-test ;;
  prod) unit=$LIVE_SERVICE; repo=$LIVE_REPO_PATH; other=$REPO_PATH; port=$LIVE_PORT; data=$LIVE_PAM_HOME; node=daheng ;;
  *) die '请选择 test 或 prod' ;;
esac
sha=${2:?请指定完整提交号或 rollback}
[[ $sha == rollback || $sha =~ ^[0-9a-f]{40}$ ]] || die '需要完整提交号'
ssh -o BatchMode=yes "$DEPLOY_HOST" bash -s -- "$unit" "$repo" "$other" "$port" "$data" "$node" "$sha" "$PORT" <<'REMOTE'
set -euo pipefail
unit=$1 repo=$2 other=$3 port=$4 data=$5 node=$6 sha=$7 test_port=$8
folder="$HOME/.config/systemd/user/$unit.d"
conf="$folder/90-familiar147.conf"
exec 9>>/tmp/heyi-core-pytest.lock
flock -n 9 || { echo '部署或测试正在进行' >&2; exit 1; }
health() {
  python3 - "$1" "$2" "$sha" "${3:-}" <<'PY'
import hashlib,json,sys,urllib.request
port,node,sha,identity=sys.argv[1:]
base='http://127.0.0.1:'+port
with urllib.request.urlopen(base+'/v1/health',timeout=4) as r: d=json.load(r)
assert d['ok'] and d['core_id']==node and d['role']=='primary' and d['host_id']
if identity:
    assert d['host_id']==identity
    assert d['core_version']==d['web_version']==json.load(open('web/dist/version.json'))
    assert d['core_version']['sha']==sha[:8]
    with urllib.request.urlopen(base+'/',timeout=4) as r: page=r.read()
    assert page==open('web/dist/index.html','rb').read()
    assert d['web_build']==hashlib.sha256(page).hexdigest()[:12]
    print(node,d['core_version'],d['web_build'])
else: print(d['host_id'])
PY
}
restore_original() {
  local old_path old_id pid
  old_path=$(sed -n 's|^WorkingDirectory=%h/||p' "$HOME/.config/systemd/user/$unit")
  old_id=${identity:-$(health "$port" "$node" 2>/dev/null || true)}
  rm -f "$conf"
  systemctl --user daemon-reload
  systemctl --user restart "$unit"
  for i in {1..30}; do
    pid=$(systemctl --user show -p MainPID --value "$unit")
    if [[ $(readlink "/proc/$pid/cwd" || true) == "$HOME/$old_path" ]] && current=$(health "$port" "$node" 2>/dev/null); then
      [[ -z $old_id || $current == "$old_id" ]] || return 1
      echo "$unit 已恢复原路径和节点"
      return 0
    fi
    sleep 1
  done
  return 1
}
if [[ $sha == rollback ]]; then
  if [[ -f $conf ]]; then restore_original; fi
  systemctl --user is-active "$unit"
  exit
fi
cd "$repo"
[[ $(git rev-parse HEAD) == "$sha" && -z $(git status --porcelain) && ! -e core/BUILD_INFO.json ]]
bin="$repo/core/.venv/bin/pam"
gate="$repo/ops/deploy/check_code_provenance.sh"
"$gate" --repo "$repo" --forbid "$other" --bin "$bin" --label "$unit" | tail -1
python3 - "$sha" <<'PY'
import json,sys,pathlib
p=pathlib.Path
assert json.load(open('web/dist/version.json'))=={'version':p('VERSION').read_text().strip(),'sha':sys.argv[1][:8]}
assert p('web/dist/index.html').stat().st_size>0
PY
if [[ $node == daheng ]]; then
  test_identity=$(health "$test_port" daheng-test)
  [[ -n $test_identity ]]
  health "$test_port" daheng-test "$test_identity"
fi
identity=$(health "$port" "$node")
[[ -n $identity ]]
verify() {
  systemctl --user is-active --quiet "$unit" &&
  "$gate" --repo "$repo" --forbid "$other" --via-unit "$unit" --pam-home "$data" --label "$unit" | tail -1 &&
  health "$port" "$node" "$identity"
}
if [[ -f $conf ]]; then verify; exit; fi
# 原单元保留节点身份、GPU 限制和生产出口配置。只改启动路径并去掉旧测试源码优先项。
start=$(sed -n 's|^ExecStart=%h/personal-ai-muse/core/.venv/bin/pam serve |serve |p' "$HOME/.config/systemd/user/$unit")
[[ $start == 'serve --host '*" --port $port" ]]
mkdir -p "$folder"
cat >"$conf" <<UNIT
[Unit]
Description=Familiar Core ($node)
[Service]
WorkingDirectory=$repo/core
UnsetEnvironment=PYTHONPATH
ExecStartPre=$gate --repo $repo --forbid $other --bin $bin --label $unit
ExecStart=
ExecStart=$bin $start
UNIT
if systemctl --user daemon-reload && systemctl --user restart "$unit"; then
  for i in {1..30}; do
    if curl -fsS -m 2 "http://127.0.0.1:$port/v1/health" >/dev/null 2>&1; then
      if verify; then mkdir -p .git/deploy-state; echo "$sha" >.git/deploy-state/deployed.sha; exit 0; fi
      break
    fi
    sleep 1
  done
fi
echo "$unit 校验失败，恢复原单元" >&2
restore_original
exit 1
REMOTE
