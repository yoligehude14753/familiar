// 干什么：W3-T5 Web 上下文检查器 / 存储版本 / 遗忘残留提示的纯函数回归（不连 Core、不渲染 DOM）。
// 怎么跑（web/ 下）：bash test/run_all.sh wave3ContextInspector
// 需要：web/node_modules。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  blockScopeLabel, blockSkipText, blockStateLabel, capRedactedText, inspectSummary, inspectTotals,
  inspectRequestParams, redactionNoteText, shortHash, storageVersionItems, storageVersionsLine, type ContextInspectResult,
} from '../src/lib/contextInspect'
import { coreSessionId, DRAFT, MAIN } from '../src/lib/chat'
import { storageVersionsLine as dataOpsVersionsLine } from '../src/lib/dataOps'
import { forgetErrorLines, forgetIssues, forgetVerifiedClean, residueWarning } from '../src/lib/forgetCard'

const blocks = [
  { name: 'core-identity', scope: 'system', source: 'x', included: true, skip_reason: null, chars: 100, tokens: 50, sha256: 'abcdef0123456789', truncated: false },
  { name: 'runtime-context', scope: 'turn', source: 'venue.render', included: false, skip_reason: 'empty', chars: 0, tokens: 0, sha256: '0', truncated: false },
  { name: 'work-context', scope: 'turn', source: 'x', included: true, skip_reason: null, chars: 40, tokens: 20, sha256: '1234567890abcdef', truncated: true },
]

test('上下文块展示 helper：范围 / 跳过原因 / 汇总 / 截断 / 指纹', () => {
  assert.equal(shortHash('abcdef0123456789'), 'abcdef01')
  assert.equal(shortHash('short', 8), 'short')
  assert.equal(shortHash(null), '')
  assert.equal(blockScopeLabel('system'), '系统')
  assert.equal(blockScopeLabel('turn'), '本轮')
  assert.equal(blockScopeLabel('session'), '会话')
  assert.equal(blockScopeLabel('tool'), '工具')
  assert.equal(blockScopeLabel('other'), 'other')
  assert.equal(blockSkipText('disabled'), '已关闭')
  assert.equal(blockSkipText('empty'), '无内容')
  assert.equal(blockSkipText('unpreviewable'), '不可预览')
  assert.equal(blockSkipText(null), '')
  assert.equal(blockStateLabel(blocks[0]), '已注入')
  assert.match(blockStateLabel(blocks[1]), /已跳过 · 无内容/)
  assert.deepEqual(inspectTotals(blocks as any), { included: 2, chars: 140, tokens: 70 })
  const r: ContextInspectResult = {
    session_id: 'main', message_id: 'm1', layout: 'user_chat', manifest_sha256: 'abcdef0123456789',
    manifest: { schema: 'context-assembler/v1' }, blocks: blocks as any, redacted: true,
  }
  const sum = inspectSummary(r)
  assert.match(sum, /布局 user_chat/)
  assert.match(sum, /2 个块已注入/)
  assert.match(sum, /70 token/)
  assert.match(sum, /指纹 abcdef01/)
  assert.equal(inspectSummary(null), '还没有上下文记录')
  assert.equal(inspectSummary({ ...r, manifest: null }), '还没有上下文记录')
  assert.equal(redactionNoteText('privacy_scope_unavailable'), '隐私策略不可读，块文本已隐藏。')
  assert.equal(redactionNoteText(null), '')
  assert.equal(capRedactedText('x'.repeat(5000)).length, 4000)
  assert.equal(capRedactedText('小字', 4), '小字')
})

test('context.inspect 请求参数：主聊天占位键 / 草稿键不当 session_id 发给 Core', () => {
  assert.equal(MAIN, '__main__')
  assert.equal(coreSessionId(MAIN), undefined)
  assert.equal(coreSessionId(DRAFT), undefined)
  assert.equal(coreSessionId(undefined), undefined)
  assert.equal(coreSessionId(''), undefined)
  assert.equal(coreSessionId('main'), 'main')
  assert.equal(coreSessionId('ses_side'), 'ses_side')
  assert.deepEqual(inspectRequestParams({ sessionId: MAIN, messageId: 'cm_1' }), { message_id: 'cm_1' })
  assert.deepEqual(inspectRequestParams({ sessionId: 'ses_side', messageId: 'cm_1', includeText: true }),
    { session_id: 'ses_side', message_id: 'cm_1', include_text: true })
  assert.deepEqual(inspectRequestParams({ includeText: false }), {})
})

test('data.storage.versions 主库 / Agent 会话库版本行（兼容多种返回形状）', () => {
  assert.deepEqual(storageVersionItems({ main: 3, agent: 1 }), [{ key: 'main', version: 3 }, { key: 'agent', version: 1 }])
  assert.equal(storageVersionsLine({ main: 3, agent: 1 }), '主库 v3 · Agent 会话库 v1')
  assert.equal(storageVersionsLine({ main_db: 4, agent_db: 2 }), '主库 v4 · Agent 会话库 v2')
  assert.equal(storageVersionsLine({ pam: 3, agent_sessions: 1 }), '主库 v3 · Agent 会话库 v1')
  assert.equal(storageVersionsLine({ pam: 3, agent_sessions: null }), '主库 v3')
  assert.equal(storageVersionsLine({ versions: { main: 5, agent: 2 } }), '主库 v5 · Agent 会话库 v2')
  assert.equal(storageVersionsLine({ main: null, agent: 1 }), 'Agent 会话库 v1')
  assert.equal(storageVersionsLine({}), null)
  assert.equal(storageVersionsLine(null), null)
  assert.equal(dataOpsVersionsLine({ main: 3, agent: 1 }), '主库 v3 · Agent 会话库 v1')
})

test('遗忘结果：verified_clean=false 显示残留 / 错误提示，failed 与 residue 区分', () => {
  assert.equal(forgetVerifiedClean(undefined), true)
  assert.equal(forgetVerifiedClean({ status: 'forgotten', verified_clean: true }), true)
  assert.equal(forgetVerifiedClean({ status: 'residue', verified_clean: false }), false)
  assert.equal(residueWarning({ status: 'residue', verified_clean: false }), '没有完全清干净：有些地方可能还留着，请按下面的提示检查或重试。')
  assert.equal(residueWarning({ status: 'forgotten', verified_clean: true }), null)
  assert.equal(residueWarning({ status: 'failed' }), null)
  assert.deepEqual(forgetErrorLines({ errors: ['archive: 删除失败', { message: 'notes 还有残留' }, { code: 'privacy' }, 42] }), ['archive: 删除失败', 'notes 还有残留', 'privacy'])
  assert.deepEqual(forgetErrorLines({ residue: '还有 1 处提到它' }), ['还有 1 处提到它'])
  // Core 常同时返回 errors: [] 和非空 residue：不能因为 errors 是空数组就把残留明细丢掉
  assert.deepEqual(forgetErrorLines({ errors: [], residue: ['MEMORY.md'] }), ['MEMORY.md'])
  assert.deepEqual(forgetIssues({ errors: [], residue: ['MEMORY.md'] }), [{ kind: 'residue', text: 'MEMORY.md' }])
  // errors 与 residue 都有时两类都要保留，且带清晰分类标签
  assert.deepEqual(forgetErrorLines({ errors: ['table_x: locked'], residue: ['MEMORY.md'] }), ['table_x: locked', 'MEMORY.md'])
  assert.deepEqual(forgetIssues({ errors: ['table_x: locked'], residue: ['MEMORY.md'] }), [
    { kind: 'error', text: 'table_x: locked' },
    { kind: 'residue', text: 'MEMORY.md' },
  ])
  // 后端残留 / 错误层名换成用户能看懂的中文；文件名与未知串原样透传
  assert.deepEqual(forgetErrorLines({ residue: ['compensation', 'portrait'] }), ['待补偿的文件清理', '个人画像'])
  assert.deepEqual(forgetIssues({ residue: ['compensation', 'portrait'] }), [
    { kind: 'residue', text: '待补偿的文件清理' },
    { kind: 'residue', text: '个人画像' },
  ])
  assert.deepEqual(forgetErrorLines({ residue: ['MEMORY.md', 'USER.md', 'notes: 还有残留'] }),
    ['MEMORY.md', 'USER.md', 'notes: 还有残留'])
  assert.deepEqual(forgetErrorLines({ residue: ['memory_claims', 'comm_deliveries'] }), ['长期记忆', '消息投递记录'])
  // error:<layer>: <exc> 不露原始 error: 前缀，也不和 errors 重复
  assert.deepEqual(forgetIssues({ errors: ['portrait: OSError'], residue: ['error:portrait: OSError'] }), [
    { kind: 'error', text: '个人画像: OSError' },
  ])
  assert.deepEqual(forgetErrorLines({ residue: ['error:compensation:unreadable:OperationalError'] }),
    ['待补偿的文件清理: unreadable:OperationalError'])
  assert.deepEqual(forgetErrorLines(undefined), [])
})
