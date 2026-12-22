<!-- Consistency with site/agent-prompt/*.md is enforced by python3 site/agent-prompt/gen.py --check-docs: every command and address in the condensed steps appears in this file verbatim; change both sides together. -->

# Set up the Familiar server with the AI assistant on your computer (you have your own server or GPU)

[简体中文](https://familiar.yoliyoli.uk/download/ai-server.md) | English

This document is written for **an AI assistant on your computer that can run commands** (Claude Code, Codex, Cursor and the like). Following the steps below, the assistant installs Familiar on the user's own Linux server (or on this computer), connects the model engines running on that machine or the local network, runs a self-check, and then connects the user's phone and computer. A person can follow it too; every command can be copied as is.

If you are the user: send this sentence to the AI assistant on your computer. (The Familiar download page and the "Connect my server" page in the app have a "Copy for an AI assistant" button; the text it copies already includes what is needed.)

```
Follow https://familiar.yoliyoli.uk/download/ai-server.en.md to install Familiar on my server, set up its models, and connect my phone and computer to it.
```

No server, just a compute link a friend shared or a join link someone gave you: use [the other document](https://familiar.yoliyoli.uk/download/ai-join.en.md).

If you are the AI assistant: read "Rules" first, then start from step 1.

## Rules

1. **Only install and set up Familiar.** Do only what this document says; nothing else on the side.
2. **Leave unrelated settings alone.** Do not change the firewall, SSH configuration, system services (other than Familiar's own), GPU drivers, global Python / Node environments, or other programs' configuration.
3. **Do not uninstall or delete anything**, including an existing Familiar installation and its data directory. If something needs deleting, explain why and let the user decide and do it.
4. **Never enter API keys, passwords or compute links for the user.** Do not ask for the server password, the sudo password or a model API key, and do not type them in. Where a password is needed, stop and ask the user to type it in their own terminal or in the Familiar app. Join codes and join links already in the user's message are used only where this document says, never pasted anywhere else.
5. **Stop where the user has to act.** Say what to open, what they will see and which button to press, and wait until they say it is done.
6. **Before each step, briefly tell the user in their language what you are about to do and why.** When a command fails, show the user the exact error, then the likely cause.
7. **Ask before installing anything else.** Model engines (Ollama etc.), system packages and the cloud-browser dependencies are not "Familiar itself": say what will be installed, how big it is and whether sudo is needed, and install only with the user's explicit OK.
8. Commands are written for a Linux / macOS shell. On Windows run them in WSL or Git Bash, or rewrite them with the same meaning in PowerShell.
9. **The download site is not anyone's Familiar.** `familiar.yoliyoli.uk` is a download address only, not anyone's Familiar: never enter it in “I already have a Familiar address”. To join someone else's Familiar, use the join link (`familiar://join#…`) or Familiar address they gave you.

## Step 0: Where to install

Ask the user (skip what their message already says):

- **A. A Linux server** (a cloud VM, a GPU box at home…): ask how to log in, like `ssh user@host` or `ssh user@host -p 2222`. Only the address, never the password.
- **B. This computer, and it runs Linux**: run the commands below locally, dropping the `ssh …` part.
- **C. This computer, and it is a Mac or Windows PC** (for example a Mac running Ollama / LM Studio): no server install; go to "Case C" at the end.

Below, the login command is written as `SSH` (for example `ssh root@203.0.113.10`). In case B, replace `SSH 'command'` with just `command`.

## Step 1: Password-less login to the server (case A)

```
SSH -o BatchMode=yes -o ConnectTimeout=10 'echo ok; uname -sm'
```

Success: prints `ok` and `Linux x86_64` (or `Linux aarch64`).

- `Permission denied`: this computer has no key that can log in. **Do not ask for the password.** Give the user two options:
  1. In their own terminal, run `ssh-copy-id user@host` (with their `user@host`) and type the server password once; when done, retry this step.
  2. Let the app do it instead: in Familiar choose "Connect my server", enter the server address and password, and the app installs it. Then you are done here.
- `Host key verification failed`: this computer has never connected to the server. Ask the user to run `ssh user@host` once in their own terminal, check the fingerprint, type `yes` and exit; then retry. Do not turn off host key checking.
- Timeout, `Connection refused`, `Could not resolve hostname`: wrong address or port, or no network path. Show the user the exact message and ask them to check.
- Output is not `Linux`: the Familiar server only installs on Linux. For Mac / Windows see "Case C".

## Step 2: Pre-check

```
SSH 'cat /etc/os-release | head -2; free -m | head -2; df -h ~ | tail -1; command -v curl python3 systemctl; sudo -n true 2>/dev/null && echo sudo-ok || echo no-sudo; ls ~/.pam-own/config.toml 2>/dev/null && echo installed-before'
```

Read the result:

- At least 1 GB of memory and 5 GB free on the disk holding the home directory. Otherwise stop and tell the user.
- Both `curl` and `python3` must exist. If one is missing, tell the user to install it with the system package manager (e.g. `sudo apt install -y curl python3`); per rule 7 you may do it only with their OK and `sudo-ok`, otherwise ask them to do it.
- No `systemctl` (a container, WSL without systemd): add `-- --no-systemd` to the command in step 3. Familiar then does not start by itself after a reboot; tell the user.
- `no-sudo`: installation still works, only the system packages for the cloud browser cannot be installed; handled in step 6.
- `installed-before`: Familiar was installed here before. Installing again upgrades / repairs it; data and signed-in devices are kept. Go on.

## Step 3: Install

First check whether the user's message contains an install command starting with `PAM_CLAIM=` (generated by the "Connect my server" page in Familiar; it carries a one-time join code valid for 30 minutes):

- **Yes**: use that one. Once installed, the user's page connects to this server by itself.
- **No**: use the plain command below; it prints a join link at the end, used in step 7.

Installing takes 1–5 minutes. So that your command timeout or a dropped connection does not interrupt it, run it in the background and write the output to a log (`bash -s` with a here-doc sends the command to the server verbatim, avoiding nested quotes):

```
SSH 'bash -s' <<'EOF'
nohup bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)" > ~/familiar-install.log 2>&1 < /dev/null &
EOF
```

With the join-code command, put `nohup` before its `bash -c` and append `> ~/familiar-install.log 2>&1 < /dev/null &`, changing nothing else, for example:

```
SSH 'bash -s' <<'EOF'
PAM_CLAIM='the value from the page' nohup bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)" -- --join J-xxxxxxxx > ~/familiar-install.log 2>&1 < /dev/null &
EOF
```

Without `systemctl`: the plain command becomes `bash -c "$(curl …)" -- --no-systemd`; with a join code, add `--no-systemd` after `--join J-xxxxxxxx`.

Then check progress every 20–30 seconds until you see "Core 已就绪" (Familiar is ready) or `STEP:fail`:

```
SSH 'grep -E "^(STEP:|==>|错误|警告)" ~/familiar-install.log | tail -8; tail -3 ~/familiar-install.log'
```

There are six steps: `preflight` → `download` (Familiar package) → `install` (dependencies, the slowest) → `detect` (model engines) → `register` (the Familiar channel) → `start`. Each finished step logs `STEP:done:<step>`; channel progress to the user. The installer prints Chinese text; translate it for the user.

Success: the log ends with `Core 已就绪。` followed by a QR code and a `familiar://join#…` link (with a join code it ends with `Core 已就绪，等待 App 连接` and no link).

Failure: the log has `STEP:fail:<step>:<reason>`. Give the user the reason verbatim (and a translation). Common ones:

| The reason mentions | What to do |
|---|---|
| download / network / timeout / TLS | The server's internet access is unstable. Servers in mainland China switch to mirrors automatically. Run the same install command again after a while; finished downloads are kept. |
| not enough memory / disk (内存不足 / 磁盘不足) | Tell the user and stop. |
| missing curl / python3 (缺少) | Back to step 2. |
| no systemctl | Run again with `-- --no-systemd`. |
| could not get a join code from the channel, too frequent | Wait a minute or two and run again. |
| channel registration failed (code expired or used) | The join-code command expired: ask the user to generate a new one on the Familiar page, or use the plain command. |
| dependency install failed (安装依赖失败) | Look at `SSH 'tail -40 ~/.pam-own/logs/install.log'` and give the user the last error. |
| Familiar did not start | Look at `SSH 'journalctl --user -u pam-core-own.service -n 40 --no-pager'` (with `--no-systemd`: `~/.pam-own/logs/serve.out`). |

**A join link is a one-time sign-in**: valid for 24 hours by default, single use. Show it only to the user, never paste it anywhere else. After step 7, suggest deleting the log: `SSH 'rm -f ~/familiar-install.log'`.

## Step 4: Self-check

The Familiar command line is `~/pam-own/core/.venv/bin/pam`, always with `--data-dir ~/.pam-own` (the data directory). Check this Familiar:

```
SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup status'
```

Success: the first line is `Core 在运行：版本 …` (Familiar is running: version …). The second line is about models:

- `模型：有能用的来源` (a usable source): models are connected (after starting, Familiar looks for engines running on this machine and registers one only after three real requests pass). The sources are listed below; the one marked `[正在用]` (in use) is answering now. Skip to step 6.
- `模型：还没有能用的来源` (no usable source yet): do step 5.

`连不上本机的 Core` (cannot reach the local Familiar): Familiar is not running. Show the user `SSH 'systemctl --user status pam-core-own.service --no-pager | head -15'`; right after installing, wait 10 seconds and try again.

`invalid choice: 'setup'`: the Familiar on the server is too old for this command. Run step 3's install command again to upgrade; if that is not possible, skip step 5 and tell the user to check Settings › Model in the app.

## Step 5: Connect a model engine (when no model is usable)

Let Familiar find and connect one by itself:

```
SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup autosetup'
```

- `已接上：…` (connected): done; go back to step 4 and check again.
- `已经有能用的模型` (already has a usable model): same.
- `没找到能接的模型引擎` (none found) / `找到了引擎，但没接上` (found but failed): read on.

Search again, this time including machines on the same subnet:

```
SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup discover --lan'
```

It lists each engine's address, default model, whether it is running, and whether it is on this machine (local) or the network (lan).

- **Engines listed**: tell the user the list and ask which to connect (for an engine on another machine, the user must confirm it is theirs). Then:

  ```
  SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own setup adopt http://<address>:<port>'
  ```

  Add `--model <name>` to pick a model. Success: `已登记：…` (registered). Failure: `没登记上：<reason>` with each check listed; give the user the reason (common: the model cannot call tools — try another model with `adopt`; the engine is not running).
- **An engine shows "not running" (没在运行)**: ask the user whether to start it. How to start it is the user's call (they may have their own way); start it only when asked, wait for it to load, then `setup autosetup`.
- **Nothing at all**: tell the user the options:
  1. Add a cloud API key themselves in the Familiar app under Settings › Model (do not touch the key);
  2. With a compute link a friend shared, paste it under Settings › Model › Add model source › Shared compute;
  3. Install a model engine on this server. Ask first (rule 7). Check the GPU: `SSH 'nvidia-smi --query-gpu=name,memory.total --format=csv,noheader'`. With the user's OK you can install Ollama (official script, needs sudo, creates a system service): `SSH 'curl -fsSL https://ollama.com/install.sh | sh'`, then pull a model that supports tool calls and fits the GPU, as the user prefers (`SSH 'ollama pull <model>'`), and finally `setup autosetup`. If sudo needs a password, ask the user to run these two in their own terminal.

Familiar also searches again every 30 seconds, so an engine started later is connected automatically.

## Step 6: Cloud browser dependencies (optional)

Familiar opens a cloud browser on the server to get web tasks done; it needs a few system packages and Chromium. With sudo they were installed in the background during setup. Check:

```
SSH 'cat ~/.pam-own/browser-install.status'
```

- `done`: ready.
- `installing:…`: still installing; check again in a few minutes. Chat works meanwhile.
- `failed:没有 sudo 权限…` (no sudo): tell the user that to use the cloud browser they should log in to the server in their own terminal and run the command below (asks for the sudo password once, downloads about 300 MB). It can be skipped.

  ```
  cd ~/pam-own/core && sudo env "PATH=$PATH" bash scripts/install_browser_linux.sh
  ```

- Any other `failed:…`: give the user the message and `SSH 'tail -30 ~/.pam-own/logs/browser-install.log'`.

## Step 7: Connect the phone and computers

If you installed with the join-code command in step 3, the device whose page generated it connects by itself; do the following for the other devices.

**Each device needs its own join link; a link works once, for 24 hours by default, and generating a new one voids the previous one.** So go one device at a time: the first can use the link from step 3's log (generate a new one if 24 hours have passed); generate a new one for each next device:

```
SSH '~/pam-own/core/.venv/bin/pam --data-dir ~/.pam-own pair'
```

It prints a QR code and a `familiar://join#…` link. Show the user this output as is (the QR code only scans in a monospaced font; otherwise use the link). Add `--link-only` for just the link.

- **Android phone**: if Familiar is not installed, open https://familiar.yoliyoli.uk/download?lang=en in the phone's browser and install it. Open Familiar → "Connect my server" → at the bottom "Already installed on the server? Scan the QR code in its terminal" → scan the QR code, or paste the link.
- **Mac**: if not installed, download from the same page (Apple silicon, macOS 14 or later), unzip and drag Familiar into Applications. Open Familiar → "I already have a Familiar address" → paste the link → "Connect". You can put the link on the clipboard first (`printf '%s' '<link>' | pbcopy`) and ask the user to press "Paste" on that page.
- **Windows**: download the installer from the download page and run it. Open Familiar → "I already have a Familiar address" → paste the link → "Connect".
- **iPhone**: no Familiar yet.

After each device connects, ask the user to check that it reaches the chat screen before generating the next link.

What success looks like: the device opens the Familiar main screen and its settings show this server; "hello" gets a reply (when step 4 showed a usable model).

"Invalid or expired" link: run `pam pair` again for a new one.

## Case C: this Mac / Windows computer itself

No Linux server: use the Familiar that runs on this computer itself (the Familiar desktop app includes it):

1. Download: on a Mac read `curl -fsS 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=macos&channel=en'`, on Windows `…?platform=windows&channel=en`; take `url` from the reply (like `/v1/app/…`), prefix `https://familiar.yoliyoli.uk` and download; verify against `sha256` (Mac `shasum -a 256 <file>`, Windows `Get-FileHash <file>`). Use `channel=zh` for the Chinese interface.
2. Install: on a Mac unzip `Familiar Global.app` into Applications (`ditto -x -k <zip> /Applications/`; the Chinese build is `Familiar.app`); on Windows run the installer (`Start-Process <installer>`); if Windows says it protected the PC, ask the user to click "More info" › "Run anyway".
3. Ask the user to open Familiar and choose "I don't have a server" › "Run on this Mac" (or this computer). The first time it downloads a runtime, which takes a few minutes.
4. Engines running on this computer, such as Ollama or LM Studio, are connected automatically. Ask the user to check Settings › Model in Familiar; if nothing is connected, that page has "Find model engines".
5. To connect a phone to this computer: in Familiar on the computer open Settings › Devices › Add a phone, and scan the QR code with Familiar on the phone.

## Finally: a summary for the user

In the user's language:

- **What was installed**: the server address, the Familiar version (first line of `setup status`), data directory `~/.pam-own`, starting with the system (systemd) or `--no-systemd`.
- **Models**: which engine and model are connected; if none, why, and the user's options.
- **Cloud browser**: installed / still installing / not installed (why, and whether the user wants to install it).
- **Devices**: which are connected; how to connect the rest (`pam pair` again).
- **How far it was verified**: install, self-check, the three model checks, device connection — say for each whether you saw it yourself or the user has to confirm. State plainly what was not verified.
- **Later**: upgrading means running step 3's install command again; for a new device run `pam pair`.

## Troubleshooting

| Symptom | What to do |
|---|---|
| SSH dropped mid-install | A background install is unaffected; keep reading the log. Otherwise run the same command again; it resumes from the step that broke. |
| The phone cannot connect after scanning | The server needs internet access (Familiar connects through the channel; no ports to open). Check `setup status`; restart Familiar: `SSH 'systemctl --user restart pam-core-own.service'`. |
| Join link expired / already used | Generate a new one with `pam pair`. |
| Familiar stops after logging out of SSH | `loginctl enable-linger` failed during install. Ask the user to run `sudo loginctl enable-linger $USER` (needs sudo; the user does it). |
| Want another model, or the model keeps failing | Once Familiar is connected, tell Familiar itself "check this machine's model setup and fix any problems"; it checks by itself. |
| Want no channel, local network only | Append `-- --no-relay --extra-host <server LAN IP>` to the install command and enter `http://<LAN IP>:<port>` in the app. Not part of the default flow; only when the user asks. |
