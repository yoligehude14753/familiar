// 聊天、主动卡和搜索共用的标题与来源展示规则。只处理系统字段，不改消息正文或操作参数。
// 用法：displayTitle(topic)、displaySource(why)。通知标题可能已被 Core 截短。
// 无运行时依赖，测试见 test/msgLabel.test.ts。
const internalTitle = /^(?:(?:staged\s+)?sip|(?:loop\s+)?glp|(?:AGENTS\.md\s+)?agp|goal|job|run|idea|pci)_(?:[0-9a-f]{12}|[0-9a-f]{8,11}…)$/i
const boilerplate = new Set([
  '你点了我才做；先不给也行', "Nothing happens until you tap; it's fine to say no",
  '你点开始才会开；随时能停', 'Nothing starts until you tap Start; you can stop it any time',
  '从你们最近的对话里总结的；你点采纳才会写进去', 'Drawn from your recent conversation; nothing is written until you adopt it',
])

export function displayTitle(value?: string | null): string {
  const title = (value ?? '').trim().replace(/^muted:\s*/, '')
  return internalTitle.test(title) || /^contentless:[a-z0-9_]+(?:\.[a-z0-9_]+)+$/i.test(title) ? '' : title
}

export function displaySource(value?: string | null): string {
  const source = (value ?? '').trim()
  const prefix = source.match(/^(?:来自：|From:)\s*/)?.[0] ?? ''
  const origin = source.slice(prefix.length).split(' · ').map(displayTitle)
    .filter(part => part && !boilerplate.has(part)).join(' · ')
  return origin ? prefix + origin : ''
}
