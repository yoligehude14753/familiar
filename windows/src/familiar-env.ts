// 壳读地址的唯一来源：数据目录里的 familiar.env（.env 写法，和 Core、安装脚本是同一个文件，见 docs/config-table.md）。写了就用，没写就用内置默认值，没有别的层。
// 本机服务还没装、数据目录里还没有这个文件时，读安装包里带的默认文件（resources/Core/core/familiar.env，打包时由 scripts/package_core.mjs 生成；
// 本机服务第一次启动会把它原样拷到数据目录，所以这不是两个来源，是同一份内容的两个位置）。
// 壳只读这三项：PAM_SHARE_RELAY_URL（装本机服务之前先验朋友口令）、PAM_SITE_URL / PAM_UPDATE_SITES（查更新的站点）。纯函数，测试直接调。
import { existsSync, readFileSync } from 'node:fs'
import * as path from 'node:path'
import { entryUrl } from './entry'

export type FamiliarEnv = Record<string, string>

export function parseEnv(text: string): FamiliarEnv {
  const out: FamiliarEnv = {}
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim()
    if (!line || line.startsWith('#')) continue
    const m = /^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$/.exec(line)
    if (m) out[m[1]] = m[2].trim().replace(/^(["'])(.*)\1$/, '$2')
  }
  return out
}

/** 数据目录里的 familiar.env；没有就读安装包里的默认文件；都没有 = 空（全用默认值） */
export function readFamiliarEnv(home: string, runtime: string): FamiliarEnv {
  for (const f of [path.join(home, 'familiar.env'), path.join(runtime, 'core', 'familiar.env')]) {
    try { if (existsSync(f)) return parseEnv(readFileSync(f, 'utf8')) } catch { /* 读不了当没有 */ }
  }
  return {}
}

const urls = (v: string | undefined) => (v ?? '').split(/[,\s]+/).filter(Boolean)

/** 官方站点（配置表 PAM_SITE_URL 默认值；windows/test/familiar-env.test.mjs 核对和 core/src/pam/data/config_table.json 一致） */
export const DEFAULT_SITE = 'https://familiar.yoliyoli.uk'
/** 备用下载站（最新安装包与 OTA 包的 R2 直链源，同 http(s)://dl.familiar.yoliyoli.uk/v1/app/…；PAM_UPDATE_SITES 没写时的第二项） */
export const MIRROR_SITE = 'https://dl.familiar.yoliyoli.uk'

/** 查更新的公开下载站：PAM_UPDATE_SITES 写了就用它；没写：PAM_SITE_URL 写了就 [它, 备用站]，都没写就 [官方站点, 备用站]（配置表的默认值写法 `${PAM_SITE_URL} 备用站`）。
 *  写的值里不合格的地址略过；一个都不合格 = 默认。
 *  publicDefault=false（治理版变体，variant.ts publicUpdate）：用户没写站点时一个公开站也不查（不连官方下载站，只问当前入口的 Core）；用户显式写了 PAM_UPDATE_SITES 仍照写的来。 */
export function updateSitesFrom(vals: FamiliarEnv, publicDefault = true): string[] {
  const ok = (list: string[]) => list.map((u) => entryUrl(u)).filter((u): u is string => !!u)
  const written = ok(urls(vals.PAM_UPDATE_SITES))
  if (written.length) return written
  if (!publicDefault) return []
  const site = ok(urls(vals.PAM_SITE_URL))[0] ?? entryUrl(DEFAULT_SITE)!
  return [site, entryUrl(MIRROR_SITE)!]
}
