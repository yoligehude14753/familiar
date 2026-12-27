#!/usr/bin/env bash
# 「只减不增」检查的早失败入口：依次跑第 1 波的 7 个脚本检查（含端上调用点与契约表的对账 contract_scan.py）+ 旧状态词棘轮 ratchet_stale_status.py（M44 收尾，基线 0）+ 方法显式 kind 棘轮 ratchet_route_kind.py（基线 0）+ 测试替身签名棘轮 ratchet_fake_sig.py（基线 0）+ 深链 scheme 棘轮 + daheng 测试入口 basetemp 清理棘轮 ratchet_basetemp.py（基线 0）+ 更新说明检查 ops/release/tools/test_changelog_notes.py（CHANGELOG [Unreleased] 书写规则与发版取句行为，不绑定某一版内容），+ 随包安装脚本与 .sha256 同步检查（cli/scripts/sync-data.mjs --check，改了 core/scripts/install_core.sh 却没跑 sync-data 就失败），任何一个失败就退出非零（全部跑完再汇总）。
# 同样的检查也以 pytest 形式存在（core/tests/test_governance_ratchets.py 等），daheng 的全量 pytest 会跑到；
# 这里只是在装浏览器、跑 pytest 之前几秒内先失败。表与键属主、权限登记本身就是 pytest，不在这里。
# 用法：bash ops/ci/check_ratchets.sh        （在仓库任意位置；需要 core/ 里已 uv sync，contract_scan 要用 ast-grep）
# 非交互 SSH 的 PATH 里没有 uv：本脚本不自己找 uv，由入口 ops/verify_build.sh 统一解析并前置进 PATH（直接手工跑用交互式 shell 即可）。
# 已删除（不是注释掉）：单元分层与同层依赖、app.<属性> 计数、大文件行数、__file__ 拼资源路径。别从历史里恢复。
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "${REPO}/core" || exit 1
fail=0
run() {
  local name="$1"; shift
  if "$@"; then echo "✓ ${name}"; else echo "✗ ${name}" >&2; fail=1; fi
}
run "敏感参数默认值"                 python3 ../ops/ci/ratchet_sensitive_default.py
run "重复函数"                      uv run --frozen python ../ops/ci/dupname.py
run "死代码与过渡标记"              uv run --frozen python ../ops/ci/check_dead.py
# 按完整配置解释 noqa，仅阻断本批新增的两条规则；其他历史 lint 问题不在此批迁移。
# ruff 不在系统 PATH 里（非交互 SSH 尤其没有），经 uv 的项目环境调，与其余检查同一套锁定工具链。
outcome_lint() {
  local findings
  findings="$(uv run --frozen ruff check src/pam --output-format json)"
  printf '%s' "$findings" | python3 -c 'import json, sys; issues=[x for x in json.load(sys.stdin) if x["code"] in ("BLE001", "RUF100")]; [print(x["filename"], x["location"]["row"], x["code"], x["message"]) for x in issues]; sys.exit(bool(issues))'
}
run "宽泛捕获与有效 noqa"             outcome_lint
run "吞错只减不增"                  uv run --frozen python ../ops/ci/ratchet_swallow.py
run "旧写法（编码 / 子进程 / to_thread 等）" uv run --frozen python ../ops/ci/ratchet_misc.py
run "端上调用点 ↔ Core 契约"        uv run --frozen python ../ops/ci/contract_scan.py
run "旧状态词比较（基线 0）"         uv run --frozen python ../ops/ci/ratchet_stale_status.py
run "方法显式 kind（基线 0）"       uv run --frozen python ../ops/ci/ratchet_route_kind.py
run "测试替身吞签名（基线 0）"       uv run --frozen python ../ops/ci/ratchet_fake_sig.py
run "写失败被吞掉（只减不增）"         python3 ../ops/ci/ratchet_write_swallow.py
run "深链 scheme 硬编码（基线 0）"      python3 ../ops/ci/ratchet_scheme.py
run "daheng 跑 pytest 必须指定并清理 basetemp（基线 0）" python3 ../ops/ci/ratchet_basetemp.py
run "站点资产（assetlinks / scheme 生成物）" python3 ../ops/ci/gen_site_assets.py --check
run "口令契约生成物（proto/codes.json → 各端）" python3 ../ops/ci/gen_codes.py --check --quiet
run "口令实现与端上常量一致" python3 ../ops/ci/gen_codes.py --check-platforms --platform android,windows,macos
run "无 Group 契约产物" python3 ../ops/ci/gen_nogroup_contract.py --check
run "卸载清单身份生成物" python3 ../ops/ci/gen_identity_assets.py --check
run "AI 助手文案生成物" python3 ../site/agent-prompt/gen.py --check
run "AI 助手手工文档与精简步骤一致" python3 ../site/agent-prompt/gen.py --check-docs
run "安装命令文案单一来源" python3 ../ops/ci/sync_install_copy.py --check
run "改名账目" python3 ../ops/ci/rename_ledger.py --check
run "改名账目（文档块）" python3 ../ops/ci/rename_ledger.py --check-docs
run "发布身份（包名 / bin / 旧命令 / registry）" python3 ../ops/ci/check_release_identity.py --offline
run "随包安装脚本与哈希同步（cli/data）" node ../cli/scripts/sync-data.mjs --check
# 年报文档口径与精简双文档（Wave 4 T4）：文档点名的代码位置 / 图标数字 / 阻塞词 / 决策与归档入口，fail-closed。
run "年报文档引用与口径"              uv run --frozen python ../ops/ci/check_annual_docs.py --quiet
# 品牌图标库生成物（Wave 4 T3）：生成物核对无条件进早失败入口，脚本缺失即失败（fail-closed）。
run "品牌图标库生成物"              python3 ../ops/ci/gen_brand_marks.py --check
run "更新说明书写规则与取句行为"      python3 -I ../ops/release/tools/test_changelog_notes.py
exit "${fail}"
