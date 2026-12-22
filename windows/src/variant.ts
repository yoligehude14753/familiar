// 运行时身份：产品名 / 应用 id / 数据目录 / 本机核端口 / 协议 / 安装 GUID 只来自构建期写进 resources/build-info.json 的 variant 字段
// （windows/scripts/build_win.mjs 按配置档 profiles/<档>.toml 的 windows 段写，五档都写）。缺字段或没有这份文件就抛错：
// 以前缺字段会静默用 ORIG_VARIANT 兜底，而那是 open 档的身份 —— 打包身份丢了就按另一个产品跑，装出来的东西和数据目录都对不上。
// 唯一逃生门（写在这里，别处不许再开）：从源码开发、还没有 build-info.json 时，显式设环境变量 FAMILIAR_VARIANT_STRICT=0，
// 这时 loadVariant 用 ORIG_VARIANT 并在 console.warn 里说清楚「这是开发身份」。发布包一律不设它。
import { readFileSync } from 'node:fs'
import * as path from 'node:path'

export interface Variant {
  productName: string
  appId: string
  dataDir: string
  port: number
  protocol: string
  /** 改名前的历史 scheme 别名（只读接受，构建期注入）：build-info.json 的 variant.legacy_schemes，唯一真源
   *  core/src/pam/data/pre_rename_identity.json 的 profile_url_schemes。源码里不写历史字面量（check_brand / ratchet_scheme 都红）；
   *  主 scheme 仍是唯一的生成侧写法，这里只是「系统里注册过、入站链接要认」的别名。空 / 缺字段 = 只认主 scheme。 */
  legacySchemes?: string[]
  nsisGuid: string
  otaChannel?: string
  engineAutosetup?: boolean
  relayAuto?: boolean
  publicUpdate?: boolean
}

// 开发态身份（open 档的发行身份）；只在 FAMILIAR_VARIANT_STRICT=0 的逃生门下使用，不作任何缺省回落
export const ORIG_VARIANT: Variant = { productName: 'Familiar', appId: 'com.yoliyoli.familiar', dataDir: '.pam-solo', port: 18820, protocol: 'familiar', nsisGuid: 'dc5d7196-f2ac-551f-bc6f-40d72c4e3154' }

export type ParsedVariant = Required<Omit<Variant, 'engineAutosetup' | 'relayAuto' | 'publicUpdate' | 'legacySchemes'>> & Pick<Variant, 'engineAutosetup' | 'relayAuto' | 'publicUpdate' | 'legacySchemes'>

const REQUIRED_STRINGS = ['productName', 'appId', 'dataDir', 'protocol', 'nsisGuid'] as const

/** scheme 的合法形状：RFC 3986 的 scheme 文法（与 src/deep-link.ts 的 SCHEME_SHAPE、build_win.mjs 的同一条） */
const SCHEME_SHAPE = /^[A-Za-z][A-Za-z0-9+.-]{0,31}$/

/** 历史 scheme 别名：构建期写的字段名是 legacy_schemes（build_win.mjs → resources/build-info.json 的 variant），
 *  旧名 legacyProtocols / legacySchemes 也认（fix-plan 里曾用 legacyProtocols）。字符串写法按逗号 / 分号 / 竖线 / 空白切开。
 *  非法形状、空串、与主 scheme 重复的都丢掉：这些值会进深链正则，垃圾串不许进来。 */
export function parseLegacySchemes(raw: unknown, protocol: string): string[] {
  const r = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
  const value = r.legacy_schemes ?? r.legacyProtocols ?? r.legacySchemes
  const list: unknown[] = Array.isArray(value) ? value : typeof value === 'string' ? value.split(/[,;|\s]+/) : []
  const cur = protocol.trim().toLowerCase()
  const out: string[] = []
  for (const item of list) {
    const s = typeof item === 'string' ? item.trim() : ''
    if (SCHEME_SHAPE.test(s) && s.toLowerCase() !== cur && !out.some((x) => x.toLowerCase() === s.toLowerCase())) out.push(s)
  }
  return out
}

/** 本档认的 scheme 全集：主协议在前（生成侧只用它），其后历史别名。
 *  收链接（deep-link.ts）、系统协议登记（main.ts）都按这一份走。 */
export function acceptedSchemes(v: Pick<Variant, 'protocol' | 'legacySchemes'>): string[] {
  return [v.protocol, ...(v.legacySchemes ?? [])]
}

/** 解析 build-info.json 的 variant：六个关键字段缺一个就抛错（不再回落到 ORIG_VARIANT） */
export function parseVariant(raw: unknown, locale: 'zh' | 'en' = 'zh'): ParsedVariant {
  const r = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
  const str = (k: (typeof REQUIRED_STRINGS)[number]) => (typeof r[k] === 'string' && (r[k] as string).trim() ? (r[k] as string) : undefined)
  const port = Number(r.port)
  const missing: string[] = REQUIRED_STRINGS.filter((k) => !str(k))
  if (!Number.isInteger(port) || port <= 0 || port >= 65536) missing.push('port')
  if (missing.length) throw new Error(`build-info.json 的 variant 缺字段：${missing.join('、')}（包的身份不完整；不会按另一个产品的默认值跑）`)
  const protocol = str('protocol')!
  const legacy = parseLegacySchemes(r, protocol)
  return {
    productName: str('productName')!,
    appId: str('appId')!,
    dataDir: str('dataDir')!,
    port,
    protocol,
    // 只在真有时出现：与 engineAutosetup / relayAuto / publicUpdate 一个写法（空表不占字段，老 build-info 的解析结果不变）
    ...(legacy.length ? { legacySchemes: legacy } : {}),
    nsisGuid: str('nsisGuid')!,
    otaChannel: typeof r.otaChannel === 'string' && r.otaChannel ? r.otaChannel : locale,
    ...(typeof r.engineAutosetup === 'boolean' ? { engineAutosetup: r.engineAutosetup } : {}),
    ...(typeof r.relayAuto === 'boolean' ? { relayAuto: r.relayAuto } : {}),
    ...(typeof r.publicUpdate === 'boolean' ? { publicUpdate: r.publicUpdate } : {}),
  }
}

/** 读 build-info.json 并解析 variant：文件缺失 / 读不动 / 字段不全都抛错；只有 FAMILIAR_VARIANT_STRICT=0 的开发态逃生门允许用开发身份 */
export function loadVariant(file: string, env: NodeJS.ProcessEnv = process.env): ParsedVariant {
  let info: unknown
  try {
    info = JSON.parse(readFileSync(file, 'utf8'))
  } catch (e) {
    const why = e instanceof Error ? e.message : String(e)
    if (env.FAMILIAR_VARIANT_STRICT === '0') {
      console.warn(`警告：读不到构建信息 ${file}（${why}）；FAMILIAR_VARIANT_STRICT=0 是开发态逃生门，按开发身份 ${ORIG_VARIANT.productName} 跑`)
      return { ...ORIG_VARIANT, otaChannel: 'zh' }
    }
    throw new Error(`读不到构建信息 ${file}（${why}）：包的身份未知，不会按别的产品跑；从源码开发时显式设 FAMILIAR_VARIANT_STRICT=0`)
  }
  const doc = info && typeof info === 'object' ? (info as Record<string, unknown>) : {}
  return parseVariant(doc.variant, doc.locale === 'en' ? 'en' : 'zh')
}

export const VARIANT = loadVariant(path.join(__dirname, '..', 'resources', 'build-info.json'))
