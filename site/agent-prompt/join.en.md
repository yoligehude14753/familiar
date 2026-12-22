Please install Familiar on this computer and connect it. The steps are below.
---
Please install Familiar on this computer and connect it with this: {x}
The steps are below.
---
The latest steps are at {url} . If you can open it, follow that; if you cannot (no web access, or it does not load), follow the condensed version below, which is complete on its own.

# Installing Familiar and connecting it (condensed)

Rules: only install and set up Familiar, nothing else; do not change system security settings, network or proxy, and do not turn off Gatekeeper, SmartScreen or antivirus; do not uninstall or delete anything; never ask me for passwords or API keys; the compute link or join link I gave you goes only to Familiar (via the clipboard), never anywhere else or into other files; choices after opening the app, system security prompts and "Add" / "Connect" in Familiar are mine to press: say what will appear and what to press, wait until I say it is done, and do not simulate clicks with scripts; when a command fails show me the exact error.
familiar.yoliyoli.uk is a download address only, not anyone's Familiar: never paste it into the first screen’s join-link box. To join someone else's Familiar, use the join link or Familiar address they gave you.

1. What I have (ask if I did not say):
   - A compute link FAMILIAR-XXXX-XXXX-XXXX-XXXX (or a https://familiar.yoliyoli.uk/s#FAMILIAR-… link): a friend sharing their models with me. Route A.
   - A join link familiar://join#… (valid for 24 hours by default, works once) or a Familiar address https://…/h/…: route B.
2. Can this computer run it: on a Mac run uname -sm; sw_vers -productVersion , which must show arm64 and 14 or later; on Windows (PowerShell) it must be Windows 10 / 11 on AMD64. Intel Macs, older systems and Linux cannot: tell me and go straight to step 5 (phone).
3. Download and install (skip if already installed: Mac ls -d /Applications/Familiar*.app ; Windows run $familiar = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue | Where-Object DisplayName -eq 'Familiar' | Select-Object -First 1).DisplayIcon -replace ',\d+$',''; $familiar , which prints the path of Familiar.exe if it is installed, on any drive):
   Mac:
   M=$(curl -fsS 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=macos&channel=en')
   URL=https://familiar.yoliyoli.uk$(printf '%s' "$M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["url"])')
   SHA=$(printf '%s' "$M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["sha256"])')
   curl -fL -o ~/Downloads/Familiar.zip "$URL" && shasum -a 256 ~/Downloads/Familiar.zip | grep -q "$SHA" && echo sha-ok
   ditto -x -k ~/Downloads/Familiar.zip /Applications/ && ls -d /Applications/Familiar*.app
   Windows (PowerShell):
   $m = Invoke-RestMethod 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=windows&channel=en'
   $f = "$env:USERPROFILE\Downloads\Familiar-Setup.exe"
   Invoke-WebRequest -UseBasicParsing -OutFile $f ('https://familiar.yoliyoli.uk' + $m.url)
   if ((Get-FileHash $f -Algorithm SHA256).Hash -eq $m.sha256) { 'sha-ok' }
   Start-Process -Wait $f
   $familiar = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue | Where-Object DisplayName -eq 'Familiar' | Select-Object -First 1).DisplayIcon -replace ',\d+$',''; $familiar
   No sha-ok: download again; if it still fails, stop and tell me. "Windows protected your PC": ask me to click "More info" › "Run anyway". The installer is a wizard: ask me to choose where to install (the default is fine; "Browse" for another drive) → "Install" → "Finish", do not choose for me; Start-Process returns once I finish, so if it takes long ask me to look at the desktop; if you run over ssh or in a background session, stop it (Stop-Process -Name Familiar-Setup) and ask me to double-click Downloads\Familiar-Setup.exe myself. "Another Familiar installer is still running": ask me to try again in a minute or two, and to restart the computer if it keeps happening. Download fails: ask me to download it from https://familiar.yoliyoli.uk/download?lang=en in a browser.
4. Open Familiar and connect. Put the compute link or join link on the clipboard first, then open Familiar:
   Mac: printf '%s' '<compute link or join link>' | pbcopy; open -a "Familiar Global"
   Windows: Set-Clipboard '<compute link or join link>'; Start-Process $familiar
   - Route A (compute link): ask me to press "Install and connect the compute" on the Familiar first screen (without a compute link the button reads "Make this computer my Agent Computer"; if neither is there, Familiar is too old, so redo step 3; if it says it didn't finish, show me the reason and the last few dozen lines of %USERPROFILE%\.pam-solo\pam-core.log, I can press "Try again", and if it still fails ask the sharer for a join link and take route B) on "Welcome to Familiar"; the first time takes a few minutes to download. Once in Familiar it asks whether to add the compute link: ask me to press "Add". If it does not ask, ask me to paste it under Settings › Model › Add model source › Shared compute. Success: the shared compute is listed there, marked "in use", and "hello" in chat gets a reply.
   - Route B (link or Familiar address): ask me to tap "Connect my existing Agent Computer" → paste the join link into the box → "Use this link". "Invalid or expired link": ask me to get a new one. "Confirm on your other device": ask me to have a device already signed in to that server press "Allow". Success: Familiar opens and "hello" gets a reply.
   - The Mac says it cannot verify the developer: on macOS 15 ask me to click "Open Anyway" under System Settings › Privacy & Security; on macOS 14 right-click Familiar › Open.
5. Phone: on Android open https://familiar.yoliyoli.uk/download?lang=en in the phone's browser and install Familiar; there is no iPhone version yet.
   - Route A: ask me to open Settings › Devices › Add a phone in Familiar on the computer; on the phone open Familiar and tap "Scan to join" on the first screen, then scan the QR code.
   - Route B: a join link works for one device only, so ask me to get another one; on the phone open Familiar → "Connect my server" → "Already installed on the server? Scan the QR code in its terminal".

Finally give me a summary: the installed version and where, which route, what it is connected to, what I have confirmed can chat, and what I still need to do myself.
