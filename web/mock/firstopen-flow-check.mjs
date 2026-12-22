// 干什么：未登录的新用户走一遍「登录页 → 入口选择 → 各子页 → 朋友分享落地页」，断言每一步都有回头的路、没有闪聊天壳、错误提示会跟着输入清掉
//         （线上网页冒烟 2026-11-15 的 P0-1 / P0-2 / B2 / B3 / B6 / D9 的回归）。网页端没有壳，口令预检做不了，落地页必须明说「还没有核对」。
// 怎么跑（web/ 下，已 build:zh）：PW=<playwright-core 目录> CHROME=<浏览器> MOCK_URL=http://127.0.0.1:<端口>/ node mock/firstopen-flow-check.mjs <输出目录>
//   visual_all.sh 里自动跑（用 MOCK_APPROVAL 那个 mock，只当静态页面和普通 Core 用，/v1/health 和登录接口在页面里被拦成「公网私人 Familiar」的样子）。
// 需要：web/node_modules、playwright-core；只连本机 mock，不连线上 Core；中继 /join /wait 用页面里的假响应。
// 退出码：失败的断言数。
import { createRequire } from 'node:module'
import fs from 'node:fs'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const out = process.argv.slice(2).find((a) => !a.startsWith('--')) || 'screenshots/firstopen-flow'
const BASE = (process.env.MOCK_URL || 'http://127.0.0.1:18811/').replace(/\/?$/, '/')
fs.mkdirSync(out, { recursive: true })

const FAKE_CODE = 'FAMILIAR-QAQA-QAQA-QAQA-QAQA'
const MAC_UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15'
const PHONE_UA = 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Mobile Safari/537.36'
let fails = 0
const ok = (cond, msg) => { if (cond) console.log('  ✓', msg); else { fails++; console.log('  ✗', msg) } }
const text = (p) => p.evaluate(() => document.body.innerText)
const has = (p, s, ms = 8000) => p.getByText(s, { exact: false }).first().waitFor({ timeout: ms }).then(() => true, () => false)
const absent = async (p, s, ms = 1500) => { await p.waitForTimeout(ms); return (await text(p)).includes(s) === false }
const click = (p, name) => p.getByRole('button', { name, exact: false }).first().click({ timeout: 8000 })

const browser = await chromium.launch({ executablePath: process.env.CHROME || undefined, headless: true })

/** 公网私人 Familiar：/v1/health 带 new_device=invite，没有保存的会话时登录接口回 401（新设备要确认）；中继 /join 发一个假加入码，/wait 一直挂着 */
async function open({ scheme = 'dark', ua, mobile = !!ua, width = 1280, height = 800, slow = 0 } = {}) {
  const ctx = await browser.newContext({ viewport: { width, height }, colorScheme: scheme, reducedMotion: 'reduce', ...(ua ? { userAgent: ua } : {}), ...(mobile ? { isMobile: true, hasTouch: true } : {}) })
  await ctx.addInitScript(() => {
    localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.naming_asked', '1')
    // 每 30 ms 记一次首屏文字和有没有聊天输入框：B6 要求登录页出来之前不能出现聊天壳
    window.__seen = []
    setInterval(() => window.__seen.push({ txt: (document.body?.innerText || '').slice(0, 300), ta: !!document.querySelector('textarea') }), 30)
  })
  const page = await ctx.newPage()
  // slow：模拟线上的网络延迟（health 和登录各慢这么多毫秒），不然本机 mock 太快，登录页几十毫秒就出来，闪不闪聊天壳看不出来
  const late = (r, o) => setTimeout(() => r.fulfill(o), slow)
  await page.route('**/v1/health', (r) => late(r, { json: { ok: true, core_id: 'heyi', new_device: 'invite', owner_configured: true } }))
  await page.route('**/v1/auth/login', (r) => late(r, { status: 401, json: { error: { code: 'unauthorized' } } }))
  await page.route('**/join', (r) => r.fulfill({ json: { code: 'J-7f3a91c2', expires_in: 1800 } }))
  await page.route('**/wait?**', () => { /* 一直挂着：只看页面 */ })
  await page.goto(BASE)
  return { ctx, page }
}

console.log('== 1 登录页 → 入口选择页有「← 返回」，每个子页再返回，都能回到登录页（P0-1）')
{
  const { ctx, page } = await open({ slow: 700 })
  ok(await has(page, '这是一台私人的 Familiar', 15000), '未登录先看到「这是一台私人的 Familiar」')
  const seen = await page.evaluate(() => window.__seen)
  const flashed = seen.filter((s) => /晚上好|正在连接|有什么能让我帮忙/.test(s.txt) || s.ta)
  ok(seen.length >= 30, `采样覆盖了加载阶段（${seen.length} 次，网络慢 700 ms × 2）`)
  ok(flashed.length === 0, `登录页出来之前没有闪过聊天壳（采样 ${seen.length} 次，闪的 ${flashed.length} 次）`)
  await page.screenshot({ path: `${out}/1-gate.png` })
  await click(page, '扫码、粘贴加入链接或换个地址')
  ok(await has(page, '开始使用 Familiar'), '进入「开始使用 Familiar」四选一')
  ok(await page.getByRole('button', { name: '返回' }).count() === 1, '四选一页有「← 返回」')
  await page.screenshot({ path: `${out}/1-choose.png` })
  for (const sub of ['接上我的服务器', '已有 Familiar，添加这台设备', '使用朋友分享的算力', '我没有服务器']) {
    await click(page, sub)
    ok(await page.getByRole('button', { name: '返回' }).count() >= 1, `「${sub}」子页有「← 返回」`)
    await click(page, '返回')
    ok(await has(page, '开始使用 Familiar'), `「${sub}」返回回到四选一`)
  }
  await click(page, '返回')
  ok(await has(page, '这是一台私人的 Familiar'), '四选一页「← 返回」回到登录页')
  ok(await has(page, '用口令登录'), '登录页的口令登录入口还在')
  await click(page, '扫码、粘贴加入链接或换个地址')
  ok(await has(page, '开始使用 Familiar'), '返回登录页后还能再进入四选一（不是死循环也不是一次性的）')
  await ctx.close()
}

console.log('== 2 朋友分享落地页：有返回 / 取消、说清下一步、不假装已核对；取消后不再被拉回（P0-2 / B3）')
{
  const { ctx, page } = await open({ ua: MAC_UA, mobile: false })
  await click(page, '扫码、粘贴加入链接或换个地址')
  await click(page, '使用朋友分享的算力')
  await page.locator('input').first().fill(`朋友说：用 Familiar 打开 https://familiar.yoliyoli.uk/s#${FAKE_CODE}`)
  await click(page, '连接')
  ok(await has(page, '朋友分享了算力给你'), '粘贴格式对的口令进到落地页')
  const t = await text(page)
  ok(/还没有核对|正在确认口令/.test(t), '落地页明说「口令还没有核对」或正在核对（浏览器支持预检时），没让人以为已通过')
  ok(/FAMILIAR-QAQA-…-QAQA/.test(t), '落地页写出是哪条口令（缩写）')
  ok(/下一步/.test(t), '落地页写了下一步')
  ok(await page.getByRole('button', { name: '返回' }).count() >= 1, '落地页有「← 返回」')
  ok(await page.getByRole('button', { name: '换一个' }).count() === 1, '落地页有「换一个口令」')
  ok(!/token|Core|中继|数据空间/.test(t), '落地页没有 token / Core / 中继 / 数据空间')
  ok(await page.evaluate(() => !!localStorage.getItem('pam.share.pending')), '粘贴后口令暂存在浏览器里（前提）')
  await page.screenshot({ path: `${out}/2-landing.png` })
  await click(page, '返回')
  ok(await has(page, '开始使用 Familiar'), '落地页「← 返回」回到四选一')
  ok(await page.evaluate(() => !localStorage.getItem('pam.share.pending')), '返回后暂存的口令已清掉')
  // 刷新后再进入口选择：不会被口令拉回落地页
  await page.reload()
  await click(page, '扫码、粘贴加入链接或换个地址')
  ok(await has(page, '开始使用 Familiar'), '刷新后回到登录页并能进四选一')
  ok(await absent(page, '朋友分享了算力给你', 2500), '刷新后四选一页不会自己跳回落地页')
  // 用户自己再粘贴同一个口令：照常进落地页
  await click(page, '使用朋友分享的算力')
  await page.locator('input').first().fill(FAKE_CODE)
  await click(page, '连接')
  ok(await has(page, '朋友分享了算力给你'), '重新粘贴同一个口令还能进落地页')
  await click(page, '换一个')
  ok(await has(page, '粘贴朋友给你的口令'), '「换一个口令」回到口令输入页')
  ok(await page.evaluate(() => !localStorage.getItem('pam.share.pending')), '「换一个口令」同样清掉暂存口令')
  await ctx.close()
}

console.log('== 2b Linux 电脑浏览器落地页：说清没有客户端，给出路')
{
  const { ctx, page } = await open() // 无头 Chromium 默认就是 Linux
  await click(page, '扫码、粘贴加入链接或换个地址')
  await click(page, '使用朋友分享的算力')
  await page.locator('input').first().fill(FAKE_CODE)
  await click(page, '连接')
  ok(await has(page, '朋友分享了算力给你'), 'Linux 浏览器进落地页')
  ok(/暂时没有 Familiar 客户端/.test(await text(page)), 'Linux 落地页说明没有客户端')
  ok(await page.getByRole('button', { name: '我有自己的服务器' }).count() === 1, 'Linux 落地页有「我有自己的服务器」出口')
  await ctx.close()
}

console.log('== 3 手机浏览器落地页：说清先去电脑上配置')
{
  const { ctx, page } = await open({ ua: PHONE_UA, width: 390, height: 844 })
  await click(page, '扫码、粘贴加入链接或换个地址')
  await click(page, '使用朋友分享的算力')
  await page.locator('input').first().fill(FAKE_CODE)
  await click(page, '连接')
  ok(await has(page, '朋友分享了算力给你'), '手机上也进落地页')
  const t = await text(page)
  ok(/请先在电脑上打开 Familiar 完成配置/.test(t), '手机落地页说「请先在电脑上打开 Familiar 完成配置」')
  ok(await page.getByRole('button', { name: '返回' }).count() >= 1, '手机落地页有「← 返回」')
  ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), '手机 390 宽没有横向溢出')
  await page.screenshot({ path: `${out}/3-landing-phone.png` })
  await ctx.close()
}

console.log('== 4 「接上我的服务器」页：红字提示改输入后清除（B2）')
{
  const { ctx, page } = await open()
  await click(page, '扫码、粘贴加入链接或换个地址')
  await click(page, '接上我的服务器')
  ok(await has(page, '复制命令'), '出了安装命令')
  const input = page.getByPlaceholder('粘贴终端里的链接')
  await input.fill('乱码 hello')
  await click(page, '用链接加入')
  ok(await has(page, '这不是 Familiar 的加入链接'), '乱码提示「这不是 Familiar 的加入链接」')
  await input.fill('乱码 hello 2')
  ok(await absent(page, '这不是 Familiar 的加入链接', 300), '改了输入框，提示就清掉了')
  await ctx.close()
}

console.log('== 5 浅色模式：次级按钮、代码块、输入框有边线看得见（D9 / D4）')
{
  const { ctx, page } = await open({ scheme: 'light' })
  await click(page, '扫码、粘贴加入链接或换个地址')
  const sec = await page.evaluate(() => { const b = [...document.querySelectorAll('.first-run .btn')].find((x) => x.textContent.includes('接上我的服务器')); return getComputedStyle(b).boxShadow })
  ok(/inset/.test(sec) && !/rgba\(0, 0, 0, 0\)/.test(sec), `浅色下次级按钮有描边（${sec.slice(0, 60)}）`)
  await page.screenshot({ path: `${out}/5-choose-light.png` })
  await click(page, '接上我的服务器')
  await has(page, '复制命令')
  const cmd = await page.evaluate(() => { const c = document.querySelector('.first-run .set-row'); const i = document.querySelector('.first-run input.form-input'); return { cb: getComputedStyle(c).borderTopWidth + ' ' + getComputedStyle(c).borderTopColor, ib: getComputedStyle(i).borderTopWidth + ' ' + getComputedStyle(i).borderTopColor, ih: getComputedStyle(i).height } })
  ok(/^1px (?!rgba\(0, 0, 0, 0\))/.test(cmd.cb), `代码块有边线（${cmd.cb}）`)
  ok(/^1px (?!rgba\(0, 0, 0, 0\))/.test(cmd.ib) && cmd.ih === '40px', `输入框是统一样式（${cmd.ib}，高 ${cmd.ih}）`)
  await page.screenshot({ path: `${out}/5-own-light.png` })
  await ctx.close()
}

console.log('== 6 「我没有服务器」三步说明有序号（D7）')
{
  const { ctx, page } = await open({ scheme: 'light' })
  await click(page, '扫码、粘贴加入链接或换个地址')
  await click(page, '我没有服务器')
  // 伪元素里的计数器读不出数字（computed 值是 counter(fr-step)），所以核对规则生效 + 圆圈宽高，数字看截图 6-noserver.png
  const marks = await page.evaluate(() => [...document.querySelectorAll('ol.fr-steps > li')].map((li) => { const c = getComputedStyle(li, '::before'); return `${c.content}|${c.width}|${getComputedStyle(li).counterIncrement}` }))
  ok(marks.length === 3 && marks.every((m) => m === 'counter(fr-step)|22px|fr-step 1'), `三步说明每一步前有序号圆圈 ${marks[0]}`)
  await page.screenshot({ path: `${out}/6-noserver.png` })
  await ctx.close()
}

console.log('== 7 点「连接」后有进度说明，不让人以为卡死（D3）')
{
  const { ctx, page } = await open()
  await page.route('https://qa-fake-host.invalid/**', () => { /* 挂着不回：看「连接中」那段时间页面写了什么 */ })
  await click(page, '扫码、粘贴加入链接或换个地址')
  await click(page, '已有 Familiar，添加这台设备')
  await page.locator('input').first().fill('https://qa-fake-host.invalid/')
  await page.getByPlaceholder('登录口令').fill('qa-fake')
  await click(page, '连接')
  ok(await has(page, '连接中…', 3000), '按钮变成「连接中…」')
  await ctx.close()
}

await browser.close()
console.log(fails ? `失败 ${fails} 项` : '全部通过')
process.exit(fails)
