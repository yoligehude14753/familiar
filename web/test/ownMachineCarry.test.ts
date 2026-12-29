// 干什么：后台自动搬数据的**跨挂载**状态（P0 FIX-WEB-HANDOFF）。切主机 = 换 Core = 新会话，这一页会被整段重挂，
//   组件里的阶段 / 结果一个都活不下来：修前「导出完成 → 等新连接 → 上传 → 导入 → 报结果」这条链在新挂载的组件里没有恢复点，
//   既不继续也不报错（用户只看到「已连上新主机」，新主机还是空的；B 侧零 /v1/uploads、零 data.import）。
//   这里锁四件事：
//   ① 阶段和结果落在 lib/ownMachine 的模块 store（carryState）里，页面重挂载后读得到，也从那里接着走（resumeCarry）；
//   ② 重挂载不会并跑第二轮；data.import 是写操作，试过一次就不自动再来（只有人点「重试搬数据」才来）；
//   ③ 每个失败都落成可见态（结束语 + 「重试搬数据」入口），不许静默；
//   ④ 非空目标机显式说「新电脑上已经有数据，这次没有覆盖它」——包括 data.import 回 verify_required 那一路。
// 怎么跑（web/ 下）：bash test/run_all.sh ownMachineCarry
// 需要：web/node_modules；假 deps 记账，不连 Core、不连中继。
import './env-stub'
import { after, test } from 'node:test'
import { AsyncLocalStorage } from 'node:async_hooks'
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { reloadOnReplaced } from '../src/lib/dataOps'
import { cancelJoin, carryReadFailed, carryState, dropStaged, hydrateCarry, importUnconfirmed, interruptCarry, join as requestJoin, resumeJoin, moveDoneText, moveStepText, packLost, resetCarry, resumeCarry, runCarry, staged, subscribeCarry, verifyRequired, type MoveDeps, type MoveResult, type MoveStep } from '../src/lib/ownMachine'

const zip = () => new File([new Uint8Array([1, 2, 3])], 'Familiar-20261216-0126.zip', { type: 'application/zip' })
/** Core 回的码（lib/client.ts CoreError 的形状）：data.import 被「先验证身份」拒掉就是它 */
const coreErr = (code: string) => Object.assign(new Error(code), { code })

// 不同文档共享记录，读写事务中 get 成功后同步 put，提交后才能发送导入请求。
type Row = { moveId: string; sourceHostId: string; targetHostId: string; zip: Blob; importClaimed: boolean; importsTried: number; result?: string }
const packages = new Map<string, Row>()
let readFault: 'abort' | 'blocked' | 'throw' | null = null
let holdRead: ((finish: () => void) => void) | null = null
let beforeCleanup: (() => void) | null = null
let abortClaim = false
Object.defineProperty(globalThis, 'indexedDB', { configurable: true, value: {
  open(name: string) {
    assert.equal(name, 'pam-carry')
    if (readFault === 'throw') throw new Error('open failed')
    const req: any = {}
    req.result = {
      version: 2,
      objectStoreNames: { contains: (store: string) => store === 'staged' },
      close() {},
      transaction(store: string, mode: IDBTransactionMode) {
        assert.equal(store, 'staged')
        const tx: any = {}
        tx.objectStore = () => ({
          add(row: Row, key: string) {
            assert.equal(mode, 'readwrite')
            assert.ok(!packages.has(key))
            packages.set(key, { ...row, zip: row.zip.slice() })
            queueMicrotask(() => tx.oncomplete())
            return { result: key }
          },
          get(key: string) {
            const r: any = {}
            const finish = () => {
              if (mode === 'readonly' && readFault === 'abort') { tx.onabort(); return }
              r.result = packages.get(key)
              r.onsuccess?.()
              if (tx.abortClaim) { tx.onabort(); return }
              tx.oncomplete()
            }
            queueMicrotask(() => mode === 'readonly' && holdRead ? holdRead(finish) : finish())
            return r
          },
          put(row: Row, key: string) {
            assert.equal(mode, 'readwrite')
            assert.equal(row.moveId, key)
            if (abortClaim && row.importClaimed) { tx.abortClaim = true; return { result: key } }
            if (row.result) beforeCleanup?.()
            packages.set(key, { ...row })
            return { result: key }
          },
          delete(key: string) {
            assert.equal(mode, 'readwrite')
            beforeCleanup?.()
            packages.delete(key)
            return { result: undefined }
          },
        })
        return tx
      },
    }
    queueMicrotask(() => readFault === 'blocked' ? req.onblocked() : req.onsuccess())
    return req
  },
} })

type Log = string[]
/** 记一笔账的假 deps：每个动作按调用顺序进 log；behave 控制哪一步失败 / 卡住 */
function deps(log: Log, behave: {
  host?: string
  target?: MoveDeps['target']
  exportFails?: boolean
  switchFails?: boolean
  empty?: boolean
  uploadFails?: boolean
  importFails?: unknown
  /** 卡在 core.status（模拟「页面在这时候被换掉」） */
  hangStatus?: () => Promise<boolean>
  fileId?: string
} = {}) {
  let host = behave.host ?? 'source'
  const d: MoveDeps = {
    target: behave.target ?? { k: 'join', host_id: 'dest' },
    currentHostId: () => host,
    exportOld: async () => { log.push('export'); if (behave.exportFails) throw new Error('disk_full'); return { url: '/v1/exports/exp_1', name: 'Familiar-20261216-0126.zip' } },
    download: async (_u, name) => { log.push('download'); return zip() },
    switchTo: async () => { log.push('switch'); if (behave.switchFails) throw new Error('claim_timeout'); host = d.target!.host_id! },
    isEmpty: async () => {
      log.push('status')
      if (behave.hangStatus) return behave.hangStatus()
      return behave.empty !== false
    },
    upload: async (_f, o) => { log.push('upload'); if (behave.uploadFails) throw new Error('upload_failed'); o.onUploadId('up_1'); return behave.fileId ?? 'file_1' },
    importZip: async (id) => { log.push('import:' + id); if (behave.importFails) throw behave.importFails },
  }
  return d
}
/** 每一轮都从干净状态起：上一轮的结果 / 暂存不许渗进这一轮 */
function fresh() { dropStaged(); resetCarry() }
const tick = () => new Promise((r) => setTimeout(r, 0))

// ---- ① 阶段与结果跨挂载 ----

test('阶段落在模块 store 里：页面重挂载后从这里读到的就是「正在检查新电脑是否为空…」', async () => {
  fresh()
  const log: Log = []
  let release!: (v: boolean) => void
  const held = new Promise<boolean>((r) => { release = r })
  const seen: string[] = []
  const un = subscribeCarry(() => seen.push(String(carryState().step)))
  const p = runCarry(deps(log, { hangStatus: () => held }))
  while (!log.includes('status')) await tick()
  // 这一刻正是「换 Core → 新会话 → 这一页被整段重挂」的时刻：组件 state 全丢，但 store 里阶段还在
  assert.equal(carryState().running, true)
  assert.equal(carryState().step, 'status')
  assert.equal(moveStepText(carryState().step!), '正在检查新电脑是否为空…')
  assert.ok(seen.includes('status'), '订阅者（页面）能收到 stage 变化')
  un()
  release(true)
  const r = await p
  assert.deepEqual(r, { k: 'done' })
  assert.equal(carryState().running, false)
  assert.deepEqual(carryState().result, { k: 'done' }, '结果也落在 store：重挂载后的页面读得到')
  assert.equal(moveDoneText(carryState().result!), '记忆与聊天已经搬到新电脑。手机上停在设备页的话，重新扫一次码。')
})

test('重挂载那一刻不会并跑第二轮：有一轮在跑，resumeCarry 什么都不做', async () => {
  fresh()
  const log: Log = []
  let release!: (v: boolean) => void
  const held = new Promise<boolean>((r) => { release = r })
  const p = runCarry(deps(log, { hangStatus: () => held }))
  while (!log.includes('status')) await tick()
  const log2: Log = []
  assert.equal(await resumeCarry(deps(log2)), null, '不并跑')
  assert.deepEqual(log2, [], '一次请求都没多发')
  release(true)
  await p
})

test('旧挂载死在半路（有暂存包、没结果）：重挂载后从「看新主机是不是空白库」接着走，不重新导出、不重新切主机', async () => {
  fresh()
  // 先用 runCarry 造出「旧挂载拿到了包、切过去了」的处境（store 里没有结果：那个 promise 已经跟页面一起没了）
  const log1: Log = []
  const r1 = await runCarry(deps(log1, { hangStatus: () => { throw new Error('page_gone') } }))
  assert.equal(r1.k, 'failed')
  assert.ok(staged()?.switched, '已经切过去了')
  interruptCarry() // 把 store 摆成「没有在跑、也没有结果」
  const log2: Log = []
  const resumed = await resumeCarry(deps(log2, { host: 'dest' }))
  assert.deepEqual(resumed, { k: 'done' })
  assert.deepEqual(log2, ['status', 'upload', 'import:file_1'], '从切主机之后接着走：不再 export / download / switch')
  assert.equal(staged(), null)
})

test('data.import 是写操作：已经试过一次就不自动再来，只落成一句「点重试」给人点', async () => {
  fresh()
  // 旧挂载：包传完了、import 也试过（失败），但结果没落进 store 就随页面一起没了
  const log1: Log = []
  const r1 = await runCarry(deps(log1, { importFails: new Error('timeout') }))
  assert.equal(r1.k === 'failed' && r1.step, 'import')
  assert.equal(carryState().importsTried, 1, '导入试过一次，记在 store 里')
  interruptCarry()
  const log2: Log = []
  const resumed = await resumeCarry(deps(log2))
  assert.equal(resumed?.k === 'failed' && resumed.step, 'import')
  assert.equal(log2.includes('import:file_1'), false, '没有自动再导一次')
  assert.ok(!log2.includes('upload'), '也没重传')
  assert.ok(importUnconfirmed(carryState().result?.k === 'failed' ? carryState().result.err : null), '落成「没等到结果」的可见态')
  assert.match(moveDoneText(carryState().result!), /没有等到结果/)
  // 人点了「重试搬数据」以后才允许再来一次（保留已观察到的次数，只认领下一次）
  const log3: Log = []
  assert.deepEqual(await runCarry(deps(log3, { host: 'dest' }), { retryMoveId: staged()!.moveId }), { k: 'done' })
  assert.deepEqual(log3, ['status', 'import:file_1'], '人点的重试：只补导入，不重传')
})

test('切主机还没标记完成就断了（整页刷新的常见样子）：resume 会再走一遍 switchTo 接着搬，不是从零开始', async () => {
  fresh()
  const log1: Log = []
  const r1 = await runCarry(deps(log1, { switchFails: true }))
  assert.equal(r1.k === 'failed' && r1.step, 'switch')
  assert.equal(staged()?.switched, false)
  interruptCarry()
  // 页面那边的 switchFromStore 是幂等的（已经连着的就是目标主机就什么都不做），所以这里每一次都会再叫一遍
  const log2: Log = []
  assert.deepEqual(await resumeCarry(deps(log2)), { k: 'done' })
  assert.deepEqual(log2, ['switch', 'status', 'upload', 'import:file_1'], '从切主机那一步接着走，不重新导出')
  assert.equal(staged(), null)
})

// ---- 跨整页刷新（切到新装的 local 核：客户端 hello_ok.reset → location.reload）----

const dir = mkdtempSync(join(tmpdir(), 'carry-documents-'))
after(() => rmSync(dir, { recursive: true, force: true }))
const entry = join(dir, 'ownMachine.mjs')
const loadDocument = (name: string): Promise<typeof import('../src/lib/ownMachine')> =>
  import(pathToFileURL(entry).href + '?' + name)
const build = spawnSync(process.execPath, [resolve('node_modules/rolldown/bin/cli.mjs'), 'src/lib/ownMachine.ts',
  '--file', entry, '--platform', 'node', '--format', 'esm', '--inlineDynamicImports', '--module-types', '.css=empty'], { encoding: 'utf8' })
assert.equal(build.status, 0, build.stderr)

test('两个标签各自暂存，同名文件在新文档按本轮 ID 恢复，导入标记写不进就停在上传后', async () => {
  await dropStaged(); resetCarry()
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage')!
  const storage = sessionStorage
  const stageKey = 'pam.carry.staged', runKey = 'pam.carry.run'
  try {
    const tabA = await loadDocument('a')
    const tabB = await loadDocument('b')
    const target = { k: 'session', url: 'https://a.example', host_id: 'a' } as const
    const interrupted = (to: MoveDeps['target']) => deps([], { target: to, hangStatus: async () => { throw new Error('page_gone') } })
    const a = await tabA.runCarry(interrupted(target))
    assert.equal(a.k === 'failed' && a.step, 'status')
    tabA.interruptCarry()
    const metaA = storage.getItem(stageKey)!, runA = storage.getItem(runKey)!
    const idA = JSON.parse(metaA).moveId
    assert.ok(idA && idA !== 'current')
    assert.equal(JSON.parse(runA).moveId, idA)
    storage.removeItem(stageKey); storage.removeItem(runKey)
    const other = interrupted({ k: 'session', url: 'https://b.example', host_id: 'b' })
    other.download = async (_, name) => new File(['B'], name)
    const b = await tabB.runCarry(other)
    assert.equal(b.k === 'failed' && b.step, 'status')
    const idB = JSON.parse(storage.getItem(stageKey)!).moveId
    assert.ok(idB && idB !== idA)
    assert.equal(await packages.get(idB)!.zip.text(), 'B')
    assert.deepEqual([...new Uint8Array(await packages.get(idA)!.zip.arrayBuffer())], [1, 2, 3])

    storage.setItem(stageKey, metaA); storage.setItem(runKey, runA)
    const restored = await loadDocument('a-reloaded')
    assert.equal(restored.staged(), null)
    assert.equal(restored.carryState().target, null)
    await restored.hydrateCarry()
    assert.deepEqual(restored.carryState().target, target)
    assert.equal(restored.staged()?.moveId, idA)
    assert.equal(restored.staged()?.zip.name, 'Familiar-20261216-0126.zip')
    assert.notStrictEqual(restored.staged()?.zip, tabA.staged()?.zip)
    const log: Log = []
    const d = deps(log, { host: 'a', target })
    const upload = d.upload
    d.upload = async (file, opts) => {
      assert.deepEqual([...new Uint8Array(await file.arrayBuffer())], [1, 2, 3])
      return upload(file, opts)
    }
    let denied = 0
    Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
      getItem: (key: string) => storage.getItem(key),
      removeItem: (key: string) => storage.removeItem(key),
      setItem(key: string, value: string) {
        if (key === runKey && JSON.parse(value).importsTried > 0) {
          denied++
          if (denied === 2) return // 第二次模拟 setItem 正常返回，实际仍是旧值。
          throw new DOMException('Storage quota exceeded', 'QuotaExceededError')
        }
        storage.setItem(key, value)
      },
    } })
    const failed = await restored.resumeCarry(d)
    assert.equal(failed?.k === 'failed' && failed.step, 'import')
    assert.equal(denied, 1)
    assert.deepEqual(log, ['status', 'upload'], '导入标记没有落盘，绝不发导入请求')
    assert.equal(restored.carryState().importsTried, 0)
    assert.equal(restored.staged()?.fileId, 'file_1')
    assert.equal(JSON.parse(storage.getItem(runKey)!).importsTried, 0)
    assert.equal(await restored.resumeCarry(d), null)
    const ignored = await restored.runCarry(d, { retryMoveId: idA })
    assert.equal(ignored.k === 'failed' && ignored.step, 'import')
    assert.equal(denied, 2)
    assert.deepEqual(log, ['status', 'upload', 'status'], '读回的尝试标记不对，同样不能发导入请求')
    assert.equal(restored.carryState().importsTried, 0)
    Object.defineProperty(globalThis, 'sessionStorage', descriptor)
    const send = d.importZip
    d.importZip = async (id) => {
      const marker = JSON.parse(storage.getItem(runKey)!)
      assert.equal(marker.moveId, idA)
      assert.equal(marker.importsTried, 1)
      const duringImport = await loadDocument('a-importing')
      await duringImport.hydrateCarry()
      const retryLog: Log = []
      const stopped = await duringImport.resumeCarry(deps(retryLog))
      assert.ok(stopped?.k === 'failed' && duringImport.importUnconfirmed(stopped.err))
      assert.deepEqual(retryLog, [])
      return send(id)
    }
    assert.deepEqual(await restored.runCarry(d, { retryMoveId: idA }), { k: 'done' })
    assert.deepEqual(log, ['status', 'upload', 'status', 'status', 'import:file_1'])
    assert.deepEqual(packages.get(idA), { moveId: idA, sourceHostId: 'source', targetHostId: 'a', importsTried: 1, importClaimed: false, result: 'done' })
    assert.equal(await packages.get(idB)!.zip.text(), 'B')
    storage.setItem(runKey, JSON.stringify({ ...JSON.parse(runA), result: { k: 'failed', step: 'upload' }, detail: '上传失败' }))
    storage.setItem(stageKey, JSON.stringify({ ...JSON.parse(metaA), moveId: idB }))
    const mismatched = await loadDocument('mismatched')
    await mismatched.hydrateCarry()
    const unexpected: Log = []
    const lost = await mismatched.resumeCarry(deps(unexpected))
    assert.ok(lost?.k === 'failed' && mismatched.packLost(lost.err))
    assert.equal(mismatched.staged(), null)
    assert.deepEqual(unexpected, [])
    assert.equal(await packages.get(idB)!.zip.text(), 'B')
    await tabB.dropStaged()
  } finally {
    Object.defineProperty(globalThis, 'sessionStorage', descriptor)
    storage.removeItem(stageKey); storage.removeItem(runKey)
  }
})

test('上传时复制标签，两个文档各自读到零次尝试，只有共享事务的认领方能发起导入并清包', async () => {
  fresh()
  await runCarry(deps([], { uploadFails: true }))
  interruptCarry()
  const id = staged()!.moveId
  const store = sessionStorage
  const saved = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage')!
  const current = new AsyncLocalStorage<Map<string, string>>()
  const clone = () => new Map(['pam.carry.run', 'pam.carry.staged'].map(k => [k, store.getItem(k)!]))
  const a = clone(), b = clone()
  const sent: string[] = []
  const run = async (name: string) => {
    const tab = await loadDocument(name)
    await tab.hydrateCarry()
    assert.equal(tab.carryState().importsTried, 0)
    const d = deps([], { host: 'dest' })
    d.importZip = async () => {
      assert.equal(packages.get(id)?.importClaimed, true)
      sent.push(name)
      await tick()
      assert.ok(packages.has(id), '另一标签不能清理正在导入的包')
    }
    return { tab, d }
  }
  try {
    Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
      getItem: (k: string) => current.getStore()!.get(k) ?? null,
      setItem: (k: string, v: string) => current.getStore()!.set(k, v),
      removeItem: (k: string) => current.getStore()!.delete(k),
    } })
    const left = await current.run(a, () => run('copy-left'))
    const right = await current.run(b, () => run('copy-right'))
    const results = await Promise.all([
      current.run(a, () => left.tab.resumeCarry(left.d)),
      current.run(b, () => right.tab.resumeCarry(right.d)),
    ])
    assert.equal(sent.length, 1)
    assert.equal(results.filter(r => r?.k === 'done').length, 1)
    assert.equal(results.filter(r => r?.k === 'failed' && importUnconfirmed(r.err)).length, 1)
    assert.deepEqual(packages.get(id), { moveId: id, sourceHostId: 'source', targetHostId: 'dest', importsTried: 1, importClaimed: false, result: 'done' })
    const follower = await loadDocument('after-completion')
    await current.run(a.has('pam.carry.staged') ? a : b, () => follower.hydrateCarry())
    assert.deepEqual(follower.carryState().result, { k: 'done' })
    assert.equal(follower.staged(), null)
    assert.equal([a, b].filter(m => !m.has('pam.carry.staged')).length, 1)
  } finally { Object.defineProperty(globalThis, 'sessionStorage', saved) }
})

test('挂载时的读晚于新导出，旧包和旧目标不能覆盖新一轮', async () => {
  fresh()
  await runCarry(deps([], { switchFails: true }))
  const oldId = staged()!.moveId
  const tab = await loadDocument('late')
  let finish!: () => void
  const waiting = new Promise<void>(resolve => { holdRead = read => { finish = read; resolve() } })
  const reading = tab.hydrateCarry()
  await waiting
  holdRead = null
  const target = { k: 'join', host_id: 'new' } as const
  const d = deps([], { target })
  let release!: (v: boolean) => void
  const held = new Promise<boolean>(resolve => { release = resolve })
  d.isEmpty = () => held
  const running = tab.runCarry(d)
  await tick()
  const newId = tab.staged()!.moveId
  finish()
  assert.equal(await reading, false)
  assert.equal(tab.carryState().running, true)
  assert.deepEqual(tab.carryState().target, target)
  assert.notEqual(newId, oldId)
  assert.equal(tab.staged()?.moveId, newId)
  release(true)
  assert.deepEqual(await running, { k: 'done' })
  assert.equal(packages.has(oldId), true)
})

for (const fault of ['abort', 'blocked', 'throw'] as const) test('读取 ' + fault + ' 保留恢复信息和已发送标记，重读不会自动重放', async () => {
  fresh()
  await runCarry(deps([], { importFails: coreErr('timeout') }))
  interruptCarry()
  const meta = sessionStorage.getItem('pam.carry.staged')!
  const run = sessionStorage.getItem('pam.carry.run')!
  const tab = await loadDocument(fault)
  try {
    readFault = fault
    assert.equal(await tab.hydrateCarry(), false)
    const failure = tab.carryState().result
    assert.ok(failure?.k === 'failed' && carryReadFailed(failure.err))
    assert.equal(tab.carryState().importsTried, 1)
    assert.equal(tab.carryState().move?.moveId, JSON.parse(meta).moveId)
    assert.match(tab.carryState().detail!, /没有等到结果/)
    assert.equal(sessionStorage.getItem('pam.carry.staged'), meta)
    assert.equal(sessionStorage.getItem('pam.carry.run'), run)
  } finally { readFault = null }
  assert.equal(await tab.hydrateCarry(), true)
  assert.equal(tab.staged()?.moveId, JSON.parse(meta).moveId)
  const log: Log = []
  const r = await tab.resumeCarry(deps(log, { host: 'dest' }))
  assert.ok(r?.k === 'failed' && importUnconfirmed(r.err))
  assert.deepEqual(log, [])
})

test('确认 get 返回 undefined 才报丢包', async () => {
  fresh()
  await runCarry(deps([], { uploadFails: true }))
  packages.delete(staged()!.moveId)
  const tab = await loadDocument('no-row')
  assert.equal(await tab.hydrateCarry(), true)
  const r = await tab.resumeCarry(deps([]))
  assert.ok(r?.k === 'failed' && packLost(r.err))
})

test('认领写入请求成功但事务回滚，不发送导入，人工重试仍能认领', async () => {
  fresh()
  const log: Log = []
  const d = deps(log)
  try {
    abortClaim = true
    const r = await runCarry(d)
    assert.equal(r.k === 'failed' && r.step, 'import')
    assert.match(moveDoneText(r), /没能保存搬家进度/)
    assert.deepEqual(log, ['export', 'download', 'switch', 'status', 'upload'])
    assert.equal(packages.get(staged()!.moveId)?.importClaimed, false)
    assert.equal(carryState().importsTried, 0)
  } finally { abortClaim = false }
  assert.deepEqual(await runCarry(d, { retryMoveId: staged()!.moveId }), { k: 'done' })
  assert.deepEqual(log.slice(5), ['status', 'import:file_1'])
})

test('服务端完成后本标签终态写入失败，重载时从共享结果恢复，不重发也不报丢包', async () => {
  fresh()
  const storage = sessionStorage
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage')!
  const d = deps([])
  let reloaded = false
  d.reload = () => {
    const run = JSON.parse(storage.getItem('pam.carry.run')!)
    assert.equal(run.result, null)
    assert.equal(run.importsTried, 1)
    assert.equal(packages.get(run.moveId)?.result, 'done')
    assert.equal(packages.get(run.moveId)?.zip, undefined)
    reloaded = true
  }
  try {
    Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
      getItem: (k: string) => storage.getItem(k), removeItem: (k: string) => storage.removeItem(k),
      setItem(k: string, v: string) { if (JSON.parse(v).result?.k !== 'done') storage.setItem(k, v) },
    } })
    assert.deepEqual(await runCarry(d), { k: 'done' })
    assert.equal(reloaded, true)
  } finally { Object.defineProperty(globalThis, 'sessionStorage', descriptor) }
  const restored = await loadDocument('saved-shared-result')
  await restored.hydrateCarry()
  assert.deepEqual(restored.carryState().result, { k: 'done' })
  assert.equal(await restored.resumeCarry(deps([])), null)
})

test('data.replaced 不能在导入和清包期间刷新，持久化终态后只重载一次', async () => {
  fresh()
  const log: Log = []
  const d = deps([])
  const event = () => reloadOnReplaced({ type: 'event', event: 'data.replaced' }, () => log.push('early'))
  const result = () => JSON.parse(sessionStorage.getItem('pam.carry.run')!).result?.k
  d.importZip = async () => { log.push('import'); event() }
  beforeCleanup = () => { log.push('clean:' + result()); event() }
  d.reload = () => { log.push('reload:' + result()); assert.equal(sessionStorage.getItem('pam.carry.staged'), null) }
  try {
    assert.deepEqual(await runCarry(d), { k: 'done' })
    assert.deepEqual(log, ['import', 'clean:done', 'reload:done'])
    assert.equal(event(), true, '离开发起端流程后，其他端的恢复仍能刷新本页')
  } finally { beforeCleanup = null }
})

test('续传库把回调异常折成 failed 时，仍报告本机进度保存失败', async () => {
  fresh()
  const storage = sessionStorage
  const saved = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage')!
  const log: Log = []
  const d = deps(log)
  d.upload = async (_, opts) => {
    try { opts.onUploadId('u1') } catch { throw new Error('upload_failed') }
    return 'file'
  }
  try {
    Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
      getItem: (k: string) => storage.getItem(k), removeItem: (k: string) => storage.removeItem(k),
      setItem(k: string, v: string) { if (!JSON.parse(v).uploadId) storage.setItem(k, v) },
    } })
    const r = await runCarry(d)
    assert.equal(r.k === 'failed' && r.step, 'upload')
    assert.match(moveDoneText(r), /没能保存搬家进度/)
    assert.equal(log.some(s => s.startsWith('import:')), false)
  } finally { Object.defineProperty(globalThis, 'sessionStorage', saved) }
})

test('状态与失败结果落进 sessionStorage：整页刷新以后新文档读到的就是它们（不靠组件 state）', async () => {
  fresh()
  const log: Log = []
  const r = await runCarry(deps(log, { uploadFails: true }), { reasonOf: () => '上传失败' })
  assert.equal(r.k === 'failed' && r.step, 'upload')
  const raw = sessionStorage.getItem('pam.carry.run')
  assert.ok(raw, '这一轮落盘了')
  const got = JSON.parse(raw!)
  assert.equal(got.result.k, 'failed')
  assert.equal(got.result.step, 'upload')
  assert.equal(got.detail, '上传失败')
  assert.equal(got.step, null, '不是「正在跑」的样子：刷新以后没有那一轮了')
  // 暂存的包与运行状态必须指向同一轮。
  const meta = JSON.parse(sessionStorage.getItem('pam.carry.staged')!)
  assert.ok(meta.moveId && meta.moveId !== 'current')
  assert.equal(meta.moveId, got.moveId)
  assert.equal(packages.has(meta.moveId), true)
  assert.equal(meta.name, 'Familiar-20261216-0126.zip')
  assert.equal(meta.switched, true)
  assert.equal(meta.fileId, undefined, '还没传完就没有 fileId')
})

test('整页刷新把包弄丢了：明说「包没留下来、旧主机上的数据还在」，不静默', async () => {
  fresh()
  dropStaged() // 元数据 / 字节都没了（刷新时还没写进 IndexedDB 的样子）
  sessionStorage.setItem('pam.carry.run', JSON.stringify({ step: 'upload', result: null, detail: null, importsTried: 0, target: { k: 'session', url: 'http://127.0.0.1:23123' } }))
  await hydrateCarry() // 新文档挂载时的第一件事
  assert.equal(carryState().step, null, '刷新以后没有「正在跑」的那一轮')
  assert.deepEqual(carryState().target, { k: 'session', url: 'http://127.0.0.1:23123' }, '目标也捞回来了')
  const log: Log = []
  const r = await resumeCarry(deps(log))
  assert.equal(r?.k === 'failed' && r.step, 'upload')
  assert.ok(packLost(r.k === 'failed' ? r.err : null))
  assert.match(moveDoneText(r!), /包没能留下来/)
  assert.match(carryState().detail!, /原来电脑上的记忆和聊天都还在/)
  assert.deepEqual(log, [], '一个请求都不发：包没了就没什么可传的')
})

// ---- ② 失败落可见态 + 重试入口 ----

test('每个失败都落可见态：结束语 + 暂存还在才给「重试搬数据」', async () => {
  fresh()
  const log: Log = []
  const r = await runCarry(deps(log, { uploadFails: true }), { reasonOf: (e) => '上传失败：' + (e as Error).message })
  assert.equal(r.k === 'failed' && r.step, 'upload')
  assert.deepEqual(carryState().result, r, '结果在 store 里，不在组件里')
  assert.equal(carryState().detail, '上传失败：upload_failed', '原因折进「查看详情」')
  assert.match(moveDoneText(carryState().result!), /数据还在手上/)
  assert.equal(carryState().running, false)
  assert.ok(staged(), '暂存还在 —— 界面上「重试搬数据」的显示条件')
  // 重试：从断点接着来
  const log2: Log = []
  assert.deepEqual(await runCarry(deps(log2, { host: 'dest' }), { retryMoveId: staged()!.moveId }), { k: 'done' })
  assert.deepEqual(log2, ['status', 'upload', 'import:file_1'])
  assert.equal(staged(), null)
  assert.deepEqual(carryState().result, { k: 'done' })
})

test('失败原因每一句都能拿出人话（默认没有 reasonOf 也不许静默）', async () => {
  fresh()
  const log: Log = []
  const r = await runCarry(deps(log, { exportFails: true }))
  assert.equal(r.k === 'failed' && r.step, 'export')
  assert.equal(carryState().detail, null, '没有 reasonOf 时正文那句已经说清数据在哪')
  assert.equal(moveDoneText(r), '没能拿到这台电脑的数据包，这次没有切换，什么都没动。')
})

// ---- ③ 非空目标机：显式「没覆盖」 ----

test('新主机不是空白库：显式说「没覆盖」，不上传不导入，也不给重试', async () => {
  fresh()
  const log: Log = []
  const r = await runCarry(deps(log, { empty: false }))
  assert.deepEqual(r, { k: 'not_empty' })
  assert.deepEqual(log, ['export', 'download', 'switch', 'status'])
  assert.equal(moveDoneText(r), '新电脑上已经有数据，这次没有覆盖它，先留着它自己的。')
  assert.equal(staged(), null, '不覆盖 → 包也不留 → 没有「重试搬数据」')
  assert.deepEqual(carryState().result, r, '重挂载后这一句还在')
})

test('data.import 回 verify_required（目标机其实非空）= 不覆写：同一条「没覆盖」，不留重试入口', async () => {
  fresh()
  const log: Log = []
  const r = await runCarry(deps(log, { importFails: coreErr('verify_required') }), { reasonOf: () => '验证没通过，再试一次。' })
  assert.deepEqual(r, { k: 'not_empty' }, '不是「失败」，是「不覆盖」')
  assert.equal(moveDoneText(r), '新电脑上已经有数据，这次没有覆盖它，先留着它自己的。')
  assert.equal(staged(), null, '同一句拒掉第二次也不会有结果，包不用留')
  assert.equal(carryState().detail, null, '不把「验证没通过」这种误导原因挂出来')
  assert.ok(verifyRequired(coreErr('verify_required')))
  assert.equal(verifyRequired(new Error('offline')), false)
})

// ---- 目标描述：重挂载后重建 switchTo 的唯一依据 ----

test('store 记录目标身份，不保存一次性登录凭据', async () => {
  fresh()
  const target = { k: 'adopt', host_id: 'mmg42klgyqzwneis', core_pub: 'pub' } as const
  await runCarry(deps([], { target, switchFails: true }))
  assert.deepEqual(carryState().target, target)
  assert.deepEqual(carryState().move, { sourceHostId: 'source', targetHostId: target.host_id, moveId: staged()!.moveId })
  assert.equal(JSON.stringify(carryState().target).includes('claim'), false)
  await dropStaged()
  resetCarry()
})

// ---- ④ 页面接线（OwnMachine.tsx）----

test('页面：搬家的阶段 / 结果从模块 store 读（useSyncExternalStore），不在组件 state 里', () => {
  const s = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
  assert.ok(s.includes('useSyncExternalStore(subscribeCarry, carryState, carryState)'), '订阅模块 store')
  assert.ok(s.includes('runCarry(deps('), '换主机 / 重试都走 runCarry')
  assert.ok(s.includes('if (await hydrateCarry()) await resumeCarry(deps(switchFromStore)'), '挂载时先捞回现场，再接着上一轮没跑完的那一段')
  assert.ok(s.includes('const switchFromStore'), '重挂载 / 整页刷新后重建 switchTo')
  assert.ok(s.includes('if (live) return'), '已经连着的就是目标主机就不再 adopt 一次（幂等）')
  assert.ok(!/useState<MoveStep \| null>/.test(s), '阶段不再是组件 state')
  assert.ok(!s.includes('setMoveMsg') && !s.includes('setMoveFailed'), '结果不再是组件 state')
  assert.ok(s.includes("t('重试搬数据')"), '重试入口保留')
  assert.ok(s.includes('{move.step && <p className="t-caption" role="status">{moveStepText(move.step)}</p>}'), '正在哪一步可见')
  assert.ok(s.includes("{move.result && <p className={move.result.k === 'failed' ? 't-caption om-bad' : 't-caption dev-muted'} role=\"status\">{moveDoneText(move.result)}</p>}"), '结束语（含「没覆盖」）一直可见')
  assert.ok(s.includes('{move.detail && move.result && move.detail !== moveDoneText(move.result) && <FailDetails detail={move.detail} />}'), '仅不重复的失败原因折进查看详情')
  const switchFlow = s.slice(s.indexOf('const switchAndCarry'), s.indexOf('const retryMove'))
  assert.doesNotMatch(switchFlow, /msg:.*moveDoneText|msg:.*carryState/, '搬家错误不再复制到接入区')
  assert.match(s, /const retryFromInput = carry && \(unsaved \|\| staged\(\)\?\.switched === false\).*paste\.trim\(\)/)
  assert.match(s, /if \(retryFromInput\) return attach\(current\.move\?\.moveId\)/, '暂存失败沿用输入框的链接或地址')
  assert.match(s, /const canRetry = [\s\S]*?staged\(\) \|\| retryFromInput[\s\S]*?canRetry && .*?void retryMove\(\)/)
})

test('放弃安装命令后改接另一台，旧命令和迟到的申请都不能在刷新后接管', async () => {
  const fetch = globalThis.fetch
  try {
    globalThis.fetch = async () => Response.json({ code: 'J-000000ab', expires_in: 600 })
    await requestJoin()
    assert.equal(resumeJoin()?.j.code, 'J-000000ab')
    cancelJoin()
    assert.equal(resumeJoin(), null)
    const pending = new AbortController()
    const late = requestJoin(undefined, pending.signal)
    pending.abort()
    cancelJoin()
    await assert.rejects(late, { name: 'AbortError' })
    assert.equal(resumeJoin(), null)
    const page = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
    assert.match(page, /const attach = async[\s\S]*?ac\.current\?\.abort\(\); cancelJoin\(\)[\s\S]*?await loginCandidate/)
  } finally { globalThis.fetch = fetch }
})

test('页面：切完新主机必须等它真握上再往下走（修前 attach 不等 → core.status 在新 socket 上被拒 → 零上传）', () => {
  const s = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
  const attach = s.slice(s.indexOf('const attach = async'), s.indexOf('const idle ='))
  assert.match(attach, /await loginCandidate\(.*a.signal, expected\)[\s\S]*expected && host !== expected[\s\S]*await joinWithLink\(link,[^\n]*stillWanted:[^\n]+[\s\S]*if \(a.signal.aborted\) throw[\s\S]*await persistSession\(s, [\s\S]*await useNewSession\(s, host\)/, '配对或直连提交前可取消，写入确认后才发布连接')
  assert.doesNotMatch(attach, /c\.adopt\(|saveCustomEntry\(/, '不重复采用会话或分开写入口')
  const reader = s.slice(s.indexOf('const waitForReader'), s.indexOf('const reasonOf'))
  assert.match(reader, /c\.session.host_id === target.host_id/)
  assert.match(reader, /setTimeout\(\(\) => end\(new CoreError\('timeout'\)\)/, 'reader 超时必须拒绝，不能继续迁移')
  assert.match(reader, /if \(err\) reject\(err\)/)
  const wait = s.slice(s.indexOf('const wait = async'), s.indexOf('// 复制命令后刷新了页面'))
  assert.match(wait, /await adopt\(w.host_id, w.pubkey, undefined, \{ signal: a.signal \}\)[\s\S]*await useNewSession\(await loadSession\(\), w.host_id\)/, '只在提交前接受取消，已交接的迁移不受重挂载影响')
  assert.doesNotMatch(reader, /a\.signal|ac\.current/)
  assert.match(wait, /w.status === 'ready'[\s\S]*setPhase\(\{ k: 'connecting' \}\)[\s\S]*await adopt\([\s\S]*await switchAndCarry\(/)
  assert.doesNotMatch(s, /installCommand\(phase\.j\.code\)/, '渲染与复制只读进入等待时已生成的命令')
  assert.ok(wait.includes("const target: CarryTarget = { k: 'adopt', host_id: w.host_id, core_pub: w.pubkey }"), '首装的目标记进 store，重挂载后能重建')
})

test('页面：只切主机（没勾自动搬数据）也走同一份 store 的那一行状态', () => {
  const s = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
  assert.ok(s.includes("setCarryStep('switch')"), '「正在切换到新的 Agent Computer…」借用 store')
  assert.ok(s.includes('finally { setCarryStep(null) }'), '成功失败都把那一行收掉')
  const steps: MoveStep[] = ['export', 'download', 'switch', 'status', 'upload', 'import']
  const results: MoveResult[] = [{ k: 'done' }, { k: 'not_empty' }, { k: 'failed', step: 'import', err: new Error('x') }]
  for (const st of steps) assert.ok(moveStepText(st).length > 0)
  for (const r of results) assert.ok(moveDoneText(r).length > 0)
})
