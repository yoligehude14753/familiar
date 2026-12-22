// 干什么：统一卡片外壳（docs/design/unified-card-shell.md）的 web 真渲染测试——各类卡都有恒可见的「…」；待批审批卡的菜单没有删除项；
//         卡上没有「不再提醒」按钮（菜单里才有，且只来自 Core 的 menu）；menu.call 白名单拒绝未知方法；旧 Core（没有 menu 字段）回退到现有规则；
//         点菜单项只调 call、不做本地先收起（收起只听 Core 事件）。
// 怎么跑（仓库根）：web/test/run_all.sh cardFrame（macOS 自带 bash 3.2 跑 run_all.sh 要换成 /opt/homebrew/bin/bash）
// 需要：web/node_modules（npm ci，或软链到别的 worktree 的）；不连 Core。
import './focus-stub'
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CoreCtx } from '../src/lib/core'
import { ApprovalFrame, CardShell, PhoneFrame, approvalMenu } from '../src/components/CardShells'
import { PresentationCard } from '../src/components/Cards'
import { PhoneCard } from '../src/components/PhoneCard'
import { ApprovalCard } from '../src/components/ApprovalCard'
import { DiscoveryRow } from '../src/components/DiscoveryWindow'
import { CardFrame, frameEntries } from '../src/components/CardFrame'
import { MenuCard } from '../src/components/MessageActions'
import * as discovery from '../src/lib/discovery'
import { MENU_CALLS, callMenuItem, labelMute, legacyApprovalMenu, legacyItemMenu, mergeMenus, parseMenu, presentationMenu, resolveMenu, type CardMenuItem } from '../src/lib/cardMenu'
import type { Presentation } from '../src/lib/types'

const core = (request: (m: string, p?: any) => Promise<any> = async () => ({})) => ({ request, on: () => () => {}, info: { state: 'connected' } } as any)
const render = (el: any, request?: any) => renderToStaticMarkup(h(CoreCtx.Provider, { value: core(request) }, el))
const dots = (html: string) => (html.match(/class="[^"]*\bcard-dots\b/g) ?? []).length

const DELETE = (call: any): CardMenuItem => ({ id: 'delete', label: '删除', danger: true, confirm: { title: '删除这张卡片？', body: '只从聊天里删掉这张卡。' }, call })
const MUTE: CardMenuItem = { id: 'mute', label: '不再提醒这类', call: { method: 'proactive.mute', params: { message_id: 'm1' } } }
const ctx = { assistant: true, stable: true, messageId: 'm1' }
const acts: any = { role: 'assistant', time: 1, reaction: null, canReact: true, canReply: true, canCopy: false, onReact: () => {}, onReply: () => {}, onCopy: async () => true }
const shell = (p: Presentation, menu: CardMenuItem[], inner?: any) =>
  render(h(CardShell, { p, acts, menu, onQuote: () => {}, rail: true, children: inner ?? h(PresentationCard, { p, busy: false, onOption: async () => {}, onList: async () => {} }) }))

const pcItem = { item_id: 'pci_1', exit: 'one_step', seen: '你在看耳机', did: '帮你比了价', button: { label: '去看看', action: 'confirm' }, dismiss: { label: '不用管' },
  mute: { label: '不再提醒' }, muted: false, status: 'new', created_at: 1,
  card_revision: 1, action_snapshot: { action: 'confirm', instruction: '打开比价结果', button_label: '去看看', seen: '你在看耳机', did: '帮你比了价' } }
const CARDS: Record<string, Presentation> = {
  proactive_card: { presentation_id: 'p_pc', kind: 'proactive_card', data: { items: [pcItem] }, state: {} },
  option: { presentation_id: 'p_opt', kind: 'option', data: { prompt: '要哪种？', options: [{ text: '甲', option_id: 'o1' }, { text: '乙', option_id: 'o2' }] }, state: {} },
  idea: { presentation_id: 'p_idea', kind: 'idea', data: { idea_id: 'idea_1', title: '做个周报', summary: '每周一汇总' }, state: {} },
  generic_list: { presentation_id: 'p_list', kind: 'generic_list', data: { title: '候选', items: [{ title: 'A' }, { title: 'B' }] }, state: {} },
}

const MARK: Record<string, string> = { proactive_card: '去看看', option: '甲', idea: '做个周报', generic_list: 'A' }

test('各类聊天卡（主动卡 / 选项询问卡 / 点子卡 / 清单卡）都套统一外壳：恰好一个恒可见的「…」', () => {
  for (const [kind, p] of Object.entries(CARDS)) {
    const html = shell(p, presentationMenu(p, ctx))
    assert.equal(dots(html), 1, `${kind} 要有且只有一个「…」`)
    assert.ok(html.includes('aria-label="更多选项"'), `${kind} 的「…」有名字`)
    assert.ok(html.includes(MARK[kind]), `${kind} 的内容真的渲染出来了（不是空壳）`)
  }
  // 文件卡自己已有一个「…」（删除项取 Core 的声明），外壳不画第二个
  const file: Presentation = { presentation_id: 'p_f', kind: 'file', data: {}, state: {} }
  assert.equal(dots(shell(file, [DELETE({ method: 'messages.delete', params: { message_id: 'm1', presentation_id: 'p_f' } })], h('span', null, '文件卡'))), 0)
})

test('审批卡（待批 / 已结束）、手机任务卡、发现列表条目也都有「…」', () => {
  const apr = (status: string) => ({ approval_id: 'apr_1', kind: 'payment', status, session_id: 'main', created_at: 1, card: { kind: 'payment', merchant: '外卖', amount_minor: 1650, currency: 'CNY', items: ['桶装水'], fields: [], summary: '付 ¥16.50' } }) as any
  for (const s of ['pending', 'approved']) {
    const a = apr(s)
    const html = render(h(ApprovalFrame, { a, children: h(ApprovalCard, { a, onDecide: async () => {} }) }))
    assert.equal(dots(html), 1, `审批卡 ${s}`)
  }
  const phone = { run_id: 'prun_1', title: '外卖 · 复购', app: '外卖', state: 'working', task_state: 'working', ended: false, elapsed_ms: 5000, shows_screen: false, outcome_kind: null, steps_total: 0, started_ms: Date.now(), steps: [] } as any
  const act = { approvals: [], findCard: () => undefined, onOption: async () => {}, onDecide: async () => {} } as any
  assert.equal(dots(render(h(PhoneFrame, { data: phone, children: h(PhoneCard, { data: phone, act }) }))), 1, '手机任务卡')
  const row = discovery.fromCard({ ...pcItem, menu: [] } as any)!
  assert.equal(dots(render(h(DiscoveryRow, { r: row, onChanged: () => {} }))), 1, '发现列表条目')
  // 列表条目没有菜单项时仍有外壳，「…」里写一句没有可用操作
  assert.equal(frameEntries([], undefined, () => {})[0].label, '这张卡暂时没有可用的操作')
})

test('待批的审批卡：Core 的菜单没有删除项；已结束的才有（只改「…」来源，按钮不动）', () => {
  const pendingCore = { approval_id: 'a', status: 'pending', menu: [] } as any
  assert.deepEqual(approvalMenu(pendingCore), [])
  const decided = { approval_id: 'a', status: 'approved', menu: [DELETE({ method: 'approvals.delete', params: { approval_id: 'a' } })] } as any
  assert.deepEqual(approvalMenu(decided).map((x) => x.id), ['delete'])
  // 菜单真正画出来：待批的菜单里没有任何删除行；已结束的有一个红字「删除」
  const open = (menu: CardMenuItem[]) => render(h(MenuCard, { a: { ...acts, canReact: false, canReply: false, menu }, quick: false, onClose: () => {}, onMore: () => {}, onDelete: () => {} }))
  assert.ok(!/删除/.test(open(approvalMenu(pendingCore))))
  const m = open(approvalMenu(decided))
  assert.ok(/role="menuitem" class="danger"/.test(m) && m.includes('删除'))
  // 就算旧 Core 没给 menu，待批的回退规则也不出删除项
  assert.deepEqual(legacyApprovalMenu({ approval_id: 'a', status: 'pending' }), [])
})

test('卡上没有「不再提醒」按钮：主动卡、发现条目即使 Core 给了 item.mute 也不画；菜单里才有，文字来自 Core', () => {
  const card = shell(CARDS.proactive_card, [MUTE, DELETE({ method: 'messages.delete', params: { message_id: 'm1', presentation_id: 'p_pc' } })])
  assert.ok(card.includes('去看看') && card.includes('不用管'), '模型写的两个按钮还在')
  assert.ok(!card.includes('不再提醒'), '主动卡上不再有「不再提醒」')
  const row = discovery.fromCard({ ...pcItem } as any)! // 旧 Core：只有 item.mute、没有 menu
  const dw = render(h(DiscoveryRow, { r: row, onChanged: () => {} }))
  assert.ok(!dw.includes('不再提醒'), '发现条目上不再有单独的「不再提醒」按钮')
  assert.ok(dw.includes('去看看'))
  // 菜单（右键 / 长按 / 「…」同一份）里有：Core 给什么字就写什么字
  const menu = render(h(MenuCard, { a: { ...acts, canReact: false, canReply: false, menu: [{ ...MUTE, label: 'Don’t remind me again' }] }, quick: false, onClose: () => {}, onMore: () => {}, onDelete: () => {} }))
  assert.ok(menu.includes('role="menuitem"') && menu.includes('Don’t remind me again'))
  assert.ok(frameEntries([MUTE], undefined, () => {}).some((x) => x.label === '不再提醒这类'))
  // 点过的 mute 画成一句说明，不是按钮
  assert.ok(frameEntries([{ ...MUTE, done: true }], undefined, () => {})[0].label.startsWith('好，这类事我以后不管了'))
})

test('白名单：menu.call 只认已有的方法；未知方法 / 未知项 id / 预留项都不画、也调不出去', async () => {
  assert.deepEqual([...MENU_CALLS].sort(), ['approvals.delete', 'messages.delete', 'proactive.card.act', 'proactive.mute'])
  const raw = [
    { id: 'delete', label: '删除', call: { method: 'messages.delete', params: { message_id: 'm1' } } },
    { id: 'delete', label: '坏的', call: { method: 'chat.send', params: { text: 'x' } } }, // 不在白名单
    { id: 'delete', label: '更坏', call: { method: 'sessions.purge', params: {} } },
    { id: 'wipe', label: '清空', call: { method: 'messages.delete', params: {} } }, // 不认识的项 id
    { id: 'copy', label: '复制', call: { method: 'messages.delete', params: {} } }, // 预留词表：认得但不画
    { id: 'details', label: '详情', call: { method: 'messages.delete', params: {} } },
    { id: 'mute', label: '', call: { method: 'proactive.mute', params: {} } }, // 没有字
    { id: 'mute', label: '不再提醒', call: { method: 'proactive.mute' } }, // 没有参数对象
    'junk', null,
  ]
  assert.deepEqual(parseMenu(raw)!.map((x) => x.call.method), ['messages.delete'])
  // 就算有人绕过解析塞了个未知 call，执行处也拒绝，一个请求都不发
  const sent: any[] = []
  const c: any = { request: async (m: string, p: any) => { sent.push([m, p]); return {} } }
  await assert.rejects(callMenuItem(c, { call: { method: 'chat.send', params: { text: 'x' } } }), (e: any) => e.code === 'menu_call_denied')
  await assert.rejects(callMenuItem(c, { call: { method: 'messages.delete', params: {} }, then: [{ method: 'sessions.purge', params: {} }] }), (e: any) => e.code === 'menu_call_denied')
  assert.equal(sent.filter(([m]) => m === 'chat.send' || m === 'sessions.purge').length, 0)
  // 外壳里画出来的行也只有合法的那一个
  assert.deepEqual(frameEntries(parseMenu(raw)!, undefined, () => {}).map((x) => x.label), ['删除'])
})

test('旧 Core（卡上没有 menu 字段）回退到现有规则；有 menu 就完全不看回退', () => {
  const pc = CARDS.proactive_card
  // 旧 Core：主动卡能删（messages.delete + presentation_id）；选项卡不能单删；流式 / 没稳定 id / 没卡 id 的不能
  assert.deepEqual(presentationMenu(pc, ctx).map((x) => [x.id, x.call.method, x.call.params]), [['delete', 'messages.delete', { message_id: 'm1', presentation_id: 'p_pc' }]])
  assert.deepEqual(presentationMenu(CARDS.option, ctx), [])
  assert.deepEqual(presentationMenu(pc, { ...ctx, streaming: true }), [])
  assert.deepEqual(presentationMenu(pc, { ...ctx, stable: false }), [])
  assert.deepEqual(presentationMenu({ kind: 'file' }, ctx), [])
  assert.deepEqual(presentationMenu(pc, { ...ctx, assistant: false }), [])
  // 旧 Core 的发现条目：item.mute.label → 菜单里一项 proactive.card.act(mute)；已处理的条目没有
  assert.deepEqual(legacyItemMenu({ item_id: 'x', status: 'new', mute: { label: '这类事以后不用管' } }).map((x) => [x.label, x.call.method, x.call.params]), [['这类事以后不用管', 'proactive.card.act', { item_id: 'x', action: 'mute' }]])
  assert.deepEqual(legacyItemMenu({ item_id: 'x', status: 'acted', mute: { label: 'x' } }), [])
  assert.deepEqual(legacyItemMenu({ item_id: 'x', mute: null }), [])
  // 有 menu（哪怕是空数组）就只听 Core：回退函数一次都不被调用
  let called = 0
  const spy = () => { called++; return [DELETE({ method: 'messages.delete', params: {} })] }
  assert.deepEqual(resolveMenu([], spy), [])
  assert.equal(called, 0)
  assert.deepEqual(resolveMenu([{ id: 'mute', label: 'm', call: { method: 'proactive.mute', params: { message_id: 'm1' } } }], spy).map((x) => x.id), ['mute'])
  assert.equal(called, 0)
  assert.equal(resolveMenu(undefined, spy).length, 1) // 没有字段才回退
  assert.equal(called, 1)
  assert.deepEqual(presentationMenu({ ...pc, menu: [] }, ctx), [], 'Core 说没有菜单项（比如还在进行）就是没有，不再按旧规则补一个删除')
  // 发现条目：Core 给了 menu（空）时，item.mute 不再变成菜单项
  assert.deepEqual(discovery.fromCard({ ...pcItem, menu: [] } as any)!.menu, [])
  assert.equal(discovery.fromCard({ ...pcItem, menu: [MUTE] } as any)!.menu.length, 1)
})

test('点菜单项只调 call：不做本地先收起（muteNow 已去掉），断线补发一次保留，收起只听 Core 事件', async () => {
  assert.equal('muteNow' in discovery, false, '本地先收起的 muteNow 已删除')
  const sent: any[] = []
  let n = 0
  const flaky: any = { request: async (m: string, p: any) => { sent.push([m, p]); n++; if (n === 1) throw Object.assign(new Error('x'), { code: 'disconnected' }); return { ok: true } } }
  const mute: CardMenuItem = { id: 'mute', label: '不再提醒', call: { method: 'proactive.card.act', params: { item_id: 'pci_1', action: 'mute' } } }
  assert.deepEqual(await callMenuItem(flaky, mute), { ok: true })
  assert.deepEqual(sent, [['proactive.card.act', { item_id: 'pci_1', action: 'mute' }], ['proactive.card.act', { item_id: 'pci_1', action: 'mute' }]], '断线补发一次')
  assert.equal(discovery.__pendingForTest().size, 0, '点之前 / 之后都没有「先收起」的本地集合')
  // 删除不补发（再删只会得到 not_found）；非断线错误不补发
  sent.length = 0; n = 0
  await assert.rejects(callMenuItem(flaky, DELETE({ method: 'messages.delete', params: { message_id: 'm1' } })), (e: any) => e.code === 'disconnected')
  assert.equal(sent.length, 1)
  // 卡的收起只由 Core 事件推：事件到了才变；别的项 / 状态没变的事件不动它
  const items = discovery.cardItems({ items: [pcItem, { ...pcItem, item_id: 'pci_2' }] })
  const after = discovery.applyCardEvent(items, { item_id: 'pci_1', status: 'declined' })
  assert.deepEqual(after.map((x) => x.status), ['declined', 'new'])
  assert.equal(discovery.applyCardEvent(items, { item_id: 'pci_1', status: 'new' }), items)
  const m = discovery.applyCardEvent(items, { item_id: 'pci_1', status: 'declined', muted: true, muted_kind: '打车优惠' }) // muted 来自 Core 事件
  assert.equal(m[0].muted, true); assert.equal(discovery.itemNote(m[0]), '不再提醒「打车优惠」这类了')
  assert.equal(discovery.applyCardEvent(items, { item_id: 'nope', status: 'declined' }), items)
})

test('一组图片合成一个菜单：删除一次连删几张；缺一张的删除项整体不出', () => {
  const del = (pid: string) => [DELETE({ method: 'messages.delete', params: { message_id: 'm1', presentation_id: pid } })]
  const merged = mergeMenus([del('a'), del('b'), del('c')])
  assert.equal(merged.length, 1)
  assert.deepEqual(merged[0].then!.map((c) => c.params.presentation_id), ['b', 'c'])
  assert.deepEqual(mergeMenus([del('a'), []]), [])
  assert.deepEqual(mergeMenus([del('a')])[0].then, undefined)
  // 消息标签上的「不再提醒」（没有卡的 Familiar 自己发起的消息）也是同一种菜单项
  assert.deepEqual(labelMute('m9', { label: '不再提醒', done: false }).map((x) => [x.id, x.call.method]), [['mute', 'proactive.mute']])
  assert.deepEqual(labelMute('m9', null), [])
})

test('CardFrame 里的「…」在英文界面同样可见（i18n 的名字走 t()）', () => {
  const html = render(h(CardFrame, { menu: [], children: h('div', null, 'x') }))
  assert.equal(dots(html), 1)
})
