// 干什么：M20——记忆页按需取。首屏只发一个 memory.page（画像 + 第一节）；其余节展开时才取；「更多」按 next_cursor 翻页。
// 怎么跑（web/ 下）：npx rolldown test/memoryPaging.test.ts --file /tmp/memoryPaging.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/memoryPaging.test.mjs
// 需要：web/node_modules；不连 Core，用假请求。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { appendState, fillTo, firstOfSection, firstParams, mergeGroups, nextPage, reloadState, sectionParams, toState, SEC_KEYS } from '../src/lib/memoryPaging'

const src = (p: string) => readFileSync(join(process.cwd(), 'src', p), 'utf8')  // 从 web/ 下跑

test('首屏一个请求：画像 + 第一节 + 变化 / 撤回 / 未收录行，limit 50', () => {
  assert.deepEqual(firstParams(), { sections: ['portrait', 'recent', 'changes', 'retracted', 'unclaimed'], limit: 50 })
  assert.equal(firstParams(120).limit, 120)   // 刷新时按已经翻到的条数取
  assert.equal(firstParams(9999).limit, 500)
})

test('取一节：只点这一节；翻页带上一页的 next_cursor', () => {
  assert.deepEqual(sectionParams('fact'), { sections: ['fact'], limit: 50 })
  assert.deepEqual(sectionParams('fact', '50'), { sections: ['fact'], limit: 50, cursor: '50' })
})

test('一节翻到底：条目接在一起，组按各页拼，next 为 null 时不再请求', async () => {
  const pages: Record<string, any> = {
    '50': { sections: [{ key: 'fact', items: [{ claim_id: 'c3' }], groups: [{ key: 'g2' }], total: 3, next_cursor: '100' }] },
    '100': { sections: [{ key: 'fact', items: [{ claim_id: 'c4' }], groups: [], total: 3, next_cursor: null }] },
  }
  const calls: any[] = []
  const req = async (m: string, p: any) => { calls.push([m, p]); return pages[p.cursor] }
  let s = toState<any, any>({ key: 'fact', items: [{ claim_id: 'c1' }, { claim_id: 'c2' }], groups: [{ key: 'g1' }], total: 3, next_cursor: '50' })
  while (s.next) s = await nextPage(req, 'fact', s)
  assert.deepEqual(s.items.map((x: any) => x.claim_id), ['c1', 'c2', 'c3', 'c4'])
  assert.deepEqual(s.groups.map((x: any) => x.key), ['g1', 'g2'])
  assert.deepEqual(calls.map((c) => c[1].cursor), ['50', '100'])
  const n = calls.length
  assert.equal(await nextPage(req, 'fact', s), s)
  assert.equal(calls.length, n)
})

test('展开一节才取它的第一页', async () => {
  const calls: any[] = []
  const s = await firstOfSection<any, any>(async (m, p) => { calls.push([m, p]); return { sections: [{ key: 'boundary', items: [{ claim_id: 'b' }], total: 1, next_cursor: null }] } }, 'boundary')
  assert.deepEqual(calls, [['memory.page', { sections: ['boundary'], limit: 50 }]])
  assert.equal(s?.items.length, 1)
  assert.deepEqual(appendState(toState({ key: 'fact', items: [1], total: 2, next_cursor: '1' }), { key: 'fact', items: [2], total: 2, next_cursor: null }).items, [1, 2])
})

test('记忆页不再用裸的 memory.page {}，首屏走 useMemoryPage；搜索和定位会先把没取的节取来', () => {
  const m = src('pages/Memory.tsx')
  assert.ok(!m.includes("'memory.page'") && m.includes('useMemoryPage<'))
  assert.ok(m.includes('ensureEverything') && m.includes('ensureClaims'))
  assert.ok(m.includes('onOpen={() => void page.ensure(k)}') && m.includes('onMore={() => void page.more(k)}'))
  // 首屏的请求在 memoryPaging.reloadState 里拼（hook 只管状态和刷新序号）
  const h = src('lib/useMemoryPage.ts'), p = src('lib/memoryPaging.ts')
  assert.ok(p.includes('firstParams(') && p.includes("'memory.page'"))
  assert.ok(h.includes('reloadState<'))
})

test('同一来源跨页：组按 key 合成一组（条数并起来、最新那句取先看到的那份），条目按 claim_id 去重', () => {
  const p1 = {
    key: 'fact' as const, items: [{ claim_id: 'a' }, { claim_id: 's1' }], total: 4, next_cursor: '2',
    groups: [{ key: 'screen:mac.screen', from: '屏幕上的应用', count: 2, latest: '第一页最新那句', at: 9, claims: ['a', 's1'] }],
  }
  const p2 = {
    key: 'fact' as const, items: [{ claim_id: 's2' }, { claim_id: 'b' }, { claim_id: 'a' }], total: 4, next_cursor: null,
    groups: [{ key: 'screen:mac.screen', from: '屏幕上的应用', count: 1, latest: '第二页那句', at: 3, claims: ['s2'] }],
  }
  const s = appendState(toState<any, any>(p1), p2)
  assert.deepEqual(s.items.map((x: any) => x.claim_id), ['a', 's1', 's2', 'b'])  // a 两页都回来只留一份
  assert.equal(s.groups.length, 1)
  assert.deepEqual(s.groups[0], { key: 'screen:mac.screen', from: '屏幕上的应用', count: 3, latest: '第一页最新那句', at: 9, claims: ['a', 's1', 's2'] })
  // 合成只动撞 key 的那一组：别的组原样留着，顺序也不变
  assert.deepEqual(mergeGroups({ key: 'k', count: 2, latest: 'L1', claims: ['x', 'y'] }, { key: 'k', count: 2, latest: 'L2', claims: ['y', 'z'] }),
    { key: 'k', from: undefined, count: 3, latest: 'L1', at: undefined, claims: ['x', 'y', 'z'] })
})

test('刷新补齐：一次只回 500 条的节按游标接着取回来，条数和刷新前一样（阅读位置不掉回页首）', async () => {
  const all = Array.from({ length: 620 }, (_, i) => ({ claim_id: 'c' + i }))
  const page = (p: any) => {
    const start = p.cursor ? Number(p.cursor) : 0
    const rows = all.slice(start, start + p.limit)
    const next = start + p.limit < all.length ? String(start + p.limit) : null
    return { sections: [{ key: 'fact', items: rows, groups: [], total: all.length, next_cursor: next }] }
  }
  const calls: any[] = []
  const req = async (m: string, p: any) => { calls.push(p); return page(p) }
  const first = (await firstOfSection<any, any>(req, 'fact', 500))!   // 首屏：Core 上限 500
  assert.equal(first.items.length, 500)
  const filled = await fillTo<any, any>(req, 'fact', first, 620)
  assert.equal(filled.items.length, 620)
  assert.deepEqual(filled.items.map((x: any) => x.claim_id).slice(-1), ['c619'])
  assert.equal(filled.next, null)
  assert.deepEqual(calls.map((c) => c.cursor), [undefined, '500'])
  // 够数就不再多取
  const n = calls.length
  assert.equal((await fillTo<any, any>(req, 'fact', filled, 620)).items.length, 620)
  assert.equal(calls.length, n)
})

test('刷新补齐：游标不往前走就停（不空转），条数不够也原样返回', async () => {
  let n = 0
  const req = async () => { n += 1; return { sections: [{ key: 'fact', items: [{ claim_id: 'c1' }], groups: [], total: 900, next_cursor: '500' }] } }
  const stuck = toState<any, any>({ key: 'fact', items: [{ claim_id: 'c0' }], total: 900, next_cursor: '500' })
  const s = await fillTo<any, any>(req, 'fact', stuck, 800)
  assert.equal(s.items.length, 2)   // 游标停滞：取到的一页接上就收手
  assert.equal(n, 1)
})

test('刷新：已翻到 700 条的节按 700 条取（首屏 500 + 游标补 200），只重拉取过的节，首屏那几块原样带回', async () => {
  const all = Array.from({ length: 700 }, (_, i) => ({ claim_id: 'r' + i }))
  const calls: any[] = []
  const core = async (_m: string, p: any) => {
    calls.push(p)
    const start = p.cursor ? Number(p.cursor) : 0
    return {
      count: 704, totals: { recent: 700, preference: 0, fact: 2, ongoing: 0, boundary: 0 }, portrait: { text: '画像' },
      retracted: [], changes: [], unclaimed: null,
      sections: SEC_KEYS.filter((k) => p.sections.includes(k)).map((k) => {
        const items = k === 'recent' ? all.slice(start, start + p.limit) : [{ claim_id: k + '-1' }, { claim_id: k + '-2' }]
        const next = k === 'recent' && start + p.limit < all.length ? String(start + p.limit) : null
        return { key: k, items, groups: [], total: k === 'recent' ? all.length : 2, next_cursor: next }
      }),
    }
  }
  const have = {
    recent: toState<any, any>({ key: 'recent', items: all, total: 700, next_cursor: null }),
    fact: toState<any, any>({ key: 'fact', items: [{ claim_id: 'fact-1' }], total: 2, next_cursor: '1' }),
  }
  const { sections, blocks } = await reloadState<any, any, any, any, any, any>(core, have)
  // 首屏按已经翻到的条数取（Core 上限 500），剩下的按游标补齐：回来还是 700 条
  assert.deepEqual(calls[0].sections, ['portrait', 'recent', 'changes', 'retracted', 'unclaimed'])
  assert.equal(calls[0].limit, 500)
  assert.deepEqual(calls.find((c) => c.sections[0] === 'recent'), { sections: ['recent'], limit: 200, cursor: '500' })
  assert.equal(sections.recent!.items.length, 700)
  assert.deepEqual(sections.recent!.items.map((x: any) => x.claim_id).slice(-1), ['r699'])
  // 只重拉取过的节（ongoing 没取过，一次都不请求）
  assert.deepEqual(calls.filter((c) => c.sections[0] === 'fact').map((c) => c.limit), [50])
  assert.deepEqual(calls.flatMap((c) => c.sections).filter((k: string) => SEC_KEYS.includes(k as any)), ['recent', 'fact', 'recent'])
  assert.deepEqual(blocks, { portrait: { text: '画像' }, count: 704, totals: { recent: 700, preference: 0, fact: 2, ongoing: 0, boundary: 0 }, retracted: [], changes: [], unclaimed: null })
})

test('刷新只认最后一次（单调 refreshGen）：旧响应不覆盖新状态，早退的也不把加载态收掉', () => {
  const h = src('lib/useMemoryPage.ts')
  assert.ok(h.includes('++refreshGen.current'))
  assert.ok(h.indexOf('gen !== refreshGen.current') < h.indexOf('setSecs(next)'))
  assert.ok(h.includes('reloadState<'))
  // 刷新期间 ensure 取到的节不跟着清掉
  assert.ok(h.includes('...ref.current, ...sections'))
})
