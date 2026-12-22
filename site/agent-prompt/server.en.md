Please install Familiar on my server, set up its models, and connect my phone and computer to it. The steps are below.
---
Please install Familiar on my server, set up its models, and connect my phone and computer to it. The steps are below.

Use this install command (it carries a one-time join code valid for 30 minutes; my Familiar page connects by itself once it is installed):
{x}
---
The latest steps are at {url} . If you can open it, follow that; if you cannot (no web access, or it does not load), follow the condensed version below, which is complete on its own.

# Installing the Familiar server (condensed)

Rules: only install and set up Familiar, nothing else; do not touch the firewall, SSH config, GPU drivers, global Python / Node or other programs; do not uninstall or delete anything; never ask me for, or type in, the server password, sudo password or an API key; stop and explain wherever I have to do something myself; before each step say what you are about to do, and when a command fails show me the exact error; ask me before installing any other software (model engines, system packages).

Below, SSH stands for the command that logs in to the server (for example ssh root@203.0.113.10; the address only, never a password). Installing on this Linux computer itself: drop the SSH part and run the command directly. This is a Mac / Windows PC and no Linux server: see "Mac / Windows" at the end.
familiar.yoliyoli.uk is a download address only, not anyone's Familiar: never paste it into the first screen’s join-link box. To join someone else's Familiar, use the join link or Familiar address they gave you.

1. Passwordless login: SSH -o BatchMode=yes -o ConnectTimeout=10 'echo ok; uname -sm' must print ok and Linux.
   - Permission denied: do not ask for a password. Ask me to run ssh-copy-id user@host in my own terminal, then retry.
   - Host key verification failed: ask me to ssh once in my own terminal, check the fingerprint and type yes.
2. Pre-check: SSH 'free -m | head -2; df -h ~ | tail -1; command -v curl python3 systemctl; sudo -n true 2>/dev/null && echo sudo-ok || echo no-sudo'
   Needs more than 1 GB of memory, more than 5 GB free on the home disk, and curl and python3; otherwise stop and tell me. No systemctl: append -- --no-systemd to the install command in step 3 (Familiar will not restart by itself after a reboot). no-sudo still installs.
3. Install (1–5 minutes; run it in the background with the output in a log):
   SSH 'bash -s' <<'EOF'
   nohup bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)" > ~/familiar-install.log 2>&1 < /dev/null &
   EOF
   If I gave you an install command starting with PAM_CLAIM=, use that one: put nohup before its bash -c and append > ~/familiar-install.log 2>&1 < /dev/null & , changing nothing else.
   Check progress every 20–30 seconds: SSH 'grep -E "^(STEP:|==>|错误|警告)" ~/familiar-install.log | tail -8; tail -3 ~/familiar-install.log'
   Success: "Core 已就绪" (Core is ready), followed by a QR code and a familiar://join#… join link (no link when installed with a join code). A join link is valid for 24 hours by default and works once; show it to me only.
   Failure: the log has STEP:fail:<step>:<reason>; give me the reason. Network, download or timeout reasons: run the same command again a little later.
4. Self-check: SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup status'
   The first line is "Core 在运行" (Core is running). Second line "有能用的来源" (a usable source): skip to step 6; "还没有能用的来源" (none yet): do step 5.
5. Connect a model:
   - SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup autosetup' ; "已接上" (connected) means done.
   - Not connected: SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup discover --lan' lists engines; show me the list and ask which one (anything on the LAN must be confirmed as mine), then SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup adopt http://<address>:<port>'
   - None at all: tell me I can add an API key myself under Settings › Model in the Familiar app, or paste a compute link a friend shared; ask me before installing Ollama or another engine on the server.
6. Cloud-browser dependencies (optional): SSH 'cat ~/.pam-own/browser-install.status' . done is fine; installing means wait a few minutes; for failed:没有 sudo 权限 (no sudo) ask me to run cd ~/pam-own/core && sudo env "PATH=$PATH" bash scripts/install_browser_linux.sh on the server myself.
7. Connect my phone and computer: each device needs its own join link, and a link works once. The first device uses the link from the step 3 log; for each further device run SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own pair' and show me the output as is.
   - Android: open https://familiar.yoliyoli.uk/download?lang=en in the phone's browser and install Familiar → "Connect my server" → "Already installed on the server? Scan the QR code in its terminal" → scan or paste the link.
   - Mac / Windows: install Familiar from the same download page → tap "Connect my existing Agent Computer" on the first screen → paste the link → "Use this link".
   - iPhone: there is no Familiar yet.

Mac / Windows (no Linux server): install the Familiar desktop app from https://familiar.yoliyoli.uk/download?lang=en , then ask me to open it and press "Make this computer my Agent Computer"; Ollama or LM Studio running on this computer are connected automatically. Phone: in Familiar on the computer open Settings › Devices › Add a phone and scan the QR code with Familiar on the phone.

Finally give me a summary: where it is installed, the Familiar version, which model is connected, whether the cloud browser is installed, which devices are connected; and which results you saw yourself versus which I still need to confirm.
