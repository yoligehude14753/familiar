#!/usr/bin/env bash
# 用途：在 Linux 机器（默认 heyi-lan；daheng 连不上 GitHub）上装 GitHub Actions 自托管 runner（标签 pam），并装 CI 需要的 JDK 17、Node、uv、Android SDK；runner 作为 systemd 服务常驻。
# 用法：ops/ci/setup_runner_linux.sh [host] [--apply]   默认只打印命令；需在终端面板运行（沙箱内 ssh 被拒），本机需 gh 已登录。
# 依赖：gh（取一次性注册令牌，不落盘）、ssh 别名；远端 curl、tar、sudo 免密可选（没有就跳过 apt，按已有的 java/node）。
set -euo pipefail
HOST="${1:-heyi-lan}"; APPLY=0; [[ "${2:-}" == "--apply" || "${1:-}" == "--apply" ]] && APPLY=1; [[ "${HOST}" == "--apply" ]] && HOST=heyi-lan
REPO="${REPO:-yoligehude14753/personal-ai-muse}"
RUNNER_VER="${RUNNER_VER:-2.338.0}"
NAME="${NAME:-pam-linux-${HOST}}"
SDK_TOOLS="${SDK_TOOLS:-commandlinetools-linux-11076708_latest.zip}"

run() { echo "+ $*"; [[ ${APPLY} -eq 1 ]] && bash -c "$*"; return 0; }

echo "# runner ${NAME} → ${HOST}（${REPO}，标签 self-hosted,Linux,X64,pam）"
# 1) 依赖：uv、JDK 17（系统 java 太旧，sdkmanager 要 17+；放 ~/jdk17）、Android SDK（放 ~/android-sdk，不动系统目录）
run "ssh ${HOST} 'command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh'"
run "ssh ${HOST} 'set -e; [ -x ~/jdk17/bin/java ] || { mkdir -p ~/jdk17 && curl -fsSL \"https://api.adoptium.net/v3/binary/latest/17/ga/linux/x64/jdk/hotspot/normal/eclipse\" | tar xz -C ~/jdk17 --strip-components=1; }; ~/jdk17/bin/java -version 2>&1 | head -1'"
run "ssh ${HOST} 'set -e; export JAVA_HOME=\$HOME/jdk17; mkdir -p ~/android-sdk/cmdline-tools; cd ~/android-sdk; [ -x cmdline-tools/latest/bin/sdkmanager ] || { curl -fsSLo t.zip https://dl.google.com/android/repository/${SDK_TOOLS} && unzip -q -o t.zip -d cmdline-tools && rm -rf cmdline-tools/latest && mv cmdline-tools/cmdline-tools cmdline-tools/latest && rm t.zip; }; yes | cmdline-tools/latest/bin/sdkmanager --sdk_root=\$HOME/android-sdk \"platforms;android-36\" \"build-tools;36.0.0\" \"platform-tools\" >/dev/null'"
# 2) runner 本体
run "ssh ${HOST} 'set -e; mkdir -p ~/actions-runner && cd ~/actions-runner; [ -x ./config.sh ] || { curl -fsSLo r.tgz https://github.com/actions/runner/releases/download/v${RUNNER_VER}/actions-runner-linux-x64-${RUNNER_VER}.tar.gz && tar xzf r.tgz && rm r.tgz; }'"
# 3) 注册（令牌现取，只经 ssh 管道传给远端，不写盘、不打印）
if [[ ${APPLY} -eq 1 ]]; then
  for i in 1 2 3 4 5; do TOKEN="$(gh api -X POST "repos/${REPO}/actions/runners/registration-token" --jq .token 2>/dev/null)" && [[ -n "${TOKEN}" ]] && break; sleep 3; done
  [[ -n "${TOKEN:-}" ]] || { echo "取注册令牌失败（gh api 连不上）" >&2; exit 5; }
  ssh "${HOST}" "cd ~/actions-runner && [ -f .runner ] || ./config.sh --unattended --url https://github.com/${REPO} --token \"\$(cat)\" --name ${NAME} --labels pam --work _work --replace" <<<"${TOKEN}"
  unset TOKEN
else
  echo "+ gh api -X POST repos/${REPO}/actions/runners/registration-token | ssh ${HOST} './config.sh --unattended --url … --labels pam'"
fi
# 4) 环境与常驻服务（systemd --user，开 linger）
run "ssh ${HOST} 'cd ~/actions-runner && grep -q ANDROID_HOME .env 2>/dev/null || echo ANDROID_HOME=\$HOME/android-sdk >> .env; grep -q JAVA_HOME .env || echo JAVA_HOME=\$HOME/jdk17 >> .env; grep -q ANDROID_SDK_ROOT .env || echo ANDROID_SDK_ROOT=\$HOME/android-sdk >> .env; grep -q \"^PATH=\" .env || echo PATH=\$HOME/.local/bin:\$PATH >> .env'"
run "ssh ${HOST} 'mkdir -p ~/.config/systemd/user && cat > ~/.config/systemd/user/pam-actions-runner.service <<EOF
[Unit]
Description=GitHub Actions runner (personal-ai-muse)
After=network-online.target
[Service]
WorkingDirectory=%h/actions-runner
ExecStart=%h/actions-runner/run.sh
Restart=always
RestartSec=10
Nice=10
Environment=CUDA_VISIBLE_DEVICES=
[Install]
WantedBy=default.target
EOF
loginctl enable-linger \$USER 2>/dev/null || true; systemctl --user daemon-reload && systemctl --user enable --now pam-actions-runner.service && systemctl --user is-active pam-actions-runner.service'"
echo "# 卸载：ssh ${HOST} 'systemctl --user disable --now pam-actions-runner.service; cd ~/actions-runner && ./config.sh remove --token <gh api …/remove-token>'"
