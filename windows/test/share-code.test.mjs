import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readFileSync } from 'node:fs'
import { shareCode, shareFrom, shareInvite, HISTORIC_PREFIXES } from '../dist/share-code.js'

// 历史前缀不在这里写死：唯一真源是 core/src/pam/data/pre_rename_identity.json，
// 本端把要认的那几个前缀导出成 HISTORIC_PREFIXES（随包发布、读不到那张表），这里先钉住两者一致。
const OLD = HISTORIC_PREFIXES[0]
const identity = JSON.parse(readFileSync(new URL('../../core/src/pam/data/pre_rename_identity.json', import.meta.url), 'utf8'))

test('share links preserve their code before navigation drops URL fragments', () => {
  const code = 'FAMILIAR-1TC2-CZP1-2XGX-FCD5'
  assert.equal(shareCode(`https://familiar.example/s#${code}&amt=10M`), code)
  assert.equal(shareCode(`familiar://share#${code}`), code)
  assert.equal(shareCode('not a share code'), null)
  assert.equal(shareInvite(`familiar://share#${code}&from=%E5%B0%8F%E6%9D%8E`), `${code}&from=%E5%B0%8F%E6%9D%8E`)
})

// 7 端同一份字符类（ops/ci/gen_codes.py 的 SEP_CLASS）：空白 + ASCII -、U+2010…U+2013、U+2212、U+FF0D（全角 －）。
// U+2011 是旧版网页 keepCodeText 的产物，实际踩坑的就是它；U+2014（em dash）与 U+FF0F（全角斜杠）不是连字符，不折。
test('连字符变体 + 历史前缀：整段中文邀请也认，出口一律 FAMILIAR-…', () => {
  assert.deepEqual([...HISTORIC_PREFIXES], identity.share_code_prefixes, '本端要认的历史前缀 = 身份表 share_code_prefixes')
  const code = 'FAMILIAR-E8NV-PH5G-R4XP-2HH6'
  assert.equal(shareCode(`老王送了你 10M 的算力：FAMILIAR\u2011E8NV\u2011PH5G\u2011R4XP\u20112HH6 ，打开 Familiar 粘贴就行`), code)
  assert.equal(shareCode('FAMILIAR\uFF0DE8NV\uFF0DPH5G\uFF0DR4XP\uFF0D2HH6'), code)
  assert.equal(shareCode('FAMILIAR\u2010E8NV\u2012PH5G\u2013R4XP\u22122HH6'), code)
  assert.equal(shareCode(`${OLD}-E8NV-PH5G-R4XP-2HH6`), code)
  assert.equal(shareCode(`${OLD.toLowerCase()}\u2011e8nv\u2011ph5g\u2011r4xp\u20112hh6`), code)
  assert.equal(shareCode(`Hi，我送了你 10M 的额度：${OLD}\u2011E8NV\u2011PH5G\u2011R4XP\u20112HH6 快点在 Familiar 里用吧`), code)
  // 前缀宽容不等于本体宽容
  assert.equal(shareCode(`${OLD}-E8NV-PH5G-R4XP`), null)
  // 不折的两条
  assert.equal(shareCode('FAMILIAR\u2014E8NV\u2014PH5G\u2014R4XP\u20142HH6'), null)
  assert.equal(shareCode('FAMILIAR\uFF0FE8NV\uFF0FPH5G\uFF0FR4XP\uFF0F2HH6'), null)
})

// A9：剪贴板桥以前把「&from=<署名>」拼进 code 字段，页面认得住口令却永远取不到署名（确认框写「一位朋友」）。
test('clipboard.share_code 的口令与署名分开取', () => {
  const raw = `https://familiar.example/s#${OLD}\u2011E8NV\u2011PH5G\u2011R4XP\u20112HH6&from=%E5%B0%8F%E6%9D%8E`
  assert.equal(shareCode(raw), 'FAMILIAR-E8NV-PH5G-R4XP-2HH6')
  assert.equal(shareFrom(raw), '小李')
  assert.equal(shareFrom('FAMILIAR-E8NV-PH5G-R4XP-2HH6'), null)
  assert.equal(shareFrom(`FAMILIAR-E8NV-PH5G-R4XP-2HH6&from=${encodeURIComponent('  张 三  ')}`), '张 三')
  assert.equal(shareFrom(`FAMILIAR-E8NV-PH5G-R4XP-2HH6&from=${'a'.repeat(30)}`), 'a'.repeat(20))
  // 老调用点（深链 / 暂存）仍拿得到一整条
  assert.equal(shareInvite(raw), 'FAMILIAR-E8NV-PH5G-R4XP-2HH6&from=%E5%B0%8F%E6%9D%8E')
  assert.equal(shareInvite(`${OLD}-E8NV-PH5G-R4XP-2HH6`), 'FAMILIAR-E8NV-PH5G-R4XP-2HH6')
})

// ---- 契约 4：没带前缀、只贴了 16 位本体的口令也认（严格三条，宁可漏认不误认）----
test('裸本体：只贴 16 位也认，出口仍是规范 FAMILIAR-XXXX-…', () => {
  const code = 'FAMILIAR-E8NV-PH5G-R4XP-2HH6'
  assert.equal(shareCode('E8NV-PH5G-R4XP-2HH6'), code)
  assert.equal(shareCode('E8NVPH5GR4XP2HH6'), code, '连分组连字符都不带的 16 位连写')
  assert.equal(shareCode('e8nv\u2011ph5g\u2011r4xp\u20112hh6'), code, '小写 + U+2011（旧版网页产物）也认')
  assert.equal(shareCode('口令是 e8nv ph5g r4xp 2hh6 吧'), null, '组间空白不折：会把前后两截拼成伪口令')
  assert.equal(shareCode('我分你 10M：E8NV-PH5G-R4XP-2HH6。'), code, '中文句末标点之后仍认')
  assert.equal(shareCode('familiar://share#E8NVPH5GR4XP2HH6'), code, '自家深链的 # 之后')
  assert.equal(shareCode('code=E8NVPH5GR4XP2HH6'), code, '?code= 这种自家查询写法')
  assert.equal(shareInvite('E8NV-PH5G-R4XP-2HH6&from=%E5%B0%8F%E6%9D%8E'), `${code}&from=%E5%B0%8F%E6%9D%8E`)
})

test('裸本体不许误认：纯数字、位数不对、夹在网址 / 更长的串里都不算', () => {
  assert.equal(shareCode('1234567812345678'), null, '16 位纯数字是订单号 / 卡号 / 时间戳')
  assert.equal(shareCode('0000-1111-2222-3333'), null, '折完仍是纯数字')
  assert.equal(shareCode('E8NV-PH5G-R4XP-2HH'), null, '15 位')
  assert.equal(shareCode('E8NVPH5GR4XP2HH67'), null, '17 位')
  assert.equal(shareCode('XE8NV-PH5G-R4XP-2HH6'), null, '紧贴字母')
  assert.equal(shareCode('E8NV-PH5G-R4XP-2HH6X'), null, '后面紧贴字母')
  assert.equal(shareCode('https://familiar.example/i/E8NVPH5GR4XP2HH6'), null, '网址路径里的一段不当成口令')
  assert.equal(shareCode('E8NV-PH5G-R4XP-2HHU'), null, 'U 不在 Crockford 字节表里（口令本体不会出现 U）')
  assert.equal(shareCode('not a share code'), null)
})
