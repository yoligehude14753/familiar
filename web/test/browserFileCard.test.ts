// 干什么：云浏览器选文件卡（N11，lib/fileCard.ts + lib/browserUpload.ts + components/BrowserFileCard.tsx）：
//   卡上的说明和选项文字与记录里的 card 逐字一致、没有 label 的不画；点本设备走分块上传后调 browser.set_upload_files；点取消发空 files；候选分页；
//   实际渲染的说明和按钮文字都来自 card。
// 怎么跑（web/ 下）：npx rolldown test/browserFileCard.test.ts --file /tmp/browserFileCard.test.mjs --platform node && node --test /tmp/browserFileCard.test.mjs
// 需要：web/node_modules；不连 Core，用假客户端。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { BrowserFileCard } from '../src/components/BrowserFileCard'
import { candidates, fileOf, sendPick, viewOf } from '../src/lib/fileCard'
import { newUp, runUploads } from '../src/lib/browserUpload'

const rec = (card: unknown, extra: object = {}) => ({ multiple: false, accept: '.pdf', agent_initiated: true, card, ...extra }) as any
const CARD = { text: 'Which report does the site want?', options: [{ source: 'artifact', label: 'From what Familiar made' }, { source: 'upload', label: 'From files you sent' }, { source: 'device', label: 'From this device' }], cancel: { label: 'Skip' } }

function fake() {
  const calls: { m: string; p: any }[] = []
  return { calls, request: async (m: string, p: any) => { calls.push({ m, p }); return m === 'browser_task.file_candidates' ? { items: [], next_cursor: null } : {} } } as any
}

test('卡上的说明、选项、不传与 card 逐字一致', () => {
  const v = viewOf(rec(CARD))!
  assert.equal(v.text, CARD.text)
  assert.deepEqual(v.options, CARD.options)
  assert.equal(v.cancel?.label, 'Skip')
  assert.equal(v.accept, '.pdf')
  assert.equal(v.multiple, false)
})

test('没有 label 的选项不画；没有说明、接管时的记录、没有 card 的不出卡', () => {
  const v = viewOf(rec({ ...CARD, options: [{ source: 'artifact', label: '' }, { source: 'upload' }, { source: 'device', label: 'Mine' }, { source: 'weird', label: 'x' }], cancel: { label: ' ' } }))!
  assert.deepEqual(v.options, [{ source: 'device', label: 'Mine' }])
  assert.equal(v.cancel, undefined)
  assert.equal(viewOf(rec({ ...CARD, text: '  ' })), null)
  assert.equal(viewOf({ multiple: false, accept: '' }), null)               // 接管时：{multiple, accept}，没有 card
  assert.equal(viewOf(rec(CARD, { agent_initiated: false })), null)
  assert.equal(viewOf(null), null)
})

test('点本设备：分块上传后调 browser.set_upload_files，带 source=device 和 file_id', async () => {
  const c = fake()
  const up: any[] = []
  const f = (n: string) => ({ name: n, size: 10 }) as File
  const st = newUp([f('a.pdf'), f('b.pdf')])
  const r = await runUploads({} as any, st, () => {}, {
    sessionId: 's1',
    uploader: async (_c, file, o) => { up.push([file.name, o.sessionId]); o.onUploadId?.('ups_' + file.name); o.onProgress?.(1); return { ok: true, att: { file_id: 'upl_' + file.name, name: file.name, size: 10 } } },
  })
  assert.equal(r, 'ok')
  assert.deepEqual(up, [['a.pdf', 's1'], ['b.pdf', 's1']])
  await sendPick(c, 'browser-task:1', 'device', st.done.map((file_id) => ({ kind: 'upload' as const, file_id: file_id! })))
  assert.deepEqual(c.calls, [{ m: 'browser.set_upload_files', p: { browser_task_id: 'browser-task:1', source: 'device', files: [{ kind: 'upload', file_id: 'upl_a.pdf' }, { kind: 'upload', file_id: 'upl_b.pdf' }] } }])
})

test('传失败留着状态：重试只传没传满的，从原 uploadId 接着', async () => {
  const st = newUp([{ name: 'a', size: 4 } as File, { name: 'b', size: 4 } as File])
  let fail = true
  const seen: (string | undefined)[] = []
  const uploader = async (_c: any, file: File, o: any) => {
    seen.push(o.uploadId)
    o.onUploadId?.('ups_' + file.name)
    return file.name === 'b' && fail ? { ok: false as const, err: 'failed' as const } : { ok: true as const, att: { file_id: 'upl_' + file.name, name: file.name, size: 4 } }
  }
  assert.equal(await runUploads({} as any, st, () => {}, { uploader }), 'failed')
  assert.deepEqual(st.done, ['upl_a', undefined])
  fail = false
  seen.length = 0
  assert.equal(await runUploads({} as any, st, () => {}, { uploader }), 'ok')
  assert.deepEqual(seen, ['ups_b'])                         // a 不重传，b 带着上次的 uploadId
  assert.deepEqual(st.done, ['upl_a', 'upl_b'])
  const big = newUp([{ name: 'x', size: 1 } as File])
  assert.equal(await runUploads({} as any, big, () => {}, { uploader: async () => ({ ok: false, err: 'too_large' }) }), 'too_large')
})

test('点取消：发空 files；从产物 / 传过的文件选：带 kind 对应的 id 和 source', async () => {
  const c = fake()
  await sendPick(c, 't', null, [])
  await sendPick(c, 't', 'artifact', [fileOf({ kind: 'artifact', id: 'art_1', name: 'r.pdf', size: 1, mime: 'application/pdf', updated_ms: 1 })])
  await sendPick(c, 't', 'upload', [fileOf({ kind: 'upload', id: 'upl_1', name: 'r.pdf', size: 1, mime: 'application/pdf', updated_ms: 1 })])
  assert.deepEqual(c.calls.map((x: any) => x.p), [
    { browser_task_id: 't', files: [] },
    { browser_task_id: 't', files: [{ kind: 'artifact', artifact_id: 'art_1' }], source: 'artifact' },
    { browser_task_id: 't', files: [{ kind: 'upload', file_id: 'upl_1' }], source: 'upload' },
  ])
})

test('候选分页：cursor 用上一页的 next_cursor', async () => {
  const c = fake()
  await candidates(c, 't', 'upload')
  await candidates(c, 't', 'artifact', '30')
  assert.deepEqual(c.calls.map((x: any) => x.p), [{ browser_task_id: 't', source: 'upload', limit: 30 }, { browser_task_id: 't', source: 'artifact', limit: 30, cursor: '30' }])
})

test('选文件卡渲染的说明和按钮只来自 card，无文字的选项不补默认文案', () => {
  for (const card of [CARD, { text: '请选择测试文件', options: [{ source: 'device', label: '使用测试设备' }, { source: 'upload', label: '' }], cancel: { label: '暂不选择' } }]) {
    const html = renderToStaticMarkup(h(BrowserFileCard, { bt: { browser_task_id: 'bt1', file_chooser: rec(card) } as any }))
    const texts = [...html.matchAll(/>([^<]+)</g)].map((m) => m[1].trim()).filter(Boolean)
    assert.deepEqual(texts, [card.text, ...card.options.map((o) => o.label).filter(Boolean), card.cancel.label])
  }
  assert.equal(renderToStaticMarkup(h(BrowserFileCard, { bt: { browser_task_id: 'bt1', file_chooser: null } as any })), '')
})
