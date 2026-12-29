Please install Familiar on my server, set up its models, and connect my phone and computer to it. The steps are below.
---
Please install Familiar on my server, set up its models, and connect my phone and computer to it. The steps are below.

Use the command below. Its one-time join code is valid for 30 minutes. My Familiar page will connect automatically after installation.
{x}
---
The latest steps are at {url} . Use that guide for installation details. These steps also work on their own.

First confirm which computer will run Familiar as my Agent Computer. My phone and other computers will connect to it. If I already have an Agent Computer and just want to add a device, go to step 7.

- For a remote Linux server, ask for my login command, such as ssh user@host or ssh user@host -p 2222. SSH below stands for that command. Start at step 1.
- To install on this Linux computer, start at step 2. Run the checks and installation commands in a local terminal.
- If I want this Mac or Windows PC to be my Agent Computer, follow "Run Familiar on this computer" below.

Only install and set up Familiar. Leave the firewall, SSH settings, drivers, system Python and other software unchanged. Ask before installing extra packages or models. Let me enter passwords and API keys and confirm system prompts myself. When you need my help, tell me which device to use and what to do, then wait for me.

1. Test access to the server

   SSH -o BatchMode=yes -o ConnectTimeout=10 'echo ok; uname -sm'

   Check for ok and Linux. If this is the first connection, let me verify the server's identity in my own terminal. For a permission error, ask me to check my account and access. If the connection fails, stop and tell me what happened.

2. Sign in to the host and check the installation requirements

   free -m | head -2; df -h ~ | tail -1; command -v curl python3 systemctl; sudo -n true 2>/dev/null && echo sudo-ok || echo no-sudo

   Check for at least 1 GB of memory, 5 GB of free space on the home disk, curl and Python 3. If something is missing, tell me what you found. Familiar can install without passwordless administrator access. Note whether systemd is available for step 3. If Familiar already runs here, check whether I want to connect to it or update it before installing anything.

3. Install on the selected Linux host

   If I included a command above, use that entire command with its one-time join code. If it has expired, ask me for a new command from the same page. Otherwise, when no command was provided, run this in a terminal on the selected host.

   bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)"

   Without systemd, append -- --no-systemd to the public command. If my command already includes a join code, append just --no-systemd after its existing arguments. Tell me I'll need to start Familiar manually after a reboot.

   Keep the terminal open until the installer finishes downloading, installing and starting Familiar. The first installation can take a few minutes. If it stops, tell me which step failed, what happened and what to check next.

4. Verify the Agent Computer

   With a one-time code, check that the page that generated the command connects automatically. If it's still waiting, check that the installation finished and the command came from that page.

   With the public command, look for the QR code and the familiar://join#… link in the installer output. Show them only to me. Use either one to connect the first device as described in step 7. Check the Agent Computer and device names in Settings › Devices, then open Settings › Models.

5. Connect a model

   - If a model is already available, tell me which one is in use and keep my selection.
   - For Ollama or LM Studio, check that it's running and has a model available. Ask me to test the connection in Settings › Models. Before using a model on another computer, ask me to confirm the computer and my permission to use it.
   - For a shared compute link, ask me to paste it under Settings › Models › Add model source › Shared compute and confirm. For a cloud model, let me enter my API key in Familiar.
   - If no model works, tell me whether the issue is availability, access or connectivity. Ask me before downloading a model.

6. Check the cloud desktop if requested

   If I need the browser, check its installation status. If installation needs administrator access, let me complete that step on the server using the guide. Chat can be tested separately.

7. Connect my phone and other computers

   On a signed-in device, open Settings › Devices › Add phone or computer. A join link works once and is valid for 24 hours by default. Connect one device at a time. Get a fresh link for each additional device or if a link has expired.

   - Android: install Familiar from https://familiar.yoliyoli.uk/download?lang=en in the phone's browser. Select "Scan to join" and scan the QR code, or choose "Paste link" and paste the full link.
   - Mac or Windows: use the same download page. Open Familiar, select "Connect to my existing Agent Computer", paste the join link and select "Use this link". If asked for confirmation, let me check the device name and select "Allow" on a signed-in device.

Run Familiar on this computer

Get the desktop app from https://familiar.yoliyoli.uk/download?lang=en . On Mac, unzip it and move Familiar to Applications. On Windows, open the installer and let me choose the location. Select "Make this computer my Agent Computer" and wait for setup to finish. Check models in step 5 and connect other devices in step 7. Use the download address only for installation.

Ask me to send "hello" in chat on each new device and check for a reply. Summarize the Agent Computer, Familiar version, active model, connected devices, chat results and anything I still need to do. Include the browser status if I requested it.
