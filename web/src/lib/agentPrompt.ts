// 「复制给 AI 助手，让它帮我装好」：给电脑上能执行命令的 AI 助手（Claude Code、Codex、Cursor……）的一段话：
// 一句话 + 公开安装文档的链接（site/public/download/ai-server*.md：自己有服务器 / 算力；ai-join*.md：用朋友分享的口令或别人给的接入链接）
// + 一份能独立走完的精简步骤——助手不能联网、或连不上 familiar.yoliyoli.uk 时照它做。
// 页面手里有安装命令（带一次性加入码）、口令或加入链接时一并写进去：这段话只进用户自己的剪贴板，不上传。
// 文案只在 site/agent-prompt/*.md 改，gen.py 生成 agentPromptText.ts 和 site / Mac / Android 的同一份常量。
import type { Lang } from './i18n'
import { AGENT_TEXT } from './agentPromptText'
import { rebaseText, siteUrl } from './endpoints'

export const DOC_BASE = siteUrl('/download')
export type AgentKind = 'server' | 'join'

export const docUrl = (kind: AgentKind, lang: Lang) => `${DOC_BASE}/ai-${kind}${lang === 'en' ? '.en' : ''}.md`

/** server：command 是页面生成的安装命令（带一次性加入码）；join：have 是口令、加入链接或入口地址 */
export function agentPrompt(kind: AgentKind, lang: Lang, o: { command?: string; have?: string } = {}): string {
  const e = AGENT_TEXT[`${kind}.${lang === 'en' ? 'en' : 'zh'}`]
  const x = (kind === 'server' ? o.command : o.have)?.trim()
  return rebaseText((x ? e.headWith.split('{x}').join(x) : e.head) + '\n\n' + e.body)
}
