// 干什么：首次分流页（components/FirstOpen.tsx）的 1 + N（Agent Computer）首屏（WP-2 任务 2.1 / 2.2，修 D2 D3 D6）：
//   1) 标题「设置你的 Agent Computer」+ 一句人话同位语；
//   2) **零常驻输入框**：主按钮「将这台电脑设为我的 Agent Computer」、次按钮「连接我已有的 Agent Computer」（点开才出唯一那个「粘贴加入链接」框）、
//      底部弱化入口「部署到远程 / 云端主机 ›」；
//   3) 挂载时读剪贴板里的算力链接（壳：clipboard.share_code，再有 share.check）→ 亮欢迎卡 + 主按钮切成「安装并自动接上算力」（D3）；
//   4) 误粘算力链接 / sk-… API Key → 弹窗一键转本机装（D6）；
//   5) 浏览器带算力链接点下载：先把算力链接写进系统剪贴板再说（D2），官网 s.html 同一套；
//   6) 术语与 D6 残留：设备加入码就叫「加入码」（docs/design/glossary.md §7 的推荐写法，禁用词见那张表），
//      中英两份都不写 Mac/Linux 那种写法。被禁的写法在下面用拼接常量比对，别在测试里写死。
// 怎么跑（web/ 下）：bash test/run_all.sh firstOpen
// 需要：web/node_modules；服务端渲染，不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { FirstOpen, finishShellFirstOpen, joinHelp, OwnMachineRunner, OwnMachineSetup, OwnMachineSetupView, agentDeployPrompt, clipStateOf, computeWelcomeLine, installComputeCode, copyAgentDeployPrompt, looksLikeApiKey, stashForShell, type OwnPhase } from '../src/components/FirstOpen'
import { installCommand, join } from '../src/lib/ownMachine'
import { en } from '../src/i18n/en'
import { dismissCode, isDismissed } from '../src/lib/shareCode'

/** node 的 navigator.userAgent 只有 getter：整块换掉一个可写的替身，渲染完再换回来 */
const realNavigator = (globalThis as any).navigator
const render = (ua: string) => {
  Object.defineProperty(globalThis, 'navigator', { value: { ...realNavigator, userAgent: ua }, configurable: true, writable: true })
  try { return renderToStaticMarkup(h(FirstOpen, { onDone: () => {} })) } finally {
    Object.defineProperty(globalThis, 'navigator', { value: realNavigator, configurable: true, writable: true })
  }
}
const textOf = (html: string) => html.replace(/<[^>]*>/g, '')
/** glossary §7 的禁用写法自己拼出来：全局 rg 检查会连测试文件一起扫，写死就等于自己把自己判红 */
const MAC_LINUX = 'Mac' + ' / ' + 'Linux'
const BANNED_JOIN_WORDS = ['配对' + '码', '接入' + '码']
/** 推荐的写法（glossary §7 第 7 条）：设备加入码 */
const JOIN_CODE = '加入' + '码'
const src = () => readFileSync('src/components/FirstOpen.tsx', 'utf8')

test('桌面首屏：1+N 标题 + 一句人话同位语，零常驻输入框（主按钮 / 次按钮 / 底部弱化入口）', () => {
  const html = render('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15')
  const text = textOf(html)
  assert.ok(text.includes('设置你的 Agent Computer'), '标题按 1+N 说人话')
  assert.ok(text.includes('Agent Computer 是 24 小时不间断为你服务的电脑，它帮你运行所有助手服务，并且替你管理各端的设备。'), '首次出现配完整的人话同位语')
  assert.doesNotMatch(text, /Agent 服务/)
  assert.ok(text.includes('将这台电脑设为我的 Agent Computer'), '主按钮：把「1」定在这台电脑上')
  assert.ok(text.includes('在哪里获取加入链接？'))
  assert.equal(en['在哪里获取加入链接？'], 'Where do I get a join link?')
  assert.equal(en['设置你的 Agent Computer'], 'Set up your Agent Computer')
  assert.equal(en['将这台电脑设为我的 Agent Computer'], 'Make this computer my Agent Computer')
  assert.equal(en['连接我已有的 Agent Computer'], 'Connect my existing Agent Computer')
  assert.ok(text.includes('连接我已有的 Agent Computer'), '次按钮：连已有的那台「1」')
  assert.ok(text.includes('部署到远程 / 云端主机'), '底部弱化入口：部署到远程 / 云端主机')
  assert.ok(!html.includes('<input'), '零常驻输入框：一进来一个输入框都不画（点开次按钮才出）')
  assert.ok(!text.includes('扫码加入'), '桌面不是手机：不给扫码主按钮')
  assert.ok(!text.includes('相册'), '相册只在扫码取景层里，不在首屏')
})

test('Mac 首帧按已过滤的口令一次画出欢迎卡和安装按钮，空剪贴板和已处理口令保持普通首屏', () => {
  const g = globalThis as any
  const { webkit, __PAM_NATIVE__ } = g
  const seen = localStorage.getItem('pam.share.seen')
  const code = 'FAMILIAR-7KQ2-7KQ2-7KQ2-7KQ2'
  const firstPaint = (clipboard: string | null, pending: string | null = null) => {
    g.__PAM_NATIVE__ = { platform: 'macos', group: false, firstOpen: true, session: null, session_pending: false,
      capabilities: ['local_core'], first_open_clipboard_code: clipboard, pending_share_code: pending }
    return textOf(render('Macintosh'))
  }
  try {
    g.webkit = { messageHandlers: { pam: { postMessage() {} } } }
    localStorage.removeItem('pam.share.seen')
    const plain = firstPaint(null)
    assert.match(plain, /将这台电脑设为我的 Agent Computer/)
    assert.doesNotMatch(plain, /剪贴板里有一条算力链接|安装并自动接上算力|Mac 版/)
    assert.equal(firstPaint(null, code), plain, '深链暂存不冒充剪贴板')
    const linked = firstPaint(code)
    assert.match(linked, /剪贴板里有一条算力链接/)
    assert.match(linked, /安装并自动接上算力/)
    assert.doesNotMatch(linked, /将这台电脑设为我的 Agent Computer/)
    for (const invalid of ['null', '{}', '"string"', '42']) {
      localStorage.setItem('pam.share.seen', invalid)
      assert.equal(firstPaint(code), linked, '损坏的已处理列表不能阻止首屏渲染')
    }
    localStorage.setItem('pam.share.seen', JSON.stringify([null, false, {}, 'other', code]))
    assert.equal(isDismissed(code), true)
    dismissCode(code)
    assert.deepEqual(JSON.parse(localStorage.getItem('pam.share.seen')!), [code, 'other'])
    localStorage.setItem('pam.share.seen', JSON.stringify([code]))
    assert.equal(firstPaint(code), plain)
  } finally {
    if (seen === null) localStorage.removeItem('pam.share.seen')
    else localStorage.setItem('pam.share.seen', seen)
    Object.assign(g, { webkit, __PAM_NATIVE__ })
  }
})

test('确认粘贴 B 后，首帧 A 和迟到的剪贴板检查均不能改写交给壳的口令', async () => {
  const g = globalThis as any
  const { webkit, __PAM_NATIVE__ } = g
  const a = 'FAMILIAR-7KQ2-7KQ2-7KQ2-7KQ2', b = 'FAMILIAR-R3WB-R3WB-R3WB-R3WB'
  const clip = { code: a, state: 'unknown', label: '' } as const
  const writes: string[] = []
  try {
    g.__PAM_NATIVE__ = { platform: 'macos', firstOpen: true, capabilities: ['local_core', 'share_code'] }
    g.webkit = { messageHandlers: { pam: { postMessage(m: any) { if (m.type === 'share.pending.set') writes.push(m.code) } } } }
    assert.equal(installComputeCode('', clip), a)
    const late = Promise.resolve({ ...clip, state: 'online' as const })
    assert.equal(stashForShell(installComputeCode(b, clip)), true)
    assert.equal(installComputeCode(b, await late), b)
    assert.equal(installComputeCode(b, { ...clip, state: 'invalid' }), b)
    assert.equal(installComputeCode('', { ...clip, state: 'invalid' }), '')
    assert.deepEqual(writes, [b])
    const s = src()
    assert.match(s, /savePendingCode\(code\)\s+setChosenCode\(code\)/)
    assert.doesNotMatch(s.slice(s.indexOf('const keepCompute'), s.indexOf('const copyForApp')), /stashForShell/)
    assert.match(s, /const installCode = installComputeCode\(chosenCode, clip\)/)
    assert.match(s, /r.interrupted && !resumeTried.current.*void install\(\)/)
  } finally { Object.assign(g, { webkit, __PAM_NATIVE__ }) }
})

test('桌面壳不带本机 Core 时可以连接已有主机，不出现扫码或安装本机按钮', () => {
  const g = globalThis as any
  const { webkit, __PAM_NATIVE__ } = g
  try {
    g.webkit = { messageHandlers: { pam: { postMessage() {} } } }
    for (const platform of ['macos', 'windows', 'linux']) {
      g.__PAM_NATIVE__ = { platform, firstOpen: true, capabilities: [] }
      const text = textOf(render('Mozilla/5.0 (X11; Linux x86_64)'))
      assert.match(text, /连接我已有的 Agent Computer/)
      assert.doesNotMatch(text, /扫码加入|将这台电脑设为我的 Agent Computer/)
    }
  } finally { Object.assign(g, { webkit, __PAM_NATIVE__ }) }
})

test('壳拒绝完成首启时能重试，桥无响应也能退出，重试不重复兑换', async () => {
  const g = globalThis as any
  const { webkit, __PAM_NATIVE__ } = g
  const sent: string[] = []
  let reply: () => Promise<unknown> = async () => ({ ok: false, error: 'no_session' })
  try {
    g.__PAM_NATIVE__ = { platform: 'windows', firstOpen: true }
    g.webkit = { messageHandlers: { pam: { postMessage(m: { type: string }) { sent.push(m.type); return reply() } } } }
    await new Promise<void>((failed) => finishShellFirstOpen(failed))
    reply = async () => ({ ok: true })
    const cancel = finishShellFirstOpen(() => assert.fail('换页后旧回调不应再显示错误'))
    cancel()
    reply = () => new Promise(() => {})
    await new Promise<void>((failed) => finishShellFirstOpen(failed, 5))
    assert.deepEqual(sent, ['firstopen.done', 'firstopen.done', 'firstopen.done'])
  } finally { Object.assign(g, { webkit, __PAM_NATIVE__ }) }
})

test('桌面与手机展开粘贴框后只指向可见输入框，保留加入链接的生成路径和有效期', () => {
  assert.match(joinHelp(false), /点「连接我已有的 Agent Computer」粘贴进来/)
  assert.equal(joinHelp(true), '已经有 Familiar 了？在它的 设置 › 设备 › 添加手机或电脑 里生成一条加入链接（有效期最长 24 小时，只能用一次），粘贴到上面。')
  assert.doesNotMatch(joinHelp(true), /连接我已有的 Agent Computer|终端|服务器/)
  assert.match(src(), /joinHelp\(joinOpen \|\| pasteOpen\)/)
  assert.match(textOf(render('Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)')), /在哪里找到二维码？在电脑的 Familiar 里打开 设置 › 设备 › 添加手机或电脑/)
})

test('手机首屏：只有 [扫码加入] + 一行「粘贴加入链接」，同样零常驻输入框', () => {
  const html = render('Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15')
  const text = textOf(html)
  assert.ok(text.includes('扫码加入'), '手机 L1 主按钮是「扫码加入」')
  assert.ok(text.includes('粘贴加入链接'), '保留一行轻量粘贴入口')
  assert.ok(!html.includes('<input'), '手机上首屏也不摆输入框（点开那行才出）')
  const s = src()
  assert.match(s, /const \[pasteOpen, setPasteOpen\] = useState\(false\)/, '粘贴框默认收起（桌面 / 手机都是）')
  assert.match(s, /const \[joinOpen, setJoinOpen\] = useState\(false\)/, '桌面的次按钮同样是点开才出框')
  assert.match(s, /setJoinOpen\(true\)/, '次按钮点开框')
  assert.match(s, /setPasteOpen\(true\)/, '手机那行 / 取景层要粘贴，展开的是同一个框')
})

test('D3：挂载时调壳的 clipboard.share_code（+ share.check），亮欢迎卡并把主按钮切成「安装并自动接上算力」', () => {
  const s = src()
  assert.match(s, /readClipboardCode\(\)/, '剪贴板识别复用 lib/shareCode 的既有入口（它走 nativeCall clipboard.share_code）')
  assert.match(s, /\{ type: 'share\.check', code \}/, '再有分享通道时问一次 share.check（署名 / 分享人是否在线）')
  assert.match(s, /setClip\(\{ code, label/, '识别到就亮欢迎卡')
  assert.match(s, /t\('剪贴板里有一条算力链接（\{0\}）', shortCode\(compute\.code\)\)/, '欢迎卡写明是哪条算力链接')
  assert.match(s, /const setupLabel = installCode \? t\('在这台电脑上安装并自动接上算力'\)/, '主按钮随剪贴板切换（只看能用的码）')
  assert.match(s, /<RunHere autoStart=\{startHere\} computeCode=\{installCode\} \/>/, '壳里带本机核：主按钮由 RunHere 画，装完自动接上算力')
  assert.match(s, /const idle = computeCode \? t\('安装并自动接上算力'\) : t\('将这台电脑设为我的 Agent Computer'\)/, 'RunHere 里同一套切换')
  const mountEffect = (s.match(/useEffect\(\(\) => \{\n\s+if \(phone\) return[\s\S]*?\n  \}, \[phone\]\)/) || [''])[0]
  assert.ok(mountEffect, '挂载时的识别是一段独立 effect（只跑一次，[phone] 变了重来）')
  assert.ok(!mountEffect.includes('share.pending.set'), '识别阶段不写任何暂存（只显示，不动状态）')
})

test('D3 欢迎卡文案（纯函数）：有署名说「来自 X 的算力」，再说状态；没预检 / 没问到就不谈在线状态', () => {
  assert.equal(computeWelcomeLine(null), '')
  assert.equal(computeWelcomeLine({ code: 'c', label: '', state: 'offline' }), '分享人现在不在线，TA 一上线就能用')
  assert.equal(computeWelcomeLine({ code: 'c', label: '老王', state: 'online' }), '来自 老王 的算力 · 分享人在线')
  assert.equal(computeWelcomeLine({ code: 'c', label: '老王', state: 'unknown' }), '来自 老王 的算力')
  assert.equal(computeWelcomeLine({ code: 'c', label: '老王', state: 'invalid' }), '这条算力链接已经不能用了：对方撤销或过期了，请让对方重新生成一条。')
})

test('P1 复审 3 + B09-002：share.check 的回包——确切失效码才是「码不能用」，network / clock / later 是「这次没验成」，null / skipped 是「不知道」', () => {
  assert.equal(clipStateOf(null), 'unknown', '普通浏览器没有这项能力 / 没问到：不知道')
  assert.equal(clipStateOf(undefined), 'unknown')
  assert.equal(clipStateOf({ ok: true, label: '老王', ownerOnline: true }), 'online')
  assert.equal(clipStateOf({ ok: true, label: '老王', ownerOnline: false }), 'offline')
  assert.equal(clipStateOf({ ok: true, skipped: true }), 'unknown', '通道没预检（旧版）：不知道，不臆测')
  assert.equal(clipStateOf({ ok: false, kind: 'expired' }), 'invalid', '过期 / 撤销 / 被踢 / 额度用完：这条码不能用了')
  assert.equal(clipStateOf({ ok: false, kind: 'invalid' }), 'invalid')
  // B09-002：通道没给出确切结论的三种（连不上通道 / 本机时间不准 / 太频繁）不是「这条码失效」，
  // 否则本地网络抖一下就把人挡在安装外面——判 'unchecked'，既不显示在线状态，也不拦住安装
  for (const kind of ['network', 'clock', 'later']) assert.equal(clipStateOf({ ok: false, kind }), 'unchecked', `${kind} 不是确切失效`)
  assert.equal(clipStateOf({ ok: false }), 'unchecked', '连 kind 都没给：不当成失效')
  assert.equal(computeWelcomeLine({ code: 'c', label: '老王', state: 'unchecked' }), '来自 老王 的算力', '没验成：只说署名，不谈在线状态也不说失效')
  // 无效不进欢迎卡主路径：主按钮不切「自动接上算力」，只把原因说清
  const s = src()
  assert.match(s, /const compute = clip && clip.state !== 'invalid' \? clip : null/, '无效码不参与主路径')
  assert.match(s, /!phone && !chosenCode && clip\?\.state === 'invalid' && \(/, '无效码单独一句提示')
  assert.match(s, /const setupLabel = installCode \? t\('在这台电脑上安装并自动接上算力'\)/, '主按钮只看能用的码')
})

test('B09-002：手动粘贴的算力链接先预检（share.check），失效就地说明、不触安装；预检没验成照常往下走', () => {
  const s = src()
  // 手动提交的两条路（JoinBox / PasteAny）都先问一次分享通道，判定复用 clipStateOf 的同一套口径
  assert.match(s, /const clipDeadText = async \(code: string\): Promise<string> => \{\n\s+const ck = await nativeCall<ShareCheckReply>\(\{ type: 'share\.check', code \}\)\n\s+return clipStateOf\(ck\) === 'invalid' \? deadClipText\(\) : ''\n\}/,
    '预检只认确切失效：只有 clipStateOf 判 invalid 才当失效')
  assert.equal((s.match(/const dead = await clipDeadText\(p\.code\)/g) || []).length, 2, 'JoinBox 与 PasteAny 两处手动提交都预检')
  // 失效就地提示、原地不动：不 onMisuse（不进安装弹窗）、不暂存、不复制、不 onCompute
  assert.match(s, /if \(dead\) \{ setMsg\(dead\); setRetry\(''\); return \} \/\/ 失效就地说明，不触安装（B09-002）/, 'JoinBox：失效只留一句，不进安装分支')
  assert.match(s, /if \(dead\) \{ setErr\(null\); setRetry\(''\); setMsg\(dead\); return \} \/\/ 失效就地说明：不暂存、不复制、不开始安装（B09-002）/, 'PasteAny：失效时连 rememberFrom / savePendingCode 都不走')
  const paste = (s.match(/if \(p\.kind === 'share'\) \{\n\s+if \(phone\)[\s\S]*?\n {4}\}/) || [''])[0]
  assert.ok(paste, 'PasteAny 的 share 分支')
  assert.ok(paste.indexOf('clipDeadText') < paste.indexOf('savePendingCode'), '预检排在暂存之前')
  assert.ok(paste.indexOf('clipDeadText') < paste.indexOf('onCompute'), '预检排在开始安装之前')
})

test('P1 复审 1：手机粘算力链接只提示、不暂存不复制不装（手机不消费算力）', () => {
  const s = src()
  assert.match(s, /const onMisuse = \(m: EntryMisuse\) => \{\n\s+if \(!phone\) \{ setNotice\(''\); setMisuse\(m\); return \}/, '桌面才进纠偏弹窗')
  assert.match(s, /setNotice\(m\.kind === 'share'/, '手机只给一句提示')
  assert.ok(s.includes("t('这是算力链接，请在电脑上打开 Familiar 后再用。')"), '复用既有的那句（手机不消费）')
  assert.match(s, /const keepCompute = \(code: string, text\?: string\) => \{\n\s+if \(phone\) return/, '暂存这条路对手机直接关掉')
  assert.match(s, /const installWithCompute = \(m: EntryMisuse\) => \{\n\s+setMisuse\(null\)\n\s+if \(phone\) return/, '装 Familiar 那条路对手机也关掉（兜底）')
})

test('P1-a：点「安装并自动接上算力」先把识别到的码写进壳那份暂存（share.pending.set），装完换到 Core 源也读得到', () => {
  const s = src()
  assert.equal(stashForShell(null), false, '没有码就什么都不发')
  assert.equal(stashForShell(''), false)
  assert.equal(stashForShell('FAMILIAR-XXXX-XXXX-XXXX-XXXX'), true, '有码就走壳通道（node 里 nativeCall 回 null，不抛）')
  assert.match(s, /export function stashForShell\(code: string \| null \| undefined\): boolean \{[\s\S]{0,160}nativeCall\(\{ type: 'share\.pending\.set', code \}\)/, '写的是既有那条壳暂存 IPC')
  const runHere = (s.match(/function RunHere\(\{[\s\S]*?\n\}\n/) || [''])[0]
  assert.ok(runHere.includes('stashForShell(computeCode)'), 'RunHere 的安装按钮先把码交给壳')
  assert.match(runHere, /const run = async \(\) => \{\n\s+stashForShell\(computeCode\)/, '在 localcore.install 之前')
  assert.match(runHere, /addEventListener|localcore\.install/, '装本身还是那条既有 IPC')
  assert.match(s, /<RunHere autoStart=\{startHere\} computeCode=\{installCode\} \/>/, '页面把最终选中的口令交给安装按钮')
})

test('D6：误粘算力链接 / sk-… API Key 都在弹窗里纠偏，一键转本机装（不在框下留一句看不出所以然的话）', () => {
  const s = src()
  assert.ok(looksLikeApiKey('sk-ant-api03-abcdefgh'), 'sk-ant-… 认成 API Key')
  assert.ok(looksLikeApiKey('sk-proj-1234567890'), 'sk-proj-… 认成 API Key')
  assert.ok(!looksLikeApiKey('familiar://join#abc'), '加入链接不是 API Key')
  assert.ok(!looksLikeApiKey('https://familiar.yoliyoli.uk/s#FAMILIAR-7KQ2-7KQ2-7KQ2-7KQ2'), '算力链接不是 API Key')
  assert.match(s, /if \(dead\) \{ setMsg\(dead\); setRetry\(''\); return \} \/\/ 失效就地说明，不触安装（B09-002）\n\s+setMsg\(''\); onMisuse\(\{ kind: 'share', code: p\.code, text: raw \}\); return/, '算力链接先预检 → 通过才进弹窗（B09-002）')
  assert.match(s, /if \(looksLikeApiKey\(raw\)\) \{ setErr\(null\); setMsg\(''\); onMisuse\(\{ kind: 'key' \}\); return \}/, 'API Key → 弹窗')
  assert.match(s, /title=\{misuse\.kind === 'share' \? t\('这是一条算力链接'\) : t\('这是一个 API Key'\)\}/, '弹窗标题分清两种误用')
  assert.match(s, /t\('这个入口只能填加入链接。要使用算力链接，请先点击「将这台电脑设为我的 Agent Computer」完成本机配置，再使用这条算力链接。'\)/, '算力链接：引导先点击主按钮配置本机，再使用算力链接')
  assert.match(s, /misuse\.kind === 'share' \? t\('将这台电脑设为我的 Agent Computer'\) : t\('在这台电脑上装 Familiar'\)/, '算力链接：弹窗主按钮与首屏主按钮同名')
  assert.match(s, /onClick=\{\(\) => installWithCompute\(misuse\)\}/, '点主按钮仍走 installWithCompute：暂存算力链接并直接触发本机安装/下载')
  assert.match(s, /t\('在这台电脑上装 Familiar'\)/, 'API Key：先装 Familiar，装好再填')
  // 一键转本机装：壳里直接开装；浏览器里把算力链接写进剪贴板再开下载页（D2）
  assert.match(s, /if \(installsHere\) \{ setStartHere\(n => n \+ 1\); return \}/, '每次明确选择都交给本机安装流程')
  assert.match(s, /if \(busy\) \{ stashForShell\(computeCode\); return \}/, '正在安装时改选只换口令，不发第二次安装')
  assert.match(s, /if \(text\) copyForApp\(text, t\('算力链接已复制到剪贴板，装好 Familiar 后会自动接上。'\)\)/, '浏览器里先把算力链接写进系统剪贴板（走带失败分支的 copyForApp）')
  assert.match(s, /window\.open\(downloadHref\(\), '_blank'\)/, '再打开下载页，别让人以为什么都没发生')
})

test('D2：浏览器带算力链接点下载 → 先把算力链接写进系统剪贴板，桌面 App 首屏从剪贴板续接', () => {
  const s = src()
  assert.match(s, /const download = \(\) => \{\n\s+if \(installCode\) copyForApp\(installCode,/, '主按钮：有算力链接就先复制（走带失败分支的 copyForApp）')
  assert.match(s, /installWithCompute/, '弹窗那条路同一套')
  // 粘贴框里粘算力链接（FirstRunGuide 还在用的 PasteAny）：复制成功才敢说「装好会自动接上」
  assert.match(s, /void copyNow\(text\)\.then\(\(\) => setMsg\(installsHere/, 'PasteAny：复制成功才承诺自动接上')
  assert.ok(s.includes('算力链接已复制到剪贴板。装好 Familiar 打开后会自动接上；没接上就在首屏粘贴这条链接。'), '浏览器里说诚实的那句')
  // 官网口令页：点下载先强制复制，再说清一句，最后才真的去下载
  const site = readFileSync('../site/public/s.html', 'utf8')
  assert.match(site, /const ok = await P\.copy\(dlCode\)/, 's.html：点下载先 await 复制（不是发出去不管）')
  assert.match(site, /P\.toast\(P\.t\(ok \? 'dl_code_copied' : 'dl_code_manual'\)\)/, 's.html：复制成功 / 失败各说一句')
  assert.match(site, /location\.href = a\.getAttribute\('href'\)/, 's.html：复制完才去下载')
  assert.ok(site.includes("dl_code_copied: '算力链接已复制到剪贴板"), 'zh / en 两份文案都在同一张表里')
  assert.ok(site.includes("dl_code_copied: 'Compute link copied."), 'en 侧同步')
})

test('修双击：onJoinStarted 只关取景层，不再 submit(link)（加入已由 scope.request 发起）', () => {
  const s = src()
  assert.ok(!s.includes('submit(link)'), 'onJoinStarted 里不能第二次发起加入')
  assert.match(s, /onJoinStarted=\{\(\) => \{ setScanning\(false\)/, '只关取景层')
  assert.ok(s.includes('scope.request'), '取景层自己的作用域发起加入（注释里写清）')
  const live = readFileSync('src/components/QrLiveScan.tsx', 'utf8')
  assert.ok(live.includes('scope.request(hit.link)'), '扫码 / 相册都经作用域发起')
})

test('node_taken：三个加入入口都有「换一个设备标识重试」（JoinBox / ScanJoin / PasteAny 各一份）', () => {
  const s = src()
  assert.equal((s.match(/t\('换一个设备标识重试'\)/g) || []).length, 4, '三个入口各一个按钮 + OwnMachineSetup 内联一次')
  assert.equal((s.match(/const rotate = \(\) => \{/g) || []).length, 3, '三个入口各有自己的 rotate（换标识 + 用留着的链接重来）')
  assert.equal((s.match(/^\s+forgetDeviceId\(\)$/gm) || []).length, 3, '三处 rotate 都真的丢掉本机标识（另有 OwnMachineSetup 内联一次）')
  assert.equal((s.match(/setRetry\(outcome\.error instanceof JoinError && outcome\.error\.code === 'node_taken' && canRotateDeviceId\(\) \? outcome\.link : ''\)/g) || []).length, 3,
    '三处都只在 node_taken 且标识归 web 管时给按钮')
  assert.equal((s.match(/onClick=\{rotate\}>\{t\('换一个设备标识重试'\)\}/g) || []).length, 3, '三处按钮都走 rotate')
  assert.ok(s.includes("if (controller.request(retry)) { setMsg(t('正在连接…')); setRetry('') }"), 'rotate 发起重试并清掉按钮')
})

test('取景层点「粘贴」而剪贴板是空的：ScanJoin 通知父组件把粘贴框展开，提示不指向空气', () => {
  const s = src()
  assert.match(s, /function ScanJoin\(\{ onDone, onNeedPaste \}: \{/, 'ScanJoin 收 onNeedPaste')
  assert.match(s, /onNeedPaste: \(\) => void/, '回调类型：无参、无返回')
  const handler = (s.match(/onPasteManually=\{\(\) => \{[^\n]*\}/) || [''])[0]
  assert.ok(handler, '取景层还是只在 onPasteManually 里收场')
  assert.ok(handler.includes('setScanning(false)'), '照样关掉取景层')
  assert.ok(handler.includes('粘贴到下面'), '照样把下一步写清楚')
  assert.ok(handler.includes('onNeedPaste()'), '同一个 handler 里通知父组件')
  assert.ok(s.includes('onNeedPaste={() => setPasteOpen(true)}'), '父组件收到就展开粘贴框')
})

test('粘贴框说清能粘什么：JoinBox 只写「粘贴加入链接」，误贴算力链接引导先点主按钮配置本机', () => {
  const s = src()
  const joinBox = (s.match(/function JoinBox\([\s\S]*?\n\}\n/) || [''])[0]
  assert.ok(joinBox, 'JoinBox 仍在')
  assert.ok(joinBox.includes("placeholder={t('粘贴加入链接')} aria-label={t('粘贴加入链接')}"),
    'JoinBox 的 placeholder 和 aria-label 只说加入链接')
  assert.ok(!joinBox.includes('粘贴加入链接、算力链接或 16 位算力口令'), 'JoinBox 不再提算力链接 / 16 位算力口令')
  assert.equal((s.match(/t\('粘贴加入链接、算力链接或 16 位算力口令'\)/g) || []).length, 3,
    '只剩 PasteAny 的 placeholder + aria-label、空输入时的提示各一次')
  assert.equal((s.match(/t\('粘贴加入链接'\)/g) || []).length, 3,
    'JoinBox 的 placeholder + aria-label、手机首屏那行「粘贴加入链接」按钮各一次')
  assert.match(s, /t\('这个入口只能填加入链接。要使用算力链接，请先点击「将这台电脑设为我的 Agent Computer」完成本机配置，再使用这条算力链接。'\)/,
    '误贴算力链接时弹窗明确引导先点击「将这台电脑设为我的 Agent Computer」再使用算力链接')
  assert.match(s, /misuse\.kind === 'share' \? t\('将这台电脑设为我的 Agent Computer'\) : t\('在这台电脑上装 Familiar'\)/,
    '算力链接纠偏弹窗的主按钮与首屏主按钮同名')
  assert.match(s, /export function PasteAny\(\{ phone, installsHere, onDone, onCompute, autoFocus \}/, 'PasteAny 的签名没变（components/FirstRunGuide.tsx 还在用）')
})

test('扫码 / 粘贴失败：保留 JoinError 并渲染 JoinDiagnostics（从 ReconnectGate 复用）', () => {
  const s = src()
  assert.ok(s.includes("import { JoinDiagnostics, reconnectFailText } from './ReconnectGate'"), '复用 ReconnectGate 的诊断块')
  assert.equal((s.match(/<JoinDiagnostics error=\{err\} \/>/g) || []).length, 3, '扫码、JoinBox、PasteAny 三处都要渲染')
  assert.ok(s.includes('setErr(outcome.error)'), '失败时把原始 JoinError 留下')
  assert.ok(s.includes('setErr(null)'), '重新发起 / 输入变化时清掉旧错误')
})

test('D6：设备加入码就叫「加入码」（不用被禁的旧叫法），中英两份都不写 Mac/Linux', () => {
  const s = src()
  assert.ok(!s.includes(MAC_LINUX), 'FirstOpen 不再写 Mac/Linux 那种写法')
  assert.ok(s.includes(JOIN_CODE), '设备配对 / 加入这件事仍叫「加入码」（glossary §7）')
  for (const w of BANNED_JOIN_WORDS) assert.ok(!s.includes(w), `FirstOpen 不写被禁的旧叫法：${w}`)
  assert.ok(s.includes('部署到远程 / 云端主机'), '原来的「我有 Linux 服务器」改成 1+N 的说法')
  assert.ok(!s.includes('我有 Linux 服务器'), '旧入口文字清掉')
  const en = readFileSync('src/i18n/en.ts', 'utf8')
  assert.ok(!en.includes(MAC_LINUX), 'en.ts 里也没有（中英两份都不许有）')
  for (const w of BANNED_JOIN_WORDS) assert.ok(!en.includes(w), `en.ts 的 key 也不用被禁的旧叫法：${w}`)
})

test('第二页（部署到远程 / 云端主机）：标题明确覆盖 Agent Computer，只保留带码命令，不再有备用方式', () => {
  const s = src()
  const html = renderToStaticMarkup(h(OwnMachineSetup, { onDone: () => {}, onBack: () => {} }))
  const text = textOf(html)
  assert.match(s, /<h1 className="t-page-title">\{t\('部署到远程 \/ 云端主机'\)\}<\/h1>/, '第二页主标题保留「部署到远程 / 云端主机」')
  assert.ok(s.includes("t('部署到你的 Agent Computer')"), '标题下紧接标出「部署到你的 Agent Computer」')
  assert.ok(text.includes('部署到远程 / 云端主机'), '渲染出主标题')
  assert.ok(text.includes('部署到你的 Agent Computer'), '渲染出 Agent Computer 副标题')
  assert.ok(text.includes('买云主机'), '页脚「买云主机」按钮保留')
  assert.ok(!s.includes('粘贴终端里的加入链接'), '删除备用折叠「粘贴终端里的加入链接」')
  assert.ok(!s.includes('BARE_INSTALL'), 'BARE_INSTALL 清理干净（避免 unused / 残留第二条命令）')
  assert.ok(!s.includes('entry-alternative'), '不再渲染 details.entry-alternative 备用方案')
  assert.ok(!s.includes("const [share, setShare] = useState('')"), '备用粘贴框的局部状态 share 移除')
  assert.ok(!s.includes('INSTALL_URL'), 'FirstOpen 不再引用 INSTALL_URL')
  assert.ok(s.includes("t('在哪里获取加入链接？')"), '首屏指引使用「在哪里获取加入链接？」')
  assert.doesNotMatch(s, /pam pair|无界面服务器/, '首屏加入帮助不再要求使用命令行')
  assert.ok(s.includes('<details className="entry-hint">'), '首屏说明折叠保留')
  assert.ok(s.includes('<JoinBox '), '首屏主粘贴框 JoinBox 保留')
})

test('第二页等待 / 过期态：倒计时旁与过期后都有「刷新」按钮，调 start() 重新取码', () => {
  const s = src()
  assert.equal((s.match(/onClick=\{onRefresh\}>\{t\('刷新'\)\}/g) || []).length, 2,
    '等待态倒计时旁 + 过期态各一个「刷新」按钮，都调 onRefresh → runner.start()')
  assert.ok(s.includes("const refresh = () => { void runner.current?.start() }"), '刷新按钮走 OwnMachineRunner.start() 重新 join')
  assert.ok(s.includes("t('加入码已过期，请重新生成。')"), '过期态在原位置明确提示已过期')
})

test('第二页刷新：过期后点刷新能重新拿到新加入码，部署命令跟着更新', async () => {
  const g = globalThis as any
  const origFetch = g.fetch
  let joins = 0
  g.fetch = async (url: string) => {
    if (url.endsWith('/join')) {
      joins++
      return new Response(JSON.stringify({ code: joins === 1 ? 'J-00000001' : 'J-00000002', expires_in: 600 }), { status: 200 })
    }
    if (url.includes('/wait')) return new Response('{}', { status: 410 })
    return new Response('{}', { status: 404 })
  }
  try {
    const phases: OwnPhase[] = []
    const runner = new OwnMachineRunner((p) => phases.push(p), () => {})
    await runner.start()
    assert.equal(phases.at(-1)?.k, 'expired', '第一轮等到中继 410 → 过期态')
    const first = phases.find((p): p is Extract<OwnPhase, { k: 'waiting' }> => p.k === 'waiting')!
    assert.equal(first.j.code, 'J-00000001')
    const firstCmd = installCommand(first.j.code)
    await runner.start()
    assert.equal(joins, 2, '刷新再向中继取一次新加入码')
    const waits = phases.filter((p): p is Extract<OwnPhase, { k: 'waiting' }> => p.k === 'waiting')
    const second = waits.at(-1)!
    assert.equal(second.j.code, 'J-00000002', '新的等待态用的是新码')
    const secondCmd = installCommand(second.j.code)
    assert.notEqual(secondCmd, firstCmd, '部署命令换成新码对应的命令')
    assert.ok(secondCmd.includes('J-00000002'))
    assert.ok(!secondCmd.includes('J-00000001'))
    assert.ok(phases.some((p) => p.k === 'joining'), '刷新过程先回到取码中')
    runner.dispose()
  } finally {
    g.fetch = origFetch
    sessionStorage.clear()
  }
})

test('第二页等待态渲染：命令 + 复制 Prompt 按钮 + 倒计时旁刷新；过期态渲染提示 + 刷新按钮', async () => {
  const g = globalThis as any
  const origFetch = g.fetch
  g.fetch = async (url: string) => url.endsWith('/join')
    ? new Response(JSON.stringify({ code: 'J-0000000a', expires_in: 600 }), { status: 200 })
    : new Response('{}', { status: 404 })
  try {
    const j = await join()
    const cmd = installCommand(j.code)
    const waiting = renderToStaticMarkup(h(OwnMachineSetupView, {
      phase: { k: 'waiting', j, until: Date.now() + 5 * 60_000 }, now: Date.now(), copied: false,
      onBack: () => {}, onRefresh: () => {}, onRotateRefresh: () => {}, onCopyPrompt: () => {},
    }))
    const decode = (x: string) => x.replace(/&#x27;/g, "'").replace(/&quot;/g, '"').replace(/&amp;/g, '&')
    const waitingText = decode(textOf(waiting))
    assert.ok(waitingText.includes(cmd), '等待态渲染当前有效部署命令')
    assert.ok(waitingText.includes('复制 Prompt 给 Agent'), '命令下方有「复制 Prompt 给 Agent」按钮')
    assert.ok(waitingText.includes('刷新'), '倒计时旁有轻量「刷新」按钮')
    assert.match(waitingText, /分钟内有效/, '倒计时仍显示')
    const copied = renderToStaticMarkup(h(OwnMachineSetupView, {
      phase: { k: 'waiting', j, until: Date.now() + 5 * 60_000 }, now: Date.now(), copied: true,
      onBack: () => {}, onRefresh: () => {}, onRotateRefresh: () => {}, onCopyPrompt: () => {},
    }))
    assert.ok(textOf(copied).includes('已复制'), '复制后按钮反馈「已复制」')
    const expired = renderToStaticMarkup(h(OwnMachineSetupView, {
      phase: { k: 'expired' }, now: Date.now(), copied: false,
      onBack: () => {}, onRefresh: () => {}, onRotateRefresh: () => {}, onCopyPrompt: () => {},
    }))
    const expiredText = textOf(expired)
    assert.ok(expiredText.includes('加入码已过期'), '过期态明确提示已过期')
    assert.ok(expiredText.includes('刷新'), '过期态提供「刷新」按钮')
    assert.ok(!expiredText.includes('再生成一个'), '旧的「再生成一个」按钮换成「刷新」')
  } finally {
    g.fetch = origFetch
    sessionStorage.clear()
  }
})

test('「复制 Prompt 给 Agent」：按当前加入码现拼含最新安装命令的 Prompt，写入剪贴板', async () => {
  const s = src()
  assert.match(s, /onClick=\{\(\) => onCopyPrompt\(phase\.j\.code\)\}/, '点击时传的是当前等待态的有效码（不是写死的旧口令）')
  assert.match(s, /copyAgentDeployPrompt\(code\)/, '复制走 copyAgentDeployPrompt')
  assert.match(s, /export function copyAgentDeployPrompt\(code: string, write: \(text: string\) => Promise<void> = copyNow\)/, '默认复用本文件已有的 copyNow 剪贴板 helper')
  assert.match(s, /setTimeout\(\(\) => setCopied\(false\), 1800\)/, '「已复制」反馈约 1.8s 恢复')
  assert.ok(s.includes("t('复制 Prompt 给 Agent')"), '按钮文案「复制 Prompt 给 Agent」')
  const g = globalThis as any
  const origFetch = g.fetch
  let joins = 0
  g.fetch = async (url: string) => {
    if (url.endsWith('/join')) { joins++; return new Response(JSON.stringify({ code: joins === 1 ? 'J-0000000b' : 'J-0000000c', expires_in: 600 }), { status: 200 }) }
    return new Response('{}', { status: 404 })
  }
  try {
    const a = await join()
    let written = ''
    const text = await copyAgentDeployPrompt(a.code, async (t) => { written = t })
    assert.equal(written, text, '写入剪贴板的就是返回的 Prompt')
    assert.equal(text, agentDeployPrompt(a.code))
    assert.ok(text.startsWith('请帮我在当前这台 Agent Computer 上完成 Familiar 的部署和配置。请直接执行下面的安装命令，完成后确认服务已上线；遇到问题请定位并处理。\n\n'), 'Prompt 文案照规格')
    assert.equal(text, `${'请帮我在当前这台 Agent Computer 上完成 Familiar 的部署和配置。请直接执行下面的安装命令，完成后确认服务已上线；遇到问题请定位并处理。'}\n\n${installCommand(a.code)}`)
    assert.ok(text.includes(installCommand(a.code)), 'Prompt 含当前码的安装命令')
    const b = await join()
    const text2 = await copyAgentDeployPrompt(b.code, async (t) => { written = t })
    assert.ok(text2.includes(installCommand(b.code)), '新码生成新命令')
    assert.ok(!text2.includes(a.code), '不再出现旧码')
    assert.equal(written, text2)
  } finally {
    g.fetch = origFetch
    sessionStorage.clear()
  }
})

test('职责分层：装 Core 之前不测硬件、不兑算力（首屏不请求 models.engine_plan / models.*）', () => {
  const s = src()
  assert.ok(!/models\.(engine_plan|autosetup|discover|list)/.test(s), 'FirstOpen 不发任何模型 RPC：模型是装完 Core 之后 ModelGate 的事')
})

test('P1 复审 2：复制失败不许提示成功——把算力链接原样摆出来让用户长按复制（同 site/public/s.html）', () => {
  const s = src()
  assert.match(s, /const copyForApp = \(text: string, okMsg: string\) => \{/, '复制只有一个入口，成功 / 失败都从它出')
  assert.match(s, /copyNow\(text\)\.then\(\(\) => \{ setManual\(''\); toast\(okMsg, \{ ms: 6000 \}\) \}\)/, '成功才说成功')
  assert.match(s, /catch\(\(\) => \{ setManual\(text\); toast\(t\('没能自动复制算力链接。长按或选中下面这条复制下来。'\), \{ tone: 'bad', ms: 8000 \}\) \}\)/, '失败：留原文 + 一句怎么做')
  assert.match(s, /\{manual && \(/, '页面上真的画出来')
  assert.ok(s.includes("userSelect: 'all'"), '能长按 / 选中复制')
  // 弹窗那条路：先发起复制再开下载页（同步 execCommand 还在这次点击的激活里），不再吞掉失败
  assert.ok(!/if \(text\) void copyNow\(text\)\.catch\(\(\) => \{\}\)/.test(s), '不再吞掉复制失败')
})
