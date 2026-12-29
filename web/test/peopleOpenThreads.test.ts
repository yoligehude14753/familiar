// 干什么：「未了的事」只留下未完成项，并移除任务框，避免列表圆点和复选框重复。
// 怎么跑（web/ 下）：bash test/run_all.sh peopleOpenThreads
// 需要：web/node_modules；不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { marked } from 'marked'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CoreCtx } from '../src/lib/core'
import { cacheKey, queryCache } from '../src/lib/jobs'
import { memberName, openThreads, peopleText, personMarkdown, PeopleHits, PersonPage } from '../src/pages/People'
import { HISTORIC_PREFIXES } from '../src/lib/codes.generated'

const OLD_BRAND = HISTORIC_PREFIXES[0][0] + HISTORIC_PREFIXES[0].slice(1).toLowerCase()
const OLD_BRAND_RE = new RegExp(OLD_BRAND)

test('人物资料将文件名换成可读名称，两个主目录路径不会跨句生成删除线', () => {
  const input = '名字（USER.md「名字」栏为空）。~/WorkBuddy 存会议纪要；~/WorkBuddy/投研总纲 有 19 个文件。'
  const html = marked.parse(personMarkdown(input), { async: false, gfm: true })
  assert.ok(html.includes('个人资料「名字」'))
  assert.ok(html.includes('~/WorkBuddy 存会议纪要；~/WorkBuddy/投研总纲'))
  assert.doesNotMatch(html, /USER\.md|<del>/)
  assert.match(marked.parse(personMarkdown('~~取消~~ 和 SUPERUSER.md'), { async: false }), /<del>取消<\/del> 和 SUPERUSER\.md/)
})

test('只保留未完成项，并去掉任务框但保留列表结构', () => {
  assert.equal(openThreads('- [ ] 约周六打球\n- [x] 已完成的电话\n* [X] 已取消的聚会\n+ [ ] 等对方回复'), '- 约周六打球\n+ 等对方回复')
})

test('只有完成或取消项时整节内容为空', () => {
  assert.equal(openThreads(' - [x] 已完成\n\t* [X] 已取消'), '')
})

test('旧页里没有任务框的未了事项仍保留', () => {
  assert.equal(openThreads('- 等回复\n补充说明'), '- 等回复\n补充说明')
})

test('圈子成员保留括号内的角色，未了事项保留旁白前后的事实', () => {
  assert.equal(memberName('你本人（小林）——发起并推进；目标账号（只作为回复对象出现，没有证据显示与用户有私人往来）'), '你发起并推进；目标账号（只作为回复对象出现）')
  assert.equal(memberName('你本人（发起人）'), '你（发起人）')
  assert.equal(peopleText('目标账号（只作为回复对象出现，没有证据显示与用户有私人往来）'), '目标账号（只作为回复对象出现）')
  assert.equal(peopleText('研究员（证据不足）'), '研究员')
  assert.equal(peopleText('没有证据显示已签约，周五会再见。'), '周五会再见。')
  assert.equal(peopleText('上周开过会，没有证据显示已签约，周五会再见。'), '上周开过会，周五会再见。')
  assert.equal(openThreads('- [ ] 维护各平台人设一致性；没有证据显示已定出下一轮的具体打法或已发出内容。'), '- 维护各平台人设一致性。')
  assert.equal(openThreads('- [ ] 暂无证据表明发过内容。\n- [x] 已复查\n- 未找到证据。'), '')
  assert.equal(openThreads('- [ ] 周五前补交证据材料\n- [ ] 联系人无法确认行程'), '- 周五前补交证据材料\n- 联系人无法确认行程')
})

test('内测圈的日期、也和都不留取证旁白，保留同一行的候选角色和待定名单', () => {
  const summary = `用户为 ${OLD_BRAND} 定的小范围内测池子：先让熟人装在自己设备上试一周、问题直接发他，不公开到 Product Hunter 之类平台；截至 2026-11-12 没有证据显示邀请已发出。截至 2026-12-13 也没有证据显示邀请发出过。`
  assert.equal(peopleText(summary), '用户为 Familiar 定的小范围内测池子：先让熟人装在自己设备上试一周、问题直接发他，不公开到 Product Hunter 之类平台。')
  assert.equal(memberName('权思宇：候选，截至 2026-11-13 没有证据显示邀请已发给他'), '权思宇：候选')
  const list = '名单（李玖隆、郭浩宇、陈智鹏、权思宇）仍待你定要不要发。'
  assert.equal(openThreads('- [ ] 内测邀请：截至 2026-11-12 与 2026-12-13 都没有证据显示邀请发出过；' + list), '- 内测邀请：' + list)
  assert.equal(peopleText('上周开过会，也没有证据显示已签约，周五会再见。'), '上周开过会，周五会再见。')
  assert.equal(peopleText('两人都暂无证据表明已签约；周五会再见。'), '周五会再见。')
  assert.equal(peopleText('截至 2026-11-12 也没有证据显示他（李明）已签约。周五会再见。'), '周五会再见。')
  assert.equal(peopleText('内测邀请：截至 2026-11-12 也没有证据显示已发出。'), '')
  assert.equal(peopleText('截至 2026-12-13 名单已定。'), '截至 2026-12-13 名单已定。')
})

test('怎么相处只删取证旁白，保留前后事实和原有分号', () => {
  assert.equal(peopleText('由用户自己定策略与名单；截至 2026-12-13 没有任何一条邀请发出的证据，池子仍停在计划阶段。'),
    '由用户自己定策略与名单；池子仍停在计划阶段。')
  assert.equal(peopleText('无邀请已发出的证据，名单还没定。'), '名单还没定。')
  assert.equal(peopleText('上周见过面，无确凿证据表明已签约，周五再谈。'), '上周见过面，周五再谈。')
  assert.equal(peopleText('他无法提交证据，周五前补交证据材料。'), '他无法提交证据，周五前补交证据材料。')
})

test('记忆列表和详情的标题、昵称、摘要、成员及正文都显示 Familiar', () => {
  const meta = { display_name: `${OLD_BRAND} 内测熟人圈`, nickname: `${OLD_BRAND} 内测`, summary: `${OLD_BRAND} 内测池子` }
  const html = renderToStaticMarkup(h(PeopleHits, { q: '', rows: [
    { ...meta, kind: 'group', slug: 'team', first_name: '' },
    { ...meta, kind: 'person', slug: 'member', display_name: `${OLD_BRAND} 项目联系人`, first_name: '' },
  ] }))
  assert.match(html, /Familiar 内测熟人圈.*Familiar 内测池子.*Familiar 项目联系人/s)
  assert.doesNotMatch(html, OLD_BRAND_RE)
  const purpose = `用户给 ${OLD_BRAND} 定的定向、私密的小范围内测。`
  assert.equal(marked.parse(personMarkdown(purpose), { async: false }), '<p>用户给 Familiar 定的定向、私密的小范围内测。</p>\n')
  const key = cacheKey('people.get', '{"kind":"group","slug":"team"}')
  try {
    queryCache.set(key, { page: { kind: 'group', slug: 'team', meta, sections: {},
      member_rows: [{ name: `${OLD_BRAND} 项目联系人`, slug: 'member', sub: `${OLD_BRAND} 内测候选` }] } })
    const detail = renderToStaticMarkup(h(CoreCtx.Provider, { value: { info: { state: 'connected' } } as never },
      h(PersonPage, { kind: 'group', slug: 'team', head: title => title })))
    assert.match(detail, /Familiar 内测熟人圈.*>Familiar 内测<.*Familiar 内测池子.*Familiar 项目联系人.*Familiar 内测候选/s)
    assert.doesNotMatch(detail, OLD_BRAND_RE)
    assert.equal(meta.display_name, `${OLD_BRAND} 内测熟人圈`)
  } finally { queryCache.delete(key) }
})

test('详情隐藏纯旁白的成员和未了事项，真实成员仍有可点击的姓名和说明', () => {
  const key = cacheKey('people.get', '{"kind":"group","slug":"team"}')
  const render = (members: unknown[]) => {
    queryCache.set(key, { page: { kind: 'group', slug: 'team', meta: { display_name: '小组', summary: '暂无证据表明认识。' },
      member_rows: members, sections: { open_threads: '- [ ] 没有证据显示已经回复。' } } })
    return renderToStaticMarkup(h(CoreCtx.Provider, { value: { info: { state: 'connected' } } as never },
      h(PersonPage, { kind: 'group', slug: 'team', head: title => title })))
  }
  try {
    const empty = render([{ name: '没有证据显示与用户有私人往来', sub: '' }, { name: '本人名字', slug: 'self', sub: '你本人，发起人' }])
    assert.doesNotMatch(empty, /成员|未了的事|证据|本人名字/)
    assert.match(empty, /忘掉这个圈子/)
    const mixed = render([{ name: '小周', slug: 'zhou', sub: '同事，暂无证据表明有私人往来' }])
    assert.match(mixed, /成员.*<button[^>]*>.*小周.*同事.*<\/button>/s)
    assert.doesNotMatch(mixed, /证据|未了的事/)
  } finally { queryCache.delete(key) }
})

test('详情页用同一转换结果决定章节显隐和最终渲染', () => {
  const src = readFileSync('src/pages/People.tsx', 'utf8')
  assert.match(src, /const sectionText = \(k: string\) => k === 'open_threads' \? openThreads/)
  assert.match(src, /SECTIONS\[kind\]\.filter\(\(\[k\]\) => \(k === 'members' \? mem\.length > 0 : sectionText\(k\)\.trim\(\)\)\)/)
  assert.match(src, /dangerouslySetInnerHTML=\{\{ __html: md\(sectionText\(k\)\) \}\}/)
})
