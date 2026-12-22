// 干什么：产物删除不先确认——回收站开着直接 artifacts.trash 并能「撤销」；回收站关着 / Core 回 module_disabled 才退回确认框；trash 默认开。
// 怎么跑（仓库根）：web/test/run_all.sh artifactDelete
// 需要：web/node_modules；不连 Core，用假 client。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { CoreError } from '../src/lib/client'
import { readFileSync } from 'node:fs'
import { currentToasts, dismissToast, runToastAction, toast } from '../src/components/ui'
import { restoreArtifact, trashOrConfirm, UNDO_MS } from '../src/lib/artifactDelete'
import { DEFAULT_OFF, onOf } from '../src/lib/modules'

function rig(fail?: Record<string, string>) {
  const log: string[] = []
  const c = { request: async (m: string, p: any) => { log.push(`${m} ${p.artifact_id}`); if (fail?.[m]) throw new CoreError(fail[m]); return {} } } as any
  return { c, log }
}

test('回收站开着：直接移进回收站，不先确认、不永久删除', async () => {
  const r = rig()
  assert.equal(await trashOrConfirm(r.c, 'art_1', true), 'trashed')
  assert.deepEqual(r.log, ['artifacts.trash art_1'])
})

test('回收站关着：不发请求，弹确认框（之后才 artifacts.remove）', async () => {
  const r = rig()
  assert.equal(await trashOrConfirm(r.c, 'art_1', false), 'confirm')
  assert.deepEqual(r.log, [])
})

test('端上以为开着但 Core 回 module_disabled：退回确认框，不当失败', async () => {
  const r = rig({ 'artifacts.trash': 'module_disabled' })
  assert.equal(await trashOrConfirm(r.c, 'art_1', true), 'confirm')
  assert.deepEqual(r.log, ['artifacts.trash art_1'])
})

test('已删除 → gone；其他错误 → failed，都不弹确认框', async () => {
  assert.equal(await trashOrConfirm(rig({ 'artifacts.trash': 'not_found' }).c, 'a', true), 'gone')
  assert.equal(await trashOrConfirm(rig({ 'artifacts.trash': 'internal' }).c, 'a', true), 'failed')
})

test('撤销走 trash.restore，失败返回 false', async () => {
  const ok = rig()
  assert.equal(await restoreArtifact(ok.c, 'art_1'), true)
  assert.deepEqual(ok.log, ['trash.restore art_1'])
  assert.equal(await restoreArtifact(rig({ 'trash.restore': 'gone' }).c, 'art_1'), false)
})

test('trash 默认开：模块表还不知道时也按「开着」走回收站', () => {
  assert.equal(DEFAULT_OFF.has('trash'), false)
  assert.equal(onOf({}, false, 'trash'), true)
})

test('撤销提示保留至少 10 秒，操作调用恢复并关闭提示', async (t) => {
  assert.ok(UNDO_MS >= 10_000)
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] })
  const r = rig()
  let restored: Promise<boolean> | undefined
  const id = toast('已移到回收站', { tone: 'ok', ms: UNDO_MS, action: { label: '撤销', run: () => { restored = restoreArtifact(r.c, 'art_1') } } })
  try {
    const item = () => currentToasts().find((x) => x.id === id)
    assert.equal(item()?.ms, UNDO_MS)
    assert.equal(item()?.action?.label, '撤销')
    t.mock.timers.tick(UNDO_MS - 1)
    assert.ok(item(), '倒计时结束前保留撤销入口')
    runToastAction(id)
    assert.ok(restored)
    assert.equal(await restored, true)
    assert.deepEqual(r.log, ['trash.restore art_1'])
    assert.equal(item(), undefined)
  } finally { dismissToast(id) }
})

test('N13：桌面有侧栏时提示条按内容区居中——左移量是侧栏宽的一半', () => {
  const css = readFileSync('src/styles.css', 'utf8')
  const side = Number(/\.shell \{[^}]*grid-template-columns: (\d+)px minmax\(0, 1fr\)/.exec(css)?.[1])
  const shift = Number(/body:has\(\.shell\) \.toast-pane \{ left: calc\(50% \+ (\d+)px\); \}/.exec(css)?.[1])
  assert.ok(side > 0 && shift * 2 === side, `侧栏 ${side}，提示条偏移 ${shift}`)
})
