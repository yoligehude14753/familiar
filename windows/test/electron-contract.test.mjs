// Electron 契约漏网收清（agy-review.md #5 / #6）：三条都在壳这一层，页面上看不见、单测里也最容易漏。
//   ① bridge.ts 补 `share.pending.get`（与 macOS WebView.swift 同构）：Core 就绪后页面把首次打开时记下的口令取回去兑换；
//   ② update.ts 问本机核的 /v1/app/manifest（以及本机核自己的安装包）带 `X-Pam-Local`（B1 / 跨路契约第 1 条，
//      W01 之后回环也要口令，不带一律 401）；别的入口绝不带；
//   ③ local-core.ts 的 isDeviceLimit / shouldClearSession 死代码清掉（判定口径只在页面那一层与 macOS CoreClient 有一份）。
//
// bridge.ts 与 main.ts 都 import electron，plain node 里跑不起来，所以这两条按源码核对（接线掉了，逻辑再对也没人调）；
// update.ts 不依赖 Electron，直接拿假 fetch 真跑一遍请求。
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import * as path from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { Updater } from '../dist/update.js'
import * as localCore from '../dist/local-core.js'

const here = path.dirname(fileURLToPath(import.meta.url))
const read = (rel) => readFileSync(path.join(here, '..', 'src', rel), 'utf8')
const bridgeSource = read('bridge.ts')
const mainSource = read('main.ts')
const localCoreSource = read('local-core.ts')
const updateSource = read('update.ts')

const LOCAL = 'http://127.0.0.1:18820'
const REMOTE = 'https://entry.example'

/** 假 Core / 假下载站：记下每条请求带的头，manifest 报 build 12（比本机 11 新） */
function recorder(bytes) {
  const seen = []
  const fetched = async (url, init) => {
    seen.push({ url, headers: init?.headers, signal: !!init?.signal })
    if (url.includes('/manifest')) {
      return new Response(JSON.stringify({
        version: '0.5.0+12', build: 12, url: '/v1/app/windows-zh-12.exe',
        sha256: createHash('sha256').update(bytes).digest('hex'), size: bytes.length,
      }))
    }
    return new Response(bytes)
  }
  return { seen, fetched }
}
const updaterDir = () => mkdtempSync(path.join(tmpdir(), 'familiar-upd-contract-'))
const headerOf = (req) => (req.headers && req.headers['X-Pam-Local']) || null

test('① bridge.ts：share.pending.get 回 { code: loadPendingShare() }（以前落进 default 回「未知消息」，桌面端取不回口令）', () => {
  assert.match(bridgeSource, /case 'share\.pending\.get':/)
  // 形状必须与 macOS 一致：{code}（没有就是 null，loadPendingShare 的返回类型），不能包成 {ok, code}
  assert.match(bridgeSource, /case 'share\.pending\.get':[^}]*?return \{ code: loadPendingShare\(\) \}/s)
  assert.match(bridgeSource, /loadPendingShare,/, 'loadPendingShare 必须在 store 的导入列表里')
  // 同一个 switch 里 set / clear 已有，get 就是它们缺的那一条
  const i = bridgeSource.indexOf("case 'share.pending.get':")
  assert.ok(i < bridgeSource.indexOf("case 'share.pending.set':"), 'get 排在 set 前（与 macOS 的顺序一致）')
  assert.ok(bridgeSource.indexOf("case 'share.pending.get':") < bridgeSource.indexOf('default:'), '必须在 default 之前被认领')
})

test('② update.ts：问本机核的 manifest 与安装包都带 X-Pam-Local，别的入口一个都不带', async () => {
  const bytes = Buffer.from('installer 12')
  const local = recorder(bytes)
  const u = new Updater({
    dir: updaterDir(), build: 11, locale: 'zh', fetch: local.fetched,
    localHeaders: (url) => (url.startsWith(LOCAL) ? { 'X-Pam-Local': 'loopback-token' } : {}),
  })
  assert.equal((await u.check(LOCAL)).state, 'ready')
  const manifest = local.seen.find((r) => r.url.includes('/manifest'))
  assert.equal(manifest.headers?.['X-Pam-Local'], 'loopback-token', '本机核的 manifest 必须带口令（不带就 401，桌面上永远问不到更新）')
  assert.equal(manifest.signal, true, '口令不改变超时：signal 照旧')
  const pkg = local.seen.find((r) => r.url.endsWith('/v1/app/windows-zh-12.exe'))
  assert.equal(pkg.headers?.['X-Pam-Local'], 'loopback-token', '本机核自己的包目录同样要口令（与 macOS 从本机核下包一致）')

  // 远端入口：即使给了 localHeaders，也不该有口令跑出去（main.ts 按 sameOrigin(url, localCore.url) 掏空）
  const remote = recorder(bytes)
  const r = new Updater({
    dir: updaterDir(), build: 11, locale: 'zh', fetch: remote.fetched,
    localHeaders: (url) => (url.startsWith(LOCAL) ? { 'X-Pam-Local': 'loopback-token' } : {}),
  })
  assert.equal((await r.check(`${REMOTE}/`)).state, 'ready')
  assert.equal(remote.seen.every((x) => headerOf(x) === null), true, '口令是这台机器这次 Core 进程的，跑到中继 / 公网就是泄漏')

  // 没注入 localHeaders（别的 host / 测试替身）：请求照旧发，只是不带口令
  const bare = recorder(bytes)
  const b = new Updater({ dir: updaterDir(), build: 11, locale: 'zh', fetch: bare.fetched })
  assert.equal((await b.check(`${REMOTE}/`)).state, 'ready')
  assert.equal(bare.seen.every((x) => headerOf(x) === null), true)

  // 注入方自己抛错也不能把查更新整条打掉
  const boom = recorder(bytes)
  const t = new Updater({
    dir: updaterDir(), build: 11, locale: 'zh', fetch: boom.fetched,
    localHeaders: () => { throw new Error('core.json 读不出来') },
  })
  assert.equal((await t.check(`${REMOTE}/`)).state, 'ready')
})

test('② main.ts：口令只按「是不是本机核」注入，值取自本机核数据目录的 core.json', () => {
  assert.match(mainSource, /localHeaders: \(url\) => \(sameOrigin\(url, localCore\.url\) \? pamLocalHeaders\(localCore\.layout\.home\) : \{\}\)/,
    '注入点只有这一处：目标是本机核才给 token，其余入口空对象')
  assert.match(mainSource, /pamLocalHeaders/, 'pamLocalHeaders 要从 local-core 导入')
  assert.match(updateSource, /localHeaders\?: \(url: string\) => Record<string, string>/, 'update.ts 的选项形状')
  assert.match(updateSource, /private headersFor\(url: string\): Record<string, string>/, '取头的唯一实现')
  assert.equal((updateSource.match(/this\.headersFor\(/g) ?? []).length, 2, 'manifest + download 两处调用，取头只走这一个方法')
})

test('③ local-core.ts：isDeviceLimit / shouldClearSession 死代码已清掉（判定留在页面与 macOS CoreClient）', () => {
  // 源码里只许剩一段说明性的注释，绝不能再有导出（注释里点名是为了让下一个想加回来的人先看到「为什么删」）
  const declares = (name) => new RegExp(`^export (?:function|const) ${name}\\b`, 'm').test(localCoreSource)
  assert.equal(declares('isDeviceLimit'), false, '没有任何调用方的死代码：留着会让「谁清会话」写两份')
  assert.equal(declares('shouldClearSession'), false)
  assert.equal(declares('DEVICE_LIMIT_CODE'), false, '只被那两个函数用到的常量一起清')
  assert.match(localCoreSource, /这里以前还导出过 isDeviceLimit \/ shouldClearSession/, '删掉的理由留在原地，避免又被加回来')
  // 运行时也确认它们没被编译出来（防止 dist 里还留着旧构建）
  assert.equal(localCore.isDeviceLimit, undefined)
  assert.equal(localCore.shouldClearSession, undefined)
  assert.equal(localCore.DEVICE_LIMIT_CODE, undefined)
  // 留下的必须是壳真正在用的那一条：本机核口令
  assert.equal(localCore.LOCAL_AUTH_HEADER, 'X-Pam-Local')
  assert.equal(typeof localCore.pamLocalHeaders, 'function')
})
