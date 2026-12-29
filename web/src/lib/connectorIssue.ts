// 服务页上 MCP 服务的问题：Core connectors.list 的 issues[]（{code, reason?, tool?, other?, text}）合成一句人话，挂在服务名字下面。
// 规则与 Android ConnectorIssue.kt 一致：没启动 / 断开的说原因；没加载的工具按原因数个数；服务名重复的说和谁重复。text 只给排查看，不显示。
import { t } from './i18n'

export interface ConnectorIssue { code: string; reason?: string; tool?: string; other?: string; text?: string }

const REASON: Record<string, string> = {
  sdk_missing: t('缺少依赖，请升级 Familiar'),
  config: t('请补全服务的启动信息或地址'),
  secret_file: t('无法读取服务密钥'),
  command_not_found: t('找不到服务程序'),
  // 这台电脑上没有拉这个服务要的运行组件（uvx / uv）：不是配置错，是还没装；指路到设置里的开发者选项
  runtime_missing: t('Agent Computer 缺少运行组件，请查看设置 › 关于 › 开发者选项'),
  timeout: t('启动超时'),
  unreachable: t('连不上服务地址'),
  handshake: t('服务没有正常响应'),
}

export function issueLine(issues?: readonly (ConnectorIssue | string)[] | null): string | null {
  const xs = (issues ?? []).map((x) => (typeof x === 'string' ? { code: 'other', text: x } : x)).filter((x): x is ConnectorIssue => !!x?.code)
  if (!xs.length) return null
  // 要登录不是「没启动」：服务本身好的，只是手上还没有令牌。单独一句，和「点登录」这个下一步对得上。
  const login = xs.find((x) => x.code === 'start_failed' && x.reason === 'needs_login')
  if (login) return t('需要登录一次才能用')
  const down = xs.find((x) => x.code === 'sdk_missing' || x.code === 'start_failed')
  if (down) return t('没启动：{0}', REASON[down.code === 'sdk_missing' ? 'sdk_missing' : down.reason ?? ''] ?? t('服务出错，详情见日志'))
  if (xs.some((x) => x.code === 'disconnected')) return t('已断开：服务退出了或连接中断了')
  const twin = xs.find((x) => x.code === 'dup_server')
  if (twin) return t('没加载：和「{0}」的名字重复', twin.other ?? '')
  if (xs.some((x) => x.code === 'no_tools')) return t('没加载：这个服务没有提供任何工具')
  const dup = xs.filter((x) => x.code === 'dup_tool').length, bad = xs.filter((x) => x.code === 'tool_failed').length
  if (dup && bad) return t('有 {0} 个工具因为名字重复没加载，另有 {1} 个没能加载', dup, bad)
  if (dup) return t('有 {0} 个工具因为名字重复没加载', dup)
  if (bad) return t('有 {0} 个工具没能加载', bad)
  return t('有问题，详情见日志')
}
