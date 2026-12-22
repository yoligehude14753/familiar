// 干什么：WP-2 的设置 › 模型「本地算力」与两条脱困闭环（任务 2.5、2.6，修 6.2 / D7 / D9）：
//   2.5 设置 › 模型 ›「+ 添加模型来源」：API 服务商后面紧跟「本地算力」，点进去联动 models.engine_plan + models.discover。
//   2.6 WrongCore 页给「扫码 / 粘贴新加入链接」一键重连；Devices 遇到 no_reachable_entry 页内直给局域网 / 远程通道开关。
// 怎么跑（web/ 下）：bash test/run_all.sh wp2Sources
// 需要：web/node_modules；只读源码 + 纯函数，不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const src = (p: string) => readFileSync(p, 'utf8')

// ---- 2.5 设置 › 模型 › 本地算力 ----

test('6.2：「+ 添加模型来源」在 API 服务商后面紧跟「本地算力」', () => {
  const s = src('src/pages/Models.tsx')
  assert.match(s, /const LOCAL = 'local'/, '本地算力是端上的选项，不是 Core 预设')
  const presetsBlock = s.slice(s.indexOf('const presets = view?.presets'), s.indexOf('{isNew && preset === SHARE ?'))
  const apiAt = presetsBlock.indexOf('{presets.map((p) => (')
  const localAt = presetsBlock.indexOf("{t('本地算力')}")
  assert.ok(apiAt > 0 && localAt > apiAt, '本地算力排在 API 服务商之后')
  assert.match(s, /\{hasEngineSetup\(view\) && \(/, '旧 Core 没有这套能力时不画（画了也接不上）')
})

test('6.2：点选「本地算力」联动 models.engine_plan（能装就装 / 不可装原因）与 models.discover（一键接上）', () => {
  const s = src('src/pages/Models.tsx')
  assert.match(s, /: isNew && preset === LOCAL \? <LocalEngine onDone=\{\(\) => backFromSource\(id\)\} view=\{view\} onChanged=\{onChanged\} \/>/, '点选后进本地算力面板，完成后返回并刷新列表')
  const local = s.slice(s.indexOf('function LocalEngine'), s.indexOf('function ShareRedeem'))
  assert.ok(local.includes("c.request<EnginePlan>('models.engine_plan'"), '联动 engine_plan')
  assert.ok(/<EngineInstall known=\{plan\} view=\{view\} onDone=\{onDone\} onChanged=\{reload\} \/>/.test(local), '能装就给一键安装并复用同一份计划，完成回调绑定页面返回')
  assert.ok(local.includes('unavailableLine(plan)'), '装不了给去重后的原因')
  assert.ok(local.includes("c.request<DiscoverResult>('models.discover', { lan: true }"), '找这台机器和局域网里在跑的引擎')
  assert.ok(/<EngineList engines=\{engines\} view=\{view\} onAdopted=\{onDone\} onStarted=\{onDone\} onChanged=\{reload\} \/>/.test(local), '找到就一键接上/恢复，成功回调绑定页面返回')
  assert.ok(/<RecoveryPanel view=\{view\} onChanged=\{reload\} onDone=\{onDone\}/.test(local), '恢复面板成功后也刷新并返回模型列表')
})

// ---- 2.6 WrongCore 脱困 ----

test('D7：WrongCore 给「扫码 / 粘贴新加入链接」，两种入口共用同一个 controller 与失败状态（P1 复审 4）', () => {
  const s = src('src/components/WrongCore.tsx')
  assert.match(s, /\{t\('扫码 \/ 粘贴新加入链接'\)\}/, '一键脱困入口')
  assert.match(s, /\{t\('接上新的 Familiar'\)\}/, '脱困面板标题')
  assert.equal((s.match(/useJoinController\(/g) || []).length, 1, '只有一个 controller：扫码与粘贴不会各发一次、后到的覆盖先到的')
  assert.ok(s.includes('QrLiveScan'), '扫码加入')
  assert.match(s, /controller=\{controller\}/, '取景层用的就是同一个 controller')
  assert.match(s, /controller\.request\(p\.link\)/, '粘贴那条也走同一个 controller（同一条闸）')
  assert.match(s, /setRetry\(outcome\.error instanceof JoinError && outcome\.error\.code === 'node_taken'/, '扫码失败也留重试链接')
  assert.match(s, /onClick=\{rotate\}/, '统一的重试按钮（三个入口同一套）')
  assert.ok(s.includes('<JoinDiagnostics error={err} />'), '失败原因 / 逐条线路诊断留在页面上')
  assert.match(s, /setScanning\(false\)\n\s+setErr\(outcome\.error\)/, '扫码失败：关取景层，但错误与重试入口留着')
  assert.match(s, /location\.reload\(\)/, '配对成功（会话已存）就重开整页接上新主机')
  assert.ok(!s.includes('这台设备没有被允许'), '旧版审批路径不回来')
  assert.ok(!/6 位/.test(s), '没有 6 位确认码')
})

// ---- 2.6 Devices 脱困 ----

test('D9：no_reachable_entry 时页内直给局域网开关 + 复用 RelayOptIn 的远程通道开关，开完立刻重生成二维码', () => {
  const s = src('src/pages/Devices.tsx')
  const fix = s.slice(s.indexOf('function NoEntryFix'), s.indexOf('/** 联网方式：只局域网'))
  assert.ok(fix.length > 200, 'NoEntryFix 面板在这两个锚点之间')
  assert.ok(fix.includes("c.request('network.set', { mode: 'public' })"), '局域网：只用局域网时一键改成局域网和公网')
  assert.ok(fix.includes('<RelayOptIn onEnabled={onEnabled} />'), '远程通道复用既有的 RelayOptIn（不复制第二套 relay.enable）')
  assert.match(s, /<NoEntryFix onEnabled=\{\(\) => void make\(\)\} \/>/, 'blocked 分支（no_reachable_entry）用这一个面板，开完立刻重生成二维码')
})

test('D9：network.updated 到达时自动刷二维码（noEntry / 局域网地址变了都算）', () => {
  const s = src('src/pages/Devices.tsx')
  assert.match(s, /export const pairingRefreshNeeded = \(e: \{ payload\?: \{ lan\?: unknown \} \} \| null \| undefined, needRemote: boolean, noEntry: boolean\): boolean =>/, '判据函数还是那一份')
  assert.ok(s.includes("useEvents(['network.updated'], (e) => {"), '监听 network.updated')
  assert.ok(s.includes('if (!pairingRefreshNeeded(e, needRemote || relayWait, noEntry)'), 'noEntry 时也重来')
  assert.ok(s.includes('void make(true)'), '静默重生成，不用用户再点一次')
})
