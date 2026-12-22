#!/usr/bin/env node
// 把 CLI 要随包带的数据从仓库里的源头同步到 cli/data（npm pack 前自动跑：prepack）：
//   core/src/pam/data/uninstall_manifest.json → data/uninstall-manifest.json（Core 的 machine.uninstall 和 CLI 共用的清理清单）
//   core/scripts/install_core.sh → data/install_core.sh + data/install_core.sh.sha256（安装脚本和它的校验值）
// --check：只比对，不一致退出码 1（测试和 CI 用）。从 npm 包里（没有仓库）运行时什么也不做。
import { copyFileSync, existsSync, readFileSync, writeFileSync, mkdirSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { fileURLToPath } from 'node:url'
import * as p from 'node:path'

const root = p.resolve(p.dirname(fileURLToPath(import.meta.url)), '..', '..')
const data = p.resolve(p.dirname(fileURLToPath(import.meta.url)), '..', 'data')
const pairs = [
  [p.join(root, 'core/src/pam/data/uninstall_manifest.json'), p.join(data, 'uninstall-manifest.json')],
  [p.join(root, 'core/scripts/install_core.sh'), p.join(data, 'install_core.sh')],
]
const check = process.argv.includes('--check')
if (!existsSync(pairs[0][0])) { console.log('sync-data: 不在仓库里，跳过'); process.exit(0) }
mkdirSync(data, { recursive: true })
let bad = 0
for (const [src, dst] of pairs) {
  const same = existsSync(dst) && readFileSync(src).equals(readFileSync(dst))
  if (check) { if (!same) { console.error(`不一致：${dst} 和 ${src}`); bad++ } } else if (!same) copyFileSync(src, dst)
}
const sha = createHash('sha256').update(readFileSync(pairs[1][0])).digest('hex')
const shaFile = p.join(data, 'install_core.sh.sha256')
const shaText = `# sha256 of core/scripts/install_core.sh（npx @yoliyoli/familiar install 只运行和这里对得上的安装脚本）\n${sha}\n`
if (check) { if (!existsSync(shaFile) || readFileSync(shaFile, 'utf8') !== shaText) { console.error(`不一致：${shaFile}`); bad++ } } else writeFileSync(shaFile, shaText)
if (check) { console.log(bad ? `sync-data: ${bad} 处不一致，运行 node cli/scripts/sync-data.mjs` : 'sync-data: 一致'); process.exit(bad ? 1 : 0) }
console.log('sync-data: 已同步')
