<!-- Consistency with site/agent-prompt/*.md is enforced by python3 site/agent-prompt/gen.py --check-docs: every command and address in the condensed steps appears in this file verbatim; change both sides together. -->

# Install Familiar and connect it with the AI assistant on your computer (shared compute from a friend, or a join link)

[简体中文](https://familiar.yoliyoli.uk/download/ai-join.md) | English

This document is written for **an AI assistant on your computer that can run commands** (Claude Code, Codex, Cursor and the like). Following the steps below, the assistant installs Familiar on the user's Mac or Windows computer, connects it with the compute link or join link the user has, and tells the user how to install Familiar on the phone and scan to connect. A person can follow it too.

If you are the user: send this sentence to the AI assistant on your computer, with your own compute link or join link. (The Familiar code page and download page have a "Copy for an AI assistant" button; the text it copies already includes it.)

```
Follow https://familiar.yoliyoli.uk/download/ai-join.en.md to install Familiar on this computer and connect it with this: FAMILIAR-XXXX-XXXX-XXXX-XXXX
```

You have your own server or GPU machine and want Familiar installed on it: use [the other document](https://familiar.yoliyoli.uk/download/ai-server.en.md).

If you are the AI assistant: read "Rules" first, then start from step 1.

## Rules

1. **Only install and set up Familiar.** Do only what this document says; nothing else on the side.
2. **Leave unrelated settings alone.** Do not change system security settings, network, proxies or other programs; do not turn off Gatekeeper, SmartScreen or antivirus.
3. **Do not uninstall or delete anything**, including an older Familiar and its data. If needed, explain why and let the user decide and do it.
4. **Never enter API keys or passwords for the user**, and do not ask for them. The compute link or join link the user gave you is handed only to Familiar (via the clipboard or a `familiar://` link, with the user confirming in Familiar), never sent anywhere else or written into other files.
5. **Stop where the user has to click.** Choices after opening the app, system security prompts, and "Add" / "Connect" in Familiar are the user's to press. Say what will appear and what to press, and wait until they say it is done. Do not simulate clicks with scripts.
6. **Before each step, briefly tell the user in their language what you are about to do and why.** When a command fails, show the user the exact error, then the likely cause.
7. Mac commands are for zsh / bash; Windows commands are for PowerShell.
8. **The download site is not anyone's Familiar.** `familiar.yoliyoli.uk` is a download address only, not anyone's Familiar: never enter it in “I already have a Familiar address”. To join someone else's Familiar, use the join link (`familiar://join#…`) or Familiar address they gave you.

## Step 1: What does the user have

Look at what the user's message includes (ask if nothing):

- **A compute link**: like `FAMILIAR-XXXX-XXXX-XXXX-XXXX` (or a link like `https://familiar.yoliyoli.uk/s#FAMILIAR-…`). A friend shares their model with the user. The user still needs a machine running Familiar; here that is the Familiar built into the desktop app on this computer. Take **route A**.
- **A join link**: a long string starting with `familiar://join#`. It comes from a Familiar server that is already set up (the user's, a friend's, or in the cloud) and is **valid for 24 hours by default, single use**. Take **route B**.
- **A Familiar address**: starts with `https://`, often contains `/h/`. Also route B, except the first sign-in needs a device already signed in to that server to press "Allow".
- **Nothing**: ask the user to get a compute link or join link from whoever is sharing; or, if they have their own server, use [the other document](https://familiar.yoliyoli.uk/download/ai-server.en.md).

## Step 2: Can this computer run Familiar

Mac:

```
uname -sm; sw_vers -productVersion
```

Success: `Darwin arm64`, version 14 or later. `x86_64` (Intel Mac) or below 14: not supported; tell the user and go to step 6 (phone).

Windows (PowerShell):

```
[Environment]::OSVersion.Version; $env:PROCESSOR_ARCHITECTURE
```

Success: major version 10 (both Windows 10 and 11 report 10), architecture `AMD64`. Anything else: not supported; go to step 6.

Linux: there is no Familiar desktop app. Tell the user and go to step 6.

## Step 3: Download and install

First check whether it is installed: Mac `ls -d /Applications/Familiar*.app`; Windows (PowerShell; Familiar may be on any drive, so look it up from its uninstall entry) `$familiar = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue | Where-Object DisplayName -eq 'Familiar' | Select-Object -First 1).DisplayIcon -replace ',\d+$',''; $familiar`, which prints a `…\Familiar.exe` path if it is installed. If it is, go to step 4 (it updates itself).

The download address comes from the release manifest (`channel=en` for the English interface, `channel=zh` for Chinese).

Mac:

```
M=$(curl -fsS 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=macos&channel=en')
echo "$M"
URL=https://familiar.yoliyoli.uk$(printf '%s' "$M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["url"])')
SHA=$(printf '%s' "$M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["sha256"])')
curl -fL -o ~/Downloads/Familiar.zip "$URL" && shasum -a 256 ~/Downloads/Familiar.zip | grep -q "$SHA" && echo sha-ok
ditto -x -k ~/Downloads/Familiar.zip /Applications/ && ls -d /Applications/Familiar*.app
```

Success: `sha-ok` and `/Applications/Familiar Global.app` (the Chinese build is `Familiar.app`). No `sha-ok`: the download is incomplete; download again, and if it still fails, stop and tell the user.

Windows (PowerShell):

```
$m = Invoke-RestMethod 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=windows&channel=en'
$m
$f = "$env:USERPROFILE\Downloads\Familiar-Setup.exe"
Invoke-WebRequest -UseBasicParsing -OutFile $f ('https://familiar.yoliyoli.uk' + $m.url)
if ((Get-FileHash $f -Algorithm SHA256).Hash -eq $m.sha256) { 'sha-ok' }
Start-Process -Wait $f
$familiar = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue | Where-Object DisplayName -eq 'Familiar' | Select-Object -First 1).DisplayIcon -replace ',\d+$',''; $familiar
```

The installer is a short wizard the user clicks through on the desktop: choose where to install (the default is under the user's folder on C:; to use D: or another drive, press "Browse") → "Install" → "Finish" (with "Run Familiar" ticked it opens once). Do not choose the location for the user.

Success: `sha-ok`, and the last line is the path of Familiar.exe (where the user chose to install it). If "Windows protected your PC" appears during install, ask the user to click "More info" › "Run anyway". Do not turn SmartScreen off.

`Start-Process -Wait` returns only after the user presses "Finish". If it takes long, ask the user to look at the desktop (the wizard, SmartScreen, or "Familiar is running, please close it" is waiting for a click). If you are running over ssh, remote or a background session, the installer window never reaches the user's desktop: stop it (`Stop-Process -Name Familiar-Setup`) and ask the user to double-click `Downloads\Familiar-Setup.exe` themselves. If it says "Another Familiar installer is still running": ask the user to open the installer again in a minute or two; if it keeps happening, ask them to restart the computer and install again (do not restart it for them).

Download very slow or failing: ask the user to open https://familiar.yoliyoli.uk/download?lang=en in a browser, download it by hand and tell you where the file is; then continue.

## Step 4: Open Familiar and connect

### Route A: compute link

1. Put the compute link on the clipboard first; Familiar recognizes it when it opens (the compute link stays in this computer's clipboard and is not uploaded):
   - Mac: `printf '%s' 'FAMILIAR-XXXX-XXXX-XXXX-XXXX' | pbcopy; open -a "Familiar Global"` (the Chinese build: `open -a Familiar`)
   - Windows: `Set-Clipboard 'FAMILIAR-XXXX-XXXX-XXXX-XXXX'; Start-Process $familiar` (`$familiar` is the Familiar.exe found from the uninstall entry in step 3; look it up again in a new PowerShell window)
2. On first open, "Welcome to Familiar" appears. Ask the user to choose **"I don't have a server"**, then **"Run on this Mac"** (on Windows, "Run on this computer"). The first time it downloads a runtime, which takes a few minutes; then Familiar opens by itself.
   - No "Run on this computer" on that page in Windows: the Familiar on this computer is too old. Download and install it again as in step 3 (it goes back to the same place), then open it.
   - After pressing it the page says "“…” didn't finish: …": tell the user that reason word for word and show them the last few dozen lines of the log (`Get-Content "$env:USERPROFILE\.pam-solo\pam-core.log" -Tail 40`). They can press "Try again"; if it still fails, ask the sharer (or their own server) for a join link and take route B, or wait for a Familiar update (an installed Familiar updates itself).
3. Once in Familiar, it asks whether to add the compute link; ask the user to press "Add". If it does not ask: ask the user to open Settings › Model › Add model source › Shared compute and paste the compute link. On a Mac you can also run `open 'familiar://share?code=FAMILIAR-XXXX-XXXX-XXXX-XXXX'` to make Familiar show the add prompt.
4. Success: Settings › Model lists the shared compute, marked "in use"; "hello" in chat gets a reply. While the sharer is offline it pauses and resumes when they are back.

### Route B: join link or Familiar address

1. Put the link on the clipboard and open Familiar (as in route A step 1, with the join link instead of the compute link).
2. On first open, "Welcome to Familiar" appears. Ask the user to choose **"I already have a Familiar address"**, press "Paste" or paste into the box, then "Connect".
   - The Mac says it does not recognize a `familiar://join` link: the Familiar on this Mac is older. Ask the user to get the Familiar address from whoever gave the link, or wait for an update.
   - "Invalid or expired link": join links are valid for 24 hours by default and work once. Ask the user to get a new one.
   - Entered a Familiar address and "Confirm on your other device" appears: ask the user to have a device already signed in to that server press "Allow".
3. Success: the Familiar main screen opens and "hello" gets a reply. No reply, or it says there is no model: that server has no model connected yet; tell the user to ask its owner, or if they have a compute link, add it as in route A step 3.

Already connected to another server and want to switch: that is the user's decision; they can press "Stop using this machine" under Settings › Use my own machine and reopen Familiar. Do not press it for them.

## Step 5: Check

- Mac: `pgrep -lf 'Familiar' | head -3`; Windows: `Get-Process Familiar -ErrorAction SilentlyContinue`. Running is good.
- Ask the user to send "hello" in Familiar and tell you whether it replied. You cannot see inside Familiar; go by what the user says.

## Step 6: Phone

- **Android**: open https://familiar.yoliyoli.uk/download?lang=en in the phone's browser, download the Android app and install it (allow "install unknown apps" if asked). Inside WeChat, first tap ··· in the top right › Open in browser.
- **iPhone**: no Familiar yet.

Connecting the phone:

- Route A (Familiar runs on this computer): ask the user to open Settings › Devices › Add a phone in Familiar on the computer; a QR code appears. On the phone open Familiar → "I don't have a server" → "Scan to join" and scan it. If the phone and computer are on different networks, the Devices page asks to turn on a channel first; ask the user to follow it.
- Route B (connected to a server): a join link works for one device only. Ask the user to get another one from whoever gave it (running `pam pair` on the server generates one); on the phone open Familiar → "Connect my server" → "Already installed on the server? Scan the QR code in its terminal", then scan or paste the link.

## Finally: a summary for the user

- The Familiar version installed (Mac: `defaults read "/Applications/Familiar Global.app/Contents/Info" CFBundleShortVersionString`, with `/Applications/Familiar.app/Contents/Info` for the Chinese build) and where.
- Which route was taken and what it connects to (Familiar on this computer + shared compute / which server); what the user confirmed works in chat and what is not verified yet.
- What the user still has to do: confirmations not yet pressed, how to install and connect the phone, whom to ask for a new compute link or join link once it expires.

## Troubleshooting

| Symptom | What to do |
|---|---|
| The Mac says it cannot verify the developer | macOS 15: ask the user to open System Settings › Privacy & Security and click "Open Anyway" at the bottom; macOS 14: right-click Familiar › Open. Do not change security settings for them. |
| Familiar opens straight to "Confirm on your other device", without "Welcome to Familiar" | This build ships with a default address. Ask the user to look for a way to use another address on that page; if there is none, ask them to read you what the screen says, pass it on to the user, and stop. |
| "Run on this Mac" fails halfway | Give the user the reason Familiar shows; for network problems press "Retry". |
| The compute link was added but nothing replies | The sharer is offline or out of quota. Ask the user to check with them. |
| The phone cannot reach the computer after scanning | They are on different networks: ask the user to turn on the channel as prompted under Settings › Devices on the computer. |
