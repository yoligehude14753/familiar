// Familiar 公开站点的 Worker：接管整个主机名，只把明确属于 Core 的路径转回源站（heyi 的隧道），其余是下载站自己的页面；
// 都不是的回 404 页（带下载页链接），不再落到 Core 网页版的 SPA 回退上——下载站的地址不是谁的入口。不认具体域名：路由写在 wrangler.jsonc。
//
// 转给 Core 的：
//   /v1/*                         接口、WebSocket、安装包（/v1/app/*）、分享页等
//   /  /index.html  /assets/*  /mili/*  /sw.js  /version.json
//                                 网页版入口（web 构建 base='./'，Service Worker 注册在 /sw.js、scope /）；Mac / Windows 壳和已有书签都从根路径打开
//   /annual-report-viewer.html   年报独立查看页（web 多页构建产物）
//   /app  /app/*                  网页版的好记地址：跳到根路径（保留 ?query 和 #hash）
//   /install                      安装脚本（curl -fsSL <站点>/install | bash）
//   /inspiration  /inspiration/*  灵感页（Core 的静态站，带 access_token cookie）
// 站点自己的（public/ 静态文件）：/download /s /hosting /privacy 及其子路径、/_site/*、/.well-known/assetlinks.json、/404.html
//
// 安装包每版文件名不变：/v1/app/<file> 原样转发、保留 Core 回的 no-store（Cloudflare 见 no-store 不缓存），下载页的链接另带 ?v=<build>。
// 内容寻址的安装包 /v1/app/i/<sha256 前 16 位>/<file>（manifest 现在给的地址）：地址和内容一一对应，按 Core 回的 Cache-Control 长期缓存在边缘，
// 下载不再每次经隧道回源；Core 对已换掉的版本回 404 + no-store。

const ANNUAL_VIEWER_PATH = '/annual-report-viewer.html'
const ANNUAL_VIEWER_CSP = "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src wss:; frame-src 'self'; base-uri 'none'; object-src 'none'; form-action 'none'; frame-ancestors 'none'"
const CORE_EXACT = new Set(['/', '/index.html', '/sw.js', '/version.json', '/install', '/inspiration', ANNUAL_VIEWER_PATH])
const CORE_PREFIX = ['/v1/', '/assets/', '/mili/', '/inspiration/']
const SITE_EXACT = new Set(['/download', '/s', '/hosting', '/privacy', '/site', '/.well-known/assetlinks.json', '/404.html'])
const SITE_PREFIX = ['/download/', '/s/', '/hosting/', '/_site/', '/site/']
const LEGACY_ENGLISH_SITE = new Set(['/site/en', '/site/en/', '/site/en/index.html'])

/** 旧英文官网页改为新站的 ?lang=en，保留章节参数；#hash 由浏览器随重定向保留。 */
function legacyEnglishSiteUrl(url) {
  if (!LEGACY_ENGLISH_SITE.has(url.pathname)) return null
  const target = new URL('/site/', url)
  target.search = url.search
  target.searchParams.set('lang', 'en')
  return target.toString()
}

/** 这条路径归谁：core（转源站）/ app（网页版别名，跳根路径）/ site（静态页面）/ none（404） */
export function routeOf(pathname) {
  const p = pathname || '/'
  if (p === '/app' || p.startsWith('/app/')) return 'app'
  if (CORE_EXACT.has(p) || CORE_PREFIX.some((x) => p.startsWith(x))) return 'core'
  if (SITE_EXACT.has(p) || SITE_PREFIX.some((x) => p.startsWith(x))) return 'site'
  return 'none'
}

/** 不带版本号的安装包：回源不进 Cloudflare 缓存 */
export const isInstaller = (pathname) => /^\/v1\/app\/[^/]+$/.test(pathname) && pathname !== '/v1/app/manifest'
/** 内容寻址的安装包：进边缘缓存。后缀白名单 = 真在发的离线首装包格式（zip 是 macOS 的 .app、exe 是 Windows、
 *  apk 是 Android、ipa 是 iPhone 操控版，deb / AppImage 是 Linux 的两种）。不在名单里的（如 ota-manifest.json）不进缓存。 */
export const isImmutableInstaller = (pathname) => /^\/v1\/app\/i\/[0-9a-f]{16}\/[A-Za-z0-9._-]+\.(apk|zip|exe|ipa|deb|AppImage)$/.test(pathname)
/** 国内镜像 302 跳转地址：/v1/app/cn/<sha16>/<安装包>。
 *  v0.6.3–v0.6.4.3 Windows 端 mirrorLink 只认 https 且路径以 .exe 结尾，不认带 ?FilePath= 的魔搭直链；
 *  Worker 按同仓 _site/dl.json 核对 sha16 与文件名一致后回 302 指向魔搭 API 直链，不经源站隧道也不走 CF 传大文件。 */
const CN_MIRROR_RE = /^\/v1\/app\/cn\/([0-9a-f]{16})\/([A-Za-z0-9._-]+\.(?:apk|zip|exe|ipa|deb|AppImage))$/
const MODELSCOPE_RAW_PREFIX_RE = /^https:\/\/(?:www\.)?modelscope\.cn\/api\/v1\/datasets\/(?!\.\.?(?:\/|$))[\w.-]+\/(?!\.\.?(?:\/|$))[\w.-]+\/repo\?/
const MODELSCOPE_CN_ORIGIN_PATH_RE = /^https:\/\/(?:www\.)?modelscope\.cn\/api\/v1\/datasets\/(?!\.\.?(?:\/|$))[\w.-]+\/(?!\.\.?(?:\/|$))[\w.-]+\/repo$/
const RAW_EXPLICIT_PORT_RE = /^https:\/\/[^/?#]+:\d*(?:[/?#]|$)/i
const CN_FILE_ALIASES = {
  'android-cn.apk': ['android-cn.apk', 'familiar-android.apk'],
  'macos-zh.zip': ['macos-zh.zip', 'familiar-mac.zip'],
  'windows-zh.exe': ['windows-zh.exe', 'familiar-windows-zh.exe'],
}
export const isCnMirrorRedirect = (pathname) => CN_MIRROR_RE.test(pathname)

function urlFileName(raw) {
  try { return new URL(raw).pathname.split('/').pop() || '' } catch { return '' }
}

function validModelscopeUrl(raw, expectedFile) {
  if (typeof raw !== 'string' || !raw || !/^[\x21-\x7e]+$/.test(raw) || raw.includes('\\') || raw.includes('/file/master/') || RAW_EXPLICIT_PORT_RE.test(raw)) return false
  if (!MODELSCOPE_RAW_PREFIX_RE.test(raw)) return false
  let u
  try { u = new URL(raw) } catch { return false }
  if (u.protocol !== 'https:' || u.username || u.password || u.port || u.hash) return false
  if (!MODELSCOPE_CN_ORIGIN_PATH_RE.test(`${u.origin}${u.pathname}`)) return false
  for (const k of u.searchParams.keys()) if (k.toLowerCase() === 'auth_key') return false
  const fps = u.searchParams.getAll('FilePath')
  if (fps.length !== 1) return false
  const fp = fps[0]
  if (!fp || fp.includes('..') || fp.includes('\\')) return false
  const allowed = CN_FILE_ALIASES[expectedFile] || [expectedFile]
  return allowed.includes(fp.split('/').pop())
}

async function cnMirrorRedirect(request, env, url) {
  if (request.method !== 'GET' && request.method !== 'HEAD') {
    return new Response('method not allowed', { status: 405, headers: { Allow: 'GET, HEAD', 'Cache-Control': 'no-store' } })
  }
  const m = CN_MIRROR_RE.exec(url.pathname)
  if (!m) return new Response('not found', { status: 404, headers: { 'Cache-Control': 'no-store' } })
  const [, sha16, file] = m
  let doc
  try {
    const r = await env.ASSETS.fetch(new Request(new URL('/_site/dl.json', url)))
    if (!r.ok) return new Response('not found', { status: 404, headers: { 'Cache-Control': 'no-store' } })
    doc = await r.json()
  } catch {
    return new Response('not found', { status: 404, headers: { 'Cache-Control': 'no-store' } })
  }
  for (const group of Object.values(doc || {})) {
    if (!group || typeof group !== 'object') continue
    for (const entry of Object.values(group)) {
      if (!entry || typeof entry !== 'object') continue
      const sha = typeof entry.sha256 === 'string' ? entry.sha256.toLowerCase() : ''
      if (!/^[0-9a-f]{64}$/.test(sha) || !sha.startsWith(sha16)) continue
      const aliases = CN_FILE_ALIASES[file] || [file]
      const matchedName = (typeof entry.url === 'string' && aliases.includes(urlFileName(entry.url))) || aliases.includes(entry.file)
      if (!matchedName) continue
      if (!validModelscopeUrl(entry.cn_url, file)) continue
      return new Response(null, {
        status: 302,
        headers: {
          Location: entry.cn_url,
          'Cache-Control': 'no-store',
          'Referrer-Policy': 'no-referrer',
          'X-Content-Type-Options': 'nosniff',
        },
      })
    }
  }
  return new Response('not found', { status: 404, headers: { 'Cache-Control': 'no-store' } })
}

/** 不带版本号的安装包：原样转发、不给 cf 选项（给了 cacheTtl，Cloudflare 会按域的浏览器缓存时长把 Core 的 no-store 改成 max-age=14400），
 *  并把 Core 回的 Cache-Control 原样写回；Core 没给就按 no-store（文件名每版不变，客户端不能缓存） */
function passCacheControl(r) {
  const out = new Response(r.body, r)
  out.headers.set('Cache-Control', r.headers.get('Cache-Control') || 'no-store')
  return out
}

/** 年报查看器由 Core 提供其构建静态文件，公开站点 Worker 在转发时补齐入口页的安全响应头。 */
function secureAnnualViewer(r) {
  const out = new Response(r.body, r)
  out.headers.set('Content-Security-Policy', ANNUAL_VIEWER_CSP)
  out.headers.set('Referrer-Policy', 'no-referrer')
  out.headers.set('X-Content-Type-Options', 'nosniff')
  out.headers.set('Cache-Control', 'no-store')
  return out
}

async function notFound(env, url) {
  const r = await env.ASSETS.fetch(new Request(new URL('/404.html', url)))
  return new Response(r.body, { status: 404, headers: { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-cache' } })
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url)
    switch (routeOf(url.pathname)) {
      case 'core':
        // 国内镜像内容寻址 302：直接按同仓 _site/dl.json 核对 sha16 后跳魔搭，不经源站隧道
        if (isCnMirrorRedirect(url.pathname)) return cnMirrorRedirect(request, env, url)
        // 路由命中本 Worker 的同主机子请求直接到源站，不会再进 Worker
        if (isImmutableInstaller(url.pathname)) return fetch(request, { cf: { cacheEverything: true } })
        if (url.pathname === ANNUAL_VIEWER_PATH) return secureAnnualViewer(await fetch(request))
        return isInstaller(url.pathname) ? passCacheControl(await fetch(request)) : fetch(request)
      case 'app':
        return Response.redirect(new URL('/' + url.search, url).toString(), 302)
      case 'site': {
        const legacyEnglish = legacyEnglishSiteUrl(url)
        if (legacyEnglish) return Response.redirect(legacyEnglish, 301)
        const r = await env.ASSETS.fetch(request)
        return r.status === 404 ? notFound(env, url) : r
      }
      default:
        return notFound(env, url)
    }
  },
}
