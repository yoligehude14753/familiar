// 「复制给 AI 助手，让它帮我装好」（lib/agentPrompt.ts）：一个按钮 + 一句说明。用在首次打开「接上我的服务器」、设置 › 用我自己的机器。
import { Icon } from './Icon'
import { toast } from './ui'
import { copyNow } from '../lib/clipboard'
import { agentPrompt, type AgentKind } from '../lib/agentPrompt'
import { lang, t } from '../lib/i18n'

export function AgentInstall({ kind, command, have }: { kind: AgentKind; command?: string; have?: string }) {
  const copy = () => copyNow(agentPrompt(kind, lang, { command, have }))
    .then(() => toast(t('已复制，发给电脑上的 AI 助手就行'), { tone: 'ok' }))
    .catch(() => toast(t('复制失败'), { tone: 'bad' }))
  return (
    <div className="agent-install">
      <button className="btn sm" onClick={copy}><Icon name="copy" size={16} />{t('复制给 AI 助手，让它帮我装好')}</button>
    </div>
  )
}
