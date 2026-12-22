// 干什么：系统通知的标题——Core 给了标签（Familiar 自己发起的那几类，msg_label）就用标签的一行「哪一类 · 哪一件 · 状态」；没给的照旧按来源。
// 怎么跑（web/ 下）：npx rolldown test/msgLabel.test.ts --file /tmp/msgLabel.test.mjs --platform node && node --test /tmp/msgLabel.test.mjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { noteTitle } from '../src/lib/notifyPrefs'
import { displaySource, displayTitle } from '../src/lib/labelText'

test('有标签的用标签的文字，没有的照旧按来源', () => {
  assert.equal(noteTitle({ source: 'goal_loop', title: 'Familiar', label: { kind: 'goal', cat: '目标', text: '目标 · 盯快递到签收 · 等你定' } }, 'Familiar'), '目标 · 盯快递到签收 · 等你定')
  assert.equal(noteTitle({ source: 'task', notify_kind: 'reminder', label: { kind: 'reminder', cat: '提醒', text: '提醒' } }, 'Familiar'), '提醒')
  assert.equal(noteTitle({ source: 'task', label: null }, 'Familiar'), '定时任务')
  assert.equal(noteTitle({ source: 'task', label: { text: '' } }, 'Familiar'), '定时任务')
  assert.equal(noteTitle({ source: 'reply', title: 'Familiar' }, '小助手'), 'Familiar')
})

test('主动发现隐藏内部提议主题及确认套话，保留具体标题和来源', () => {
  for (const key of ['staged sip_1d3ac883de8d', 'loop glp_01a123456789', 'AGENTS.md agp_0123456789ab', 'job_0123456789ab']) {
    assert.equal(displayTitle(key), '')
  }
  assert.equal(displayTitle('跟进携程 G2551 待支付单'), '跟进携程 G2551 待支付单')
  assert.equal(displayTitle('检查 sip_1d3ac883de8d 的记录'), '检查 sip_1d3ac883de8d 的记录')
  assert.equal(displaySource('你点了我才做；先不给也行'), '')
  assert.equal(displaySource("Nothing happens until you tap; it's fine to say no"), '')
  assert.equal(displaySource('来自：staged sip_1d3ac883de8d'), '')
  assert.equal(displaySource('来自：飞书 · 09:30'), '来自：飞书 · 09:30')
})

test('通知不显示提议编号，保留类别与处理状态', () => {
  assert.equal(noteTitle({ label: { text: '主动发现 · staged sip_1d3ac883de8d · 等你定' } }, 'Familiar'), '主动发现 · 等你定')
  assert.equal(noteTitle({ label: { text: 'Found for you · AGENTS.md agp_012345678… · Your call' } }, 'Familiar'), 'Found for you · Your call')
})

test('在识别内部键前先去掉免打扰前缀和空白，正常会话名及正文仍保留', () => {
  const title = '  muted:   staged sip_1d3ac883de8d  '
  assert.equal(displayTitle(title), '')
  assert.equal(displayTitle(' muted: 物料确认 '), '物料确认')
  assert.equal(displayTitle('提醒我检查 muted:staged sip_1d3ac883de8d'), '提醒我检查 muted:staged sip_1d3ac883de8d')
  assert.equal(displaySource('来自：  ' + title), '')
  assert.equal(displaySource(' From:   muted:loop glp_01a123456789 '), '')
  assert.equal(displaySource('来自：飞书 · muted:staged sip_1d3ac883de8d · 09:30'), '来自：飞书 · 09:30')
  assert.equal(displaySource('来自： 你点了我才做；先不给也行'), '')
  assert.equal(noteTitle({ label: { cat: '主动发现', title, status: '等你定', text: '主动发现 · muted: staged sip_1d3ac… · 等你定' } }, 'Familiar'), '主动发现 · 等你定')
  assert.equal(noteTitle({ label: { text: '目标 · 项目 › muted:staged sip_1d3ac883de8d · 进行中' } }, 'Familiar'), '目标 · 项目 · 进行中')
  assert.equal(noteTitle({ title }, '小助手'), '小助手')
})
