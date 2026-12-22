import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { DEV_KEY } from '../src/lib/devMode'
import { canOfferRunDemo, categoryLabel, inspirationCard, inspirationMedia, inspirationPreview, matchesInspiration, isActiveRun, newRunRequestId, resumableRun, runRequestKey, showRunDemo, type CatalogEntry, type CatalogMedia, type InspirationRunData } from '../src/lib/inspiration'

const entry = (overrides: Partial<CatalogEntry> = {}): CatalogEntry => ({ id: 'b-318', version: '1.0.0', name: '销售提案设计师', summary: 'fixture summary', market_category: '生产力', tags: [], icon: 'presentation', prerequisites: [{ id: 'slides', type: 'material', required: true, description: '需要提案材料' }], actions: { add: true, run_demo: true, show_demo: false }, ...overrides })
const run = (status: InspirationRunData['status']): InspirationRunData => ({ run_id: 'insrun-test', catalog_id: 'b-318', catalog_version: '1.0.0', fixture_version: 'fixture-1', request_id: 'request-test', session_id: 'session-test', status, blockers: [], outputs: [], error: null, created_at: 1, updated_at: 1 })

const publicRecording: CatalogMedia = { gif: '/v1/inspiration/assets/b-318/demo.gif', run_id: 'run-real', recorded_at: '2026-11-04T00:00:00Z', recording_kind: 'actual_run', public: true }

test('media requires a public actual or illustrative recording', () => {
  const valid = publicRecording
  assert.equal(inspirationMedia(null), null)
  assert.equal(inspirationMedia({ ...valid, public: false }), null)
  assert.equal(inspirationMedia({ ...valid, recording_kind: 'prototype' }), null)
  assert.equal(inspirationMedia({ ...valid, run_id: '' }), null)
  assert.deepEqual(inspirationMedia(valid), { url: valid.gif, kind: 'gif', recordedAt: valid.recorded_at, source: valid.run_id, scope: '公开演示' })
  assert.equal(inspirationMedia({ ...valid, recording_kind: 'illustrative', run_id: null })?.scope, '示意')
})

test('preview state is never created for absent, poster-only, or unsupported recording URLs', () => {
  const catalogEntry = entry({ actions: undefined }) // public detail has no actions
  for (const media of [null, { ...publicRecording, gif: undefined, poster: '/poster.png' }, { ...publicRecording, gif: '   ' }, { ...publicRecording, gif: 'https://elsewhere.test/demo.gif' }, { ...publicRecording, gif: 'http://[' }]) {
    assert.equal(inspirationPreview({ entry: catalogEntry, media }), null)
  }
  const videoOnly = { ...publicRecording, gif: ' ', source_video: '/recording.mp4' }
  assert.equal(inspirationPreview({ entry: entry(), media: videoOnly }), null)
  assert.deepEqual(inspirationPreview({ entry: catalogEntry, media: videoOnly }), {
    name: catalogEntry.name,
    media: { url: '/recording.mp4', kind: 'video', recordedAt: videoOnly.recorded_at, source: videoOnly.run_id, scope: '公开演示' },
  })
})

test('card uses intro, icon/poster fallback, and only offers a demo with public gif', () => {
  const disabled = entry({ intro: '一句话介绍', adoption: { catalog_id: 'b-318', version: '1.0.0', enabled: false, added_at: 1, skill_ref: 'sales', package_status: 'installed' }, actions: { add: false, run_demo: true, show_demo: true }, media: { icon: '/v1/inspiration/assets/b-318/media/icon.gif', gif: '/v1/inspiration/assets/b-318/media/demo.gif', poster: '/v1/inspiration/assets/b-318/media/poster.png' } })
  const card = inspirationCard(disabled)
  assert.equal(card.intro, '一句话介绍')
  assert.equal(card.added, true)
  assert.equal(card.enabled, false)
  assert.equal(card.iconUrl, '/v1/inspiration/assets/b-318/media/icon.gif')
  assert.equal(card.gifUrl, '/v1/inspiration/assets/b-318/media/demo.gif')
  assert.equal(card.showAvailable, true)
  assert.equal(inspirationCard(entry({ media: { poster: '/p.png' } })).iconUrl, '/p.png')
  const bare = inspirationCard(entry({ media: null, actions: { add: true, run_demo: false, show_demo: true } }))
  assert.equal(bare.iconUrl, undefined)
  assert.equal(bare.intro, 'fixture summary')
  assert.equal(bare.showAvailable, false)
  assert.equal(inspirationCard({ ...disabled, media: { poster: '/p.png' } }).showAvailable, false)
  assert.equal(inspirationCard({ ...disabled, media: { gif: ' ' } }).showAvailable, false)
  assert.equal(inspirationCard({ ...disabled, actions: { add: false, run_demo: true, show_demo: false } }).gifUrl, undefined)
  assert.equal(inspirationCard({ ...disabled, actions: { add: false, run_demo: false, show_demo: true } }).showAvailable, true)
})

test('search and category filter match name, intro and category', () => {
  const card = inspirationCard(entry({ intro: '把材料变成提案', tags: ['deck'] }))
  assert.equal(matchesInspiration(card, '', ''), true)
  assert.equal(matchesInspiration(card, '提案', ''), true)
  assert.equal(matchesInspiration(card, 'DECK', '生产力'), true)
  assert.equal(matchesInspiration(card, '', '娱乐'), false)
  assert.equal(matchesInspiration(card, '不存在', ''), false)
  assert.equal(categoryLabel('生产力'), '生产力')
  assert.equal(categoryLabel('其他'), '其他')
})

test('run request key is isolated by owner, catalog item, and version', () => {
  const a = runRequestKey('owner-a', entry())
  assert.notEqual(a, runRequestKey('owner-b', entry()))
  assert.notEqual(a, runRequestKey('owner-a', entry({ id: 'scope-smzdm' })))
  assert.notEqual(a, runRequestKey('owner-a', entry({ version: '2.0.0' })))
  assert.match(newRunRequestId(), /^[0-9a-f]{32}$/)
})

test('reopening a demo resumes the newest active run without choosing a terminal retry', () => {
  const runs = [run('failed'), { ...run('needs_user'), run_id: 'newer' }, { ...run('running'), run_id: 'older' }]
  assert.equal(resumableRun(runs)?.run_id, 'newer')
  assert.equal(resumableRun([run('failed'), run('succeeded')]), undefined)
})

test('only queued, running and intervention runs remain active', () => {
  for (const status of ['queued', 'running', 'needs_user'] as const) assert.equal(isActiveRun(run(status)), true)
  for (const status of ['succeeded', 'failed', 'cancelled'] as const) assert.equal(isActiveRun(run(status)), false)
})

test('Run stays hidden outside developer mode and still needs the Core capability and readiness', (context) => {
  context.after(() => localStorage.removeItem(DEV_KEY))
  const off = entry({ actions: { add: true, run_demo: false, show_demo: true } })
  const on = entry({ actions: { add: true, run_demo: true, show_demo: false } })
  assert.equal(canOfferRunDemo(on), false)
  assert.equal(showRunDemo(on, true), false)
  localStorage.setItem(DEV_KEY, '1')
  assert.equal(canOfferRunDemo(on), true)
  assert.equal(canOfferRunDemo(off), false)
  assert.equal(showRunDemo(off, true), false)
  assert.equal(showRunDemo(off, undefined), false)
  assert.equal(showRunDemo(undefined, true), false)
  assert.equal(showRunDemo(entry({ actions: undefined }), true), false)
  assert.equal(showRunDemo(on, true), true)
  assert.equal(showRunDemo(on, false), false)
  assert.equal(showRunDemo(on, undefined), false)
})
