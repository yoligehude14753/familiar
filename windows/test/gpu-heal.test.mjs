// Linux 壳的 GPU 崩溃自愈（P10）。真实崩溃只能在 Linux 桌面上看，能钉住的是状态机口径 —— 它们在 main.ts 里就是按这些
// 函数的返回值走的，所以这里既跑纯逻辑，也核对 main.ts 的接线顺序（哨兵必须在建窗之前、开关必须在 ready 之前、撤哨兵
// 必须在 did-finish-load / will-quit）。
//
// v2 的五条硬口径：
//   ① 整壳未出帧暴毙 → 下次启动直接软渲染（阈值 1，用户点第二次就稳）；
//   ② 正常退出不误判（will-quit 撤哨兵）；
//   ③ 已 soft 仍暴毙不死循环（不加码、不 relaunch）；
//   ④ 运行期 GPU 子进程崩溃自愈（窗口期连崩 2 次 → soft + relaunch，只翻一次）；
//   ⑤ v1 状态文件可升级（老文件绝不能凭空当成「上次没出帧」）。
import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import * as path from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import {
  GPU_BOOT_CRASH_THRESHOLD, GPU_CRASH_THRESHOLD, GPU_CRASH_WINDOW_MS, GPU_SOFT_SWITCHES,
  emptyGpuState, gpuAfterBootCrash, gpuAfterCrash, gpuAfterHealthyLoad, gpuAfterQuit, gpuBootAbandoned, gpuBootPlan,
  gpuBootSentinel, gpuSwitches, parseGpuState, shouldRelaunchForGpu,
} from '../dist/gpu-heal.js'

const here = path.dirname(fileURLToPath(import.meta.url))
const mainSource = readFileSync(path.join(here, '..', 'src', 'main.ts'), 'utf8')
const T0 = 1_700_000_000_000

test('标记文件读不出来 / 形状不对：当作没崩过、没降级、没哨兵（坏文件不能让整只壳天天跑软渲染）', () => {
  assert.deepEqual(parseGpuState(undefined), emptyGpuState())
  assert.deepEqual(parseGpuState('not json'), emptyGpuState())
  assert.deepEqual(parseGpuState('[]'), emptyGpuState())
  assert.deepEqual(parseGpuState('null'), emptyGpuState())
  const ok = parseGpuState(JSON.stringify({ version: 2, count: 3, at: T0, soft: true, booting: true, bootStartedAt: T0 + 5 }))
  assert.deepEqual(ok, { version: 2, count: 3, at: T0, soft: true, booting: true, bootStartedAt: T0 + 5 })
  // 脏值不往下传：负数 / 小数 / 字符串一律归 0；soft / booting 只认字面 true
  assert.deepEqual(parseGpuState(JSON.stringify({ count: -2, at: 'x', soft: 'yes', booting: 1, bootStartedAt: -1 })), emptyGpuState())
})

test('v1 状态文件可升级：读上来就是 v2，booting 必须是 false（老文件从没写过哨兵）', () => {
  const v1 = JSON.stringify({ version: 1, count: 1, at: T0, soft: false })
  const up = parseGpuState(v1)
  assert.deepEqual(up, { version: 2, count: 1, at: T0, soft: false, booting: false, bootStartedAt: 0 })
  assert.equal(gpuBootAbandoned(up), false, 'v1 文件不能被当成「上次没出帧」——升级后第一次启动白白丢掉硬件加速')
  assert.deepEqual(gpuBootPlan(up, T0 + 1000, 'linux').switches, [])
  // 真文件走一遍：旧版本留在磁盘上的就是这一份
  const dir = mkdtempSync(path.join(tmpdir(), 'familiar-gpu-'))
  const file = path.join(dir, 'gpu-crash.json')
  writeFileSync(file, v1)
  assert.equal(parseGpuState(readFileSync(file, 'utf8')).version, 2)
  // v1 里已经软渲染的（旧包已经降级过）：soft 照旧保留，不能因为升级就把人家拉回硬件加速
  const softV1 = parseGpuState(JSON.stringify({ version: 1, count: 2, at: T0, soft: true }))
  assert.equal(softV1.soft, true)
  assert.deepEqual(gpuSwitches(softV1, 'linux'), [...GPU_SOFT_SWITCHES])
})

test('① 整壳未出帧暴毙 → 下次启动直接软渲染（阈值 1，不用先连崩两次）', () => {
  assert.equal(GPU_BOOT_CRASH_THRESHOLD, 1)
  // 第一次启动：建窗前落哨兵（booting: true, count 还是 0）——这一轮随后被 SIGTRAP 带走，JS 一行都没跑
  const armed = gpuBootPlan(emptyGpuState(T0), T0, 'linux')
  assert.equal(armed.abandoned, false)
  assert.equal(armed.softAlready, false)
  assert.deepEqual(armed.switches, [], '第一次启动不改开关')
  assert.equal(armed.state.booting, true, '建窗前必须已经把哨兵举起来')
  assert.equal(armed.state.bootStartedAt, T0)
  assert.deepEqual(armed.state, { version: 2, count: 0, at: T0, soft: false, booting: true, bootStartedAt: T0 })
  // 磁盘上就是这份 booting:true（进程没了，没人写回）
  const dead = parseGpuState(JSON.stringify(armed.state))
  assert.equal(gpuBootAbandoned(dead), true)
  // 第二次启动：读到哨兵还在 → 直接软渲染起
  const second = gpuBootPlan(dead, T0 + 30_000, 'linux')
  assert.equal(second.abandoned, true)
  assert.equal(second.softAlready, false)
  assert.equal(second.state.soft, true, `第 ${GPU_BOOT_CRASH_THRESHOLD} 次就降级`)
  assert.deepEqual(second.switches, ['disable-gpu-compositing', 'disable-gpu'])
  assert.equal(second.state.booting, true, '这一轮也要落下自己的哨兵（它也可能再暴毙）')
  assert.equal(second.state.bootStartedAt, T0 + 30_000)
  assert.equal(second.state.count, 1, '暴毙按一次崩溃记账')
  // 非 Linux 不加开关（Windows / macOS 的 GPU 崩是另一类问题）
  assert.deepEqual(gpuBootPlan(dead, T0 + 30_000, 'win32').switches, [])
  assert.deepEqual(gpuBootPlan(dead, T0 + 30_000, 'darwin').switches, [])
})

test('② 正常退出不误判：will-quit 撤哨兵，下次还是硬件加速', () => {
  const armed = gpuBootPlan(emptyGpuState(T0), T0, 'linux').state
  assert.equal(armed.booting, true)
  const quit = gpuAfterQuit(armed)
  assert.deepEqual(quit, { version: 2, count: 0, at: T0, soft: false, booting: false, bootStartedAt: T0 })
  const next = gpuBootPlan(quit, T0 + 5_000, 'linux')
  assert.equal(next.abandoned, false, '正常关闭（打开就关掉 / 装更新 / 注销）不算 GPU 暴毙')
  assert.deepEqual(next.switches, [], '不降级：硬件加速照旧')
  assert.equal(next.state.soft, false)
  // 已经是 false 时不动（不必每次退出都重写一遍文件）
  assert.equal(gpuAfterQuit(quit), quit)
})

test('③ 已 soft 仍暴毙：不死循环（不再加码、不 relaunch，只记日志）', () => {
  const softArmed = gpuBootSentinel({ version: 2, count: 2, at: T0, soft: true, booting: false, bootStartedAt: T0 }, T0 + 1000)
  assert.equal(softArmed.booting, true)
  const next = gpuBootPlan(softArmed, T0 + 60_000, 'linux')
  assert.equal(next.abandoned, true, '确实又是一次没出帧就没了')
  assert.equal(next.softAlready, true, 'main.ts 据它只记日志、不重启')
  assert.equal(next.state.soft, true)
  assert.deepEqual(next.switches, ['disable-gpu-compositing', 'disable-gpu'], '开关还是那两个：已经 soft 没有「更软」可加')
  // relaunch 只认「刚翻成 soft」那一次：已 soft 的暴毙绝不重启，否则就是开开关关的死循环
  const prevSoft = { version: 2, count: 3, at: T0, soft: true, booting: false, bootStartedAt: T0 }
  assert.equal(shouldRelaunchForGpu(prevSoft, gpuAfterBootCrash(prevSoft, T0 + 2000), 'linux'), false)
  assert.equal(shouldRelaunchForGpu(prevSoft, gpuAfterCrash(prevSoft, T0 + 3000), 'linux'), false)
})

test('④ 运行期 GPU 子进程崩溃自愈：窗口期连崩 2 次 → soft + relaunch 一次，之后不再重启', () => {
  assert.equal(GPU_CRASH_THRESHOLD, 2)
  // 启动 → 界面画出来（哨兵撤掉）→ 运行期 GPU 进程崩
  const loaded = gpuAfterHealthyLoad(gpuBootPlan(emptyGpuState(T0), T0, 'linux').state, T0 + 2000)
  assert.equal(loaded.booting, false, 'did-finish-load 之后不该再留着哨兵')
  assert.equal(loaded.count, 0)
  const one = gpuAfterCrash(loaded, T0 + 3000)
  assert.equal(one.count, 1)
  assert.equal(one.soft, false, '崩一次不降级：一次 GPU 重启可能只是偶发')
  assert.equal(shouldRelaunchForGpu(loaded, one, 'linux'), false)
  const two = gpuAfterCrash(one, T0 + 4000)
  assert.equal(two.count, 2)
  assert.equal(two.soft, true, `窗口期内第 ${GPU_CRASH_THRESHOLD} 次就按软件渲染走`)
  assert.equal(shouldRelaunchForGpu(one, two, 'linux'), true, '翻成 soft 的那一次重启自己，开关才带得上')
  // 重启后的这一轮：开关真的加上去了，且窗口期内再崩不再重启
  const afterRelaunch = gpuBootPlan(two, T0 + 5000, 'linux')
  assert.deepEqual(afterRelaunch.switches, ['disable-gpu-compositing', 'disable-gpu'])
  assert.equal(afterRelaunch.abandoned, false, '运行期崩的那一轮已经画过界面（哨兵撤过），不是「启动暴毙」')
  assert.equal(afterRelaunch.softAlready, false)
  const three = gpuAfterCrash(two, T0 + 6000)
  assert.equal(shouldRelaunchForGpu(two, three, 'linux'), false, '已经 soft 还崩：只记日志，不再重启')
  assert.equal(three.soft, true)
  // 非 Linux 从不因 GPU 子进程崩重启壳
  assert.equal(shouldRelaunchForGpu(one, two, 'win32'), false)
  assert.equal(shouldRelaunchForGpu(one, two, 'darwin'), false)
})

test('窗口期口径：跨过 GPU_CRASH_WINDOW_MS 从头数；启动暴毙同样按窗口算', () => {
  const old = { version: 2, count: 5, at: T0, soft: false, booting: false, bootStartedAt: 0 }
  assert.deepEqual(gpuAfterCrash(old, T0 + GPU_CRASH_WINDOW_MS + 1), { version: 2, count: 1, at: T0 + GPU_CRASH_WINDOW_MS + 1, soft: false, booting: false, bootStartedAt: 0 })
  assert.equal(gpuAfterCrash(old, T0 + 1000).count, 6)
  assert.equal(gpuAfterBootCrash(gpuBootSentinel(old, T0 + 1000), T0 + 2000).count, 6)
  const far = gpuAfterBootCrash({ ...old, booting: true }, T0 + GPU_CRASH_WINDOW_MS + 1)
  assert.equal(far.count, 1)
  assert.equal(far.soft, true, '启动暴毙阈值是 1：窗口多久都照样降级')
})

test('界面画出来了就清零计数、撤哨兵；soft 保留（软渲染能一直用，不必来回切）', () => {
  const crashed = gpuAfterCrash(emptyGpuState(T0), T0 + 1)
  const healthy = gpuAfterHealthyLoad(crashed, T0 + 5000)
  assert.deepEqual(healthy, { version: 2, count: 0, at: T0 + 5000, soft: false, booting: false, bootStartedAt: 0 })
  const soft = gpuAfterCrash(gpuAfterCrash(emptyGpuState(T0), T0 + 1), T0 + 2)
  assert.equal(gpuAfterHealthyLoad(soft, T0 + 9000).soft, true)
  assert.equal(gpuAfterHealthyLoad(gpuBootSentinel(soft, T0 + 100), T0 + 9000).booting, false)
})

test('开关只在 Linux 且已降级时追加：两个都带（合成 + 光栅化都不走 GPU）', () => {
  const soft = { version: 2, count: 2, at: 0, soft: true, booting: false, bootStartedAt: 0 }
  assert.deepEqual(gpuSwitches(soft, 'linux'), ['disable-gpu-compositing', 'disable-gpu'])
  assert.deepEqual(gpuSwitches(soft, 'linux'), [...GPU_SOFT_SWITCHES])
  assert.deepEqual(gpuSwitches(soft, 'win32'), [], 'Windows 的 GPU 崩是另一类问题：不在这里默默关掉硬件加速')
  assert.deepEqual(gpuSwitches(soft, 'darwin'), [])
  assert.deepEqual(gpuSwitches(emptyGpuState(), 'linux'), [], '没降级就一个开关都不加')
})

// ---- main.ts 接线：判定留在 gpu-heal.ts，这里只核对顺序与入口都在（接线掉了，纯逻辑再对也不会被调用） ----
const at = (needle) => {
  const i = mainSource.indexOf(needle)
  assert.ok(i >= 0, `main.ts 里少了：${needle}`)
  return i
}

test('main.ts：开关在 ready 之前加、哨兵在建窗之前落、did-finish-load / will-quit 撤哨兵', () => {
  // 启动期判定（含「上次没出帧暴毙 → 这轮软渲染」）必须在 app ready 之前，否则 appendSwitch 不生效
  assert.ok(at('const gpuOnBoot = readGpuState()') < at('const gpuBoot = gpuBootPlan(gpuOnBoot'), '先读标记再判定')
  assert.ok(at('const gpuBoot = gpuBootPlan(gpuOnBoot') < at('app.whenReady()'), '启动期判定 + 开关必须早于 app.whenReady')
  assert.ok(at('app.commandLine.appendSwitch(s)') < at('app.whenReady()'), '开关必须在 ready 之前加到 commandLine 上')
  assert.match(mainSource, /for \(const s of gpuBoot\.switches\) app\.commandLine\.appendSwitch\(s\)/)
  // 哨兵：createWindow 里、new BrowserWindow 之前，同步写盘
  // 哨兵必须用启动时算好的 gpuBoot.state：重读磁盘会丢掉 gpuBootPlan 刚算出的 soft/count
  //（真机实测第 3 次启动丢软渲染开关，GPU 坏机器会隔一次崩一次）
  assert.ok(at('gpuBootSentinel(gpuBoot.state, Date.now())') < at('new BrowserWindow('), '哨兵必须在建窗之前落盘')
  assert.ok(at('function createWindow()') < at('gpuBootSentinel(gpuBoot.state, Date.now())'), '哨兵写在 createWindow 里')
  assert.ok(!mainSource.includes('gpuBootSentinel(readGpuState()'), '哨兵不许再重读磁盘（会丢 soft/count）')
  // 同步 + fsync：缓冲里的那几十字节会被 SIGTRAP 一起带走
  assert.ok(at('openSync(gpuStateFile') < at('writeSync(fd') && at('writeSync(fd') < at('fsyncSync(fd'), '写盘顺序：open → write → fsync → close')
  assert.ok(at('fsyncSync(fd)') < at('const gpuBoot = gpuBootPlan'), 'writeGpuState 函数体在启动判定之前定义')
  // 运行期：只认 GPU 子进程，累计 + 翻 soft 时 relaunch
  assert.match(mainSource, /d\.type !== 'GPU'/, '只认 GPU 进程：渲染进程崩走 render-process-gone 那一套')
  assert.match(mainSource, /gpuAfterCrash\(prev, Date\.now\(\)\)/, 'child-process-gone 里要累计')
  assert.match(mainSource, /shouldRelaunchForGpu\(prev, next\)/, '翻成 soft 的那一次要重启自己')
  assert.match(mainSource, /gpuAfterHealthyLoad/, 'did-finish-load 里清零计数、撤哨兵')
  assert.match(mainSource, /gpuAfterQuit/, 'will-quit 里撤哨兵（正常退出不误判）')
  // 壳自己的启动底（data: 页）画出来不算「界面出来了」
  assert.match(mainSource, /const isSplashUrl = \(url: string\): boolean => url\.startsWith\('data:'\)/)
  assert.match(mainSource, /if \(!isSplashUrl\(win\.webContents\.getURL\(\)\)\)/)
  assert.ok(
    at('app.on(\'will-quit\'') < at('gpuAfterQuit(state)'),
    'will-quit 里撤哨兵',
  )
  assert.equal(/gpuSoftSwitches/.test(mainSource), false, '旧的「启动期只读标记」那一套已由 gpuBootPlan 取代')
})
