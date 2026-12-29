// 干什么：设置信息架构的结构快照（B14 验收「设置页结构快照测试」）：根页的组与行（契约 1 的 5 组）、「法律与隐私」入口在备份与重置里（Q6）、
//   权限页不再有「其他权限」、管理页已下线（功能开关回到开发者选项的「功能模块」）、实验组只给开发者模式、法律页四段说明齐全。
//   BUG-10 / BUG-33 两栏也在这里钉住：SettingsFrame 不再自己画目录（没有 180px 的 .set-nav、没有 set-directory-btn 的 portal）。
// 怎么跑：web/node_modules/.bin/rolldown web/test/settingsIA.test.ts --file /tmp/pam-settingsIA.test.cjs --platform node --format cjs && node --test /tmp/pam-settingsIA.test.cjs
// 需要：只读仓库里的文件，不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { DEFAULT_ROWS, cleanRows, sectionsOf } from '../src/lib/settingsRows'
import { legalParts } from '../src/lib/legal'

const rd = (p: string) => readFileSync([resolve('web', p), resolve(p)].find((x) => existsSync(x))!, 'utf8')

test('根页结构快照：组 id → 行 key', () => {
  const snap = sectionsOf(cleanRows(DEFAULT_ROWS)!).map((s) => [s.id, s.rows.map((r) => r.key)])
  assert.deepEqual(snap, [
    ['main', ['memory', 'skills', 'artifacts', 'connectors', 'feed', 'goals', 'workflows']],
    ['models', ['model', 'devices', 'bots']],
    ['preferences', ['appearance', 'proactive', 'notifications']],
    ['security', ['data-sources', 'permissions', 'app-lock', 'data-controls']],
    ['about', ['report-issue', 'about']],
  ])
})

test('「法律与隐私」：数据控制页里有入口、子页四段说明齐全且不要求勾选', () => {
  assert.match(rd('src/pages/DataControls.tsx'), /go\('settings', \{ p: 'legal' \}\)/)
  assert.match(rd('src/pages/Settings.tsx'), /\{p === 'legal' && <Legal \/>\}/)
  const parts = legalParts()
  assert.deepEqual(parts.map((x) => x.title), ['你的数据放在哪', '内容会发到哪里', '分享链接的访问权限', '开源许可'])
  for (const x of parts) { assert.ok(x.body.length > 10 && x.body.length <= 140, x.title); assert.ok(!/同意|勾选/.test(x.body)) }
})

test('权限页不再有「其他权限」跳转段', () => {
  const src = rd('src/pages/Permissions.tsx')
  assert.ok(!src.includes('Elsewhere') && !src.includes('permissionsIndex'))
})

test('G1-14：通知页管理系统通知授权，其他入口只导航或提示', () => {
  const notifications = rd('src/pages/NotifyAppearance.tsx')
  assert.match(rd('src/pages/Settings.tsx'), /p === 'notifications'\) return <Notifications \/>/)
  assert.match(notifications, /useState<AuthState \| null>\(authStateSync\)/)
  assert.match(notifications, /await requestAuth\(\)/)

  const permissions = rd('src/pages/Permissions.tsx')
  assert.doesNotMatch(permissions, /key: 'notifications'/)
  assert.match(permissions, /go\('settings', \{ p: 'notifications' \}\)/)

  const proactive = rd('src/pages/ProactiveSettings.tsx')
  assert.doesNotMatch(proactive, /NotifyOffBanner|from '..\/lib\/notifyPrefs'/)
  assert.match(proactive, /href="#\/settings\?p=notifications"/)

  const devices = rd('src/pages/Devices.tsx')
  assert.doesNotMatch(devices, /\['notifications',/)
  assert.match(devices, /!mine && d\.permissions\?\.notifications/)
  assert.match(devices, /\{mine && \(\s*<button[^\n]+p: 'notifications'/)
})

test('管理页已下线（D7）：Admin / Vault 两个页面文件删掉，老链接回设置根页', () => {
  for (const p of ['src/pages/Admin.tsx', 'src/pages/Vault.tsx']) {
    assert.equal([resolve('web', p), resolve(p)].filter((x) => existsSync(x)).length, 0, `${p} 应该已经删掉`)
  }
  const settings = rd('src/pages/Settings.tsx')
  assert.match(settings, /const DROPPED_P = \[[^\]]*'admin'[^\]]*'diaries'[^\]]*'vault'/)
  assert.match(settings, /if \(p && DROPPED_P\.includes\(p\)\) return <RootRedirect \/>/)
})

test('功能开关回到开发者选项：Developer() 里有「功能模块」，实验组只给开发者模式', () => {
  const settings = rd('src/pages/Settings.tsx')
  const dev = settings.slice(settings.indexOf('function Developer()'))
  assert.match(dev, /<Modules \/>/)
  assert.ok(dev.indexOf("t('功能模块')") < dev.indexOf('<Modules />'), '「功能模块」标题在开关表上面')
  assert.match(rd('src/pages/Modules.tsx'), /experiments\.length > 0 && isDevMode\(\)/)
})

test('两栏（BUG-10 / BUG-33）：目录只剩侧栏这一份，SettingsFrame 不再画 .set-nav / set-directory-btn', () => {
  const frame = rd('src/components/SettingsFrame.tsx')
  assert.ok(!frame.includes('set-nav') && !frame.includes('set-directory-btn') && !frame.includes('createPortal'))
  assert.match(frame, /export function openSetting/)
  // 侧栏原地换成设置目录：5 组 + 固定顶栏里的「← 返回」与置顶搜索
  const side = rd('src/components/Sidebar.tsx')
  assert.match(side, /sb-set-dir/)
  assert.match(side, /aria-current=\{dir\.active === r\.key/)
  assert.match(rd('src/components/sidebar.css'), /\.sb-set-dir \.sb-row\s*\{\s*transition: none;/)
  assert.match(side, /visibleSections\(\)/)
  assert.match(side, /\{t\('返回'\)\}/)
  const top = side.slice(side.indexOf('<div className="sb-top">'), side.indexOf('{dir && <nav className="sb-navigation sb-set-dir'))
  assert.match(top, /sb-set-back/)
  assert.match(top, /sb-search/)
  const setDir = side.slice(side.indexOf('{dir && <nav className="sb-navigation sb-set-dir'))
  assert.ok(!setDir.slice(0, setDir.indexOf('</nav>')).includes('sb-set-back'), '返回已提进固定顶栏，不随设置目录滚动')
  // 主聊天（!dir）不再渲染搜索，桌面端无顶栏；移动端抽屉只留关闭按钮
  assert.match(side, /\{\(dir \|\| onNavigate\) && <div className="sb-top">/)
  assert.ok((side.match(/className="sb-search/g) ?? []).length === 1)
  assert.match(side, /\{dir && onSearch && <button className="sb-search/)
  // 设置根页在宽屏直接 replaceRoute 打开第一项，不再留大片空白
  assert.match(rd('src/pages/Settings.tsx'), /replaceRoute\('memory'\)/)
  // 1420px 三栏的断点没了，只剩「≥761px 侧栏常驻」这一个
  const hover = rd('src/lib/hover.ts')
  assert.ok(!hover.includes('SETTINGS_SPLIT_Q'))
  assert.match(hover, /export const SETTINGS_DIR_Q = '\(min-width: 761px\)'/)
})

test('设置根页不再有账号卡（D7）：称呼与回复偏好合成「提醒与偏好」组里的一行，旧链接 ?p=naming 直达合并页', () => {
  const settings = rd('src/pages/Settings.tsx')
  assert.ok(!settings.includes('function Account()') && !settings.includes('set-account'))
  assert.match(rd('src/lib/settingsRows.ts'), /appearance: \{ label: t\('称呼与回复偏好'\), icon: 'user' \}/)
  assert.match(settings, /p === 'appearance' \|\| p === 'naming'\) return <ReplyPreferences \/>/)
  // 合并页：称呼小节在最上面，下面紧跟产出偏好和回复过程中再发消息
  const notify = rd('src/pages/NotifyAppearance.tsx')
  const reply = notify.slice(notify.indexOf('export function ReplyPreferences()'))
  assert.match(reply, /<Head title=\{t\('称呼与回复偏好'\)\} \/>/)
  assert.ok(reply.indexOf("{t('称呼')}") < reply.indexOf('<NamingSettings />'))
  assert.ok(reply.indexOf('<NamingSettings />') < reply.indexOf('<OutputPref />'))
  assert.ok(reply.indexOf('<OutputPref />') < reply.indexOf('<BusySendPref />'))
})
