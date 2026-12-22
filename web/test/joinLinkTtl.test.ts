// 干什么：加入链接失败文案里的有效期（B-F4、U-10 之后改成 1 天）。链接有效期统一 1 天（86400 秒）：
//   设置里现生成的、终端 `pam pair`、手机「发到电脑」都是这个值。文案写「最长 …」（旧版本生成的 30 分钟链接也成立），
//   数值读同一个常量 JOIN_LINK_MAX_MIN，这里把常量和 Core / CLI / Android 的真实值逐个对上，防止再各写各的。
//   文案里一律换算成「24 小时」，不许出现「最长 1440 分钟」；也不许再写死旧的 30 分钟。
//   注意：site/ 与 macos/ 的散文（加入链接说明、Localizable.strings）由各自的闸门（site/test、macos/scripts）负责，web 这一条只钉常量与 web 侧文案。
// 怎么跑（web/ 下）：bash test/run_all.sh joinLinkTtl
// 需要：web/node_modules；从 web/ 下跑，读仓库里 core / android 的源码文本。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { JOIN_LINK_MAX_MIN, joinLinkTtlText } from '../src/lib/installHint'
import { t } from '../src/lib/i18n'

const read = (p: string) => readFileSync('../' + p, 'utf8') // run_all.sh 从 web/ 下跑
const num = (src: string, re: RegExp) => { const m = re.exec(src); if (!m) assert.ok(m, String(re)); return Number(m![1]) }

test('JOIN_LINK_MAX_MIN = 1440（1 天）= Core 允许的最长有效期（PAIRING_TTL_MAX_S）', () => {
  assert.equal(JOIN_LINK_MAX_MIN, 1440)
  assert.equal(num(read('core/src/pam/identity/auth.py'), /^PAIRING_TTL_MAX_S = (\d+)/m) / 60, JOIN_LINK_MAX_MIN)
})

test('设置里现生成的默认值（PAIRING_TTL_S）、终端 / 安装命令的加入码（PAIR_TTL_S）、手机「发到电脑」（LINK_TTL_S）都是同一个 1 天', () => {
  const cli = num(read('core/src/pam/cli.py'), /^PAIR_TTL_S = (\d+)/m)
  const android = num(read('android/app/src/main/java/dev/yoli/pam/ui/InstallHint.kt'), /const val LINK_TTL_S = (\d+)/)
  const dflt = num(read('core/src/pam/identity/auth.py'), /^PAIRING_TTL_S = (\d+)/m)
  assert.ok(cli / 60 <= JOIN_LINK_MAX_MIN && android / 60 <= JOIN_LINK_MAX_MIN)
  assert.equal(dflt, cli)
  assert.equal(dflt, android)
  assert.equal(dflt / 60, JOIN_LINK_MAX_MIN)
  assert.equal(dflt, 86400)
})

test('有效期文案换算成小时：1440 分钟说「24 小时」，不出现「1440 分钟」', () => {
  assert.equal(joinLinkTtlText(), '24 小时')
  assert.doesNotMatch(joinLinkTtlText(), /1440/)
})

test('失败文案读这个常量，不写死数字：整屏加入门说的是换算后的 24 小时', () => {
  const src = read('web/src/components/ReconnectGate.tsx')
  assert.ok(src.includes('joinLinkTtlText'), '文案走同一个换算，不在页面里写数字')
  assert.ok(!src.includes('30 分钟内有效、只能用一次'))
  assert.ok(!src.includes('1440 分钟'))
  assert.match(t('这个加入链接已经过期，或已经被用掉了（有效期最长 {0}、只能用一次），请在已登录的设备上重新生成一个。', joinLinkTtlText()), /有效期最长 24 小时/)
})

test('web 首屏与设备页也不写死有效期：都说「最长 {0}」并读同一个常量', () => {
  for (const p of ['web/src/components/FirstOpen.tsx', 'web/src/pages/Devices.tsx']) {
    const s = read(p)
    assert.ok(!/加入链接[^。\n]{0,40}30 分钟/.test(s), p + ' 还在写死 30 分钟')
  }
  assert.ok(read('web/src/components/FirstOpen.tsx').includes('joinLinkTtlText'))
  assert.ok(read('web/src/pages/Devices.tsx').includes('有效期最长 1 天'))
})
