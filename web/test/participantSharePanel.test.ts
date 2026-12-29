// 干什么：ParticipantSharePanel Owner HTTP 契约测试（合成响应，不连接 Core）。
// 怎么跑（web/ 下）：bash test/run_all.sh participantSharePanel
// 需要：web/node_modules；不触碰真实邀请、成员或账号。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import {
  createParticipantShareApi,
  isPendingInvite,
  inviteLabel,
  ParticipantShareError,
  type ShareFetch,
} from '../src/components/ParticipantSharePanel'

type Call = { path: string; init?: RequestInit }
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })

function fakeFetch(respond: (path: string, init?: RequestInit) => Response) {
  const calls: Call[] = []
  const fetcher: ShareFetch = async (path, init) => {
    calls.push({ path, init })
    return respond(path, init)
  }
  return { calls, fetcher }
}

test('create sends only scoped session id and returns an invite URL for explicit display', async () => {
  const url = 'https://familiar.example/#/participant?invite=once_abc'
  const { calls, fetcher } = fakeFetch(() => json({
    invite_id: 'inv_1', token: 'once_abc', session_id: 'session_a',
    expires_at: 1_900_000_000_000, invite_url: url,
  }))
  const api = createParticipantShareApi(fetcher)
  const result = await api.create('session_a')
  assert.equal(calls.length, 1)
  assert.equal(calls[0].path, '/v1/participant/invite')
  assert.equal(calls[0].init?.method, 'POST')
  assert.deepEqual(JSON.parse(String(calls[0].init?.body)), { session_id: 'session_a' })
  assert.equal(calls[0].path.includes('session_a'), false)
  assert.equal(result.invite_url, url)
  assert.equal(result.session_id, 'session_a')
})

test('list scopes query to the provided session and decodes participants plus invitations', async () => {
  const payload = {
    participants: [{ participant_id: 'p1', session_id: 'session A', display_name: '小李', status: 'active' }],
    invites: [{ invite_id: 'i1', session_id: 'session A', expires_at: 1_900_000_000_000 }],
  }
  const { calls, fetcher } = fakeFetch(() => json(payload))
  const api = createParticipantShareApi(fetcher)
  const result = await api.list('session A')
  assert.equal(calls[0].path, '/v1/participant/list?session_id=session%20A')
  assert.equal(calls[0].init?.method, 'GET')
  assert.deepEqual(result, payload)
})

test('revoke posts exactly one target id and accepts only revoked true', async () => {
  const { calls, fetcher } = fakeFetch(() => json({ revoked: true }))
  const api = createParticipantShareApi(fetcher)
  await api.revoke('session_a', { inviteId: 'inv_1' })
  await api.revoke('session_a', { participantId: 'p_1' })
  assert.deepEqual(calls.map((call) => JSON.parse(String(call.init?.body))), [
    { session_id: 'session_a', invite_id: 'inv_1' },
    { session_id: 'session_a', participant_id: 'p_1' },
  ])
})

test('HTTP and unexpected response errors stay visible to the panel', async () => {
  const { fetcher } = fakeFetch(() => json({ error: { code: 'forbidden', message: 'forbidden owner' } }, 403))
  const api = createParticipantShareApi(fetcher)
  await assert.rejects(() => api.list('session_a'), (error: unknown) => {
    assert.ok(error instanceof ParticipantShareError)
    assert.equal(error.code, 'forbidden')
    assert.equal(error.status, 403)
    return true
  })
  const { fetcher: bad } = fakeFetch(() => json({ invite_id: 'x', session_id: 'other' }))
  await assert.rejects(() => createParticipantShareApi(bad).create('session_a'), (error: unknown) => {
    assert.ok(error instanceof ParticipantShareError)
    assert.equal(error.code, 'bad_shape')
    return true
  })
})

test('component requires explicit click for invite, holds URL in memory, confirms revoke, and keeps copy concise with redemption guide', () => {
  const src = readFileSync('src/components/ParticipantSharePanel.tsx', 'utf8')
  assert.match(src, /export function ParticipantSharePanel\(\{ core, sessionId \}: \{ core: CoreClient; sessionId: string \}\)/)
  assert.match(src, /onClick=\{\(\) => void create\(\)\}/)
  assert.match(src, /const \[created, setCreated\] = useState<CreatedParticipantInvite \| null>\(null\)/)
  assert.match(src, /const \[confirm, setConfirm\] = useState<RevokeTarget \| null>\(null\)/)
  assert.match(src, /<Dialog title=\{confirm\.kind === 'participant' \? t\('移除参与者？'\) : t\('撤销邀请？'\)\}/)
  assert.match(src, /await api\.revoke\(sessionId/)
  assert.match(src, /await refresh\(\)/)
  assert.doesNotMatch(src, /localStorage|sessionStorage|navigator\.sendBeacon/)
  assert.ok(src.includes("t('共享范围：仅当前对话，对方无法查看其他对话 · 链接 30 分钟内单次有效，浏览器打开填昵称即可加入。')"), '单行说明共享范围、时效与兑换方式')
  assert.doesNotMatch(src, /共享范围：[^'\n]*会话/)
  assert.equal(src.match(/昵称即可加入/g)?.length, 1, '兑换说明只出现一次')
  assert.ok(src.includes('created?.session_id === sessionId && isPendingInvite(created) ? created : null'))
  assert.ok(src.includes('next.invites.some(i => i.invite_id === current.invite_id && !isPendingInvite(i)) ? null : current'), '慢到的初始列表不应清掉新链接')
  assert.ok(src.includes('prev.invites.filter(i => i.invite_id !== target.id)'))
  assert.ok(src.includes('invite.invite_id !== fresh?.invite_id && isPendingInvite(invite)'))
  assert.ok(src.includes('(!fresh || pendingInvites.length > 0)'), '新卡是唯一邀请时不显示矛盾的空列表')
  assert.ok(src.includes('{revokeButton(fresh, 1)}') && src.includes('{revokeButton(invite, ordinal)}'))
  assert.ok(src.includes('created?.invite_id === target.id) setCreated(null)'))
  assert.doesNotMatch(src, /invite_id\.slice|单次邀请 #|—/)
  const invite = { session_id: 's', invite_id: 'invite_6e5a9a', expires_at: 'invalid' }
  assert.equal(inviteLabel(invite, 2), '邀请 2')
  assert.equal(inviteLabel({ ...invite, expires_at: '' }, 3), '邀请 3')
  const label = inviteLabel({ ...invite, expires_at: 1798464000000 }, 1)
  assert.match(label, /^邀请 1 · 到期时间 .+/)
  assert.doesNotMatch(label, /6e5a9a|invite_|#|—/)
  assert.doesNotMatch(src, /用量计入你的账户|直到你将其移除/, '去掉冗长防御性免责声明')
})

test('pending invite filter hides expired, used, and revoked invites', () => {
  const now = 1_800_000_000_000
  assert.equal(isPendingInvite({ invite_id: 'a', session_id: 's', expires_at: now + 60_000 }, now), true)
  assert.equal(isPendingInvite({ invite_id: 'b', session_id: 's', expires_at: now - 1 }, now), false)
  assert.equal(isPendingInvite({ invite_id: 'c', session_id: 's', expires_at: now + 60_000, used_at: now - 10 }, now), false)
  assert.equal(isPendingInvite({ invite_id: 'd', session_id: 's', expires_at: now + 60_000, revoked_at: now - 10 }, now), false)
})

test('Owner 主聊与旁聊共享入口只绑定当前会话，手机和桌面都能打开', () => {
  const chat = readFileSync('src/pages/Chat.tsx', 'utf8')
  assert.ok(chat.includes("const shareSid = isMain ? store.mainId || 'main' : sid"))
  assert.ok(chat.includes("me?.session_id === sid && me.kind === 'side' && !me.archived"))
  assert.ok(chat.includes("!teamOn || member.data?.me?.member_id === 'mem_owner'"))
  assert.ok(chat.includes('canShare && isMain && !tools && { label: shareLabel, onSelect: openShare }'))
  assert.equal(chat.split('{shareButton}').length - 1, 2)
  assert.ok(chat.includes('canShare && sharing === shareSid && <Dialog'))
  assert.ok(chat.includes('<ParticipantSharePanel key={shareSid} core={core} sessionId={shareSid} />'))
})

test('消息按发送人分组并用纯文本显示 Participant 姓名', () => {
  const chat = readFileSync('src/pages/Chat.tsx', 'utf8')
  assert.ok(chat.includes('visible[i - 1].sender?.participant_id === visible[i].sender?.participant_id'))
  assert.ok(chat.includes("m.role === 'user' && m.sender?.role === 'participant' && !joinP"))
  assert.ok(chat.includes('<bdi>{m.sender.display_name}</bdi>'))
  assert.ok(!chat.includes('{m.sender.participant_id}'))
})
