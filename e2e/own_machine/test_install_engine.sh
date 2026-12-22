#!/bin/bash
# Familiar「GPU 机器自动装推理引擎」（core/scripts/install_engine.sh，user journey 3.27）测试
# 怎么跑：bash e2e/own_machine/test_install_engine.sh      KEEP=1 保留临时目录
# 各用例独立、HOME 指到隔离临时目录、trap 清理；不碰真机、不下载任何东西（真下载的那一步用 ENGINE_FAKE_INSTALL=1 换成 PATH 里的假 strata）。
#
# 要测的情况：
#   1. --dry-run（32 GB 单卡、16 GB 内存）：按内存 + 显存分档选 Swift IQ2_XS；STEP 行齐全；什么文件都不写
#   2. --plan（80 GB、256 GB 内存）：选最大的一档，JSON 带 download_gb / minutes / text，分钟数按每分钟 1 GB 估
#   3. --plan 没有 GPU：ok=false，reason 说没显卡
#   4. --plan 磁盘不够：ok=false，reason 提到磁盘
#   5. --model 指定不存在的 id：ok=false
#   6. 假安装全流程：假 strata / systemctl / loginctl / curl，退出 0，单元文件写进 $HOME/.config/systemd/user，ExecStart 指向 install 写出的 run config
#   7. 假安装里 strata install 失败：STEP:fail:model 带日志里的报错，不写单元
#   8. 选型照 Strata 推荐规则：内存少显存多 → Coder（low-RAM）；内存 24 + 显存 8 → Gyro-S；内存 8 + 显存 8 → 装不了，reason 说内存
#   9. Mac 选型（mac_fit.recommend_model）：96 GB → IQ3_S、64 GB → Q2_0 常驻、32 GB → Q2_0 流式；24 GB 默认不装（memory_untested）、加 --allow-untested 才装；8 GB 装不了
#  10. 不支持的平台：Intel Mac、macOS 14、Linux ARM64 非 Spark、Intel Arc（manual_model）、AMD 不支持的卡——全部 ok=false，class 和 next 齐
#  11. AMD（钩子 + 假 sysfs）、DGX Spark（aarch64 + GB10，显存列 [N/A]）：选型和 backend 对
#  12. Mac 假安装全流程：strata launch（不是 install）、launchd 的 plist、launchctl bootstrap、卸载标记（fresh_terminal / service.kind）
#  13. Linux 假安装：strata install 没带上引擎 → 补 strata update；已有 Terminal 和数据目录 → 标记 fresh_terminal=false
#  14. 失败分类：磁盘 / 网络 / 权限的报错 → FAILURE 行带 class 和 next；没 systemd → strata runtime start
#  15. 卸载联动：用 12（Mac）和 13（Linux）装出来的真标记，跑 Python 卸载执行器（系统命令用假的）：启动项、plist / 单元、Strata 目录和权重按标记清掉；用户原来就有 Strata 的（13b）模型留着

set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
S="$ROOT/core/scripts/install_engine.sh"
TMP="$(mktemp -d)"
EXIT_CODE=0
_cleanup() { if [[ -n "${KEEP:-}" ]]; then echo "临时目录：$TMP"; else rm -rf "$TMP"; fi; }
trap _cleanup EXIT
_pass() { echo "  ✓ $1"; }
_fail() { echo "  ✗ $1"; EXIT_CODE=1; }
check() { if eval "$2"; then _pass "$1"; else _fail "$1"; fi; }

echo "════════════════════════════════════════════════════════════"
echo " Familiar own-machine 装引擎（install_engine.sh）"
echo "════════════════════════════════════════════════════════════"
[[ -f "$S" ]] || { echo "找不到 $S"; exit 1; }
GB=1048576

# 1. dry-run
h="$TMP/h1"; mkdir -p "$h"
out="$(HOME="$h" ENGINE_NVIDIA_SMI_OUT='NVIDIA GeForce RTX 5090, 32607' ENGINE_MEM_GB=16 ENGINE_DF_KB=$((500*GB)) bash "$S" --dry-run 2>&1)"; rc=$?
echo "用例 1：--dry-run 32 GB 显存、16 GB 内存"
check "退出 0" "[[ $rc -eq 0 ]]"
check "选 Swift IQ2_XS（16 + 32 - 5 = 43，40 GB 档）" "grep -q 'swift-iq2xs' <<< \"\$out\""
check "strata install 只装不启动、带真实的 family / model" "grep -q 'install --family swift --model IQ2_XS --context 131072 --source huggingface --no-start --no-browser --yes' <<< \"\$out\""
check "单元开 batch MTP" "grep -q 'Environment=STRATA_BATCH_MTP=1' <<< \"\$out\""""
for id in detect plan terminal model unit wait; do check "STEP:done:$id" "grep -q \"^STEP:done:$id\$\" <<< \"\$out\""; done
check "没写任何文件（HOME 仍为空）" "[[ -z \"\$(ls -A \"$h\")\" ]]"
check "单元里有 strata serve --port 18099" "grep -q 'strata serve --profile .* --port 18099' <<< \"\$out\""

# 2. plan 80 GB
echo "用例 2：--plan 80 GB"
out="$(HOME="$TMP/h2" ENGINE_NVIDIA_SMI_OUT='NVIDIA H100, 81559' ENGINE_MEM_GB=256 ENGINE_DF_KB=$((500*GB)) bash "$S" --plan)"
check "只有一行 JSON" "[[ \$(wc -l <<< \"\$out\") -eq 1 ]] && python3 -c 'import json,sys; json.loads(sys.argv[1])' \"\$out\""
check "ok=true 选最大档 IQ3_S" "python3 -c 'import json,sys; d=json.loads(sys.argv[1]); assert d[\"ok\"] and d[\"model\"]==\"qwen-iq3s\" and d[\"strata_model\"]==\"IQ3_S\" and d[\"vram_gb\"]==80 and d[\"mem_gb\"]==256' \"\$out\""
check "按每分钟 1 GB 估：下载 94 GB 约 94 分钟 + 准备 8 分钟" "python3 -c 'import json,sys; d=json.loads(sys.argv[1]); assert d[\"download_gb\"]==94 and d[\"download_minutes\"]==94 and d[\"prepare_minutes\"]==8 and d[\"minutes\"]==102 and \"约 102 分钟\" in d[\"text\"]' \"\$out\""

# 3. 没 GPU
echo "用例 3：--plan 没有 GPU"
out="$(HOME="$TMP/h3" ENGINE_NVIDIA_SMI_OUT='' ENGINE_DF_KB=$((500*GB)) bash "$S" --plan)"
check "ok=false 且 reason 说没显卡" "python3 -c 'import json,sys; d=json.loads(sys.argv[1]); assert d[\"ok\"] is False and \"显卡\" in d[\"reason\"] and d[\"gpu_count\"]==0' \"\$out\""
rc=0; HOME="$TMP/h3" ENGINE_NVIDIA_SMI_OUT='' bash "$S" --dry-run >"$TMP/o3" 2>&1 || rc=$?
check "dry-run 没 GPU 退出非 0 且 STEP:fail:plan" "[[ $rc -ne 0 ]] && grep -q '^STEP:fail:plan:' \"$TMP/o3\""

# 4. 磁盘不够
echo "用例 4：--plan 磁盘不够"
out="$(HOME="$TMP/h4" ENGINE_NVIDIA_SMI_OUT='NVIDIA A10, 23028' ENGINE_MEM_GB=64 ENGINE_DF_KB=$((60*GB)) bash "$S" --plan)"
check "ok=false 且 reason 提到磁盘" "python3 -c 'import json,sys; d=json.loads(sys.argv[1]); assert d[\"ok\"] is False and \"磁盘\" in d[\"reason\"]' \"\$out\""

# 5. 指定不存在的模型
echo "用例 5：--model 不存在"
out="$(HOME="$TMP/h5" ENGINE_NVIDIA_SMI_OUT='NVIDIA A10, 23028' ENGINE_DF_KB=$((500*GB)) bash "$S" --plan --model nope)"
check "ok=false" "python3 -c 'import json,sys; d=json.loads(sys.argv[1]); assert d[\"ok\"] is False and \"nope\" in d[\"reason\"]' \"\$out\""

# 6. 假安装全流程
echo "用例 6：假安装全流程"
h="$TMP/h6"; bin="$TMP/bin6"; mkdir -p "$h" "$bin"
cat >"$bin/strata" <<'F'
#!/bin/bash
# 假 strata：install 边「下载」边写文件、最后写 run config；别的子命令什么都不做
if [ "$1" = install ]; then
  echo "$@" >>"$FAKE_LOG"
  d="$HOME/.local/share/strata"; mkdir -p "$d/install" "$d/Strata-data/models"
  for i in 1 2 3; do head -c 3000000 /dev/zero >"$d/Strata-data/models/part$i"; sleep 1; done
  echo "downloading ... done"
  echo '{"model_name":"fake"}' >"$d/install/strata-fake.json"
fi
F
cat >"$bin/systemctl" <<'F'
#!/bin/bash
echo "systemctl $*" >>"$FAKE_LOG"
F
cat >"$bin/loginctl" <<'F'
#!/bin/bash
echo "loginctl $*" >>"$FAKE_LOG"
F
cat >"$bin/curl" <<'F'
#!/bin/bash
echo "curl $*" >>"$FAKE_LOG"
echo '{"data":[{"id":"fake"}]}'
F
chmod +x "$bin"/*
rc=0
HOME="$h" PATH="$bin:$PATH" FAKE_LOG="$TMP/fake6.log" ENGINE_FAKE_INSTALL=1 ENGINE_PROGRESS_S=1 ENGINE_NVIDIA_SMI_OUT='NVIDIA A10, 23028' ENGINE_MEM_GB=64 \
  ENGINE_DF_KB=$((500*GB)) bash "$S" --yes >"$TMP/o6" 2>&1 || rc=$?
check "退出 0" "[[ $rc -eq 0 ]]"
check "全部 STEP:done" "[[ \$(grep -c '^STEP:done:' \"$TMP/o6\") -eq 6 ]]"
unit="$h/.config/systemd/user/strata.service"
check "写了单元文件" "[[ -f \"$unit\" ]]"
check "ExecStart 指向 install 写出的 run config" "grep -q 'ExecStart=.*strata serve --profile .*/install/strata-fake.json --host 127.0.0.1 --port 18099' \"$unit\""
check "单元开 batch MTP" "grep -q '^Environment=STRATA_BATCH_MTP=1' \"$unit\""
check "下载期间有 PROGRESS 行，text 带已下 / 速度 / 还要多久" "grep '^PROGRESS:' \"$TMP/o6\" | grep -q '\"stage\":\"model\"' && grep '^PROGRESS:' \"$TMP/o6\" | grep -qE '已下 [0-9.]+ / [0-9]+ GB，当前 [0-9.]+ MB/s，还要约 [0-9]+ 分钟'"
check "strata 自己的输出进 install.log、不进 stdout" "grep -q 'downloading ... done' \"$h/.local/state/strata/logs/install.log\" && ! grep -q 'downloading ... done' \"$TMP/o6\""
check "日志写文件、Restart=always" "grep -q 'StandardOutput=append:' \"$unit\" && grep -q '^Restart=always' \"$unit\""
check "strata install 带真实参数、只装不启动" "grep -q 'install --family qwen --model IQ3_S --context 131072 --source huggingface --no-start --no-browser --yes' \"$TMP/fake6.log\""
check "enable + restart 单元、enable-linger" "grep -q 'systemctl --user enable strata.service' \"$TMP/fake6.log\" && grep -q 'systemctl --user restart strata.service' \"$TMP/fake6.log\" && grep -q 'loginctl enable-linger' \"$TMP/fake6.log\""
check "等过 /v1/models" "grep -q '18099/v1/models' \"$TMP/fake6.log\""

# 7. strata install 失败
echo "用例 7：strata install 失败"
h="$TMP/h7"; bin="$TMP/bin7"; mkdir -p "$h" "$bin"; cp "$TMP/bin6/systemctl" "$TMP/bin6/loginctl" "$TMP/bin6/curl" "$bin/"
printf '#!/bin/bash\necho "error: not enough free disk space in /x: need ~70 GB, 3 GB free"\nexit 3\n' >"$bin/strata"; chmod +x "$bin"/*
rc=0
HOME="$h" PATH="$bin:$PATH" FAKE_LOG="$TMP/fake7.log" ENGINE_FAKE_INSTALL=1 ENGINE_PROGRESS_S=1 ENGINE_NVIDIA_SMI_OUT='NVIDIA A10, 23028' ENGINE_MEM_GB=64 \
  ENGINE_DF_KB=$((500*GB)) bash "$S" --yes >"$TMP/o7" 2>&1 || rc=$?
check "退出非 0" "[[ $rc -ne 0 ]]"
check "STEP:fail:model 带 strata 的报错" "grep -q '^STEP:fail:model:strata install 没成功（退出码 3）：error: not enough free disk space' \"$TMP/o7\""
check "不写单元" "[[ ! -e \"$h/.config/systemd/user/strata.service\" ]]"

# 8. 选型照 Strata 推荐规则
echo "用例 8：选型"
pick() { HOME="$TMP/h8" ENGINE_NVIDIA_SMI_OUT="NVIDIA X, $(( $2 * 1024 ))" ENGINE_MEM_GB="$1" ENGINE_DF_KB=$((500*GB)) bash "$S" --plan; }
check "内存 16 + 显存 24 → Coder（low-RAM）" "python3 -c 'import json,sys; d=json.loads(sys.argv[1]); assert d[\"model\"]==\"coder-iq1m\" and d[\"low_ram\"] is True and \"慢\" in d[\"text\"]' \"\$(pick 16 24)\""
check "内存 24 + 显存 8 → Gyro-S，提示显存不到 12 GB" "python3 -c 'import json,sys; d=json.loads(sys.argv[1]); assert d[\"model\"]==\"gyro-s\" and \"不到 12 GB\" in d[\"text\"]' \"\$(pick 24 8)\""
check "内存 48 + 显存 24 → IQ3_S（64 GB 档）" "python3 -c 'import json,sys; d=json.loads(sys.argv[1]); assert d[\"model\"]==\"qwen-iq3s\"' \"\$(pick 48 24)\""
check "内存 8 + 显存 8 → 装不了，reason 说内存" "python3 -c 'import json,sys; d=json.loads(sys.argv[1]); assert d[\"ok\"] is False and \"内存\" in d[\"reason\"] and d[\"text\"]==\"\"' \"\$(pick 8 8)\""

# 9. Mac 选型
echo "用例 9：Mac 选型"
mac() { HOME="$TMP/h9" ENGINE_UNAME_S=Darwin ENGINE_UNAME_M=arm64 ENGINE_MACOS_VER="${3:-15.2}" ENGINE_CHIP="Apple M4" ENGINE_MEM_GB="$1" ENGINE_DF_KB=$((500*GB)) bash "$S" --plan ${2:-}; }
js() { python3 -c "import json,sys; d=json.loads(sys.argv[1]); $2" "$1"; }
check "96 GB → IQ3_S，常驻，上下文 64K" "js \"\$(mac 96)\" 'assert d[\"ok\"] and d[\"model\"]==\"qwen-iq3s\" and d[\"low_ram\"] is False and d[\"context\"]==65536 and d[\"platform\"]==\"macos-arm64\" and d[\"backend\"]==\"metal\" and d[\"gpu_vendor\"]==\"apple\" and d[\"unified_memory\"] is True and d[\"service\"]==\"launchd\"'"
check "IQ3_S 只下读图编码器：84.5 GB 向上取整 85" "js \"\$(mac 96)\" 'assert d[\"download_gb\"]==85 and d[\"disk_need_gb\"]==93'"
check "64 GB → Q2_0 常驻（IQ3_XXS 的 55 GB 放不进 48 GB）" "js \"\$(mac 64)\" 'assert d[\"model\"]==\"qwen-q2\" and d[\"low_ram\"] is False and d[\"download_gb\"]==69'"
check "32 GB → Q2_0，专家从固态硬盘读，text 说回答会慢；上下文 32K" "js \"\$(mac 32)\" 'assert d[\"model\"]==\"qwen-q2\" and d[\"low_ram\"] is True and \"固态硬盘\" in d[\"text\"] and d[\"context\"]==32768 and \"没在这么小\" not in d[\"text\"]'"
check "24 GB 默认不装：class=memory_untested，reason 提到 32 GB，next 有 --allow-untested" "js \"\$(mac 24)\" 'assert d[\"ok\"] is False and d[\"class\"]==\"memory_untested\" and \"32 GB\" in d[\"reason\"] and \"--allow-untested\" in d[\"next\"] and d[\"text\"]==\"\"'"
check "24 GB 加 --allow-untested 才装，text 说没实测过" "js \"\$(mac 24 --allow-untested)\" 'assert d[\"ok\"] and d[\"model\"]==\"qwen-q2\" and \"没在这么小\" in d[\"text\"]'"
check "8 GB 装不了：class=memory" "js \"\$(mac 8)\" 'assert d[\"ok\"] is False and d[\"class\"]==\"memory\" and \"16 GB\" in d[\"reason\"]'"
check "Mac 磁盘不够：class=disk" "js \"\$(HOME=$TMP/h9 ENGINE_UNAME_S=Darwin ENGINE_UNAME_M=arm64 ENGINE_MACOS_VER=15.2 ENGINE_CHIP='Apple M4' ENGINE_MEM_GB=64 ENGINE_DF_KB=\$((50*GB)) bash $S --plan)\" 'assert d[\"ok\"] is False and d[\"class\"]==\"disk\"'"

# 10. 不支持的平台
echo "用例 10：不支持的平台"
check "Intel Mac：gpu_unsupported，reason 说 Intel 芯片" "js \"\$(HOME=$TMP/h10 ENGINE_UNAME_S=Darwin ENGINE_UNAME_M=x86_64 ENGINE_MACOS_VER=14.5 ENGINE_CHIP='Intel(R) Core(TM) i9' ENGINE_MEM_GB=64 ENGINE_DF_KB=\$((500*GB)) bash $S --plan)\" 'assert d[\"ok\"] is False and d[\"class\"]==\"gpu_unsupported\" and \"Intel\" in d[\"reason\"] and d[\"platform\"]==\"macos-x86_64\" and d[\"next\"]'"
check "macOS 14：os_version，reason 说要 macOS 15" "js \"\$(mac 64 '' 14.6)\" 'assert d[\"ok\"] is False and d[\"class\"]==\"os_version\" and \"macOS 15\" in d[\"reason\"] and \"软件更新\" in d[\"next\"]'"
check "Linux ARM64 没有 GB10：gpu_unsupported，reason 提 DGX Spark" "js \"\$(HOME=$TMP/h10 ENGINE_UNAME_M=aarch64 ENGINE_NVIDIA_SMI_OUT='NVIDIA A100, 40960' ENGINE_MEM_GB=128 ENGINE_DF_KB=\$((500*GB)) bash $S --plan)\" 'assert d[\"ok\"] is False and d[\"class\"]==\"gpu_unsupported\" and \"DGX Spark\" in d[\"reason\"] and d[\"platform\"]==\"linux-arm64\"'"
check "Intel Arc：manual_model，不替用户下权重，next 给 strata launch --model-path" "js \"\$(HOME=$TMP/h10 ENGINE_NVIDIA_SMI_OUT='' ENGINE_INTEL_OUT='Intel Corporation Battlemage G21 [Arc Pro B60], 24576' ENGINE_MEM_GB=64 ENGINE_DF_KB=\$((500*GB)) bash $S --plan)\" 'assert d[\"ok\"] is False and d[\"class\"]==\"manual_model\" and d[\"backend\"]==\"sycl\" and d[\"gpu_vendor\"]==\"intel\" and d[\"vram_gb\"]==24 and \"--model-path\" in d[\"next\"]'"
check "Intel 核显（UHD）不算 Arc：没显卡" "js \"\$(HOME=$TMP/h10 ENGINE_NVIDIA_SMI_OUT='' ENGINE_INTEL_OUT='Intel UHD Graphics 770, 0' ENGINE_MEM_GB=64 ENGINE_DF_KB=\$((500*GB)) bash $S --plan)\" 'assert d[\"ok\"] is False and d[\"gpu_count\"]==0 and d[\"class\"]==\"gpu_unsupported\"'"
check "AMD 不支持的卡（RX 580）：reason 点出卡名" "js \"\$(HOME=$TMP/h10 ENGINE_NVIDIA_SMI_OUT='' ENGINE_AMD_OUT='Ellesmere [Radeon RX 580], 8192' ENGINE_MEM_GB=64 ENGINE_DF_KB=\$((500*GB)) bash $S --plan)\" 'assert d[\"ok\"] is False and \"RX 580\" in d[\"reason\"] and d[\"class\"]==\"gpu_unsupported\"'"
rc=0; HOME="$TMP/h10" ENGINE_UNAME_S=Darwin ENGINE_UNAME_M=x86_64 ENGINE_MACOS_VER=14.5 ENGINE_MEM_GB=64 ENGINE_DF_KB=$((500*GB)) bash "$S" --dry-run >"$TMP/o10" 2>&1 || rc=$?
check "不支持时 dry-run 退出非 0，先 FAILURE 行再 STEP:fail:plan" "[[ $rc -ne 0 ]] && grep -q '^FAILURE:{\"step\":\"plan\",\"class\":\"gpu_unsupported\"' \"$TMP/o10\" && grep -q '^STEP:fail:plan:' \"$TMP/o10\""

# 11. AMD / DGX Spark
echo "用例 11：AMD 与 DGX Spark"
check "AMD RX 7900 XTX 24 GB + 64 GB 内存：选 IQ3_S，backend=hip，text 提 HIP" "js \"\$(HOME=$TMP/h11 ENGINE_NVIDIA_SMI_OUT='' ENGINE_AMD_OUT='Navi 31 [Radeon RX 7900 XT/7900 XTX], 24560' ENGINE_MEM_GB=64 ENGINE_DF_KB=\$((500*GB)) bash $S --plan)\" 'assert d[\"ok\"] and d[\"model\"]==\"qwen-iq3s\" and d[\"backend\"]==\"hip\" and d[\"gpu_vendor\"]==\"amd\" and d[\"vram_gb\"]==24 and \"HIP\" in d[\"text\"]'"
# 假 sysfs：card0 是 AMD（含 product_name、mem_info_vram_total），card0-DP-1 是接口目录，card1 是 Intel 核显
drm="$TMP/drm"; mkdir -p "$drm/card0/device" "$drm/card0-DP-1/device" "$drm/card1/device"
echo 0x1002 >"$drm/card0/device/vendor"; echo "Radeon AI PRO R9700" >"$drm/card0/device/product_name"; echo $((32*1024*1024*1024)) >"$drm/card0/device/mem_info_vram_total"
echo 0x1002 >"$drm/card0-DP-1/device/vendor"; echo 0x8086 >"$drm/card1/device/vendor"; echo "Intel UHD Graphics" >"$drm/card1/device/product_name"
check "扫 /sys/class/drm：认出 R9700 32 GB，跳过接口目录和核显" "js \"\$(HOME=$TMP/h11 ENGINE_NVIDIA_SMI_OUT='' ENGINE_DRM_DIR=$drm ENGINE_MEM_GB=64 ENGINE_DF_KB=\$((500*GB)) bash $S --plan)\" 'assert d[\"ok\"] and d[\"gpu_count\"]==1 and d[\"vram_gb\"]==32 and \"R9700\" in d[\"gpu\"] and d[\"backend\"]==\"hip\"'"
check "DGX Spark（aarch64、GB10、显存列 [N/A]、128 GB 统一内存）：选 IQ3_S，不提示显存不够" "js \"\$(HOME=$TMP/h11 ENGINE_UNAME_M=aarch64 ENGINE_NVIDIA_SMI_OUT='NVIDIA GB10, [N/A]' ENGINE_MEM_GB=120 ENGINE_DF_KB=\$((500*GB)) bash $S --plan)\" 'assert d[\"ok\"] and d[\"model\"]==\"qwen-iq3s\" and d[\"platform\"]==\"linux-arm64\" and d[\"unified_memory\"] is True and \"显存不到\" not in d[\"text\"] and d[\"backend\"]==\"cuda\"'"

# 12. Mac 假安装全流程（launchd）
echo "用例 12：Mac 假安装全流程"
h="$TMP/h12"; bin="$TMP/bin12"; mkdir -p "$h" "$bin"
cat >"$bin/strata" <<'F'
#!/bin/bash
echo "$@" >>"$FAKE_LOG"
if [ "$1" = launch ]; then
  d="$HOME/.local/share/strata"; mkdir -p "$d/Strata-data/models"
  head -c 3000000 /dev/zero >"$d/Strata-data/models/part1"; sleep 2
  echo "serving on 127.0.0.1:18099"
fi
F
cat >"$bin/launchctl" <<'F'
#!/bin/bash
echo "launchctl $*" >>"$FAKE_LOG"
F
cat >"$bin/id" <<'F'
#!/bin/bash
echo 501
F
cp "$TMP/bin6/curl" "$bin/curl"; chmod +x "$bin"/*
rc=0
HOME="$h" PATH="$bin:$PATH" FAKE_LOG="$TMP/fake12.log" ENGINE_FAKE_INSTALL=1 ENGINE_PROGRESS_S=1 ENGINE_UNAME_S=Darwin ENGINE_UNAME_M=arm64 ENGINE_MACOS_VER=15.4 ENGINE_CHIP="Apple M4 Max" \
  ENGINE_MEM_GB=64 ENGINE_DF_KB=$((500*GB)) bash "$S" --yes >"$TMP/o12" 2>&1 || rc=$?
check "退出 0、六步都 done" "[[ $rc -eq 0 ]] && [[ \$(grep -c '^STEP:done:' \"$TMP/o12\") -eq 6 ]]"
check "走 strata launch（不是 install），带 port / access local / 保存预设 / 不带 --no-start" "grep -q '^launch --family qwen --model Q2_0 --context 65536 --parallel 4 --port 18099 --access local --no-api-key --tune skip --save-preset familiar-engine --no-tui --yes' \"$TMP/fake12.log\" && ! grep -q '^install ' \"$TMP/fake12.log\""
plist="$h/Library/LaunchAgents/uk.yoliyoli.pam-engine.plist"
check "写了 launchd plist：label 是 uk.yoliyoli.pam-engine（不是 pam-solo）、strata launch --preset familiar-engine、RunAtLoad、AbandonProcessGroup" "[[ -f \"$plist\" ]] && grep -q '<string>uk.yoliyoli.pam-engine</string>' \"$plist\" && grep -q '<string>--preset</string>' \"$plist\" && grep -q '<key>RunAtLoad</key><true/>' \"$plist\" && grep -q 'AbandonProcessGroup' \"$plist\" && ! grep -q 'pam-solo' \"$plist\""
if command -v plutil >/dev/null 2>&1; then check "plist 通过 plutil -lint" "plutil -lint \"$plist\" >/dev/null"; fi
check "launchctl bootout 再 bootstrap gui/501" "grep -q 'launchctl bootout gui/501/uk.yoliyoli.pam-engine' \"$TMP/fake12.log\" && grep -q 'launchctl bootstrap gui/501 .*uk.yoliyoli.pam-engine.plist' \"$TMP/fake12.log\""
mk="$h/.local/share/strata/familiar-install.json"
check "写了卸载标记：by=familiar、fresh_terminal=true、service.kind=launchd、label、plist、端口" "python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d[\"by\"]==\"familiar\" and d[\"fresh_terminal\"] is True and d[\"service\"][\"kind\"]==\"launchd\" and d[\"service\"][\"name\"]==\"uk.yoliyoli.pam-engine\" and d[\"service\"][\"file\"].endswith(\"uk.yoliyoli.pam-engine.plist\") and d[\"port\"]==18099 and d[\"preset\"]==\"familiar-engine\" and d[\"platform\"]==\"macos-arm64\"' \"$mk\""
check "下载期间有 PROGRESS 行" "grep -q '^PROGRESS:.*\"stage\":\"model\"' \"$TMP/o12\""

# 13. Linux 假安装：补引擎、marker 归属
echo "用例 13：Linux 补引擎与标记归属"
h="$TMP/h13"; bin="$TMP/bin13"; mkdir -p "$h" "$bin"; cp "$TMP/bin6/systemctl" "$TMP/bin6/loginctl" "$TMP/bin6/curl" "$bin/"
cat >"$bin/strata" <<'F'
#!/bin/bash
echo "$@" >>"$FAKE_LOG"
case "$1" in
  install) d="$HOME/.local/share/strata"; mkdir -p "$d/install"; echo '{}' >"$d/install/strata-fake.json" ;;
  update) if [ "$2" = --check ]; then echo '{"schema_version": 1, "ok": true, "engine": {"installed": null, "status": "install", "problem": null}, "control": {"status": "not-in-feed"}}'; fi ;;
esac
F
chmod +x "$bin"/*
rc=0
HOME="$h" PATH="$bin:$PATH" FAKE_LOG="$TMP/fake13.log" ENGINE_FAKE_INSTALL=1 ENGINE_PROGRESS_S=1 ENGINE_NVIDIA_SMI_OUT='NVIDIA A10, 23028' ENGINE_MEM_GB=64 ENGINE_DF_KB=$((500*GB)) bash "$S" --yes >"$TMP/o13" 2>&1 || rc=$?
check "退出 0" "[[ $rc -eq 0 ]]"
check "update --check 说引擎没装 → 补一次 strata update --yes --no-control" "grep -q '^update --check --json --no-control' \"$TMP/fake13.log\" && grep -q '^update --yes --no-control' \"$TMP/fake13.log\""
mk="$h/.local/share/strata/familiar-install.json"
check "标记：service.kind=systemd、unit 名 strata.service" "python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d[\"service\"][\"kind\"]==\"systemd\" and d[\"service\"][\"name\"]==\"strata.service\" and d[\"fresh_terminal\"] is True' \"$mk\""
# 已有 Strata 数据目录（用户自己装的）→ fresh_terminal=false
h="$TMP/h13b"; mkdir -p "$h/.local/share/strata/Strata-data/models/mine"
HOME="$h" PATH="$bin:$PATH" FAKE_LOG="$TMP/fake13b.log" ENGINE_FAKE_INSTALL=1 ENGINE_PROGRESS_S=1 ENGINE_NVIDIA_SMI_OUT='NVIDIA A10, 23028' ENGINE_MEM_GB=64 ENGINE_DF_KB=$((500*GB)) bash "$S" --yes >"$TMP/o13b" 2>&1 || true
check "用户原来就有 Strata 数据目录：fresh_terminal=false（卸载时不删它的模型）" "python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d[\"fresh_terminal\"] is False' \"$h/.local/share/strata/familiar-install.json\""
# 重跑：沿用第一次的归属判断
HOME="$TMP/h13" PATH="$bin:$PATH" FAKE_LOG="$TMP/fake13c.log" ENGINE_FAKE_INSTALL=1 ENGINE_PROGRESS_S=1 ENGINE_NVIDIA_SMI_OUT='NVIDIA A10, 23028' ENGINE_MEM_GB=64 ENGINE_DF_KB=$((500*GB)) bash "$S" --yes >"$TMP/o13c" 2>&1 || true
check "重跑安装：沿用第一次的 fresh_terminal=true" "python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d[\"fresh_terminal\"] is True' \"$TMP/h13/.local/share/strata/familiar-install.json\""

# 14. 失败分类 + 无 systemd
echo "用例 14：失败分类"
fail_with() {  # 报错文本 → 输出
  local h="$TMP/h14$RANDOM" b="$TMP/bin14"; mkdir -p "$h" "$b"; cp "$TMP/bin6/systemctl" "$TMP/bin6/loginctl" "$TMP/bin6/curl" "$b/"
  printf '#!/bin/bash\necho "%s"\nexit 1\n' "$1" >"$b/strata"; chmod +x "$b"/*
  HOME="$h" PATH="$b:$PATH" FAKE_LOG="$TMP/fake14.log" ENGINE_FAKE_INSTALL=1 ENGINE_PROGRESS_S=1 ENGINE_NVIDIA_SMI_OUT='NVIDIA A10, 23028' ENGINE_MEM_GB=64 ENGINE_DF_KB=$((500*GB)) bash "$S" --yes 2>&1 || true
}
check "磁盘：No space left on device → class=disk" "fail_with 'OSError: [Errno 28] No space left on device' | grep -q '^FAILURE:{\"step\":\"model\",\"class\":\"disk\"'"
check "网络：Could not resolve host → class=network，next 提 github.com" "fail_with 'curl: (6) Could not resolve host: github.com' | grep '^FAILURE:' | grep -q '\"class\":\"network\".*github.com'"
check "权限：Permission denied → class=permission，next 提不要 sudo" "fail_with 'PermissionError: [Errno 13] Permission denied: /opt/x' | grep '^FAILURE:' | grep -q '\"class\":\"permission\".*sudo'"
check "显卡：compute capability 不支持 → class=gpu_unsupported" "fail_with 'error: GPU compute capability 5.2 is not supported' | grep -q '\"class\":\"gpu_unsupported\"'"
check "系统：needs macOS 15 → class=os_version" "fail_with 'error: the Metal engine needs macOS 15 or newer' | grep -q '\"class\":\"os_version\"'"
check "认不出的报错 → class=unknown，next 指到 install.log" "fail_with 'something odd happened' | grep '^FAILURE:' | grep -q '\"class\":\"unknown\".*install.log'"
check "FAILURE 行在 STEP:fail 前一行" "fail_with 'No space left on device' | grep -B1 '^STEP:fail:model:' | head -1 | grep -q '^FAILURE:'"
# 没有 systemd → strata runtime start
h="$TMP/h14r"; bin="$TMP/bin14r"; mkdir -p "$h" "$bin"; cp "$TMP/bin13/curl" "$bin/"
cat >"$bin/strata" <<'F'
#!/bin/bash
echo "$@" >>"$FAKE_LOG"
if [ "$1" = install ]; then d="$HOME/.local/share/strata"; mkdir -p "$d/install"; echo '{}' >"$d/install/strata-fake.json"; fi
if [ "$1" = update ] && [ "$2" = --check ]; then echo '{"engine": {"status": "current"}}'; fi
F
chmod +x "$bin"/*
rc=0
HOME="$h" PATH="$bin:$PATH" FAKE_LOG="$TMP/fake14r.log" ENGINE_FAKE_INSTALL=1 ENGINE_NO_SYSTEMD=1 ENGINE_PROGRESS_S=1 ENGINE_NVIDIA_SMI_OUT='NVIDIA A10, 23028' ENGINE_MEM_GB=64 ENGINE_DF_KB=$((500*GB)) bash "$S" --yes >"$TMP/o14r" 2>&1 || rc=$?
check "没 systemd：退出 0；profile create → profile set（端口 / 回环 / offline）→ runtime start" "[[ $rc -eq 0 ]] && grep -q '^profile create familiar-engine --from-config .*/install/strata-fake.json' \"$TMP/fake14r.log\" && grep -q '^profile set familiar-engine port=18099 host=127.0.0.1 parallel=4 offline=true' \"$TMP/fake14r.log\" && grep -q '^runtime start --profile familiar-engine' \"$TMP/fake14r.log\""
check "引擎已装好（update --check 说 current）→ 不再跑 strata update --yes" "! grep -q '^update --yes' \"$TMP/fake14r.log\""
check "标记：service.kind=runtime" "python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d[\"service\"][\"kind\"]==\"runtime\"' \"$h/.local/share/strata/familiar-install.json\""

echo "用例 15：卸载联动"
un() {  # un <HOME> <platform>：只跑 engine-by-familiar 这一步，系统命令全部「没有」
  HOME="$1" PYTHONPATH="$ROOT/core/src" python3 - "$1" "$2" <<'PY'
import sys
from pam import uninstall, uninstall_exec
home, plat = sys.argv[1], sys.argv[2]
uninstall_exec._run = lambda argv, timeout=30: (0, "", "")
step = next(s for s in uninstall.manifest()["steps"] if s["id"] == "engine-by-familiar")
rs = uninstall_exec.run_steps([step], env={"HOME": home, "USERPROFILE": home, "USER": "tester"}, platform=plat)
assert not [r for r in rs if r["status"] == "failed"], rs
PY
}
un "$TMP/h12" darwin
check "Mac：Familiar 全新装的 → Strata 目录（含权重）、plist 都删了" "[[ ! -e '$TMP/h12/.local/share/strata' && ! -e '$TMP/h12/Library/LaunchAgents/uk.yoliyoli.pam-engine.plist' ]]"
un "$TMP/h13" linux
check "Linux：Familiar 全新装的 → 单元、Strata 目录删了" "[[ ! -e '$TMP/h13/.local/share/strata' && ! -e '$TMP/h13/.config/systemd/user/strata.service' ]]"
mkdir -p "$TMP/h13b/.config/systemd/user"; printf '[Unit]\nDescription=Strata 推理服务：x（Familiar 自动安装）\n' >"$TMP/h13b/.config/systemd/user/strata.service"
python3 - "$TMP/h13b/.local/share/strata/familiar-install.json" "$TMP/h13b" <<'PY'
import json, sys
m, h = sys.argv[1], sys.argv[2]
json.dump({"by": "familiar", "fresh_terminal": False, "strata_bin": h + "/.local/bin/strata", "data_dir": h + "/.local/share/strata", "state_dir": h + "/.local/state/strata", "config_dir": h + "/.config/strata",
           "preset": "familiar-engine", "service": {"kind": "systemd", "name": "strata.service", "file": h + "/.config/systemd/user/strata.service"}}, open(m, "w"))
PY
un "$TMP/h13b" linux
check "用户原来就有 Strata：Familiar 的单元删了，他的模型还在" "[[ ! -e '$TMP/h13b/.config/systemd/user/strata.service' && -d '$TMP/h13b/.local/share/strata/Strata-data/models/mine' ]]"

echo
if [[ $EXIT_CODE -eq 0 ]]; then echo "全部通过"; else echo "有失败"; fi
exit $EXIT_CODE
