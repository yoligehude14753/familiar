// 干什么：日记卡片（lib/diaryPage）——标题和一句话照 Core 给的 card 显示，没有标题时标题写日期；日期怎么写、按月分组（月份取 card.month）。
// 怎么跑：web/test/run_all.sh diaryPage
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { cardOf, diaryCard, diaryDay, diaryLongDay, diaryMonth, diaryMonths, stripComments } from '../src/lib/diaryPage'
import type { Diary } from '../src/lib/types'

const D = (date: string, title: string, summary: string, body = '正文'): Diary => ({ date, title, diary: body, generatedAt: `${date}T22:00:00.000Z`, card: { date, month: date.slice(0, 7), title, summary } })

test('卡片：标题和一句话原样用 Core 的 card，端上不从正文里取', () => {
  assert.deepEqual(diaryCard(D('2026-11-11', '标题', '一句话。', '完全不同的正文。很长。'), 'zh-CN'), { date: '2026-11-11', day: '11月11日 周三', title: '标题', summary: '一句话。' })
  assert.deepEqual(diaryCard(D('2026-11-08', 'Rain', 'Stayed in.'), 'en-US'), { date: '2026-11-08', day: 'Nov 8, Sun', title: 'Rain', summary: 'Stayed in.' })
})

test('Core 给的标题为空（连正文都没有）：标题写完整日期', () => {
  assert.deepEqual(diaryCard(D('2026-11-08', '', ''), 'zh-CN'), { date: '2026-11-08', day: '11月8日 周日', title: '2026年11月8日星期日', summary: '' })
})

test('日期：卡片上短的、详情里完整的、分组用月份，不受本机时区影响', () => {
  assert.equal(diaryDay('2026-11-11', 'zh-CN'), '11月11日 周三')
  assert.equal(diaryDay('2026-11-11', 'en-US'), 'Nov 11, Wed')
  assert.equal(diaryLongDay('2026-11-11', 'zh-CN'), '2026年11月11日星期三')
  assert.equal(diaryLongDay('2026-11-11', 'en-US'), 'Wednesday, November 11, 2026')
  assert.equal(diaryMonth('2026-11-11', 'zh-CN'), '2026年11月')
  assert.equal(diaryMonth('2026-11-11', 'en-US'), 'November 2026')
  assert.equal(diaryDay('2026-11-01', 'zh-CN'), '11月1日 周日')
  assert.equal(diaryMonth('2026-10-31', 'en-US'), 'October 2026')
})

test('新的在前，按 Core 给的月份分组', () => {
  const months = diaryMonths([D('2026-10-30', 'a', ''), D('2026-11-11', 'b', ''), D('2026-11-02', 'c', '')], 'zh-CN')
  assert.deepEqual(months.map((m) => [m.month, m.cards.map((c) => c.title)]), [['2026年11月', ['b', 'c']], ['2026年10月', ['a']]])
  assert.deepEqual(diaryMonths([], 'zh-CN'), [])
})

test('正文里给程序看的注释不显示', () => {
  assert.equal(stripComments('<!-- src: a -->\n正文'), '\n正文')
})

test('旧 Core 没有 card 字段：不崩，标题取 title 或正文第一句，月份取日期', () => {
  const old = (date: string, title: string, body: string) => ({ date, title, diary: body, generatedAt: `${date}T22:00:00.000Z` }) as unknown as Diary
  assert.deepEqual(cardOf(old('2026-11-11', '', '<!-- x -->\n下雨没出门。整理了路书。')), { date: '2026-11-11', month: '2026-11', title: '下雨没出门', summary: '' })
  assert.equal(diaryCard(old('2026-11-11', '有标题', '正文'), 'zh-CN').title, '有标题')
  assert.equal(diaryCard(old('2026-11-08', '', ''), 'zh-CN').title, '2026年11月8日星期日')
  const months = diaryMonths([old('2026-10-30', 'a', ''), old('2026-11-11', 'b', '')], 'zh-CN')
  assert.deepEqual(months.map((m) => m.month), ['2026年11月', '2026年10月'])
})
