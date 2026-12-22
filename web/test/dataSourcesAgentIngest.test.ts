// 干什么：BUG-48——设置 › 数据源里「读其他 AI 助手的会话（只读扫描）」那一行。新装默认关，sources.list 里还没有 agent.* 的行时
//         这一行也要在（用户才有地方打开）；开没开、下面那行小字由 agents.ingest.status 的各工具开关算，开关接 status / enable / set。
// 怎么跑（web/ 下）：bash test/run_all.sh dataSourcesAgentIngest
// 需要：web/node_modules；服务端渲染，不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { AgentIngestRow, agentIngestRow, type IngestStatus } from '../src/pages/DataSources'

const src = (p: string) => readFileSync(join(process.cwd(), 'src', p), 'utf8')  // 从 web/ 下跑
const N = (n: number) => `N${n}`
const agent = (over: Partial<NonNullable<IngestStatus['agents']>[number]> = {}) => ({ agent: 'claude_code', name: 'Claude Code', enabled: true, found: [], files: 0, observations: {}, ...over })

test('一个工具都没开（新装、还没读到状态）：关着，写清只看会话文件、不装东西', () => {
  assert.deepEqual(agentIngestRow(null, N), { on: false, text: '只看它们自己写在硬盘上的会话文件，不装任何东西，也不改动内容。' })
  assert.deepEqual(agentIngestRow({ agents: [] }, N), { on: false, text: '只看它们自己写在硬盘上的会话文件，不装任何东西，也不改动内容。' })
  assert.equal(agentIngestRow({ agents: [agent({ enabled: false }), agent({ agent: 'codex', enabled: false })] }, N).on, false)
})

test('有工具在读：开着，小字写读几个工具、读到多少条（关掉的工具不算）', () => {
  const on = agentIngestRow({ local: true, agents: [
    agent({ observations: { session: 3, message: 2 } }),
    agent({ agent: 'codex', name: 'Codex', observations: { session: 1 } }),
    agent({ agent: 'cursor', name: 'Cursor', enabled: false, observations: { session: 9 } }),
  ] }, N)
  assert.deepEqual(on, { on: true, text: '正在读 2 个 AI 助手的会话 · 已读到 N6 条' })
  // 还没读到内容：不写「已读到 0 条」
  assert.deepEqual(agentIngestRow({ agents: [agent()] }, N), { on: true, text: '正在读 1 个 AI 助手的会话' })
})

test('渲染出来就是一行开关：名字带「只读扫描」，关着时 aria-checked=false；状态还没读到就点不动', () => {
  const off = renderToStaticMarkup(h(AgentIngestRow, { status: { agents: [agent({ enabled: false })] }, onChange: () => {} }))
  assert.ok(off.includes('读其他 AI 助手的会话（只读扫描）'))
  assert.equal((off.match(/role="switch"/g) ?? []).length, 1)
  assert.equal((off.match(/aria-checked="false"/g) ?? []).length, 1)
  assert.ok(!off.includes('disabled=""'))
  const on = renderToStaticMarkup(h(AgentIngestRow, { status: { agents: [agent()] }, onChange: () => {} }))
  assert.equal((on.match(/aria-checked="true"/g) ?? []).length, 1)
  const loading = renderToStaticMarkup(h(AgentIngestRow, { status: null, onChange: () => {} }))
  assert.ok(loading.includes('disabled=""'))  // 没读到状态：灰着，不给按了没反应的假控件
})

test('数据源页：这一行常驻（空态判断之前就渲染），接的是 agents.ingest.status / enable / set', () => {
  const ds = src('pages/DataSources.tsx')
  assert.ok(ds.includes("'agents.ingest.status'"))
  assert.ok(ds.includes("'agents.ingest.enable'") && ds.includes("'agents.ingest.set'"))
  assert.ok(ds.includes('agents: \'all\''))   // 打开 = 全部工具，hooks 不传（只读扫描，不装回调）
  // 常驻：没有来源（新装一条都没有）也渲染，位置在「还没有数据源」那句空态之前
  const row = ds.indexOf('<AgentIngestRow')
  assert.ok(row > 0 && row < ds.indexOf('还没有数据源'))
})
