// 发版时 scripts/build_win.mjs 写的 resources/build-info.json：显示版本、build 号、更新说明、界面语言、出厂入口（首次连接种子 PAM_BOOTSTRAP）。
// 对应 macOS Info.plist 的 CFBundleShortVersionString / CFBundleVersion / PamBootstrap。开发时没有这个文件，全取默认值。纯函数，测试直接调。
import { readFileSync } from 'node:fs'
import { entryUrl } from './entry'
import { parseGroupEnabled } from './features'

export interface BuildInfo {
  version: string
  build: number
  notes: string
  locale: 'zh' | 'en'
  /** 出厂入口，按优先级；为空 = 没有出厂入口，首次打开走分流页 */
  bootstrap: string[]
  /** 这一包有没有团队功能（构建期 PAM_GROUP=0 → false）：缺字段 = 有（默认档）。运行期读它，不读 env */
  group: boolean
}

export const DEV_BUILD_INFO: BuildInfo = { version: '0.0.0', build: 0, notes: '', locale: 'zh', bootstrap: [], group: true }

export function parseBuildInfo(raw: unknown): BuildInfo {
  if (!raw || typeof raw !== 'object') return DEV_BUILD_INFO
  const r = raw as Record<string, unknown>
  const build = Number(r.build)
  const seen = new Set<string>()
  const bootstrap = (Array.isArray(r.bootstrap) ? r.bootstrap : [])
    .map((u) => entryUrl(u))
    .filter((u): u is string => !!u && !seen.has(u) && !!seen.add(u))
  return {
    version: typeof r.version === 'string' && r.version ? r.version : DEV_BUILD_INFO.version,
    build: Number.isInteger(build) && build > 0 ? build : 0,
    notes: typeof r.notes === 'string' ? r.notes : '',
    locale: r.locale === 'en' ? 'en' : 'zh',
    bootstrap,
    group: parseGroupEnabled(r),
  }
}

export function loadBuildInfo(file: string): BuildInfo {
  try {
    return parseBuildInfo(JSON.parse(readFileSync(file, 'utf8')))
  } catch {
    return DEV_BUILD_INFO
  }
}
