// 服务的品牌 logo：按服务 id（mcp:<清单 id>）取，打包进 App，不依赖外网。没有的退回概念图标（Connectors.tsx ICONS）。
// 来源与许可（逐个核对过）：SVG Logos（gilbarbara/logos，CC0-1.0）：slack-icon / notion-icon / linear-icon / atlassian / sentry-icon / figma / github-icon；
// Simple Icons（CC0-1.0）：stripe（方形标，品牌色 #635bff）；IconPark（字节跳动，Apache-2.0）：lark，填成飞书蓝 #3370ff。
// 开源图标库里没有彩色的飞书 / 钉钉标；要换官方彩色标，替换 assets/brands/feishu.svg 即可。
import atlassianLogo from '../assets/brands/atlassian.svg'
import feishuLogo from '../assets/brands/feishu.svg'
import figmaLogo from '../assets/brands/figma.svg'
import githubLogo from '../assets/brands/github.svg'
import linearLogo from '../assets/brands/linear.svg'
import notionLogo from '../assets/brands/notion.svg'
import sentryLogo from '../assets/brands/sentry.svg'
import slackLogo from '../assets/brands/slack.svg'
import stripeLogo from '../assets/brands/stripe.svg'

const BRAND_LOGOS: Record<string, string> = {
  feishu: feishuLogo,
  slack: slackLogo,
  notion: notionLogo,
  linear: linearLogo,
  atlassian: atlassianLogo,
  sentry: sentryLogo,
  stripe: stripeLogo,
  figma: figmaLogo,
  github: githubLogo,
}

/** GitHub、Notion 的标是黑色的：深色模式下垫浅底，不然看不见 */
const DARK_MARKS = new Set(['github', 'notion', 'linear'])

export interface BrandLogo { src: string; needsLightBackdrop: boolean }

/** 服务 id（mcp:feishu）→ 品牌 logo；不认识的回 null */
export function brandLogo(connectorId: string): BrandLogo | null {
  const serviceKey = connectorId.replace(/^mcp:/, '')
  const src = BRAND_LOGOS[serviceKey]
  return src ? { src, needsLightBackdrop: DARK_MARKS.has(serviceKey) } : null
}
