// 干什么：把「没有 Core 上下文」做成合法状态（P0 全页崩溃的回归闸，2026-12-13 集成线 5b1b8f1b）。
//   修前：main.tsx 把 FirstRunGuide 挂在 CoreCtx.Provider **外面**，它自己的 useQuery('naming.get') → useConn() →
//   useState(c.info)，c 是 null → TypeError: Cannot read properties of null (reading 'info') → AppErrorBoundary 兜底，
//   访客页 / 检视报告页 / 首页 / 项目页四个页面全变成「没加载出来 / 出了点问题，再试一次 / 重试」。
//   ① 无 CoreCtx.Provider 时：FirstRunGuide 与直接用 useCoreMaybe/useConn/useQuery/useEvents 的组件必须渲染空态、不抛；
//      attach(null) 走显式「没有 Core」分支：不排队、不读 client.info、不抛。
//   ② 访客页数据契约：把后端 GET /v1/shared/<tok>/ 的真实回包（members[] 3 位 / deliverables[] 1 个）喂给访客页的
//      解析 + 渲染，成员与交付物都要真渲染出来（访客页本来就不依赖任何 Core 上下文）。
// 怎么跑（web 下）：bash test/run_all.sh noCoreContext
// 需要：web/node_modules；服务端渲染，不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { useConn, useCoreMaybe, useEvents, useQuery } from '../src/lib/core'
import { FirstRunGuide } from '../src/components/FirstRunGuide'
import { MemberChips } from '../src/pages/ProjectHome'
import { SharedDeliverables } from '../src/pages/SharedProject'
import { asProject, deliverablesOf } from '../src/lib/group'
import { attach } from '../src/lib/attach'
import type { CoreClient } from '../src/lib/client'

const render = (el: any) => renderToStaticMarkup(el)
const text = (html: string) => html.replace(/<[^>]*>/g, '')

/** 一个只有部分字段的 client：服务端渲染里不能订阅事件（与 web/test 其它文件同一口径） */
const fakeClient = { info: { state: 'connected' } } as unknown as CoreClient

// ---------------------------------------------------------------- ① 无 Core 上下文
test('无 Core 上下文：FirstRunGuide 直接渲染不抛（修前是 reading \'info\' 的 TypeError）', () => {
  let html = ''
  assert.doesNotThrow(() => { html = render(h(FirstRunGuide, { client: fakeClient })) },
    '引导层挂在 main.tsx 主界面之上，自己不在 CoreCtx.Provider 里；它不能因为「没有上下文」就崩掉整页')
  // 没有 onboarding 状态（不连 Core）时这一层什么都画不出来：空态，不是错误态、更不是异常
  assert.equal(html, '', '还没准备好就不画半截引导，也不画错误页')
})

test('无 Core 上下文：useConn / useQuery / useEvents / useCoreMaybe 都走明确空态，不解引用 null', () => {
  let seen: { conn: string; data: unknown; loading: boolean; core: string } | null = null

  function Probe() {
    const c = useCoreMaybe()
    const conn = useConn()
    const q = useQuery('naming.get', {})
    useEvents(['x.updated'], () => {})
    seen = { conn: conn.state, data: q.data, loading: q.loading, core: c ? 'client' : 'null' }
    return h('div', null, `state=${conn.state}`)
  }

  let html = ''
  assert.doesNotThrow(() => { html = render(h(Probe)) }, '没有 Provider 时这几个 hook 一律不许抛')
  assert.match(html, /state=idle/, '没有 Core 时连接状态是中性值 idle（不是「连不上」也不是崩）')
  assert.ok(seen, '组件真的渲染了')
  const s = seen as unknown as { conn: string; data: unknown; loading: boolean; core: string }
  assert.equal(s.conn, 'idle')
  assert.equal(s.core, 'null', 'useCoreMaybe 在 Provider 外必须如实给 null')
  assert.equal(s.data, null, '没有 Core 就没有数据，也不假装有')
  assert.equal(s.loading, false, '不会永远挂着「加载中」等一个不会来的请求')
})

test('无 Core 上下文：attach(null) 是显式空分支——不排队、不读 client、不抛', () => {
  const a = attach(null)
  assert.equal(a.list('draft').length, 0)
  assert.doesNotThrow(() => { a.clear('draft'); a.retry('draft', 'x'); a.remove('draft', 'x') })
  assert.equal(a.take('draft').length, 0, '没有 Core 就没有可发送的附件，调用方不用改')
})

// ---------------------------------------------------------------- ② 访客页数据契约
/** 真实回包（GET /v1/shared/<tok>/，:18897 隔离核跑出来的，members 3 / deliverables 1）：形状漂了就红在这 */
const SHARED_HEAD = {
  iterations: { items: [], total: 3 },
  read_only: true,
  project: {
    project_id: 'prj_case1',
    name: '证监会二轮反馈（Case1）',
    kind: 'finance',
    visibility: 'team',
    status: 'active',
    created_at: 1797149163785,
    updated_at: 1797149163785,
    members: [
      { member_id: 'mem_zhangsan', role: 'owner', display_name: '' },
      { member_id: 'mem_lisi', role: 'editor', display_name: '' },
      { member_id: 'mem_wangwu', role: 'reviewer', display_name: '' },
    ],
    deliverables: [
      { path: '交付物/证监会反馈回复_v1.md', it_id: 'it_0001', version: 'v0.1', bytes: 1382,
        updated_at: '2026-12-11T19:41:55+08:00', summary: '新增 §3.2 行业对比表' },
    ],
  },
}

test('访客页数据契约：members[] 3 位与 deliverables[] 1 个都解析得出来（形状漂了就红）', () => {
  const p = asProject(SHARED_HEAD)
  assert.ok(p, 'asProject 要认这个回包形状（project 键 + members 数组）')
  const proj = p as NonNullable<ReturnType<typeof asProject>>
  assert.equal(proj.project_id, 'prj_case1')
  assert.equal(proj.members?.length, 3, '后端给的是 members 数组（不是数字 3）')
  const ds = deliverablesOf(proj)
  assert.ok(ds, 'deliverablesOf 要给出清单（null = 回包没带这一项，页面会写「没有带交付物清单」）')
  assert.equal((ds as unknown[]).length, 1)
})

test('访客页数据契约：成员与交付物真渲染得出来，且不需要任何 Core 上下文', () => {
  const proj = asProject(SHARED_HEAD)!
  let members = ''
  assert.doesNotThrow(() => { members = render(h(MemberChips, { members: proj.members })) })
  const mtext = text(members)
  assert.equal((mtext.match(/成员 /g) ?? []).length, 3, '三位成员各一个 chip（没写显示名时按 id 尾巴显示，不编名字）')
  assert.ok(!mtext.includes('还没有成员'), '不能落到「还没有成员」空态')

  let dl = ''
  assert.doesNotThrow(() => { dl = render(h(SharedDeliverables, { tok: 'tok_case1', list: deliverablesOf(proj), onOpenIt: () => {} })) })
  const dtext = text(dl)
  assert.ok(dtext.includes('交付物/证监会反馈回复_v1.md'), '交付物路径要真渲染出来')
  assert.ok(!dtext.includes('没有带交付物清单') && !dtext.includes('还没有交付物'))
  assert.match(dl, /href="\/v1\/shared\/tok_case1\/f\/[^"]+"/, '下载链接走只读端点，不需要登录态')
})
