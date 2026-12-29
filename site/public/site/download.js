// The release paths are shared with the home page's quick-download dialog.
function mountDownloads(){
 const page=$('#download')
 page.lang=en?'en':'zh-CN'
 const ios=/iPhone|iPad|iPod/.test(navigator.userAgent)||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1)
 const linux=!ios&&primary!==2&&/Linux/.test(navigator.platform)
 const current=ios?-1:linux?3:primary
 const titles=['Mac','Windows','Android','Linux']
 const sizes=[tr('ZIP · 59.1 MB','ZIP · 59.2 MB'),'EXE · 249 MB','APK · 52.3 MB',tr('暂无桌面安装包','No desktop installer')]
 const hosting=tr('#hosting','#hosting-en')
 const requirements=[tr('Apple 芯片 · macOS 14+','Apple silicon · macOS 14+'),tr('Windows 10 / 11 · 64 位','Windows 10 / 11 · 64-bit'),'Android 10+ · ARM64',tr('常驻主机 · x64','Always-on host · x64')]
 const os=(i)=>i===3?icon('SquareTerminal'):`<svg aria-hidden="true" viewBox="0 0 24 24">${platforms[i][3]}</svg>`
 const devices=[0,1,2,3].sort((a,b)=>Number(b===current)-Number(a===current)).map(i=>{
  const label=i===3?tr('Linux 部署指南','Linux setup guide'):tr('下载 ','Download for ')+titles[i]+' · '+editions[i]
  return `<div class="dlDevice">
   <div class="dlOS">${os(i)}</div>
   <div class="dlInfo"><h3>${titles[i]}${i<3?`<small>${editions[i]}</small>`:''}</h3><div>${requirements[i]}</div></div>
   <div class="dlSize">${sizes[i]}</div>
   <a class="dlButton primary ${i===current?'dark':''}" aria-label="${label}" href="${i===3?'#download-host':packageUrl(platforms[i][1])}">
    ${i===3?icon('BookOpen')+tr('部署指南','Setup'):icon('Download')+tr('下载','Download')}
   </a></div>`
 }).join('')
 const mobile=`<div class="dlPhone">${icon('Smartphone')}<div><b>${tr('使用 iPhone？','On iPhone?')}</b> ${tr('在 Safari 打开电脑上 Familiar 提供的链接即可聊天。网页版无法读取其他 App 的通知。','Open the link from Familiar on your computer in Safari to chat. Safari can’t read notifications from other apps.')}</div></div>`
 const section=(id,title,content)=>`<details id="download-${id}"><summary>${title}${icon('Plus')}</summary><div class="dlAnswer">${content}</div></details>`
 const command=(name,value)=>`<div class="dlCode"><code>${value}</code><button type="button" aria-label="${name}" data-clip>${tr('复制','Copy')}</button></div>`
 const help=(kind,title,text,button)=>`<div class="dlHelp"><h3>${title}</h3><p>${text}</p><button type="button" data-clip="${kind}">${button}</button></div>`
 const install=[
  tr('需要搭载 Apple 芯片的 Mac，暂不支持 Intel。解压 ZIP，将 Familiar 拖到「应用程序」后打开。若系统无法验证开发者，先核对下载来源和校验文件。确认无误后，macOS 15 可在「系统设置 → 隐私与安全性」选择「仍要打开」，macOS 14 可按住 Control 点按应用并选择「打开」。','An Apple silicon Mac is required. Unzip the file, move Familiar to Applications and open it. If macOS cannot verify the developer, check the source and checksum first. Once verified, choose Open Anyway under System Settings → Privacy & Security on macOS 15, or Control-click the app and choose Open on macOS 14.'),
  tr('双击 EXE，按提示安装。完成后 Familiar 会自动打开。若系统提示安装包未签名，先核对来源和校验文件，确认无误后再选择「更多信息 → 仍要运行」。','Run the EXE and follow the installer. Familiar opens automatically. If Windows reports an unsigned file, verify its source and checksum before selecting More info → Run anyway.'),
  tr('打开下载好的 APK，按系统提示授权安装。更新时请沿用原来的国内版或国际版。','Open the APK and follow Android’s installation prompts. For updates, use the same China or Global edition as before.'),
  tr('在常开的 Linux 主机上部署，再从手机或电脑连接。','Run Familiar on a Linux host and connect from another device.')+` <a href="#download-host">${tr('查看部署步骤','See setup steps')}</a>`
 ]
 page.innerHTML=`<div class="dlWrap">
  <div class="dlHero"><div><h1>${tr('下载 Familiar','Download Familiar')}</h1>
   <p>${tr('装在电脑上，随时用手机接着做。','Install on your computer. Pick up on your phone.')}</p></div>
   ${img('work','','dlMili')}</div>
  <div class="dlHead"><h2>${tr('选择你的设备','Choose a device')}</h2><a href="${notesUrl}" target="_blank" rel="noopener">${version} · ${tr('发布说明','Release notes')}${icon('ArrowUpRight')}</a></div>
  ${inWeChat?'<p class="dlWarn">'+wechatMsg+'</p>':''}
  ${ios?mobile:''}<div class="dlList">${devices}</div>${ios?'':mobile}
  <div class="dlLinks"><a href="${repo}/releases">${tr('全部版本','All releases')}</a><a href="${sumsUrl}">${tr('SHA256 校验文件','SHA256 checksums')}</a></div>
  <div id="download-setup" tabindex="-1"><h2>${tr('安装指南','Setup guide')}</h2>
   ${section('install',tr('在设备上安装应用','Install the app'),install.map((text,i)=>`<div class="dlHow"><b>${titles[i]}</b><p>${text}</p></div>`).join(''))}
   ${section('start',tr('选择 Familiar 运行在哪里','Choose where Familiar runs'),tr('<p>第一次打开时，你可以在这台电脑上运行 Familiar，也可以连接一台已经运行 Familiar 的主机。接着选择本机模型、输入自己的 API Key，或使用朋友分享的算力链接。</p><p>主机休眠时，任务会暂停。如果希望出门后继续处理任务，请选择一台常开的电脑或服务器。</p>','<p>On first launch, run Familiar on this computer or connect to a host that’s already running it. Choose a local model, your own API key or a shared compute link.</p><p>Tasks pause while the host sleeps. To keep them running while you’re away, use an always-on computer or server.</p>'))}
   ${section('host',tr('在常开的电脑或服务器上部署','Set up an always-on host'),
    '<p>'+tr('可以选择 Mac mini、Linux 服务器或兼容的 NAS。在 Linux 或 macOS 主机上，确认安装脚本来源后，在终端运行以下命令。','Use a Mac mini, Linux server or compatible NAS. On Linux or macOS, check the installer source before running this command in Terminal.')+'</p>'+
    command(tr('复制主机安装命令','Copy host command'),'curl -fsSL https://familiar.yoliyoli.uk/install | bash')+
    tr('<p>将终端给出的一次性加入链接粘贴到手机或电脑上的 Familiar。每多连接一台设备，都需要生成新链接。</p><p><b>Mac mini</b> 也可以安装 Mac 版，选择「将这台电脑设为我的 Agent Computer」，再用同一网络下的手机扫码。</p><p><b>Docker</b> 需要挂载持久化数据目录并映射应用端口，更新镜像时沿用原目录。','<p>Paste the one-time join link from Terminal into Familiar on your phone or computer. Generate a fresh link for each additional device.</p><p><b>Mac mini</b> owners can also install the Mac app, choose “Make this computer my Agent Computer” and scan the code from a phone on the same network.</p><p><b>Docker</b> users should mount a persistent data folder, map the app port and keep the same folder across image updates.')+` <a href="${hosting}">${tr('查看自托管指南','Self-hosting guide')}</a></p>`)}
   ${section('cli',tr('用命令行安装或卸载','Install or uninstall from the command line'),
    '<p>'+tr('请先安装 Node.js 和 npm，再在终端运行安装命令。','Install Node.js and npm first, then run this command in Terminal.')+'</p>'+
    command(tr('复制安装命令','Copy install command'),'npx @yoliyoli/familiar install')+
    tr('<p><b>卸载前请注意，默认会在确认后一并删除数据。</b> 在命令末尾添加 <code>--keep-data</code> 可保留数据，添加 <code>--dry-run</code> 可先预览删除范围。</p>','<p><b>Uninstalling deletes your data by default after confirmation.</b> Append <code>--keep-data</code> to retain your data or <code>--dry-run</code> to preview what will be removed.</p>')+
    command(tr('复制卸载命令','Copy uninstall command'),'npx @yoliyoli/familiar uninstall'))}
   ${section('ai',tr('让 AI 助手帮你安装','Get setup help from an AI assistant'),
    help('server',tr('安装到电脑或服务器','Set up a computer or server'),tr('把说明发给 AI 助手，让它协助安装 Familiar、查找本机模型并连接设备。','Send these instructions to your assistant to install Familiar, find local models and connect your devices.'),tr('复制安装说明','Copy setup instructions'))+
    help('join',tr('用分享链接连接','Connect with a shared link'),tr('已有算力链接或加入链接时，使用这份说明。','Use these instructions if you already have a compute link or join link.'),tr('复制连接说明','Copy connection instructions')))}
  </div>
  <div class="dlLinks"><a href="https://familiar.yoliyoli.uk/s?lang=${en?'en':'zh'}">${tr('使用算力链接','Use a compute link')}${icon('ArrowUpRight')}</a><a href="${hosting}">${tr('自托管指南','Self-hosting')}</a><a href="${tr('#privacy','#privacy-en')}">${tr('隐私说明','Privacy')}</a></div>
  <div class="dlMessage" role="status"></div>
 </div>`
 page.querySelectorAll('a[href="#download-host"]').forEach(a=>a.onclick=()=>{
  const host=$('#download-host')
  host.open=true
  if(location.hash===a.hash)host.scrollIntoView({block:'start'})
 })
 const message=$('.dlMessage',page)
 let timeout
 page.addEventListener('click',async e=>{
  const button=e.target.closest('[data-clip]')
  if(!button)return
  const holder=button.parentNode
  const kind=button.dataset.clip
  const text=kind?setupInstructions(kind):$('code',holder).textContent
  holder.querySelector('textarea')?.remove()
  clearTimeout(timeout)
  try{
   await navigator.clipboard.writeText(text)
   message.textContent=tr('已复制','Copied')
  }catch{
   const field=document.createElement('textarea')
   field.readOnly=true
   field.value=text
   field.rows=kind?6:2
   field.setAttribute('aria-label',tr('手动复制','Copy manually'))
   holder.append(field)
   field.focus()
   field.select()
   message.textContent=tr('已选中文字，请手动复制','Text selected. Copy it manually.')
  }
  timeout=setTimeout(()=>message.textContent='',2100)
 })
}
function setupInstructions(kind){
 const task=kind==='join'?tr('请帮我安装 Familiar。先确认我收到的是算力链接还是加入链接，再指导我在应用里连接。','Help me install Familiar. First identify whether I have a compute link or a join link, then guide me through connecting in the app.'):tr('请帮我在电脑或服务器上安装 Familiar，查找本地模型，并协助我连接手机。','Help me set up Familiar on a computer or server, discover local models and connect my phone.')
 const url='https://familiar.yoliyoli.uk/download/ai-'+kind+(en?'.en':'')+'.md'
 return task+'\n'+tr('请先确认操作系统和安装位置，参考官方说明 ','Check the operating system and installation target, then consult the official guide at ')+url+'\n'+tr('请先说明操作计划，只处理 Familiar。涉及密码、密钥或一次性链接的步骤由我在设备上完成。请勿删除数据或更改系统安全设置。最后检查能否正常聊天，并列出还需要我完成的步骤。','Explain the plan first and only work on Familiar. Let me enter passwords, keys and one-time links on my device. Do not delete data or change security settings. Check that chat works and summarize any remaining steps.')
}
