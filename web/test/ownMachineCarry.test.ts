// 干什么：后台自动搬数据的**跨挂载**状态（P0 FIX-WEB-HANDOFF）。切主机 = 换 Core = 新会话，这一页会被整段重挂，
//   组件里的阶段 / 结果一个都活不下来：修前「导出完成 → 等新连接 → 上传 → 导入 → 报结果」这条链在新挂载的组件里没有恢复点，
//   既不继续也不报错（用户只看到「已连上新主机」，新主机还是空的；B 侧零 /v1/uploads、零 data.import）。
//   这里锁四件事：
//   ① 阶段和结果落在 lib/ownMachine 的模块 store（carryState）里，页面重挂载后读得到，也从那里接着走（resumeCarry）；
//   ② 重挂载不会并跑第二轮；data.import 是写操作，试过一次就不自动再来（只有人点「重试搬数据」才来）；
//   ③ 每个失败都落成可见态（结束语 + 「重试搬数据」入口），不许静默；
//   ④ 非空目标机显式说「新主机上已经有数据，这次没有覆盖它」——包括 data.import 回 verify_required 那一路。
// 怎么跑（web/ 下）：bash test/run_all.sh ownMachineCarry
// 需要：web/node_modules；假 deps 记账，不连 Core、不连中继。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { carryLost, carryState, dropStaged, hydrateCarry, importUnconfirmed, interruptCarry, moveData, moveDoneText, moveStepText, packLost, resetCarry, resumeCarry, runCarry, setCarryTarget, staged, subscribeCarry, verifyRequired, type MoveDeps, type MoveResult, type MoveStep } from '../src/lib/ownMachine'

const zip = () => new File([new Uint8Array([1, 2, 3])], 'Familiar-20261216-0126.zip', { type: 'application/zip' })
/** Core 回的码（lib/client.ts CoreError 的形状）：data.import 被「先验证身份」拒掉就是它 */
const coreErr = (code: string) => Object.assign(new Error(code), { code })

type Log = string[]
/** 记一笔账的假 deps：每个动作按调用顺序进 log；behave 控制哪一步失败 / 卡住 */
function deps(log: Log, behave: {
  exportFails?: boolean
  switchFails?: boolean
  empty?: boolean
  uploadFails?: boolean
  importFails?: unknown
  /** 卡在 core.status（模拟「页面在这时候被换掉」） */
  hangStatus?: () => Promise<boolean>
  fileId?: string
} = {}) {
  const d: MoveDeps = {
    exportOld: async () => { log.push('export'); if (behave.exportFails) throw new Error('disk_full'); return { url: '/v1/exports/exp_1', name: 'Familiar-20261216-0126.zip' } },
    download: async (_u, name) => { log.push('download'); return zip() },
    switchTo: async () => { log.push('switch'); if (behave.switchFails) throw new Error('claim_timeout') },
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

test('阶段落在模块 store 里：页面重挂载后从这里读到的就是「正在看新主机是不是空白库…」', async () => {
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
  assert.equal(moveStepText(carryState().step!), '正在看新主机是不是空白库…')
  assert.ok(seen.includes('status'), '订阅者（页面）能收到 stage 变化')
  un()
  release(true)
  const r = await p
  assert.deepEqual(r, { k: 'done' })
  assert.equal(carryState().running, false)
  assert.deepEqual(carryState().result, { k: 'done' }, '结果也落在 store：重挂载后的页面读得到')
  assert.equal(moveDoneText(carryState().result!), '记忆与聊天已经搬到新主机。手机上停在设备页的话，重新扫一次码。')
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
  // 先用 moveData 造出「旧挂载拿到了包、切过去了」的处境（store 里没有结果：那个 promise 已经跟页面一起没了）
  const log1: Log = []
  const r1 = await moveData(deps(log1, { hangStatus: () => { throw new Error('page_gone') } }))
  assert.equal(r1.k, 'failed')
  assert.ok(staged()?.switched, '已经切过去了')
  interruptCarry() // 把 store 摆成「没有在跑、也没有结果」
  const log2: Log = []
  const resumed = await resumeCarry(deps(log2))
  assert.deepEqual(resumed, { k: 'done' })
  assert.deepEqual(log2, ['status', 'upload', 'import:file_1'], '从切主机之后接着走：不再 export / download / switch')
  assert.equal(staged(), null)
})

test('data.import 是写操作：已经试过一次就不自动再来，只落成一句「点重试」给人点', async () => {
  fresh()
  // 旧挂载：包传完了、import 也试过（失败），但结果没落进 store 就随页面一起没了
  const log1: Log = []
  const r1 = await moveData(deps(log1, { importFails: new Error('timeout') }))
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
  // 人点了「重试搬数据」以后才允许再来一次（runCarry 把计数清回 0）
  const log3: Log = []
  assert.deepEqual(await runCarry(deps(log3)), { k: 'done' })
  assert.deepEqual(log3, ['status', 'import:file_1'], '人点的重试：只补导入，不重传')
})

test('切主机还没标记完成就断了（整页刷新的常见样子）：resume 会再走一遍 switchTo 接着搬，不是从零开始', async () => {
  fresh()
  const log1: Log = []
  const r1 = await moveData(deps(log1, { switchFails: true }))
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
  // 暂存的包：元数据在 sessionStorage，字节在 IndexedDB（node 里没有 IDB，这里的断言只管元数据契约）
  const meta = JSON.parse(sessionStorage.getItem('pam.carry.staged')!)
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
  assert.match(carryState().detail!, /旧主机上的记忆和聊天都还在/)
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
  assert.deepEqual(await runCarry(deps(log2)), { k: 'done' })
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
  assert.equal(moveDoneText(r), '没能拿到这台主机的数据包，这次没有切换，什么都没动。')
})

// ---- ③ 非空目标机：显式「没覆盖」 ----

test('新主机不是空白库：显式说「没覆盖」，不上传不导入，也不给重试', async () => {
  fresh()
  const log: Log = []
  const r = await runCarry(deps(log, { empty: false }))
  assert.deepEqual(r, { k: 'not_empty' })
  assert.deepEqual(log, ['export', 'download', 'switch', 'status'])
  assert.equal(moveDoneText(r), '新主机上已经有数据，这次没有覆盖它，先留着它自己的。')
  assert.equal(staged(), null, '不覆盖 → 包也不留 → 没有「重试搬数据」')
  assert.deepEqual(carryState().result, r, '重挂载后这一句还在')
})

test('data.import 回 verify_required（目标机其实非空）= 不覆写：同一条「没覆盖」，不留重试入口', async () => {
  fresh()
  const log: Log = []
  const r = await runCarry(deps(log, { importFails: coreErr('verify_required') }), { reasonOf: () => '验证没通过，再试一次。' })
  assert.deepEqual(r, { k: 'not_empty' }, '不是「失败」，是「不覆盖」')
  assert.equal(moveDoneText(r), '新主机上已经有数据，这次没有覆盖它，先留着它自己的。')
  assert.equal(staged(), null, '同一句拒掉第二次也不会有结果，包不用留')
  assert.equal(carryState().detail, null, '不把「验证没通过」这种误导原因挂出来')
  assert.ok(verifyRequired(coreErr('verify_required')))
  assert.equal(verifyRequired(new Error('offline')), false)
})

// ---- 目标描述：重挂载后重建 switchTo 的唯一依据 ----

test('store 里记着「这次要切到哪台」，重挂载后靠它重建 switchTo（不含令牌）', () => {
  fresh()
  assert.equal(carryState().target, null)
  setCarryTarget({ k: 'session', url: 'http://127.0.0.1:23123' })
  assert.deepEqual(carryState().target, { k: 'session', url: 'http://127.0.0.1:23123' })
  setCarryTarget({ k: 'adopt', host_id: 'mmg42klgyqzwneis', core_pub: 'pub' })
  assert.equal(JSON.stringify(carryState()).includes('claim'), false, '目标里不带 claim / 令牌')
  resetCarry()
})

// ---- ④ 页面接线（OwnMachine.tsx）----

test('页面：搬家的阶段 / 结果从模块 store 读（useSyncExternalStore），不在组件 state 里', () => {
  const s = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
  assert.ok(s.includes('useSyncExternalStore(subscribeCarry, carryState, carryState)'), '订阅模块 store')
  assert.ok(s.includes('runCarry(deps('), '换主机 / 重试都走 runCarry')
  assert.ok(s.includes('hydrateCarry().then(() => resumeCarry(deps(switchFromStore)'), '挂载时先捞回现场，再接着上一轮没跑完的那一段')
  assert.ok(s.includes('const switchFromStore'), '重挂载 / 整页刷新后重建 switchTo')
  assert.ok(s.includes('if (live) return'), '已经连着的就是目标主机就不再 adopt 一次（幂等）')
  assert.ok(!/useState<MoveStep \| null>/.test(s), '阶段不再是组件 state')
  assert.ok(!s.includes('setMoveMsg') && !s.includes('setMoveFailed'), '结果不再是组件 state')
  assert.ok(s.includes("t('重试搬数据')"), '重试入口保留')
  assert.ok(s.includes('{move.step && <p className="t-caption" role="status">{moveStepText(move.step)}</p>}'), '正在哪一步可见')
  assert.ok(s.includes("{move.result && <p className={move.result.k === 'failed' ? 't-caption om-bad' : 't-caption dev-muted'} role=\"status\">{moveDoneText(move.result)}</p>}"), '结束语（含「没覆盖」）一直可见')
  assert.ok(s.includes('{move.detail && <FailDetails detail={move.detail} />}'), '失败原因折进查看详情')
})

test('页面：切完新主机必须等它真握上再往下走（修前 attach 不等 → core.status 在新 socket 上被拒 → 零上传）', () => {
  const s = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
  const attach = s.slice(s.indexOf('const attach = async'), s.indexOf('const idle ='))
  assert.match(attach, /await joinWithLink\(link,[^\n]*stillWanted:[^\n]+[\s\S]*await loginCandidate\([\s\S]*if \(a.signal.aborted\) throw[\s\S]*await persistSession\(s, [\s\S]*await useNewSession\(s, s.host_id\)/, '配对或直连提交前可取消，写入确认后才发布连接')
  assert.doesNotMatch(attach, /c\.adopt\(|saveCustomEntry\(/, '不重复采用会话或分开写入口')
  const reader = s.slice(s.indexOf('const waitForReader'), s.indexOf('const reasonOf'))
  assert.match(reader, /c\.session.host_id === target.host_id/)
  assert.match(reader, /setTimeout\(\(\) => end\(new CoreError\('timeout'\)\)/, 'reader 超时必须拒绝，不能继续迁移')
  assert.match(reader, /if \(err\) reject\(err\)/)
  const wait = s.slice(s.indexOf('const wait = async'), s.indexOf('// 复制命令后刷新了页面'))
  assert.match(wait, /await adopt\(w.host_id, w.pubkey, undefined, \{ signal: a.signal \}\)[\s\S]*await useNewSession\(await loadSession\(\), w.host_id\)/, '只在提交前接受取消，已交接的迁移不受重挂载影响')
  assert.doesNotMatch(reader, /a\.signal|ac\.current/)
  assert.ok(wait.includes("const target: CarryTarget = { k: 'adopt', host_id: w.host_id, core_pub: w.pubkey }"), '首装的目标记进 store，重挂载后能重建')
})

test('页面：只切主机（没勾自动搬数据）也走同一份 store 的那一行状态', () => {
  const s = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
  assert.ok(s.includes("setCarryStep('switch')"), '「正在切到新主机…」借用 store')
  assert.ok(s.includes('finally { setCarryStep(null) }'), '成功失败都把那一行收掉')
  const steps: MoveStep[] = ['export', 'download', 'switch', 'status', 'upload', 'import']
  const results: MoveResult[] = [{ k: 'done' }, { k: 'not_empty' }, { k: 'failed', step: 'import', err: new Error('x') }]
  for (const st of steps) assert.ok(moveStepText(st).length > 0)
  for (const r of results) assert.ok(moveDoneText(r).length > 0)
})
