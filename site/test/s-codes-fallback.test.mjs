// 口令页 /s 的资源缺失分支（site/public/s.html + /_site/codes.generated.js）：
//   (a) 认口令的脚本没到（404 / 被 CSP 挡）时，页面必须显式说「页面资源没加载完整，刷新重试」，而不是把所有口令都说成
//       「这个链接里没有口令」；手动输入的口令照样能认出来、能复制、能打开 App。
//   (b) 脚本在的时候，当前前缀与历史前缀（改名那一版发出去的旧链接）都要认，出口一律规范化成当前前缀。
//   (c) 发布前的闸门（ops/ci/check_site_codes_ref.py）能发现「页面引了但文件不在」。
// 怎么跑：cd site && node --test test/   或仓库根 node --test site/test/*.mjs
// 前缀/本体一个都不写字面量：当前前缀、历史前缀、字母表、分组都从 public/_site/codes.generated.js 读（生成物就是真源）。
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import vm from 'node:vm'

const HERE = fileURLToPath(new URL('.', import.meta.url))
const PUBLIC = join(HERE, '..', 'public')
const HTML = readFileSync(join(PUBLIC, 's.html'), 'utf8')
const SITE_JS = readFileSync(join(PUBLIC, '_site', 'site.js'), 'utf8')
const CODES_SRC = readFileSync(join(PUBLIC, '_site', 'codes.generated.js'), 'utf8')
const IDENTITY = JSON.parse(/window\.FAMILIAR_IDENTITY = (\{[\s\S]*?\n\})/.exec(
  readFileSync(join(PUBLIC, '_site', 'identity.js'), 'utf8'))[1])
// 页面的中英文案（s.html 头里那份 window.FAMILIAR_T）——断言直接比对页面真实文案，不在测试里抄一份
const T = vm.runInNewContext('(' + /window\.FAMILIAR_T = (\{[\s\S]*?\n\})/.exec(HTML)[1] + ')')
// 站点上真实的那份生成物：window.FAMILIAR_CODES（ops/ci/gen_codes.py 从 proto/codes.json + 身份表生成）
const CODES = (() => {
  const win = {}
  vm.runInNewContext(CODES_SRC, { window: win })
  return win.FAMILIAR_CODES
})()

// 口令本体与它的展示形：全部由生成物里的常量拼出来，测试里没有前缀/本体的字面量
const BODY = CODES.ALPHABET.slice(0, CODES.BODY_LEN)
const GROUPS = BODY.match(new RegExp(`.{${CODES.GROUP}}`, 'g'))
const SHOWN = [CODES.PREFIX, ...GROUPS].join('-')                     // 本档前缀的展示形
const OLD = [CODES.LEGACY_PREFIXES[0], ...GROUPS].join('-')           // 历史前缀发出去的旧链接
assert.ok(CODES.LEGACY_PREFIXES.length > 0, '身份表里没有历史前缀：这条用例要验证「旧链接还认」，缺了就是没得验')

// ───────────────────────── 假浏览器（够跑 site.js + s.html 的那段内联脚本） ─────────────────────────
/** 一个元素：只实现页面和 site.js 用到的那些。removed = 已经被 remove() 掉（读屏与抓取都看不到） */
function makeEl(tag, id) {
  const classes = new Set()
  const attrs = new Map()
  const el = {
    tag, id, textContent: '', className: '', style: {}, children: [], removed: false, disabled: false,
    onclick: null, onsubmit: null, value: '', href: null,
    classList: {
      add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c),
    },
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: (k) => (attrs.has(k) ? attrs.get(k) : null),
    removeAttribute: (k) => attrs.delete(k),
    hasAttribute: (k) => attrs.has(k),
    remove() { el.removed = true },
    append(...kids) { el.children.push(...kids) },
    appendChild(k) { el.children.push(k); return k },
    addEventListener() {},
    querySelector: () => null,
  }
  return el
}

/** 把页面跑起来：codes=null 就是 /_site/codes.generated.js 没到（404 或被 CSP 挡） */
async function bootPage({ hash = '', codes = null, identity = IDENTITY } = {}) {
  const els = new Map()
  const all = []
  const el = (tag, id = '') => { const e = makeEl(tag, id); els.set(id, e); all.push(e); return e }
  // 与 s.html 的 id / data-t 一致（applyText 会照 data-t 把真实文案填进来）
  const withText = (id, key, tag = 'div') => { const e = el(tag, id); e.setAttribute('data-t', key); return e }
  const page = {
    resMissing: withText('resMissing', 'codes_missing'),
    code: el('div', 'code'),
    copyBtn: withText('copyBtn', 'copy'),
    openBtn: withText('openBtn', 'open_btn'),
    openOff: withText('openOff', 'open_off'),
    codeForm: el('form', 'codeForm'),
    codeInput: el('input', 'codeInput'),
    codeError: el('p', 'codeError'),
    none: el('div', 'none'),
    has: el('div', 'has'),
    have: el('div', 'have'),
    step2sub: withText('step2sub', 'step2_sub'),
    wechat: withText('wechat', 'wechat_note'),
    agent: el('div', 'agent'),
    langToggle: el('a', 'langToggle'),
    'card-mac': el('div', 'card-mac'),
    'card-windows': el('div', 'card-windows'),
    'card-android': el('div', 'card-android'),
  }
  const h1None = el('h1'), leadNone = el('p'), h1Has = el('h1'), title = withText('', 'title', 'title')
  // 与 s.html 里的 data-t 一致：#none 那块原本的文案（applyText 会照 data-t 填；页面在资源缺失时会把它换掉）
  h1None.setAttribute('data-t', 'nocode_h1'); leadNone.setAttribute('data-t', 'nocode_lead'); h1Has.setAttribute('data-t', 'h1')
  const selectors = { '#has h1': h1Has, '#none h1': h1None, '#none p.lead': leadNone, 'title[data-t]': title }
  const where = { search: '', origin: 'https://familiar.test', href: 'https://familiar.test/s', reloads: 0 }
  where.reload = () => { where.reloads += 1 }
  // 浏览器里 location.hash = 'X' 读回来是 '#X'：页面靠这一点把规范化后的口令写回地址栏
  let hashValue = hash
  Object.defineProperty(where, 'hash', {
    get: () => hashValue,
    set: (v) => { const s = String(v == null ? '' : v); hashValue = s && !s.startsWith('#') ? '#' + s : s },
  })
  const win = { FAMILIAR_T: T, FAMILIAR_AGENT_TEXT: { 'join.zh': { head: '', headWith: '{x}', body: '' } } }
  if (identity) win.FAMILIAR_IDENTITY = identity
  if (codes) win.FAMILIAR_CODES = codes
  const document = {
    documentElement: {}, head: el('head'), body: el('body'), hidden: false, title: '',
    getElementById: (id) => { const e = els.get(id); return e && !e.removed ? e : null },
    querySelector: (sel) => selectors[sel] || null,
    querySelectorAll: (sel) => {
      if (sel === '[data-t]') return all.filter((e) => e.getAttribute('data-t') !== null)
      if (sel === '[data-t-html]') return all.filter((e) => e.getAttribute('data-t-html') !== null)
      if (sel === '[data-t-title]') return all.filter((e) => e.getAttribute('data-t-title') !== null)
      if (sel === '.dl-btn') return []
      return []
    },
    createElement: (tag) => el(tag),
  }
  const ctx = {
    window: win, document, location: where, navigator: { userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)', language: 'zh-CN' },
    URLSearchParams, URL, setTimeout, clearTimeout, AbortController, decodeURIComponent, encodeURIComponent,
    console: { ...console, warn() {}, error() {} },
    fetch: () => Promise.resolve({ ok: false }),
  }
  vm.createContext(ctx)
  vm.runInContext(SITE_JS, ctx)   // /_site/site.js（真文件）
  const start = HTML.indexOf('<script>\n(async () => {')
  assert.ok(start > 0, 's.html 里找不到口令页的那段内联脚本（被改结构了就把这条用例一起更新）')
  const body = HTML.slice(HTML.indexOf('\n', start) + 1, HTML.indexOf('</script>', start))
  await vm.runInContext(body, ctx)   // s.html 的内联脚本（真文件）
  return { ...page, h1None, leadNone, h1Has, location: where, win }
}

const submit = (page, value) => {
  page.codeInput.value = value
  page.codeForm.onsubmit({ preventDefault() {} })
}

// ───────────────────────── (a) 模块缺失 ─────────────────────────
test('(a) 模块缺失：显式说「页面资源没加载完整」，不再说「这个链接里没有口令」', async () => {
  const page = await bootPage({ codes: null })
  assert.equal(page.resMissing.removed, false, '资源缺失要有一句显式提示')
  assert.equal(page.resMissing.textContent, T.zh.codes_missing, '提示要用页面自己的文案（含「刷新」）')
  assert.match(page.resMissing.textContent, /刷新/, '要告诉用户刷新重试')
  assert.notEqual(page.h1None.textContent, T.zh.nocode_h1, '资源没到时说「这个链接里没有口令」＝ 把页面故障说成口令失效')
  assert.equal(page.h1None.textContent, T.zh.codes_missing_h1)
  assert.equal(page.leadNone.textContent, T.zh.codes_missing_lead)
  assert.equal(page.none.removed, false, '手动输入入口必须留着')
  assert.equal(typeof page.codeForm.onsubmit, 'function', '输入框还要能提交')
})

test('(a) 模块缺失：手动输入口令照样认得出、能复制、能打开 App（不是 invalid_code）', async () => {
  const page = await bootPage({ codes: null })
  submit(page, OLD)   // 历史前缀那种旧口令，前缀原样透传
  assert.equal(page.codeError.textContent, '', '认得出就不许报错')
  assert.notEqual(page.codeError.textContent, T.zh.invalid_code)
  assert.equal(page.code.textContent, OLD, '口令要铺到卡片上（前缀照用户输入透传，页面里没有前缀字面量可补）')
  assert.equal(page.none.removed, true, '认出以后把「没有口令」那块移出 DOM')
  assert.equal(typeof page.copyBtn.onclick, 'function', '复制按钮要能用')
  assert.equal(typeof page.openBtn.onclick, 'function', '拿得到 identity.js 就要能一键打开')
  assert.equal(page.location.reloads, 0, '模块缺失时别 reload：reload 只会再丢一次脚本')

  // 本体没前缀、只带分隔符也要认（剪贴板里常见）
  const bare = await bootPage({ codes: null })
  submit(bare, GROUPS.join('-'))
  assert.equal(bare.code.textContent, GROUPS.join('-'))
})

test('(a) 模块缺失：真认不出时说资源没加载完整，不说「没认出口令」', async () => {
  const page = await bootPage({ codes: null })
  submit(page, '这不是口令')
  assert.equal(page.codeError.textContent, T.zh.codes_missing_input)
  assert.notEqual(page.codeError.textContent, T.zh.invalid_code, '页面资源问题不许冒充口令问题')
  assert.match(page.codeError.textContent, /资源|刷新/)
})

test('(a) 模块缺失：链接里带着口令的老链接也照样显示，而不是「没有口令」', async () => {
  const page = await bootPage({ codes: null, hash: '#' + OLD })
  assert.equal(page.code.textContent, OLD)
  assert.equal(page.none.removed, true)
  assert.equal(page.resMissing.removed, false, '认出来了也照样提示资源没加载完整（这次是靠兜底认的）')
})

// ───────────────────────── (b) 模块在 ─────────────────────────
test('(b) 模块在：当前前缀的口令正常识别，卡片是规范展示形', async () => {
  const page = await bootPage({ codes: CODES, hash: '#' + SHOWN })
  assert.equal(page.code.textContent, SHOWN)
  assert.equal(page.none.removed, true)
  assert.equal(page.resMissing.removed, true, '资源正常时不许挂那行提示')
  assert.equal(typeof page.copyBtn.onclick, 'function')
})

test('(b) 模块在：历史前缀的旧链接也认，并规范化成当前前缀', async () => {
  const page = await bootPage({ codes: CODES, hash: '#' + OLD })
  assert.equal(page.code.textContent, SHOWN, '旧前缀的链接要认，出口只有当前前缀这一种')
  assert.equal(page.none.removed, true)
  assert.equal(page.resMissing.removed, true)
})

test('(b) 模块在：真没口令时才说「这个链接里没有口令」，输入框提交后进 hash 并刷新', async () => {
  const page = await bootPage({ codes: CODES })
  assert.equal(page.none.removed, false)
  assert.equal(page.h1None.textContent, T.zh.nocode_h1)
  assert.equal(page.resMissing.removed, true)

  submit(page, OLD)
  assert.equal(page.codeError.textContent, '')
  assert.equal(page.location.hash, '#' + SHOWN, '旧前缀输进去也要先规范化成当前前缀再进 hash')
  assert.equal(page.location.reloads, 1)

  const bad = await bootPage({ codes: CODES })
  submit(bad, '这不是口令')
  assert.equal(bad.codeError.textContent, T.zh.invalid_code, '模块在的时候，认不出就是口令本身的问题')
  assert.equal(bad.location.reloads, 0)
})

test('(b) 页面文案：资源缺失那几句中英文都有（别的语言不会掉回 key 原文）', async () => {
  for (const key of ['codes_missing', 'codes_missing_h1', 'codes_missing_lead', 'codes_missing_input']) {
    assert.equal(typeof T.zh[key], 'string', `zh 缺 ${key}`)
    assert.equal(typeof T.en[key], 'string', `en 缺 ${key}`)
    assert.ok(T.en[key].trim().length > 0 && T.zh[key].trim().length > 0, `${key} 是空文案`)
  }
})

test('(b) 页面文案：额度标题只说「标称」，不以链接里的没校验参数为准', () => {
  // 链接里的 &amt= / &from= 是分享方 App 拼在 # 后面的明文（不到服务器、不参与兑换、谁都能改）：
  // 标题把它写成既成事实＝骗眼睛。三档额度标题 + 只有署名的标题都得带上「以兑换后为准」/ confirmed in Familiar。
  for (const key of ['h1_total', 'h1_daily', 'h1_unl', 'h1_from']) {
    assert.equal(typeof T.zh[key], 'string', `zh 缺 ${key}`)
    assert.equal(typeof T.en[key], 'string', `en 缺 ${key}`)
    assert.match(T.zh[key], /以兑换后为准/, `zh ${key} 没写「以兑换后为准」：没校验的链接参数不许写成既成事实`)
    assert.match(T.en[key], /confirmed in Familiar/, `en ${key} 缺 confirmed in Familiar`)
  }
  for (const key of ['h1_total', 'h1_daily']) {
    assert.match(T.zh[key], /标称/, `zh ${key} 要说清额度只是「标称」`)
    assert.match(T.en[key], /listed as/, `en ${key} 要说清额度只是 listed as`)
  }
  // 真额度只认认过的那一份：三项标题里剩下的那句不许再说「无限」「每天」这种既成事实的说法
  assert.doesNotMatch(T.zh.h1_unl, /无限/, 'zh h1_unl 不许再把「无限」写成事实')
  assert.doesNotMatch(T.en.h1_unl, /unlimited/i, 'en h1_unl 不许再把 unlimited 写成事实')
})

// ───────────────────────── (c) 发布前的闸门 ─────────────────────────
const CHECKER = join(HERE, '..', '..', 'ops', 'ci', 'check_site_codes_ref.py')
const hasPython = spawnSync('python3', ['--version']).status === 0

/** 造一份发布目录：把真的 s.html 和（可选的）真的 codes.generated.js 拷进去 */
function fixture({ codes = 'real', page = 'real' } = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-site-'))
  const site = join(dir, 'public')
  mkdirSync(join(site, '_site'), { recursive: true })
  cpSync(join(PUBLIC, 's.html'), join(site, 's.html'))
  if (page === 'no-ref') {
    writeFileSync(join(site, 's.html'), readFileSync(join(site, 's.html'), 'utf8').replace(/<script src="\/_site\/codes\.generated\.js"><\/script>\n?/, ''))
  }
  if (codes === 'real') cpSync(join(PUBLIC, '_site', 'codes.generated.js'), join(site, '_site', 'codes.generated.js'))
  if (codes === 'empty') writeFileSync(join(site, '_site', 'codes.generated.js'), '')
  return { dir, site }
}

// 子进程显式带 PYTHONUTF8=1：中文 Windows 上 python 的 stdout 是 cp936，脚本打的 ✓ / ✗ 会 UnicodeEncodeError
// 直接崩掉（退出码非 0）——那和「页面没引用 / 文件缺失」的失败分不开，结论会被误导成后者。脚本自己也 reconfigure 了
// stdout/stderr，这里再加一道，保证断言看到的是脚本的真实结论而不是编码事故。
const runCheck = (site) => spawnSync('python3', [CHECKER, '--site', site], {
  encoding: 'utf8', env: { ...process.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' },
})

/** 断言脚本是「按规则判失败」而不是「自己崩了 / 编不出字符」——后者的退出码和提示会骗人 */
function assertNoCrash(r, what) {
  const all = `${r.stdout ?? ''}${r.stderr ?? ''}`
  assert.doesNotMatch(all, /UnicodeEncodeError|UnicodeDecodeError|Traceback \(most recent call last\)/, `${what}：脚本自己崩了，不是引用问题`)
}

test('(c) 闸门：发布目录里缺 codes.generated.js 就失败，并说清是哪个文件', { skip: !hasPython && '没有 python3' }, () => {
  const { dir, site } = fixture({ codes: 'missing' })
  try {
    const r = runCheck(site)
    assert.equal(r.status, 1, `缺文件要非零退出：${r.stdout}${r.stderr}`)
    assertNoCrash(r, '缺文件这一档')
    assert.match(r.stdout, /codes\.generated\.js/)
    assert.match(r.stdout, /没有这个文件|没生成|没拷进发布目录/)
  } finally { rmSync(dir, { recursive: true, force: true }) }
})

test('(c) 闸门：页面没引用那份脚本、或文件是空壳，也是失败', { skip: !hasPython && '没有 python3' }, () => {
  const noRef = fixture({ page: 'no-ref' })
  try {
    const r = runCheck(noRef.site)
    assert.equal(r.status, 1, `页面没引用要非零退出：${r.stdout}${r.stderr}`)
    assertNoCrash(r, '没引用这一档')
    assert.match(r.stdout, /没有引用/)
  } finally { rmSync(noRef.dir, { recursive: true, force: true }) }

  const empty = fixture({ codes: 'empty' })
  try {
    const r = runCheck(empty.site)
    assert.equal(r.status, 1, `空文件要非零退出：${r.stdout}${r.stderr}`)
    assertNoCrash(r, '空文件这一档')
    assert.match(r.stdout, /空文件/)
  } finally { rmSync(empty.dir, { recursive: true, force: true }) }
})

test('(c) 闸门：仓库里真实的 site/public 引用与文件一致（发布前能直接跑过）', { skip: !hasPython && '没有 python3' }, () => {
  const r = runCheck(PUBLIC)
  assert.equal(r.status, 0, `真实的站点目录要过闸门：${r.stdout}${r.stderr}`)
  assertNoCrash(r, '真实 site/public 这一档')
  assert.match(r.stdout, /codes\.generated\.js/)
})
