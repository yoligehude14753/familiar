// 团队（Familiar Group）功能开关：构建期 PAM_GROUP=0|1（默认 1）→ scripts/build_win.mjs 写进 resources/build-info.json 的 "group"；
// 运行期只读那份构建信息（**不看环境变量**：env 只是构建参数，装好的包改了 env 也必须还是同一个行为）。
// 缺文件 / 缺字段 / 读不动 = 有团队功能（默认档）。所有 group 分支（加入链接、托盘菜单、桥给页面的能力位）只读这里的
// GROUP_ENABLED，别处不许再各判一次 —— 判两遍就会一半摘了、一半还在。
//
// 两种链接**不是一回事**，别混（产品负责人明确：这种链接一定不能出错）：
//   ① `#join=` / `<scheme>://join#…`（含壳转给页面的 `app://familiar/index.html#join=…`）= 把这台电脑加入一台 Core 的
//      **设备配对**入口，全靠 core 模块 —— 与团队无关，无团队档照样要能用，所以 entry.ts 的 join 分支**两种构建完全一致**。
//   ② 团队邀请 `<scheme>://invite#<token>`（core/src/pam/team/invite.py 生成）= member.join 的兑换口，纯 Group 功能。
//      无团队档只换成本文件这页包内说明页：不兑换、不写失败日志、不弹原生对话框、不进「正在重试」；
//      有团队档壳不接管（兑换在页面 pages/JoinTeam.tsx），行为与以前一样。
// 说明页由壳自己出（不在 web 产物里），换了哪个 web 包都还是这几句话；文案 key 与其它端共用 group.disabled.*。
import { readFileSync } from 'node:fs'
import * as path from 'node:path'
import { miliMark, shellPageStyle } from './splash'

/** 无团队档里团队邀请落到的那一页：包内页，地址里不带任何载荷（hash 为空 = 令牌整条丢掉） */
export const GROUP_DISABLED_URL = 'app://familiar/group-disabled.html'

/** 包内 web 的首页（= entry.ts 的 FIRST_OPEN_URL；features 是叶子模块不 import entry，这里存一份给说明页的「返回首页」） */
export const FIRST_OPEN_PAGE = 'app://familiar/index.html'

/** 说明页文案 key（与 ng-web 的 i18n 表同名，Android / macOS 共用同一组 key） */
export const GROUP_DISABLED_KEYS = {
  title: 'group.disabled.title',
  body: 'group.disabled.body',
  back: 'group.disabled.back',
} as const

/** build-info.json 的 "group"：布尔优先；'0' / 'false' / 'off' / 'no' 也算关；缺省 / 认不出 → 开（默认档） */
export function parseGroupEnabled(raw: unknown): boolean {
  const value = raw && typeof raw === 'object' ? (raw as Record<string, unknown>).group : raw
  if (typeof value === 'boolean') return value
  if (typeof value === 'number') return value !== 0
  if (typeof value === 'string' && /^(0|false|off|no)$/i.test(value.trim())) return false
  return true
}

/** 从构建信息里读 group；文件不在 / 不是 JSON → 默认档（true）。只有构建脚本真的写过 "group": false 才是无团队档 */
export function readGroupEnabled(file: string): boolean {
  try {
    return parseGroupEnabled(JSON.parse(readFileSync(file, 'utf8')))
  } catch {
    return true
  }
}

/** 这一包有没有团队功能：单一真源，运行期只读构建信息 */
export const GROUP_ENABLED: boolean = readGroupEnabled(path.join(__dirname, '..', 'resources', 'build-info.json'))

export interface GroupDisabledCopy { title: string; body: string; back: string }

/** 固定文案（不随入口 / 会话变）：与 web 的 components/NoGroupJoin.tsx / lib/groupDisabled.ts 逐字一致（各端共用契约） */
export function groupDisabledCopy(locale: string | undefined): GroupDisabledCopy {
  return /^en/i.test(locale ?? '')
    ? {
      title: 'This Familiar build has no team features',
      body: 'This build is for personal use only. To work with a team, install the Team edition.',
      back: 'Back to home',
    }
    : {
      title: '这个 Familiar 版本没有团队功能',
      body: '当前版本只做个人使用；如需团队协作，请安装团队版',
      back: '返回首页',
    }
}

const esc = (s: string) => s.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string))

/** 无团队说明页（包内静态页，不依赖 web 产物、不发任何 IPC）：「返回首页」是同源的包内分流页，导航守卫放行 */
export function groupDisabledHtml(locale: string | undefined): string {
  const zh = !/^en/i.test(locale ?? '')
  const c = groupDisabledCopy(locale)
  return `<!doctype html><html lang="${zh ? 'zh-CN' : 'en'}"><head><meta charset="utf-8"><title>Familiar</title><style>${shellPageStyle}</style></head><body>${miliMark()}<h1 data-i18n="${GROUP_DISABLED_KEYS.title}">${esc(c.title)}</h1><p data-i18n="${GROUP_DISABLED_KEYS.body}">${esc(c.body)}</p><a class="btn" data-i18n="${GROUP_DISABLED_KEYS.back}" href="${FIRST_OPEN_PAGE}">${esc(c.back)}</a></body></html>`
}

/** url 是不是无团队说明页（比到 scheme+host+path，hash / query 不影响） */
export function isGroupDisabledUrl(url: string): boolean {
  try {
    const u = new URL(url)
    return `${u.protocol}//${u.host}${u.pathname}` === GROUP_DISABLED_URL
  } catch {
    return false
  }
}

export interface ShellPage { body: string; type: string }

/** 壳自己的包内页（main.ts 的 protocol.handle 先问它、再落到 web 产物）：有团队功能的包里没有这一页 */
export function shellPage(url: string, o: { group: boolean; locale: string }): ShellPage | null {
  if (o.group || !isGroupDisabledUrl(url)) return null
  return { body: groupDisabledHtml(o.locale), type: 'text/html; charset=utf-8' }
}
