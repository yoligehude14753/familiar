const $=(s,p=document)=>p.querySelector(s),all=(s,p=document)=>[...p.querySelectorAll(s)]
const icon=n=>'<i aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'+icons[n]+'</svg></i>'
const repo='https://github.com/yoligehude14753/familiar',version='v0.6.4.2',release=repo+'/releases/download/'+version+'/', readme=repo+(en?'/blob/HEAD/README.md':'/blob/HEAD/README.zh-CN.md')
const platforms=[
['macOS',tr('zh-','en-')+version+'.app.zip',tr('Apple 芯片 · macOS 14+','Apple silicon · macOS 14+'),'<path d="M17.9 12.7c0-2.8 2.3-4.2 2.4-4.3a5.2 5.2 0 0 0-4.1-2.2c-1.7-.2-3.4 1-4.3 1s-2.3-1-3.8-1c-2 0-3.9 1.2-4.9 3-2.1 3.7-.5 9 1.5 12 .9 1.3 2 2.7 3.5 2.5 1.4-.1 1.9-.9 3.7-.9s2.3.9 3.8.9c1.6-.1 2.6-1.4 3.5-2.8 1.1-1.5 1.6-3 1.6-3.1-.1 0-2.9-1.1-2.9-5.1ZM15.1 4.3A5.6 5.6 0 0 0 16.4.2a5.7 5.7 0 0 0-3.7 1.9 5.3 5.3 0 0 0-1.3 3.9 4.6 4.6 0 0 0 3.7-1.7Z"/>'],
['Windows',tr('windows-zh-','windows-en-')+version+'.exe','Windows 10 / 11 · x64','<path d="M1 2h10v10H1zm11.5 0h10v10h-10zM1 13.5h10v10H1zm11.5 0h10v10h-10z" transform="translate(0 -1) scale(.98)"/>'],
['Android',tr('android-cn-','android-en-')+version+'.apk','Android 10+ · ARM64','<path d="m6.2 8-2-3.5a.6.6 0 0 1 1-.6l2.1 3.6a12.5 12.5 0 0 1 9.4 0l2.1-3.6a.6.6 0 1 1 1 .6l-2 3.5A11.6 11.6 0 0 1 24 18H0A11.6 11.6 0 0 1 6.2 8ZM6.6 14a1 1 0 1 0 0-2 1 1 0 0 0 0 2Zm10.8 0a1 1 0 1 0 0-2 1 1 0 0 0 0 2Z" fill-rule="evenodd"/>']]
const primary=/Android/i.test(navigator.userAgent)?2:/Win/i.test(navigator.platform)?1:0
const editions=tr(['中文版','中文版','国内版'],['English','English','Global'])
const packageUrl=path=>release+'Familiar-'+path
const notesUrl=repo+'/releases/tag/'+version
const sumsUrl=release+'SHA256SUMS-'+version+'.txt'
const inWeChat=/MicroMessenger/i.test(navigator.userAgent)
const wechatMsg=tr('微信可能会拦截安装包。请点右上角的「···」，选择「在浏览器打开」。','WeChat may block downloads. Tap ··· and choose Open in browser.')
const buttons=(full,selected=primary)=>platforms.map(([n,path,sys,art],i)=>{
 const style='platform'+(i===selected?' dark':'')
 const mark=`<svg aria-hidden="true" viewBox="0 0 24 24">${art}</svg>`
 if(!full) return `<button type="button" class="${style}" data-platform="${i}" aria-haspopup="dialog">${mark}${n}</button>`
 const label=tr('下载 '+n+' 版','Download for '+n+' · '+editions[i])
 const details=`<span class="buildInfo">${n}<small>${sys}</small></span><span class="edition">${editions[i]}</span>`
 return `<a class="${style}" aria-label="${label}" title="${tr('下载 ','Download for ')+sys} · ${version}" href="${packageUrl(path)}">${mark}${details}</a>`
}).join('')
$('.platforms').innerHTML=buttons(false)
all('[data-platform]').forEach(b=>b.onclick=()=>downloads(Number(b.dataset.platform)))
all('[data-i]').forEach(e=>e.innerHTML=icon(e.dataset.i))
const faq=[
[tr('哪些电脑和手机可以用？','Which devices can I use?'),tr('桌面端支持搭载 Apple 芯片的 Mac（macOS 14 及以上）和 64 位 Windows 10 或 11。也可以在 Linux 上部署主机。Android 10 及以上可安装客户端，iPhone 可以通过浏览器访问已连接的主机。','The desktop app runs on Apple silicon Macs with macOS 14 or later and on 64-bit Windows 10 or 11. You can also host Familiar on Linux. Use the Android app on Android 10 or later, or connect to your host from a browser on iPhone.')],
[tr('能接着用哪些 AI 助手的对话？','Which AI chats can I pick up?'),tr('在「设置」的「数据源」里，可以逐个开启对 Codex、Claude Code、Antigravity 等本机会话的只读访问。新安装时默认关闭，具体来源以你的设备上显示的列表为准。','Open Settings → Data Sources to see which local conversations are available, including Codex, Claude Code, and Antigravity. Access is read-only and off by default. You choose which sources to enable.')],
[tr('主动消息可以关闭吗？','Can I turn off proactive updates?'),tr('可以。你可以选择是否开启主动消息，也可以随时收回某个数据源的访问权限。需要审批的操作会等你确认。','Yes. You can turn off proactive messages or revoke access to any source at any time. Familiar waits for your confirmation before taking actions that require approval.')],
[tr('在自己的电脑上跑模型，需要什么配置？','What do I need to run a model locally?'),tr('可以通过 Ollama 或 LM Studio 接入本机模型。内存需求和回复速度取决于模型大小与电脑配置。也可以只在本机运行 Familiar，使用外部模型服务。','Connect a local model through Ollama or LM Studio. Memory use and response time depend on the model and your hardware. You can also run Familiar locally and connect to an external model provider.')],
[tr('电脑休眠后，任务还能继续吗？','Will tasks keep running if my laptop sleeps?'),tr('运行 Core 的主机需要保持唤醒，模型和工具也要可用。如果经常带走笔记本，可以把 Core 放在常开的小主机上，手机连回同一台主机查看进度。','The computer running Core needs to stay awake with access to your model and tools. If you take your laptop with you, run Core on a mini PC that stays on and check progress from your phone.')],
[tr('聊天、记忆和文件存在哪里？','Where are my chats, memories, and files stored?'),tr('内容保存在你选择的主机上。使用外部模型时，请求所需的内容会发给相应的服务商。通过 Familiar 通道连接时，消息会经通道转发。','They stay on the host you choose. If you use an external model, its provider receives the content needed for each request. If you connect through the Familiar relay, messages pass through that relay.')]]
$('.questions').innerHTML=faq.map(([q,a])=>'<details name="faq"><summary>'+q+icon('Plus')+'</summary><p>'+a+'</p></details>').join('')
const popup=$('dialog'), modal=$('#modal')
function show(title,html){
 modal.innerHTML='<h2 id="modal-title">'+title+'</h2>'+html
 if(!popup.open)popup.showModal()
 popup.scrollTop=0
}
$('.close').onclick=()=>popup.close()
popup.onclick=e=>{if(e.target===popup&& !popup.matches(':hover'))popup.close()}
const more=(url,s)=>'<a class="more" target="_blank" rel="noopener" href="'+url+'">'+s+'</a>'
function downloads(selected=primary){
 show(tr('下载 Familiar','Download Familiar'),`<p>${version} · ${tr('选择安装包','Choose a package')}</p>
 ${inWeChat?'<p>'+wechatMsg+'</p>':''}<div class="platforms">${buttons(true,selected)}</div>
 <p>${tr('更新 Android 应用时，请选择与原来一致的版本。','For Android updates, keep the same edition you installed.')}</p>
 <a class="more" href="#download">${tr('完整下载页与安装指南','All devices and setup guide')}</a>${more(sumsUrl,tr('校验文件','Checksums'))}`)
}
function start(){
 show(tr('快速上手','Quick Start'),tr('<h3>选择一台主机</h3><p>在 Mac 或 Windows 电脑上安装并打开 Familiar，让主机保持唤醒。Android 客户端可连接这台主机。</p><h3>接入模型和资料</h3><p>配置本机模型服务或外部 API，在「设置」的「数据源」里只开启你希望它读取的会话。</p><h3>试着接续上次的任务</h3><p>问一句「整理一下上次讨论的报名页需求，哪些还没决定？」核对来源后，再把下一步交给它。</p><button class="primary dark" id="get">选择下载版本</button>','<h3>Choose a host</h3><p>Install Familiar on a Mac or Windows PC and keep it awake. Connect your Android phone to the same host.</p><h3>Connect a model and your data</h3><p>Choose a local model or an external API. In Settings → Data Sources, allow access only to the conversations you want Familiar to read.</p><h3>Pick up a task</h3><p>Try asking “What did we agree on for the sign-up page? What’s still open?” Check the sources, then give Familiar the next step.</p><button class="primary dark" id="get">Choose a download</button>')+`<a class="more" href="#download-setup">${tr('查看安装指南','Read the setup guide')}</a>`)
 $('#get').onclick=()=>{popup.close();location.hash='download'}
}
all('[data-start]').forEach(n=>n.onclick=start)
let chick=$('.chick'),bird=$('img',chick),timer
function pose(name,ms){clearTimeout(timer);bird.src='media/'+name+'.webp';timer=setTimeout(()=>{bird.src='media/idle.webp';chick.classList.remove('pop')},ms)}
chick.onclick=()=>{chick.classList.add('pop');pose('done',1050)}
setInterval(()=>{if(!document.hidden&&scrollY<600&&!chick.classList.contains('pop')&&!matchMedia('(prefers-reduced-motion: reduce)').matches)pose('blink',115)},5300)

// Each scene is a local walkthrough. Nothing here reads device data.
const stories=[
 {id:'agents',title:tr('跨 Agent 协作','Work across AI agents'),intro:tr('项目搁置了一段时间，Familiar 会从你授权的对话中理清各个 Agent 的进度，找到上次卡住的地方，主动请合适的 Agent 接着做。','When a project stalls, Familiar checks the conversations you’ve shared across agents, finds what’s unfinished and asks the right agent to pick it up.'),label:tr('Mili 的奇妙冒险','Mili’s Adventure'),steps:[
 ['History',tr('找回搁置的项目','Find a stalled project'),tr('一个月前，三个 Agent 一起做了《Mili 的奇妙冒险》。','Three agents worked on Mili’s Adventure a month ago.')],
 ['FileText',tr('找到上次的卡点','Spot the blocker'),tr('游戏能通关，结算页的「再来一局」却没反应。','The game ends, but “Play again” doesn’t work.')],
 ['CodeXml',tr('交给 Codex 修复','Codex fixes the bug'),tr('点「再来一局」试试。是否合并到原项目，由你决定。','Try “Play again” before deciding whether to merge.')]]},
 {id:'updates',title:tr('主动消息与推送','Timely updates'),intro:tr('你提过的事、存过的截图，都可以成为线索。开启主动消息后，Familiar 会结合任务、偏好和日程，在合适的时候提醒你。','Turn on proactive updates and Familiar can connect a saved screenshot or a passing comment to your tasks, preferences, and calendar.'),label:tr('周日的个人动态','Sunday updates'),steps:[
 ['NotebookTabs',tr('从你的线索出发','Connect the clues'),tr('从聊天记录和相册里，找出你关心的事。','A chat and a screenshot point to the same lamp.')],
 ['Bell',tr('筛出值得看的变化','Spot a change'),tr('点选电脑上的动态，查看手机收到的提醒。','Select an update on the desktop to see the alert on your phone.')],
 ['CalendarPlus',tr('接着安排下一步','Make a plan'),tr('晚饭后刚好有空，确认一下就能把电影加入日程。','There’s time after dinner. Add the film to your calendar in one tap.')]]},
 {id:'local',title:tr('所有设备，\n同一个 Familiar','One Familiar\non every device'),intro:tr('把常开的电脑或小主机设为你的 Agent Computer。你在手机上交代任务，主机在后台处理。换到电脑上，还是同一段对话、同一份文件。','Set up an always-on computer or mini PC as your Agent Computer. Start a task on your phone and let it run at home. Open the same conversation and files on your laptop.'),label:tr('三场专家访谈，一份纪要','Three interviews, one set of notes'),steps:[
 ['HardDrive',tr('连接同一台主机','Connect your devices'),tr('让书房主机把三场专家访谈整理成一份纪要。','Ask your home PC to summarize three interviews in one document.')],
 ['AudioLines',tr('整理成一份纪要','Review the notes'),tr('点选一段录音，查看纪要里的对应结论。','Select a recording to see its key finding.')],
 ['Smartphone',tr('在手机上接着看','Pick up on your phone'),tr('手机上也能打开同一份纪要，核对结论的出处。','Open the same notes and check the source of each finding.')]]}
]
const feed=[
 ['audio',tr('工作动态','Research'),tr('Nothing 发布 Ear (note)','Nothing unveils Ear (note)'),tr('耳机盒可录制会议，配套应用能整理摘要。可以补进你的录音设备对比表。','The case records meetings. The app summarizes them. Add it to your comparison?'),tr('来自任务 · AI 录音设备调研','From your recorder research'),tr('加入调研','Add to research'),tr('已加入调研','Added to research')],
 ['lamp',tr('降价提醒','Price drop'),tr('你截图里的台灯降到了 ¥169','Your lamp is now ¥169'),tr('米家台灯 1S 比截图里的 ¥179 低了 ¥10。','The Mi Desk Lamp 1S is ¥10 less than in your screenshot.'),tr('来自相册 · 最近截图','From your screenshots'),tr('保存这条降价','Save deal'),tr('已保存降价','Deal saved')],
 ['movie',tr('观影推荐','Movie pick'),tr('周日晚，看《完美的日子》','Perfect Days on Sunday'),tr('周日 19:30 后有空。124 分钟，刚好看一部你喜欢的日常片。','You’re free after 19:30. This quiet film fits before bedtime.'),tr('来自偏好和日程 · 周日有空','From your calendar and preferences'),tr('安排观影','Plan movie night'),tr('查看安排','View plan')]]
const demo={feed:1,chosen:[false,false],scheduled:false,model:0,phone:false}

const asset=file=>'media/'+file
const pic=(file,alt='',cls='')=>`<img class="${cls}" alt="${alt}" draggable="false" src="${asset(file)}">`
const img=(name,alt='',cls='')=>pic(name+'.webp',alt,cls)
const ico=name=>pic(name+(name==='Antigravity'?'.svg':'.png'),'','ico')
const act=(s,cmd='forward')=>`<button class="action" data-cmd="${cmd}">${s}</button>`
const chrome=(title,side='',image='icon')=>`<div class="titlebar"><i class="traffic"></i>${ico(image)}<b>${title}</b><small>${side}</small></div>`
const line=(s,a)=>`<div class="line"><small>${s}</small><b>${a}</b></div>`
const bar=(s,button)=>`<div class="bottom"><span>${s}</span>${button}</div>`
// The notes on both devices reference the same interview and recording segments.
const audioData=[
 {picture:'hall',name:tr('存储','Memory'),duration:'37:40',source:tr('第 1、3 段','Sections 1 and 3'),finding:tr('库存回落，原厂控制产量，推高了存储芯片价格。','Lower inventories and tighter supply pushed memory prices up.')},
 {picture:'meeting',name:tr('算力网','Networks'),duration:'58:57',source:tr('第 4 段','Section 4'),finding:tr('运营商先铺光纤、建机房，再大批采购服务器。','Operators are laying fiber and building data centers before buying servers at scale.')},
 {picture:'notes',name:tr('Token 工厂','Tokens'),duration:'37:30',source:tr('商业模式','Business model'),finding:tr('从出租机器转向卖 Token，关键是找到长期买家。','Selling tokens instead of renting servers depends on steady demand.')}
]
demo.track=1
const spectrum=k=>Array.from({length:62},(_,j)=>`<em aria-hidden="true" style="height:${9+Math.abs(Math.sin(j*7.24+k)*Math.cos(k+j*.326))*81}%"></em>`).join('')

// Read-only handoff. All three sources are visible together.
// English counterparts of the Chinese product captures.
function previewUI(type){
 const phone=type==='feedPhone', chat=type==='chatDesktop'
 const side=`<div class="mockSide">
 <div>${icon('Search')} Search</div>
 <div class="${chat?'chosen':''}">${icon('MessageCircle')} Main chat</div>
 <div class="${chat?'':'chosen'}">${icon('NotebookTabs')} Feed</div>
 <div>${icon('ListChecks')} Goals</div>
 <div>Bots ${icon('Plus')}</div><div>Groups ${icon('Plus')}</div>
 <div>Chats ${icon('Plus')}</div>
 <div>${icon('Settings2')} Settings</div></div>`
 const conversation=`<div class="mockChat">
 <div>${ico('icon')} <b>Mili</b> ${icon('Ellipsis')}</div>
 <small>10:32</small>
 <span>Keep an eye out for new AI voice recorders.</span>
 <div>I’ll flag any worth adding to your comparison.</div>
 <span>Tell me if that lamp in my screenshot gets cheaper.</span>
 <div>The Mi Desk Lamp 1S was <b>¥179</b>. I’ll watch the price.</div>
 <span>I’d like a quiet movie on Sunday. Nothing too late.</span>
 <div>You’re free from <b>19:30 to 22:00</b>. I’ll find something that fits.</div>
 <div>${icon('Plus')} Message Mili ${icon('Mic')} <b>↑</b></div></div>`
 const cards=[
 ['Price drop','Mi Desk Lamp 1S now ¥169','That’s ¥10 below the price in your screenshot.'],
 ['Movie pick','Perfect Days on Sunday','124 min · 19:30 to 21:34. You’ll have time to read.'],
 ['Research','Nothing unveils Ear (note)','The charging case can record meetings.']
 ]
 const stream=`<div class="mockFeed"><div><strong>Feed</strong><span>${icon('NotebookPen')} Edit</span><b>↻　Refresh</b></div><b>Today</b>
 ${cards.map(([tag,title,body])=>`<div class="mockItem"><small>●　${tag}</small><b>${title}</b>${body}<div>${icon('CircleCheck')}<span>${icon('MessageCircle')} Discuss</span>${icon('Ellipsis')}</div></div>`).join('')}</div>`
 return `<div class="previewUI ${phone?'pocket':''}"><div class="mockLayout">${phone?'':side}${chat?conversation:stream}</div></div>`
}
// The project brief and playable handoff use the same artwork from Familiar’s site.
const levelArt=`<svg class="rogue-art" preserveAspectRatio="xMidYMid slice" viewBox="0 0 216 48" xmlns="http://www.w3.org/2000/svg" aria-hidden="true" shape-rendering="crispEdges">
  <defs>
    <g id="pxr-pine" fill="currentColor">
      <path d="M5 0h1v3h1v2h1v1H7v1h1v2h1v1H7v1h2v2h1v1H8v1h2v2h1v1H6v3H5v-3H0v-1h1v-2h2v-1H1v-1h1v-2h2v-1H2V9h1V7h1V6H3V5h1V3h1z"/>
    </g>
    <g id="pxr-leaves">
      <path fill="#79404a" d="M0 7h2V4h3V2h3V1h6v2h4v3h2v5h-4v2H5v-1H1v-2H0z"/>
      <path fill="#b85237" d="M0 6h2V3h3V1h3V0h7v2h3v2h2v4h-3v2h-6V9H8v1H5V8H0z"/>
      <path fill="#ed8034" d="M2 4h3V2h3V0h7v2h3v2h-4V3h-2v1H8v2H5V5H2zm13 3h3v1h-3zM7 8h2v1H7z"/>
      <path fill="#ffb343" d="M6 2h3V1h3v1h-2v1H6zm9 1h2v1h-2zM3 6h2v1H3z"/>
    </g>
    <g id="pxr-grass">
      <path fill="#76613d" d="M0 7V4h1v1h2V2h1v2h1v1h1V1h1V0h1v4h1V3h2v1h-1v2h2v1z"/>
      <path fill="#c49a39" d="M1 6h2v1H1zm5-3h1v3H6zm3 1h1v1H9z"/>
    </g>
    <g id="pxr-spark" fill="#fffde3"><path d="M2 0h1v2h2v1H3v2H2V3H0V2h2z"/></g>
    <g id="pxr-bloom">
      <path fill="#75573d" d="M1 2h1v4H1zM0 4h3v1H0z"/><path fill="#fff5b5" d="M1 0h1v3H1zM0 1h3v1H0z"/>
    </g>
  </defs>
  <g class="travel">
  <g id="pxr-sunset">
    <path fill="#f9aa65" d="M0 0h216v48H0z"/>
    <path fill="#ffbb69" d="M0 6h216v42H0z"/>
    <path fill="#ffcb78" d="M0 11h216v37H0z"/>
    <path fill="#ffdb8d" d="M0 16h216v32H0z"/>
    <path fill="#ffebad" d="M0 22h216v26H0z"/>
    <path fill="#ffe2a1" d="M48 5h10v1h3v2h2v2h2v4h1v8H40v-8h1v-4h2V8h2V6h3z"/>
    <path fill="#fff7c5" d="M50 8h6v1h3v2h2v2h1v2h1v6h-1v3h-2v2H46v-2h-2v-3h-1v-6h1v-2h1v-2h2V9h3z"/>
    <path fill="#ffdf95" d="M25 7h5V5h7v1h3v1h4v1H25zm42 1h6V6h9V4h9v2h4v1h9v1H67zm40 7h7v-2h3v-2h12v1h3v2h6v1zm-49 4h23v1H58z"/>
    <path fill="#ffedaf" d="M24 12h10v-2h4v1h4v1h7v1H24zm12 4h16v1H36zm92-9h8V5h4V3h11v1h3v2h10v1zm-24 10h22v1h-22z"/>
    <path fill="#a85c45" d="M75 11h2v1h1v-1h2v1h-1v1h-3v-1h-1zm7-3h2v1h1V8h2v1h-1v1h-3V9h-1zm32-2h2v1h1V6h2v1h-1v1h-3V7h-1z"/>
  </g>
  <g id="pxr-hills">
    <path fill="#f5b267" d="M0 17h22v1h4v2h4v2h4v1h4v2h6v-2h4v-1h5v-2h5v-2h4v2h3v2h4v2h6v-1h7v-2h6v-3h4v-1h4v-2h6v2h4v1h4v2h4v2h7v1h18v-1h8v-3h4v-1h3v-2h6v2h5v-3h10v4h13v1h28v28H0z"/>
    <path fill="#e18b54" d="M0 17h18v1h5v3h5v1h3v2h5v1h3v2h5v2h12v-1h4v-2h6v-2h4v-1h5v-2h3v2h4v2h3v1h6v2h12v-2h6v-2h6v-1h5v-2h5v-2h4v-1h8v2h6v2h4v2h5v2h9v1h27v-4h28v25H0z"/>
    <path fill="#ce7048" d="M0 25h20v1h7v3h6v2h6v2h8v1h11v-2h6v-1h7v-2h6v-2h7v-1h6v3h14v2h16v-1h10v-1h8v-2h6v-1h6v-2h10v-3h7v2h5v2h9v4h13v-5h22v24H0z"/>
    <path fill="#ffdb86" d="M27 27h9v1h6v1h9v1h8v1h-9v1H38v-2H28zM112 28h26v1h-12v1h-8v1h-14v-1h8z"/>
    <path fill="#ffecad" d="M44 30h7v1h-7zm70-1h9v1h-9z"/>
    <g color="#c76845"><use href="#pxr-pine" x="6" y="11"/><use href="#pxr-pine" x="24" y="14"/><use href="#pxr-pine" x="62" y="17"/><use href="#pxr-pine" x="68" y="12"/><use href="#pxr-pine" x="107" y="17"/><use href="#pxr-pine" x="145" y="14"/><use href="#pxr-pine" x="148" y="9"/><use href="#pxr-pine" x="158" y="12"/><use href="#pxr-pine" x="188" y="12"/></g>
    <path fill="#a35140" d="M0 28h26v1h6v3h4v1h4v2h7v-1h7v1h7v-1h3v-2h6v-1h5v1h7v2h15v1h8v-2h5v-1h10v-1h5v1h4v1h7v-1h6v-2h6v-1h7v-2h13v4h19v-3h15v-4h14v24H0z"/>
    <g color="#9e523d"><use href="#pxr-pine" x="15" y="10"/><use href="#pxr-pine" x="29" y="17"/><use href="#pxr-pine" x="56" y="23"/><use href="#pxr-pine" x="74" y="18"/><use href="#pxr-pine" x="116" y="21"/><use href="#pxr-pine" x="142" y="19"/><use href="#pxr-pine" x="153" y="15"/></g>
  </g>
  <g id="pxr-gate">
    <path fill="#693d3b" d="M164 39V19h2v-5h3v-4h5V8h6V6h7v2h6v2h4v4h3v5h2v20h-10V20h-2v-3h-3v-2h-7v2h-4v3h-2v19z"/>
    <path fill="#553844" d="M174 38V20h2v-3h4v-2h7v2h3v3h2v18z"/>
    <path fill="#89504d" d="M176 38V23h2v-3h2v-2h5v2h2v3h1v15z"/>
    <path fill="#df7a49" d="M177 38V26h2v-3h2v-1h3v1h2v3h1v12z"/>
    <path fill="#ffbc56" d="M178 38V28h2v-3h2v-1h2v2h2v12z"/>
    <path fill="#ffed9c" d="M180 38V28h1v-1h3v2h1v9z"/>
    <path fill="#bc7960" d="M165 20h8v5h-8zm1 6h7v5h-7zm-1 6h8v5h-8zm2-17h7v4h-7zm3-4h6v4h-6zm5-2h5v5h-3v-2h-2zm6-2h5v3h-5zm1 4h4v3h-4zm5-2h5v5h-5zm6 2h3v5h-3zm0 6h6v3h-6zm1 4h6v5h-6zm0 6h7v5h-7zm0 6h7v4h-7z"/>
    <path fill="#f2b275" d="M164 20h6v1h-4v4h-2zm1 6h6v1h-4v4h-2zm-1 6h7v1h-5v4h-2zm2-17h3v4h-3zm3-5h5v2h-3v2h-2zm5-2h5v2h-5zm6-2h6v2h-6zm7 2h5v1h-5zm6 3h3v1h-3zm0 10h2v5h-2zm0 6h2v5h-2z"/>
    <path fill="#706339" d="M163 18h4v-3h1v-2h3v-2h3V9h6V8h4v2h-5v2h-4v2h-3v2h-2v4h-2v3h-1v-4h-4zm23-9h6V7h6v4h2v4h-3v6h-2v-6h-2v-4h-7z"/>
    <path fill="#b5a33e" d="M163 17h3v-3h2v-2h3v-2h3V8h5v2h-5v2h-3v2h-2v2h-2v2h-4zm27-10h6V6h3v3h-5v1h-4z"/>
    <path fill="#693d3b" d="M161 37h15v2h-15zm29 0h14v2h-14zm-14-3h14v2h-14z"/>
    <path fill="#ed9e59" d="M174 36h17v1h-17zm2-3h13v1h-13z"/>
  </g>
  <g id="pxr-woodland">
    <path fill="#60323b" d="M0 0h18v5h-4v5h1v4h6v-2h6v-2h2v5h-4v2h-5v2h-5v5h2v7h2v3h4v3h4v3H0zm216 0h-8v13h-3v3h-4v3h5v12h-2v4h-6v5h18z"/>
    <path fill="#95453a" d="M9 14h2v8h2v7h2v4h-2v-2h-2v-5H9zm6 2h4v1h-4zm190 1h3v-5h2v13h-2v-7h-3zm-2 17h4v-4h2v6h-6z"/>
    <path fill="#dc6937" d="M14 19h1v5h-1zm2 5h1v7h-1zm2 7h1v3h-1zm1 3h4v1h-4zm-1-17h4v1h-4zm188 1h1v7h-1zm-2 12h2v3h-2z"/>
    <use href="#pxr-leaves" x="-5" y="6"/><use href="#pxr-leaves" x="11" y="3"/><use href="#pxr-leaves" x="21" y="0"/><use href="#pxr-leaves" x="34" y="-8"/><use href="#pxr-leaves" x="8" y="-7"/><use href="#pxr-leaves" x="-7" y="-5"/>
    <use href="#pxr-leaves" x="193" y="-3"/><use href="#pxr-leaves" x="206" y="4"/><use href="#pxr-leaves" x="206" y="-6"/>
    <path fill="#8c3437" d="M0 0h30v2h-6v2h-5v2h-6v3H7v2H0zm197 0h19v5h-7V4h-5V2h-7z"/>
    <path fill="#913743" d="M18 14h1v5h-1zm4-3h1v7h-1zm4-1h1v5h-1zm8-2h1v7h-1zm166-2h1v8h-1z"/>
    <path fill="#df7130" d="M19 19h2v1h-2zm3-2h2v2h-2zm3-2h2v1h-2zm8 1h2v1h-2zm166-2h2v2h-2zm-1 4h2v1h-2z"/>
    <use href="#pxr-leaves" x="-3" y="26"/><use href="#pxr-leaves" x="13" y="30"/><use href="#pxr-leaves" x="195" y="28"/><use href="#pxr-leaves" x="207" y="25"/>
    <use href="#pxr-grass" x="29" y="32"/><use href="#pxr-grass" x="45" y="33"/><use href="#pxr-grass" x="70" y="32"/><use href="#pxr-grass" x="114" y="32"/><use href="#pxr-grass" x="154" y="30"/><use href="#pxr-grass" x="192" y="31"/>
    <use href="#pxr-bloom" x="37" y="33"/><use href="#pxr-bloom" x="41" y="35"/><use href="#pxr-bloom" x="76" y="31"/><use href="#pxr-bloom" x="121" y="33"/><use href="#pxr-bloom" x="153" y="32"/>
  </g>
  <g id="pxr-path">
    <path fill="#67373d" d="M0 38h216v10H0z"/>
    <path fill="#9c4e39" d="M0 40h216v4h-15v1h-16v-2h-7v3h-13v-2h-6v-1h-5v3h-18v-1h-8v-2h-7v1h-8v3h-9v-2H92v-2h-8v1H70v3h-8v-2H47v-3h-5v2H31v2H20v-2H0z"/>
    <path fill="#ec903e" d="M0 38h216v2h-8v2h-6v-1h-17v1h-5v-1h-28v1h-11v-1h-7v-1h-14v2h-8v-1h-10v1H90v-2H70v1h-7v1h-5v-1H46v1h-6v-1H21v1h-8v-2H0z"/>
    <path fill="#ffce69" d="M19 38h177v1h-9v1h-19v-1h-34v1h-12v-1H77v1H55v-1H33v1H19z"/>
    <path fill="#bd6038" d="M12 44h6v1h-6zm23-1h4v1h-4zm5 3h6v1h-6zm10-4h7v1h-7zm26 3h4v1h-4zm19-2h6v1h-6zm11 2h4v1h-4zm27-3h4v1h-4zm13 4h3v1h-3zm18-3h6v1h-6zm30 1h5v1h-5z"/>
    <path fill="#56313d" d="M0 42h9v2h4v2h10v2H0zm216 0h-7v2h-9v2h-6v2h22z"/>
  </g>
  <g id="pxr-chest" transform="translate(134 26)">
    <path fill="#703339" d="M-2 12h20v1H-2zM0 11V2h2V0h12v1h2v1h1v10H0z"/>
    <path fill="#fa9b2c" d="M1 2h14v1h1v3H1zm0 5h15v4H1z"/><path fill="#fdd96b" d="M2 1h12v1H2zm-1 2h2v3H1zm12 0h2v3h-2zM1 7h2v4H1zm12 0h2v4h-2zM7 5h4v4H7z"/>
    <path fill="#ad482b" d="M4 3h8v2H4zm0 5h2v2H4zm7 0h1v2h-1zM8 6h2v2H8z"/><path fill="#fff4a6" d="M2 1h10v1H2zM1 3h1v2H1zm6 2h3v1H7z"/>
  </g>
  <g id="pxr-mili" transform="translate(81 10)">
    <path fill="#974536" d="M0 28h22v1H0z"/>
    <path fill="#743738" d="M5 26h2v-4h3v6H5zm9-3h3v3h2v2h-5z"/>
    <path fill="#ffad25" d="M6 26h2v-3h1v4H6zm9-3h1v3h2v1h-3z"/>
    <path fill="#85402b" d="M8 4h2V3h2V2h2V1h4v3h-1v2h2v2h2v3h1v8h-1v3h-2v2h-3v1H6v-1H4v-2H2v-3H1v-2H0v-4h1v-3h1V8h2V6h2V5h2z"/>
    <path fill="#f69a18" d="M9 5h2V4h2V3h2V2h2v2h-1v3h2v1h2v3h1v8h-1v2H3v-3H2v-7h1V9h2V7h2V6h2z"/>
    <path fill="#ffcf20" d="M9 5h3V4h2V3h2V2h1v2h-1v2h2v2h1v2h1v6h-2v2h-3v2H6v-2H3V9h2V7h2V6h2z"/>
    <path fill="#ffe769" d="M6 7h3V6h5v1h-4v1H7v1H5v3H4V9h1V8h1zm6-3h2V3h2v1h-2v1h-2z"/>
    <path fill="#f87c42" d="M6 13h4v3H6zm12 0h3v3h-3z"/>
    <path fill="#4c2933" d="M10 10h2v3h-2zm6 0h2v3h-2z"/><path fill="#fff9c8" d="M10 10h1v1h-1zm6 0h1v1h-1z"/>
    <path fill="#ce5125" d="M12 13h5v2h-1v1h-3v-1h-1z"/><path fill="#ff8a27" d="M13 12h3v1h1v1h-5v-1h1z"/>
    <path fill="#efba72" d="M2 17h2v2h3v1h3v-2h2v-1h1v1h2v2h2v-1h2v-2h2v3h-1v2h-2v1h-2v1H6v-1H4v-2H3v-2H2z"/>
    <path fill="#fffcdf" d="M3 18h2v1h2v2h3v-1h1v-2h2v1h1v1h2v1h2v-2h2v2h-1v1h-2v1H6v-1H4v-2H3z"/>
    <path fill="#fff" d="M4 19h2v1H4zm2 2h4v1H6zm5-2h2v2h-2z"/>
    <path fill="#df8114" d="M1 14h2v-1h3v1h1v2H6v2H5v1H2v-1H1z"/><path fill="#ffdc32" d="M1 14h4v-1h1v3H5v1H4v1H2v-1H1z"/><path fill="#fff38e" d="M2 14h3v1H2z"/>
  </g>
  <g id="pxr-fireflies">
    <use href="#pxr-spark" x="131" y="21"/><use href="#pxr-spark" x="145" y="17"/><use href="#pxr-spark" x="105" y="8"/><use href="#pxr-spark" x="65" y="21"/>
    <path fill="#fff5ab" d="M16 23h2v1h-2zm21 3h1v1h-1zm17 8h2v1h-2zm24-17h1v1h-1zm34 9h2v2h-2zm12-7h1v1h-1zm17 2h1v2h-1zm15-7h1v1h-1zm13 7h1v1h-1zm24-8h2v1h-2zm12 11h1v1h-1z"/>
  </g>
  </g>
</svg>`
const gameCover='data:image/svg+xml;charset=utf-8,'+encodeURIComponent(levelArt.replace('translate(81 10)','translate(99 10)'))
const projectName=tr('Mili 的奇妙冒险','Mili’s Adventure')
const fixFile=tr('重开修复.md','replay-fix.md')
const sources=[
 ['Claude','Claude Code','claudeCode',tr('游戏引擎开发','Game engine')],
 ['Codex','Codex','codexApp',tr('结算界面设计','Results screen')],
 ['Antigravity','Antigravity','antiApp',tr('剧本设计','Storyline')]
]
function sourceView([logo,name,shot,note],j){
 const picture=j===0?`<span class="ccFrame">${img(shot,name)}<span class="ccPane">${img(shot)}${img(shot)}</span></span>`:
 j===1?`${img(shot,name)}<div class="cxMini" aria-hidden="true"><b>${projectName}</b><img src="${gameCover}" alt=""><span>${tr('通关成功','Level clear')}</span><em>${tr('再来一局','Play again')}</em></div>`:
 `${pic('antiApp.png',name)}<div class="storyMini" aria-hidden="true"><b>${tr('第一幕 · 落日森林','Act I · Sunset Forest')}</b>${tr('天快黑了，Mili 在森林尽头发现了一只宝箱。','As dusk falls, Mili spots a chest at the edge of the forest.')}<b>${tr('第二幕 · 石门','Act II · The Gate')}</b>${tr('打开宝箱，找到通往下一关的钥匙。','Inside lies the key to the next level.')}</div>`
 return `<figure class="inputApp" style="--j:${j}">
 <figcaption>${ico(logo)}${name}</figcaption><div class="workspaceShot">${picture}</div>
 <div class="found">${note}</div></figure>`
}
function routes(vertical){
 const paths=vertical?['M16.67 0 C16.67 70 45 29 48 100','M50 0V100','M83.33 0 C83.33 70 55 29 52 100']:['M0 16.67 C69 16.67 23 47 100 49','M0 50H100','M0 83.33 C69 83.33 23 53 100 51']
 return `<svg class="routes ${vertical?'downFlow':'sideFlow'}" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">${paths.map((d,i)=>`<path d="${d}"/><path class="stream" pathLength="100" style="--j:${i}" d="${d}"/>`).join('')}</svg>`
}
const agencies=[
 ()=>`<div class="intake">
 <div class="inputs">${sources.map(sourceView).join('')}</div>
 ${routes(true)}${routes(false)}
 <div class="gatherStatus"><strong>Familiar</strong><span>${tr('正在汇总项目进度','Tracing progress')}</span><div class="meter"></div></div>
 </div>`,
 ()=>`<div class="brief">
 <div class="byline">${ico('icon')}<b>Familiar</b><span>${tr('任务文档','Project brief')}</span><small>${icon('CheckCheck')}${tr('已保存','Saved')}</small></div>
 <div class="cover"><img src="${gameCover}" alt=""><div><small>${tr('上次更新 · 一个月前','Last updated a month ago')}</small><h3>${projectName}</h3></div></div>
 <div class="briefBody">
 <div class="briefLine">${icon('CircleCheck')}<span>${tr('已完成','Done')}</span><b>${tr('游戏引擎、结算界面和剧本','Engine, results screen and story')}</b></div>
 <div class="briefLine">${icon('Search')}<span>${tr('卡在这里','Issue')}</span><b>${tr('点击「再来一局」没有反应','“Play again” doesn’t respond')}</b></div>
 <div class="briefLine">${icon('RotateCcw')}<span>${tr('修复目标','Goal')}</span><b>${tr('重置进度，回到关卡起点','Reset progress and restart the level')}</b></div>
 </div>
 <div class="briefFoot">${icon('FileText')}${fixFile} <span>${tr('交给','Send to')} ${ico('Codex')} Codex</span></div>
 </div>`,
 ()=>`<div class="cx">
 <div class="cxRail" aria-hidden="true"><div>${img('codexApp')}</div></div>
 <div class="thread">
 <div class="topic">${icon('PanelLeft')}<b>${projectName}</b><span class="cxTools">${img('codex')}</span></div>
 <div class="dialogue">
 <div class="request"><div class="speaker">${ico('icon')}<b>Familiar</b><time>10:17</time></div>
 <div class="instruction">${tr('请在副本里修好「再来一局」，保留原项目。','Fix “Play again” in a copy. Keep the original intact.')}<div>${icon('FileText')}${fixFile}</div></div></div>
 <div class="answer"><div class="speaker">${ico('Codex')}<b>Codex</b><time>10:19</time></div>
 <div class="cxReply">${tr('修好了。你先试玩，确认后再合并。','Fixed. Try it before merging the change.')}</div>
 <div class="artifact"><div>${icon('CodeXml')}mili-adventure.html <small>${tr('试玩版 · 待确认','Demo · For review')}</small></div>
 <div class="trial">${levelArt}<span class="round" aria-live="polite">${tr('第 1 局 · 通关','Round 1 · Clear')}</span>
 <button data-cmd="replay">${icon('RotateCcw')}${tr('再来一局','Play again')}</button></div></div></div>
 </div><div class="compose">${icon('Plus')}<span>${tr('发送后续消息','Send a follow-up')}</span>${icon('Mic')}<i class="sendMark">↑</i></div>
 </div></div>`
]
const phoneStatus=time=>`<div class="handStatus"><b>${time}</b><span></span><div>${icon('Wifi')}${icon('BatteryFull')}</div></div>`
const photos=['snap3','snap6','snap5','snap10','snap1','snap17','snap12','snap9','snap15','lamp','snap7','snap0','snap2','snap4','snap16','notes','snap11','snap8','snap13','snap14']
const gallery=()=>`<div class="hand gallery">${phoneStatus('18:30')}<div class="galleryBar"><b>${tr('照片','Photos')}</b>${icon('Search')}${icon('Ellipsis')}</div><div class="mosaic">${photos.map((photo,j)=>`<button aria-label="${photo==='lamp'?tr('查看台灯截图','View lamp screenshot'):tr('查看照片 ','View photo ')+(j+1)}" class="${photo==='lamp'?'sought':''}" data-cmd="photo${j}">${img(photo)}</button>`).join('')}</div><div class="albumFoot"><b>${tr('图库','Library')}</b><span>${tr('精选集','Albums')}</span>${icon('Search')}</div></div>`
const fWindow=(type,title)=>`<div class="win native ${type}">${type==='chatDesktop'?chrome('Familiar',title):chrome('Familiar','').replace('<small></small>', '<button data-cmd="fullFeed" class="showfeed">'+(en?"Feed ":title)+icon('Maximize2')+'</button>')}<div class="nativeView">${en?previewUI(type):img(type,'Familiar '+title+tr('界面',' view')) }${type==='chatDesktop'?`<button class="fullchat" aria-label="${tr('放大聊天记录','Enlarge chat')}" data-cmd="chat"></button>`:[1,2,0].map((n,j)=>`<button data-cmd="feed${n}" aria-pressed="${demo.feed===n}" class="nativeHit" style="--n:${j}" aria-label="${tr("查看","View ")}${feed[n][1]}"></button>`).join('')}</div></div>`
// Sample week in local time. Both screens draw from the same 19:30 screening.
const evening={day:6,saved:false}
const weekNames=[tr('一','Mo'),tr('二','Tu'),tr('三','We'),tr('四','Th'),tr('五','Fr'),tr('六','Sa'),tr('日','Su')]
const weekPlans=[
 [[0,60,tr('项目同步','Project sync'),'Users','iris'],[90,150,tr('健身房','Gym'),'Dumbbell','sky'],[210,300,tr('整理读书笔记','Reading notes'),'BookOpen','mint']],
 [[0,75,tr('设计评审','Design review'),'Laptop','iris'],[105,165,tr('买菜做饭','Groceries'),'ShoppingBag','sand'],[240,330,tr('练琴','Piano'),'Music2','sky']],
 [[30,90,tr('团队例会','Team meeting'),'Users','iris'],[135,225,tr('和朋友吃饭','Dinner out'),'Utensils','sand'],[300,360,tr('睡前阅读','Reading'),'BookOpen','sky']],
 [[0,90,tr('项目复盘','Project review'),'FileText','iris'],[120,180,tr('夜跑','Evening run'),'Footprints','sky'],[210,270,tr('和爸妈通话','Call parents'),'Phone','sand']],
 [[0,60,tr('整理周报','Weekly report'),'FileText','iris'],[90,180,tr('朋友聚餐','Dinner out'),'Utensils','sand'],[210,330,tr('现场音乐会','Concert'),'Music2','mint']],
 [[0,60,tr('河边骑行','Bike ride'),'Bike','mint'],[75,135,tr('采购食材','Groceries'),'ShoppingBag','sand'],[195,285,tr('整理旅行照片','Sort photos'),'Image','sky']],
 [[0,75,tr('公园散步','Park walk'),'Footprints','iris'],[105,150,tr('和家人吃晚饭','Family dinner'),'Utensils','sand'],[300,360,tr('睡前阅读','Reading'),'BookOpen','sky']]
]
const filmSlot=[150,274,tr('完美的日子','Perfect Days'),'Clapperboard','mint']
const hour=m=>String(17+Math.floor(m/60))+':'+String(m%60).padStart(2,'0')
const slotLabel=([start,end])=>hour(start)+' – '+hour(end)
const minutePosition=m=>100*m/360+'%'
function agendaEntry(slot){
 const [start,end,title,symbol,color]=slot,film=slot===filmSlot
 return `<div class="agendaEntry ${color} ${film?'featureFilm':''}" style="top:${minutePosition(start)};height:${minutePosition(end-start)}">
 <div class="entryLabel">${icon(symbol)}<b>${title}</b>${film?`<span>${demo.scheduled?icon('Check')+tr('已加入','Added'):tr('建议','Suggested')}</span>`:''}</div>
 <div class="entryHour">${slotLabel(slot)}</div>
 </div>`
}
function calendarView(){
 const selected=evening.day, sunday=selected===6
 const items=weekPlans[selected].slice()
 if(sunday)items.splice(2,0,filmSlot)
 return `<div class="win planner" aria-label="${tr('一周日历示例','Sample week')}">
 <div class="plannerBar"><i class="traffic"></i><strong>${tr('2026 年 12 月','Dec 2026')}</strong>
 <div class="calendarNav">
 <button data-cmd="prevDay" aria-label="${tr('前一天','Previous day')}" ${selected===0?'disabled':''}>${icon('ChevronLeft')}</button>
 <button data-cmd="today" aria-label="${tr('回到今天','Go to today')}">${tr('今天','Today')}</button>
 <button data-cmd="nextDay" aria-label="${tr('后一天','Next day')}" ${sunday?'disabled':''}>${icon('ChevronRight')}</button>
 </div></div>
 <div class="weekStrip">${weekNames.map((w,j)=>`<button data-cmd="day${j}" aria-label="${tr(`12 月 ${7+j} 日，周${w}`,`${w}, Dec ${7+j}`)}" aria-pressed="${selected===j}"><span>${w}</span><b>${7+j}</b><i aria-hidden="true">${weekPlans[j].map(slot=>`<em class="${slot[4]}"></em>`).join('')}${j===6&&demo.scheduled?'<em class="mint"></em>':''}</i></button>`).join('')}</div>
 <div class="agendaGrid">
 ${Array.from({length:7},(_,i)=>`<div class="hourLine" style="top:${minutePosition(i*60)}"><span>${hour(i*60)}</span></div>`).join('')}
 ${items.map(agendaEntry).join('')}
 ${sunday?'<div class="rightNow"><span>18:36</span></div>':''}
 </div></div>`
}
function filmDetail(){
 return `<div class="hand filmApp" aria-label="${tr('Familiar 观影推荐详情','Familiar movie suggestion')}">
 ${phoneStatus('18:36')}
 <div class="filmNav">
 <button data-cmd="backToFeed" aria-label="${tr('返回观影动态','Back to feed')}">${icon('ChevronLeft')}</button>
 <b>${tr('观影推荐','Movie pick')}</b><button data-cmd="bookmark" aria-pressed="${evening.saved}" aria-label="${evening.saved?tr('取消收藏电影','Unsave movie'):tr('收藏电影','Save movie')}">${icon('Bookmark')}</button>
 </div>
 <div class="filmBody">
 <div class="filmStill">${img('movie',tr('两人在傍晚的河边交谈','Two people talking by the river at dusk'))}</div>
 <h3>${tr('完美的日子','Perfect Days')}</h3>
 <div class="filmMeta"><span lang="en">${tr('Perfect Days','Drama')}</span><span>${tr('124 分钟','124 min')}</span></div>
 <div class="miliSays">${ico('icon')}<b>${tr('Familiar 推荐','Familiar’s pick')}</b><span>${evening.saved?tr('已收藏','Saved'):''}</span></div>
 <p>${tr('你喜欢的日常片，安静又细腻。','A quiet film, just your style.')}<br>${tr('看完还能休息 26 分钟再读书。','26 min left before reading.')}</p>
 <div class="filmStart" aria-live="polite">${filmTime()}</div>
 <button class="planMovie" data-cmd="calendar" aria-label="${demo.scheduled?tr('撤销添加','Undo'):tr('加入日程','Add to calendar')}">${icon(demo.scheduled?'RotateCcw':'CalendarPlus')}${demo.scheduled?tr('撤销添加','Undo'):tr('加入日程','Add to calendar')}</button>
 </div></div>`
}
function filmTime(){
 return `${icon(demo.scheduled?'CalendarCheck':'CalendarDays')}<span>${demo.scheduled?tr('已加入日程','Added'):tr('12月13日 周日','Sun, Dec 13')}</span><b>${slotLabel(filmSlot)}</b>`
}
const movieScene=()=>`<div class="moviePair ${demo.scheduled?'booked':''}">${calendarView()}${filmDetail()}</div>`

const alerts=[
 ()=>`${fWindow('chatDesktop',tr('主要聊天','Main chat'))}${gallery()}<div class="shortcut">${act(tr('查看动态','See updates'))}</div>`,
 ()=>{const [f,name,title,copy,why,a,b]=feed[demo.feed]
 return `${fWindow('feedDesktop',tr('动态','Feed'))}<div class="hand notification">${phoneStatus('18:35')}
 <div class="locktime">18:35</div><div class="lockdate">${tr('12 月 13 日　周日','Sunday, December 13')}</div>
 <div class="push"><div class="pushhead">${ico('icon')}<b>Familiar</b><small>${tr('现在','now')}</small></div>
 <button class="phonePeek" aria-label="${tr('打开手机动态','Open mobile feed')}" data-cmd="mobileFeed">${img(f,name,'pushpic')}<b>${title}</b></button><p>${copy}</p>
 ${act((demo.feed===2?demo.scheduled:demo.chosen[demo.feed])?b:a,'save')}</div></div>`},
 movieScene
]
const desk=()=>`<div class="worktop">${img('desk',tr('电脑、小主机和手机放在同一张书桌上','A laptop, mini PC, and phone on a desk'))}<svg class="links" viewBox="0 0 900 600" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
<path d="M380 231 Q485 166 478 322 M495 322 Q538 187 671 246" />
<path class="signal" d="M380 231 Q485 166 478 322 M495 322 Q538 187 671 246" />
<circle cx="380" cy="231" r="5"/><circle cx="487" cy="323" r="6"/><circle cx="671" cy="246" r="5"/></svg></div>`
const compute=[
 ()=>`<div class="connection"><div class="pulse"></div><div><b>${tr('已连接书房主机','Home PC connected')}</b><button class="model" data-cmd="model${1-demo.model}" title="${tr('切换模型来源','Switch model source')}">${demo.model?tr('外部 API · 发送至服务商','API · Sent to provider'):tr('本机模型 · Ollama','Local · Ollama')} ${icon('ChevronRight')}</button></div>${act(tr('整理访谈','Summarize'))}</div>`,
 ()=>{
 const {source,finding}=audioData[demo.track]
 return `<div class="recording"><div class="recHead">${ico('Voice')}<b>${tr('3 场访谈','3 interviews')}</b><small>${demo.model?tr('外部 API','API'):tr('本机处理','Local')} · ${tr('2 小时 14 分','2h 14m')}</small>${act(tr('手机查看','View on phone'))}</div>
 <div class="tracklist">${audioData.map(({picture,name,duration},i)=>`<button data-cmd="track${i}" aria-pressed="${demo.track===i}">${img(picture)}<span>${name}<small>${duration}</small></span></button>`).join('')}</div>
 <div class="transcript"><div class="bars">${spectrum(demo.track)}</div><div><small>${tr('访谈要点','Key finding')} · ${source}</small><p>${finding}</p></div></div></div>`
 },
 ()=>{
 const {name,duration,source,finding}=audioData[demo.track]
 return `<div class="phoneShell"><div class="status">15:59 <i></i>${icon('BatteryFull')}</div><div class="brandrow">${ico('icon')}Familiar</div><div class="phonebody">
 <small>${tr('来自书房主机','From your home PC')}</small><h3>${tr('算力产业访谈纪要','Expert interviews')}</h3>${img('meeting',tr('会议现场','Meeting room'),'featured')}
 <p>${name} · ${tr('访谈要点','Key finding')}</p><div class="ref">${demo.phone?`<b>${name}${tr('专家访谈',' interview')}</b><br>${tr('录音时长','Duration')} · ${duration}<br>${tr('出处','Source')} · ${source}`:finding}</div>${act(demo.phone?tr('返回纪要','Back to notes'):tr('查看出处','View source'),'source')}</div></div>`
 }
]
const scenes=[agencies,alerts,compute]
const moves=[[0,1,2],[3,0,4],[2,5,3]]
const apps=[['Familiar','Familiar','Codex'],['Familiar','Familiar',tr('日历','Calendar')],['Familiar',tr('语音备忘录','Voice Memos'),tr('备忘录','Notes')]]
const motionPref=matchMedia('(prefers-reduced-motion: reduce)')
const dock=['Finder','Safari','Photos','Notes','Reminders','Voice','Terminal']
const dockTools=['Claude','WorkBuddy','ZCode','Antigravity','Codex']
// Balance baked-in transparent margins without resizing the icon used in other views.
const dockItem=name=>`<span class="dockTile" data-app="${name}">${ico(name)}</span>`
const desktop=k=>`<div class="wall">${img('ridge','')}</div><div class="menubar"><svg viewBox="0 0 24 24" width="14" fill="currentColor">${platforms[0][3]}</svg><b></b><span>${tr('文件　 编辑　 显示　 窗口','File　 Edit　 View　 Window')}</span><i></i>${icon('Wifi')}${icon('Search')}<time></time></div>
 <div class="dock" aria-hidden="true">${[...dock,...(k===0?dockTools:['Claude']),'icon'].map(dockItem).join('')}</div>`


stories.forEach(({id,title,label,intro,steps},k)=>{
 const section=document.createElement('section')
 section.className='feature';section.id=id
 section.innerHTML=`<div class="copy"><h2>${title.replace('\n','<br>')}</h2><p>${intro}</p></div>
 <div class="display"><div class="theatre"><div class="stage" role="group" aria-label="${label}${tr('场景演示',' demo')}" tabindex="0">
 ${k===2?desk():desktop(k)}<div class="rooms">${scenes[k].map((v,j)=>`<div class="scene s${k}${j}">${v()}</div>`).join('')}</div>
 <div class="actor" aria-hidden="true"><div class="sprite"></div></div>
 </div><div class="controls"><div class="narrative" aria-live="polite">${steps.map(([i,name,desc])=>`<span><b>${name}</b>${desc?'<small>'+desc+'</small>':''}</span>`).join('')}</div><div class="row">
 <button aria-label="${tr('播放流程','Play demo')}" title="${tr('播放流程','Play demo')}" data-play>${icon('Play')}</button>
 <button aria-label="${tr('上一步','Previous step')}" data-move="-1">${icon('ChevronLeft')}</button><button aria-label="${tr('下一步','Next step')}" data-move="1">${icon('ChevronRight')}</button>
 <button aria-label="${tr('放大演示','Expand demo')}" title="${tr('放大演示','Expand demo')}" data-zoom>${icon('Maximize2')}</button></div></div></div></div>`
 $('#features').append(section)
 const stage=$('.stage',section),captions=all('.narrative>span',section),panes=all('.scene',stage),actor=$('.actor',stage),sprite=$('.sprite',actor),theatre=$('.theatre',section),holder=$('.display',section),play=$('[data-play]',section),zoom=$('[data-zoom]',section)
 let round=1
 let pos=0,playing=false,clock,arrival,seen=false
 const large=document.createElement('dialog');large.className='large';large.setAttribute('aria-label',title+tr('演示',' demo'));section.append(large)
 large.onclose=()=>{holder.append(theatre);holder.style.height='';nameButton(zoom,tr('放大演示','Expand demo'),'Maximize2');zoom.focus({preventScroll:true})}
 function nameButton(el,s,i){el.setAttribute('aria-label',s);el.title=s;el.innerHTML=icon(i)}
 function stop(){clearTimeout(clock);playing=false;nameButton(play,tr('播放流程','Play demo'),'Play')}
 function go(){
  playing=true;nameButton(play,tr('暂停流程','Pause demo'),'Pause')
  if(pos===2)render(0)
  function tick(){render(pos+1);if(pos===2)stop();else clock=setTimeout(tick,6800)}
  clock=setTimeout(tick,6800)
 }
 function setPose(n){sprite.style.backgroundPosition=((n%3)*50)+'% '+(n>=3?100:0)+'%'}
 function render(n,refresh=false){
  if(n<0||n>2)return
  let prior=pos;pos=n
  const animated=!motionPref.matches&&prior!==n
  stage.dataset.step=n;stage.dataset.flow=k
  const current=panes[n]
  if(k===1&&n===2&&prior!==2){evening.day=6;current.innerHTML=movieScene()}
  if(k===2&&n===2&&prior!==2){demo.phone=false;current.innerHTML=compute[2]()}
  if(refresh)current.innerHTML=scenes[k][n]()
  if((k===1||k===2)&&n===1&&!refresh)current.innerHTML=scenes[k][n]()
  panes.forEach((pane,j)=>{
    pane.inert=j!==n
    pane.setAttribute('aria-hidden',j!==n)
    pane.classList.toggle('active',n===j)
    pane.classList.toggle('past',j<n)
  })
  captions.forEach((b,j)=>b.setAttribute('aria-hidden',j!==pos))
  stage.setAttribute('aria-label',label+tr(' · 场景示例 · ',' · Demo · ')+steps[pos][1])
  all('[data-move]',theatre).forEach((b,i)=>b.disabled=i?pos===2:pos===0)
  if(k!==2) $('.menubar b',stage).textContent=apps[k][pos]
  if(k!==2) $('time',stage).textContent=[['10:16','10:17','10:19'],['18:30','18:35','18:36'],['14:26','14:30','14:32']][k][pos]
  clearTimeout(arrival)
  if(animated){
    setPose(k===1?3:1)
    sprite.animate([{transform:'translateY(0)'},{transform:'translateY(-9px) rotate(-6deg)',offset:.3},{transform:'translateY(0) rotate(3deg)',offset:.6},{transform:'translateY(-5px)',offset:.78},{transform:'none'}],{duration:690})
    arrival=setTimeout(()=>setPose(moves[k][pos]),460)
  } else setPose(moves[k][pos])
 }
 const requestedStep=location.hash==='#'+id?new URLSearchParams(location.search).get('step'):null
 seen=['0','1','2'].includes(requestedStep)
 render(seen?Number(requestedStep):0)
 new IntersectionObserver(([e])=>{
  if(large.open)return
  if(e.intersectionRatio>=.65&&!seen&&!motionPref.matches&&!document.hidden){seen=true;go()}
  else if(!e.isIntersecting)stop()
 },{threshold:[0,.65]}).observe(holder)
 document.addEventListener('visibilitychange',()=>{if(document.hidden)stop()})
 section.addEventListener('focusin',e=>{if(e.target.matches(':focus-visible')&&e.target!==play){seen=true;stop()}})
 section.onclick=e=>{
  const b=e.target.closest('button');if(!b)return
  seen=true;let {move,cmd}=b.dataset
  if(b===play)return playing?stop():go()
  if(b===zoom){
   stop();if(large.open)return large.close()
   holder.style.height=holder.offsetHeight+'px';large.append(theatre);large.showModal();nameButton(zoom,tr('退出放大','Exit expanded view'),'Minimize2');zoom.focus();return
  }
  stop()
  if(move)return render(pos+Number(move))
  if(!cmd)return
  const keyboard=e.detail===0
  if(cmd==='replay'){
   const trial=b.closest('.trial'),status=$('.round',trial)
   if(trial.classList.contains('running'))return
   // Pan only within the cropped part of the 216 × 48 scene.
   const pan=Math.min(42,Math.max(0,108-24*trial.clientWidth/trial.clientHeight))
   trial.style.setProperty('--pan',pan+'px')
   round++
   status.textContent=tr(`第 ${round} 局 · 出发`,`Round ${round} · Go!`)
   b.setAttribute('aria-disabled','true')
   trial.classList.add('running')
   setTimeout(()=>{
    trial.classList.remove('running')
    status.textContent=tr(`第 ${round} 局 · 通关`,`Round ${round} · Clear`)
    b.removeAttribute('aria-disabled')
   },motionPref.matches?550:2350)
   return
  }
  if(cmd==='backToFeed'){
   demo.feed=2
   render(1)
   if(keyboard)$('[data-cmd="save"]',panes[1]).focus({preventScroll:true})
   return
  }
  if(cmd==='calendar'||cmd==='bookmark'||cmd==='today'||cmd==='prevDay'||cmd==='nextDay'||/^day[0-6]$/.test(cmd)){
   const scene=panes[2]
   if(cmd==='bookmark'){
    evening.saved=!evening.saved
    b.setAttribute('aria-pressed',String(evening.saved))
    b.setAttribute('aria-label',evening.saved?tr('取消收藏电影','Unsave movie'):tr('收藏电影','Save movie'))
    $('.miliSays span',scene).textContent=evening.saved?tr('已收藏','Saved'):''
    return
   }
   if(cmd==='calendar'){
    evening.day=6
    demo.scheduled=!demo.scheduled
    $('.moviePair',scene).classList.toggle('booked',demo.scheduled)
    $('.filmStart',scene).innerHTML=filmTime()
    const label=demo.scheduled?tr('撤销添加','Undo'):tr('加入日程','Add to calendar')
    b.setAttribute('aria-label',label)
    b.innerHTML=icon(demo.scheduled?'RotateCcw':'CalendarPlus')+label
   }else{
    const offset=cmd==='prevDay'?-1:1
    evening.day=cmd==='today'?6:cmd.startsWith('day')?Number(cmd[3]):Math.max(0,Math.min(6,evening.day+offset))
   }
   $('.planner',scene).outerHTML=calendarView()
   if(!motionPref.matches&&cmd==='calendar'){
    $('.featureFilm',scene).animate([{transform:'translateY(-3px)',opacity:.4},{transform:'none',opacity:1}],{duration:350})
   }
   if(keyboard){
    const target=$('[data-cmd="'+cmd+'"]:not(:disabled)',scene)||$('.weekStrip [aria-pressed=true]',scene)
    target.focus({preventScroll:true})
   }
   return
  }
  if(cmd==='fullFeed')return show(tr('Familiar · 动态','Familiar · Feed'),en?previewUI('feedDesktop'):img('feedDesktop',tr('桌面端动态示例','Desktop feed'),'sceneDetail'))
  if(cmd==='mobileFeed')return show(tr('Familiar · 手机动态','Familiar · Mobile feed'),en?previewUI('feedPhone'):img('feedPhone',tr('手机端动态示例','Mobile feed'),'fullfeed'))
  if(cmd==='chat')return show(tr('Familiar · 主要聊天','Familiar · Main chat'),en?previewUI('chatDesktop'):img('chatDesktop',tr('主要聊天记录','Chat history'),'sceneDetail'))
  if(cmd.startsWith('photo')){
    const id=photos[Number(cmd.slice(5))]
    show(id==='lamp'?tr('米家台灯 1S · ¥179','Mi Desk Lamp 1S · ¥179'):tr('照片','Photos'),img(id,tr('相册照片','Photo'),'sceneDetail')+(id==='lamp'?'<button class="primary dark" id="matchPrice">'+tr('查看降价提醒','View price drop')+'</button>':''))
    if(id==='lamp')$('#matchPrice',modal).onclick=()=>{demo.feed=1;popup.close();render(1)}
    return
  }
  if(cmd==='forward'||cmd==='save'&&demo.feed===2)render(pos+1)
  else{
   if(cmd.startsWith('feed'))demo.feed=+cmd.slice(-1)
   if(cmd.startsWith('track'))demo.track=+cmd.slice(-1)
   if(cmd==='save')demo.chosen[demo.feed]=!demo.chosen[demo.feed]
   if(cmd.startsWith('model'))demo.model=+cmd.slice(-1)
   if(cmd==='source')demo.phone=!demo.phone
   render(pos,true)
   if(!motionPref.matches)sprite.animate([{transform:'none'},{transform:'translateY(-7px) rotate(5deg)'},{transform:'none'}],{duration:430})
  }
  if(keyboard)($('[data-cmd="'+cmd+'"]',panes[pos])||stage).focus({preventScroll:true})
 }
 section.onkeydown=e=>{if(['ArrowLeft','ArrowRight'].includes(e.key)){e.preventDefault();stop();render(pos+(e.key==='ArrowLeft'?-1:1))}}
 let down,drag=0
 const rooms=$('.rooms',stage)
 function cancel(){down=null;drag=0;rooms.style.translate='';rooms.style.transition=''}
 stage.addEventListener('pointerdown',e=>{if(k!==0&&e.isPrimary){seen=true;stop()}if(!e.target.closest('button')&&e.isPrimary){down=[e.clientX,e.clientY];stage.setPointerCapture(e.pointerId)}})
 stage.onpointercancel=cancel
 stage.onpointermove=e=>{
   if(!down||motionPref.matches)return
   drag=e.clientX-down[0]
   if(Math.abs(drag)>8){if(k===0){seen=true;stop()}rooms.style.transition='none';rooms.style.translate=Math.max(-65,Math.min(65,drag*.4))+'px 0'}
 }
 stage.onpointerup=e=>{if(!down)return;let dx=e.clientX-down[0],dy=e.clientY-down[1];cancel();if(Math.abs(dx)>35&&Math.abs(dx)>Math.abs(dy)*1.25){stop();render(pos+(dx<0?1:-1))}}
 let last=0
 stage.addEventListener('wheel',e=>{if(Math.abs(e.deltaX)>Math.abs(e.deltaY)&&Math.abs(e.deltaX)>5){let now=Date.now();if(now-last>400){seen=true;stop();render(pos+Math.sign(e.deltaX))}last=now}},{passive:true})
})

function scrollState(){
 $('header').classList.toggle('stuck',scrollY>10)
}
window.addEventListener('scroll',scrollState,{passive:true});scrollState()
if(stories.some(({id})=>'#'+id===location.hash))$(location.hash).scrollIntoView({behavior:'instant'})

mountDownloads()
function initGuides(){
 const title=document.title, guides=all('.guide,#download'), home=$('.docHome')
 let active
 function navigate(){
  const target=document.getElementById(location.hash.slice(1))
  const download=target?.closest('#download')
  const guide=download||guides.find(el=>el===target)
  if(guide&&popup.open)popup.close()
  if(!guide&&!active)return
  document.body.classList.toggle('reading',!!guide)
  document.body.classList.toggle('downloading',!!download)
  if(download)alternate()
  guides.forEach(el=>el.hidden=el!==guide)
  document.title=download?$('h1',download).textContent:guide?$('h1',guide).textContent+' · Familiar':title
  home.textContent=guide?.lang==='en'?'Back to home':'返回首页'
  active=guide
  if(guide){
   if(download&&target!==download){
    if(target.tagName==='DETAILS')target.open=true
    target.scrollIntoView({behavior:'instant',block:'start'})
    const focusTarget=target.querySelector('summary')||target
    focusTarget.focus({preventScroll:true})
    return
   }
   window.scrollTo({top:0,behavior:'instant'})
   guide.focus({preventScroll:true})
  }else if(location.hash==='#home'){
   window.scrollTo({top:0,behavior:'instant'})
  }else if(location.hash){
   document.getElementById(location.hash.slice(1))?.scrollIntoView({behavior:'instant'})
  }
 }
 window.addEventListener('hashchange',navigate)
 navigate()
}
initGuides()
