#!/bin/bash
# 语音输入本机识别自检：用 say 生成一句中文（和英文）音频，按 Dictation.swift 的设置强制本机识别，结果要包含关键字。
# 跑法：bash macos/scripts/test_dictation.sh；需要 Xcode 命令行工具的 swiftc，需要给运行它的终端开「语音识别」授权。
# 环境不满足（没授权 / 没装系统语音）时打印「⊘ SKIP：原因」并退出 0，和其他脚本一致；已授权才真跑。未授权硬调 requestAuthorization 会 Abort trap。
# 本机想弹框授权：PAM_DICTATION_ASK=1 bash macos/scripts/test_dictation.sh（有界面的终端里）。
# 不开麦克风、不外放声音（say 直接写文件），只调系统本机识别，不算高算力。
set -e
cd "$(dirname "$0")/.."
out="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-dictation.XXXXXX")"; trap 'rm -rf "$out"' EXIT
mkdir -p "$out"
cp scripts/test_dictation.swift "$out/main.swift"
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$out/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$out/empty.modulemap" >"$out/vfs.yaml"
  ARGS+=(-vfsoverlay "$out/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$out/vfs.yaml")
fi
# 命令行程序要有 NSSpeechRecognitionUsageDescription 才能申请权限：嵌一份 Info.plist
cat >"$out/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>dev.yoli.pam.test-dictation</string>
<key>NSSpeechRecognitionUsageDescription</key><string>Familiar 语音输入自检：在这台 Mac 上识别一段测试音频。</string>
</dict></plist>
EOF
swiftc -O "${ARGS[@]}" -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker "$out/Info.plist" -o "$out/run" "$out/main.swift"
# 没装对应系统语音（精简版系统 / CI 镜像）就没法生成测试音频：同样是环境缺失，SKIP 不算红
for v in Tingting Samantha; do
  say -v '?' | grep -q "^$v " || { echo "⊘ SKIP：这台 Mac 没装系统语音 ${v}，没法生成测试音频（系统设置 › 辅助功能 › 朗读内容 里下载）"; exit 0; }
done
say -v Tingting -o "$out/zh.aiff" "帮我查一下明天上海的天气"
say -v Samantha -o "$out/en.aiff" "Remind me to call mom tomorrow morning"
# run 退出 77 = 环境不满足（没授权 / 没下载本机识别语言包）：整体 SKIP、退出 0
for case in "zh.aiff zh-CN 天气" "en.aiff en-US mom"; do
  set -- $case
  rc=0; "$out/run" "$out/$1" "$2" "$3" || rc=$?
  if [ "$rc" = 77 ]; then echo "⊘ SKIP：test_dictation 环境不满足，未真跑（原因见上）"; exit 0; fi
  [ "$rc" = 0 ] || exit "$rc"
done
