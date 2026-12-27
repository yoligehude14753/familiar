// 干什么：NEW-05 Linux 壳桥——Linux 桌面壳（Electron）和 Windows 壳同一套职责（会话 / 入口 / 更新走原生桥、通知由页面弹、向 Core 报 web、
//   回包内分流页、本机核安装走壳），但它不是 Mac 壳（钥匙串、本机权限页、Finder 那些 macOS 原生实现一律不出现）；
//   顺带守住「全列出的 isWindowsShell 调用点都换成了 isElectronShell」这条：漏一处，Linux 用户就在那一处走浏览器的路。
// 怎么跑（web/ 下）：bash test/run_all.sh linuxShell
// 需要：web/node_modules；不连 Core，用假的 Linux 壳桥。
import './env-stub'
import { posted } from './linuxShell-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { hasLocalCore, isElectronShell, isIosShell, isLinuxShell, isMacShell, isNative, isShellFirstOpen, isWindowsShell, shellCan } from '../src/lib/bridge'
import { deviceFamily, platform } from '../src/lib/client'
import { onAgentRelayConnected, relayEvent } from '../src/lib/agentRelay'

const g = globalThis as any
const src = (f: string) => readFileSync(f, 'utf8')

test('Linux 壳：原生桥在，算 Electron 桌面壳，但不是 Windows 壳也不是 Mac 壳', () => {
  assert.equal(isNative(), true)
  assert.equal(isLinuxShell(), true)
  assert.equal(isElectronShell(), true, 'NEW-05：Windows / Linux 共用 isElectronShell')
  assert.equal(isWindowsShell(), false)
  assert.equal(isIosShell(), false)
  assert.equal(isMacShell(), false, 'Linux 壳没有 macOS 原生实现：不能当 Mac 壳')
})

test('Linux 壳：向 Core 报 web、设备算电脑、带本机核、显示包内分流页', () => {
  assert.equal(platform(), 'web', 'CONTRACT 的 platform 只有 macos / android / ios / web：Linux 桌面按 web 进来')
  assert.equal(deviceFamily(), 'computer')
  assert.equal(shellCan('local_core'), true)
  assert.equal(hasLocalCore(), true, 'Linux 壳的本机核安装走壳的 localcore.*')
  assert.equal(isShellFirstOpen(), true, '包内分流页（app://familiar）也归壳换页面')
  g.__PAM_NATIVE__.firstOpen = false
  assert.equal(isShellFirstOpen(), false)
  g.__PAM_NATIVE__.firstOpen = true
})

test('Linux 壳：agentRelay 也挂上（壳读本机其他 AI 工具的会话 / 本机采集），不再只在 Windows 壳里生效', () => {
  let ready = 0
  const events: string[] = []
  let asked = 0
  g.pamWindows = {
    onAgentRpc: () => { asked++ },
    agentIngestReady: () => { ready++ },
    ingestEvent: (e: string) => { events.push(e) },
  }
  onAgentRelayConnected(async () => ({}))
  assert.equal(asked, 1, '把页面这边的 relayCall 交给壳')
  assert.equal(ready, 1, '告诉壳可以开始读了')
  relayEvent({ event: 'agent.status', payload: {} })
  assert.deepEqual(events, ['agent.status'], '本机采集要的事件照转；不在这张表里的不转')
})

test('全列出的 isWindowsShell 调用点都换成了 isElectronShell（Linux 壳共享这几条行为）', () => {
  const before = posted.length // bridge 模块加载时会自己问一次 update.get / app.get，那不是这几处判断发的
  for (const f of ['src/components/OtherEntry.tsx', 'src/components/UpdateMark.tsx', 'src/lib/agentRelay.ts', 'src/lib/notifyPrefs.ts', 'src/lib/client.ts']) {
    const s = src(f)
    assert.ok(!/\bisWindowsShell\b/.test(s), `${f} 不该再直接判 isWindowsShell（Linux 壳会漏掉）`)
    assert.match(s, /isElectronShell/, `${f} 改用 isElectronShell`)
  }
  const b = src('src/lib/bridge.ts')
  assert.match(b, /export const isLinuxShell = \(\) => isNative\(\) && \(window as any\)\.__PAM_NATIVE__\?\.platform === 'linux'/, 'platform=linux 才算 Linux 壳')
  assert.match(b, /export const isElectronShell = \(\) => isWindowsShell\(\) \|\| isLinuxShell\(\)/, 'NEW-05 的合成口径')
  assert.match(b, /export const isMacShell = \(\) => isNative\(\) && !isElectronShell\(\) && !isIosShell\(\)/, 'Mac 壳排除 Electron 与 iOS')
  assert.match(b, /export const isShellFirstOpen = \(\) => \(isElectronShell\(\) \|\| isMacShell\(\) \|\| isAndroidShell\(\)\) && !!\(window as any\)\.__PAM_NATIVE__\?\.firstOpen/, '包内分流页按壳判（Electron / Mac / Android），并由 firstOpen 声明')
  assert.equal(posted.length, before, '这几处判断本身不该往原生发消息')
})
