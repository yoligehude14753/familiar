import assert from 'node:assert/strict'
import { test } from 'node:test'
import { describeLink, isWebJoinLink, isWebShareLink, joinLink, redactArgs, schemeList, shareLink } from '../dist/deep-link.js'
import { shareInvite } from '../dist/share-code.js'

const JOIN = 'eyJ2IjoxLCJ0IjoiYWJjIn0'
const CODE = 'FAMILIAR-1TC2-CZP1-2XGX-FCD5'

test('join link: Windows hands the registered protocol familiar://join/#… (slash added after the host); both shapes are recognized and normalized', () => {
  // 11-15 sunny 实测：Start-Process 'familiar://join#x' 到 Familiar.exe 的命令行是 "familiar://join/#x"，旧正则 /^familiar:\/\/join#/ 认不出，点链接没反应
  assert.equal(joinLink([`familiar://join#${JOIN}`]), `familiar://join#${JOIN}`)
  assert.equal(joinLink([`familiar://join/#${JOIN}`]), `familiar://join#${JOIN}`)
  assert.equal(joinLink(['--hidden', `FAMILIAR://JOIN/#${JOIN}`]), `familiar://join#${JOIN}`)
  assert.equal(joinLink(['familiar://join']), null)
  assert.equal(joinLink(['familiar://joined#x']), null)
  assert.equal(joinLink([]), null)
})

test('share link: familiar://share/?code=… and familiar://share/#… carry the same code as the bare form', () => {
  for (const x of [`familiar://share?code=${CODE}`, `familiar://share/?code=${CODE}`, `familiar://share#${CODE}`, `familiar://share/#${CODE}`]) {
    assert.ok(shareLink([x]), x)
    assert.equal(shareInvite(shareLink([x])), CODE, x)
  }
  assert.equal(shareInvite(shareLink([`familiar://share/?code=${CODE}&from=%E5%B0%8F%E6%9D%8E`])), `${CODE}&from=%E5%B0%8F%E6%9D%8E`)
  assert.equal(shareLink(['familiar://sharex?code=1']), null)
  assert.equal(shareLink(['familiar://join/#x']), null)
})

test('the log line says what kind of link arrived but never its content (join links carry a one-time token)', () => {
  assert.equal(describeLink(['--hidden']), 'none')
  const d = describeLink([`familiar://join/#${JOIN}`])
  assert.match(d, /^join len=\d+ recognized$/)
  assert.ok(!d.includes(JOIN))
  assert.match(describeLink(['familiar://nope']), /other .*unrecognized/)
})

test('variant protocol: familiar-gov:// links (what Windows routes to the gov exe) are recognized and normalized keeping their own scheme (no rewrite to familiar://); familiar:// is not theirs', () => {
  assert.equal(joinLink([`familiar-gov://join/#${JOIN}`], 'familiar-gov'), `familiar-gov://join#${JOIN}`)
  assert.equal(joinLink([`familiar-gov://join#${JOIN}`], 'familiar-gov'), `familiar-gov://join#${JOIN}`)
  assert.equal(shareInvite(shareLink([`familiar-gov://share/?code=${CODE}`], 'familiar-gov')), CODE)
  assert.equal(joinLink([`familiar://join/#${JOIN}`], 'familiar-gov'), null)
  assert.equal(joinLink([`familiar-gov://join/#${JOIN}`]), null)
  const d = describeLink([`familiar-gov://join/#${JOIN}`], 'familiar-gov')
  assert.match(d, /^join len=\d+ recognized$/)
  assert.ok(!d.includes(JOIN))
  assert.equal(describeLink([`familiar-gov://join/#${JOIN}`]), 'none')
})

test('hyphenated schemes are matched literally: the - . + of a variant scheme stay in the pattern (scheme 里删掉 - 会把 familiar-gov 拼成 familiargov，深链就认不出来了)', () => {
  // familiar-official / familiar-official-global / familiar-par 都是连字符 scheme（profiles/*.toml 的 url_scheme）
  for (const s of ['familiar-gov', 'familiar-par', 'familiar-official', 'familiar-official-global']) {
    assert.equal(joinLink([`${s}://join#${JOIN}`], s), `${s}://join#${JOIN}`, s)
  }
  // 前缀必须整段相等：familiar-govish:// 不是 familiar-gov
  assert.equal(joinLink([`familiar-govish://join#${JOIN}`], 'familiar-gov'), null)
  assert.equal(joinLink([`familiarxgov://join#${JOIN}`], 'familiar-gov'), null)
  // . 和 +（RFC 3986 允许）当字面量，不当通配
  assert.equal(joinLink([`familiar.gov://join#${JOIN}`], 'familiar.gov'), `familiar.gov://join#${JOIN}`)
  assert.equal(joinLink([`familiarXgov://join#${JOIN}`], 'familiar.gov'), null)
})

// ---- 历史 scheme 别名（P1-2）：构建期从 core/src/pam/data/pre_rename_identity.json 的 profile_url_schemes 注入到
// build-info.json 的 variant.legacy_schemes，运行时按 [本档 protocol, ...legacySchemes] 这个集合认链接。
// 这里用假的别名（legacy-alias / legacy-two）验集合语义：真别名的字面量只存于身份表，任何源码与单测都不写
// （ops/ci/check_brand.py 对旧品牌名 fail-closed，ops/ci/ratchet_scheme.py 的深链 scheme 硬编码基线是 0）。
const ALIASES = ['familiar', 'legacy-alias', 'legacy-two']

test('legacy protocol aliases: join and share links that an older package registered are recognized too (set form), normalized to their own scheme', () => {
  for (const s of ['legacy-alias', 'legacy-two']) {
    // 系统把 join#x 规范成 join/#x，share?code= 规范成 share/?code=：旧 scheme 同样要认
    assert.equal(joinLink([`${s}://join#${JOIN}`], ALIASES), `${s}://join#${JOIN}`, s)
    assert.equal(joinLink([`${s}://join/#${JOIN}`], ALIASES), `${s}://join#${JOIN}`, s)
    // 大小写照旧不敏感，但输出用登记的写法（不是输入的大小写）
    assert.equal(joinLink([`${s.toUpperCase()}://JOIN/#${JOIN}`], ALIASES), `${s}://join#${JOIN}`, s)
    for (const x of [`${s}://share?code=${CODE}`, `${s}://share/?code=${CODE}`, `${s}://share#${CODE}`, `${s}://share/#${CODE}`]) {
      assert.equal(shareInvite(shareLink([x], ALIASES)), CODE, x)
    }
    // 日志：不再落到 none（以前只按本档协议判，旧 scheme 的链接被静默吞掉），也不含令牌正文
    const d = describeLink(['--hidden', `${s}://join/#${JOIN}`], ALIASES)
    assert.match(d, /^join len=\d+ recognized$/, s)
    assert.ok(!d.includes(JOIN), s)
    assert.match(describeLink([`${s}://share/?code=${CODE}`], ALIASES), /^share len=\d+ recognized$/, s)
  }
  // 本档 scheme 在集合里照旧优先（第一个参数命中就返回）
  assert.equal(joinLink([`legacy-alias://join#${JOIN}`, `familiar://join#${JOIN}`], ALIASES), `legacy-alias://join#${JOIN}`)
  assert.equal(joinLink([`familiar://join#${JOIN}`, `legacy-alias://join#${JOIN}`], ALIASES), `familiar://join#${JOIN}`)
})


// ---- 网页写法（统一登录后 App 与网页入口用同一份载荷）：https://<入口>#join=<b64u> 与官网 https://<域名>/s#FAMILIAR-…
const WEB_JOIN = `https://relay.example/h/abcdefghijklmnop#join=${JOIN}`
const WEB_SHARE = `https://familiar.yoliyoli.uk/s#${CODE}`

test('web entry join link (https://…#join=…) is recognized and kept as-is, so the window can load that page and let it redeem', () => {
  assert.equal(joinLink([WEB_JOIN]), WEB_JOIN)
  assert.equal(joinLink(['--hidden', WEB_JOIN]), WEB_JOIN)
  // 别的变体也认（链接是网页入口，与本档 scheme 无关），但前缀不会把 familiar:// 的链接改写成 https 或反过来
  assert.equal(joinLink([WEB_JOIN], 'familiar-gov'), WEB_JOIN)
  assert.equal(joinLink([`familiar-gov://join#${JOIN}`], 'familiar-gov'), `familiar-gov://join#${JOIN}`)
  assert.equal(isWebJoinLink(WEB_JOIN), true)
  // 没有 #join= 的普通地址、别的路径、空载荷都不是加入链接（不猜）
  for (const x of ['https://relay.example/h/abcdefghijklmnop', 'https://relay.example/h/abc#x=1', 'https://relay.example/#join=', 'http://example.com/join#x']) {
    assert.equal(joinLink([x]), null, x)
    assert.equal(isWebJoinLink(x), false, x)
  }
})

test('official share page link (https://…/s#FAMILIAR-…) carries the same code as familiar://share?code=…', () => {
  assert.equal(shareInvite(shareLink([WEB_SHARE])), CODE)
  assert.equal(shareInvite(shareLink([`${WEB_SHARE}&from=%E5%B0%8F%E6%9D%8E`])), `${CODE}&from=%E5%B0%8F%E6%9D%8E`)
  assert.equal(isWebShareLink(WEB_SHARE), true)
  // 不是 FAMILIAR- 开头 / 不是 /s 页面：不认（口令是凭证，形状不对就当没收到）
  for (const x of ['https://familiar.yoliyoli.uk/s#hello', 'https://familiar.yoliyoli.uk/download#FAMILIAR-1TC2-CZP1-2XGX-FCD5']) {
    assert.equal(shareLink([x]), null, x)
    assert.equal(isWebShareLink(x), false, x)
  }
})

test('log line and redaction cover the web shapes too: a one-time token never lands in familiar.log', () => {
  assert.match(describeLink([WEB_JOIN]), /^join len=\d+ recognized$/)
  assert.match(describeLink([WEB_SHARE]), /^share len=\d+ recognized$/)
  assert.ok(!describeLink([WEB_JOIN]).includes(JOIN))
  assert.deepEqual(redactArgs([WEB_JOIN], ALIASES), ['<link:join>'])
  assert.deepEqual(redactArgs([WEB_SHARE], ALIASES), ['<link:share>'])
  assert.deepEqual(redactArgs(['--url=https://relay.example/h/abcdefghijklmnop'], ALIASES), ['--url=https://relay.example/h/abcdefghijklmnop'])
})

test('unregistered schemes stay unrecognized even with a set of aliases (不认识就是不认识，不猜)', () => {
  for (const x of ['other-app://join#x', 'familiar-govish://join#x', 'familiarx://join#x', 'http://example.com/join#x']) {
    assert.equal(joinLink([x], ALIASES), null, x)
    assert.equal(shareLink([x], ALIASES), null, x)
  }
  assert.equal(describeLink(['other-app://join#x'], ALIASES), 'none')
  assert.equal(describeLink(['--hidden'], ALIASES), 'none')
})

test('scheme set: shape-checked and deduplicated, junk from a hand-edited build-info never reaches a regex', () => {
  assert.deepEqual(schemeList('familiar'), ['familiar'])
  assert.deepEqual(schemeList(undefined), [])
  assert.deepEqual(schemeList([]), [])
  assert.deepEqual(schemeList([' legacy-alias ', '', 'bad scheme', 'a/b', 'familiar', 'legacy-alias']), ['legacy-alias', 'familiar'])
  assert.deepEqual(schemeList(['familiar-gov', 'familiar-official-global']), ['familiar-gov', 'familiar-official-global'])
  // 空集合 = 什么都不认（不回落成某个默认 scheme）
  assert.equal(joinLink([`familiar://join#${JOIN}`], []), null)
  assert.equal(describeLink([`familiar://join#${JOIN}`], []), 'none')
})

test('startup log: every known scheme argument and any <scheme>://join#… is replaced by its kind, so a one-time token never lands in familiar.log', () => {
  assert.deepEqual(redactArgs(['--hidden', '--core-keeper'], ALIASES), ['--hidden', '--core-keeper'])
  assert.deepEqual(redactArgs([`legacy-alias://join/#${JOIN}`], ALIASES), ['<link:join>'])
  assert.deepEqual(redactArgs([`FAMILIAR://JOIN/#${JOIN}`], ALIASES), ['<link:join>'])
  assert.deepEqual(redactArgs([`legacy-two://share/?code=${CODE}`], ALIASES), ['<link:share>'])
  // 已知 scheme 但不是 join / share：整条也不留（可能是别的形状，也一样带参数）
  assert.deepEqual(redactArgs([`legacy-alias://nope`], ALIASES), ['<link:other>'])
  // 陌生 scheme 的 join：按形状也过滤（令牌同样是一次性的）
  assert.deepEqual(redactArgs([`other-app://join#${JOIN}`], ALIASES), ['<link:join>'])
  // 普通参数与普通网址原样留着
  assert.deepEqual(redactArgs(['--url=http://127.0.0.1:18820/', 'https://example.com/join'], ALIASES), ['--url=http://127.0.0.1:18820/', 'https://example.com/join'])
  const line = redactArgs(['--hidden', `legacy-alias://join/#${JOIN}`, `familiar://share/?code=${CODE}`], ALIASES).join(' ')
  assert.ok(!line.includes(JOIN) && !line.includes(CODE), line)
})
