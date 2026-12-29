// 干什么：产物历史版本的一句话变化（lib/artifactVersions.versionLine）：最早 / 恢复 / 幻灯片页 / 工作表 / 正文和文件摘要 / 标题与版式 / 没变；
//         版本时间（今天只写时分、昨天、更早带日期）；en 资源里这些文案都有。
// 怎么跑（web/ 下）：npx rolldown test/artifactVersions.test.ts --file /tmp/artifactVersions.test.mjs --platform node && node --test /tmp/artifactVersions.test.mjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { versionLine, versionTime, type ArtifactVersion } from '../src/lib/artifactVersions'
import { en } from '../src/i18n/en'

const v = (o: Partial<ArtifactVersion>) => ({ version: 2, kind: 'edited' as const, change: {}, ...o })

test('第 1 版与恢复', () => {
  assert.equal(versionLine(v({ version: 1, kind: 'created' })), '最早的版本')
  assert.equal(versionLine(v({ kind: 'reverted', reverted_to: 3 })), '恢复为第 3 版')
})

test('幻灯片与工作表', () => {
  assert.equal(versionLine(v({ change: { pages: { unit: 'slides', changed: [2, 3], added: 1, removed: 0 } } })), '改了第 2、3 页，加了 1 页')
  assert.equal(versionLine(v({ change: { pages: { unit: 'slides', changed: [], added: 0, removed: 2 }, style: true } })), '删了 2 页，改了版式')
  assert.equal(versionLine(v({ change: { pages: { unit: 'sheets', changed: ['预算'], added: 2, removed: 0 } } })), '改了工作表 预算，加了 2 张工作表')
  assert.equal(versionLine(v({ change: { pages: { unit: 'slides', changed: [1, 2, 3, 4, 5, 6, 7], added: 0, removed: 0 } } })), '改了第 1、2、3、4、5… 页')
})

test('正文、文件、标题', () => {
  assert.equal(versionLine(v({ change: { lines: { added: 3, removed: 1 } } })), '改了正文')
  assert.equal(versionLine(v({ change: { files: [{ file: 'game.js', change: 'modified', added: 1, removed: 1 }], files_total: 1 } })), '更新了内容')
  assert.equal(versionLine(v({ change: { files: [{ file: 'logo.png', change: 'modified' }], files_total: 1 } })), '更新了内容')
  assert.equal(versionLine(v({ change: { files: [{ file: 'extra.js', change: 'added', added: 1, removed: 0 }], files_total: 1 } })), '添加了文件')
  assert.equal(versionLine(v({ change: { files: [{ file: 'old.css', change: 'deleted' }], files_total: 1 } })), '移除了文件')
  assert.equal(versionLine(v({ change: { files: [{ file: 'a.js', change: 'modified' }, { file: 'b.js', change: 'modified' }], files_total: 7 } })), '改了 7 个文件')
  assert.equal(versionLine(v({ change: { title: true } })), '改了标题')
  assert.equal(versionLine(v({ change: {} })), '内容没变')
  assert.equal(versionLine(v({ kind: 'rebuilt', change: {} })), '重新生成')
})

test('年报第 2、3 版不显示内部路径和增删行数，也不重复描述同一次变更', () => {
  const file = { file: 'internal/2026/wrapped.html', change: 'modified' as const, added: 125, removed: 83 }
  for (const version of [2, 3]) {
    const summary = versionLine(v({ version, change: { files: [file], lines: file, title: true } }))
    assert.equal(summary, '改了正文，改了标题')
    assert.doesNotMatch(summary, /internal|wrapped|[+−-]\d/)
  }
  assert.equal(en['更新了内容'], 'Updated the content')
})

test('版本时间', () => {
  const now = new Date(2026, 10, 10, 21, 0)
  assert.equal(versionTime(+new Date(2026, 10, 10, 9, 5), now), '09:05')
  assert.equal(versionTime(+new Date(2026, 10, 9, 23, 30), now), '昨天 23:30')
  assert.match(versionTime(+new Date(2026, 2, 1, 8, 0), now), /3月1日 08:00/)
  assert.match(versionTime(+new Date(2025, 2, 1, 8, 0), now), /2025年3月1日 08:00/)
  assert.equal(versionTime(0, now), '')
})

test('en 资源覆盖历史版本的全部文案', () => {
  const src = ['src/lib/artifactVersions.ts', 'src/pages/ArtifactVersions.tsx'].map((f) => readFileSync(f, 'utf8')).join('\n')
  const keys = [...src.matchAll(/\bt\('([^']+)'/g)].map((m) => m[1])
  assert.ok(keys.length > 30)
  const missing = keys.filter((k) => !(k in en))
  assert.deepEqual(missing, [])
  assert.equal(en['历史版本'], 'Version history')
})
