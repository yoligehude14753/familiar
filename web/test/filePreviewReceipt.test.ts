// 干什么：文件卡预览只有在当前导航收到结果时才回执，重试可恢复，同一产物不同入口不串卡。
// 怎么跑：从仓库根运行 bash web/test/run_all.sh filePreviewReceipt。
// 需要：web/node_modules，使用内存路由和 Core 请求桩。
import './focus-stub'
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { openArtifact, openVersions, reportFilePreview } from '../src/lib/artifactNav'
import { router } from '../src/lib/router'

function recorder() {
  const calls: unknown[] = []
  const core = { request: async <T>(method: string, params: unknown) => { calls.push([method, params]); return {} as T } }
  return { calls, core }
}

test('文件卡点击不算打开，失败后重试成功，各次渲染只报一次', () => {
  const { calls, core } = recorder()
  router.push('chat')
  openArtifact('art_a', { title: 'A' }, 'wgt_a')
  const route = router.getLocation()
  assert.deepEqual(calls, [])
  reportFilePreview(core, route, 'art_b', true)
  assert.deepEqual(calls, [])
  for (const ok of [false, false, true, true, false]) reportFilePreview(core, route, 'art_a', ok)
  assert.deepEqual(calls, [false, true].map(ok => ['presentations.opened', { presentation_id: 'wgt_a', artifact_id: 'art_a', ok }]))
})

test('同一产物离开后再打开，旧回调、产物列表、历史版本均不能给聊天卡记回执', () => {
  const { calls, core } = recorder()
  router.push('chat')
  openArtifact('art_a', { title: 'A' }, 'wgt_a')
  const old = router.getLocation()
  openVersions('art_a')
  reportFilePreview(core, old, 'art_a', false)
  reportFilePreview(core, router.getLocation(), 'art_a', true)
  openArtifact('art_a')
  reportFilePreview(core, router.getLocation(), 'art_a', true)
  router.push('chat')
  openArtifact('art_a', { title: 'A' }, 'wgt_b')
  reportFilePreview(core, old, 'art_a', true)
  assert.deepEqual(calls, [])
  reportFilePreview(core, router.getLocation(), 'art_a', true)
  assert.deepEqual(calls, [['presentations.opened', { presentation_id: 'wgt_b', artifact_id: 'art_a', ok: true }]])
})
