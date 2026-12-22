// Familiar 公开站点共用脚本：中英文案（?lang=zh|en 覆盖，默认跟浏览器）、平台识别、读 /_site/dl.json 的离线首装包填下载按钮、拉起已装的 App、复制与提示。
// 页面里写 data-t="key" 的元素由 T[lang][key] 填文字；data-t-html 允许 HTML；带 data-copy / data-copy-link 的元素点了复制。
(function () {
  const q = new URLSearchParams(location.search)
  const lang = /^en/i.test(q.get('lang') || '') ? 'en' : /^zh/i.test(q.get('lang') || '') ? 'zh' : /^zh/i.test(navigator.language || '') ? 'zh' : 'en'
  document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en'
  const ua = navigator.userAgent || ''
  // Android 的 UA 里也带 Linux，所以 Android 必须排在 Linux 前面判
  const platform = /Android/i.test(ua) ? 'android' : /Macintosh|Mac OS X/i.test(ua) && !/iPhone|iPad/i.test(ua) ? 'mac' : /iPhone|iPad/i.test(ua) ? 'ios' : /Windows/i.test(ua) ? 'windows' : /Linux|X11/i.test(ua) ? 'linux' : 'other'
  const inWeChat = /MicroMessenger/i.test(ua)

  /** 深链 scheme 的唯一来源是按档生成的 /_site/identity.js（ops/ci/gen_site_assets.py 从 profiles 的 identity 段产出）。
   *  引了这份 site.js 的页面就有：第一次要用之前把 identity.js 补进来，页面自己引了就不重复引。
   *  这个文件里不写任何档的 scheme，只决定「用哪个键」。 */
  let identityAsked = false
  function identity() {
    if (window.FAMILIAR_IDENTITY) return window.FAMILIAR_IDENTITY
    const head = document.head   // 没有 head（单测把 site.js 跑在 vm 里）就不预取，等真 DOM 出现再说
    if (!identityAsked && head) {
      identityAsked = true
      const s = document.createElement('script'); s.src = '/_site/identity.js'; s.async = false
      head.appendChild(s)
    }
    return null
  }
  /** ?channel= 指到哪一档：档名（profiles/<档>.toml 的 identity.profile：open / official-cn / official-global）和
   *  identity.js 里的键（official / officialGlobal）都认。分享链接的生产者按自己那一档带这个参数（web/src/lib/shareCode.ts 等）。 */
  const CHANNEL_KEYS = { open: 'open', official: 'official', 'official-cn': 'official', 'official-global': 'officialGlobal', officialglobal: 'officialGlobal' }
  /** 这个页面该用哪个 scheme：带 ?channel=<档> 就按那一档（官方包 / 治理包的落地页），不带就是入口页，用 identity.js 的 default。
   *  没有 identity.js（没加载出来 / 被挡）或者认不出这一档时返回 null：调用方据此把「打开 Familiar」按掉，
   *  不再静默挑一个档去唤起——挑错了在官方包上就是「点了没反应」，比明说一句更糟。 */
  function deepLinkScheme() {
    const id = identity()
    if (!id) return null
    const key = CHANNEL_KEYS[String(q.get('channel') || '').toLowerCase()]
    return (key && (id.schemes || {})[key]) || id.default || null
  }
  /** 现在能不能拉起已装的 App（页面据此决定「打开」按不按得动） */
  const openAppReady = () => !!deepLinkScheme()
  identity()   // 页面一加载就把 identity.js 取来：点「打开」时不至于还没拿到

  const T = window.FAMILIAR_T || {}
  const t = (k, ...a) => { let s = (T[lang] || {})[k]; if (s == null) s = (T.zh || {})[k]; if (s == null) return k; return s.replace(/\{(\d+)\}/g, (_, i) => a[+i] ?? '') }
  function applyText(root) {
    (root || document).querySelectorAll('[data-t]').forEach((el) => { el.textContent = t(el.getAttribute('data-t')) })
    ;(root || document).querySelectorAll('[data-t-html]').forEach((el) => { el.innerHTML = t(el.getAttribute('data-t-html')) })
    ;(root || document).querySelectorAll('[data-t-title]').forEach((el) => { el.title = t(el.getAttribute('data-t-title')) })
    const title = document.querySelector('title[data-t]'); if (title) document.title = t(title.getAttribute('data-t'))
  }

  let toastEl, toastTimer
  function toast(msg) {
    if (!toastEl) { toastEl = document.createElement('div'); toastEl.className = 'toast'; toastEl.setAttribute('role', 'status'); toastEl.setAttribute('aria-live', 'polite'); document.body.appendChild(toastEl) }
    toastEl.textContent = msg; toastEl.classList.add('on')
    // 长句（没拉起 App 的说明）按字数多留一会儿
    clearTimeout(toastTimer); toastTimer = setTimeout(() => toastEl.classList.remove('on'), Math.max(1800, msg.length * 90))
  }
  async function copy(text) {
    try { await navigator.clipboard.writeText(text); return true } catch { /* 没有 Clipboard API（微信内置浏览器、http）：退回 execCommand */ }
    try {
      const ta = document.createElement('textarea'); ta.value = text; ta.setAttribute('readonly', ''); ta.style.position = 'fixed'; ta.style.opacity = '0'
      document.body.appendChild(ta); ta.select(); ta.setSelectionRange(0, text.length)
      const ok = document.execCommand('copy'); ta.remove(); return ok
    } catch { return false }
  }

  const fmtSize = (n) => (n >= 1 << 20 ? `${(n / (1 << 20)).toFixed(n >= 100 << 20 ? 0 : 1)} MB` : `${Math.round(n / 1024)} KB`)

  /** 读一个 JSON：最多等 ms 毫秒，超时、网络错误、非 2xx、解析失败都回 null，永不抛、永不挂住。
   *  国内到 Cloudflare 回源 Core 的链路时好时坏（/v1/app/manifest 是动态接口），不设上限会让整页按钮停在「…」。
   *  超时同时 abort 掉这次 fetch；fetch 不认 signal（旧浏览器）也照样按时返回。 */
  function getJSON(url, ms) {
    return new Promise((resolve) => {
      let done = false, timer = null
      const ctl = typeof AbortController === 'function' ? new AbortController() : null
      const fin = (v) => { if (done) return; done = true; clearTimeout(timer); resolve(v) }
      timer = setTimeout(() => { fin(null); try { if (ctl) ctl.abort() } catch { /* 已结束 */ } }, ms)
      try {
        fetch(url, ctl ? { cache: 'no-cache', signal: ctl.signal } : { cache: 'no-cache' }).then((r) => (r.ok ? r.json() : null)).then(fin, () => fin(null))
      } catch { fin(null) }
    })
  }
  const TIMEOUTS = Object.assign({ json: 5000, mirror: 3000 }, window.FAMILIAR_TIMEOUTS || {})
  /** 安装包地址有两种形态，页面都要认（原先只认第二种，魔搭直链一律被判成「没有镜像」，主按钮永远换不过去，NEW-09）：
   *  ① 魔搭（ModelScope）数据集 API 直链：/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=<包>
   *     国内线，中文访客的主按钮。只认这个形态：/file/master/ 那种跳转地址、带 auth_key 的临时 CDN 地址都会过期。
   *  ② R2 内容寻址路径：/v1/app/i/<sha16>/<包> —— 全球 443 的备用线，地址和内容一一对应，能进边缘缓存。 */
  const MODEL_CN_RE = /^https?:\/\/(?:www\.)?modelscope\.cn\/api\/v1\/datasets\/[\w.-]+\/[\w.-]+\/repo\?[^#\s]*FilePath=[^&#\s]+$/i
  const CONTENT_RE = /^https?:\/\/[^/@\s]+\/v1\/app\/i\/[0-9a-f]{16}\/[\w.-]+$/i
  const MIRROR_RE = new RegExp(`(?:${MODEL_CN_RE.source})|(?:${CONTENT_RE.source})`, 'i')
  const probeState = {}    // 探活地址 → true（通）/ false（不通）/ null（探测中）；同一个地址只探一次
  let lastFill = null      // 最近一次 fillButtons 的参数，探测结果回来后据此重填
  /** 探活地址：魔搭直链改成读同一个数据集里的 _probe/ping.txt（发布时随包推上去），自建 / R2 源站读同源的 /_probe/ping.txt。
   *  以前一律探 <源站>/healthz：魔搭没有这个路径、纯静态的 R2 也没有，于是探活永远失败、主按钮永远停在慢线上。 */
  function probeUrl(mirror) {
    try {
      const u = new URL(mirror)
      if (MODEL_CN_RE.test(mirror)) { u.searchParams.set('FilePath', '_probe/ping.txt'); return u.toString() }
      return u.origin + '/_probe/ping.txt'
    } catch { return '' }
  }
  /** 探一下镜像通不通：对上面那个探活地址发 no-cors 请求（https 页面访问 https 源不算混合内容；no-cors 不看内容，连得上就算通），最多等 ms 毫秒，永不抛 */
  function probeMirror(url, ms) {
    return new Promise((resolve) => {
      let done = false, timer = null
      const ctl = typeof AbortController === 'function' ? new AbortController() : null
      const fin = (v) => { if (done) return; done = true; clearTimeout(timer); resolve(v) }
      timer = setTimeout(() => { fin(false); try { if (ctl) ctl.abort() } catch { /* 已结束 */ } }, ms)
      try {
        fetch(url, ctl ? { mode: 'no-cors', cache: 'no-store', signal: ctl.signal } : { mode: 'no-cors', cache: 'no-store' }).then(() => fin(true), () => fin(false))
      } catch { fin(false) }
    })
  }
  /** 只有一份来源：/_site/dl.json（Cloudflare 自己的静态文件，不回源）。里面每一条都是**离线首装包**：
   *  cn_url（魔搭直链）/ url（R2 443 直链）/ github_url / sha256 / size / version。
   *  /v1/app/manifest 给的是**轻量 OTA**（已装客户端的增量包）：页面一旦读它、再按「版本更新」盖在 dl.json 上，
   *  下载按钮就指到装不上的增量包（NEW-09 第一坑）。所以下载页永不请求 manifest，一个字段都不合并。
   *  onUpdate(下载信息, true) 读完（或超时拿到 null）只调一次；超时上限 TIMEOUTS.json（默认 5 秒），永不让按钮停在「…」。 */
  function loadDownloads(onUpdate) {
    return getJSON('/_site/dl.json', TIMEOUTS.json).then((dl) => {
      const d = dl || {}
      if (onUpdate) { try { onUpdate(d, true) } catch (e) { console.error(e) } }
      return d
    })
  }
  /** 页面入口：读 dl.json 并填按钮 */
  function showDownloads() { return loadDownloads((dl, final) => fillButtons(dl, final)) }

  /** 拉起已装的 Familiar（<这一档的 scheme>://share?code=…，0.3.7 起 Mac / Android 都认；scheme 按档取，见 deepLinkScheme）。
   *  Mac 用隐藏 iframe，没装时浏览器不弹「地址无效」；1.5 秒后页面还在前台就当没拉起来，回调 onStay（旧版 App 打开后会从剪贴板认出口令）。
   *  没有 scheme（identity.js 没就位 / 这一档认不出）就什么都不做，返回 false：调用方已经把按钮按掉了，绝不猜一个档去唤起。 */
  function openApp(code, onStay, from) {
    const scheme = deepLinkScheme()
    if (!scheme) return false
    const url = scheme + '://share?code=' + encodeURIComponent(code) + (from ? '&from=' + encodeURIComponent(from) : '')
    if (platform === 'android') location.href = url
    else { const f = document.createElement('iframe'); f.style.display = 'none'; f.src = url; document.body.appendChild(f); setTimeout(() => f.remove(), 3000) }
    setTimeout(() => { if (!document.hidden) onStay() }, 1500)
    return true
  }
  /** 从 dl.json 取某个按钮那一条：mac / windows 按页面语言取 zh / en，android 取 cn / global；
   *  data-kind 带变体（linux-deb、linux-appimage、mac-intel）再往下一层拿 dl[平台][变体][语言]。
   *  没有这一条就回 null（按钮写「即将开放」）：不拿另一个变体顶上——那是把没做的包说成做完了。 */
  function pick(dl, kind) {
    if (!dl || dl.ready === false) return null
    const parts = String(kind || '').split('-')
    const table = dl[parts[0]]
    if (!table) return null
    const key = parts[0] === 'android' ? (lang === 'zh' ? 'cn' : 'global') : lang === 'zh' ? 'zh' : 'en'
    const node = parts[1] ? (table[parts[1]] || {})[key] : table[key]
    return node && node.url ? node : null
  }
  /** 安装包文件名每版不变（android-cn.apk 等）：链接带上 ?v=<build 或版本>，换版后 Cloudflare 和浏览器缓存都按新地址取，不会拿到上一版。
   *  manifest 给的内容寻址地址（/v1/app/i/<sha16>/…）本身就随版本变，原样用，和客户端自动更新共用同一份边缘缓存 */
  function versioned(e) {
    const v = e.build || e.version
    if (!v || /[?&]v=/.test(e.url) || /\/v1\/app\/i\//.test(e.url)) return e.url
    return e.url + (e.url.includes('?') ? '&' : '?') + 'v=' + encodeURIComponent(String(v))
  }
  /** 把 .dl-btn[data-kind=…] 填成真实链接或「即将开放」，旁边 .dl-meta 写版本、大小和备选链接；可以多次调用（探活结果回来后重填）。
   *  中文页的主按钮是魔搭「国内高速下载（魔搭）」（cn_url）：先探活（probeMirror），通了才把主按钮换过去；探不通就留 R2 的
   *  「备用下载（全球 443）」（url）当主按钮，魔搭那条整个不出现（不放点了没反应的链接）。英文页主按钮一直是 R2，只挂 GitHub Releases 备选。
   *  http 镜像（自建镜像没有已备案域名时的 IP:端口）不能做成下载链接：https 页面点 http 下载会被浏览器当混合内容取消，
   *  所以那一条是「复制国内备用链接」，点了复制地址。final 为真时仍没有条目的按钮才写「即将开放」。 */
  function fillButtons(dl, final = true) {
    lastFill = [dl, final]
    document.querySelectorAll('.dl-btn').forEach((a) => {
      const kind = a.getAttribute('data-kind')
      const meta = a.parentElement.querySelector('.dl-meta')
      const e = pick(dl, kind)
      if (e) {
        const secureMirror = lang === 'zh' && MODEL_CN_RE.test(e.cn_url || '') ? e.cn_url : ''
        const plainMirror = lang === 'zh' && /^http:/i.test(e.cn_url || '') ? e.cn_url : ''
        const probe = secureMirror ? probeUrl(secureMirror) : ''
        if (probe && probeState[probe] === undefined) {
          probeState[probe] = null
          probeMirror(probe, TIMEOUTS.mirror).then((ok) => { probeState[probe] = ok; if (lastFill) fillButtons(lastFill[0], lastFill[1]) })
        }
        const viaMirror = !!probe && probeState[probe] === true
        a.href = viaMirror ? secureMirror : versioned(e); a.removeAttribute('aria-disabled'); a.textContent = t(viaMirror ? 'dl_cn' : 'dl_btn')
        if (meta) {
          meta.textContent = [e.version ? `v${e.version}` : '', e.size ? fmtSize(e.size) : ''].filter(Boolean).join(' · ')
          const alt = document.createElement('a'); alt.className = 'dl-alt'
          if (probe && probeState[probe] !== false) {
            alt.href = viaMirror ? versioned(e) : secureMirror; alt.textContent = t(viaMirror ? 'dl_backup' : 'dl_cn')
          } else if (plainMirror) {
            // 不能做成下载链接（见上面的说明）：点了复制地址，复制不了（微信内置浏览器等）就把地址摆出来让用户自己选
            alt.href = '#'; alt.textContent = t('dl_copy')
            alt.onclick = async (ev) => {
              if (ev && ev.preventDefault) ev.preventDefault()
              if (await copy(plainMirror)) toast(t('dl_copied'))
              else { alt.textContent = plainMirror; alt.style.userSelect = 'all'; toast(t('dl_copy_fail')) }
            }
          }
          const gh = document.createElement('a'); gh.className = 'dl-alt'
          if (e.github_url) { gh.href = e.github_url; gh.textContent = t('dl_github') }
          for (const link of [alt, gh]) if (link.textContent) meta.append(meta.textContent ? ' · ' : '', link)
        }
      } else if (final) {
        a.removeAttribute('href'); a.setAttribute('aria-disabled', 'true'); a.textContent = t('dl_soon')
        if (meta) meta.textContent = ''
      }
    })
  }

  /** 「复制给 AI 助手，让它帮我装好」：server = 自己有服务器 / 算力（download/ai-server*.md），join = 用口令或别人给的链接（download/ai-join*.md）。
   *  复制的是一句话 + 文档链接 + 能独立走完的精简步骤（agent-prompt.js，由 site/agent-prompt/gen.py 生成，四端同一份）。
   *  have（口令等）只拼进复制的这段话，不发到任何地方。 */
  const AI = {
    zh: { btn: '复制给 AI 助手，让它帮我装好', copied: '已复制，发给电脑上的 AI 助手就行', fail: '复制失败：请手动选中下面这段' },
    en: { btn: 'Copy for an AI assistant to set it up', copied: 'Copied. Send it to the AI assistant on your computer', fail: 'Copy failed. Select the text below by hand.' },
  }[lang]
  function agentPrompt(kind, have) {
    const e = window.FAMILIAR_AGENT_TEXT[`${kind}.${lang === 'en' ? 'en' : 'zh'}`]
    have = (have || '').trim()
    return (have ? e.headWith.split('{x}').join(have) : e.head) + '\n\n' + e.body
  }
  /** 在 el 里放按钮；复制不了（微信内置浏览器等）就把整段话摆出来让用户自己选 */
  function mountAgent(el, kind, have) {
    el.textContent = ''
    const b = document.createElement('button'); b.className = 'btn soft'; b.type = 'button'; b.textContent = AI.btn
    const pre = document.createElement('div'); pre.className = 'code hide'; pre.style.whiteSpace = 'pre-wrap'; pre.style.userSelect = 'all'; pre.style.fontSize = '14px'
    b.onclick = async () => {
      const text = agentPrompt(kind, have)
      if (await copy(text)) toast(AI.copied)
      else { pre.textContent = text; pre.classList.remove('hide'); toast(AI.fail) }
    }
    el.append(b, pre)
  }

  /** 页面上带 data-copy / data-copy-link 的元素：点了复制它写的文字（安装命令、Docker 那行），复制不了就说清怎么手动选中。
   *  data-copy-link 的值留空就是「复制本页链接」（/s 手机端发给电脑：算力链接在 # 后面，一起带过去）。 */
  function mountCopy(root) {
    ;(root || document).querySelectorAll('[data-copy], [data-copy-link]').forEach((el) => {
      el.onclick = async (ev) => {
        if (ev && ev.preventDefault) ev.preventDefault()
        const text = el.getAttribute('data-copy-link') || el.getAttribute('data-copy') || location.href
        if (await copy(text)) toast(t('copied'))
        else toast(t('copy_fail'))
      }
    })
    return true
  }

  // 切语言时只改 lang，其它查询参数（?channel=official-cn 等）与 hash 原样保留：
  // 站点按 ?channel= 选深链 scheme，丢掉它就会把官方/治理落地页切回 open 档。
  const langHref = (next) => {
    const u = new URL(location.href)
    u.searchParams.set('lang', next)
    return u.pathname + '?' + u.searchParams.toString() + u.hash
  }
  window.FAMILIAR = { langHref, lang, platform, inWeChat, t, applyText, toast, copy, loadDownloads, showDownloads, fillButtons, versioned, fmtSize, probeUrl, mountCopy, deepLinkScheme, openAppReady, openApp, agentPrompt, mountAgent }
})()
