// 草稿替换、邀请、分享与英文界面的 R9 回归。
// 在 web 下运行 npx vitest run test/webCopyR9.spec.ts。
// 使用 Node 的 File 和 Response，模拟上传回包，不连接实际服务。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { readFileSync } from 'node:fs'
import { expect, test, vi } from 'vitest'
import { translateCode, maskComments } from '../i18n-transform.mjs'
import { en } from '../src/i18n/en'
import { AttachStore } from '../src/lib/attach'
import { inviteLabel } from '../src/components/ParticipantSharePanel'
import { shareLinkState, sharedLinkUrlOf } from '../src/lib/annualReportShare'
import { coldLine, forgetErrorLines } from '../src/lib/forgetCard'
import { envUsage } from '../src/lib/runtimeEnv'
import { cardLine } from '../src/components/ShareCard'

test('D1：旧上传晚到不能覆盖同名新稿，且要取消旧上传', async () => {
  const first = Promise.withResolvers<Response>()
  const cancelled = Promise.withResolvers<string>()
  const client = { info: { state: 'connected' }, session: {}, bulkRoute: (path: string) => ({ url: 'http://localhost' + path }),
    deleteUpload: async (id: string) => { cancelled.resolve(id); return true } }
  const store = new AttachStore(client as never)
  const name = 'overwrite_facts.txt'
  const post = vi.fn().mockReturnValueOnce(first.promise).mockResolvedValueOnce(Response.json({ upload_id: 'v2', offset: 0 }))
  vi.stubGlobal('fetch', (url: string, init: RequestInit) => init.method === 'POST' ? post()
    : Promise.resolve(Response.json({ file: { name, file_id: url.split('/').pop()?.split('?')[0], size: 3 } })))
  try {
    store.add('a', [new File(['old'], name)])
    store.add('a', [new File(['new'], name)])
    first.resolve(Response.json({ upload_id: 'v1', offset: 0 }))
    expect(await cancelled.promise).toBe('v1')
    await vi.waitFor(() => expect(store.list('a')[0].status).toBe('done'))
    expect(store.take('a').map(a => a.file_id)).toEqual(['v2'])
  } finally {
    store.dispose()
    vi.unstubAllGlobals()
  }
})

test('D2 / P0-6–9：真实英文字典翻译覆盖项目、重跑、检视和参与者页面', () => {
  expect(Object.values(en).join('')).not.toContain('\u2019')
  for (const page of ['ReviewReport', 'IterationDetail', 'ProjectSettings', 'Participant']) {
    const src = readFileSync('src/pages/' + page + '.tsx', 'utf8')
    const missing = new Set<string>()
    const code = maskComments(translateCode(src, en, missing))
    expect([...missing]).toEqual([])
    expect(code).not.toMatch(/[\u4e00-\u9fff]|r\.profile|r\.model\?\.id|, reason\)|the ledger|from ledger|directory mapping/i)
  }
})

test('D9 / P0-31–32：缺失数据不伪造额度，不显示编号、破折号或错误详情', () => {
  expect(inviteLabel({ invite_id: 'inv_6e5a9a', session_id: 'a', expires_at: 'bad' }, 1)).toBe('邀请 1')
  expect(envUsage(null)).toBe('')
  expect(envUsage({ rss_mb: 0, procs: 0 })).toBe('占内存 0 MB，0 个进程')
  expect(cardLine('quota', {})).toBe('额度未提供')
  expect(coldLine(Date.now())).not.toMatch(/冷备|—/)
  expect(forgetErrorLines({ residue: ['USER.md', 'SOUL.md', 'MEMORY.md', 'unmapped: error'] }))
    .toEqual(['你的资料', '说话方式', '长期记忆', '其他内容'])
})

test.each(['127.0.0.1', 'localhost', '[::1]', '192.168.10.8'])('D12：%s 的访客地址可复制，失效或撤销后不可复制', host => {
  const url = 'http://' + host + ':28957/v1/shared/test'
  const row = { visitor_url: url, unavailable: 'no_public_base' }
  expect(sharedLinkUrlOf(row)).toBe(url)
  expect(shareLinkState(row)).toEqual({ kind: 'ready', url })
  for (const deny of [{ ok: false }, { stale: true }, { copyable: false }, { available: false }]) {
    expect(sharedLinkUrlOf({ ...row, ...deny })).toBe('')
  }
})
