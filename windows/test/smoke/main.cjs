// 真起 Electron 跑一遍 dist/main.js：没有任何入口 → 包内分流页（app://familiar，假 web）→ 选入口换到本地假站点 → 桥接各项 → 重新配置回到分流页。
// userData / HOME / 包内 Core 都指到临时目录，外链只记录不真开。npm run smoke（需要能跑 Electron 的桌面环境；CI 不跑）
const http = require('node:http')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const electron = require('electron')
const { app, BrowserWindow, shell } = electron

const SITE = `<!doctype html><script type="module">
const out = {}
window.addEventListener('keydown', (e) => { if (e.ctrlKey && e.key === 'n') window.__newSide = (window.__newSide || 0) + 1 })
try { window.pamNative = { setSession() {} }; out.assignPamNative = typeof window.pamNative.setSession } catch (e) { out.assignPamNative = 'threw: ' + e.message }
out.nativeAtLoad = window.__PAM_NATIVE__ ? { platform: window.__PAM_NATIVE__.platform, node_id: window.__PAM_NATIVE__.node_id, firstOpen: window.__PAM_NATIVE__.firstOpen } : null
const pam = window.webkit.messageHandlers.pam
out.save = await pam.postMessage({ type: 'session.save', session: { base: location.origin, token: 'tok-smoke', node_id: 'win-smoke', saved_at: 1 } })
out.badUrl = await pam.postMessage({ type: 'url.open', url: 'file:///etc/passwd' })
out.morning = await window.pamWindows.getMorningOptInDone()
window.__out = out
</script>`
const FIRST_OPEN = `<!doctype html><script>
window.__first = { native: window.__PAM_NATIVE__ ? { firstOpen: window.__PAM_NATIVE__.firstOpen, capabilities: window.__PAM_NATIVE__.capabilities, session: window.__PAM_NATIVE__.session } : null }
</script>`

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'familiar-win-smoke-'))
const userData = path.join(tmp, 'userData')
process.env.HOME = path.join(tmp, 'home')
process.env.USERPROFILE = process.env.HOME
process.env.PAM_CORE_RUNTIME = path.join(tmp, 'Core')
fs.mkdirSync(path.join(process.env.PAM_CORE_RUNTIME, 'web'), { recursive: true })
fs.writeFileSync(path.join(process.env.PAM_CORE_RUNTIME, 'web', 'index.html'), FIRST_OPEN)
fs.writeFileSync(path.join(process.env.PAM_CORE_RUNTIME, 'locale'), 'zh')
delete process.env.PAM_WEB_URL
app.setPath('userData', userData)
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

// 假站点同时要装成一个「连得上的 Core」：entry.ts 的 probeEntry 只接收 health JSON（ok === true 且带 core_id 或 relay === true），
// 只回网页的话分流页「我已经有入口」一律判 unreachable（12-11 登录体系重写时把这道门槛加进 probeEntry 的）。
const server = http.createServer((req, res) => {
  if (String(req.url ?? '').startsWith('/v1/health')) {
    res.setHeader('content-type', 'application/json')
    res.end(JSON.stringify({ ok: true, core_id: 'smoke-core', role: 'primary' }))
    return
  }
  res.setHeader('content-type', 'text/html')
  res.end(SITE)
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
    const out = await until(() => js(win, 'window.__out'))
    check('「我已经有入口」后窗口换到那个入口', chosen?.ok === true && win.webContents.getURL() === site, { chosen, url: win.webContents.getURL() })
    check('入口存下了', fs.readFileSync(path.join(userData, 'entry.json'), 'utf8').includes(site), null)
    check('web 能给 window.pamNative 赋值', out?.assignPamNative === 'function', out?.assignPamNative)
    check('__PAM_NATIVE__ 在页面脚本前就在、入口页不是分流页', out?.nativeAtLoad?.platform === 'windows' && /^win-/.test(out?.nativeAtLoad?.node_id ?? '') && out?.nativeAtLoad?.firstOpen === false, out?.nativeAtLoad)
    check('session.save 收下嵌套的 session', out?.save?.ok === true, out?.save)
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
    await wait(300)
    check('window.open 不开新窗口、http(s) 交浏览器', BrowserWindow.getAllWindows().length === before && opened.includes('https://example.com/x'), { opened })
    const evil = site.replace(/\/$/, '') + '@evil.example/'
    await js(win, `location.href = ${JSON.stringify(evil)}; 1`)
    await wait(500)
    check('带 user-info 的前缀绕过被挡、留在原站', win.webContents.getURL() === site && opened.includes(evil), { url: win.webContents.getURL(), opened })
    await js(win, "location.href = 'app://familiar/index.html'; 1")
    await wait(300)
    check('入口页不能自己跳回包内页', win.webContents.getURL() === site, win.webContents.getURL())

    const r2 = await js(win, 'window.pamWindows.reconfigureClearLocal()')
    // 入口文件不会被删掉：pam:reconfigure-clear 清完会话与入口就 go(分流页)，main.ts 的 navigate() 又把分流页 saveEntry 回 entry.json
    // （store.ts:145 的注释同义：清的是「选过的入口」，不是入口这个文件）。真正要断的是旧站点地址不再出现。
    const entryAfter = fs.existsSync(path.join(userData, 'entry.json')) ? fs.readFileSync(path.join(userData, 'entry.json'), 'utf8') : ''
    check('pam:reconfigure-clear 删会话和入口（入口改回分流页，旧站点地址不在了）', r2?.ok === true && !fs.existsSync(path.join(userData, 'session.json')) && !entryAfter.includes(site), { r2, entryAfter })
    const back = await until(() => win.webContents.getURL().startsWith('app://familiar/') && js(win, 'window.__first'))
    check('重新配置后回到分流页、没有旧会话', back?.native?.firstOpen === true && back?.native?.session === null, back)
    check('node_id 保留', fs.existsSync(path.join(userData, 'node.json')), null)
    check('没碰真实 ~/.pam-solo', !fs.existsSync(path.join(process.env.HOME, '.pam-solo', 'config.toml')), null)
  } catch (err) {
    failures.push(String(err)); console.error(err)
  } finally {
    console.log(failures.length ? `\n${failures.length} 项失败` : '\n全部通过')
    server.close()
    fs.rmSync(tmp, { recursive: true, force: true })
    app.exit(failures.length ? 1 : 0)
  }
}
