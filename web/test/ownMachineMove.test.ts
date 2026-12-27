// 干什么：运行主机（Agent Computer）状态模型 + 后台自动搬数据的死顺序（lib/ownMachine.ts 的 runnerOf / moveData）：
//   ① 状态卡把「这台电脑」「外部 Agent Computer · 在线 / 离线 / 网络错误」分清楚（合盖 / 关机 ≠ 网络错）；
//   ② 搬数据必须旧主机 data.export → 取包 → 切新主机 → core.status.is_empty → 分块上传 → data.import({file_id, confirm:true})，
//      新主机 hello_ok 握通前绝不碰新主机；非空保留新机数据；失败零损伤留暂存，一键重试从断点接着来（已传的块 / 已传完的包不重传）。
// 怎么跑（web/ 下）：bash test/run_all.sh ownMachineMove
// 需要：web/node_modules；假 deps 记账，不连 Core、不连中继。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { configPrompt, dropStaged, moveData, moveDoneText, moveStepText, runnerHost, runnerOf, runnerSub, runnerTitle, staged, type MoveDeps, type MoveStep } from '../src/lib/ownMachine'

const ENTRY = { url: 'https://relay.example/h/mmg42klgyqzwneis', host_id: 'mmg42klgyqzwneis', saved_at: 1 }

// ---- 运行主机状态卡 ----

test('运行主机：没存入口或回环隧道都不能证明本机，优先使用 Core 的主机名', () => {
  const conn = { state: 'connected' }
  assert.notEqual(runnerTitle(runnerOf(null, conn)), '这台电脑')
  for (const url of ['http://127.0.0.1:18810', 'https://familiar.yoliyoli.uk']) {
    const r = runnerOf(null, conn, true, { url, name: 'daheng' })
    assert.equal(runnerTitle(r), url.startsWith('http://127.') ? '当前运行主机' : '外部 Agent Computer')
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

/** 记一笔账的假 deps：每个动作按调用顺序进 log；behave 控制哪一步失败 */
function deps(log: Log, behave: {
  exportFails?: boolean
  switchFails?: boolean
  statusFails?: boolean
  empty?: boolean
  uploadFails?: boolean
  importFails?: boolean
  /** 上传第一块后断线：下一次带 uploadId 接着传（onUploadId 的作用） */
  breakAfterFirstChunk?: boolean
  fileId?: string
} = {}) {
  const seen: { uploadIds: (string | undefined)[] } = { uploadIds: [] }
  let uploaded = 0
  const d: MoveDeps = {
    exportOld: async () => { log.push('export'); if (behave.exportFails) throw new Error('disk_full'); return { url: '/v1/exports/exp_1', name: 'Familiar-20261216-0126.zip' } },
    download: async (url, name) => { log.push('download:' + url + ':' + name); return zip() },
    switchTo: async () => { log.push('switch'); if (behave.switchFails) throw new Error('claim_timeout') },
    isEmpty: async () => { log.push('status'); if (behave.statusFails) throw new Error('timeout'); return behave.empty !== false },
    upload: async (_f, o) => {
      seen.uploadIds.push(o.uploadId)
      log.push('upload' + (o.uploadId ? ':' + o.uploadId : ''))
      if (behave.uploadFails) throw new Error('upload_failed')
      o.onUploadId('up_1')
      if (behave.breakAfterFirstChunk && uploaded++ === 0) throw new Error('upload_failed')
      return behave.fileId ?? 'file_1'
    },
    importZip: async (id) => { log.push('import:' + id); if (behave.importFails) throw new Error('unsupported_archive') },
  }
  return { d, seen }
}

test('顺序不可颠倒：导出 → 取包 → 切主机 → 读 is_empty → 上传 → 导入', async () => {
  dropStaged()
  const log: Log = []
  const { d } = deps(log)
  const r = await moveData(d)
  assert.deepEqual(r, { k: 'done' })
  assert.deepEqual(log, ['export', 'download:/v1/exports/exp_1:Familiar-20261216-0126.zip', 'switch', 'status', 'upload', 'import:file_1'])
  assert.equal(staged(), null, '成功就清暂存')
})

test('切新主机失败：一个字节都没往新主机写，旧主机零损伤，暂存留着能重试', async () => {
  dropStaged()
  const log: Log = []
  const { d } = deps(log, { switchFails: true })
  const r = await moveData(d)
  assert.equal(r.k, 'failed')
  assert.equal(r.k === 'failed' && r.step, 'switch')
  assert.deepEqual(log, ['export', 'download:/v1/exports/exp_1:Familiar-20261216-0126.zip', 'switch'])
  assert.ok(!log.some((x) => x.startsWith('status') || x.startsWith('upload') || x.startsWith('import')), '切主机没成功就不许读新主机、更不许写')
  assert.ok(staged(), '暂存包还在手上')
  assert.equal(staged()!.switched, false, '还没切过去')
  // 重试：不重头导出（旧主机那边已经拿到包了），只把切主机再走一遍，然后照死顺序往下
  const again: Log = []
  const ok = deps(again)
  assert.deepEqual(await moveData(ok.d), { k: 'done' })
  assert.deepEqual(again, ['switch', 'status', 'upload', 'import:file_1'])
  assert.equal(staged(), null)
})

test('新主机不是空白库：保留它自己的数据，不上传不导入，暂存直接丢掉', async () => {
  dropStaged()
  const log: Log = []
  const { d } = deps(log, { empty: false })
  assert.deepEqual(await moveData(d), { k: 'not_empty' })
  assert.deepEqual(log, ['export', 'download:/v1/exports/exp_1:Familiar-20261216-0126.zip', 'switch', 'status'])
  assert.equal(staged(), null, '不覆盖新机数据，包也不用留')
})

test('导入失败：包和 file_id 都留着，一键重试不再重传（upload 只跑一次）', async () => {
  dropStaged()
  const log: Log = []
  const { d } = deps(log, { importFails: true })
  const r = await moveData(d)
  assert.equal(r.k === 'failed' && r.step, 'import')
  assert.equal(staged()!.switched, true, '已经切过去了')
  assert.equal(staged()!.fileId, 'file_1', '传完的包不重传')
  assert.equal(moveDoneText(r), '数据还在手上，点「重试」接着传。')
  const again: Log = []
  const ok = deps(again)
  assert.deepEqual(await moveData(ok.d), { k: 'done' })
  assert.deepEqual(again, ['status', 'import:file_1'], '重试只补导入：不再导出、不再切、不再上传')
  assert.equal(staged(), null)
})

test('上传断在半路：暂存记住 uploadId，重试从断点接着传', async () => {
  dropStaged()
  const log: Log = []
  const { d } = deps(log, { breakAfterFirstChunk: true })
  const r = await moveData(d)
  assert.equal(r.k === 'failed' && r.step, 'upload')
  assert.equal(staged()!.uploadId, 'up_1')
  const again: Log = []
  const ok = deps(again)
  assert.deepEqual(await moveData(ok.d), { k: 'done' })
  assert.deepEqual(again, ['status', 'upload:up_1', 'import:file_1'])
  assert.deepEqual(ok.seen.uploadIds, ['up_1'], '重试带着上次的 uploadId，不重头传')
})

test('导出就失败：根本没切换，暂存为空（连重试都该从导出重来）', async () => {
  dropStaged()
  const log: Log = []
  const { d } = deps(log, { exportFails: true })
  const r = await moveData(d)
  assert.equal(r.k === 'failed' && r.step, 'export')
  assert.deepEqual(log, ['export'])
  assert.equal(staged(), null)
  assert.equal(moveDoneText(r), '没能拿到这台主机的数据包，这次没有切换，什么都没动。')
})

test('读不到 is_empty：先不写（宁可留着包，也不猜它是空库）', async () => {
  dropStaged()
  const log: Log = []
  const { d } = deps(log, { statusFails: true })
  const r = await moveData(d)
  assert.equal(r.k === 'failed' && r.step, 'status')
  assert.ok(!log.includes('upload'))
  assert.ok(staged()?.switched)
})

test('onPhase 只给界面报进度，不掺判断', async () => {
  dropStaged()
  const seen: MoveStep[] = []
  const { d } = deps([])
  await moveData(d, { onPhase: (s) => seen.push(s) })
  assert.deepEqual(seen, ['export', 'download', 'switch', 'status', 'upload', 'import'])
  assert.match(moveStepText('upload'), /传到新主机/)
  assert.match(moveDoneText({ k: 'done' }), /已经搬到新主机/)
})

test('区 2 ①的聊天指令：三步照做就能换主机，且提醒密码别进聊天', () => {
  const p = configPrompt()
  assert.match(p, /SSH/)
  assert.match(p, /密码不要写在聊天里/)
  assert.match(p, /切换主机/)
})

// ---- 源码层面：三区结构、过期词清理、区 2 三条入口、区 3 接线（OwnMachine.tsx）----

test('OwnMachine 页：页头 Agent Computer + 三区（当前 / 配置新主机 / 后台自动搬数据）', () => {
  const s = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
  assert.ok(s.includes("t('Agent Computer')"), '页头')
  assert.ok(!s.includes('运行主机'), '不再叫「运行主机」')
  assert.ok(s.includes("t('当前 Agent Computer')"), '区 1')
  assert.ok(s.includes("t('配置新主机')"), '区 2')
  assert.ok(s.includes("t('后台自动搬数据')"), '区 3')
  assert.ok(s.indexOf("t('当前 Agent Computer')") < s.indexOf("t('配置新主机')") && s.indexOf("t('配置新主机')") < s.indexOf("t('后台自动搬数据')"), '三区按 1 / 2 / 3 排')
})

test('OwnMachine 页：过期词清干净——「云电脑」→「浏览器」、「设置 › 数据控制」→「设置 › 备份与重置」', () => {
  const s = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
  assert.ok(!s.includes('云电脑'), '「云电脑」这个旧词不再出现')
  assert.ok(s.includes("['computer', t('浏览器')]"), '清单那一项叫「浏览器」')
  assert.ok(!s.includes('设置 › 数据控制'), '旧设置路径不再出现')
  assert.ok(s.includes('设置 › 备份与重置'), '改说「设置 › 备份与重置」')
})

test('区 3：默认勾选，走 moveData；上传走分块续传、导入带 confirm: true、空库判据是 core.status.is_empty', () => {
  const s = readFileSync('src/pages/OwnMachine.tsx', 'utf8')
  assert.ok(/useState\(true\)/.test(s), '「自动把当前记忆与聊天带到新主机」默认勾上')
  assert.ok(s.includes("t('自动把当前记忆与聊天带到新主机')"))
  assert.ok(s.includes('runCarry(deps('), '换主机只有 runCarry（→ moveData）这一条路，阶段与结果落进模块 store')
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
  assert.ok(s.includes("t('帮我装到服务器')"), '区 2 第一入口：用 SSH 帮我装到服务器')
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
