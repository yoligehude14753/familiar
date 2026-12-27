// 真 Electron 冷启和点击验收，独立临时目录，不碰日常应用、剪贴板或系统登录项。
// 在仓库根运行 node windows/acceptance/shell.cjs，真连接用 python e2e/own_machine/shell_transport.py node windows/acceptance/shell.cjs --live。
// 需要已构建的 windows/dist、中文 web/dist 和 Electron（可设 FAMILIAR_ELECTRON 指定二进制，FAMILIAR_SHOTS 指定截图目录）。
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { spawnSync } = require('node:child_process')

const env = process.env
const appUrl = 'app://familiar/index.html'
const local = 'http://127.0.0.1:18820'
const remote = 'https://other.invalid'
const stale = { base: remote, node_id: 'win-fixture', access_token: 'fixture-access', refresh_token: 'fixture-refresh', saved_at: 1 }
const dirty = {
  clean: {},
  'no-runtime': {},
  'entry-only': { 'entry.json': { url: remote }, 'custom-entry.json': { url: remote } },
  'relay-only-entry': { 'entry.json': { url: `${remote}/h/aaaaaaaaaaaaaaaa` } },
  'no-token': { 'session.json': { ...stale, access_token: '' }, 'session.json.bak': stale },
  'backup-only': { 'session.json.bak': stale },
  'missing-local': { 'session.json': { ...stale, base: local }, 'entry.json': { url: local } },
  'bad-json': { 'session.json': '{' },
  'blank-page': {},
  'change-host': { 'session.json': stale, 'custom-entry.json': { url: remote, saved_at: 1 } },
  'after-change': {},
  offline: { 'session.json': stale },
  'after-reset': {},
}
const previous = { 'after-change': 'change-host', 'after-reset': 'offline', reopen: 'join' }

function run() {
  const live = process.argv.includes('--live')
  const electron = env.FAMILIAR_ELECTRON || require('electron')
  const dist = path.resolve(env.FAMILIAR_WEB_DIST || path.join(__dirname, '../../web/dist'))
  fs.accessSync(path.join(dist, 'index.html'))
  fs.accessSync(path.resolve(__dirname, '../dist/boot.js'))
  const cases = live ? ['direct', 'join', 'reopen'] : Object.keys(dirty)
  const selected = process.argv.slice(2).filter(arg => arg !== '--live')
  for (const arg of selected) assert(cases.includes(arg), `未知场景 ${arg}`)
  for (const name of selected) if (previous[name]) selected.push(previous[name])
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'familiar-electron-'))
  const failed = []
  try {
    for (const name of cases) {
      if (selected.length && !selected.includes(name)) continue
      const dir = path.join(root, previous[name] ?? name)
      const home = path.join(dir, 'home'), data = path.join(dir, 'userData'), runtime = path.join(dir, 'Core')
      for (const p of [home, data, runtime]) fs.mkdirSync(p, { recursive: true })
      if (name !== 'no-runtime') {
        // 和完整安装包使用同一个锁文件声明本机能力。用例只点远端加入，不安装或拉起服务。
        fs.mkdirSync(path.join(runtime, 'core'), { recursive: true })
        fs.copyFileSync(path.resolve(__dirname, '../../core/uv.lock'), path.join(runtime, 'core/uv.lock'))
      }
      if (name === 'blank-page') {
        fs.mkdirSync(path.join(runtime, 'web'))
        fs.writeFileSync(path.join(runtime, 'web/index.html'), '<div id="root"><div class="boot-hold"></div></div>')
      } else if (!fs.existsSync(path.join(runtime, 'web'))) fs.symlinkSync(dist, path.join(runtime, 'web'), 'junction')
      if (name === 'direct') fs.copyFileSync(env.FAMILIAR_E2E_SESSION, path.join(data, 'session.json'))
      for (const [file, value] of Object.entries(dirty[name] ?? {})) {
        fs.writeFileSync(path.join(data, file), typeof value === 'string' ? value : JSON.stringify(value), { mode: 0o600 })
      }
      const child = { ...env, HOME: home, USERPROFILE: home, CFFIXED_USER_HOME: home,
        APPDATA: dir, LOCALAPPDATA: dir, XDG_DATA_HOME: dir, XDG_CACHE_HOME: dir, XDG_CONFIG_HOME: '',
        PAM_CORE_RUNTIME: runtime, PAM_RUNTIME_DIR: path.join(dir, 'runtime'), PAM_HOME: path.join(home, '.pam-solo'),
        PAM_PORT: '18820', PAM_WEB_URL: '', FAMILIAR_VARIANT_STRICT: '0', SHELL_SCENARIO: name,
        SHELL_START: String(Date.now()), SHELL_DIR: dir, FAMILIAR_WEB_DIST: dist }
      delete child.ELECTRON_RUN_AS_NODE
      const result = spawnSync(electron, [`--user-data-dir=${data}`, '--disable-background-networking', '--use-mock-keychain', '--password-store=basic', __filename],
        { env: child, timeout: 45_000, killSignal: 'SIGKILL', encoding: 'utf8' })
      const lines = result.stdout?.split('\n').filter(l => l.startsWith('SHELL ')) ?? []
      for (const line of lines) console.log(line)
      if (result.status !== 0 || !lines.some(l => l.startsWith('SHELL PASS '))) {
        failed.push(name)
        if (!lines.length) console.error(name, result.error?.message || result.signal || result.status,
          result.stderr?.split('\n').filter(l => !/token|secret|join=|https?:|password/i.test(l)).slice(-8).join('\n'))
      }
    }
  } finally { fs.rmSync(root, { recursive: true, force: true, maxRetries: 3 }) }
  if (failed.length) throw Error(`未通过 ${failed.join(', ')}`)
}

function inElectron() {
  const { app, BrowserWindow, clipboard, safeStorage, session, shell } = require('electron')
  const dir = env.SHELL_DIR, name = env.SHELL_SCENARIO, data = path.join(dir, 'userData')
  const base = name === 'direct' ? env.FAMILIAR_E2E_CORE : ['join', 'reopen'].includes(name) ? env.FAMILIAR_E2E_RELAY : null
  if (base) assert.match(base, /^http:\/\/127\.0\.0\.1:\d+(\/h\/[a-z2-7]{16})?$/)
  assert.equal(os.homedir(), path.join(dir, 'home'))
  for (const [key, p] of Object.entries({ home: env.HOME, appData: dir, userData: data, sessionData: data, logs: path.join(dir, 'logs') })) {
    fs.mkdirSync(p, { recursive: true })
    app.setPath(key, p)
  }
  app.setAsDefaultProtocolClient = () => true
  app.setLoginItemSettings = () => { throw Error('测试不能登记登录项') }
  shell.openExternal = async () => {}
  clipboard.readText = () => ''
  clipboard.writeText = () => {}
  // 只替换系统钥匙串。仍由生产代码负责落盘、迁移、解码和校验。
  safeStorage.isEncryptionAvailable = () => true
  safeStorage.encryptString = s => Buffer.from(s).reverse()
  safeStorage.decryptString = b => Buffer.from(b).reverse().toString()
  const allowed = url => !!base && url.replace(/^ws:/, 'http:').startsWith(`${base}/`)
  const fetch = global.fetch
  global.fetch = (url, opts) => allowed(String(url)) ? fetch(url, opts) : Promise.reject(Error('验收禁用外部请求'))
  let mainNavigation = false, sockets = 0, triedOriginal = false
  app.whenReady().then(() => {
    session.defaultSession.webRequest.onBeforeRequest((request, done) => {
      const network = /^(https?|wss?):/.test(request.url)
      if (network && request.resourceType === 'mainFrame') mainNavigation = true
      if (request.url.replace(/^wss:/, 'https:').startsWith(`${remote}/v1/`)) triedOriginal = true
      done({ cancel: network && !allowed(request.url) })
    })
    session.defaultSession.webRequest.onCompleted(request => {
      if (request.resourceType === 'webSocket' && request.statusCode === 101 && allowed(request.url)) sockets++
    })
  })
  require('../dist/boot.js')
  const until = async (label, check, deadline = Date.now() + 5000) => {
    while (Date.now() < deadline) {
      if (await check()) return
      await new Promise(resolve => setTimeout(resolve, 40))
    }
    throw Error(`超时 ${label}`)
  }
  let win
  const js = code => win.webContents.executeJavaScript(code).catch(() => null)
  const click = async (selector, label = '') => {
    let target
    await until(label || selector, async () => (target = await js(`(() => {
      const el = Array.from(document.querySelectorAll(${JSON.stringify(selector)})).find(e => !e.disabled && e.getClientRects().length && e.innerText.includes(${JSON.stringify(label)}))
      if (!el) return null
      el.scrollIntoView({block:'center', behavior:'instant'})
      const {x,y,width,height} = el.getBoundingClientRect()
      const p = {x:Math.floor(x + width/2), y:Math.floor(y + height/2)}
      return el.contains(document.elementFromPoint(p.x,p.y)) ? p : null
    })()`)))
    for (const type of ['mouseDown', 'mouseUp']) win.webContents.sendInputEvent({ ...target, type, button: 'left', clickCount: 1 })
  }
  const button = label => click('button', label)
  const submit = async value => {
    await click('.entry-page input')
    await until('加入框聚焦', () => js('document.activeElement?.matches(".entry-page input")'))
    await js('document.activeElement.select()')
    await win.webContents.insertText(value)
    await button('用这条链接')
  }
  const first = () => js(`window.__PAM_NATIVE__?.firstOpen === true && !window.__PAM_NATIVE__.session &&
    [...document.querySelectorAll('.entry-page button')].some(b => b.innerText.includes('连接我已有') && !b.disabled && b.getClientRects().length)`)
  const shot = async suffix => {
    if (!env.FAMILIAR_SHOTS || base || !win) return
    await js('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))')
    fs.mkdirSync(env.FAMILIAR_SHOTS, { recursive: true })
    fs.writeFileSync(path.join(env.FAMILIAR_SHOTS, `${name}-${suffix}.png`), (await win.webContents.capturePage()).toPNG())
  }
  // 通过 Chromium 的文件选择接口送入临时文件，走真实聊天附件上传；不发送消息或调用模型。
  const attachments = async () => {
    const selector = '.composer input[type=file]'
    await until('聊天附件入口', () => js(`!!document.querySelector('${selector}')`))
    const files = [path.join(dir, '图片.png'), path.join(dir, '附件.txt')]
    fs.copyFileSync(path.resolve(__dirname, '../resources/tray.png'), files[0])
    fs.writeFileSync(files[1], '文件测试\n'.repeat(20000))
    const tools = win.webContents.debugger
    tools.attach()
    try {
      const { root } = await tools.sendCommand('DOM.getDocument')
      const { nodeId } = await tools.sendCommand('DOM.querySelector', { nodeId: root.nodeId, selector })
      await tools.sendCommand('DOM.setFileInputFiles', { nodeId, files })
    } finally { tools.detach() }
    await until('两份附件均上传完成且图片可见', () => js(`document.querySelector('.attach-item.image.done img')?.naturalWidth > 0 && !!document.querySelector('.attach-item.file.done')`), Date.now() + 15_000)
    await click('.attach-item.image .attach-x')
    await click('.attach-item.file .attach-x')
    await until('移除后回到空草稿', () => js(`!document.querySelector('.attach-item')`))
  }
  const test = async () => {
    const begin = Number(env.SHELL_START), deadline = begin + 10_000
    await until('窗口可见', () => (win = BrowserWindow.getAllWindows()[0])?.isVisible(), deadline)
    assert.equal(app.getPath('userData'), data)
    assert.equal(win.webContents.getLastWebPreferences().sandbox, true)
    let ready
    if (name === 'blank-page') {
      await until('脚本缺失时可手动重开', () => js(`!!document.querySelector('a[href="app://familiar/__reopen"]')`), deadline)
      const web = path.join(env.PAM_CORE_RUNTIME, 'web')
      fs.renameSync(web, web + '-broken')
      fs.symlinkSync(env.FAMILIAR_WEB_DIST, web, 'junction')
      await click('a', '重新打开')
    }
    if (name === 'after-change') {
      await until('换地址未完成，冷启恢复原会话和自选入口并重连', () => triedOriginal && js(`(() => {
        const n = window.__PAM_NATIVE__
        return n?.firstOpen === false && n.core_base === ${JSON.stringify(remote)} && n.node_id === ${JSON.stringify(stale.node_id)}
          && Object.entries(${JSON.stringify(stale)}).every(([k,v]) => n.session?.[k] === v)
          && n.custom_entry?.url === n.core_base && n.custom_entry.saved_at === 1
          && localStorage.getItem('pam.acceptance') === 'draft'
      })()`), deadline)
    } else if (name === 'offline' || name === 'change-host') {
      await until('离线时显示重试和重置', () => js(`!!window.__PAM_NATIVE__?.session && document.body.innerText.includes('立即重试') && document.body.innerText.includes('重置本机设置')`), begin + 25_000)
      await shot('exits')
      assert(await js(`localStorage.setItem('pam.acceptance', 'draft'); localStorage.getItem('pam.acceptance') === 'draft'`))
      // 旧版明文已在首次加载时迁移。此后换地址和取消重置都不得改写这份绑定。
      const file = path.join(data, 'session.json'), original = fs.readFileSync(file)
      if (name === 'change-host') {
        assert(await js(`window.__PAM_NATIVE__.custom_entry?.url === ${JSON.stringify(remote)}`))
        await button('换个地址')
        await until('换主机回到可操作首启', first)
        assert(await js(`window.__PAM_NATIVE__.session === null && window.__PAM_NATIVE__.core_base === null && window.__PAM_NATIVE__.custom_entry === null
          && window.__PAM_NATIVE__.node_id === ${JSON.stringify(stale.node_id)}`), '换地址应只隐藏旧绑定并保留设备标识')
        assert(fs.readFileSync(file).equals(original), '换地址覆盖了原绑定')
        assert(await js(`localStorage.getItem('pam.acceptance') === 'draft'`), '换地址不应清掉草稿')
        await button('连接我已有')
        // 使用与 web/test/join.test.ts 相同的测试公钥和主机标识，走到网络不可达的失败分支。
        const candidate = { v: 1, t: 'fixture-pair', h: 'mmg42klgyqzwneis',
          k: Buffer.from(Array.from({ length: 32 }, (_, i) => i)).toString('base64url'), r: [{ url: 'https://candidate.invalid' }] }
        await submit('familiar://join#' + Buffer.from(JSON.stringify(candidate)).toString('base64url'))
        await until('新主机连接失败后可继续编辑', () => js(`document.querySelector('.entry-page [role=status]')?.innerText.includes('没连上')
          && document.querySelector('.reconnect-diag-list')?.textContent.includes('candidate.invalid') && !!document.querySelector('.entry-page input:enabled')`))
        assert(fs.readFileSync(file).equals(original), '加入失败覆盖了原绑定')
        assert(await js(`localStorage.getItem('pam.acceptance') === 'draft'`), '加入失败清掉了草稿')
        session.defaultSession.flushStorageData()
      } else {
        await button('立即重试')
        await until('重试后仍可重置', () => js(`document.body.innerText.includes('重置本机设置')`), Date.now() + 17_000)
        await js('window.confirm = () => { window.cancelledReset = true; return false }')
        await button('重置本机设置')
        await until('取消后保留原绑定', () => js(`window.cancelledReset && !!window.__PAM_NATIVE__.session && localStorage.getItem('pam.acceptance') === 'draft'`))
        assert(fs.readFileSync(file).equals(original), '取消重置覆盖了原绑定')
        await js('window.confirm = () => true')
        await button('重置本机设置')
        await until('重置后回到首启', first)
        assert(await js(`!localStorage.getItem('pam.acceptance')`), '重置后残留页面数据')
        assert(!fs.existsSync(file), '确认重置后仍有原绑定')
      }
      for (const f of ['session.json.bak', 'custom-entry.json', 'custom-entry.json.bak', 'entry.json', 'entry.json.bak']) {
        assert(!fs.existsSync(path.join(data, f)), `残留 ${f}`)
      }
    } else if (!base || name === 'join') {
      await until('可操作的首启页', first, deadline)
      if (name === 'after-reset') assert(await js(`!localStorage.getItem('pam.acceptance')`), '冷启后页面数据复活')
      if (name === 'no-runtime') assert(await js(`!document.body.innerText.includes('扫码加入')`), '无核桌面误入手机流程')
      if (name === 'clean' || name === 'no-runtime') await shot('first')
      await button('连接我已有')
      await until('点击后可编辑加入链接', () => js('!!document.querySelector(".entry-page input:enabled")'), deadline)
      ready = Date.now() - begin
      if (name === 'join') await submit(fs.readFileSync(env.FAMILIAR_E2E_JOIN, 'utf8').trim())
      if (name === 'clean') {
        await submit('invalid input')
        await until('非法链接提示和保留输入', () => js(`document.querySelector('.entry-page [role=status]')?.innerText.includes('不是') && document.querySelector('.entry-page input')?.value === 'invalid input'`))
        await shot('error')
        await submit('sk-example-for-test')
        await button('取消')
        await until('取消后加入框恢复', () => js(`!document.querySelector('[role=dialog]') && !!document.querySelector('.entry-page input:enabled')`))
        await click('.entry-hint summary')
        await until('加入帮助展开', () => js(`document.querySelector('.entry-hint')?.open`))
        await click('.entry-hint summary')
        await until('加入帮助收起', () => js(`!document.querySelector('.entry-hint')?.open`))
        await button('部署到远程')
        await button('返回')
        await until('返回首启', () => js(`!!document.querySelector('.entry-hint') && !!document.querySelector('.entry-page input:enabled')`))
      }
    }
    if (base) {
      await until('原生会话绑定到预期地址并建立连接', async () => sockets > 0 && await js(`window.__PAM_NATIVE__?.session?.base === ${JSON.stringify(base)} && localStorage.getItem('pam.lastcore') === 'shell-e2e' && !!document.querySelector('.shell,main.naming,main.welcome,main.disclosure') && !document.querySelector('.prechat:not(.out)')`), Date.now() + 20_000)
      assert(fs.existsSync(path.join(data, 'session.json')))
      await attachments()
    }
    assert(!mainNavigation, '主框架请求了远端页面')
    assert.equal(win.webContents.getURL().split(/[?#]/)[0], appUrl)
    assert(!fs.existsSync(path.join(env.PAM_HOME, 'config.toml')), '误启本机核')
    console.log(`SHELL PASS ${name} ${ready ? `click=${ready}ms` : ''} ws101=${sockets} uploads=${base ? 2 : 0} electron=${process.versions.electron}`)
  }
  app.whenReady().then(test).then(() => app.exit(0)).catch(async err => {
    const state = win && await js(`({first:window.__PAM_NATIVE__?.firstOpen, bound:!!window.__PAM_NATIVE__?.session,
      view:document.querySelector('main,.shell,.prechat')?.className, attachments:[...document.querySelectorAll('.attach-item')].map(e=>e.className), buttons:[...document.querySelectorAll('button')].slice(0,8).map(b=>b.innerText.slice(0,24))})`)
    console.log(`SHELL FAIL ${name} ${err.message} ws101=${sockets} ${JSON.stringify(state)}`)
    await shot('failure').catch(() => {})
    app.exit(1)
  })
}
if (process.versions.electron) inElectron()
else run()
