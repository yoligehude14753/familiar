import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, rmSync, writeFileSync, existsSync } from 'node:fs'
import { tmpdir, homedir, userInfo } from 'node:os'
import { join, resolve } from 'node:path'
import { spawnSync } from 'node:child_process'

const root = existsSync('web/src/styles.css') ? resolve('web') : process.cwd()
const css = readFileSync(join(root, 'src/styles.css'), 'utf8')
const chatCss = readFileSync(join(root, 'src/pages/chat.css'), 'utf8')
const readerCss = readFileSync(join(root, 'src/components/annual-reader.css'), 'utf8')
const chromeCandidates = [
  process.env.CHROME,
  join(homedir(), 'Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell'),
  join(userInfo().homedir, 'Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell'),
  join(homedir(), '.cache/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell'),
  // 隔离测试把 HOME 指到临时目录：按真实系统账号的家目录再找一次已安装的 headless shell。
  join(userInfo().homedir, '.cache/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell'),
  '/usr/bin/chromium-browser',
].filter((p): p is string => !!p)
const chrome = chromeCandidates.find((p) => existsSync(p)) ?? chromeCandidates[chromeCandidates.length - 1]

for (const [width, height] of [[2000, 1286], [1000, 760], [375, 812]]) {
  for (const [kind, count] of [['main', 0], ['main', 2], ['main', 80], ['side', 2], ['banner', 2]] as const) {
    test(`${width}×${height} ${kind} ${count}条：输入区贴底且消息区独立滚动`, { skip: !existsSync(chrome) }, () => {
      const dir = mkdtempSync(join(tmpdir(), 'familiar-chat-layout-'))
      try {
        const file = join(dir, 'layout.html')
        const top = kind === 'side' ? '<div class="side-title-row">旁聊</div>' : ''
        const banner = kind === 'banner' ? '<button class="browser-banner">浏览器任务</button>' : ''
        const messages = Array.from({ length: count }, (_, i) => `<div class="msg assistant first"><div class="bubble">消息 ${i}</div></div>`).join('')
        writeFileSync(file, `<!doctype html><html><head><style>${css}\n${readerCss}</style></head><body><div id="root"><div class="shell"><div class="side-wrap"><aside class="sidebar"></aside></div><nav class="nav"></nav><div class="main"><main class="page"><div class="page-anim"><div class="chat">${banner}${top}<div class="thread"><div class="thread-inner">${messages}</div></div><div class="input-area"><div class="composer-wrap"><div class="composer"><textarea rows="1">消息</textarea></div></div></div></div></div></main></div></div></div><script>
          const box = s => document.querySelector(s).getBoundingClientRect();
          const c = box('.chat'), a = box('.input-area'), t = box('.thread');
          const thread = document.querySelector('.thread');
          document.body.insertAdjacentHTML('beforeend', '<div class="toast-pane"><div class="toast">已复制</div></div>');
          const result = { bottomGap: c.bottom - a.bottom, threadGap: a.top - t.bottom, threadHeight: t.height, overflow: thread.scrollHeight > thread.clientHeight, viewportOverflow: document.documentElement.scrollHeight > innerHeight,
            toastGap: (innerWidth <= 760 ? box('.nav').top : innerHeight) - box('.toast-pane').bottom };
          // 按主聊天实际样式检查年报，窄窗下中英文标题都不能侵入分享热区。
          document.head.appendChild(document.createElement('style')).textContent = ${JSON.stringify(chatCss)};
          thread.style.setProperty('--thread-height', '490px');
          thread.innerHTML = '<div class="card-frame has-dots" style="margin-top:64px"><div class="bubble card-host"><section class="annual-reader"><div class="annual-head"><strong>2026 年终总结</strong><button class="annual-send"><svg width="16" height="16"></svg><span>分享</span></button><button class="annual-expand">全屏</button></div></section></div><button class="icon-btn card-dots">...</button></div>';
          const head = thread.querySelector('.annual-head'), send = head.querySelector('.annual-send');
          const buttonAt = (x, y) => document.elementFromPoint(x, y)?.closest('button');
          result.header = ['zh', 'en'].map(lang => {
            document.documentElement.lang = lang;
            const title = head.querySelector('strong');
            title.textContent = lang === 'en' ? '2026 Year in Review' : '2026 年终总结';
            send.querySelector('span').textContent = lang === 'en' ? 'Share' : '分享';
            const share = box('.annual-send'), expand = box('.annual-expand'), more = box('.card-dots');
            const x = share.left + share.width / 2, y = share.top + share.height / 2;
            return { lang, width: share.width, height: share.height, centered: y === expand.top + expand.height / 2,
              fits: title.scrollWidth <= title.clientWidth && title.getBoundingClientRect().right < share.left,
              hit: buttonAt(x, y - 21.5) === send && buttonAt(x, y + 21.5) === send,
              separate: share.right <= expand.left && buttonAt(share.right + 1, y) !== send,
              menu: [more.left - expand.right >= 4, more.top === expand.top, more.width, more.height] };
          });
          if (innerWidth <= 760) {
            thread.innerHTML = '<div class="card-frame has-dots"><div class="bubble card-host"><section class="annual-reader" data-turnable="true"><div class="annual-head">年度账单</div><div class="annual-paper" style="height:100vh"></div><nav class="annual-strip" aria-label="年报章节"><button class="annual-turn" aria-label="上一页"></button><span class="annual-count">1/3</span><button class="annual-turn" aria-label="下一页"><span class="annual-turn-face"></span></button></nav></section></div><button class="icon-btn card-dots">...</button></div>';
            thread.scrollTop = thread.scrollHeight;
            const b = box('.card-dots');
            const hit = document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2);
            result.menu = [b.width, b.height, b.top >= t.top && b.bottom <= t.bottom, hit === thread.querySelector('.card-dots')];
            // 年报后仍有聊天，翻页栏可以一直滚到线程顶部。
            thread.insertAdjacentHTML('beforeend', '<div style="height:100vh"></div>');
            const next = thread.querySelector('.annual-turn:last-child');
            result.pager = [100, 52, 24, 0].map(offset => {
              thread.scrollTop += box('.annual-strip').top - t.top - offset;
              const strip = box('.annual-strip'), dots = box('.card-dots'), n = next.getBoundingClientRect();
              const target = document.elementFromPoint(n.x + n.width / 2, n.y + n.height / 2);
              return { offset: Math.round(strip.top - t.top), height: strip.height, size: [n.width, n.height],
                gap: strip.top - dots.bottom, nextHit: target?.closest('button') === next };
            });
          }
          const reader = thread.querySelector('.annual-reader');
          reader.innerHTML = '<div class="annual-head"></div><div class="annual-paper"><iframe></iframe></div><nav class="annual-strip"></nav>';
          result.poster = [getComputedStyle(thread).containerType, getComputedStyle(reader.querySelector('iframe')).pointerEvents];
          reader.dataset.turnable = 'true';
          const paper = reader.querySelector('.annual-paper'), strip = reader.querySelector('.annual-strip');
          result.sizes = [490, 540, 572, 600, 610, 632, 680, 760].map(height => {
            thread.style.setProperty('--thread-height', height + 'px');
            const card = reader.getBoundingClientRect(), p = paper.getBoundingClientRect();
            paper.className = 'annual-placeholder';
            strip.remove();
            const reserved = reader.getBoundingClientRect().height;
            paper.className = 'annual-paper';
            reader.append(strip);
            return { height, w: card.width, h: card.height, pw: p.width, ph: p.height, reserved,
              center: p.left + p.width / 2 - card.left - card.width / 2 };
          });
          document.title = JSON.stringify(result);
        </script></body></html>`)
        const run = spawnSync(chrome, ['--headless', '--disable-gpu', '--no-first-run', '--no-default-browser-check', `--user-data-dir=${join(dir, 'profile')}`, `--window-size=${width},${height}`, '--dump-dom', `file://${file}`], { encoding: 'utf8', timeout: 30000, maxBuffer: 4 * 1024 * 1024 })
        assert.equal(run.status, 0, run.stderr)
        const found = run.stdout.match(/<title>([^<]+)<\/title>/)
        assert.ok(found, run.stderr)
        const result = JSON.parse(found[1])
        assert.ok(Math.abs(result.bottomGap) < 1, JSON.stringify(result))
        assert.ok(Math.abs(result.threadGap) < 1, JSON.stringify(result))
        assert.ok(result.threadHeight > 100, JSON.stringify(result))
        assert.equal(result.viewportOverflow, false)
        assert.equal(result.overflow, count === 80)
        assert.equal(result.toastGap, width <= 760 ? 12 : 24)
        assert.deepEqual(result.poster, ['normal', 'none'])
        const cap = width > 760 && width < 1360 ? 340 : 367
        for (const s of result.sizes) {
          const paper = Math.min(cap - 16, (s.height - 132) * 9 / 16)
          assert.ok(Math.abs(s.pw - paper) < 1 && Math.abs(s.ph - paper * 16 / 9) < 1, JSON.stringify(s))
          assert.ok(Math.abs(s.w - Math.max(288, paper + 16)) < 1 && Math.abs(s.center) < 1, JSON.stringify(s))
          assert.ok(s.h <= s.height - 27 && s.h === s.reserved && Math.abs(s.h - s.ph - 104) < 1, JSON.stringify(s))
        }
        for (const h of result.header) {
          assert.ok(h.height >= 28 && h.height <= 30 && h.width >= 44, JSON.stringify(h))
          assert.ok(h.fits && h.centered && h.hit && h.separate, JSON.stringify(h))
          assert.deepEqual(h.menu, [true, true, 44, 44])
        }
        if (width <= 760) {
          assert.deepEqual(result.menu, [44, 44, true, true])
          assert.deepEqual(result.pager.map((p: { offset: number }) => p.offset), [100, 52, 24, 0])
          for (const p of result.pager) {
            assert.equal(p.height, 52)
            assert.deepEqual(p.size, [44, 44])
            assert.ok(p.gap >= 0 && p.nextHit, JSON.stringify(result.pager))
          }
        }
      } finally { rmSync(dir, { recursive: true, force: true }) }
    })
  }
}
