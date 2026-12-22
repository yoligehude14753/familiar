// 团队邀请只在当前已配对的连接上兑换。项目成员页先绑定项目，再把一次性链接交给用户。
// 用法：createProjectInvite(client, pid, role) / joinTeam(client, link)。
// 依赖 Core 的 member.invite、projects.members.add、member.join。
import type { CoreClient } from './client'
import { groupRpc, type Role } from './group'
import { groupErrorText } from './groupI18n'
import { userError } from './errors'
import { t } from './i18n'

type InviteRole = Exclude<Role, 'owner'>

// 只解析邀请链接。设备配对链接走独立流程，不能拿到这里兑换。
const inviteToken = (link: string) => /^familiar(?:-[a-z0-9-]+)?:\/\/invite\/?#([\w-]+)$/i.exec(link.trim())?.[1]

export async function createProjectInvite(client: CoreClient, pid: string, role: InviteRole) {
  const invite = await groupRpc.invite((method, params) => client.request(method, params), role)
  const { member_id, invite_url, expires_at } = invite ?? {}
  if (!member_id || !invite_url || !inviteToken(invite_url)) throw new Error('bad_shape')
  const result = await client.request<{ member: { member_id: string; role: string } }>(
    'projects.members.add', { project_id: pid, member_id, role },
  )
  if (result?.member?.member_id !== member_id || result.member.role !== role) throw new Error('bad_shape')
  return { url: invite_url, expires: expires_at ?? null }
}

export async function joinTeam(client: CoreClient, link: string) {
  const token = inviteToken(link)
  if (!token) throw new Error('invalid_invite_link')
  const joined = await client.request<{ member_id: string; plane: string; project_roles: Record<string, string> }>(
    'member.join', { token },
  )
  if (!joined?.member_id || joined.plane !== 'team_member') throw new Error('bad_shape')
  const projects = Object.keys(joined.project_roles ?? {}).filter((key) => key !== '*')
  return projects.length === 1 ? projects[0] : null
}

export function invitationError(e: unknown): string {
  const code = (e as { code?: string } | null)?.code
  if (e instanceof Error && e.message === 'invalid_invite_link') return t('请粘贴完整的项目邀请链接。设备配对链接不能用来加入项目。')
  if (code === 'unknown_method' || (e instanceof Error && e.message === 'bad_shape')) {
    return t('无法确认邀请结果。请刷新项目列表，并确认双方都已更新 Familiar。')
  }
  if (code === 'wrong_core') return t('请先连接到发出邀请的那台 Familiar。')
  if (code === 'project_frozen') return t('此项目已冻结，请在新项目中邀请成员。')
  if (code === 'offline' || code === 'disconnected' || code === 'timeout') return userError(e)
  return groupErrorText(code)
}
