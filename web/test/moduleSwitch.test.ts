// 干什么：助理替你开关功能（T-325）卡上文案的单测：打开实验项 / 带依赖、关数据来源 / 主动消息 / 其他、决定后的一行、结果卡和撤销。
// 怎么跑（web/ 下）：bash test/run_all.sh moduleSwitch
// 需要：web/node_modules；不依赖 React、Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { askDecided, askView, experimentNote, resultText } from '../src/lib/moduleSwitch'

test('打开实验项：标题、它做什么、不在支持范围、只打开这一个', () => {
  const c = { id: 'workflows', name: '工作流', on: true, summary: '拆开一件大事并行做', experimental: true, also: [] }
  const v = askView(c)
  assert.equal(v.title, '打开「工作流」？')
  assert.equal(v.lead, '拆开一件大事并行做')
  assert.equal(v.effect, '')
  assert.equal(v.scope, '本次打开工作流，不打开其他实验项。')
  assert.equal(experimentNote(c), '这个功能不在支持范围内，可能不完整。')
})

test('打开带依赖的：一并打开列出来，范围写清', () => {
  const v = askView({ id: 'groups', name: '群聊', on: true, summary: '', experimental: true, also: [{ id: 'bots', name: '多 Bot' }, { id: 'session_comm', name: '跨会话通信' }] })
  assert.equal(v.effect, '一并打开：多 Bot、跨会话通信')
  assert.equal(v.scope, '本次打开群聊和它需要的多 Bot、跨会话通信，不打开其他实验项。')
})

test('关数据来源 / 主动消息：照 D15 / D16；其他关掉的不出这两套话', () => {
  const data = askView({ id: 'ingest', name: '数据来源', on: false, also: [{ id: 'agent_ingest', name: '读取其他 AI 助手的会话' }] })
  assert.equal(data.title, '关掉「数据来源」？')
  assert.equal(data.lead, '一并关掉：读取其他 AI 助手的会话')
  assert.equal(data.scope, '已经读到的都保留。相关工作立即停下。')
  const pro = askView({ id: 'proactive', name: '主动消息', on: false })
  assert.equal(pro.scope, '本次只关闭主动消息，不删除已有记录。')
  assert.equal(experimentNote({ id: 'proactive', name: '主动消息', on: false, experimental: true }), '')
  assert.equal(askView({ id: 'search', name: '应用内搜索', on: false, summary: 's' }).scope, '数据都保留。')
})

test('决定后的一行和结果卡', () => {
  const c = { id: 'workflows', name: '工作流', on: true }
  assert.equal(askDecided(c, 'approved'), '已打开「工作流」')
  assert.equal(askDecided({ ...c, on: false }, 'approved'), '已关掉「工作流」')
  assert.equal(askDecided(c, 'denied'), '没改')
  assert.equal(askDecided(c, 'timed_out'), '已过期，没改')
  assert.equal(resultText({ id: 'search', name: '应用内搜索', on: false }, false), '已关掉「应用内搜索」，数据都保留。')
  assert.equal(resultText({ id: 'groups', name: '群聊', on: true, also: [{ id: 'bots', name: '多 Bot' }] }, false), '已打开「群聊」，一并打开：多 Bot')
  assert.equal(resultText(c, true), '已撤销')
  assert.equal(resultText(c, false, true), '没改成，稍后再试')
})
