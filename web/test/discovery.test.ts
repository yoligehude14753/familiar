// 干什么：「主动发现」窗口（lib/discovery.ts）三个来源合成三栏、按钮发给谁、主动卡三行回退拼法；模型页状态提示（lib/modelStatus.ts）只给最要紧的一条、带一步修复。
// 怎么跑（仓库根）：web/test/run_all.sh discovery
// 需要：web/node_modules；不连 Core。
import './focus-stub'
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabelCtx, MsgLabel } from '../src/components/MsgLabel'
import { ProactiveCard } from '../src/components/ProactiveCard'
import { DiscoveryRow } from '../src/components/DiscoveryWindow'
import type { Message, MsgLabel as Label, Presentation } from '../src/lib/types'
import { shownMsg, shownPresentation } from '../src/lib/chatPresentation'
import { actRow, canRetry, cardRow, chatCardCopy, clipTitle, choiceLine, discoveryCopy, discoveryMessage, itemNote, mergeRows, openTarget, rowMeta, sideChat, titleOpenTarget, type ExitItem } from '../src/lib/discovery'
import { modelStatus, type StatusSource } from '../src/lib/modelStatus'
import { HISTORIC_PREFIXES } from '../src/lib/codes.generated'

const OLD = HISTORIC_PREFIXES[0][0] + HISTORIC_PREFIXES[0].slice(1).toLowerCase()
const NOW = 1_800_000_000_000
const card = (id: string, exit: ExitItem['exit'], over: Partial<ExitItem> = {}): ExitItem =>
  ({ item_id: id, exit, seen: '看到 ' + id, did: '做了 ' + id, button: { label: '打开', action: 'open' }, dismiss: { label: '不要' }, status: 'new', created_at: NOW - 1000, ...over })

const presentation = (...items: unknown[]) => ({ kind: 'proactive_card', data: { items } })
const task = card('p', 'one_step', { topic: '核对账单', button: { label: '核对', action: 'confirm' },
  status: 'acted', progress: { state: 'running', label: '在做' }, why: '来自：微信' })
const label: Label = { kind: 'proactive', cat: '主动发现', title: task.topic, status: '已处理', from: '微信', open: { type: 'discovery' }, text: '' }
function renderCard(it: ExitItem, original = label) {
  const p = presentation(it)
  const parts = discoveryMessage([p], original, false)
  return renderToStaticMarkup(h(LabelCtx.Provider, { value: parts.cardLabel }, h(MsgLabel, { label: parts.label! }), h(ProactiveCard, { p })))
}

test('单项卡只显示一个标题，以执行进度为准，保留导航和去重后的来源', () => {
  const html = renderCard(task)
  assert.equal(html.match(/核对账单/g)?.length, 1)
  assert.equal(html.match(/在做/g)?.length, 1)
  assert.doesNotMatch(html, /已处理|msg-label-from|msg-label-status/)
  assert.match(html, /aria-label="主动发现，打开"/)
  assert.deepEqual(chatCardCopy(cardRow(task), label).sources, ['来自：微信'])
  assert.deepEqual(chatCardCopy(cardRow(task), { ...label, from: '来自：核对账单' }).sources, ['来自：微信'])
  assert.deepEqual(chatCardCopy(cardRow(task), { ...label, from: '来自：邮件' }).sources, ['来自：微信', '来自：邮件'])
})

test('合并卡按执行进度和待确认项计数，通知、失败、拒绝和仅点击过的事项不算完成', () => {
  const heading = (...items: ExitItem[]) => renderToStaticMarkup(h(ProactiveCard, { p: presentation(...items) }))
    .match(/class="grow pc-title">([^<]+)/)?.[1]
  const waiting = card('a', 'one_step', { button: { label: '提交', action: 'confirm' } })
  const go = card('b', 'suggest', { button: { label: '去办', action: 'go' } })
  const ready = card('c', 'done')
  assert.equal(heading(waiting, go), '待确认 · 2 条')
  assert.equal(heading(waiting, task, ready), '共 3 条 · 待确认 1')
  assert.equal(heading(ready, { ...task, progress: { state: 'done', label: '办成了' } }), '已完成 · 2 条')
  for (const item of [task, { ...task, progress: null }, { ...waiting, status: 'declined' },
    { ...task, progress: { state: 'failed' as const, label: '没办成' } }, card('n', 'notice')]) {
    assert.equal(heading(item, ready), '主动发现 · 2 条')
  }
})

test('接手通知不重复中英文固定说明，保留项目、来源、操作和后续交出的最后一步', () => {
  const zh = '发现了，闲着时在我自己的工作区接着做，做到只差最后一步交给你'
  const en = "Found it; I'll continue in my own workspace when idle and stop one step short of done"
  const notices = Array.from({ length: 10 }, (_, i) => card(String(i), 'notice', {
    kind: 'handoff_goal', topic: '核对账单 ' + i, seen: '你在 Cursor 里做到一半的「核对账单 ' + i + '」',
    did: i % 2 ? en : zh, why: '来自：Cursor', button: { label: '撤销', action: 'undo' },
  }))
  const html = renderToStaticMarkup(h(ProactiveCard, { p: presentation(...notices) }))
  assert.match(html, /主动发现 · 10 条/)
  assert.doesNotMatch(html, /今天替你办了|闲着时在我自己的工作区|in my own workspace when idle/)
  assert.equal(html.match(/>撤销<\/button>/g)?.length, 10)
  const first = notices[0]
  assert.deepEqual(chatCardCopy(cardRow(first), null), { title: first.topic, body: '', sources: ['来自：Cursor'] })
  assert.equal(html.match(/核对账单 \d/g)?.length, 10)
  assert.doesNotMatch(html, /里做到一半的/)
  assert.equal(first.seen, '你在 Cursor 里做到一半的「核对账单 0」')
  assert.equal(first.did, zh)
  const did = '做到只差最后一步了，等你定：发给财务'
  assert.deepEqual(discoveryCopy(cardRow({ ...first, did })), { title: first.topic, body: did, source: '来自：Cursor' })
})

test('历史接手卡从中英文依据还原完整标题，保留下一步，不用无关的引文补标题', () => {
  for (const [cut, tail] of [['SHA256SUMS 校', '验'], ['launchd 真实 Cor', 'e 任务'], ['状态机与 Kill/', 'Restart']]) {
    const topic = '核'.repeat(40 - cut.length) + cut
    const title = topic + tail
    const did = '等你确认后再发送'
    for (const seen of ['你在 DSH 里做到一半的「' + title + '」', '“' + title + '”, left half done in DSH']) {
      const it = card('old', 'notice', { topic, seen, did, kind: 'handoff_goal', why: '来自：DSH' })
      assert.deepEqual(chatCardCopy(cardRow(it), null), { title, body: did, sources: ['来自：DSH'] })
      const html = renderCard(it)
      assert.equal(html.split(title).length, 2)
      assert.doesNotMatch(html, /做到一半|left half done/)
      assert.deepEqual(discoveryCopy({ ...it, topic: '核…', why: '来自：DSH' }), { title, body: did, source: '来自：DSH' })
    }
  }
  const topic = '核'.repeat(37) + 'Cor'
  const seen = '你在 DSH 里做到一半的「另一个项目」'
  assert.deepEqual(discoveryCopy({ topic, seen, did: '', why: '' }), { title: '核'.repeat(37) + '…', body: seen, source: '' })
  for (const old of [OLD + '核'.repeat(33) + 'Cor', '核'.repeat(39) + ' ']) {
    const full = old + 'e 任务'
    assert.deepEqual(discoveryCopy({ topic: old, seen: '你在 DSH 里做到一半的「' + full + '」', did: '', why: '来自：DSH' }),
      { title: full.replace(OLD, 'Familiar'), body: '', source: '来自：DSH' })
  }
})

test('历史聊天卡从不足 40 字的前缀还原年度对照包原题，只显示一次', () => {
  const topic = 'Familiar 0.6.4 年度对照包 annual-pack-064：查清'
  const title = topic + " run_annual.py 执行失败：KeyError: 'build' 与退出"
  const seen = '你在 DSH 里做到一半的「' + title + '」'
  const did = '做到只差最后一步了，等你定：在确认卡上点「允许在 Mac 上跑」'
  const it = card('annual', 'notice', { topic, seen, did, kind: 'handoff_goal', why: '来自：DSH' })
  assert.deepEqual(chatCardCopy(cardRow(it), null), { title, body: did, sources: ['来自：DSH'] })
  const html = renderCard(it)
  assert.equal(html.split(topic).length, 2)
  assert.doesNotMatch(html, /里做到一半的/)
  assert.ok(html.includes(did))
})

test('发现窗口去掉同一任务的最后一步复述和开场白，保留实际改动与来源', () => {
  const title = '修复 DSH 安装器中 Git Bash 检测路径的缺陷'
  const seen = '从 Cursor 里发现的「修复 DSH 安装器中 Git Bash 检测路径的缺陷」做到只差最后一步'
  const detail = 'Windows 装 DeepSeek Harness 的脚本查不到 Git Bash —— 我在我自己的副本里改完了：现在它会去 PATH、注册表、常见的 Git 安装目录…'
  const did = '你在 Cursor 里做到一半的那件事 —— ' + detail
  const why = '来自：跟上你在做的事 · Cursor · 11-20 12:19'
  const row = cardRow(card('git', 'one_step', { topic: title, seen, did, why, kind: 'last_step' }))
  assert.deepEqual(discoveryCopy(row), { title, body: detail, source: why })
  const html = renderToStaticMarkup(h(DiscoveryRow, { r: row, onChanged() {} }))
  assert.equal(html.split(title).length, 2)
  assert.doesNotMatch(html, /里发现的|做到一半的那件事/)
  assert.ok(html.includes('Windows 装 DeepSeek Harness'))
  assert.equal(discoveryCopy({ ...row, topic: '更新安装器' }).body, seen + '\n' + did)
  assert.equal(discoveryCopy({ ...row, did: did.replace('Cursor', 'DSH') }).body, did.replace('Cursor', 'DSH'))
  assert.equal(discoveryCopy({ ...row, did: '你在 Cursor 里做到一半的那件事' }).body, '')
})

test('主动发现的来源单列，去掉复述标题的开头，保留结论、跟进和不同标题', () => {
  const title = '太原回北京火车班次'
  const seen = '回程机票：12-06 周日 太原 → 北京'
  const detail = '傍晚有三趟高铁；跟上了「余票」'
  for (const quoted of ['「' + title + '」', '『' + title + '』']) {
    const row = cardRow(card('train', 'done', { topic: title, seen, did: quoted + '：我查了' + title + '：' + detail }))
    assert.deepEqual(discoveryCopy(row), { title, quote: seen, body: detail, source: '' })
    assert.deepEqual(discoveryCopy({ ...row, did: '我查了' + quoted + '：' + detail }), { title, quote: seen, body: detail, source: '' })
    const html = renderToStaticMarkup(h(DiscoveryRow, { r: row, onChanged() {} }))
    assert.equal(html.split(title).length, 2)
    assert.match(html, /dw-meta">来源：回程机票.*<\/p><p class="dw-did">傍晚有三趟高铁；跟上了「余票」/)
    assert.equal(discoveryCopy({ ...row, did: quoted + '：我查了' + title }).body, '')
    assert.equal(discoveryCopy({ ...row, topic: '另一条线路' }).body, seen + '\n' + row.did)
  }
  const oldBrand = HISTORIC_PREFIXES[0][0] + HISTORIC_PREFIXES[0].slice(1).toLowerCase()
  const row = cardRow(card('net', 'done', { topic: `${oldBrand}接入`, seen: `${oldBrand}设备接入`, did: `「${oldBrand}接入」：已检查`, why: `来自：${oldBrand}` }))
  assert.deepEqual(discoveryCopy(row), { title: 'Familiar接入', quote: 'Familiar设备接入', body: '已检查', source: '来自：Familiar' })
  assert.equal(row.topic, `${oldBrand}接入`)
})

test('目标最后一步保留目标链和独立目标名，标题相同时类别仍能打开目标', () => {
  const goal: Label = { ...label, kind: 'goal', cat: '目标', chain: [{ name: '出差', node_id: 'n' }], open: { type: 'goal', id: 'g' } }
  const last = { ...task, kind: 'last_step' }
  const html = renderCard(last, goal)
  assert.match(html, /aria-label="目标，打开"/)
  assert.match(html, /aria-label="出差，打开"/)
  assert.equal(html.match(/核对账单/g)?.length, 1)
  assert.match(renderCard(last, { ...goal, title: '报销' }), /msg-label-title">报销/)
  assert.equal(discoveryMessage([presentation(task)], goal, false).label, goal)
})

test('未处理和失败重试仍显示完整操作内容，旧标签不抢占失败提示', () => {
  const did = '保留全部内容'.repeat(24)
  const pending = { ...task, did, status: 'new', progress: null, card_revision: 1,
    action_snapshot: { action: 'confirm', instruction: did, button_label: '核对', seen: task.seen, did } }
  const fresh = renderCard(pending, { ...label, status: '等你定' })
  assert.ok(fresh.includes(did))
  assert.match(fresh, /等你定/)
  assert.match(fresh, /不要/)
  const failed = renderCard({ ...pending, status: 'acted', active_attempt_id: 'a', progress: { state: 'failed', label: '没办成' } })
  assert.match(failed, /role="alert">没办成/)
  assert.match(failed, />核对<\/button>/)
  assert.doesNotMatch(failed, /已处理|不要/)
})

test('关闭模块、缺少有效内容、多项或多张主动卡保留原标签', () => {
  const one = presentation(task)
  assert.equal(discoveryMessage([one], label, true).label, label)
  for (const cards of [[], [presentation()], [presentation({ item_id: 'bad' })], [one, one], [presentation(task, task)]]) {
    const parts = discoveryMessage(cards, label, false)
    assert.equal(parts.label, label)
    assert.equal(parts.cardLabel, null)
  }
  assert.equal(discoveryMessage([presentation()], label, false).hasCard, false)
})

test('单项主动卡混有空卡时仍只用卡内的标题和进度，关闭模块保留原标签和正文隐藏规则', () => {
  const cards = [presentation(), presentation(task), presentation({ item_id: 'bad' })]
  const parts = discoveryMessage(cards, label, false)
  assert.equal(parts.cardLabel, label)
  assert.equal(parts.label?.title, undefined)
  assert.equal(parts.label?.status, undefined)
  assert.deepEqual(discoveryMessage(cards, label, true), { hasCard: true, label, cardLabel: null })
})

test('空卡及嵌入手机任务的选项不参与消息分组，正文、自由输入和独立选项仍可见', () => {
  const phone = new Map([['run', 'tool']])
  const option = (data: object) => ({ kind: 'option', data })
  const message = (presentations: Presentation[], text = '[[widget:wgt_1]]'): Message =>
    ({ role: 'assistant', message_id: 'm', created_at: NOW, text, presentations })
  const empty = [presentation(), presentation({ item_id: 'bad' }), option({ options: [null, ' ', { text: '' }] }),
    option({ options: ['交给我'], phone: { run_id: 'run' } }), { kind: 'generic_list', data: { title: ' ', items: [] } }]
  assert.equal(shownMsg(message(empty), phone), false)
  assert.equal(shownMsg(message(empty, '正文'), phone), true)
  assert.equal(shownMsg({ ...message(empty), streaming: true }, phone), true)
  assert.equal(shownMsg({ ...message(empty), status: 'failed' }, phone), true)
  for (const p of [presentation(task), option({ free_input: true }), option({ options: ['继续'] }),
    option({ options: ['交给我'], phone: { run_id: 'other' } }), { kind: 'file', data: { artifact_id: 'a' } },
    { kind: 'generic_list', data: { title: '今天要做的事', items: [] } }, { kind: 'generic_list', data: { items: [{ text: '一条' }] } }]) {
    const m = message([empty[0], p, ...empty.slice(1)])
    assert.equal(shownMsg(m, phone), true)
    assert.deepEqual(m.presentations.filter(x => shownPresentation(x, phone)), [p])
  }
})

test('三栏：主动条目 + 点子并进建议；通知和处理过的不列', () => {
  const d = mergeRows(
    [card('c1', 'done'), card('c2', 'one_step', { button: { label: '下', action: 'confirm' } }), card('c3', 'suggest', { button: { label: '就这么办', action: 'go' } }),
      card('n1', 'notice'), card('c4', 'done', { status: 'acted' })],
    [{ idea_id: 'i1', title: '排一份半马计划', summary: '你这周三次搜了配速', labels: { source: 'chat' } }, { idea_id: 'i2', title: '做完的', build_status: 'complete' },
      { idea_id: 'i3', title: '在做的', build_status: 'in_progress' }],
    new Set())!
  assert.deepEqual(d.done.map((r) => r.key), ['card:c1'])
  assert.deepEqual(d.one_step.map((r) => [r.key, r.button.label]), [['card:c2', '下']])
  assert.deepEqual(d.suggest.map((r) => r.key), ['card:c3', 'idea:i1', 'idea:i3'])
  const i = d.suggest[1]
  assert.equal(i.seen, '你这周三次搜了配速'); assert.equal(i.did, '排一份半马计划'); assert.equal(i.why, '来自：聊天'); assert.equal(i.button.action, 'go')
  assert.equal(d.suggest[2].button.action, 'view')
  // 点子没有模型写的按钮字：端上不编字（按钮不显示），动作还在
  assert.equal(i.button.label, ''); assert.equal(i.dismiss, ''); assert.equal(d.suggest[2].button.label, '')
})

test('三栏：撤销期内藏起来的不显示；全空整组不出现', () => {
  assert.equal(mergeRows([card('c1', 'done')], [], new Set(['card:c1'])), null)
  assert.equal(mergeRows(null, null, new Set()), null)
})

test('按钮发给各自的接口：主动条目 proactive.card.act（不要 = no）、点子 ideas.execute / feedback', async () => {
  const sent: [string, any][] = []
  const c = { request: async (m: string, p?: any) => { sent.push([m, p]); return m === 'ideas.execute' ? { session_id: 's1' } : {} } }
  await actRow(c, { from: 'card', id: 'c2', button: { label: '下', action: 'confirm' }, claim: { card_revision: 1 } }, false)
  await actRow(c, { from: 'card', id: 'c3', button: { label: '打开', action: 'open' } }, true)
  assert.deepEqual(await actRow(c, { from: 'idea', id: 'i1', button: { label: '就这么办', action: 'go' } }, true), { session_id: 's1' })
  await actRow(c, { from: 'idea', id: 'i1', button: { label: '就这么办', action: 'go' } }, false)
  assert.deepEqual(sent, [
    ['proactive.card.act', { item_id: 'c2', action: 'no' }], ['proactive.card.act', { item_id: 'c3', action: 'open' }],
    ['ideas.execute', { idea_id: 'i1' }], ['ideas.feedback', { idea_id: 'i1', kind: 'dismiss' }]])
})

test('执行按钮只发版本化认领：回执丢失复用请求号，明确失败后的重试引用上次尝试，没有可执行版本就不发', async () => {
  const sent: Record<string, any>[] = []
  const c = { request: async (_: string, p: Record<string, any>) => {
    sent.push(p)
    if (sent.length === 1) throw Error('timeout')
    return { accepted: true }
  } }
  const snapshot = { action: 'go', instruction: '去办', button_label: '去办', seen: '看到 c2', did: '做了 c2' }
  const it = card('c2', 'suggest', { card_revision: 1, action_snapshot: snapshot, button: { label: '去办', action: 'go' } })
  const row = mergeRows([it], [], new Set())!.suggest[0]
  assert.equal(row.review, false)
  await assert.rejects(actRow(c, row, true), /timeout/)
  await actRow(c, cardRow(it), true)
  assert.match(sent[0].request_id, /^[a-f0-9]{32}$/)
  assert.deepEqual(sent[0], { item_id: 'c2', action: 'go', card_revision: 1, request_id: sent[0].request_id })
  assert.deepEqual(sent[1], sent[0])

  const failed = { ...it, status: 'acted', progress: { state: 'failed' as const, label: '没办成' } }
  await actRow(c, cardRow({ ...failed, active_attempt_id: 'attempt-1' }), true)
  assert.equal(sent[2].retry_of, 'attempt-1')
  assert.notEqual(sent[2].request_id, sent[0].request_id)
  assert.equal(canRetry(failed), false) // 没有可引用的失败尝试：不给重试
  await assert.rejects(actRow(c, cardRow(failed), true), (e: any) => e.code === 'needs_review')
  assert.equal(sent.length, 3)
  await actRow(c, row, false)
  assert.deepEqual(sent[3], { item_id: 'c2', action: 'no' })
})

test('历史卡（版本 0、没有快照）：标成先查看，确认不发任何请求', async () => {
  const sent: any[] = []
  const c = { request: async (m: string, p?: any) => { sent.push([m, p]); return {} } }
  const old = card('c9', 'one_step', { card_revision: 0, button: { label: '下', action: 'confirm' } })
  const row = cardRow(old)
  assert.equal(row.review, true) && assert.equal(row.claim, undefined)
  await assert.rejects(actRow(c, row, true), (e: any) => e.code === 'needs_review')
  assert.deepEqual(sent, [])
  await actRow(c, row, false) // 非执行动作照旧
  assert.deepEqual(sent, [['proactive.card.act', { item_id: 'c9', action: 'no' }]])
})

test('次要行：来源 · 目标', () => {
  assert.equal(rowMeta({ why: '来自：聊天', goal_title: '减脂' }), '来自：聊天 · 目标：减脂')
  assert.equal(rowMeta({ why: '' }), '')
  assert.equal(rowMeta({ why: '来自：目标「减脂」', goal_title: '减脂' }), '来自：目标「减脂」')
})

const s = (id: string, over: Partial<StatusSource> = {}): StatusSource =>
  ({ id, kind: 'user', enabled: true, in_use: false, cooling: false, ...over })
const nm = (x: StatusSource) => x.id

test('模型状态：一切正常不出声', () => {
  assert.equal(modelStatus([s('a', { in_use: true }), s('b')], nm), null)
})

test('模型状态：没有能用的来源 → 去添加', () => {
  const r = modelStatus([s('a', { enabled: false })], nm)
  assert.equal(r?.tone, 'bad')
  assert.equal(r?.fix?.to, 'new')
})

test('模型状态：新用户只有一个没有 provider 的平台组 → 不当成能用，给「添加模型来源」', () => {
  const r = modelStatus([s('platform', { kind: 'platform', providers: [] })], nm)
  assert.equal(r?.tone, 'bad'); assert.equal(r?.fix?.to, 'new')
  assert.equal(modelStatus([s('platform', { kind: 'platform', providers: ['x'], reachable: false })], nm)?.tone, 'bad')
  assert.equal(modelStatus([s('platform', { kind: 'platform', providers: ['x'], reachable: true, in_use: true })], nm), null)
  // 平台组空着、后面有自己的来源：不报，也不把平台组当「最前面用不了」
  assert.equal(modelStatus([s('platform', { kind: 'platform', providers: [] }), s('a', { in_use: true })], nm), null)
})

test('模型状态：key / 口令读不出 → 进那个来源重填', () => {
  assert.deepEqual(modelStatus([s('a', { unreadable: true, in_use: true })], nm)?.fix, { label: '去重新填', to: 'a' })
  assert.deepEqual(modelStatus([s('sh', { kind: 'share', unreadable: true }), s('b', { in_use: true })], nm)?.fix, { label: '去输入口令', to: 'sh' })
})

test('模型状态：最前的来源用不了、正在用后面的 → 说清原因和修法', () => {
  const r = modelStatus([s('a', { cooling: true }), s('b', { in_use: true })], nm)
  assert.equal(r?.text, '「a」暂时用不了，正在用「b」。')
  assert.deepEqual(r?.fix, { label: '重新测试', to: 'a' })
  const q = modelStatus([s('sh', { kind: 'share', state: 'daily_limit' }), s('b', { in_use: true })], nm, () => '今天额度用完')
  assert.equal(q?.text, '「sh」暂时用不了（今天额度用完），正在用「b」。')
  assert.deepEqual(q?.fix, { label: '看看额度', to: 'sh' })
  assert.equal(modelStatus([s('p', { kind: 'platform', cooling: true }), s('b', { in_use: true })], nm)?.fix, undefined)
})

test('模型状态：全部连不上', () => {
  assert.equal(modelStatus([s('a', { cooling: true }), s('b', { state: 'auth' })], nm)?.text, '所有模型来源都暂时连不上，mili 回不了话。')
})

test('确认过的卡收成一行：写这件事做到哪了；没办成的还能再点', () => {
  const ok = card('p1', 'one_step', { status: 'acted', button: { label: '好', action: 'confirm' }, progress: { state: 'running', label: '在做' } })
  assert.equal(itemNote(ok), '在做'); assert.equal(canRetry(ok), false)
  const bad = { ...ok, card_revision: 1, active_attempt_id: 'att-1', action_snapshot: { action: 'confirm', instruction: '好', button_label: '好', seen: '', did: '' },
    progress: { state: 'failed' as const, note: '你没批准', label: '没办成：你没批准' } }
  assert.equal(itemNote(bad), '没办成：你没批准'); assert.equal(canRetry(bad), true)
  assert.equal(canRetry({ ...bad, active_attempt_id: null }), false) // 重试必须引用失败的那次尝试
  assert.equal(canRetry({ ...bad, button: { label: '打开', action: 'open' } }), false)
  assert.equal(itemNote(card('p2', 'done', { status: 'expired' })), '已过期')  // 没有进度的照旧按状态
})

test('在旁聊里办的卡：收成一行写在做 / 已经办好了，能跳到那条旁聊', () => {
  const side = card('p3', 'one_step', { status: 'acted', side_session_id: 'ses_side', progress: { state: 'running', note: '在旁聊里办', label: '在做：在旁聊里办' } })
  assert.equal(itemNote(side), '在做：在旁聊里办'); assert.equal(sideChat(side), 'ses_side')
  assert.equal(sideChat({ ...side, progress: { state: 'closed', label: '已经办好了' } }), 'ses_side')
  assert.equal(sideChat({ ...side, status: 'new' }), null)  // 放回没处理的（旁聊归档了）不给跳
  assert.equal(sideChat(card('p4', 'one_step', { status: 'acted' })), null)
})

test('聊天与发现共用标题和正文，来源不重复，保留最后一步的完整执行内容', () => {
  const copy = (it: ExitItem) => discoveryCopy(cardRow(it))
  assert.deepEqual(copy(card('a', 'done', { topic: '季度表初稿', seen: '你说周五交', did: '填好了前三项', why: '来自：聊天' })),
    { title: '季度表初稿', body: '你说周五交\n填好了前三项', source: '来自：聊天' })
  assert.deepEqual(copy(card('b', 'one_step', { topic: '催单', seen: '', did: '给客服的催单消息' })), { title: '催单', body: '给客服的催单消息', source: '' })
  assert.deepEqual(copy(card('c', 'done', { topic: '', seen: '成都出差', did: '酒店对比', why: '来自：成都出差' })), { title: '成都出差', body: '酒店对比', source: '' })
  const ls = card('d', 'one_step', { kind: 'last_step', topic: '补导出', seen: '从 Claude Code 里发现的「补导出」停在最后一步', did: '做了什么：加好了\n最后一步是什么：合进去' })
  assert.deepEqual(copy(ls), { title: '补导出', body: `${ls.seen}\n${ls.did}`, source: '' })
  assert.deepEqual(mergeRows([ls], [], new Set())!.one_step.map((row) => row.key), ['card:d'])
  assert.equal(mergeRows([ls, card('e', 'one_step')], [], new Set())!.one_step.length, 2)
})

test('提议卡不显示内部编号和重复确认说明，保留时间和真实约束', () => {
  const proposal = card('a', 'one_step', { kind: 'staged_effect', topic: 'staged sip_1d3ac883de8d', seen: '改定时任务「（这个任务）」',
    did: '什么时候：每 168 小时\n为什么先问：这一轮没有你的话作依据，先不建：提一个放在这儿，你点了我才做', why: '你点了我才做；先不给也行' })
  const row = cardRow(proposal)
  assert.deepEqual(discoveryCopy(row), { title: '改定时任务', body: '每 168 小时', source: '' })
  const old = { ...proposal, button: { label: '按这个建', action: 'confirm' as const }, dismiss: { label: '先不建' } }
  const shown = cardRow(old)
  assert.equal(shown.button.label, '确认修改')
  assert.equal(shown.dismiss, '暂不')
  assert.equal(old.button.label, '按这个建')
  assert.equal(cardRow({ ...old, status: 'acted' }).button.label, '按这个建')
  assert.equal(cardRow({ ...old, seen: '创建定时任务' }).button.label, '按这个建')
  assert.equal(row.did, proposal.did)
  assert.equal(discoveryCopy({ ...row, did: '为什么先问：将替换现有提醒' }).body, '将替换现有提醒')
  assert.equal(discoveryCopy({ ...row, kind: 'goal_loop_proposal', topic: 'loop glp_1d3ac883de8d', did: '目标：追踪订单' }).title, '持续推进')
})

test('处理过的项点开：补一句当时点了哪个 / 回了什么；没定过的不补', () => {
  assert.equal(choiceLine(card('a', 'one_step', { status: 'acted', button: { label: '好，帮我下单', action: 'confirm' } })), '你点了「好，帮我下单」')
  assert.equal(choiceLine(card('b', 'one_step', { status: 'declined' })), '你点了「不要」')
  assert.equal(choiceLine(card('c', 'one_step', { status: 'declined', dismiss: null })), '') // 没有次要按钮的卡不编「你点了不要」
  assert.equal(choiceLine(card('d', 'one_step', { status: 'acted', said: ' 下吧 ' })), '你回了：下吧')
  assert.equal(choiceLine(card('e', 'done', { status: 'undone', button: { label: '撤销', action: 'undo' } })), '你点了「撤销」')
  assert.equal(choiceLine(card('f', 'one_step', { status: 'expired', said: '已办成' })), '')
  assert.equal(choiceLine(card('g', 'one_step')), '')
  // 新了解到的你（notice）：主按钮是肯定项「知道了」，「不对」在次要位置；点了哪个都照实写
  const learned = { exit: 'notice' as const, button: { label: '知道了', action: 'ack' as const }, dismiss: { label: '不对' } }
  assert.equal(choiceLine(card('n1', 'done', { ...learned, status: 'acted' })), '你点了「知道了」')
  assert.equal(choiceLine(card('n2', 'done', { ...learned, status: 'declined' })), '你点了「不对」')
  // 这类事以后不用管：点过且还生效的写这个选项；在设置里恢复了（muted=false）就只是当时点了不要
  const mute = { label: '这类事以后不用管' }
  assert.equal(choiceLine(card('h', 'one_step', { status: 'declined', mute, muted: true })), '你点了「这类事以后不用管」')
  assert.equal(itemNote(card('h', 'one_step', { status: 'declined', mute, muted: true })), '不再提醒这类了')
  assert.equal(itemNote(card('h2', 'one_step', { status: 'declined', muted: true, muted_kind: '打车优惠' })), '不再提醒「打车优惠」这类了') // 事件带的，没有 item.mute 也写得出
  assert.equal(itemNote(card('h3', 'one_step', { status: 'declined', muted: false })), '你说了不要')
  assert.equal(choiceLine(card('i', 'one_step', { status: 'declined', mute, muted: false })), '你点了「不要」')
  assert.equal(itemNote(card('i', 'one_step', { status: 'declined', mute, muted: false })), '你说了不要')
  // 「主动发现」里的那一行也带这个选项；Core 没给（目标进展这类通知、旧 Core）就没有
  // 旧 Core（没有 menu 字段）：item.mute 只变成「…」菜单里的一项（不再是卡上的按钮）；mute 为空就没有这一项
  assert.deepEqual(mergeRows([card('j', 'one_step', { mute })], [], new Set())!.one_step[0].menu.map((x) => [x.id, x.label, x.call.method]), [['mute', '这类事以后不用管', 'proactive.card.act']])
  assert.deepEqual(mergeRows([card('k', 'one_step', { mute: null })], [], new Set())!.one_step[0].menu, [])
})

test('「我收起来了」提示里的标题：短的原样，长的截断加省略号，不把词截在半截还不说', () => {
  assert.equal(clipTitle('订酒店'), '订酒店')
  assert.equal(clipTitle('比了春熙路附近 3 家 4 星酒店的价格'), '比了春熙路附近 3 家 4 星…')
  assert.equal(Array.from(clipTitle('比了春熙路附近 3 家 4 星酒店的价格')).length, 16)
  assert.equal(clipTitle('😀'.repeat(20)), '😀'.repeat(15) + '…')
})

test('〔打开〕先开：卡上带着产物（文档 / 视频）就不等 Core 回话；主按钮不是打开、卡上没有产物时才等', () => {
  const row = (over: Partial<ExitItem>) => mergeRows([card('c1', 'done', over)], [], new Set())!.done[0]
  assert.deepEqual(openTarget(row({ artifact_id: 'art_doc', file: { artifact_id: 'art_doc', title: '景田桶装水下单候选', ext: 'docx' } })), { id: 'art_doc', title: '景田桶装水下单候选', ext: 'docx' })
  assert.deepEqual(openTarget(row({ artifact_id: 'art_vid', file: { artifact_id: 'art_vid', title: '卡点成片', ext: 'mp4' } })), { id: 'art_vid', title: '卡点成片', ext: 'mp4' })
  assert.equal(openTarget(row({ artifact_id: 'art_x' }))?.id, 'art_x') // 只有 artifact_id 也行
  assert.equal(openTarget(row({})), null) // 卡上没有产物：等 Core 回的 file
  assert.equal(openTarget(row({ artifact_id: 'art_x', button: { label: '下', action: 'confirm' } })), null)
})

test('做完的卡带着产物：标题点了打开它，按钮字没写也有入口；不是做完的、没有产物不给', () => {
  const noLabel = { label: '', action: 'open' as const }
  assert.deepEqual(titleOpenTarget(card('c1', 'done', { button: noLabel, artifact_id: 'art_doc', file: { artifact_id: 'art_doc', title: '对比表', ext: 'xlsx' } })),
    { id: 'art_doc', title: '对比表', ext: 'xlsx' })
  assert.equal(titleOpenTarget(card('c2', 'done', { button: noLabel, file: { artifact_id: 'art_f' } }))?.id, 'art_f') // 只有 file 也行
  assert.equal(titleOpenTarget(card('c3', 'done', { button: noLabel })), null)
  assert.equal(titleOpenTarget(card('c4', 'one_step', { artifact_id: 'art_x' })), null)
})
