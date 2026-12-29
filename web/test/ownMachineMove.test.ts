// 干什么：Agent Computer 状态模型 + 后台自动搬数据的死顺序（lib/ownMachine.ts 的 runnerOf / runCarry）：
//   ① 状态卡把「这台电脑」「外部 Agent Computer · 在线 / 离线 / 网络错误」分清楚（合盖 / 关机 ≠ 网络错）；
//   ② 搬数据必须旧主机 data.export → 取包 → 切新主机 → core.status.is_empty → 分块上传 → data.import({file_id, confirm:true})，
//      新主机 hello_ok 握通前绝不碰新主机；非空保留新机数据；失败零损伤留暂存，一键重试从断点接着来（已传的块 / 已被消费的文件重新上传）。
// 怎么跑（web/ 下）：bash test/run_all.sh ownMachineMove
// 需要：web/node_modules；假 deps 记账，不连 Core、不连中继。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CurrentHost } from '../src/pages/OwnMachine'
import { carryState, configPrompt, dropStaged, hydrateCarry, moveDoneText, moveStepText, packUnsaved, resetCarry, runCarry, runnerHost, runnerOf, runnerSub, runnerTitle, setCarryStep, staged, type MoveDeps, type MoveStep, type Readiness } from '../src/lib/ownMachine'

const ENTRY = { url: 'https://relay.example/h/mmg42klgyqzwneis', host_id: 'mmg42klgyqzwneis', saved_at: 1 }

// ---- 运行主机状态卡 ----

const healthy: Readiness = { online: 'ok', connected: 'ok', models: 'ok', computer: 'ok' }
function checkedCard(url: string, ready: Readiness | null, name = 'daheng', online = true, modelError = false) {
  const runner = runnerOf({ ...ENTRY, url }, { state: ready?.connected === 'ok' ? 'connected' : 'idle' }, online, { url, name })
  return renderToStaticMarkup(createElement(CurrentHost, { runner, checks: {
    url, ready, modelError, reconnect() {}, retryModels() {}, retryBrowser() {},
  } }))
}

test('回环转发不能当作地址或名称，四项通过只显示一句状态', () => {
  for (const url of ['http://127.0.0.1:18942', 'http://127.0.0.8:28942', 'http://LOCALHOST:18942', 'http://[::1]:18942',
    'http://localhost:18942/h/' + ENTRY.host_id, 'http://[::ffff:127.0.0.1]:18942', 'http://0.0.0.0:18942']) {
    assert.equal(runnerHost(url), '')
    for (const name of ['daheng', '']) {
      const html = checkedCard(url, healthy, name)
      assert.ok(html.includes(name || 'Agent Computer'))
      assert.equal(html.match(/已连接，模型和浏览器均可用/g)?.length, 1)
      assert.doesNotMatch(html, /地址|127\.|localhost|::1|18942|28942|正常|mdl-mark|✓|<button/i)
    }
  }
})

test('局域网、域名和 Tailscale 只展示一次主机与端口，不显示凭据、路径或参数', () => {
  for (const host of ['192.168.1.5:18810', 'agent.example', '127.office.example:18810', '100.80.3.2:18942', 'agent.tailnet.ts.net']) {
    const url = 'https://user:password@' + host + '/h/' + ENTRY.host_id + '?private=1'
    const card = checkedCard(url, healthy)
    assert.ok(card.includes('地址 ' + host))
    assert.doesNotMatch(card, /https:|password|private=|mmg42klgyqzwneis/)
    assert.equal(checkedCard(url, healthy, '').split(host).length, 2)
  }
})

test('断线只报连接问题，浏览器与模型分别给出可执行的恢复操作', () => {
  const uri = 'http://localhost:18942'
  const down = { ...healthy, online: 'unknown', connected: 'bad', models: 'unknown', computer: 'unknown' } as const
  for (const network of [false, true]) {
    const html = checkedCard(uri, down, 'daheng', network)
    assert.match(html, network ? /确认它已开机并联网/ : /这台设备未联网/)
    assert.match(html, />重新连接<\/button>/)
    assert.doesNotMatch(html, /模型|浏览器|正常|已连接/)
  }
  const browser = checkedCard(uri, { ...healthy, computer: 'bad' })
  assert.match(browser, /浏览器未通过启动检查.*>重新检查<\/button>/)
  assert.doesNotMatch(browser, /模型|正常|均可用/)
  const both = checkedCard(uri, { ...healthy, computer: 'unknown', models: 'unknown' })
  assert.match(both, /模型尚未验证.*>查看并恢复<\/button>/)
  assert.match(both, /暂时无法确认浏览器状态.*>重新检查<\/button>/)
  const failed = checkedCard(uri, { ...healthy, models: 'unknown' }, 'daheng', true, true)
  assert.match(failed, /未能读取模型状态.*>重试<\/button>/)
  assert.doesNotMatch(failed, /浏览器|正常|均可用/)
  assert.match(checkedCard(uri, null), /检查中…/)
  const checking = checkedCard(uri, { ...healthy, computer: 'run' })
  assert.match(checking, /检查中…/)
  assert.doesNotMatch(checking, /均可用|重新检查|暂时无法确认/)
})

test('当前 Agent Computer 卡把名称和状态分两行，本机保留合盖说明', () => {
  const card = (runner: ReturnType<typeof runnerOf>) => renderToStaticMarkup(createElement(CurrentHost, { runner }))
  const connected = { state: 'connected' }
  const url = 'http://127.0.0.1:18820'
  for (const address of [url, ENTRY.url]) {
    const html = card(runnerOf(null, connected, true, { url: address, name: 'daheng' }))
    assert.match(html, /class="t-body">daheng<\/span><span class="t-caption dev-sub">在线<\/span>/)
    assert.doesNotMatch(html, /当前 Agent Computer|外部 Agent Computer/)
  }
  assert.match(card(runnerOf(null, connected, true, { url, solo: true })), />这台电脑<\/span><span class="t-caption dev-sub">合盖或关机时手机暂停</)
  for (const [online, status] of [[true, '离线'], [false, '网络错误']] as const) {
    const html = card(runnerOf(ENTRY, { state: 'idle' }, online))
    assert.ok(html.includes(`>relay.example</span><span class="t-caption dev-sub">${status}</span>`), html)
    assert.ok(!html.includes(ENTRY.host_id))
  }
})

test('运行主机：没存入口或回环隧道都不能证明本机，优先使用 Core 的主机名', () => {
  const conn = { state: 'connected' }
  assert.notEqual(runnerTitle(runnerOf(null, conn)), '这台电脑')
  for (const url of ['http://127.0.0.1:18810', 'https://familiar.yoliyoli.uk']) {
    const r = runnerOf(null, conn, true, { url, name: 'daheng' })
    assert.equal(runnerTitle(r), url.startsWith('http://127.') ? '当前 Agent Computer' : '外部 Agent Computer')
    assert.equal(runnerSub(r), 'daheng · 在线')
  }
  const local = runnerOf(null, conn, true, { url: 'http://127.0.0.1:18820', solo: true })
  assert.equal(runnerTitle(local), '这台电脑')
  assert.match(runnerSub(local), /合盖或关机时手机暂停/)
})

test('运行主机：外部主机握上了 = 在线，称呼只说域名', () => {
  const r = runnerOf(ENTRY, { state: 'connected' })
  assert.deepEqual(r, { k: 'external', url: ENTRY.url, state: 'online' })
  assert.equal(runnerTitle(r), '外部 Agent Computer')
  assert.equal(runnerSub(r), 'relay.example · 在线')
  assert.equal(runnerHost('http://192.168.1.5:18810'), '192.168.1.5:18810')
})

test('运行主机：没握上分两档——那台电脑自己不在（合盖 / 关机）与本机断网（网络错误）', () => {
  assert.equal(runnerOf(ENTRY, { state: 'reconnecting' }, true).k === 'external' && (runnerOf(ENTRY, { state: 'reconnecting' }, true) as any).state, 'offline')
  assert.match(runnerSub(runnerOf(ENTRY, { state: 'reconnecting' }, true)), /当前离线（合盖或关机时暂停）/)
  assert.equal((runnerOf(ENTRY, { state: 'idle' }, false) as any).state, 'neterr')
  assert.match(runnerSub(runnerOf(ENTRY, { state: 'idle' }, false)), /网络错误/)
  assert.equal((runnerOf(ENTRY, { state: 'local' }, false) as any).state, 'online', 'local 也算握上了（本机核）')
})

// ---- 后台自动搬数据 ----

type Log = string[]
const zip = () => new File([new Uint8Array([1, 2, 3])], 'Familiar-20261216-0126.zip', { type: 'application/zip' })

/** 只有升版才能改结构，有旧连接就阻塞。写请求返回键后事务仍可能回滚。 */
function installIdb(opts: { stores?: string[]; version?: number; failAdd?: boolean } = {}) {
  type DbState = { version: number; stores: Map<string, Map<string, unknown>> }
  const dbs = new Map<string, DbState>()
  if (opts.stores) dbs.set('pam-carry', { version: opts.version ?? 1, stores: new Map(opts.stores.map((name) => [name, new Map()])) })
  let connections = 0
  const seen = { deleted: 0, closed: 0, created: [] as string[], opens: [] as (number | undefined)[], added: [] as string[], removed: [] as string[] }
  const g = globalThis as any
  const prev = g.indexedDB
  g.indexedDB = {
    open(name: string, version?: number) {
      seen.opens.push(version)
      const req: any = {}
      queueMicrotask(() => {
        const existing = dbs.get(name)
        const next = version ?? existing?.version ?? 1
        if (existing && next < existing.version) { req.onerror(); return }
        const upgrade = !existing || next > existing.version
        if (upgrade && connections) { req.onblocked(); return }
        const entry: DbState = { version: next, stores: new Map(existing?.stores) }
        let upgrading = upgrade, aborted = false, closed = false
        req.transaction = { abort: () => { aborted = true } }
        const db: any = {
          version: next,
          objectStoreNames: { contains: (store: string) => entry.stores.has(store) },
          createObjectStore: (store: string) => {
            assert.ok(upgrading && !entry.stores.has(store))
            seen.created.push(store); entry.stores.set(store, new Map()); return {}
          },
          close: () => { if (!closed) { closed = true; connections--; seen.closed++ } },
          transaction: (storeName: string) => {
            if (!entry.stores.has(storeName)) throw new Error('NotFoundError: ' + storeName)
            const store = entry.stores.get(storeName)!
            const tx: any = {}
            tx.objectStore = () => ({
              add(value: unknown, key: string) {
                const r: any = {}
                queueMicrotask(() => {
                  r.result = key
                  if (opts.failAdd || store.has(key)) { tx.onabort(); return }
                  seen.added.push(key); store.set(key, value); tx.oncomplete()
                })
                return r
              },
              get(key: string) {
                const r: any = {}
                queueMicrotask(() => { r.result = store.get(key); r.onsuccess?.(); tx.oncomplete?.() })
                return r
              },
              put(value: unknown, key: string) {
                store.set(key, value)
                return { result: key }
              },
              delete(key: string) {
                const r: any = {}
                seen.removed.push(key); store.delete(key)
                return r
              },
            })
            return tx
          },
        }
        req.result = db
        if (upgrade) req.onupgradeneeded?.()
        if (aborted) { req.onerror(); return }
        upgrading = false
        dbs.set(name, entry)
        connections++
        req.onsuccess?.()
      })
      return req
    },
    deleteDatabase(name: string) {
      const req: any = {}
      queueMicrotask(() => { seen.deleted++; dbs.delete(name); req.onsuccess?.() })
      return req
    },
  }
  return {
    dbs, seen,
    restore() { if (prev === undefined) delete g.indexedDB; else g.indexedDB = prev },
  }
}
installIdb()

/** 记一笔账的假 deps：每个动作按调用顺序进 log；behave 控制哪一步失败 */
function deps(log: Log, behave: {
  exportFails?: boolean
  switchFails?: boolean
  statusFails?: boolean
  empty?: boolean
  uploadFails?: boolean
  importFails?: string
  /** 上传第一块后断线：下一次带 uploadId 接着传（onUploadId 的作用） */
  breakAfterFirstChunk?: boolean
  fileId?: string
} = {}) {
  const seen: { uploadIds: (string | undefined)[] } = { uploadIds: [] }
  let uploaded = 0, nextFile = 0
  let host = 'A'
  const files = new Set<string>()
  const d: MoveDeps = {
    target: { k: 'join', host_id: 'B' },
    currentHostId: () => host,
    exportOld: async () => { log.push('export'); if (behave.exportFails) throw new Error('disk_full'); return { url: '/v1/exports/exp_1', name: 'Familiar-20261216-0126.zip' } },
    download: async (url, name) => { log.push('download:' + url + ':' + name); return zip() },
    switchTo: async () => { log.push('switch'); if (behave.switchFails) throw new Error('claim_timeout'); host = 'B' },
    isEmpty: async () => { log.push('status'); if (behave.statusFails) throw new Error('timeout'); return behave.empty !== false },
    upload: async (_f, o) => {
      seen.uploadIds.push(o.uploadId)
      log.push('upload' + (o.uploadId ? ':' + o.uploadId : ''))
      if (behave.uploadFails) throw new Error('upload_failed')
      o.onUploadId('up_1')
      if (behave.breakAfterFirstChunk && uploaded++ === 0) throw new Error('upload_failed')
      const id = behave.fileId ?? 'file_' + ++nextFile
      files.add(id)
      return id
    },
    importZip: async (id) => {
      log.push('import:' + id)
      // Core 先 move + drop，再检查压缩包和空间。失效的 ID 不能凭空复活。
      if (!files.delete(id)) throw Object.assign(new Error('missing'), { code: 'not_found' })
      if (behave.importFails) throw Object.assign(new Error('import rejected'), { code: behave.importFails })
    },
  }
  return { d, seen }
}

test('顺序不可颠倒：导出 → 取包 → 切主机 → 读 is_empty → 上传 → 导入', async () => {
  dropStaged()
  const log: Log = []
  const { d } = deps(log)
  const r = await runCarry(d)
  assert.deepEqual(r, { k: 'done' })
  assert.deepEqual(log, ['export', 'download:/v1/exports/exp_1:Familiar-20261216-0126.zip', 'switch', 'status', 'upload', 'import:file_1'])
  assert.equal(staged(), null, '成功就清暂存')
})

test('切新主机失败：一个字节都没往新主机写，旧主机零损伤，暂存留着能重试', async () => {
  dropStaged()
  const log: Log = []
  const { d } = deps(log, { switchFails: true })
  const r = await runCarry(d)
  assert.equal(r.k, 'failed')
  assert.equal(r.k === 'failed' && r.step, 'switch')
  assert.deepEqual(log, ['export', 'download:/v1/exports/exp_1:Familiar-20261216-0126.zip', 'switch'])
  assert.ok(!log.some((x) => x.startsWith('status') || x.startsWith('upload') || x.startsWith('import')), '切主机没成功就不许读新主机、更不许写')
  assert.ok(staged(), '暂存包还在手上')
  assert.equal(staged()!.switched, false, '还没切过去')
  // 重试：不重头导出（旧主机那边已经拿到包了），只把切主机再走一遍，然后照死顺序往下
  const again: Log = []
  const ok = deps(again)
  assert.deepEqual(await runCarry(ok.d, { retryMoveId: staged()!.moveId }), { k: 'done' })
  assert.deepEqual(again, ['switch', 'status', 'upload', 'import:file_1'])
  assert.equal(staged(), null)
})

test('A 接 B 失败，关闭搬家接 C，再开启接空白 D，导入的只能是 C 的包', async () => {
  const exported: string[] = [], received: string[] = []
  let host = 'A'
  const connect = (to: string): MoveDeps => ({
    target: { k: 'join', host_id: to },
    currentHostId: () => host,
    async exportOld() { exported.push(host); return { url: '/export/' + host } },
    async download(url, name) { return new File([url], name) },
    async switchTo() { if (to === 'B') throw new Error('closed'); host = to },
    async isEmpty() { return true },
    async upload(file) { return file.text() },
    async importZip(file) { received.push(host + ':' + file) },
  })
  const failed = await runCarry(connect('B'))
  assert.equal(failed.k === 'failed' && failed.step, 'switch')
  const oldId = staged()!.moveId
  assert.deepEqual(carryState().move, { moveId: oldId, sourceHostId: 'A', targetHostId: 'B' })
  setCarryStep('switch')
  await connect('C').switchTo()
  setCarryStep(null)
  assert.equal(staged(), null)
  assert.equal(sessionStorage.getItem('pam.carry.staged'), null)
  assert.equal(carryState().move, null)
  assert.deepEqual(await runCarry(connect('D')), { k: 'done' })
  assert.notEqual(carryState().move?.moveId, oldId)
  assert.deepEqual(exported, ['A', 'C'])
  assert.deepEqual(received, ['D:/export/C'])
})

test('只有同一轮、同一来源和目标才能续接，重新点接上仍会重新导出', async () => {
  const log: string[] = []
  const { d } = deps(log, { switchFails: true })
  await runCarry(d)
  const retryMoveId = staged()!.moveId
  log.length = 0
  assert.equal((await runCarry(d, { retryMoveId: 'other' })).k, 'failed')
  assert.equal((await runCarry({ ...d, target: { k: 'join', host_id: 'D' } }, { retryMoveId })).k, 'failed')
  assert.equal((await runCarry({ ...d, currentHostId: () => 'C' }, { retryMoveId })).k, 'failed')
  assert.deepEqual(log, [])
  assert.deepEqual(await runCarry(deps(log).d), { k: 'done' })
  assert.equal(log[0], 'export')
  assert.notEqual(carryState().move?.moveId, retryMoveId)
})

for (const changeAfter of ['status', 'upload']) test(changeAfter + ' 后绑定已换，后续写入必须停止', async () => {
  const log: string[] = []
  const { d } = deps(log)
  const current = d.currentHostId
  d.currentHostId = () => log.includes(changeAfter) ? 'elsewhere' : current()
  const result = await runCarry(d)
  assert.equal(result.k, 'failed')
  assert.equal(log.at(-1), changeAfter)
  assert.equal(log.some((line) => line.startsWith('import:')), false)
  assert.equal(carryState().importsTried, 0)
})

test('新主机不是空白库：保留它自己的数据，不上传不导入，暂存直接丢掉', async () => {
  dropStaged()
  const log: Log = []
  const { d } = deps(log, { empty: false })
  assert.deepEqual(await runCarry(d), { k: 'not_empty' })
  assert.deepEqual(log, ['export', 'download:/v1/exports/exp_1:Familiar-20261216-0126.zip', 'switch', 'status'])
  assert.equal(staged(), null, '不覆盖新机数据，包也不用留')
})

for (const code of ['disk_full', 'unsupported_archive', 'not_found', 'backup_failed', 'busy']) test(code + ' 后点重试，从本地 ZIP 重传并使用新的文件 ID', async () => {
  await dropStaged()
  const log: Log = []
  const behavior: { importFails?: string } = { importFails: code }
  const { d, seen } = deps(log, behavior)
  const r = await runCarry(d)
  assert.equal(r.k === 'failed' && r.step, 'import')
  assert.equal(r.k === 'failed' && (r.err as any).code, code)
  assert.equal(staged()!.switched, true)
  const { moveId, fileId, uploadId } = JSON.parse(sessionStorage.getItem('pam.carry.staged')!)
  assert.equal(fileId, undefined)
  assert.equal(uploadId, undefined)
  assert.equal(staged()!.fileId, undefined)
  assert.equal(staged()!.uploadId, undefined)
  assert.equal(moveDoneText(r), '数据还在手上，点「重试」接着传。')
  assert.deepEqual(log.slice(-2), ['upload', 'import:file_1'])
  delete behavior.importFails
  log.length = 0
  assert.deepEqual(await runCarry(d, { retryMoveId: moveId }), { k: 'done' })
  assert.deepEqual(log, ['status', 'upload', 'import:file_2'])
  assert.deepEqual(seen.uploadIds, [undefined, undefined])
  assert.equal(staged(), null)
})

test('上传断在半路：暂存记住 uploadId，重试从断点接着传', async () => {
  dropStaged()
  const log: Log = []
  const { d, seen } = deps(log, { breakAfterFirstChunk: true })
  const r = await runCarry(d)
  assert.equal(r.k === 'failed' && r.step, 'upload')
  assert.equal(staged()!.uploadId, 'up_1')
  log.length = 0
  assert.deepEqual(await runCarry(d, { retryMoveId: staged()!.moveId }), { k: 'done' })
  assert.deepEqual(log, ['status', 'upload:up_1', 'import:file_1'])
  assert.deepEqual(seen.uploadIds, [undefined, 'up_1'], '重试带着上次的 uploadId，不重头传')
})

test('导出就失败：根本没切换，暂存为空（连重试都该从导出重来）', async () => {
  dropStaged()
  const log: Log = []
  const { d } = deps(log, { exportFails: true })
  const r = await runCarry(d)
  assert.equal(r.k === 'failed' && r.step, 'export')
  assert.deepEqual(log, ['export'])
  assert.equal(staged(), null)
  assert.equal(moveDoneText(r), '没能拿到这台电脑的数据包，这次没有切换，什么都没动。')
})

test('读不到 is_empty：先不写（宁可留着包，也不猜它是空库）', async () => {
  dropStaged()
  const log: Log = []
  const { d } = deps(log, { statusFails: true })
  const r = await runCarry(d)
  assert.equal(r.k === 'failed' && r.step, 'status')
  assert.ok(!log.includes('upload'))
  assert.ok(staged()?.switched)
})

for (const version of [1, 7]) test(`pam-carry v${version} 只有 kv：先关旧连接再升一版，保留原值，写完包才切机`, async () => {
  await dropStaged(); resetCarry()
  const idb = installIdb({ stores: ['kv'], version })
  try {
    const db = () => idb.dbs.get('pam-carry')!
    db().stores.get('kv')!.set('existing', '保留')
    const log: Log = []
    const { d } = deps(log)
    const switchTo = d.switchTo
    d.switchTo = async () => {
      const { moveId } = JSON.parse(sessionStorage.getItem('pam.carry.staged')!)
      const run = JSON.parse(sessionStorage.getItem('pam.carry.run')!)
      assert.ok(moveId && moveId !== 'current')
      assert.equal(run.moveId, moveId)
      assert.equal(run.step, 'switch')
      assert.deepEqual(idb.seen.opens, [undefined, version + 1])
      assert.equal(db().version, version + 1)
      const row = db().stores.get('staged')?.get(moveId) as any
      assert.ok(row.zip instanceof File)
      assert.deepEqual([row.moveId, row.sourceHostId, row.targetHostId, row.importClaimed], [moveId, 'A', 'B', false])
      await switchTo()
    }
    assert.deepEqual(await runCarry(d), { k: 'done' })
    assert.deepEqual(log, ['export', 'download:/v1/exports/exp_1:Familiar-20261216-0126.zip', 'switch', 'status', 'upload', 'import:file_1'])
    assert.equal(idb.seen.closed, idb.seen.opens.length)
    assert.equal(idb.seen.deleted, 0)
    assert.deepEqual(idb.seen.created, ['staged'])
    assert.equal(db().stores.get('kv')!.get('existing'), '保留')
    assert.deepEqual([...db().stores.get('staged')!.values()], [{
      ...carryState().move, importsTried: 1, importClaimed: false, result: 'done',
    }], '确认完成后只留结果，ZIP 和上传标识都已移除')
  } finally { idb.restore() }
})

test('只读恢复遇到缺 staged 的旧库不删库、不改结构', async () => {
  await dropStaged(); resetCarry()
  const idb = installIdb({ stores: ['kv'], version: 3 })
  try {
    idb.dbs.get('pam-carry')!.stores.get('kv')!.set('existing', 42)
    sessionStorage.setItem('pam.carry.run', JSON.stringify({ moveId: 'lost', step: 'switch', result: null }))
    sessionStorage.setItem('pam.carry.staged', JSON.stringify({ moveId: 'lost', name: 'lost.zip', switched: false }))
    await hydrateCarry()
    assert.equal(staged(), null)
    assert.deepEqual(idb.seen.opens, [undefined])
    assert.equal(idb.seen.closed, 1)
    assert.equal(idb.seen.deleted, 0)
    assert.deepEqual(idb.seen.created, [])
    assert.equal(idb.dbs.get('pam-carry')!.stores.get('kv')!.get('existing'), 42)
  } finally {
    sessionStorage.removeItem('pam.carry.staged')
    resetCarry()
    idb.restore()
  }
})

for (const failure of ['idb', 'pam.carry.staged', 'pam.carry.run'] as const) {
  test(`${failure} 暂存失败不切机，只撤销本次已提交的包，允许从原输入重试`, async () => {
    await dropStaged(); resetCarry()
    const opts = { stores: ['staged'], failAdd: failure === 'idb' }
    const idb = installIdb(opts)
    const storage = sessionStorage
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage')!
    const packages = idb.dbs.get('pam-carry')!.stores.get('staged')!
    const other = new File(['other'], 'other.zip')
    packages.set('another-move', other)
    let failedWrites = 0
    try {
      Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
        getItem: (key: string) => storage.getItem(key),
        removeItem: (key: string) => storage.removeItem(key),
        setItem(key: string, value: string) {
          if (key === failure && JSON.parse(value).moveId) {
            failedWrites++
            throw new DOMException('Storage quota exceeded', 'QuotaExceededError')
          }
          storage.setItem(key, value)
        },
      } })
      const log: Log = []
      const { d } = deps(log)
      const r = await runCarry(d)
      assert.equal(r.k, 'failed')
      assert.equal(r.k === 'failed' && r.step, 'download')
      assert.ok(r.k === 'failed' && packUnsaved(r.err))
      assert.equal(failedWrites, failure === 'idb' ? 0 : 1)
      assert.deepEqual(log, ['export', 'download:/v1/exports/exp_1:Familiar-20261216-0126.zip'])
      assert.equal(staged(), null)
      assert.equal(storage.getItem('pam.carry.staged'), null)
      assert.equal(moveDoneText(r), '这台设备没能保存数据包，仍连接原电脑。')
      assert.equal(carryState().detail, null)
      assert.equal(idb.seen.added.length, failure === 'idb' ? 0 : 1)
      assert.deepEqual(idb.seen.removed, idb.seen.added)
      assert.equal(idb.seen.deleted, 0)
      assert.deepEqual([...packages.keys()], ['another-move'])
      assert.strictEqual(packages.get('another-move'), other)

      Object.defineProperty(globalThis, 'sessionStorage', descriptor)
      opts.failAdd = false
      log.length = 0
      assert.deepEqual(await runCarry(d), { k: 'done' })
      assert.deepEqual(log, ['export', 'download:/v1/exports/exp_1:Familiar-20261216-0126.zip', 'switch', 'status', 'upload', 'import:file_1'])
      assert.deepEqual([...packages.keys()], ['another-move', carryState().move!.moveId])
      assert.deepEqual(packages.get(carryState().move!.moveId), { ...carryState().move, importsTried: 1, importClaimed: false, result: 'done' })
      assert.strictEqual(packages.get('another-move'), other)
    } finally {
      Object.defineProperty(globalThis, 'sessionStorage', descriptor)
      idb.restore()
    }
  })
}

test('onStep 只给界面报进度，不掺判断', async () => {
  dropStaged()
  const seen: MoveStep[] = []
  const { d } = deps([])
  await runCarry(d, { onStep: (s) => seen.push(s) })
  assert.deepEqual(seen, ['export', 'download', 'switch', 'status', 'upload', 'import'])
  assert.match(moveStepText('upload'), /传到新电脑/)
  assert.match(moveDoneText({ k: 'done' }), /已经搬到新电脑/)
})

test('区 2 ①的聊天指令：三步照做就能换主机，且提醒密码别进聊天', () => {
  const p = configPrompt()
  assert.match(p, /SSH/)
  assert.match(p, /密码不要写在聊天里/)
  assert.match(p, /设置 › 设备 › 切换设备/)
})

// ---- 源码层面：三区结构、过期词清理、区 2 三条入口、区 3 接线（OwnMachine.tsx）----

test('OwnMachine 页：页头 Agent Computer + 三区（当前 / 配置新的 Agent Computer / 后台自动搬数据），输入框横向排布不截断', () => {
  const s = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
  const lib = readFileSync('src/lib/ownMachine.ts', 'utf8')
  const css = readFileSync('src/pages/devices.css', 'utf8')
  assert.ok(s.includes("t('Agent Computer')"), '页头')
  assert.ok(!s.includes('运行主机'), '不再叫「运行主机」')
  assert.ok(s.includes("t('退出这台设备上的连接，去别的电脑上装一台新的 Agent Computer。')"), '换机说明')
  assert.ok(lib.includes("t('外部 Agent Computer')"), '外部设备称呼')
  assert.ok(s.includes("t('当前 Agent Computer')"), '区 1')
  assert.ok(s.includes("t('配置新的 Agent Computer')"), '区 2')
  assert.ok(s.includes("t('后台自动搬数据')"), '区 3')
  assert.ok(s.indexOf("t('当前 Agent Computer')") < s.indexOf("t('配置新的 Agent Computer')") && s.indexOf("t('配置新的 Agent Computer')") < s.indexOf("t('后台自动搬数据')"), '三区按 1 / 2 / 3 排')
  assert.ok(s.includes('<div className="set-row om-attach">'), '接入输入框行使用横向 om-attach，不套 dev-text 纵排')
  assert.ok(!s.includes('set-row dev-text om-command'), '不再把 dev-text 纵排类套在输入框或命令行上')
  assert.match(css, /\.settings \.om-attach\s*\{[^}]*flex-direction:\s*row;[^}]*align-items:\s*center;/, 'om-attach 为横向居中 flex 行')
  assert.match(css, /\.settings \.om-attach \.form-input\s*\{[^}]*min-width:\s*0;/, '输入框可全宽伸缩不截断占位字')
  assert.equal((s.match(/t\('[^']*后台自动搬数据[^']*'\)/g) || []).length, 1, '不在输入框上方重复解释后台自动搬数据（仅区 3 标题出现一次）')
})

test('安装命令折叠行只保留自定义箭头，展开时旋转', () => {
  const css = readFileSync('src/pages/devices.css', 'utf8')
  assert.match(css, /^\.dev-steps > summary\s*\{[^}]*list-style:\s*none/m)
  assert.match(css, /^\.dev-steps > summary::-webkit-details-marker\s*\{[^}]*display:\s*none/m)
  assert.match(css, /^\.dev-steps > summary::marker\s*\{[^}]*content:\s*''/m)
  assert.match(css, /^\.dev-steps\[open\] > summary > svg\s*\{[^}]*rotate\(180deg\)/m)
})

test('OwnMachine 页：过期词清干净——「云电脑」→「浏览器」、「设置 › 数据控制」→「设置 › 备份与重置」', () => {
  const s = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
  assert.ok(!s.includes('云电脑'), '「云电脑」这个旧词不再出现')
  assert.ok(s.includes("t('浏览器未通过启动检查')"), '检查异常明确指出浏览器')
  assert.ok(s.includes("t('切换 Agent Computer')") && s.includes("t('切换 Agent Computer？')"))
  assert.ok(s.includes("t('从这台 Agent Computer 卸载 Familiar')") && s.includes("t('从这台 Agent Computer 卸载 Familiar？')"))
  assert.doesNotMatch(s, /t\('[^']*(?:机器|服务器)/)
  assert.ok(!s.includes('设置 › 数据控制'), '旧设置路径不再出现')
  assert.ok(s.includes('设置 › 备份与重置'), '改说「设置 › 备份与重置」')
})

test('区 3：默认勾选，走 runCarry；上传走分块续传、导入带 confirm: true、空库判据是 core.status.is_empty', () => {
  const s = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
  assert.ok(/useState\(true\)/.test(s), '「自动把当前记忆与聊天带到新电脑」默认勾上')
  assert.ok(s.includes("t('自动把当前记忆与聊天带到新电脑')"))
  assert.ok(s.includes('runCarry(deps('), '换主机只有 runCarry这一条路，阶段与结果落进模块 store')
  assert.ok(!s.includes('moveData(deps('), '页面不再直接调 moveData：那样阶段 / 结果只能留在组件 state 里（P0 FIX-WEB-HANDOFF）')
  assert.ok(s.includes("importZip: (fileId) => c.request('data.import', { file_id: fileId, confirm: true }, LONG)"), '导入带 confirm: true（契约 3）')
  assert.match(s, /isEmpty: async \(\) => \{\s*await waitForReader\(\)\s*return \(await c.request<\{ is_empty\?: boolean \}>\('core.status', \{\}\)\).is_empty === true/, '核对目标连接可用，且只有明确为空才往里写')
  assert.ok(s.includes('uploadResumable(c, zip'), '分块续传上传')
  assert.ok(s.includes("staged()"), '失败留着暂存才给重试')
  assert.ok(s.includes("t('重试搬数据')"), '一键重试')
})

test('区 2：三条入口都在——让当前 Familiar 操办 / 接入已装好的主机 / 折叠的安装命令', () => {
  const s = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
  assert.ok(s.includes("shellAccepts('ownmachine.ssh.start')"), '新壳声明 ownmachine.ssh.start 时画 React SSH 向导')
  assert.ok(s.includes("import { OwnMachineSsh } from '../components/OwnMachineSsh'"), 'OwnMachine SSH 向导收口到 React 组件')
  assert.ok(s.includes('<OwnMachineSsh onClose={() => setSshOpen(false)} />'), '向导直接内嵌在 OwnMachine 页里，不再叫原生 ownmachine.open')
  assert.ok(s.includes("t('通过 SSH 配置 Agent Computer')"), '区 2 第一入口：通过 SSH 配置 Agent Computer')
  const onClick = s.slice(s.indexOf('onClick={() => {'), s.indexOf('}}>', s.indexOf('onClick={() => {')))
  assert.match(onClick, /shellAccepts\('ownmachine\.ssh\.start'\)[\s\S]*?setSshOpen[\s\S]*?nativePost\(\{ type: 'ownmachine\.open' \}\)/, 'ownmachine.open 只留给没声明 ownmachine.ssh.start 的旧壳')
  assert.ok(s.indexOf("shellAccepts('ownmachine.ssh.start')") < s.indexOf("nativePost({ type: 'ownmachine.open' })"), '先判断新消息再回落旧壳')
  assert.ok(s.includes("t('在聊天里让 mili 帮我配')") && s.includes('configPrompt()'), '结构化指引进主聊')
  assert.ok(s.includes("sessionStorage.setItem('pam.draft.' + MAIN"), '写进主聊天草稿（填好不发送）')
  assert.ok(s.includes('findJoinLink(raw)') && s.includes('joinWithLink(link, undefined, { customEntry: true,') && s.includes('await loginCandidate('), '粘贴链接走配对，地址走独立候选连接')
  assert.match(readFileSync('src/lib/client.ts', 'utf8'), /requestLogin\(base, \{ signal, bound: null, candidate: true \}\)/, '新主机登录不带旧主机绑定或 cookie')
  assert.ok(s.includes('<details className="dev-steps">') && s.includes('生成一行安装命令') && s.includes('<AgentInstall kind="server" />'), '折叠次入口保留 AgentInstall 与安装命令')
  assert.match(s, /entry && \(hasLocalCore\(\) \|\| hasOwnMachineSsh\(\)\)[\s\S]*?nativePost\(\{ type: 'own_familiar' \}\)[\s\S]*?t\('切回这台电脑运行'\)/, '切回本机必须走壳的本机配置，不能只删掉现有的自选入口')
})
