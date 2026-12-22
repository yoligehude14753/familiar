// 干什么：带「撤销」的提示条（lib/toastClock + components/ui toast）：悬停 / 焦点 / 窗口不在前台时暂停，回来接着走剩下的时间；
//         到点、被挤掉都回 onClose(false)，只关一次；点子忽略在提示条关掉时才提交，撤销了就不提交（0.3.9.1 Mac 冒烟 M11）。
// 怎么跑（web/ 下）：npx rolldown test/toastClock.test.ts --file /tmp/toastClock.test.mjs --platform node && node --test /tmp/toastClock.test.mjs
// 需要：web/node_modules；不连 Core，假时钟 + 假 client。
import { setFocused } from './focus-stub'
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createToastClock } from '../src/lib/toastClock'
import { toast, dismissToast, runToastAction, currentToasts } from '../src/components/ui'
import { dismissIdea } from '../src/lib/ideaDismiss'

function fakeClock() {
  let now = 0, next = 1
  const due = new Map<number, { at: number; f: () => void }>()
  return {
    tm: { set: (f: () => void, ms: number) => { const h = next++; due.set(h, { at: now + ms, f }); return h }, clear: (h: number) => { due.delete(h) }, now: () => now },
    advance(ms: number) {
      now += ms
      for (const [h, d] of [...due]) if (d.at <= now) { due.delete(h); d.f() }
    },
  }
}

test('悬停时暂停，移开后接着走剩下的时间', () => {
  const fc = fakeClock(), gone: number[] = []
  const c = createToastClock((id) => gone.push(id), () => {}, fc.tm)
  c.add(1, 5000)
  fc.advance(3000)
  c.hold(1, 'hover', true)
  assert.equal(c.paused(1), true)
  fc.advance(60_000)
  assert.deepEqual(gone, [], '停在上面一直不消失')
  c.hold(1, 'hover', false)
  fc.advance(1999)
  assert.deepEqual(gone, [])
  fc.advance(1)
  assert.deepEqual(gone, [1], '只剩 2 s')
})

test('窗口不在前台：所有带操作的提示条都暂停，回来各走各的剩余时间', () => {
  const fc = fakeClock(), gone: number[] = []
  const c = createToastClock((id) => gone.push(id), () => {}, fc.tm)
  c.add(1, 5000); fc.advance(1000); c.add(2, 5000)
  c.setAway(true)
  fc.advance(30_000)
  assert.deepEqual(gone, [])
  c.setAway(false)
  fc.advance(4000)
  assert.deepEqual(gone, [1])
  fc.advance(1000)
  assert.deepEqual(gone, [1, 2])
})

test('窗口不在前台时弹出的提示条不开始计时', () => {
  const fc = fakeClock(), gone: number[] = []
  const c = createToastClock((id) => gone.push(id), () => {}, fc.tm)
  c.setAway(true)
  c.add(1, 5000)
  fc.advance(10_000)
  assert.deepEqual(gone, [])
  assert.equal(c.left(1), 5000)
})

test('悬停和焦点两个原因都松开才接着走', () => {
  const fc = fakeClock(), gone: number[] = []
  const c = createToastClock((id) => gone.push(id), () => {}, fc.tm)
  c.add(1, 1000)
  c.hold(1, 'hover', true); c.hold(1, 'focus', true); c.hold(1, 'hover', false)
  fc.advance(5000)
  assert.deepEqual(gone, [])
  c.hold(1, 'focus', false)
  fc.advance(1000)
  assert.deepEqual(gone, [1])
})

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

test('toast：失焦时撤销提示条不会到点消失，回到前台接着走；到点回 onClose(false) 一次', async () => {
  const closes: boolean[] = []
  setFocused(false)
  toast('已关掉「A」', { ms: 60, action: { label: '撤销', run: () => {} }, onClose: (a) => closes.push(a) })
  await sleep(150)
  assert.deepEqual(closes, [], '窗口在后台：还在')
  setFocused(true)
  await sleep(150)
  assert.deepEqual(closes, [false])
})

test('toast：被新提示条挤掉、外部关掉都回 onClose(false)', async () => {
  const closes: string[] = []
  const id = toast('x', { ms: 10_000, action: { label: '撤销', run: () => {} }, onClose: (a) => closes.push('x' + a) })
  for (let i = 0; i < 4; i++) toast('y' + i, { ms: 10_000, action: { label: '撤销', run: () => {} }, onClose: (a) => closes.push('y' + i + a) })
  assert.deepEqual(closes, ['xfalse'])
  dismissToast(id) // 已经不在了：不再回调
  assert.deepEqual(closes, ['xfalse'])
})

test('点子忽略：撤销提示条在、窗口不在前台时不提交；关掉才发 ideas.feedback', async () => {
  const sent: any[] = []
  const c: any = { request: async (m: string, p: any) => { sent.push([m, p]); return {} } }
  setFocused(false)
  dismissIdea(c, 'idea_1', '点子一')
  await sleep(5300)
  assert.deepEqual(sent, [], '窗口在后台超过 5 s：仍没提交，还能撤销')
  setFocused(true)
  await sleep(5200)
  assert.deepEqual(sent, [['ideas.feedback', { idea_id: 'idea_1', kind: 'dismiss' }]])
})

test('点子忽略：点了撤销就不提交，卡片回到列表', async () => {
  const sent: any[] = []
  const c: any = { request: async (m: string, p: any) => { sent.push([m, p]); return {} } }
  dismissIdea(c, 'idea_2', '点子二')
  const undo = currentToasts().at(-1)!
  assert.equal(undo.text, '已忽略「点子二」')
  runToastAction(undo.id)
  assert.equal(currentToasts().some((x) => x.id === undo.id), false)
  await sleep(5300)
  assert.deepEqual(sent, [])
})

test('模块关掉后点撤销：执行一次操作，提示条关掉', () => {
  const runs: string[] = []
  const id = toast('已关掉「读取其他 AI 助手的会话」，数据都保留。', { action: { label: '撤销', run: () => runs.push('modules.set on') } })
  runToastAction(id)
  runToastAction(id) // 已关：不会再执行
  assert.deepEqual(runs, ['modules.set on'])
})

// 台账 1b / 计划 WP2：连点三次「保存」以前塞三条一样的红条（ui.tsx 只做 toasts.slice(-3)）
test('同一句话、同一个语气连说三次：只有一条，且不提前消失（定时器从头算）', async () => {
  const TEXT = '通道地址要以 http:// 或 https:// 开头，不能带 ? 或 #。'
  const id1 = toast(TEXT, { tone: 'bad', ms: 400 })
  const id2 = toast(TEXT, { tone: 'bad', ms: 400 })
  const id3 = toast(TEXT, { tone: 'bad', ms: 400 })
  assert.equal(id2, id1, '还是同一条，不是新的一条')
  assert.equal(id3, id1)
  assert.equal(currentToasts().filter((x) => x.text === TEXT).length, 1)
  await sleep(250) // 第一次那条自己的 400 ms 已过：重置过计时，这条还在
  assert.equal(currentToasts().some((x) => x.id === id1), true)
  await sleep(900)
  assert.equal(currentToasts().some((x) => x.id === id1), false, '最后一次说它之后重新计时，到点才消失')
})

test('同一个文字、不同语气不算重（绿色「已复制」和红色「已复制」各一条）', () => {
  const ok = toast('已复制语气测试', { tone: 'ok' })
  const bad = toast('已复制语气测试', { tone: 'bad' })
  assert.notEqual(ok, bad)
  assert.equal(currentToasts().filter((x) => x.text === '已复制语气测试').length, 2)
  dismissToast(ok); dismissToast(bad)
})

test('带操作的提示条不去重（两次撤销是两次不同的操作）', () => {
  const a = toast('已移进回收站', { action: { label: '撤销', run: () => {} } })
  const b = toast('已移进回收站', { action: { label: '撤销', run: () => {} } })
  assert.notEqual(a, b)
  dismissToast(a); dismissToast(b)
})
