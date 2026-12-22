// 干什么：产物「转发」（lib/artifactShare，T-144）：直接生成只读链接（artifacts.share link=true，不另外确认）并写进剪贴板；已有链接时弹系统分享，取消不提示；
//   已删除的给「这个产物已删除」；「停止分享」调 artifacts.unshare。
// 怎么跑（仓库根）：web/test/run_all.sh artifactShare
// 需要：web/node_modules；不连 Core，用假 client、假剪贴板。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { CoreError } from '../src/lib/client'
import { forward, forwardNote, stopSharing } from '../src/lib/artifactShare'

const g = globalThis as any
function rig(opts: { share?: (d: unknown) => Promise<void>; fail?: string } = {}) {
  const log: string[] = []
  const clip: string[] = []
  const c = { request: async (m: string, p: any) => { log.push(`${m} ${JSON.stringify(p)}`); if (opts.fail) throw new CoreError(opts.fail); return { share_url: 'https://h/v1/shared/tok' } } } as any
  g.ClipboardItem = class { constructor(public d: Record<string, Promise<Blob>>) {} }
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: {
    share: opts.share,
    clipboard: { write: async (items: any[]) => { clip.push(await (await items[0].d['text/plain']).text()) } },
  } })
  return { c, log, clip }
}

test('还没分享过：生成只读链接（link=true）并复制，不弹确认', async () => {
  const r = rig()
  assert.equal(await forward(r.c, 'art_1', '周报'), 'copied')
  assert.deepEqual(r.log, ['artifacts.share {"artifact_id":"art_1","link":true}'])
  assert.deepEqual(r.clip, ['https://h/v1/shared/tok'])
  assert.match(forwardNote('copied')!.text, /只读链接/)
})

test('已经有只读链接：直接弹系统分享，不再请求；用户取消不提示', async () => {
  const shared: unknown[] = []
  const r = rig({ share: async (d) => { shared.push(d) } })
  assert.equal(await forward(r.c, 'art_1', '周报', 'https://h/v1/shared/tok'), 'shared')
  assert.deepEqual(shared, [{ title: '周报', url: 'https://h/v1/shared/tok' }])
  assert.deepEqual(r.log, [])
  const abort = rig({ share: async () => { const e = new Error('x'); e.name = 'AbortError'; throw e } })
  assert.equal(await forward(abort.c, 'art_1', '周报', 'https://h/v1/shared/tok'), 'cancelled')
  assert.equal(forwardNote('cancelled'), null)
  assert.equal(forwardNote('shared'), null)
})

test('产物已删除：给「这个产物已删除」；其他失败给稍后再试', async () => {
  assert.equal(await forward(rig({ fail: 'not_found' }).c, 'art_1', 'x'), 'gone')
  assert.equal(forwardNote('gone')!.text, '这个产物已删除')
  assert.equal(await forward(rig({ fail: 'internal' }).c, 'art_1', 'x'), 'failed')
})

test('停止分享调 artifacts.unshare', async () => {
  const r = rig()
  assert.equal(await stopSharing(r.c, 'art_1'), true)
  assert.deepEqual(r.log, ['artifacts.unshare {"artifact_id":"art_1"}'])
  assert.equal(await stopSharing(rig({ fail: 'internal' }).c, 'art_1'), false)
})
