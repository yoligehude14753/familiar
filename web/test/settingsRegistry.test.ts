// 干什么：设置 SSOT 的契约测试（UI 根治 spec §4.1-§4.4）：Core 的行契约、构建期生成的 Web 键集、settingsRegistry 的穷举与兜底、
//   D7 收口（契约 1）的扣除项（admin / diaries / vault / own-machine 下线，naming 新增）、
//   详情页四态 ResourceStateView。这几条就是「Core 声明了、端上漏配 → 空白页 / 静默丢行」的防回归闸门。
// 怎么跑：web/node_modules/.bin/rolldown web/test/settingsRegistry.test.ts --file /tmp/pam-settingsRegistry.test.cjs --platform node --format cjs && node --test /tmp/pam-settingsRegistry.test.cjs
// 需要：web/node_modules；python3（校验生成的键集没过期，没有 python3 时那条跳过）；不连 Core。
//
// 为什么注册表这一半是「读源码」而不是 import 进来：settingsRegistry.ts 必须 import 真实页面组件（spec §4.2 的 `component: SkillsPage`），
// 而页面依赖链在 node 里跑不起来 —— components/ui.tsx 模块顶层读 window.matchMedia / document.documentElement，pages/Connectors 静态 import 了
// assets/brands/*.svg（web/test/run_all.sh 只给了 --module-types .css=empty），pages/Feed → components/InstallHint 里还有动态 import（单文件 cjs 打包不允许）。
// 所以这里走静态契约校验（和 scripts/check_ui_invariants.py 的 Core↔Registry 行契约同一口径），运行期形状由
// `SETTINGS_ROW_SPECS satisfies Record<WebSettingsRowKey, SettingsEntrySpec>` 在 tsc 阶段强制（多一行 / 少一行都编译不过）。
// 哪天 run_all.sh 支持 .svg=empty + --inlineDynamicImports 并补上 matchMedia 桩，就可以把下面的读源码换成直接 import。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { spawnSync } from 'node:child_process'
import { createElement } from 'react'
import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  CORE_ONLY_SETTINGS_ROW_KEYS,
  CORE_SETTINGS_ROW_KEYS,
  SETTINGS_ROW_IN_ROOT_PAGE,
  SETTINGS_ROW_KINDS,
  SETTINGS_ROW_PLATFORMS,
  WEB_SETTINGS_ROW_KEYS,
} from '../src/generated/settingsRowKeys'
import {
  isResourceReady,
  ResourceStateView,
  resourceError,
  resourceLoading,
  resourceNotFound,
  resourceReady,
  type ResourceState,
  type ResourceStateViewProps,
} from '../src/components/ResourceStateView'

const rd = (p: string) => readFileSync(['web', '..'].map((d) => resolve(d, p)).find(existsSync)!, 'utf8')
const REGISTRY = rd('src/lib/settingsRegistry.ts')

/** 从注册表源码里切出一个 `export const NAME = { … }` 的对象体（跳过字符串与行注释，按括号深度配对） */
function objectBody(name: string): string {
  const at = REGISTRY.indexOf(`export const ${name}`)
  assert.ok(at >= 0, `settingsRegistry.ts 里找不到 export const ${name}`)
  const eq = REGISTRY.indexOf('=', at)
  assert.ok(eq > at, `export const ${name} 没有初始化`)
  const open = REGISTRY.indexOf('{', eq)
  let depth = 0
  for (let i = open; i < REGISTRY.length; i++) {
    const c = REGISTRY[i]
    if (c === '/' && REGISTRY[i + 1] === '/') { i = REGISTRY.indexOf('\n', i); if (i < 0) break; continue }
    if (c === "'" || c === '"') { const q = c; for (i++; i < REGISTRY.length && REGISTRY[i] !== q; i++) if (REGISTRY[i] === '\\') i++; continue }
    if (c === '{') depth++
    else if (c === '}' && --depth === 0) return REGISTRY.slice(open + 1, i)
  }
  assert.fail(`export const ${name} 的对象没闭合`)
}

/** 一行一个条目（注册表约定：每个设置项写在一行里，测试按行读）→ key 到条目内容的映射 */
function entriesOf(name: string): Map<string, string> {
  const out = new Map<string, string>()
  for (const line of objectBody(name).split('\n')) {
    const m = /^ {2}(?:'([\w-]+)'|([A-Za-z_][\w-]*)): \{ (.*) \},?$/.exec(line)
    if (m) out.set(m[1] ?? m[2], m[3])
  }
  return out
}

/**
 * D7 收口（契约 1）之后端上要实现的键：Web 键集减去下线的行（admin / diaries / vault / own-machine），
 * 加上新增的「称呼」（naming）。生成文件重生成前后都是同一组 21 个键：
 *   重生成前 Web 键集还是旧的 24 个（含四个已下线的），扣掉后 20 个再补 naming；
 *   重生成后 Web 键集就是 21 个（已含 naming，也没有下线的四行），扣不动、也不用补。
 */
const RETIRED_ROW_KEYS = ['admin', 'diaries', 'vault', 'own-machine']
const expectedRowKeys = (): string[] => {
  const web = WEB_SETTINGS_ROW_KEYS as readonly string[]
  const kept = web.filter((k) => !RETIRED_ROW_KEYS.includes(k))
  return [...kept, ...(kept.includes('naming') ? [] : ['naming'])].sort()
}

const rowEntries = entriesOf('SETTINGS_ROW_SPECS')
const extraEntries = entriesOf('EXTRA_SETTINGS_SUBPAGES')
const kindOf = (e: string) => /kind: '(subpage|own_page)'/.exec(e)?.[1] ?? ''
const iconOf = (e: string) => /icon: '([\w-]+)'/.exec(e)?.[1] ?? ''
const componentOf = (e: string) => /component: ([A-Za-z_][\w]*)\.?/.exec(e)?.[1] ?? ''
const locOf = (e: string, field: 'target' | 'fallbackBack') => {
  const m = new RegExp(`${field}: \\{ page: '([^']+)'(?:, q: \\{ ([^}]*) \\})? \\}`).exec(e)
  if (!m) return null
  const q: Record<string, string> = {}
  for (const pair of (m[2] ?? '').split(',').filter((x) => x.trim())) {
    const p = /^\s*([\w-]+): '([^']*)'\s*$/.exec(pair)
    if (p) q[p[1]] = p[2]
  }
  return Object.keys(q).length ? { page: m[1], q } : { page: m[1] } // 没有 q 就不带这个键（和注册表字面量一致）
}
const ownPages = [...rowEntries].filter(([, e]) => kindOf(e) === 'own_page').map(([k]) => k)
const subpages = [...rowEntries, ...extraEntries].filter(([, e]) => kindOf(e) === 'subpage')

// ---- §4.1 Core 行契约 → 构建期生成的键集

test('生成的键集：Web 键都来自 Core 且保持 Core 顺序，只有 default-assistant 是 Core 声明了、Web 不支持', () => {
  // 行数不写死（契约 1 之后是 Core 22 / Web 21）：这里只钉两个方向的一致性，行数由交接清单与 gen_settings_keys.py --check 管
  assert.ok(CORE_SETTINGS_ROW_KEYS.length > WEB_SETTINGS_ROW_KEYS.length, 'Core 至少要多出 default-assistant 那一行')
  assert.equal(new Set(CORE_SETTINGS_ROW_KEYS).size, CORE_SETTINGS_ROW_KEYS.length, 'Core 行 key 有重复')
  assert.equal(new Set(WEB_SETTINGS_ROW_KEYS).size, WEB_SETTINGS_ROW_KEYS.length, 'Web 行 key 有重复')
  // Web 键 = Core 键里 platforms 含 web / all 的；两个方向都要对（漏一个 = 端上实现不完，多一个 = 端上实现了 Core 没声明的行）
  const web = new Set<string>(WEB_SETTINGS_ROW_KEYS)
  assert.deepEqual(CORE_SETTINGS_ROW_KEYS.filter((k) => web.has(k)), [...WEB_SETTINGS_ROW_KEYS], 'Web 键必须都来自 Core 且保持 Core 顺序')
  for (const k of WEB_SETTINGS_ROW_KEYS) {
    const plats = SETTINGS_ROW_PLATFORMS[k]
    assert.ok(plats.includes('all') || plats.includes('web'), `${k} 在 Web 键集里，platforms 却不含 web/all：${plats.join(',')}`)
  }
  // 「Core 声明了但 Web 不支持」的那一行：default-assistant 只给了 android（产品待确认 android 或 all）
  assert.deepEqual([...CORE_ONLY_SETTINGS_ROW_KEYS], ['default-assistant'])
  assert.ok(!web.has('default-assistant'), 'default-assistant 现在是 android 专属，不进 Web 键集')
  assert.deepEqual([...SETTINGS_ROW_PLATFORMS['default-assistant']], ['android'])
  // Core 键 = Web 键 + Core 独有，不重不漏
  assert.deepEqual([...WEB_SETTINGS_ROW_KEYS, ...CORE_ONLY_SETTINGS_ROW_KEYS].sort(), [...CORE_SETTINGS_ROW_KEYS].sort())
})

test('生成的 TS 与 core/src/pam/modules/settings_rows.toml 同步（--check 不过 = 有人手改了生成文件或忘了重跑脚本）', (ctx) => {
  const script = ['web/scripts/gen_settings_keys.py', 'scripts/gen_settings_keys.py'].map((p) => resolve(p)).find(existsSync)
  assert.ok(script, '找不到 web/scripts/gen_settings_keys.py')
  if (spawnSync('python3', ['--version']).error) {
    ctx.skip('这台机器没有 python3：跳过生成文件同步校验')
    return
  }
  const r = spawnSync('python3', [script!, '--check'], { encoding: 'utf8' })
  assert.equal(r.status, 0, `生成的 web/src/generated/settingsRowKeys.ts 过期了：cd web && npm run gen:settings\n${r.stderr || r.stdout}`)
})

// ---- §4.2 注册表 = Web 键集的穷举

test('SettingsRowKey 与 SETTINGS_ROW_SPECS 键集合完全一致（编译期由 satisfies 强制，这里钉运行期的字面量）', () => {
  // Core 独有的行（default-assistant）由生成文件给出，注册表只透传、不实现
  assert.match(REGISTRY, /export const CORE_ONLY_SETTINGS_ROWS: readonly CoreOnlySettingsRowKey\[\] = CORE_ONLY_SETTINGS_ROW_KEYS/)
  assert.deepEqual([...rowEntries.keys()].sort(), expectedRowKeys(), 'SETTINGS_ROW_SPECS 的条目集合不对（或有人把某个条目写成了多行）')
  for (const k of expectedRowKeys()) assert.ok(rowEntries.has(k), `契约 1 要 ${k}，注册表里没有`)
  assert.match(REGISTRY, /export const RETIRED_ROW_KEYS = \['admin', 'diaries', 'vault', 'own-machine'\] as const/)
})

test('每一行的 kind 与 Core 一致；5 个整页行都是 own_page（admin / diaries 已随 D7 下线）', () => {
  // 生成文件里还没有的行（重生成前只有新增的 naming）：kind 由契约 1 给，等生成文件跟上之后下面的循环就全覆盖了
  const notGenerated = [...rowEntries.keys()].filter((k) => !(k in SETTINGS_ROW_KINDS))
  assert.deepEqual(notGenerated.sort(), (WEB_SETTINGS_ROW_KEYS as readonly string[]).includes('naming') ? [] : ['naming'])
  for (const [k, e] of rowEntries) {
    if (!(k in SETTINGS_ROW_KINDS)) continue
    assert.equal(kindOf(e), SETTINGS_ROW_KINDS[k as keyof typeof SETTINGS_ROW_KINDS], `${k} 的形态和 Core 的 kind 不一致`)
  }
  assert.deepEqual([...ownPages].sort(), ['artifacts', 'feed', 'goals', 'memory', 'workflows'], 'spec §4.3 的整页行（D7 之后 5 个）')
  // Core 标了 own_page = true 的功能必须也是整页
  for (const k of ['feed', 'goals', 'artifacts', 'workflows']) assert.ok(ownPages.includes(k), `Core 说 ${k} 是 own_page 功能`)
})

test('own_page 每行都有可用的 target（page 非空，q 的值都是字符串）', () => {
  const expect: Record<string, string> = {
    memory: 'memory', feed: 'feed', goals: 'goals', artifacts: 'artifacts', workflows: 'workflows',
  }
  for (const k of ownPages) {
    const t = locOf(rowEntries.get(k)!, 'target')
    assert.ok(t, `${k} 缺 target：?p=${k} 会退回空白页（F-07）`)
    assert.equal(t!.page, expect[k], `${k} 的 target 应该指向 ${expect[k]} 整页`)
    for (const [qk, qv] of Object.entries(t!.q ?? {})) assert.equal(typeof qv, 'string', `${k} 的 target.q.${qk} 不是字符串`)
    assert.ok(iconOf(rowEntries.get(k)!), `${k} 缺 icon：根页那一行会画成「···」`)
  }
})

test('subpage 每行都有 component；占位只有 about / developer 两个，且源码里留着 TODO(第二批)', () => {
  const pending = new Set<string>()
  for (const [k, e] of subpages) {
    const c = componentOf(e)
    assert.ok(c, `${k} 没有 component：进 ?p=${k} 只能画空白`)
    // 占位：Settings.tsx 内部还没拆出来的 About / Developer，用的都是同一个空组件
    if (c === 'SettingsInternalPlaceholder') pending.add(k)
  }
  assert.deepEqual([...pending].sort(), ['about', 'developer'], '占位名单变了：About / Developer 拆成独立页面后，这两个要从占位换成真组件并把占位名单一起删掉')
  assert.match(REGISTRY, /TODO\(第二批\): About/)
  assert.match(REGISTRY, /TODO\(第二批\): Developer/)
  // 占位组件只能是同一个函数（不然就不是「占位」而是偷偷塞了别的东西）
  assert.equal(/function SettingsInternalPlaceholder\(\)/.test(REGISTRY), true, '占位组件 SettingsInternalPlaceholder 不见了吗')
})

test('EXTRA_SETTINGS_SUBPAGES 不重复、也不和 Core 行撞 key；ALL_SETTINGS_ENTRIES = 两者之和', () => {
  assert.deepEqual([...extraEntries.keys()].sort(), ['developer', 'legal', 'own-machine', 'share']) // naming 升成 Core 行，own-machine 降成设备页的子页
  for (const k of extraEntries.keys()) assert.ok(!rowEntries.has(k), `同一个 key 既在 Core 行里又在 EXTRA 里：合并时会被静默覆盖（${k}）`)
  for (const [, e] of extraEntries) assert.equal(kindOf(e), 'subpage', 'EXTRA_SETTINGS_SUBPAGES 里只能放子页')
  // 合并：ALL_SETTINGS_ENTRIES 只由这两份合成，不许再手写第三份清单
  const all = objectBody('ALL_SETTINGS_ENTRIES')
  assert.match(all, /\.\.\.SETTINGS_ROW_SPECS/)
  assert.match(all, /\.\.\.EXTRA_SETTINGS_SUBPAGES/)
  assert.equal(all.replace(/\.\.\.(SETTINGS_ROW_SPECS|EXTRA_SETTINGS_SUBPAGES),?/g, '').trim(), '', 'ALL_SETTINGS_ENTRIES 里除了两份展开不该有别的条目')
})

// ---- §4.2 / §3 返回键：fallbackBack 是静态树父页，深链直达时才有用

test('defaultBack 需要的东西齐全：每个 subpage 都有合法的 fallbackBack，特殊子页的父页写对', () => {
  for (const [k, e] of subpages) {
    const fb = locOf(e, 'fallbackBack')
    assert.ok(fb, `${k} 缺 fallbackBack：深链直达时返回键没有去处`)
    assert.ok(fb!.page.length > 0, `${k} 的 fallbackBack.page 是空的`)
    for (const [qk, qv] of Object.entries(fb!.q ?? {})) assert.ok(qv && qv.length > 0, `${k} 的 fallbackBack.q.${qk} 是空的：返回键会回到一个空 ?p=`)
  }
  // 静态树（spec §4.2）：开发者选项在关于里，导入记忆 / 法律与隐私在数据控制里，分享算力在模型里，称呼在设置根页
  const fb = (k: string) => locOf((rowEntries.get(k) ?? extraEntries.get(k))!, 'fallbackBack')
  assert.deepEqual(fb('developer'), { page: 'settings', q: { p: 'about' } })
  assert.deepEqual(fb('import-memory'), { page: 'settings', q: { p: 'data-controls' } })
  assert.deepEqual(fb('legal'), { page: 'settings', q: { p: 'data-controls' } })
  assert.deepEqual(fb('share'), { page: 'settings', q: { p: 'model' } })
  assert.deepEqual(fb('naming'), { page: 'settings' }) // 称呼升成 Core 行（提醒与偏好组）
  assert.deepEqual(fb('own-machine'), { page: 'settings' }) // 用我自己的机器从设备页进，返回兜底到设置根页
  // 其余设置子页的父页就是设置根页
  for (const [k, e] of rowEntries) {
    if (kindOf(e) !== 'subpage' || k === 'import-memory') continue
    assert.deepEqual(locOf(e, 'fallbackBack'), { page: 'settings' }, `${k} 的静态父页应该是设置根页`)
  }
})

test('设置根页要画的行：Core 行序、去掉只在 [[subpage]] 里登记的子页', () => {
  // 契约 1 的五组共 21 行，Web 少 default-assistant（android 专属）= 20 行。
  // 生成文件重生成前是旧的 23 行，扣掉已下线的 admin / diaries / vault / own-machine 之后是 19 行，加上新升上来的 naming 正好 20
  const root = [...WEB_SETTINGS_ROW_KEYS].filter((k) => SETTINGS_ROW_IN_ROOT_PAGE[k] && !RETIRED_ROW_KEYS.includes(k))
  assert.equal(root.length + (root.includes('naming') ? 0 : 1), 20)
  assert.ok(!root.includes('import-memory'), 'import-memory 是数据控制页里的子页，不占设置根页的一行')
  for (const k of root) assert.ok(rowEntries.has(k), `根页的 ${k} 没有注册表条目 → 画不出来`)
  // 注册表不许 import Settings.tsx（环）也不许回头读 settingsRows.ts（第二份清单回潮）
  assert.doesNotMatch(REGISTRY, /from '\.\.\/pages\/Settings'/, '注册表不能 import Settings.tsx：那是它的使用方')
  assert.doesNotMatch(REGISTRY, /from '\.\/settingsRows'/, '注册表是唯一真源，不能回头读 lib/settingsRows.ts 的旧清单')
})

test('每个组件都是真 import 进来的；图标都是 Icon.tsx 里真有的名字（没有的回落成「···」）', () => {
  const used = new Set(subpages.map(([, e]) => componentOf(e)).filter(Boolean))
  for (const c of used) {
    if (c === 'SettingsInternalPlaceholder') continue // 本文件自己定义的占位
    if (new RegExp(`function ${c}\\(`).test(REGISTRY)) continue // 本文件自己写的适配组件（id 从路由取）
    assert.match(REGISTRY, new RegExp(`import \\{[^}]*\\b${c}\\b[^}]*\\} from`), `${c} 没在注册表里 import 过`)
  }
  const icons = new Set([...rd('src/components/Icon.tsx').matchAll(/^  '([\w-]+)': \[/gm)].map((m) => m[1]))
  assert.ok(icons.size > 50, '没解析到图标表')
  for (const [k, e] of [...rowEntries, ...extraEntries]) {
    const icon = iconOf(e)
    if (icon) assert.ok(icons.has(icon), `${k} 的图标 ${icon} 不存在`)
  }
})

// ---- §4.4 详情页四态

// 单测文件是 .ts（run_all.sh 只扫 test/*.test.ts），所以用 createElement 而不是 JSX 画 ResourceStateView
const view = (props: ResourceStateViewProps<unknown>, children?: ReactNode) =>
  renderToStaticMarkup(createElement(ResourceStateView<unknown>, props, children))

test('ResourceStateView：四态齐全，ready 不自己渲染数据，找不到不是错误', () => {
  assert.match(view({ state: resourceLoading() }), /role="status"/) // 行内三点
  assert.match(view({ state: { kind: 'loading' }, loading: createElement('p', null, '骨架') }), /骨架/)

  assert.match(view({ state: resourceReady({ id: 'feed' }) }, createElement('p', null, '内容')), /内容/)
  assert.equal(view({ state: resourceReady(1) }), '', 'ready 只放状态，内容由调用方给')

  const notFound = view({ state: resourceNotFound('nope') })
  assert.match(notFound, /class="empty"/)
  assert.doesNotMatch(notFound, /重试/, '找不到不给重试：重试再多次也还是没有，给的是返回')
  assert.match(view({ state: resourceNotFound('nope'), notFound: createElement('button', null, '返回') }), /返回/)

  let retried = 0
  const failed = view({ state: resourceError('连不上', () => { retried++ }) })
  assert.match(failed, /连不上/)
  assert.match(failed, /重试/)
  assert.equal(view({ state: resourceError('连不上', () => {}), error: createElement('p', null, '自定义') }), '<p>自定义</p>')
  assert.equal(retried, 0, '渲染不该触发重试')
})

test('ResourceState 构造器与类型收窄：ready 才拿得到 data', () => {
  assert.deepEqual(resourceLoading(), { kind: 'loading' })
  assert.deepEqual(resourceReady(3), { kind: 'ready', data: 3 })
  assert.deepEqual(resourceNotFound('x'), { kind: 'not_found', resourceId: 'x' })
  const f = () => {}
  assert.deepEqual(resourceError('坏了', f), { kind: 'error', message: '坏了', onRetry: f })
  const st: ResourceState<number> = resourceReady(3)
  assert.equal(isResourceReady(st), true)
  if (isResourceReady(st)) assert.equal(st.data, 3)
  assert.equal(isResourceReady<number>({ kind: 'not_found', resourceId: 'x' }), false)
  assert.equal(isResourceReady<number>({ kind: 'error', message: 'x', onRetry: f }), false)
})
