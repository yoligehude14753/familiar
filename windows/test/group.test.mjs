// 无团队（PAM_GROUP=0）构建的壳侧行为，两条链接**分开**验：
//   ① `#join=` / `<scheme>://join#…`（设备配对，与团队无关）：两种构建完全一致 —— 它连 group 参数都没有，结构上就关不掉；
//   ② 团队邀请 `<scheme>://invite#<token>`（member.join 的兑换口，纯 Group）：无团队档只落包内说明页。
// 单一真源是 src/features.ts 的 GROUP_ENABLED（来自 resources/build-info.json 的 "group"，缺省 true）；
// 这里直接调纯函数并显式传 group，所以结果不跟着本机的构建产物（resources/build-info.json）忽红忽绿。
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { tmpdir } from 'node:os'
import { join as joinPath } from 'node:path'
import { DEV_BUILD_INFO, parseBuildInfo } from '../dist/build-info.js'
import { describeLink, inviteLink, redactArgs } from '../dist/deep-link.js'
import { FIRST_OPEN_URL, joinLoadUrl, joinStartUrl, teamInviteLoadUrl } from '../dist/entry.js'
import { resolveLoadFailure, resolveTarget } from '../dist/entry-route.js'
import { GROUP_DISABLED_KEYS, GROUP_DISABLED_URL, GROUP_ENABLED, groupDisabledCopy, groupDisabledHtml, isGroupDisabledUrl, parseGroupEnabled, readGroupEnabled, shellPage } from '../dist/features.js'
import { coreEnv } from '../dist/local-core.js'
import { GROUP_ITEMS, trayItems, trayLabels } from '../dist/tray-menu.js'
import { groupEnabled } from '../scripts/build_win.mjs'

const JOIN = 'eyJ2IjoxLCJ0IjoiYWJjIn0'
const WEB_JOIN = `https://relay.example/h/abcdefghijklmnop#join=${JOIN}`
// 真实形状：core/src/pam/team/invite.py 用 secrets.token_urlsafe(32)（[A-Za-z0-9_-]，无 . / 无 =）
const INVITE_TOKEN = 'Zm9vYmFyc2lnX3Rva2VuX2Zvcl90ZXN0aW5n'
const INVITE = `familiar://invite#${INVITE_TOKEN}`

// ---- 构建期开关 → build-info.json 的 group ----

test('PAM_GROUP：空 = 有团队功能（默认档），0/1 及其等价写法都认，认不出的值直接失败不猜', () => {
  for (const on of [undefined, null, '', '  ', '1', 'true', 'on', 'yes']) assert.equal(groupEnabled(on), true, String(on))
  for (const off of ['0', 'false', 'off', 'no', ' 0 ']) assert.equal(groupEnabled(off), false, off)
  for (const bad of ['maybe', '2', 'disable']) assert.throws(() => groupEnabled(bad), /PAM_GROUP/, bad)
})

test('build-info.json 的 group：只有显式 false 才是无团队档，缺字段 / 文件不在 = 有（老包与开发态行为不变）', () => {
  assert.equal(parseGroupEnabled({ group: false }), false)
  assert.equal(parseGroupEnabled({ group: '0' }), false)
  assert.equal(parseGroupEnabled({ group: true }), true)
  for (const raw of [{}, null, undefined, { group: 'junk' }, { variant: {} }]) assert.equal(parseGroupEnabled(raw), true, JSON.stringify(raw))
  assert.equal(readGroupEnabled(joinPath(tmpdir(), 'no-such-dir', 'build-info.json')), true)
  assert.equal(DEV_BUILD_INFO.group, true)
  assert.equal(parseBuildInfo({ group: false }).group, false)
  assert.equal(parseBuildInfo({ version: '0.6.1', build: 7 }).group, true)
})

// ---- ① 设备配对（#join=）：两种构建一模一样，团队开关碰不到它 ----

test('nogroup 下 #join= 与默认档完全一致：非中继网页写法原样加载、中继网页写法与自家 scheme 进包内分流页的 hash', () => {
  // joinLoadUrl / joinStartUrl 没有 group 参数 —— 配对是 core 能力，不是 Group 功能（结构上就关不掉）
  const direct = `https://core.example/#join=${JOIN}`
  assert.equal(joinStartUrl(direct), direct)
  assert.equal(joinLoadUrl(direct), direct)
  assert.equal(joinStartUrl(WEB_JOIN), FIRST_OPEN_URL, '中继网页没有可加载页面：转包内分流页')
  assert.equal(joinLoadUrl(WEB_JOIN), `${FIRST_OPEN_URL}#join=${JOIN}`)
  for (const link of [`familiar://join#${JOIN}`, `familiar://join/#${JOIN}`, `familiar-gov://join#${JOIN}`]) {
    assert.equal(joinStartUrl(link), FIRST_OPEN_URL, link)
    assert.equal(joinLoadUrl(link), `${FIRST_OPEN_URL}#join=${JOIN}`, link)
  }
  // 任何一条配对链接都不会变成无团队说明页（这正是产品负责人要求的「这种链接一定不能出错」）
  for (const link of [WEB_JOIN, `familiar://join#${JOIN}`]) {
    assert.notEqual(joinLoadUrl(link), GROUP_DISABLED_URL, link)
    assert.doesNotMatch(String(joinLoadUrl(link)), /group-disabled/, link)
  }
  // 不是配对链接：null（团队邀请也不会被当成配对链接）
  for (const bad of [null, undefined, '', '   ', INVITE, 'https://relay.example/h/abcdefghijklmnop', 'familiar://join', 42]) {
    assert.equal(joinLoadUrl(bad), null, String(bad))
  }
})

// ---- ② 团队邀请（<scheme>://invite#<token>）：无团队档只落包内说明页 ----

test('团队邀请的识别：<scheme>://invite#<token>，系统补的 / 也认，历史 scheme 保留自己的写法', () => {
  assert.equal(inviteLink([INVITE], ['familiar']), INVITE)
  assert.equal(inviteLink([`familiar://invite/#${INVITE_TOKEN}`], ['familiar']), INVITE, 'Windows 把 invite#… 规范成 invite/#…')
  assert.equal(inviteLink([`familiar-gov://invite#${INVITE_TOKEN}`], ['familiar-gov']), `familiar-gov://invite#${INVITE_TOKEN}`)
  for (const bad of [`familiar://join#${JOIN}`, WEB_JOIN, 'familiar://invite', `familiar://invite#${INVITE_TOKEN} extra`, '']) {
    assert.equal(inviteLink([bad], ['familiar']), null, bad)
  }
})

test('无团队档的团队邀请：只加载包内说明页，地址里没有令牌、不兑换、不弹原生框', () => {
  const url = teamInviteLoadUrl(INVITE, false)
  assert.equal(url, GROUP_DISABLED_URL)
  assert.equal(url, 'app://familiar/group-disabled.html')
  assert.doesNotMatch(url, /#|invite|token/i)
  // 不是团队邀请：null（配对链接 / 垃圾参数不会被拖进说明页）
  for (const bad of [null, undefined, '', `familiar://join#${JOIN}`, WEB_JOIN, 42]) assert.equal(teamInviteLoadUrl(bad, false), null, String(bad))
})

test('有团队档的团队邀请：壳不接管（兑换在页面的 pages/JoinTeam.tsx），行为与以前一样', () => {
  assert.equal(teamInviteLoadUrl(INVITE, true), null)
})

test('日志里不留团队邀请的令牌：redactArgs 换成类别，describeLink 只报类别和长度', () => {
  assert.deepEqual(redactArgs([INVITE, '--hidden'], ['familiar']), ['<link:invite>', '--hidden'])
  assert.deepEqual(redactArgs([`familiar://invite/#${INVITE_TOKEN}`], ['familiar']), ['<link:invite>'])
  const seen = describeLink([INVITE], ['familiar'])
  assert.match(seen, /^invite len=\d+ recognized$/)
  assert.doesNotMatch(seen, new RegExp(INVITE_TOKEN.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')), '令牌不进日志')
})

test('状态机把说明页当自己人：不改地址、不轮换、不产生 ERR_CONNECTION_REFUSED 重试', () => {
  for (const installed of [true, false]) {
    assert.deepEqual(resolveTarget(GROUP_DISABLED_URL, { installed }), { kind: 'first-open', url: GROUP_DISABLED_URL, reason: 'first-open' })
    assert.deepEqual(
      resolveLoadFailure({ url: GROUP_DISABLED_URL, installed, candidates: ['https://relay.example/', GROUP_DISABLED_URL], sessionBase: undefined }),
      { action: 'ignore', why: 'own-page' },
      String(installed),
    )
  }
  assert.equal(isGroupDisabledUrl(`${GROUP_DISABLED_URL}#anything`), true)
  assert.equal(isGroupDisabledUrl(FIRST_OPEN_URL), false)
  assert.equal(isGroupDisabledUrl('app://elsewhere/group-disabled.html'), false)
})

// ---- 说明页本身：固定文案（与 web 的 NoGroupJoin 逐字一致）+ 同名 key + 能回首页 ----

test('说明页文案与 web 契约逐字一致：标题 / 说明 / 返回首页，key 是各端共用的 group.disabled.*', () => {
  assert.deepEqual(groupDisabledCopy('zh'), {
    title: '这个 Familiar 版本没有团队功能',
    body: '当前版本只做个人使用；如需团队协作，请安装团队版',
    back: '返回首页',
  })
  assert.deepEqual(groupDisabledCopy('en-US'), {
    title: 'This Familiar build has no team features',
    body: 'This build is for personal use only. To work with a team, install the Team edition.',
    back: 'Back to home',
  })
  assert.deepEqual(Object.values(GROUP_DISABLED_KEYS), ['group.disabled.title', 'group.disabled.body', 'group.disabled.back'])
  const zh = groupDisabledHtml('zh')
  for (const key of Object.values(GROUP_DISABLED_KEYS)) assert.ok(zh.includes(`data-i18n="${key}"`), key)
  assert.ok(zh.includes('这个 Familiar 版本没有团队功能'))
  assert.ok(zh.includes(`href="${FIRST_OPEN_URL}"`), '「返回首页」= 包内分流页（同源，导航守卫放行）')
  assert.match(zh, /background:#fffaf2/)
  assert.match(zh, /src="data:image\/png;base64,/)
  assert.doesNotMatch(zh, /prefers-color-scheme/)
  assert.doesNotMatch(zh.replace(/data:image\/png;base64,[a-zA-Z0-9+/=]+/, ''), /invite|join=/, '说明页里没有任何链接调用')
})

test('说明页只装在无团队档的包里：有团队功能时这个地址不存在（落回 web 产物 / 404）', () => {
  assert.equal(shellPage(GROUP_DISABLED_URL, { group: false, locale: 'zh' })?.type, 'text/html; charset=utf-8')
  assert.equal(shellPage(GROUP_DISABLED_URL, { group: true, locale: 'zh' }), null)
  assert.equal(shellPage(FIRST_OPEN_URL, { group: false, locale: 'zh' }), null)
})

// ---- 包内 Core：壳必须把这一份构建的变体传下去（Core 只认环境变量 PAM_GROUP）----

test('包内 Core 按这一份构建装配：壳把 PAM_GROUP 传给 Core 进程，且盖过继承来的同名变量', () => {
  const WIN = { platform: 'win32', home: 'C:\\Users\\u\\.pam-solo', runtime: 'C:\\Program Files\\Familiar\\resources\\Core' }
  assert.equal(coreEnv(WIN, {}, false).PAM_GROUP, '0', '无团队档：包内 Core 也不装配 Group（45 个方法 → unknown_method）')
  assert.equal(coreEnv(WIN, {}, true).PAM_GROUP, '1')
  assert.equal(coreEnv(WIN, {}, GROUP_ENABLED).PAM_GROUP, GROUP_ENABLED ? '1' : '0', '默认读单一真源')
  // 子进程环境里残留的 PAM_GROUP 不许改掉这一份构建的事实
  assert.equal(coreEnv(WIN, { PAM_GROUP: '1' }, false).PAM_GROUP, '0')
  assert.equal(coreEnv(WIN, { PAM_GROUP: '0' }, true).PAM_GROUP, '1')
  // 其它变量照旧透传
  assert.equal(coreEnv(WIN, { PATH: 'C:\\Windows' }, false).PATH, 'C:\\Windows')
})

// ---- 托盘菜单：数据驱动，false 档不注册 group 项 ----

test('托盘：无团队档里 group 项一个都不注册（写上也不出现），默认档照旧五项', () => {
  const labels = trayLabels('zh')
  const groupItems = [{ id: 'projects', label: '项目…', scope: 'group' }]
  const ids = (o) => trayItems({ labels, onEntry: true, group: true, ...o }).map((i) => i.id)
  // 这一版还没有团队菜单项：两档的菜单项一样（GROUP_ITEMS 是空表）
  assert.deepEqual(GROUP_ITEMS, [])
  assert.deepEqual(ids({ group: false }), ['open', 'newSide', 'settings', 'quit'])
  assert.deepEqual(ids({ group: true }), ['open', 'newSide', 'settings', 'quit'])
  // 团队项一旦挂上（scope 'group'）：默认档出现，无团队档整项不出现（不是置灰）
  assert.deepEqual(ids({ group: true, groupItems }), ['open', 'newSide', 'settings', 'projects', 'quit'])
  assert.deepEqual(ids({ group: false, groupItems }), ['open', 'newSide', 'settings', 'quit'])
  // 有新版时更新项仍在最上面，团队项照样按开关走
  assert.deepEqual(ids({ group: false, update: '0.6.1', groupItems }), ['update', 'open', 'newSide', 'settings', 'quit'])
  // 分隔线：团队项前一条、退出前一条（false 档不会留下空分隔）
  const off = trayItems({ labels, onEntry: true, group: false, groupItems })
  assert.deepEqual(off.map((i) => !!i.separator), [false, true, false, true])
})
