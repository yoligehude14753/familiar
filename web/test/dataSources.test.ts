// 干什么：设置 › 数据源和记忆页「正在读」的纯逻辑（lib/sources，docs/design/portrait.md §D.1、§D.3）——名字、按平台分组、
//         进度文案（图片源按张数、跳过的、在等什么、读到底了；其他源按条数）、数据源页的状态、「正在读」列哪些源。
// 怎么跑：web/test/run_all.sh dataSources
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { deviceRows, groupSources, hasRead, imageSetting, permView, progressParts, sourceIcon, sourceStatus, sourceTitle, type Progress, type Source } from '../src/lib/sources'

const src = (over: Partial<Source> = {}): Source => ({
  source: 'mac.safari_history', platform: 'macos', origin: 'browser:mac.safari_history', label: 'Safari 浏览记录', state: 'idle', permission: 'granted',
  read_enabled: true, sync_enabled: true, last_synced_at: 1, items_count: 0, observations: 1234, pending: 0, error: null, progress: null, ...over,
})
const prog = (over: Partial<Progress> = {}): Progress => ({ done: 120, total: 3400, skipped: 0, oldest_at: null, state: 'reading', wait: null, ...over })
const n = (x: number) => `N${x}`

test('名字用 Core 给的 label，没有（或只有空白）就显示源 id', () => {
  assert.equal(sourceTitle(src()), 'Safari 浏览记录')
  assert.equal(sourceTitle({ source: 'win.something_new' }), 'win.something_new')
  assert.equal(sourceTitle({ source: 'android.sms', label: '  ' }), 'android.sms')
})

test('图标：图片源、浏览记录、通讯录各有图标，不认识的用文件', () => {
  assert.equal(sourceIcon({ source: 'android.screenshots', origin: 'image:android.screenshots' }), 'image')
  assert.equal(sourceIcon(src()), 'globe')
  assert.equal(sourceIcon({ source: 'android.contacts', origin: 'device:android.contacts' }), 'people')
  assert.equal(sourceIcon({ source: 'android.apps', origin: 'app:android.apps' }), 'grid')
  assert.equal(sourceIcon({ source: 'x.y', origin: 'weird:x.y' }), 'file')
  assert.equal(sourceIcon({ source: 'x.y' }), 'file')
})

test('按平台分组：手机、Mac、Windows 电脑、这台电脑上的 Familiar，不认识的平台排最后；组内保持 Core 给的顺序', () => {
  const g = groupSources([
    src({ source: 'agent.claude_code', platform: 'core' }), src({ source: 'mac.screenshots' }), src({ source: 'zzz.a', platform: 'zzz' }),
    src({ source: 'android.screenshots', platform: 'android' }), src({ source: 'mac.pictures' }), src({ source: 'android.pictures', platform: 'android' }),
  ])
  assert.deepEqual(g.map((x) => x.key), ['android', 'macos', 'core', 'zzz'])
  assert.deepEqual(g.map((x) => x.label), ['手机', 'Mac', '这台电脑上的 Familiar', 'zzz'])
  assert.deepEqual(g[0].items.map((x) => x.source), ['android.screenshots', 'android.pictures'])
  assert.deepEqual(g[1].items.map((x) => x.source), ['mac.screenshots', 'mac.pictures'])
  assert.deepEqual(groupSources([]), [])
})

// 用户实机反馈：「还有『Familiar 主机』，这种绝对不应该出现的文本」。
// 「主机」不是用户词（docs/design/glossary.md §1：指 Familiar 本体写「Familiar」；要分清机器写「这台电脑上的 Familiar」），
// 而且它是分组标题，用户第一眼就会读到。这里把它钉死在数据源页这一层：改词只许改成一个不含内部词的说法。
test('分组标题里不许出现内部词（主机 / Core / 中继 / 本机核 / 配对码）', () => {
  const BANNED = ['主机', 'Core', 'core', '中继', '本机核', '配对码', 'token', 'Token']
  const g = groupSources([{ platform: 'android' }, { platform: 'ios' }, { platform: 'macos' }, { platform: 'windows' }, { platform: 'core' }])
  for (const { label } of g) {
    for (const bad of BANNED) assert.ok(!label.includes(bad), `分组标题「${label}」里出现了内部词「${bad}」`)
  }
  assert.equal(g.find((x) => x.key === 'core')?.label, '这台电脑上的 Familiar', 'core 组的标题就按术语表：要分清机器时写「这台电脑上的 Familiar」')
})

test('iPhone 单独一组排在安卓手机后面；没授权时说去 iPhone 设置里开', () => {
  const g = groupSources([src({ source: 'mac.pictures' }), src({ source: 'ios.photos', platform: 'ios' }), src({ source: 'android.sms', platform: 'android' })])
  assert.deepEqual(g.map((x) => x.key), ['android', 'ios', 'macos'])
  assert.equal(g[1].label, 'iPhone')
  assert.equal(sourceStatus(src({ source: 'ios.calendar', platform: 'ios', permission: 'denied', observations: 0 })).text, '还没有授权，在 iPhone 的「设置 › Familiar」里允许')
  assert.equal(sourceIcon({ source: 'ios.reminders', origin: 'device' }), 'calendar')
})

test('图片源的进度：已读 / 一共、跳过的、在等什么、读到底了', () => {
  assert.deepEqual(progressParts({ progress: prog() }, n), ['已读 N120 / N3400 张'])
  assert.deepEqual(progressParts({ progress: prog({ skipped: 6 }) }, n), ['已读 N120 / N3400 张', '其中 N6 张因为是验证码、付款码这类没有读'])
  assert.deepEqual(progressParts({ progress: prog({ state: 'waiting', wait: 'wifi' }) }), ['已读 120 / 3400 张', '连上 Wi-Fi 后继续'])
  assert.deepEqual(progressParts({ progress: prog({ state: 'waiting', wait: 'charging' }) }), ['已读 120 / 3400 张', '充电或熄屏时继续'])
  assert.deepEqual(progressParts({ progress: prog({ done: 0, total: 0, state: 'waiting', wait: 'permission' }) }), ['还没给相册权限'])
  assert.deepEqual(progressParts({ progress: prog({ state: 'waiting', wait: 'moon' }) }), ['已读 120 / 3400 张'])  // 不认识的等待原因不写
  assert.deepEqual(progressParts({ progress: prog({ done: 214, total: 214, skipped: 2, state: 'done' }) }), ['已读 214 / 214 张', '其中 2 张因为是验证码、付款码这类没有读', '读到底了，有新图会接着读'])
  assert.deepEqual(progressParts({ progress: prog({ done: 9, total: 0 }) }), ['已读 9 张'])       // 设备没报一共多少张
  assert.deepEqual(progressParts({ progress: prog({ done: 50, total: 40 }) }), ['已读 40 / 40 张']) // 已读不会比一共多
  // 图片源有 progress 就只看 progress，不把现存条数再说一遍
  assert.deepEqual(progressParts({ progress: prog(), observations: 99, pending: 3 }), ['已读 120 / 3400 张'])
  // 其他 AI 工具的会话：Core 拼好的进度原样显示，不再拼「读到 N 条」
  assert.deepEqual(progressParts({ progress_text: '已读 1,204 个会话，最早到 2025年3月2日', observations: 99, pending: 3 }), ['已读 1,204 个会话，最早到 2025年3月2日'])
  const agent: Source = { source: 'agent.codex', platform: 'macos', state: 'idle', permission: 'not_required', read_enabled: true, last_synced_at: null, progress_text: '正在从新往旧读：已读 3 个会话，读到 2026年11月1日' }
  assert.equal(sourceStatus(agent).text, '正在从新往旧读：已读 3 个会话，读到 2026年11月1日')
  assert.equal(sourceStatus({ ...agent, read_enabled: false, observations: 5 }).text, '读取已关 · 之前读到的内容还在')
})

test('没有「全部读完」这种说法', () => {
  const all = [prog({ state: 'done', done: 10, total: 10 }), prog({ state: 'reading' }), prog({ state: 'waiting', wait: 'wifi' })].flatMap((p) => progressParts({ progress: p }))
    .concat(progressParts({ observations: 5 }), progressParts({ observations: 5, pending: 2 }))
  for (const s of all) assert.doesNotMatch(s, /读完|完成/)
})

test('其他源的进度：读到多少条、还有多少在整理；什么都没读到是空的', () => {
  assert.deepEqual(progressParts({ observations: 1234, pending: 0 }, n), ['读到 N1234 条'])
  assert.deepEqual(progressParts({ observations: 1234, pending: 40 }, n), ['读到 N1234 条', '还有 N40 条在整理'])
  assert.deepEqual(progressParts({ observations: 0, pending: 0 }), [])
  assert.deepEqual(progressParts({}), [])
  assert.deepEqual(progressParts({ progress: null, observations: 3 }), ['读到 3 条'])
})

test('读到过东西：其他源看条数，图片源还看已读张数（全被跳过也算读过）', () => {
  assert.equal(hasRead({ observations: 1 }), true)
  assert.equal(hasRead({ observations: 0, progress: prog({ done: 3 }) }), true)
  assert.equal(hasRead({ observations: 0, progress: prog({ done: 0 }) }), false)
  assert.equal(hasRead({}), false)
})


test('授权：已授权 / 不需要算好的；被拒和没问过要去授权；受限单独说', () => {
  assert.equal(permView('granted'), 'ok')
  assert.equal(permView('not_required'), 'ok')
  assert.equal(permView('denied'), 'needed')
  assert.equal(permView('not_determined'), 'needed')
  assert.equal(permView('restricted'), 'restricted')
})

test('数据源页的状态：没有这个来源 > 授权 > 读取已关 > 上次没读成 > 正在读 > 进度', () => {
  assert.deepEqual(sourceStatus(src(), n), { text: '读到 N1234 条' })
  assert.deepEqual(sourceStatus(src({ observations: 0 })), { text: '还没读到内容' })
  assert.deepEqual(sourceStatus(src({ state: 'syncing', pending: 12 })), { text: '正在读 · 读到 1234 条 · 还有 12 条在整理' })
  assert.deepEqual(sourceStatus(src({ state: 'error', error: 'EPERM: operation not permitted' })), { text: '上次没读成 · 读到 1234 条', tone: 'warn' })  // 报错原文不上屏
  assert.deepEqual(sourceStatus(src({ read_enabled: false })), { text: '读取已关 · 之前读到的内容还在' })
  assert.deepEqual(sourceStatus(src({ read_enabled: false, observations: 0 })), { text: '读取已关' })
  assert.deepEqual(sourceStatus(src({ permission: 'denied', observations: 0 })), { text: '还没有授权，在 Mac 的「系统设置 › 隐私与安全性」里允许', tone: 'warn' })
  assert.deepEqual(sourceStatus(src({ platform: 'android', permission: 'not_determined', observations: 0 })), { text: '还没有授权，在手机上的 Familiar 里允许', tone: 'warn' })
  assert.deepEqual(sourceStatus(src({ platform: 'core', permission: 'denied', observations: 7 })), { text: '还没有授权 · 读到 7 条', tone: 'warn' })
  assert.deepEqual(sourceStatus(src({ permission: 'restricted', observations: 0 })), { text: '被系统限制了，读不了', tone: 'warn' })
  assert.deepEqual(sourceStatus(src({ state: 'unavailable', permission: 'denied' })), { text: '这台设备上没有这个来源' })
  // 图片源：没授权时不再重复「还没给相册权限」；授权了就是进度
  assert.deepEqual(sourceStatus(src({ platform: 'android', permission: 'denied', observations: 0, progress: prog({ done: 0, total: 0, state: 'waiting', wait: 'permission' }) })),
    { text: '还没有授权，在手机上的 Familiar 里允许', tone: 'warn' })
  assert.deepEqual(sourceStatus(src({ observations: 318, progress: prog({ done: 326, total: 2140, skipped: 8, state: 'waiting', wait: 'wifi' }) })),
    { text: '已读 326 / 2140 张 · 其中 8 张因为是验证码、付款码这类没有读 · 连上 Wi-Fi 后继续' })
})

test('读图设置：自己的模型正常读图不显示提示，云端读图只留开关与受限说明', () => {
  assert.equal(imageSetting(null), null)
  assert.equal(imageSetting({ compute: 'none', cloud: 'allow' }), null)
  assert.equal(imageSetting({ compute: 'own', cloud: 'allow', vision: true }), null)
  assert.equal(imageSetting({ compute: 'own', cloud: 'allow' }), null)
  assert.match(imageSetting({ compute: 'own', cloud: 'allow', vision: false })!.text, /看不了图/)
  const shared = imageSetting({ compute: 'shared', cloud: 'allow', vision: true, waiting: 'shared' })!
  assert.match(shared.text, /朋友/); assert.equal(shared.toggle, null)
  assert.equal(imageSetting({ compute: 'cloud', cloud: 'allow', vision: true })!.toggle, true)
  assert.equal(imageSetting({ compute: 'cloud', cloud: 'deny', vision: true })!.toggle, false)
  const blind = imageSetting({ compute: 'cloud', cloud: 'allow', vision: false })!
  assert.equal(blind.toggle, null)
})

test('同一来源在两台以上设备上：每台一行，各自进度和开关；只有一台不另列', () => {
  const d = (id: string, over = {}) => ({ device_id: id, name: id === 'm1' ? 'MacBook' : '', observations: 0, read_enabled: true, ...over })
  assert.deepEqual(deviceRows(src({ devices: [d('m1')] })), [])
  assert.deepEqual(deviceRows(src({ devices: [d('m1', { progress_text: '已读 3 个会话' }), d('m2', { observations: 12 }), d('m3', { read_enabled: false, observations: 5 })] }), (n) => `N${n}`), [
    { id: 'm1', name: 'MacBook', on: true, text: '已读 3 个会话' },
    { id: 'm2', name: 'm2', on: true, text: '读到 N12 条' },
    { id: 'm3', name: 'm3', on: false, text: '这台已关，之前读到的内容还在' },
  ])
})
