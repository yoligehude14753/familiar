// 真 Electron 主进程、preload 和桥接，通过包内小页面验证选址、保存、托盘、重置。
// 在 windows 下运行 npm run smoke，需要已安装的 Electron 桌面运行时。
// 独立临时目录、仅回环 health 服务，不写系统协议、钥匙串和真实配置。
const http = require('node:http')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const electron = require('electron')
const { app, BrowserWindow, shell } = electron

const FIRST_OPEN = `<!doctype html><meta charset="utf-8"><div id="root"><button>打开 Familiar</button></div><script type="module">
const native = window.__PAM_NATIVE__
const out = {}
window.addEventListener('keydown', (e) => { if (e.ctrlKey && e.key === 'n') window.__newSide = (window.__newSide || 0) + 1 })
try { window.pamNative = { setSession() {} }; out.assignPamNative = typeof window.pamNative.setSession } catch (e) { out.assignPamNative = 'threw: ' + e.message }
if (native?.firstOpen) window.__first = { native }
else if (native?.session) {
  const pam = window.webkit.messageHandlers.pam
  out.nativeAtLoad = { platform: native.platform, node_id: native.node_id, firstOpen: native.firstOpen, base: native.session.base }
  out.badUrl = await pam.postMessage({ type: 'url.open', url: 'file:///etc/passwd' })
  out.morning = await window.pamWindows.getMorningOptInDone()
  window.__out = out
} else if (native?.core_base) window.__pending = native.core_base
</script>`

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'familiar-win-smoke-'))
const userData = path.join(tmp, 'userData')
process.env.HOME = path.join(tmp, 'home')
process.env.USERPROFILE = process.env.HOME
process.env.PAM_CORE_RUNTIME = path.join(tmp, 'Core')
process.env.PAM_HOME = path.join(process.env.HOME, '.pam-solo')
process.env.PAM_RUNTIME_DIR = path.join(tmp, 'runtime')
process.env.XDG_CONFIG_HOME = ''
process.env.FAMILIAR_VARIANT_STRICT = '0'
for (const [k, dir] of Object.entries({ home: process.env.HOME, appData: tmp, userData, sessionData: userData, logs: path.join(tmp, 'logs') })) {
  fs.mkdirSync(dir, { recursive: true })
  app.setPath(k, dir)
}
app.setAsDefaultProtocolClient = () => true
app.setLoginItemSettings = () => { throw Error('禁止测试写入登录项') }
fs.mkdirSync(path.join(process.env.PAM_CORE_RUNTIME, 'web'), { recursive: true })
fs.writeFileSync(path.join(process.env.PAM_CORE_RUNTIME, 'web', 'index.html'), FIRST_OPEN)
fs.writeFileSync(path.join(process.env.PAM_CORE_RUNTIME, 'locale'), 'zh')
delete process.env.PAM_WEB_URL
const opened = []
shell.openExternal = async (url) => { opened.push(url) }
// macOS 上真 safeStorage 会弹钥匙串授权、卡住主线程；加密信封由 test/session-store.test.mjs 覆盖
const { safeStorage } = electron
safeStorage.isEncryptionAvailable = () => true
safeStorage.encryptString = (t) => Buffer.from(t, 'utf8').reverse()
safeStorage.decryptString = (b) => Buffer.from(b).reverse().toString('utf8')

const failures = []
const check = (name, ok, detail) => { console.log(`${ok ? 'ok  ' : 'FAIL'} ${name}${ok ? '' : ` — ${JSON.stringify(detail)}`}`); if (!ok) failures.push(name) }
const wait = (ms) => new Promise((r) => setTimeout(r, ms))
async function until(f, ms = 8000) { const end = Date.now() + ms; while (Date.now() < end) { const v = await f(); if (v) return v; await wait(50) } return null }
const js = (win, code) => win.webContents.executeJavaScript(code).catch(() => null)

// 只提供健康检查。任何加载远端页面的行为都应导致测试失败。
let pageRequests = 0
const server = http.createServer((req, res) => {
  if (String(req.url ?? '').startsWith('/v1/health')) {
    res.setHeader('content-type', 'application/json')
    res.end(JSON.stringify({ ok: true, core_id: 'smoke-core', role: 'primary' }))
    return
  }
  pageRequests++
  res.writeHead(404).end()
})
server.listen(0, '127.0.0.1', () => {
  require('../../dist/main.js')
  app.whenReady().then(run)
})

async function run() {
  const site = `http://127.0.0.1:${server.address().port}/`
  try {
    const win = await until(() => BrowserWindow.getAllWindows()[0])
    const first = await until(() => js(win, 'window.__first'))
    check('没有入口时显示包内分流页 app://familiar', win.webContents.getURL().startsWith('app://familiar/') && first?.native?.firstOpen === true, { url: win.webContents.getURL(), first })
    // 无本机核时仍有执行权限确认等基础能力，只检查 local_core / own_familiar。
    check('包里没带本机核就不给「在这台电脑上运行」', Array.isArray(first?.native?.capabilities) && !first.native.capabilities.includes('local_core') && !first.native.capabilities.includes('own_familiar'), first?.native)
    const { trayMenu } = require('../../dist/tray.js')
    const items = () => (trayMenu()?.items ?? []).filter((i) => i.type !== 'separator')
    const item = (label) => items().find((i) => i.label === label)
    check('托盘建成了（图标不是空的）', trayMenu() !== null, null)
    check('托盘菜单：打开 / 新旁聊 / 设置… / 退出', items().map((i) => i.label).join('|') === '打开 Familiar|新旁聊|设置…|退出', items().map((i) => i.label))
    check('分流页上新旁聊 / 设置置灰', item('新旁聊')?.enabled === false && item('设置…')?.enabled === false, items().map((i) => [i.label, i.enabled]))
    check('沙箱开着', win.webContents.getLastWebPreferences().sandbox === true, null)

    const bad = await js(win, "window.webkit.messageHandlers.pam.postMessage({ type: 'firstopen.entry', base: 'javascript:alert(1)' })")
    check('分流页填的非 http(s) 入口被拒', bad?.ok === false, bad)
    const chosen = await js(win, `window.webkit.messageHandlers.pam.postMessage({ type: 'firstopen.entry', base: ${JSON.stringify(site)} })`)
    const pending = await until(() => js(win, 'window.__pending'))
    const bundled = () => win.webContents.getURL().split(/[?#]/)[0] === 'app://familiar/index.html'
    check('选址后窗口仍在包内页面，地址只在内存', chosen?.ok === true && bundled() && pending === site.slice(0, -1) && !pageRequests, { chosen, pending, pageRequests })
    check('未登录前不持久化入口', !['entry.json', 'session.json', 'custom-entry.json'].some(file => fs.existsSync(path.join(userData, file))), null)
    const saved = await js(win, `window.webkit.messageHandlers.pam.postMessage({ type: 'session.save', session: { base: window.__pending, node_id: 'win-smoke', access_token: 'tok-smoke', refresh_token: 'ref-smoke', saved_at: 1 } })`)
    const out = await until(() => js(win, 'window.__out'))
    check('登录后重载包内页面并注入会话', saved?.ok && bundled() && !pageRequests && out?.nativeAtLoad?.base === pending, { saved, pageRequests })
    check('web 能给 window.pamNative 赋值', out?.assignPamNative === 'function', out?.assignPamNative)
    check('__PAM_NATIVE__ 在页面脚本前就在、入口页不是分流页', out?.nativeAtLoad?.platform === (process.platform === 'linux' ? 'linux' : 'windows') && /^win-/.test(out?.nativeAtLoad?.node_id ?? '') && out?.nativeAtLoad?.firstOpen === false, out?.nativeAtLoad)
    const file = fs.readFileSync(path.join(userData, 'session.json'), 'utf8')
    check('session.json 里没有明文令牌', !file.includes('tok-smoke'), JSON.parse(file).enc)
    check('url.open 不放非 http(s)', out?.badUrl?.ok === false && opened.length === 0, { out: out?.badUrl, opened })
    check('入口页上新旁聊 / 设置可点', item('新旁聊')?.enabled === true && item('设置…')?.enabled === true, items().map((i) => [i.label, i.enabled]))
    win.hide()
    item('新旁聊').click()
    check('托盘「新旁聊」唤回窗口并派发 Ctrl+N', win.isVisible() && (await until(() => js(win, 'window.__newSide'))) === 1, await js(win, 'window.__newSide'))
    item('设置…').click()
    check('托盘「设置…」跳到 #/settings', (await until(() => js(win, "location.hash === '#/settings' && location.hash"))) === '#/settings', await js(win, 'location.hash'))
    await js(win, "history.replaceState(null, '', location.pathname); 1")
    check('晨间标记读得回布尔值', out?.morning === false, out?.morning)

    const before = BrowserWindow.getAllWindows().length
    await js(win, "window.open('https://example.com/x'); window.open('about:blank'); 1")
    await until(() => opened.includes('https://example.com/x'))
    check('window.open 不开新窗口、http(s) 交浏览器', BrowserWindow.getAllWindows().length === before && opened.includes('https://example.com/x'), { opened })
    const evil = site.replace(/\/$/, '') + '@evil.example/'
    await js(win, `location.href = ${JSON.stringify(evil)}; 1`)
    await until(() => opened.includes(evil))
    check('带 user-info 的站外跳转被挡、留在包内页', bundled() && opened.includes(evil), { url: win.webContents.getURL(), opened })
    const seeded = await js(win, `new Promise(resolve => {
      localStorage.setItem('pam.device_secret', 'fixture')
      sessionStorage.setItem('pam.ownmachine.join', 'fixture')
      const req = indexedDB.open('pam', 1)
      req.onupgradeneeded = () => req.result.createObjectStore('kv')
      req.onsuccess = () => {
        const tx = req.result.transaction('kv', 'readwrite')
        tx.objectStore('kv').put('fixture', 'device_secret')
        tx.oncomplete = () => { req.result.close(); resolve(true) }
      }
      req.onerror = () => resolve(false)
    })`)
    check('设备凭据和未完成的配对已写入三个存储', seeded === true, seeded)
    const r2 = await js(win, 'window.pamWindows.reconfigureClearLocal()')
    const back = await until(() => bundled() && js(win, 'window.__first'))
    const leftovers = ['session.json', 'entry.json', 'custom-entry.json'].flatMap(file => [file, file + '.bak']).filter(file => fs.existsSync(path.join(userData, file)))
    check('重新配置时清掉会话、入口和旧备份', r2?.ok === true && !leftovers.length, { r2, leftovers })
    check('重新配置后回到分流页、没有旧会话', back?.native?.firstOpen === true && back?.native?.session === null && back?.native?.core_base === null, back)
    const clean = await js(win, `(async () => !localStorage.getItem('pam.device_secret') && !sessionStorage.getItem('pam.ownmachine.join') && !(await indexedDB.databases()).some(db => db.name === 'pam'))()`)
    check('重新配置后不恢复页面设备凭据和未完成配对', clean === true, clean)
    check('node_id 保留', fs.existsSync(path.join(userData, 'node.json')), null)
    check('没碰真实 ~/.pam-solo', !fs.existsSync(path.join(process.env.HOME, '.pam-solo', 'config.toml')), null)
  } catch (err) {
    failures.push(String(err)); console.error(err)
  } finally {
    console.log(failures.length ? `\n${failures.length} 项失败` : '\n全部通过')
    server.close()
    fs.rmSync(tmp, { recursive: true, force: true, maxRetries: 3 })
    app.exit(failures.length ? 1 : 0)
  }
}
