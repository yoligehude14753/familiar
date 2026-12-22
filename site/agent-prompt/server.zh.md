请帮我在我的服务器上把 Familiar 装好并配置好模型，再把我的手机和电脑连上去。步骤在下面。
---
请帮我在我的服务器上把 Familiar 装好并配置好模型，再把我的手机和电脑连上去。步骤在下面。

用这条安装命令（带一次性加入码，30 分钟内有效，装好后我这边的 Familiar 页面会自己连上）：
{x}
---
最新版步骤在 {url} ，打得开就以它为准；打不开（不能联网或连不上）就照下面这份精简版做，它能独立走完。

# Familiar 服务器安装（精简版）

规则：只安装和设置 Familiar，不顺手做别的；不改防火墙、SSH 配置、显卡驱动、全局 Python / Node 和别的程序；不卸载、不删除任何东西；不向我要、也不替我输服务器密码、sudo 密码、API Key；要我亲手做的地方停下来说清楚；每一步先说要做什么，命令失败把错误原文给我看；装别的软件（模型引擎、系统软件包）先问我。

下文 SSH 指登录服务器的那条（例如 ssh root@203.0.113.10，只要地址不要密码）。就在这台 Linux 电脑上装：去掉 SSH 那一层直接运行。这台是 Mac / Windows、不装 Linux 服务器：看最后「Mac / Windows」。
familiar.yoliyoli.uk 只是下载地址，不是谁的 Familiar：不要把它填进首屏的「粘贴加入链接」框里。要加入别人的 Familiar，用对方给的加入链接或 Familiar 地址。

1. 免密登录：SSH -o BatchMode=yes -o ConnectTimeout=10 'echo ok; uname -sm' ，要看到 ok 和 Linux。
   - Permission denied：不要问密码。请我在自己的终端运行 ssh-copy-id user@host，好了再试。
   - Host key verification failed：请我在自己的终端 ssh 一次、核对后输入 yes。
2. 预检：SSH 'free -m | head -2; df -h ~ | tail -1; command -v curl python3 systemctl; sudo -n true 2>/dev/null && echo sudo-ok || echo no-sudo'
   内存要 1 GB 以上、家目录的盘剩 5 GB 以上、要有 curl 和 python3，不满足就停下告诉我。没有 systemctl：第 3 步的安装命令末尾加 -- --no-systemd（服务器重启后 Familiar 不会自己起来）。no-sudo 也能装。
3. 安装（1–5 分钟，放后台跑、输出写进日志）：
   SSH 'bash -s' <<'EOF'
   nohup bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)" > ~/familiar-install.log 2>&1 < /dev/null &
   EOF
   我给了以 PAM_CLAIM= 开头的安装命令时用那一条：在它的 bash -c 前面加 nohup，末尾加 > ~/familiar-install.log 2>&1 < /dev/null &，其余一个字不改。
   每 20–30 秒看一次进度：SSH 'grep -E "^(STEP:|==>|错误|警告)" ~/familiar-install.log | tail -8; tail -3 ~/familiar-install.log'
   成功：出现「Core 已就绪」，下面有一个二维码和一行 familiar://join#… 加入链接（带加入码装的没有链接）。加入链接默认 24 小时内有效、只能用一次，只给我看。
   失败：日志里有 STEP:fail:<步骤>:<原因>，把原因给我。网络、下载、超时类：过一会儿同一条命令再运行一次。
4. 自检：SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup status'
   第一行「Core 在运行」。第二行「有能用的来源」就跳到第 6 步；「还没有能用的来源」做第 5 步。
5. 接模型：
   - SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup autosetup' ，出现「已接上」就好了。
   - 没接上：SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup discover --lan' 列出引擎，把列表给我、问我接哪个（局域网里的一定要我确认是我的），再 SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup adopt http://<地址>:<端口>'
   - 一个都没有：告诉我可以在 Familiar App 的 设置 › 模型 里自己填 API Key，或粘贴朋友分享的算力链接；要在服务器上装 Ollama 等引擎先问我。
6. 云电脑依赖（可选）：SSH 'cat ~/.pam-own/browser-install.status' 。done 就好；installing 等几分钟；failed:没有 sudo 权限 时请我在服务器上自己运行 cd ~/pam-own/core && sudo env "PATH=$PATH" bash scripts/install_browser_linux.sh 。
7. 连手机和电脑：每台设备用一条加入链接，一条只能用一次。第一台用第 3 步日志里的那条，之后每台运行 SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own pair' 生成新的，把输出原样给我。
   - Android：用手机浏览器打开 https://familiar.yoliyoli.uk/download 装 Familiar →「接上我的服务器」→「已经在服务器上装好了？扫终端里的二维码」→ 扫码或粘贴链接。
   - Mac / Windows：从同一个下载页装 Familiar → 首屏点「连接我已有的 Agent Computer」→ 粘贴链接 →「用这条链接」。
   - iPhone：还没有 Familiar。

Mac / Windows（不装 Linux 服务器）：从 https://familiar.yoliyoli.uk/download 装 Familiar 桌面版，请我打开后点「将这台电脑设为我的 Agent Computer」；这台电脑上在跑的 Ollama、LM Studio 会自动接上。手机：在电脑的 Familiar 里打开 设置 › 设备 › 添加手机，用手机上的 Familiar 扫码。

最后给我一份小结：装在哪、Familiar 版本、接上了哪个模型、云电脑装没装、哪些设备连上了；哪些是你亲眼看到的结果，哪些还要我确认。
