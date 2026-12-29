Please install Familiar on this computer and connect it. The steps are below.
---
Please install Familiar on this computer and connect it with this: {x}
The steps are below.
---
The latest steps are at {url} . Use that guide for installation details. These steps also work on their own.

Check which link I have before installing. A join link connects this computer to an existing Agent Computer. A shared compute link adds a model source to my Familiar.

Only install and configure Familiar. Keep my existing apps and data. Leave system security, network and proxy settings unchanged. Tell me what to expect and let me enter passwords, confirm prompts and choose the Agent Computer. Use my link only in Familiar. Let me copy it when needed so it stays out of files and command history.

1. Identify what I have

   - A familiar://join#… link or QR code connects to an Agent Computer that's already running. Follow "Join an existing Agent Computer" in step 4. A join link works once and is valid for 24 hours by default.
   - If I have a Familiar address, often containing /h/, confirm which Agent Computer I want. The first sign-in may need approval on another device. If the screen asks for a join link, get one from a signed-in device.
   - A code like FAMILIAR-XXXX-XXXX-XXXX-XXXX or a https://familiar.yoliyoli.uk/s#FAMILIAR-… link lets me use a model someone shared. Follow "Add shared compute" in step 4. I can use my current Agent Computer.
   - If I have only the download page, ask whether I already use Familiar on another device. If so, open Settings › Devices › Add phone or computer there. Otherwise ask me to get a link from the person inviting me. The download address won't connect me to an Agent Computer.

2. Check this computer

   Look for Familiar in Applications on Mac or in the Start menu or Installed apps on Windows. If it's installed, go to step 4. If it's already connected, let me confirm the Agent Computer before switching.

   Check the operating system, version and processor against the requirements on the download page. On Mac use uname -sm and sw_vers -productVersion. On Windows look under Settings › System › About. Choose the matching installer. If there isn't one, tell me why. With an existing Agent Computer I can still connect a phone in step 6.

3. Download and verify the installer

   For a manual download, open https://familiar.yoliyoli.uk/download?lang=en in a browser and select the matching desktop app.

   For an automated download, use the commands for this computer below. Check that the download address and SHA-256 checksum are both present. Use the same release information for the file and the checksum.

   On Mac, read the download address and checksum in Terminal.

   M=$(curl -fsS 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=macos&channel=en')
   URL=https://familiar.yoliyoli.uk$(printf '%s' "$M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["url"])')
   SHA=$(printf '%s' "$M" | python3 -c 'import json,sys; print(json.load(sys.stdin)["sha256"])')

   Download the zip from URL. Run shasum -a 256 on the downloaded file and compare the result with SHA. Only after an exact match, unzip it and move Familiar Global to Applications. Ask me before replacing an existing app.

   On Windows, read the release information in PowerShell.

   $m = Invoke-RestMethod 'https://familiar.yoliyoli.uk/v1/app/manifest?platform=windows&channel=en'

   Let me choose a location. Set $f to the full destination filename, then download and verify the installer.

   Invoke-WebRequest -UseBasicParsing -OutFile $f ('https://familiar.yoliyoli.uk' + $m.url)
   if ((Get-FileHash $f -Algorithm SHA256).Hash -eq $m.sha256) { 'sha-ok' }

   Only if you see sha-ok, open the installer.

   Start-Process -Wait $f

   Let me choose where to install and select "Install" and "Finish". The command waits for the installer to close. If the window isn't visible from a remote session, let me open the verified file on my desktop.

   On either system, stop if the checksum doesn't match. Let me review any security prompt.

4. Open Familiar and connect

   Join an existing Agent Computer

   Ask me to select "Connect to my existing Agent Computer", paste the complete join link and select "Use this link". For a QR code, copy the corresponding link from the device showing it. If approval is required, let me check the computer's name and select "Allow" on a signed-in device. For an expired or used link, get a fresh one from the Agent Computer.

   Add shared compute

   For a new installation, ask me to copy the shared compute link before opening Familiar. Select "Install and connect the compute" if the link is recognized. Initial setup can take a few minutes. Once inside Familiar, let me review the offer and select "Add". If the link isn't detected and I want to run Familiar here, select "Make this computer my Agent Computer" and wait for setup to finish.

   If Familiar is already set up, go directly to Settings › Models › Add model source › Shared compute. Paste the link and confirm. If it has expired, ask the person sharing the model for a new link. Check that the model is available.

5. Verify the connection and reply

   Check the Agent Computer and this computer in Settings › Devices. Check the active model in Settings › Models. Ask me to send "hello" in chat and wait for a reply. If this computer is connected but there's no reply, check the model connection test. If I'm still on the join screen, check the link and look for a pending approval on the signed-in device.

6. Connect an Android phone

   On the phone, open https://familiar.yoliyoli.uk/download?lang=en in a browser and install Familiar. On a signed-in device, open Settings › Devices › Add phone or computer. Select "Scan to join" on the phone and scan the QR code. If the camera isn't available, choose "Paste link" and paste a fresh join link. Each device needs its own link. Once the phone appears in the device list, ask me to send "hello" from it and verify the reply.

Summarize the version installed, the Agent Computer, any model added, which devices received a reply and anything I still need to do.
