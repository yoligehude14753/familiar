// 选项卡 / 清单卡 / 主动卡的评审夹具：假 client，不连 Core。各状态并排（没选 / 选中发送中 / 选中已发 / 回复中置灰 / 5 个长选项 / 只有主动卡的消息 + ⋯ 菜单里的「这类事以后不用管」）。
// 截图见 test/option-cards-shots.mjs（390 手机 / 900 桌面 × 浅 / 深）；英文：VITE_LOCALE=en 起 vite。
// 怎么用：web/ 下 npx vite --port 5199，开 http://127.0.0.1:5199/test/option-cards-preview.html
import '../src/styles.css'
import { useEffect, useRef } from 'react'
import { createRoot } from 'react-dom/client'
import { CoreCtx } from '../src/lib/core'
import type { CoreClient } from '../src/lib/client'
import { PresentationCard } from '../src/components/Cards'
import { ProactiveCard } from '../src/components/ProactiveCard'
import { CompactCtx, MessageShell, useCompact, type MsgActs } from '../src/components/MessageActions'
import { Toasts } from '../src/components/ui'
import { t as tr } from '../src/lib/i18n'
import type { Presentation } from '../src/lib/types'

const T0 = Date.now()
const pres = (id: string, kind: string, data: unknown, state: unknown = {}): Presentation => ({ presentation_id: id, kind, data, state } as any)
const opts = (...t: string[]) => ({ prompt: '', options: t.map((text, i) => ({ text, option_id: 'o' + i })) })
const noop = async () => {}

const item = (id: string, over: Record<string, unknown>) => ({
  item_id: id, exit: 'one_step', seen: '', did: '', button: { label: '去解决', action: 'fix' }, dismiss: { label: '先不用' }, status: 'new', created_at: T0 - 600_000, ...over,
})

const rows: [string, Presentation, { busy?: boolean }?][] = [
  ['选项卡 · 选哪个（模型给的，没选）', pres('a1', 'option', opts('选小米 2312DRA50C', '选 Redmi K20 Pro'))],
  ['选项卡 · 是 / 否的提议（肯定项 + 跳过）', pres('a2', 'option', opts('好，帮我下单一桶', '跳过'))],
  ['选项卡 · 选中、正在发送', pres('a3', 'option', opts('选小米 2312DRA50C', '选 Redmi K20 Pro'), { selectedText: '选小米 2312DRA50C', selectedIndex: 1 })],
  ['选项卡 · 选中、已发出', pres('a4', 'option', opts('选小米 2312DRA50C', '选 Redmi K20 Pro'), { selectedText: '选 Redmi K20 Pro', selectedIndex: 2, selectedAt: T0 })],
  ['选项卡 · 回复进行中（置灰不可点）', pres('a5', 'option', opts('周六上午九点出发', '周日下午出发')), { busy: true }],
  ['选项卡 · 4 个、其中一个很长（换行）', pres('a6', 'option', opts('把这周五之前要交的周报初稿和下周一的会议材料一起整理成一份发给李雷和王芳', '只发周报给李雷', '先放一放，周一早上再提醒我', '跳过'))],
  ['选项卡 · 没有任何可点的选项（不画卡）', pres('a7', 'option', { prompt: '', options: [{ text: ' ' }] })],
  ['选项卡 · 自由输入（两个兜底按钮 + 输入框）', pres('a8', 'option', { prompt: '去哪儿吃', options: [{ text: '继续' }, { text: '取消' }], free_input: true })],
  ['选项卡 · 自由输入（一个选项都没有，卡还在）', pres('a9', 'option', { prompt: '想说什么都行', options: [], free_input: true })],
  ['清单卡 · 可代发的两项', pres('b1', 'generic_list', { title: '下一步', items: [{ title: '订周六的票', subtitle: '19:30 · 影城 A', sendText: '订周六 19:30' }, { title: '看评价', url: 'https://example.com/r' }] })],
]

const cards: [string, Presentation][] = [
  ['主动卡 · 建议（肯定项 + 先不用）', pres('c1', 'proactive_card', { items: [item('i1', { exit: 'suggest', topic: '桶装水', seen: '小周：家里水快喝完了', did: '要我在外卖上下单一桶吗？', why: '来自：消息 · 小周', button: { label: '好，帮我下单', action: 'confirm' } })] })],
  ['主动卡 · 新了解到的你（知道了 + 不对）', pres('c2', 'proactive_card', { items: [item('i2', { exit: 'notice', topic: '', seen: '你最近常在晚上十点后回消息', did: '我记下了：你习惯晚睡', button: { label: '知道了', action: 'ack' }, dismiss: { label: '不对' } })] })],
  ['主动卡 · 没处理成（重试）', pres('c3', 'proactive_card', { items: [item('i3', { exit: 'notice', topic: '一条消息没处理成', seen: '有一条没处理成：房东发来的合同', did: '', button: { label: '重试', action: 'retry' }, dismiss: null })] })],
  ['主动卡 · 很长的一句（不截断）+ 两个按钮长文字', pres('c4', 'proactive_card', { items: [item('i4', { exit: 'suggest', topic: '续费', seen: '域名 example.com 下周三到期，注册商今天发来了续费通知，续一年要 68 元，两年 120 元，三年 168 元', did: '建议今天就续一年，到期前不再单独提醒；要我现在替你去注册商那里下单并把发票存到文件夹里吗？下单前我会再让你确认一次金额。', why: '来自：邮件 · 注册商通知 · 今天 08:12', button: { label: '好，现在就帮我续一年并存发票', action: 'confirm' }, dismiss: { label: '这周先不用，下周再提醒我' } })] })],
]

const client = {
  info: { state: 'connected' as const }, session: { owner_id: 'fixture', node_id: 'fixture-node', base: 'http://localhost' },
  httpUrl(path: string) { return new URL(path, location.origin).href },
  onState(fn: (info: any) => void) { fn({ state: 'connected' }); return () => {} },
  on() { return () => {} },
  async request() { return {} },
} as unknown as CoreClient

const acts = (mute: MsgActs['mute']): MsgActs => ({
  role: 'assistant', time: T0, reaction: null, canReact: true, canReply: true, canCopy: false, onReact: () => {}, onReply: () => {}, onCopy: async () => true, mute,
})

function Gallery() {
  const ref = useRef<HTMLDivElement>(null)
  const compact = useCompact(ref)
  useEffect(() => {
    document.body.style.background = 'var(--bg-primary)'
    document.documentElement.classList.toggle('dark', matchMedia('(prefers-color-scheme: dark)').matches)
  }, [])
  return (
    <CoreCtx.Provider value={client}>
      <CompactCtx.Provider value={compact}>
        <div className="thread" style={{ height: 'auto', overflow: 'visible' }} ref={ref}>
          <div className="thread-inner" style={{ paddingBottom: 40 }}>
            {rows.map(([label, p, o]) => (
              <div key={p.presentation_id} data-case={p.presentation_id}>
                <div className="ts-row">{label}</div>
                <div className="msg assistant first"><div className="card-slot"><PresentationCard p={p} busy={!!o?.busy} onOption={noop} onOptionText={noop} onList={noop} /></div></div>
              </div>
            ))}
            {cards.map(([label, p]) => (
              <div key={p.presentation_id} data-case={p.presentation_id}>
                <div className="ts-row">{label}</div>
                <div className="msg assistant first"><div className="card-slot"><ProactiveCard p={p} /></div></div>
              </div>
            ))}
            <div data-case="menu">
              <div className="ts-row">只有主动卡的消息：卡上没有「这类事以后不用管」，在这条消息的 ⋯ 菜单里</div>
              <div className="msg assistant first">
                <div className="card-slot">
                  <MessageShell a={acts({ label: tr('这类事以后不用管'), done: false, onMute: () => {} })}>
                    <div className="bubble card-host"><ProactiveCard p={cards[0][1]} /></div>
                  </MessageShell>
                </div>
              </div>
            </div>
          </div>
        </div>
        <Toasts />
      </CompactCtx.Provider>
    </CoreCtx.Provider>
  )
}

createRoot(document.getElementById('root')!).render(<Gallery />)
