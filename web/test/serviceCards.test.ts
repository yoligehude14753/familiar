// 干什么：设置 › 服务（D9 + D10）卡片市场的契约守卫 —— 三组标题与顺序、认证标签三态、本机脚本接管的只读态、
//   API Key 卡的「去哪拿 Key → 测试并保存（connectors.configure）→ 断开」这条路，以及界面上绝不出现「连接器」/「Connectors」。
//   为什么是源码守卫而不是 SSR：这一页静态 import 了 lib/brandLogos（`import x from '../assets/brands/x.svg'`），
//   test/run_all.sh 只给 rolldown 映射了 `.css=empty`，.svg 会被当 JSX 解析而打包失败；所以这里按仓库里 settingsIA 的做法守源码。
//   等 run_all.sh 补上 `--module-types .css=empty,.svg=empty` 之后，authTag / groupServices 可以直接补 SSR 用例。
// 怎么跑（web/ 下）：bash test/run_all.sh serviceCards
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const rd = (p: string) => readFileSync([resolve('web', p), resolve(p)].find((x) => existsSync(x))!, 'utf8')
const src = rd('src/pages/Connectors.tsx')

test('三组固定顺序：联网搜索 › 出行查价 › 抓取与效率', () => {
  const at = (s: string) => src.indexOf(s)
  assert.ok(at("title: t('联网搜索')") > 0, '缺「联网搜索」组')
  assert.ok(at("title: t('出行查价')") > at("title: t('联网搜索')"), '「出行查价」应排在「联网搜索」后面')
  assert.ok(at("title: t('抓取与效率')") > at("title: t('出行查价')"), '「抓取与效率」应排在「出行查价」后面')
  // 分组按 Core 给的 category，认不出的老条目才回退
  assert.match(src, /c\.category === 'search' \|\| c\.category === 'travel' \|\| c\.category === 'workspace'/)
  assert.match(src, /return c\.kind === 'search_provider' \? 'search' : 'workspace'/)
  // 老 Core 一条 category 都没有：整页不分组，不硬摆位置
  assert.match(src, /if \(!list\.some\(\(c\) => c\.category\)\)/)
})

test('认证标签三态：免 Key / OAuth / API Key，认 Core 的 auth 字段', () => {
  assert.match(src, /\{ none: t\('免 Key'\), oauth: t\('OAuth'\), api_key: t\('API Key'\) \}/)
  assert.match(src, /if \(c\.auth === 'none' \|\| c\.auth === 'oauth' \|\| c\.auth === 'api_key'\) return c\.auth/)
})

test('三态各配一条路：免 Key 一键开关、OAuth 浏览器授权、API Key 表单', () => {
  // 免 Key：一键开关（默认已开的 Fli / RouteAnyDay 进来就是 connected）
  assert.match(src, /if \(auth === 'none'\)[\s\S]{0,400}<Switch on=\{on\}/)
  assert.match(src, /'connectors\.connect' : 'connectors\.disconnect'/)
  // OAuth：沿浏览器授权，成功后由 Core 保管令牌
  assert.match(src, /if \(auth === 'oauth'\)[\s\S]{0,600}t\('在浏览器里授权'\)/)
  assert.match(src, /mcp\.oauth\.login/)
  assert.match(src, /'connectors\.login_save'/)
  // API Key：动态字段 + 去哪拿 Key + 测试并保存 + 断开
  assert.match(src, /c\.fields\?\.length \? c\.fields : \[/)
  assert.match(src, /c\.key_guide\?\.url/)
  assert.match(src, /'connectors\.configure', \{ id: c\.id, values, test: true \}/)
  assert.match(src, /t\('测试并保存'\)/)
  assert.match(src, /t\('断开'\)/)
  // 探活结果按 check.status 说人话，不把 Core 的英文原话摊上界面
  assert.match(src, /r\.check\?\.status/)
  assert.match(src, /reauth_required: t\('这个 Key 被拒绝了，换一个再试'\)/)
})

test('本机脚本接管的 Grok Search：只读已连接态，不渲染表单、不给断开', () => {
  assert.match(src, /export const isManaged = \(c: Service\) => c\.managed_by === 'local_script'/)
  assert.match(src, /if \(isManaged\(c\)\) return <span className="t-caption">\{t\('请在 Agent Computer 上修改搜索设置。'\)\}<\/span>/)
  // 只读卡上不能冒出 configure / disconnect 的入口
  const managedBlock = src.slice(src.indexOf('if (isManaged(c)) return'), src.indexOf("if (auth === 'none')"))
  assert.doesNotMatch(managedBlock, /connectors\.configure|connectors\.disconnect/)
})

test('每张卡露四样：名称、一句话简介、认证标签、状态点', () => {
  assert.match(src, /<h3 className="fcard-title">/)
  assert.match(src, /<p className="t-body" style=\{\{ margin: 0, overflowWrap: 'anywhere' \}\}>\{c\.summary\}<\/p>/)
  assert.doesNotMatch(src, /WebkitLineClamp|className="fcard-sum"/)
  assert.match(src, /<span className="chip">\{authTag\(c\)\}<\/span>/)
  assert.match(src, /<i className=\{`dot \$\{st\.dot\}`\} aria-hidden \/>/)
  assert.match(src, /\n  connected: \{ dot: 'ok', text: t\('已连接'\) \}/)
})

test('用户可见文案只有「服务」：不出现「连接器」，也没有 t(\'…Connectors…\')', () => {
  assert.doesNotMatch(src, /连接器/)
  assert.doesNotMatch(src, /t\([^)]*Connectors/)
  assert.match(src, /<Head title=\{t\('服务'\)\}/)
})
