// 干什么：真浏览器 + 临时 Core（e2e/proactive/inline_video_browser.py 起的，库里种了主动卡「卡点成片 24 秒」、一条带一串文件卡的 15 秒成片消息、没有成片的对照消息），
//   在 1200x800 / 1024x680 / 390x844 下断言「视频成果原地播放」（docs/design/inline-video.md）：
//   ① 主动卡：卡片内出现 <video> + 播放键，没有〔打开〕；点播放 → currentTime 前进、页面 hash / 地址不变、没开新页、没有下载事件；
//      视频请求带 Range、回 206，没有整文件 200；播过之后重进页面卡上仍是播放器（「已处理」在后台记了，没收成一行）；
//   ② 聊天里的 15 秒成片：成片内嵌播放（同样 Range → 206），scan.json / plan.md / verify.json / 署名 / README / 接触表 / 说明.docx 折叠成「过程文件 7 个」，点开展开成 8 张文件卡、再点收起；
//   ③ 对照：只有单个文件的消息不折叠；只有横屏 webm 的消息内嵌、比例 16:9；
//   ④ 布局：播放器完整落在视口内、高度 ≤ min(60vh, 460)、宽高比对（竖 9:16 / 横 16:9）、水平居中；读到首帧（readyState ≥ 2）不用先点。
//   每步截图到 OUT/<视口>__<步骤>.png（元素截图：<视口>__<步骤>.png；整页：<视口>__<步骤>__page.png）。
// 怎么跑：不直接跑，走 e2e/proactive/inline_video_browser.py（它起 Core、种数据、传环境变量）。
// 环境变量：IV_URL（临时 Core 地址）、IV_PASS（口令）、IV_SEED（种子 JSON）、IV_MP4（主动卡视频的路径，量文件大小用）、IV_EXPECT（old = 对改前构建只截图不要求通过）、
//   PW（playwright-core 目录）、CHROME（浏览器可执行文件）、OUT（输出目录）
// 只连 127.0.0.1 的临时 Core。退出码：全过 0，否则 1（IV_EXPECT=old 恒 0）。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const url = process.env.IV_URL
assert(url && ['127.0.0.1', 'localhost'].includes(new URL(url).hostname), '只能连本机临时 Core')
const seed = JSON.parse(process.env.IV_SEED || '{}')
const out = process.env.OUT || '/tmp/inline-video-out'
const old = process.env.IV_EXPECT === 'old'
fs.mkdirSync(out, { recursive: true })
const results = []
let vpId = ''
const rec = (name, ok, note = '') => { results.push({ name: `${vpId} ${name}`, ok, note }); console.log(`${ok ? 'PASS' : 'FAIL'} ${vpId} ${name} ${note}`) }
let curPage = null
const step = async (name, fn) => { try { const note = await fn(); rec(name, true, note || '') } catch (e) { rec(name, false, String(e.message || e).slice(0, 400)); await curPage?.screenshot({ path: path.join(out, `${vpId}__FAIL_${results.length}.png`) }).catch(() => {}) } }

const VIEWPORTS = [
  { id: 'd1200x800', w: 1200, h: 800 },
  { id: 'd1024x680', w: 1024, h: 680 },  // Mac 窗口 + 侧栏常驻
  { id: 'm390x844', w: 390, h: 844 },    // 手机竖屏
]
const T = 2

const browser = await chromium.launch({ executablePath: process.env.CHROME || undefined, args: ['--autoplay-policy=no-user-gesture-required'] })
try {
  for (const vp of VIEWPORTS) {
    vpId = vp.id
    const ctx = await browser.newContext({ viewport: { width: vp.w, height: vp.h }, colorScheme: 'dark' })
    const login = await ctx.request.post(new URL('/v1/auth/login', url).href, { data: { passphrase: process.env.IV_PASS, node_id: 'inline-video-qa', platform: 'web' } })
    assert.equal(login.status(), 200, '登录失败')
    const session = { ...await login.json(), base: url.replace(/\/$/, ''), node_id: 'inline-video-qa', saved_at: Date.now() }
    await ctx.addInitScript(({ session }) => { if (window.top !== window) return; localStorage.setItem('pam.theme', 'dark'); localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.naming_asked', '1'); localStorage.setItem('pam.session', JSON.stringify(session)) }, { session })
    const page = await ctx.newPage()
    curPage = page
    const errors = [], downloads = [], media = []
    page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text().slice(0, 200)) })
    page.on('pageerror', (e) => errors.push('pageerror ' + String(e.stack || e).slice(0, 300)))
    page.on('download', (d) => downloads.push(d.suggestedFilename()))
    // 所有取视频文件的请求：状态、Range 请求头、Content-Range
    page.on('response', async (r) => {
      const u = new URL(r.url())
      if (!/^\/v1\/artifacts\/[^/]+\/file$/.test(u.pathname)) return
      const h = await r.request().allHeaders().catch(() => ({}))
      media.push({ id: u.pathname.split('/')[3], inline: u.searchParams.get('inline'), status: r.status(), range: h.range || '', cr: r.headers()['content-range'] || '', ct: r.headers()['content-type'] || '' })
    })
    await page.goto(url)
    await page.waitForSelector('.pw-card', { timeout: 30000 }).catch(async (e) => { await page.screenshot({ path: path.join(out, `${vp.id}__no-card.png`) }); throw e })
    const home = page.url()

    /** 播放器的版式：完整落在视口内、高度上限、宽高比、水平居中 */
    const layout = async (iv, ratioWant) => {
      await iv.scrollIntoViewIfNeeded()
      const m = await iv.evaluate((el) => {
        const r = el.getBoundingClientRect(), p = el.parentElement.getBoundingClientRect(), cs = getComputedStyle(el.parentElement)
        const pl = p.left + parseFloat(cs.paddingLeft), pr = p.right - parseFloat(cs.paddingRight)
        const v = el.querySelector('video')
        return { l: r.left, r: r.right, t: r.top, b: r.bottom, w: r.width, h: r.height, pcx: (pl + pr) / 2, pw: pr - pl, vw: innerWidth, vh: innerHeight, vidW: v?.videoWidth, vidH: v?.videoHeight }
      })
      assert.ok(m.l >= -T && m.r <= m.vw + T, `横向超出视口 ${Math.round(m.l)}..${Math.round(m.r)} / ${m.vw}`)
      assert.ok(m.t >= -T && m.b <= m.vh + T, `没完整落在视口内 ${Math.round(m.t)}..${Math.round(m.b)} / ${m.vh}`)
      assert.ok(m.h <= Math.min(0.6 * m.vh, 460) + T, `太高 ${Math.round(m.h)} > min(60vh,460)=${Math.min(0.6 * m.vh, 460)}`)
      assert.ok(m.w <= m.pw + T, `比卡片内容区还宽 ${Math.round(m.w)} > ${Math.round(m.pw)}`)
      assert.ok(Math.abs((m.l + m.r) / 2 - m.pcx) <= 6, `没水平居中 偏 ${((m.l + m.r) / 2 - m.pcx).toFixed(1)}px`)
      assert.ok(Math.abs(m.w / m.h - ratioWant) <= 0.03, `宽高比不对 ${(m.w / m.h).toFixed(3)} ≠ ${ratioWant.toFixed(3)}`)
      return `${Math.round(m.w)}x${Math.round(m.h)} in ${m.vw}x${m.vh}`
    }
    const firstFrame = (sel) => page.waitForFunction((s) => { const v = document.querySelector(s); return v && (v.readyState >= 2 || v.error) }, sel, { timeout: 60000 })
    const played = async (video, label) => {
      const from = await video.evaluate((v) => v.currentTime)
      await page.waitForFunction((el) => el.currentTime > 0.6, await video.elementHandle(), { timeout: 20000 })
      const t = await video.evaluate((v) => ({ t: v.currentTime, paused: v.paused, controls: v.controls }))
      assert.ok(t.t > from && !t.paused, `${label}：没有在播 ${JSON.stringify(t)}`)
      assert.ok(t.controls, `${label}：播放后没有原生控制条`)
      return t.t
    }
    const noJump = async (label) => {
      assert.equal(page.url(), home, `${label}：地址变了 ${page.url()}`)
      assert.equal(ctx.pages().length, 1, `${label}：开了新页`)
      assert.equal(downloads.length, 0, `${label}：触发了下载 ${downloads}`)
    }
    const ranged = (id, label) => {
      const rs = media.filter((m) => m.id === id && m.inline === '1')
      assert.ok(rs.length > 0, `${label}：没有取过这个视频的 /file?inline=1`)
      assert.deepEqual([...new Set(rs.map((m) => m.status))], [206], `${label}：状态不都是 206 ${JSON.stringify(rs.map((m) => [m.status, m.range, m.cr]))}`)
      assert.ok(rs.every((m) => /^bytes=\d*-\d*$/.test(m.range)), `${label}：有请求没带 Range ${JSON.stringify(rs.map((m) => m.range))}`)
      assert.ok(rs.every((m) => m.ct.startsWith('video/')), `${label}：类型不对 ${rs[0].ct}`)
      return `${rs.length} 个请求 ${[...new Set(rs.map((m) => m.range))].slice(0, 4).join(' ')}`
    }
    const bytes = fs.existsSync(process.env.IV_MP4 || '') ? fs.statSync(process.env.IV_MP4).size : 0

    // ---------- ① 主动卡里的成片 ----------
    const card = page.locator('.pw-card', { hasText: '24 秒' }).first()
    await card.scrollIntoViewIfNeeded().catch(() => {})
    await page.waitForTimeout(800)
    await card.screenshot({ path: path.join(out, `${vp.id}__card_before_play.png`) }).catch(() => {})
    await page.screenshot({ path: path.join(out, `${vp.id}__card_before_play__page.png`) })
    await step('card: 卡片内出现 <video> + 播放键，没有〔打开〕', async () => {
      assert.equal(await card.locator('.iv video').count(), 1, '卡里没有 <video>')
      assert.equal(await card.locator('.iv-play').count(), 1, '没有播放键')
      assert.equal(await card.getByRole('button', { name: '打开', exact: true }).count(), 0, '卡上还有〔打开〕')
    })
    await step('card: 没点就读到首帧（海报），竖屏 1080x1920', async () => {
      await firstFrame('.pw-card .iv video')
      const m = await card.locator('.iv video').evaluate((v) => ({ err: v.error && v.error.code, w: v.videoWidth, h: v.videoHeight, rs: v.readyState, d: v.duration, t: v.currentTime }))
      assert.equal(m.err, null, `视频解码出错 code=${m.err}（浏览器可能不带 H.264）`)
      assert.ok(m.w === 1080 && m.h === 1920 && m.rs >= 2, JSON.stringify(m))
      assert.ok(m.t < 0.2, `海报不在开头 t=${m.t}`)
      return JSON.stringify(m)
    })
    await step('card: 版式（完整在视口内、高度封顶、9:16、居中）', () => layout(card.locator('.iv'), 1080 / 1920))
    await step('card: 点播放 → 原地播（currentTime 前进，不跳页 / 不开新页 / 不下载）', async () => {
      await card.locator('.iv-play').click()
      const t = await played(card.locator('.iv video'), 'card')
      await noJump('card')
      await card.screenshot({ path: path.join(out, `${vp.id}__card_playing.png`) })
      await page.screenshot({ path: path.join(out, `${vp.id}__card_playing__page.png`) })
      return `currentTime=${t.toFixed(2)}`
    })
    await step('card: 视频请求都是 Range → 206，没有整文件 200', async () => {
      const id = seed.card.artifact_id
      const note = ranged(id, 'card')
      const first = media.find((m) => m.id === id)
      return `${note}${bytes ? ` · 文件 ${bytes} B` : ''} · 首个 ${first.range} → ${first.cr}`
    })
    await step('card: 播过之后「已处理」在后台记了，重进页面卡上仍是播放器', async () => {
      await page.waitForTimeout(800)
      await page.reload()
      await page.waitForSelector('.pw-card', { timeout: 30000 })
      const c2 = page.locator('.pw-card', { hasText: '24 秒' }).first()
      await c2.scrollIntoViewIfNeeded()
      await c2.locator('.iv video').waitFor({ state: 'attached', timeout: 15000 }).catch(() => {})  // 视频元素进视口才挂（IntersectionObserver）
      assert.equal(await c2.locator('.iv video').count(), 1, '重进后卡上没有播放器')
      assert.equal(await c2.locator('.iv-play').count(), 1, '重进后没有播放键')
      assert.equal(await c2.getByRole('button', { name: '打开', exact: true }).count(), 0, '重进后卡上又出现〔打开〕')
      await firstFrame('.pw-card .iv video')
      await c2.screenshot({ path: path.join(out, `${vp.id}__card_after_reload.png`) }).catch(() => {})
    })

    // ---------- ② 聊天里的 15 秒成片 + 一串文件卡 ----------
    const msg = page.locator('.msg', { hasText: '成片 15 秒版在下面' }).first()
    await msg.scrollIntoViewIfNeeded().catch(() => {})
    await page.waitForTimeout(800)
    await msg.screenshot({ path: path.join(out, `${vp.id}__chat_files_before_play.png`) }).catch(() => {})
    await page.screenshot({ path: path.join(out, `${vp.id}__chat_files_before_play__page.png`) })
    await step('chat: 成片内嵌，其余 7 个文件折叠成「过程文件 7 个」', async () => {
      assert.equal(await msg.locator('.iv video').count(), 1, '成片没内嵌')
      assert.equal(await msg.locator('.file-card').count(), 1, `折叠前应只有成片这一张文件卡，实际 ${await msg.locator('.file-card').count()}`)
      const head = msg.locator('.proc-fold-head')
      assert.equal(await head.count(), 1, '没有折叠行')
      const txt = (await head.innerText()).trim()
      assert.ok(txt.includes('过程文件 7 个'), `折叠行文字不对：${txt}`)
      assert.equal(await head.getAttribute('aria-expanded'), 'false')
      return txt
    })
    await step('chat: 成片版式（竖屏 9:16 居中不出界）', async () => { await firstFrame('.msg .iv video'); return layout(msg.locator('.iv'), 1080 / 1920) })
    await step('chat: 点开「过程文件」展开成 8 张文件卡，再点收起', async () => {
      const head = msg.locator('.proc-fold-head')
      await head.click()
      assert.equal(await head.getAttribute('aria-expanded'), 'true')
      assert.equal(await msg.locator('.file-card').count(), 8, `展开后应是 8 张，实际 ${await msg.locator('.file-card').count()}`)
      const names = (await msg.locator('.file-card .file-name').allInnerTexts()).join(' | ')
      for (const n of ['scan.json', '剪辑计划', '署名', 'README', '接触表', 'verify']) assert.ok(names.includes(n) || names.toLowerCase().includes(n.toLowerCase()), `展开后没有 ${n}：${names}`)
      await msg.screenshot({ path: path.join(out, `${vp.id}__chat_files_expanded.png`) })
      await page.screenshot({ path: path.join(out, `${vp.id}__chat_files_expanded__page.png`) })
      await head.click()
      assert.equal(await msg.locator('.file-card').count(), 1, '收起后应只剩成片')
      return names
    })
    await step('chat: 点播放 → 原地播，Range → 206，不跳页', async () => {
      await msg.locator('.iv-play').click()
      const t = await played(msg.locator('.iv video'), 'chat')
      await noJump('chat')
      await msg.screenshot({ path: path.join(out, `${vp.id}__chat_files_playing.png`) })
      await page.screenshot({ path: path.join(out, `${vp.id}__chat_files_playing__page.png`) })
      const ids = (await msg.locator('.iv video').evaluate((v) => v.currentSrc)).match(/artifacts\/([^/]+)\/file/)[1]
      return `currentTime=${t.toFixed(2)} · ${ranged(ids, 'chat')}`
    })

    // ---------- ③ 对照 ----------
    await step('control: 只有一个文件的消息不折叠（没有成片）', async () => {
      const m = page.locator('.msg', { hasText: '另外整理了一份报告' }).first()
      await m.scrollIntoViewIfNeeded()
      assert.equal(await m.locator('.file-card').count(), 1)
      assert.equal(await m.locator('.proc-fold-head, .iv').count(), 0)
      await m.screenshot({ path: path.join(out, `${vp.id}__control_doc_only.png`) })
    })
    await step('control: 横屏 webm 内嵌，16:9 居中', async () => {
      const m = page.locator('.msg', { hasText: '横屏样片在这里' }).first()
      await m.scrollIntoViewIfNeeded()
      assert.equal(await m.locator('.iv video').count(), 1)
      assert.equal(await m.locator('.proc-fold-head').count(), 0)
      await page.waitForFunction(() => [...document.querySelectorAll('.iv video')].some((v) => v.videoWidth === 1280), null, { timeout: 60000 })
      const note = await layout(m.locator('.iv'), 16 / 9)
      await m.screenshot({ path: path.join(out, `${vp.id}__control_wide.png`) })
      return note
    })

    console.log(vp.id, 'console errors:', JSON.stringify(errors.slice(0, 4)))
    await ctx.close()
  }
} finally { await browser.close() }
fs.writeFileSync(path.join(out, 'result.json'), JSON.stringify(results, null, 2))
const bad = results.filter((r) => !r.ok)
console.log(`\n${results.length - bad.length}/${results.length} 项通过${old ? '（IV_EXPECT=old：只截图，不要求通过）' : ''}`)
process.exit(old || !bad.length ? 0 : 1)
