// 检查聊天过程、卡片、助手面板、长旁聊与主动发现，输出截图和检查结果。
// 运行：PW=<playwright-core 目录> CHROME=<Chromium 路径> MOCK_URL=http://127.0.0.1:18971/ node mock/polish-shot.mjs <输出目录>
// 需要：在 web 下以 MOCK_POLISH=1 MOCK_MODULES=full MOCK_DEN=1 MOCK_DIST=dist-nogroup PORT=18971 node mock/server.mjs 启动中文 mock。
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const base = new URL(process.env.MOCK_URL || 'http://127.0.0.1:18971/')
assert(['127.0.0.1', 'localhost'].includes(base.hostname), '只允许本机 mock')
const out = process.argv[2] || 'web/screenshots/polish'
const views = [
  { name: 'desktop', width: 1280, height: 600 },
  { name: 'mac-bridge', width: 1440, height: 810, native: true },
  { name: 'touch', width: 390, height: 844, touch: true },
  { name: 'compact-dark', width: 320, height: 568, touch: true, dark: true },
]
fs.mkdirSync(out, { recursive: true })
const login = await fetch(new URL('/v1/auth/login', base), {
  method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ passphrase: process.env.MOCK_PASS ?? 'muse' }),
})
assert.equal(login.status, 200, 'mock 登录失败')
const auth = await login.json()
const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
const report = []
const forbidden = /staged sip_|job_fixture|job_id|cron\.list|仅供内部检查|你点了我才做|为什么先问|看到了：|备好了：|（这个任务）/

async function inspect({ name, width, height, native, touch, dark }) {
  const theme = dark ? 'dark' : 'light'
  const ctx = await browser.newContext({ viewport: { width, height }, colorScheme: theme, isMobile: !!touch, hasTouch: !!touch })
  const session = { ...auth, base: base.origin, node_id: `polish-${name}`, saved_at: Date.now() }
  await ctx.addInitScript(({ theme, session, native }) => {
    localStorage.setItem('pam.theme', theme)
    localStorage.setItem('pam.naming_asked', '1')
    localStorage.setItem('pam.disclosure_v1', '1')
    localStorage.setItem('pam.session', JSON.stringify(session))
    if (native) {
      window.webkit = { messageHandlers: { pam: { postMessage: async () => null } } }
      window.__PAM_NATIVE__ = { platform: 'macos', session }
    }
  }, { theme, session, native })
  const page = await ctx.newPage()
  page.setDefaultTimeout(8000)
  const row = { name, width, height, shots: [], failures: [], edges: {} }
  report.push(row)
  page.on('pageerror', e => row.failures.push(e.message))
  const el = selector => page.locator(selector)
  const resize = async (width, height) => {
    await page.setViewportSize({ width, height })
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))))
  }
  const shot = async id => {
    const file = `${id}__${name}.png`
    await page.screenshot({ path: path.join(out, file), animations: 'disabled' })
    row.shots.push(file)
  }
  const check = async (id, run) => {
    try {
      await run()
      const overflow = await page.evaluate(() => {
        const root = document.getElementById('root')
        return Math.max(root.scrollWidth - root.clientWidth, root.scrollHeight - root.clientHeight, document.documentElement.scrollWidth - innerWidth)
      })
      assert(overflow <= 1, `窗口外溢 ${overflow}px`)
    } catch (error) {
      row.failures.push(`${id} ${error.message.split('\n')[0]}`)
      await shot(`fail-${id}`)
      await page.keyboard.press('Escape')
    }
  }
  const edge = async (id, latest = false) => {
    // 折叠、转屏和滚动后先让 ResizeObserver 与滚动事件落到同一帧，再量可见边界。
    const state = await el('.thread').evaluate(async t => {
      await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))
      const box = t.getBoundingClientRect(), reply = t.querySelector('#msg-polish_reply .bubble')
      const text = document.createRange()
      text.selectNodeContents(reply)
      const line = text.getBoundingClientRect()
      const tools = document.querySelector('.thread-tools').getBoundingClientRect()
      const user = t.querySelector('#msg-polish_user .bubble').getBoundingClientRect()
      return {
        above: t.hasAttribute('data-above'), below: t.hasAttribute('data-below'), masked: getComputedStyle(t).maskImage !== 'none',
        top: t.scrollTop, remaining: t.scrollHeight - t.clientHeight - t.scrollTop,
        textTop: line.top - box.top, textBottom: box.bottom - line.bottom, toolsGap: tools.top - box.bottom,
        userVisible: box.bottom - user.top, userHeight: user.height,
      }
    })
    row.edges[id] = state
    assert(state.toolsGap >= -1, `${id} 消息区与操作栏重叠`)
    assert(state.above === (state.top > 1) && state.below === (state.remaining > 1), `${id} 渐隐方向与实际滚动位置不符`)
    assert(state.masked === (state.above || state.below), `${id} 滚动边缘存在硬切或残留遮罩`)
    if (latest) {
      assert(state.remaining <= 1 && state.textTop >= -1 && state.textBottom >= -1, `${id} 最新回复没有完整显示`)
    }
  }
  const history = async (suffix = '') => {
    // 复现小屏原图：让操作栏上边缘恰好穿过用户气泡第一行文字，不能只测远离边缘的按钮。
    const initial = await el('#msg-polish_user .bubble').evaluate(bubble => {
      const t = bubble.closest('.thread')
      t.scrollTop += bubble.getBoundingClientRect().top + 22 - t.getBoundingClientRect().bottom
      return t.getBoundingClientRect().bottom - bubble.getBoundingClientRect().top
    })
    const id = `history${suffix}`
    assert(Math.abs(initial - 22) <= 1, `${id} 未复现气泡跨越下边缘`)
    await page.waitForFunction(() => {
      const end = document.querySelector('.thread').getBoundingClientRect().bottom
      const bubble = document.querySelector('#msg-polish_user .bubble').getBoundingClientRect()
      return bubble.top >= end - 1 || bubble.bottom <= end + 1
    }, null, { timeout: 2000 })
    await edge(id)
    const { userVisible, userHeight } = row.edges[id]
    assert(userVisible <= 1 || userVisible >= userHeight - 1, `${id} 用户气泡被截断`)
    assert(Math.abs(userVisible - initial) <= userHeight, `${id} 停滚后跳离原消息`)
    await shot(id)
    // 桌面单行回复很短，气泡完全露出后可能已进入「跳到最新」的隐藏区。
    if (row.edges[id].remaining < 80) await el('.thread').evaluate(t => { t.scrollTop = t.scrollHeight - t.clientHeight - 160 })
    const jump = el('.thread-tools .jump.show .jump-btn')
    await jump.waitFor()
    const layout = await page.evaluate(() => {
      const box = s => document.querySelector(s).getBoundingClientRect()
      const thread = box('.thread'), fab = box('.thread-tools .insp-fab'), jump = box('.jump-btn')
      return { threadEnd: thread.bottom, toolsTop: Math.min(fab.top, jump.top), gap: jump.left - fab.right }
    })
    if (!suffix) row.history = layout
    assert(layout.threadEnd <= layout.toolsTop + 1 && layout.gap >= 0, `${id} 历史消息被操作栏覆盖`)
    if (touch) await jump.tap()
    else await jump.click()
    await page.waitForFunction(() => {
      const t = document.querySelector('.thread')
      return t.scrollHeight - t.scrollTop - t.clientHeight <= 1 && !document.querySelector('.jump.show')
    })
    await edge(`latest${suffix}`, true)
    await shot(`latest${suffix}`)
  }
  try {
    await page.goto(new URL('#/chat', base).href)
    await el('#msg-polish_reply').waitFor()
    await check('sidebar', async () => {
      if (touch) await el('.tb-hamburger').tap()
      const sides = el('.sb-sides'), settings = el('.sb-settings')
      await settings.waitFor()
      await el('.sb-load-more').waitFor()
      if (native) assert(await el('.sidebar[data-mac]').count(), '没有进入原生壳样式')
      const top = (await settings.boundingBox()).y
      row.batches = [await sides.locator('.sb-side-row').count()]
      for (const count of [60, 80]) {
        await sides.evaluate(e => { e.scrollTop = e.scrollHeight })
        await page.waitForFunction(n => document.querySelectorAll('.sb-sides .sb-side-row').length >= n, count)
        row.batches.push(await sides.locator('.sb-side-row').count())
      }
      assert.deepEqual(row.batches, [30, 60, 80])
      const last = sides.locator('.sb-side-row > button').last()
      await last.scrollIntoViewIfNeeded()
      const [box, foot] = await Promise.all([last.boundingBox(), settings.boundingBox()])
      assert(Math.abs(foot.y - top) <= 1 && foot.y + foot.height <= height && box.y + box.height <= foot.y + 1, '旁聊越过设置或底栏发生位移')
      await shot('sidebar')
      await last.click({ trial: true })
      await settings.click({ trial: true })
      if (touch) await el('.sb-close').tap()
    })
    await check('pet', async () => {
      const face = el('.tb-avatar .soul'), pet = el('.tb-who'), fab = el('.thread-tools .insp-fab')
      await fab.waitFor()
      row.avatar = await face.evaluate(node => node.offsetWidth)
      assert(row.avatar >= (touch ? 56 : 44), '顶栏人偶过小')
      if (touch) await pet.tap()
      else await pet.press('Enter')
      const portrait = el('.agent-panel .soul')
      await portrait.waitFor()
      // 侧栏滑入时投影宽度有浮点误差，布局尺寸按实际 CSS 像素取值。
      row.portrait = await portrait.evaluate(node => node.offsetWidth)
      assert(row.portrait >= 128, '面板人偶过小')
      assert.equal(await fab.isVisible(), false, '灵感按钮盖住助手面板')
      await shot('pet')
      await el('.agent-panel .agp-row').last().click({ trial: true })
      await page.keyboard.press('Escape')
      await fab.waitFor()
      await page.waitForFunction(() => document.activeElement?.matches('.tb-who'))
    })
    await check('trace', async () => {
      const message = el('#msg-polish_trace'), toggle = message.locator('.trace-fold')
      await message.locator('.pw-card .pw-actions button').first().waitFor()
      assert.equal(await message.locator('.pw-card .pw-primary').innerText(), '确认修改')
      await toggle.scrollIntoViewIfNeeded()
      assert.equal(await toggle.getAttribute('aria-expanded'), 'false')
      const lines = await toggle.locator('.trace-summary').evaluate(e => Math.round(e.getBoundingClientRect().height / parseFloat(getComputedStyle(e).lineHeight)))
      assert.equal(lines, 1, '过程摘要在时间单位前换行')
      await shot('collapsed')
      await toggle.click()
      await message.locator('.trace.open .trace-list').waitFor()
      assert.equal(await message.locator('.trace-step').count(), 3)
      assert.equal(await message.locator('.trace-step.fail').count(), 1)
      await shot('expanded')
      const text = await message.evaluate(node => [node.innerText, ...[...node.querySelectorAll('[aria-label],[title]')].flatMap(x => [x.ariaLabel, x.title])].join(' '))
      assert.doesNotMatch(text, forbidden)
      await toggle.click()
      await message.locator('.trace-list').waitFor({ state: 'hidden' })
      await edge('refolded')
      await shot('refolded')
    })
    await check('options', async () => {
      const frame = el('#msg-polish_options .option-frame')
      const dots = frame.locator('.card-dots button')
      await frame.scrollIntoViewIfNeeded()
      await page.waitForFunction(() => {
        const end = document.querySelector('.thread').getBoundingClientRect().bottom
        const bubble = document.querySelector('#msg-polish_user .bubble').getBoundingClientRect()
        return bubble.top >= end - 1 || bubble.bottom <= end + 1
      }, null, { timeout: 2000 })
      // 折叠上方消息后列表仍可能在滚动，两个位置必须在同一帧量取。
      const { menu, options } = await frame.evaluate(node => ({
        menu: node.querySelector('.card-dots button').getBoundingClientRect().toJSON(),
        options: [...node.querySelectorAll('.opt')].map(n => n.getBoundingClientRect().toJSON()),
      }))
      assert.equal(options.length, 3)
      row.optionLayout = { first: options[0], menu }
      assert(options.every(r => r.right <= menu.x || r.top >= menu.y + menu.height || r.bottom <= menu.y), '快捷回复和更多按钮重叠')
      assert(Math.abs(options[0].y + options[0].height / 2 - menu.y - menu.height / 2) <= 1, '更多按钮与首行没有对齐')
      if (touch) assert(Math.min(menu.width, menu.height, ...options.map(o => o.height)) >= 44, '触控区不足 44px')
      assert(await page.evaluate(() => getComputedStyle(document.querySelector('#msg-polish_user .bubble')).backgroundColor !== getComputedStyle(document.querySelector('.composer .send')).backgroundColor), '用户气泡与发送按钮同色')
      await shot('options')
      await dots.click()
      await page.getByRole('menuitem', { name: '回复' }).waitFor()
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => document.activeElement?.matches('.option-frame .card-dots button'))
      await frame.locator('.opt').last().click({ trial: true })
    })
    await check('history', async () => {
      // 旧布局的灵感会盖住历史消息右侧。把用户消息滚到消息区底边，实际命中靠右的正文。
      const textHit = await el('#msg-polish_user .bubble').evaluate(bubble => {
        const thread = bubble.closest('.thread')
        thread.scrollTop += bubble.getBoundingClientRect().bottom - thread.getBoundingClientRect().bottom + 3
        const b = bubble.getBoundingClientRect()
        return bubble.contains(document.elementFromPoint(b.right - 24, b.top + b.height / 2))
      })
      assert(textHit, '用户消息右侧被遮挡')
      await history()
      await el('.thread-tools .insp-fab').click()
      await el('.insp-list-page .set-back').click()
      await el('#msg-polish_reply').waitFor()
    })
    if (name === 'touch' || name === 'desktop') await check('resize', async () => {
      const input = el('.composer textarea').first(), draft = '保留这份行程草稿，先不发送。'
      await input.fill(draft)
      await input.evaluate(e => e.setSelectionRange(2, 7))
      row.sizes = []
      const sizes = touch ? [[390,844],[844,390],[390,844],[390,320]] : [[760,600],[761,600],[760,600],[761,320]]
      for (const [w, h] of sizes) {
        await resize(w, h)
        const state = await page.evaluate(() => {
          const hit = s => {
            const e = document.querySelector(s)
            if (!e) return false
            const b = e.getBoundingClientRect()
            return e.contains(document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2))
          }
          const e = document.querySelector('.composer textarea'), t = document.querySelector('.thread'), root = document.getElementById('root')
          return { focus: document.activeElement === e, range: [e.selectionStart, e.selectionEnd], input: hit('.composer textarea'),
            send: hit('.composer .send'), settings: hit('.sb-settings'), drawer: hit('.tb-hamburger'),
            threadHeight: t.clientHeight, overflow: Math.max(root.scrollWidth - root.clientWidth, root.scrollHeight - root.clientHeight) }
        })
        row.sizes.push({ w, h, ...state })
        assert.equal(await input.inputValue(), draft)
        assert.deepEqual(state.range, [2, 7])
        assert(state.focus && state.input && state.send && state.threadHeight > 0 && state.overflow <= 1, `${w}×${h} 焦点、正文或输入区异常`)
        assert(state.settings === (w > 760) && state.drawer === (w <= 760), `${w}×${h} 导航不可用`)
        if (w === 844 || h === 320) {
          await edge(`resize-${w}x${h}`, true)
          await shot(`resize-${w}x${h}`)
        }
      }
      // 先独立检查连续旋转期间的焦点与选区，再点跳转按钮，避免点击干扰前面的检查。
      for (const [w, h] of sizes.filter(([w, h]) => w === 844 || h === 320)) {
        await resize(w, h)
        await input.focus()
        await history(`-${w}x${h}`)
      }
      await resize(760, 480)
      await el('.tb-hamburger').click()
      await el('.side-wrap.open .sb-settings').click({ trial: true })
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => document.activeElement?.matches('.tb-hamburger'))
      await el('.tb-hamburger').click()
      await el('.side-wrap.open').waitFor()
      await resize(761, 480)
      await el('.sb-settings').click({ trial: true })
      assert.equal(await el('.side-scrim, .main[inert], .side-wrap[inert]').count(), 0, '跨断点后抽屉仍锁定正文')
      await resize(760, 480)
      assert(!await page.evaluate(() => !!document.activeElement?.closest('[inert]')), '焦点留在隐藏的侧栏')
      for (const w of [844, 760]) {
        await el('.tb-who').press('Enter')
        await el('.agent-panel').waitFor()
        await resize(w, 480)
        await el('.agent-panel .agp-row').last().click({ trial: true })
        await page.keyboard.press('Escape')
        await el('.agent-panel').waitFor({ state: 'hidden' })
        assert(await page.evaluate(() => document.activeElement?.matches('.tb-who')), `调整到 ${w}px 后关闭面板没有还焦`)
        await page.keyboard.press('Tab')
        assert(await page.evaluate(() => document.activeElement?.matches('.tb-right button')), '关闭面板后 Tab 未到达相邻操作')
      }
      assert.equal(await input.inputValue(), draft)
    })
    if (row.sizes) await resize(width, height)
    await check('goals', async () => {
      await page.goto(new URL('#/goals', base).href)
      const discovery = el('.goals-directory button').filter({ hasText: '主动发现' })
      await discovery.waitFor()
      await shot('goals')
      await discovery.click()
      await el('#discovery .dw-filter[data-exit=done][aria-pressed=true]').waitFor()
      assert.equal(await page.getByRole('heading', { name: '主动发现', exact: true }).count(), 1, '重复页标题')
      await el('.dw-filter[data-exit=one_step]').click()
      const more = el('.dw-item').filter({ hasText: '我把高铁班次' }).locator('.dw-expand')
      await more.waitFor()
      assert.equal(await el('#discovery .dw-primary').filter({ hasText: '确认修改' }).count(), 1)
      await shot('discovery')
      await more.click()
      assert.equal(await more.getAttribute('aria-expanded'), 'true')
      assert.match(await el('#discovery').innerText(), /最终价格以确认时为准/)
      assert.doesNotMatch(await el('#discovery').innerText(), forbidden)
      await shot('discovery-detail')
      await more.click()
      await el('.dw-filter[data-exit=suggest]').click()
      await el('.dw-filter[data-exit=suggest][aria-pressed=true]').waitFor()
      await el('.goals-back').click()
      await discovery.waitFor()
    })
  } catch (error) {
    row.failures.push(error.message.split('\n')[0])
    await shot('failure')
  } finally {
    await ctx.close()
    console.log(name, row.shots.length, '张截图', row.failures)
  }
}

try { await Promise.all(views.map(inspect)) } finally { await browser.close() }
fs.writeFileSync(path.join(out, 'report.json'), JSON.stringify(report, null, 2))
if (report.some(r => r.failures.length)) process.exitCode = 1
