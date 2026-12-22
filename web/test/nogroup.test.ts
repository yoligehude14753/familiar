// 干什么：无团队版（VITE_GROUP=0）这一档的三件事 ——
//   ① 开关解析与「Group 页面 / 导航入口」集合（纯函数：parseGroup / GROUP_ROUTES / isGroupPage / navItems / mainBarFor）；
//   ② `#join=` / `?join=` 是「把浏览器加入一台 Core」的配对入口，**不属于 Group**：两档都照旧兑换；
//      属于 Group 的只有团队邀请（familiar://invite#…）—— 0 档只画固定说明页（NoGroupJoin 的三句文案），不兑换、不发请求；
//   ③ 源码守卫：VITE_GROUP 读点集中在一个文件、Group 页面路由在 0 档不注册（别名指空壳）、导航与设置行条件渲染、
//      `#join=`（配对，core 能力）在两种产物里都兑换 —— main 里没有按 groupEnabled 拦兑换的分支；三句文案的 key 中英都在。
// 怎么跑（web/ 下）：bash test/run_all.sh nogroup
// 需要：web/node_modules；服务端渲染，不连 Core（env-stub 只为补 vite define 的常量与假 location）。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { GROUP_ROUTES, groupEnabled, isGroupPage, parseGroup } from '../src/config/group'
import { bootJoinOf, takeBootJoin } from '../src/lib/groupJoin'
import { GROUP_DISABLED_KEY, groupDisabledText } from '../src/lib/groupDisabled'
import { NoGroupJoin } from '../src/components/NoGroupJoin'
import { mainBarFor, navItems } from '../src/lib/tabOrder'
import { en } from '../src/i18n/en'

/** 仓库的 web 目录：测试被打包到临时文件里跑（run_all.sh 用 rolldown 打 /tmp），import.meta.url 指不到仓库，
 *  所以从 cwd（run_all.sh 设在 web/）往上找带 vite.config.ts 的那一层。 */
function webDir(): string {
  let d = process.cwd()
  for (let i = 0; i < 4; i++) {
    try { if (statSync(join(d, 'vite.config.ts')).isFile()) return d } catch { /* 继续往上 */ }
    d = join(d, '..')
  }
  throw new Error('找不到 web 目录（带 vite.config.ts 的那一层）')
}
const WEB = webDir()
const src = (p: string) => readFileSync(join(WEB, p), 'utf8')

/** src 下所有 .ts/.tsx 的相对路径（源码守卫按整棵树扫，避免「换个文件又读一次 VITE_GROUP」） */
function srcFiles(dir = 'src'): string[] {
  const out: string[] = []
  for (const name of readdirSync(join(WEB, dir))) {
    const rel = `${dir}/${name}`
    if (statSync(join(WEB, rel)).isDirectory()) out.push(...srcFiles(rel))
    else if (/\.tsx?$/.test(name)) out.push(rel)
  }
  return out
}

// ---------- ① 开关与集合 ----------

test('parseGroup：只有精确的 0 才是无团队版，缺省/空串/拼错一律按有团队（默认 1）', () => {
  assert.equal(parseGroup('0'), '0')
  assert.equal(parseGroup(0), '0')
  for (const v of ['1', undefined, null, '', 'false', 'no', '00', ' 0', 1, true, {}, []]) {
    assert.equal(parseGroup(v), '1', String(v))
  }
})

test('这份单测的构建里没有 define：groupEnabled 回落到「有团队」（不改变既有行为）', () => {
  assert.equal(groupEnabled, true)
})

test('Group 页面集合：projects / p/ / shared/ 三段，别的一律不是', () => {
  assert.deepEqual([...GROUP_ROUTES], ['projects', 'p/', 'shared/'])
  for (const p of ['projects', 'p/prj_1', 'p/prj_1/i/it_2', 'p/prj_1/members', 'shared/tok', 'p/prj_1/compare/prj_2']) {
    assert.equal(isGroupPage(p), true, p)
  }
  for (const p of ['chat', 'settings', 'project', 'projects2', 'p', 'shared', 'admin', 'feed']) {
    assert.equal(isGroupPage(p), false, p)
  }
})

test('导航入口：0 档没有「项目」，1 档有；主栏同样（放了的也不算）', () => {
  assert.equal(navItems(false).some((n) => n.page === 'projects'), false)
  assert.equal(navItems(true).some((n) => n.page === 'projects'), true)
  // 其它入口在 0 档一个都不能少
  const kept = navItems(false).map((n) => n.page)
  assert.deepEqual(kept, navItems(true).map((n) => n.page).filter((p) => p !== 'projects'))
  const on = () => true
  assert.deepEqual(mainBarFor(['chat', 'projects'], on, false).bar.map((n) => n.page), ['chat'])
  assert.deepEqual(mainBarFor(['chat', 'projects'], on, true).bar.map((n) => n.page), ['chat', 'projects'])
  // pinned 原样留着（Core 存的是全端共用的列表）：只是不画，不在本机删掉
  assert.deepEqual(mainBarFor(['chat', 'projects'], on, false).pinned, ['chat', 'projects'])
})

// ---------- ② 配对加入（#join=，core 能力，两档都要能用）与团队邀请（invite，Group 专属） ----------

test('bootJoinOf：#join= 在两档里都照旧兑换（配对不属于 Group）；团队邀请只有 0 档才出固定页', () => {
  const join = 'app://familiar/index.html#join=AAAA'
  const invite = 'app://familiar/index.html#invite=BBBB'
  // 配对加入：有团队版 / 无团队版都兑换
  assert.deepEqual(bootJoinOf(join, null, true), { kind: 'join', link: join })
  assert.deepEqual(bootJoinOf(join, null, false), { kind: 'join', link: join })
  // 团队邀请：0 档固定页；1 档不归启动这条路管（兑换在 pages/JoinTeam.tsx）
  assert.deepEqual(bootJoinOf(null, invite, false), { kind: 'no_group' })
  assert.deepEqual(bootJoinOf(null, invite, true), { kind: 'none' })
  // 两条同时有：邀请优先出固定页（不能一边说没团队一边去兑邀请），1 档只认 join
  assert.deepEqual(bootJoinOf(join, invite, false), { kind: 'no_group' })
  assert.deepEqual(bootJoinOf(join, invite, true), { kind: 'join', link: join })
  assert.deepEqual(bootJoinOf(null, null, false), { kind: 'none' })
  assert.deepEqual(bootJoinOf(null, null, true), { kind: 'none' })
})

test('NoGroupJoin：三句固定文案照契约上屏，只有一个「返回首页」按钮', () => {
  const html = renderToStaticMarkup(h(NoGroupJoin, { onBack: () => {} }))
  assert.match(html, /这个 Familiar 版本没有团队功能/)
  assert.match(html, /当前版本只做个人使用；如需团队协作，请安装团队版/)
  assert.match(html, /返回首页/)
  assert.equal((html.match(/<button/g) ?? []).length, 1)
  // 只是说明页：没有输入框、没有加入动作
  assert.equal(/<input|<form/.test(html), false)
})

/** 假地址栏：记下每次 replaceState 之后地址变成什么（真浏览器的 replaceState 换的是整条地址，hash 一并没了） */
function fakePage(hash: string, search = '') {
  const g = globalThis as any
  const keep = { location: g.location, history: g.history, fetch: g.fetch }
  const rewrites: string[] = []
  let fetched = 0
  const loc = { origin: 'http://127.0.0.1:4179', protocol: 'http:', host: '127.0.0.1:4179', pathname: '/', search, hash }
  g.location = loc
  g.history = { replaceState: (_s: unknown, _t: string, url: string) => { rewrites.push(url); loc.hash = ''; loc.search = '' } }
  g.fetch = () => { fetched++; return Promise.reject(new Error('这个页面不该联网')) }
  const done = () => { g.location = keep.location; g.history = keep.history; g.fetch = keep.fetch }
  return { loc, rewrites, fetched: () => fetched, done }
}

test('takeBootJoin：#join= 两档都兑换（有团队版 / 无团队版同一套：先擦地址栏，再交给 joinWithLink）', () => {
  for (const enabled of [true, false]) {
    const p = fakePage('#join=AAAA')
    try {
      assert.deepEqual(takeBootJoin(enabled), { kind: 'join', link: 'http://127.0.0.1:4179/#join=AAAA' }, `enabled=${enabled}`)
      // 令牌不进地址栏 / 历史
      assert.deepEqual(p.rewrites, ['/'], `enabled=${enabled}`)
      assert.equal(p.loc.hash, '')
      assert.equal(p.fetched(), 0, '取链接本身不联网（兑换由 joinWithLink 负责）')
    } finally { p.done() }
  }

  const q = fakePage('', '?join=BBBB&lang=zh')
  try {
    assert.deepEqual(takeBootJoin(false), { kind: 'join', link: 'http://127.0.0.1:4179/#join=BBBB' })  // ?join= 同一条路
    assert.deepEqual(q.rewrites, ['/?lang=zh'])                                                       // 只去掉 join，别的查询参数留着
  } finally { q.done() }
})

test('takeBootJoin：团队邀请 familiar://invite#…（H5 带进来的 #invite= / ?invite=）在 0 档只出固定页，不发一个请求', () => {
  const p = fakePage('#invite=TOK')
  try {
    assert.deepEqual(takeBootJoin(false), { kind: 'no_group' })
    assert.deepEqual(p.rewrites, ['/'])            // 地址栏擦干净
    assert.equal(p.fetched(), 0)                   // 不发任何请求
  } finally { p.done() }
  const q = fakePage('', '?invite=TOK')
  try {
    assert.deepEqual(takeBootJoin(false), { kind: 'no_group' })
    assert.deepEqual(q.rewrites, ['/'])
    assert.equal(q.fetched(), 0)
    // 判定只出「固定页」，不夹带任何链接：main.tsx 拿不到东西去兑
    assert.equal('link' in takeBootJoin(false), false)
  } finally { q.done() }
  // 有团队版：invite 不归启动这条路管（兑换在 pages/JoinTeam.tsx），地址栏也不动
  const r = fakePage('#invite=TOK')
  try {
    assert.deepEqual(takeBootJoin(true), { kind: 'none' })
    assert.deepEqual(r.rewrites, [])
  } finally { r.done() }
})

test('团队邀请的固定页在 0 档直接渲染（离线：组出来的文案页里没有可点的兑换入口）', () => {
  // 行为链：takeBootJoin(false) 只给 { kind: 'no_group' } → main.tsx 在这一档只画 NoGroupJoin，不碰 joinWithLink。
  // 这里把「那一页长什么样」钉住：无按钮以外的动作、无表单、无隐藏链接。
  const html = renderToStaticMarkup(h(NoGroupJoin, { onBack: () => {} }))
  assert.equal(/<a\s|<form|<input|href=/.test(html), false)
  assert.match(html, new RegExp(groupDisabledText(GROUP_DISABLED_KEY.title)))
})

test('文案 key 各端统一，中英都有（en.ts 同步）', () => {
  assert.deepEqual({ ...GROUP_DISABLED_KEY }, {
    title: 'group.disabled.title', body: 'group.disabled.body', back: 'group.disabled.back',
  })
  for (const k of Object.values(GROUP_DISABLED_KEY)) {
    const zh = groupDisabledText(k as keyof typeof GROUP_DISABLED_KEY)
    assert.ok(zh && zh !== k, `中文原文没取到：${k}`)
    const enText = en[zh]
    assert.ok(enText, `en.ts 缺 ${zh}`)
    assert.equal(/[\u4e00-\u9fff]/.test(enText), false, `英文里还有汉字：${enText}`)
  }
  assert.equal(en[groupDisabledText(GROUP_DISABLED_KEY.back)], 'Back to home')
})

// ---------- ③ 源码守卫 ----------

test('VITE_GROUP 的读点只有一处（src/config/group.ts）', () => {
  const hits = srcFiles().filter((f) => src(f).includes('import.meta.env.VITE_GROUP'))
  assert.deepEqual(hits, ['src/config/group.ts'])
  const vc = src('vite.config.ts')
  assert.ok(vc.includes("'import.meta.env.VITE_GROUP': JSON.stringify(GROUP)"), 'vite 没在 define 里注入 VITE_GROUP')
  assert.ok(/function groupOf\(\)/.test(vc), '缺 VITE_GROUP 的构建期解析')
  assert.ok(vc.includes('VITE_GROUP 只能是 0 | 1'), '非法值要在构建期硬失败')
})

test('Group 页面只有一个入口：除了 Group 那一族自己，谁都不许直接 import（绕过别名就绕过了 0 档空壳）', () => {
  // Group 那一族（页面 + 它们的私有 lib + 别名真身）：它们之间互相引用是正常的，本来就在同一个按需块里
  const family = new Set([
    'src/pages/Projects.tsx', 'src/pages/ProjectHome.tsx', 'src/pages/ProjectMembers.tsx', 'src/pages/ProjectSettings.tsx',
    'src/pages/ProjectCompare.tsx', 'src/pages/ProjectExport.tsx', 'src/pages/ProjectShareLinks.tsx', 'src/pages/SharedProject.tsx',
    'src/pages/ReviewReport.tsx', 'src/pages/IterationDetail.tsx', 'src/pages/JoinTeam.tsx', 'src/pages/SessionView.tsx',
    'src/lib/group.ts', 'src/lib/groupI18n.ts', 'src/lib/reviewGate.ts', 'src/lib/reviewTask.ts', 'src/lib/teamInvite.ts',
  ])
  const target = /from '(?:\.\.\/pages\/|\.\/)(Projects|ProjectHome|ProjectMembers|ProjectSettings|ProjectCompare|ProjectExport|ProjectShareLinks|SharedProject|ReviewReport|IterationDetail|JoinTeam|SessionView)'/
  const leak = srcFiles()
    .filter((f) => !family.has(f) && !f.startsWith('src/group/'))
    .filter((f) => target.test(src(f)))
  assert.deepEqual(leak, [], '这些文件直接 import 了 Group 页面（应改走 @group-pages / @group-settings）')
})

test('Group 页面在 0 档不注册：@group-pages / @group-settings 别名指空壳，空壳里没有真页面', () => {
  const vc = src('vite.config.ts')
  assert.ok(vc.includes("GROUP_ON ? './src/group/pages.tsx' : './src/group/pages-stub.tsx'"), '@group-pages 别名没按开关指')
  assert.ok(vc.includes("GROUP_ON ? './src/group/settings.tsx' : './src/group/settings-stub.tsx'"), '@group-settings 别名没按开关指')
  const ts = src('tsconfig.json')
  assert.ok(ts.includes('"@group-pages": ["./src/group/pages.tsx"]') && ts.includes('"@group-settings": ["./src/group/settings.tsx"]'))
  // 空壳不许 import 真页面（否则 chunk 又进包了）
  for (const stub of ['src/group/pages-stub.tsx', 'src/group/settings-stub.tsx']) {
    const s = src(stub)
    assert.equal(/import .*from '.*(pages\/|lib\/group)/.test(s), false, `${stub} 还 import 了真页面`)
    assert.equal(/client|request\(/.test(s), false, `${stub} 里不该有请求`)
  }
  // 真入口只有它自己 lazy 取 pages/Projects
  assert.ok(src('src/group/pages.tsx').includes("import('../pages/Projects')"))
})

test('路由 / 导航 / 设置行都是同一个常量收口', () => {
  const app = src('src/App.tsx')
  assert.ok(app.includes("import { GroupRoutePage } from '@group-pages'"), 'App 没走别名')
  assert.ok(app.includes('groupEnabled && isGroupPage(page) && <GroupRoutePage page={page} />'), 'Group 路由没带 groupEnabled 守卫')
  assert.ok(app.includes("!groupEnabled && isGroupPage(page0) ? 'chat'"), '0 档深链没落回聊天')
  // 导航项：主栏、功能详情页的「在主栏显示」同源于 lib/tabOrder 的 ALL_NAV / navItems
  assert.ok(src('src/lib/tabOrder.ts').includes('export const navItems'))
  assert.ok(src('src/lib/tabOrder.ts').includes('group || !isGroupPage(p)'))
  // D7：管理页下线（功能开关回到开发者选项），主栏与「功能模块」表同源这条改由功能详情页钉住
  assert.ok(src('src/pages/FeatureDetail.tsx').includes('ALL_NAV'))
  // 设置首页：不再直接 import ProjectSettings（那是 Group 页面），改走别名空壳
  const st = src('src/pages/Settings.tsx')
  assert.equal(/from '\.\/ProjectSettings'/.test(st), false, 'Settings 还直接 import 了 ProjectSettings')
  assert.ok(st.includes("from '@group-settings'"))
})

test('#join= 在两种产物里都兑换：main 里没有按 groupEnabled 拦兑换的分支', () => {
  const main = src('src/main.tsx')
  // 启动判定集中到 lib/groupJoin（main 不再自己读 takeHashJoinLink）
  assert.ok(main.includes('const bootJoin = takeBootJoin(groupEnabled)'))
  assert.equal(/import \{[^}]*takeHashJoinLink[^}]*\} from '\.\/lib\/join'/.test(main), false, 'main 自己读了 hash 链接')
  // 配对加入（#join=）不属于 Group：兑换那条路上不许有任何 groupEnabled 开关
  assert.equal(/if \(!groupEnabled\)/.test(main), false, 'main 里还有按 groupEnabled 拦兑换的分支')
  assert.ok(main.includes('joinWithLink(link, undefined, { stillWanted: () => joinRoundActive(round) })'), '热启动那条照旧兑换')
  assert.ok(main.includes("const hashJoin = bootJoin.kind === 'join' ? bootJoin.link : null"), '模块加载那条照旧兑换（两档同一个分支）')
  // 只有「团队邀请」才落到固定页，而且固定页那一条在连接之前：不建 WebSocket、不发 RPC
  assert.ok(main.includes('const bootNoGroup = bootJoin.kind === \'no_group\''))
  const fixed = main.indexOf('if (noGroupJoin) return <><NoGroupJoin')
  assert.ok(fixed > 0 && fixed < main.indexOf('if (noCore && !session && !joining) return'), '固定页要排在分流页 / 连接之前')
  // 固定页不连、不弹（bootNoGroup 先把 noCore 定成 true，不进 needFirstOpen）
  assert.ok(main.includes("const [noCore, setNoCore] = useState<boolean | null>(bootNoGroup ? true"))
})
