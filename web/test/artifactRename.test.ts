// 干什么：产物「重命名」（lib/artifactRename，T-414）：去首尾空白后调 artifacts.rename；空的、没变的不发请求；已删除给「这个产物已删除」，别的失败给重试提示。
// 怎么跑（仓库根）：web/test/run_all.sh artifactRename
// 需要：web/node_modules；不连 Core，用假 client。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { CoreError } from '../src/lib/client'
import { renameArtifact, renameNote } from '../src/lib/artifactRename'

function rig(fail?: string) {
  const log: string[] = []
  const c = { request: async (m: string, p: any) => { log.push(`${m} ${JSON.stringify(p)}`); if (fail) throw new CoreError(fail); return {} } } as any
  return { c, log }
}

test('改名：整理空白后只发一次 artifacts.rename', async () => {
  const r = rig()
  assert.equal(await renameArtifact(r.c, 'art_1', '  第 46 周   周报 ', '周报'), 'renamed')
  assert.deepEqual(r.log, ['artifacts.rename {"artifact_id":"art_1","title":"第 46 周 周报"}'])
  assert.equal(renameNote('renamed')!.text, '已重命名')
})

test('空的、和原来一样的不发请求、不提示', async () => {
  const r = rig()
  assert.equal(await renameArtifact(r.c, 'art_1', '   ', '周报'), 'same')
  assert.equal(await renameArtifact(r.c, 'art_1', ' 周报 ', '周报'), 'same')
  assert.deepEqual(r.log, [])
  assert.equal(renameNote('same'), null)
})

test('已删除、其他失败分开提示', async () => {
  assert.equal(await renameArtifact(rig('not_found').c, 'art_1', '新', '旧'), 'gone')
  assert.equal(renameNote('gone')!.text, '这个产物已删除')
  assert.equal(await renameArtifact(rig('internal').c, 'art_1', '新', '旧'), 'failed')
  assert.equal(renameNote('failed')!.tone, 'bad')
})
