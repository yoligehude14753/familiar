// 云电脑页「项目与网页」（MVP T7-8）：projects.list / projects.versions 的类型，以及每行的副标题和要给出去的链接。
// 链接用 Core 给的 open_url（公网入口优先，手机离开家里网络也能开）；Core 没给（没配地址）时退回本端连着的地址。规则同 Android ui/CloudProjects.kt。
import type { ArtifactVersion } from './artifactVersions'
import { versionLine, versionTime } from './artifactVersions'
import { t } from './i18n'
import { stripToken } from './client'

export type CloudProject = {
  id: string; type: 'site' | 'project'; kind?: string; name: string; artifact_id?: string
  project_dir: string; updated_at: number; versions_total: number; url?: string; open_url?: string
}
export type CloudProjects = { where: string; projects: CloudProject[] }
export type ProjectVersion = Partial<ArtifactVersion> & { version: number; at: number; current?: boolean; message?: string; url?: string; open_url?: string }
export type ProjectVersions = { id: string; type: 'site' | 'project'; name: string; total: number; versions: ProjectVersion[] }

/** 给手机 / 转发用的完整地址；没有网页的项目返回空串 */
export function linkOf(x: { url?: string; open_url?: string }, httpUrl: (p: string) => string): string {
  if (x.open_url) return x.open_url
  if (!x.url) return ''
  // B8：链接要发给别人 / 交给手机，令牌痕迹（查询串与片段里那份）一并去掉
  return stripToken(httpUrl(x.url))
}

export function kindLabel(p: CloudProject): string {
  if (p.type === 'project') return t('项目')
  return p.kind === 'web_app' ? t('网页应用') : t('网页')
}

/** 第二行：网页应用 · 3 个版本 · 今天 14:20 修改（项目再带目录） */
export function projectCaption(p: CloudProject, now = new Date(), loc = 'zh-CN'): string {
  const n = p.versions_total
  const vers = n ? (n === 1 ? t('1 个版本') : t('{0} 个版本', n)) : ''
  const when = versionTime(p.updated_at, now, loc)
  return [kindLabel(p), vers, when && t('{0} 修改', when), p.type === 'project' ? p.project_dir : ''].filter(Boolean).join(' · ')
}

/** 版本行的一句话：网页同历史版本页（versionLine），项目用提交说明 */
export function projectVersionLine(v: ProjectVersion): string {
  if (v.kind) return versionLine(v as ArtifactVersion)
  return v.message || ''
}
