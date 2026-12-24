// Vite 配置：base 用相对路径，Core 在 GET / 下托管 dist；dev 时把 /v1 代理到 mock（默认 18811）或真 Core（PAM_CORE=http://127.0.0.1:18810）
// 语言版本在构建期选定：VITE_LOCALE=zh（默认）→ dist，VITE_LOCALE=en → dist-en；i18n 插件把 t('中文') 替换成目标语言字面量
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'
import { execSync } from 'node:child_process'
import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import { visualizer } from 'rollup-plugin-visualizer'
import { buildCommit, buildEnv } from '../scripts/lib/build_env.mjs'
import { translateCode } from './i18n-transform.mjs'

// 打包时的地址与口令：构建配置文件（FAMILIAR_ENV_FILE > 覆盖层 secrets/familiar.env > profiles/out/<档>.env，档由 FAMILIAR_PROFILE 指定，默认 open）里写了的，没写就是配置表默认值（scripts/lib/build_env.mjs）
const be = buildEnv()
const target = process.env.PAM_CORE ?? 'http://127.0.0.1:18811'
const CJK = /[\u4e00-\u9fff]/
/** 构建语言：vite --mode zh|en（npm 脚本用，跨平台）；没给就看环境变量 VITE_LOCALE，再默认 zh */
function localeOf(mode: string): 'zh' | 'en' {
  const v = ['zh', 'en'].includes(mode) ? mode : process.env.VITE_LOCALE
  if (v && !['zh', 'en'].includes(v)) throw new Error('语言只能是 zh | en')
  return v === 'en' ? 'en' : 'zh'
}

/**
 * 前端版本（WP-01，规范 §2.2 契约 D / §3 WP-01）：VITE_EDITION=standard|enterprise，不设 = standard。
 * 非法值在构建期直接失败：门控默认关（运行期回落 standard），但拼错的构建变量不该静默产出一个没人预期的包。
 * 运行期的同一套判定在 src/config/edition.ts（parseEdition），两边口径必须一致。
 */
function editionOf(): 'standard' | 'enterprise' {
  const v = process.env.VITE_EDITION
  if (v === undefined || v === '') return 'standard'
  if (v !== 'standard' && v !== 'enterprise') throw new Error(`VITE_EDITION 只能是 standard | enterprise，收到 ${JSON.stringify(v)}`)
  return v
}

/**
 * 有没有 Team/Group（变体契约：VITE_GROUP=0|1，默认 1 = 有团队）。
 * 0 是「无团队版」：团队/项目/迭代/检视/分享同步这些页面与入口不进包（见下面 @group-pages / @group-settings 别名）。
 * 注意 `#join=` / `?join=` 不属于 Group（那是把浏览器加入一台 Core 的配对入口，两档都照旧兑换）；
 * 属于 Group 的只有团队邀请 familiar://invite#…，0 档只画一页固定说明（components/NoGroupJoin.tsx），不兑换、不发 RPC。
 * 运行期同一套判定在 src/config/group.ts（parseGroup）；非法值构建期硬失败，不静默产出没人预期的包。
 */
function groupOf(): '0' | '1' {
  const v = process.env.VITE_GROUP
  if (v === undefined || v === '') return '1'
  if (v !== '0' && v !== '1') throw new Error(`VITE_GROUP 只能是 0 | 1，收到 ${JSON.stringify(v)}`)
  return v
}

/** en 构建：src 里 t('原文') / tr('原文') 的第一个参数换成 src/i18n/en.ts 里的英文；缺失的 key 构建时列出来 */
export function i18n(LOCALE: 'zh' | 'en'): Plugin {
  const missing = new Set<string>()
  let dict: Record<string, string> = {}
  return {
    name: 'pam-i18n',
    enforce: 'pre',
    buildStart() {
      if (LOCALE !== 'en') return
      const src = fs.readFileSync(new URL('./src/i18n/en.ts', import.meta.url), 'utf8')
      dict = new Function('return ' + src.slice(src.indexOf('{', src.indexOf('export const en'))))()
    },
    transform(code, id) {
      // CSS 里的 content 文案
      if (LOCALE === 'en' && id.endsWith('/src/styles.css')) return code.replace("content: '定位到这条'", "content: 'Linked message'")
      // 英文包只需要 AGENT_TEXT 的 *.en 两份：去掉 *.zh 大段中文，避免中文提示词整块进英文产物（源文件仍由 gen.py 校验）
      if (LOCALE === 'en' && id.endsWith('/src/lib/agentPromptText.ts')) return code.replace(/\n  "(?:server|join)\.zh": \{[\s\S]*?\n  \},/g, '')
      // 设置搜索的中文别名词表在英文构建里不会走（searchSettings 按 lang 只取 en 数组），去掉它免得中文词进英文产物；
      // 这里只改 code、不提前 return：后面还要继续走 translateCode，否则设置侧栏 / 标题里的 t('主功能') 等会原样留中文
      if (LOCALE === 'en' && id.endsWith('/src/lib/settingsRows.ts')) code = code.replace(/\bzh:\s*\[[^\]]*\],?\s*/g, '')
      if (LOCALE !== 'en' || !/\/src\/.*\.tsx?$/.test(id) || id.includes('/src/i18n/') || id.endsWith('/lib/i18n.ts')) return
      // 第一个参数表达式里的每个带汉字的字面量都换（含 t(cond ? '甲' : '乙')）；规则同 test/i18nTransform.test.ts，见 i18n-transform.mjs
      return translateCode(code, dict, missing)
    },
    buildEnd() { if (missing.size) this.warn(`en.ts 缺 ${missing.size} 条，回退中文：\n` + [...missing].join('\n')) },
    transformIndexHtml: (html) => html.replace(/<html lang="[^"]*"/, `<html lang="${LOCALE === 'en' ? 'en' : 'zh-CN'}"`),
  }
}

/** 服务版本：产物里写 version.json（显示版本号 + 构建时的提交 SHA），Core 的 /v1/health 读它报 web_version。
 *  版本号优先 PAM_DISPLAY_VERSION；否则按 FAMILIAR_PROFILE 档的 version_base + version_suffix 取
 *  （正式版 = 基线号 + -ser.N）。档里没写就用仓库 VERSION。口径同 macos/scripts/build_app.sh、windows/scripts/build_win.mjs。 */
function displayVersion(locale: string): string {
  const given = process.env.PAM_DISPLAY_VERSION
  if (given) return given.trim()
  const repo = fileURLToPath(new URL('..', import.meta.url))
  const variant = locale === 'en' ? 'en' : 'zh'  // --base/--suffix 收的是变体名（zh/en），档由 FAMILIAR_PROFILE 指定
  try {
    const run = (flag: string) => execSync(`python3 -I scripts/lib/variant_version.py ${flag} ${variant}`, { cwd: repo, encoding: 'utf8' }).trim()
    const base = run('--base')
    if (base) return base + run('--suffix')
  } catch { /* 不在完整仓库 / 没有 python3：退回 VERSION */ }
  return fs.readFileSync(new URL('../VERSION', import.meta.url), 'utf8').trim()
}
let VERSION = fs.readFileSync(new URL('../VERSION', import.meta.url), 'utf8').trim()  // 真值在 defineConfig 里按当前语言定
/** 产物根下的 version.json（Core 的 /v1/health 读它报 web_version）。
 *  除 version / sha 外写一枚 group 布尔：无团队版（VITE_GROUP=0）产物是 group:false，部署侧据此知道这份 dist 没有团队页面。 */
function versionFile(group: boolean): Plugin {
  const sha = buildCommit(fileURLToPath(new URL('..', import.meta.url)))
  return { name: 'pam-version', generateBundle() { this.emitFile({ type: 'asset', fileName: 'version.json', source: JSON.stringify({ version: VERSION, sha, group }) }) } }
}

export default defineConfig(({ mode }) => {
  const LOCALE = localeOf(mode)
  const EDITION = editionOf()
  const GROUP = groupOf()
  const GROUP_ON = GROUP === '1'
  // 产物目录沿用现有约定（zh → dist / en → dist-en），无团队版在后面加 -nogroup：两种构建互不覆盖，好并排对照
  const OUT_DIR = (LOCALE === 'en' ? 'dist-en' : 'dist') + (GROUP_ON ? '' : '-nogroup')
  VERSION = displayVersion(LOCALE)
  return {
  base: './',
  resolve: {
    alias: {
      // 企业版管理页的开关（WP-01）：enterprise 指真组件，standard 指三行空壳。
      // 走别名而不是运行期 if，是为了让 standard 包里根本不出现 Admin Console 的代码块（rollup 只按 import 图打包）。
      '@enterprise-console': fileURLToPath(new URL(EDITION === 'enterprise' ? './src/enterprise/AdminConsole.tsx' : './src/enterprise/console-stub.tsx', import.meta.url)),
      // 企业版路由表同理：standard 用空壳，连 admin/instances 这类路径字符串都不进包（判断依据只剩 config/edition.ts 的 isEnterprise）
      '@enterprise-routes': fileURLToPath(new URL(EDITION === 'enterprise' ? './src/enterprise/routes.ts' : './src/enterprise/routes-stub.ts', import.meta.url)),
      // 无团队版（VITE_GROUP=0）的 Group 页面：@group-pages 指空壳（渲染 null），于是 pages/Projects 那一族
      // （ProjectHome / IterationDetail / ReviewReport / ProjectMembers / ProjectCompare / ProjectExport /
      //  ProjectShareLinks / SharedProject / JoinTeam + lib/group.ts）整个不在 import 图里，连 chunk 都不会产出。
      '@group-pages': fileURLToPath(new URL(GROUP_ON ? './src/group/pages.tsx' : './src/group/pages-stub.tsx', import.meta.url)),
      // 设置首页那一行「团队项目」+ 检视全局设置同理：无团队版指空壳，pages/ProjectSettings 也不进包
      '@group-settings': fileURLToPath(new URL(GROUP_ON ? './src/group/settings.tsx' : './src/group/settings-stub.tsx', import.meta.url)),
    },
  },
  plugins: [
    i18n(LOCALE),
    react(),
    versionFile(GROUP_ON),
    visualizer({ open: false, filename: `${OUT_DIR}/stats.html`, gzipSize: true, brotliSize: false }),
  ],
  define: {
    __PAM_LOCALE__: JSON.stringify(LOCALE),
    // 前端版本（WP-01）：vite 本身也会注入 VITE_ 前缀的环境变量，这里显式定义一次，保证 src/config/edition.ts 的静态读取一定被替换成字面量
    'import.meta.env.VITE_EDITION': JSON.stringify(EDITION),
    // 团队开关同上：src/config/group.ts 里原样静态读一次，构建期换成 '0' / '1' 字面量（运行期不再判断）
    'import.meta.env.VITE_GROUP': JSON.stringify(GROUP),
    // 同一档的布尔形态：源码里挂在 groupEnabled 后面的分支会因此折成 if (false) 被删掉
    // （`parseGroup(...)` 这种函数调用 rolldown 折不掉，字面量能折）
    __GROUP_ENABLED__: JSON.stringify(GROUP_ON),
    // 设置 → 关于：普通浏览器显示的版本 / build（macOS 壳内显示原生 App 的，见 lib/bridge.ts）
    // 显示版本号 PAM_DISPLAY_VERSION（发版序号脚本算的版本号）没给就用 VERSION；PAM_RELEASE_NOTES 是这一版的更新说明（「；」分隔）
    // 英文构建优先用 PAM_RELEASE_NOTES_EN；只给了中文说明时不把中文注进英文包（宁可不显示，也不让英文具体验混进中文）
    __PAM_VERSION__: JSON.stringify(VERSION),
    __PAM_NOTES__: JSON.stringify(LOCALE === 'en'
      ? ((process.env.PAM_RELEASE_NOTES_EN ?? '').trim() || (CJK.test(process.env.PAM_RELEASE_NOTES ?? '') ? '' : (process.env.PAM_RELEASE_NOTES ?? '')))
      : (process.env.PAM_RELEASE_NOTES ?? '')),
    __PAM_BUILD__: JSON.stringify(process.env.PAM_BUILD ?? ''),
    // 官方站点 / 中继地址换成自己的：改构建配置文件里的 PAM_SITE_URL / PAM_RELAY_URL / PAM_RELAY_JOIN_TOKEN（lib/endpoints.ts；没写 = 配置表默认）
    __PAM_SITE_URL__: JSON.stringify(be.get('PAM_SITE_URL')),
    __PAM_RELAY_URL__: JSON.stringify(be.get('PAM_RELAY_URL')),
    __PAM_RELAY_JOIN_TOKEN__: JSON.stringify(be.get('PAM_RELAY_JOIN_TOKEN')),
    __PAM_SHARE_RELAY_URL__: JSON.stringify(be.get('PAM_SHARE_RELAY_URL')),  // 网页预检朋友口令的分享通道（lib/shareWebCheck.ts）
  },
  server: { port: 5173, proxy: { '/v1': { target, ws: true, changeOrigin: true } } },
  build: {
    outDir: OUT_DIR,
    emptyOutDir: true,
    rollupOptions: {
      input: {
        index: fileURLToPath(new URL('./index.html', import.meta.url)),
        'annual-report-viewer': fileURLToPath(new URL('./annual-report-viewer.html', import.meta.url)),
      },
      output: {
        manualChunks: (id) => {
          // 将大的第三方库单独打包
          if (id.includes('@noble/ciphers') || id.includes('@noble/curves') || id.includes('@noble/hashes')) {
            return 'crypto'
          }
          if (id.includes('marked') || id.includes('dompurify')) {
            return 'markdown'
          }
          // jsQR 只在「扫码页」按需加载（FirstOpen 里 lazy）：单独一个 chunk，不进首屏 vendor
          if (/[\\/]jsqr[\\/]/.test(id) || id.includes('/jsqr/')) {
            return 'qr'
          }
          if (id.includes('node_modules')) {
            return 'vendor'
          }
        },
      },
    },
  },
  }
})
