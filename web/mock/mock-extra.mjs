// mock Core 补充：server.mjs 没有的读接口与常用写接口（全页面视觉走查 allpages-shot.mjs 用）。只补缺的方法（??=），server.mjs 已有的不动。
// ctx：server.mjs 传进来的 methods / emit / nid / now / iso / day / sessions / history / artifacts / devices / MAIN / RpcError / empty（MOCK_EMPTY=1 时列表一律空）
export function extend(ctx) {
  const { methods, emit, nid, now, iso, day, sessions, history, artifacts, devices, MAIN, RpcError, empty } = ctx
  const add = (name, fn) => { methods[name] ??= fn }
  const L = (xs) => (empty ? [] : xs) // 列表：MOCK_EMPTY 时一律空
  const need = (v, what) => { if (v == null) throw new RpcError('not_found', `${what} 不存在`); return v }
  const ok = () => ({ ok: true })
  const H = 3600e3, D = 864e5

  // ---------- 连接 / 杂项 ----------
  add('client.register_capabilities', () => ({}))
  add('chat.mark_seen', () => ({}))
  add('chat.delegated', () => ({ items: [] }))
  add('computer.subscribe', () => ({}))
  add('computer.context', () => ({ tasks: [], vnc_available: true }))
  add('soul.typing', () => ({}))
  add('presentations.opened', () => ({}))
  add('chat.list.select', ({ index }) => ({ state: { selectedIndex: index, selectedAt: Date.now() } }))
  add('chat.image_picker.select', ({ index }) => ({ state: { selectedIndex: index, selectedAt: Date.now() } }))
  add('messages.delete', ({ session_id = MAIN, message_id }) => { const h = history[session_id]; if (h) { const i = h.findIndex((m) => m.message_id === message_id); if (i >= 0) h.splice(i, 1) } return {} })
  const identity = { name: 'mili', emoji: '✨', creature: '一只穿着蛋壳的黄色小鸡', description: '帮你记事、整理、盯着该做的事', vibe: '温和、直接', tagline: '你的个人助理', avatar: null }
  add('identity.get', () => identity)
  add('design.list', () => ({ design_dir: '~/.pam/design', units: [
    { id: 'persona.soul', kind: 'prompt', path: 'prompts/soul.md', used_by: ['chat'], source: 'package', editable: true, notes: '说话方式', effective: 'default', active_path: 'prompts/soul.md', default_path: 'prompts/soul.md', override_path: '~/.pam/design/prompts/soul.md', error: null },
    { id: 'policies.avatar', kind: 'policy', path: 'policies/avatar.toml', used_by: ['web', 'android'], source: 'package', editable: true, notes: '形象', effective: 'default', active_path: 'policies/avatar.toml', default_path: 'policies/avatar.toml', override_path: '~/.pam/design/policies/avatar.toml', error: null },
  ], stray_overrides: [] }))
  add('reports.create', () => ({ report_id: nid('rep'), saved_to: '~/.pam/reports/' }))
  // 主栏（nav.bar.*，所有设备共用；Core 见 core/src/pam/chat/nav_bar.py）
  const NAV_DEFAULT = ['chat', 'feed', 'goals', 'artifacts']
  let navPinned = null
  const navState = () => ({ pinned: navPinned ?? NAV_DEFAULT, default: NAV_DEFAULT, max: 5, custom: navPinned != null })
  add('nav.bar.get', navState)
  add('nav.bar.set', ({ pinned }) => { navPinned = pinned == null ? null : pinned.includes('chat') ? pinned : ['chat', ...pinned]; const s = navState(); emit('nav.bar.updated', s); return s })

  // ---------- 会话 ----------
  const ses = (id) => need(sessions.find((s) => s.session_id === id), '会话')
  add('session.rename', ({ session_id, title }) => { ses(session_id).title = title; emit('sessions.updated', { session_id, change: 'renamed' }); return {} })
  add('session.archive', ({ session_id }) => { ses(session_id).archived = true; emit('sessions.updated', { session_id, change: 'archived' }); return {} })
  add('session.unarchive', ({ session_id }) => { ses(session_id).archived = false; emit('sessions.updated', { session_id, change: 'unarchived' }); return {} })
  add('session.delete', ({ session_id }) => { const i = sessions.findIndex((s) => s.session_id === session_id); if (i >= 0) sessions.splice(i, 1); delete history[session_id]; emit('sessions.updated', { session_id, change: 'deleted' }); return {} })
  add('session.fork', ({ session_id, message_id }) => {
    const src = ses(session_id), id = nid('ses'), h = history[session_id] ?? []
    const upto = message_id ? h.slice(0, h.findIndex((m) => m.message_id === message_id) + 1) : h
    sessions.unshift({ session_id: id, title: `${src.title}（分叉）`, kind: 'side', updated_at: iso(Date.now()), forked_from: { session_id, title: src.title, main: src.kind === 'main' } })
    history[id] = upto.map((m) => ({ ...m, forked: true }))
    emit('sessions.updated', { session_id: id, change: 'created' })
    return { session_id: id, title: `${src.title}（分叉）` }
  })
  add('comm.sessions', ({ session_id = MAIN }) => ({ sessions: L(sessions.filter((s) => s.session_id !== session_id).map((s, i) => ({ session_id: s.session_id, title: s.title, kind: s.kind, address: s.title, busy: i === 0, last_active_at: now - (i + 1) * 20 * 60e3 }))) }))
  add('comm.deliver', () => ({ delivery_id: nid('dlv') }))

  // ---------- 产物 ----------
  const art = (id) => need(artifacts.find((a) => a.artifact_id === id), '构件')
  const trash = L([
    { artifact_id: 'art_tr1', title: '旧版周报草稿', kind: 'markdown', trashed_at: now - 2 * D, purge_after: now + 28 * D },
    { artifact_id: 'art_tr2', title: '川藏线住宿比价表', kind: 'sheet', trashed_at: now - 5 * H, purge_after: now + 30 * D - 5 * H },
  ])
  add('trash.list', () => ({ items: trash }))
  add('trash.restore', ({ artifact_id }) => { const i = trash.findIndex((x) => x.artifact_id === artifact_id); if (i >= 0) { const [t] = trash.splice(i, 1); artifacts.unshift({ artifact_id: t.artifact_id, title: t.title, kind: t.kind, created_at: iso(Date.now()), content: '' }) } emit('artifacts.updated', { artifact_id }); return {} })
  add('artifacts.trash', ({ artifact_id }) => { const i = artifacts.findIndex((a) => a.artifact_id === artifact_id); if (i >= 0) { const [a] = artifacts.splice(i, 1); trash.unshift({ artifact_id, title: a.title, kind: a.kind, trashed_at: Date.now(), purge_after: Date.now() + 30 * D }) } emit('artifacts.updated', { artifact_id }); return {} })
  add('artifacts.remove', ({ artifact_id }) => { for (const xs of [artifacts, trash]) { const i = xs.findIndex((a) => a.artifact_id === artifact_id); if (i >= 0) xs.splice(i, 1) } emit('artifacts.updated', { artifact_id }); return {} })
  add('artifacts.pin', ({ artifact_id, pinned = true }) => { art(artifact_id).pinned = pinned; emit('artifacts.updated', { artifact_id }); return {} })
  add('artifacts.share', ({ artifact_id }) => ({ url: `https://share.example.com/a/${artifact_id}`, expires_at: Date.now() + 7 * D }))
  const fileOf = (a, v) => ({ name: `${a.title}.md`, ext: 'md', type: 'doc', size: 1200 + v * 180, mtime: now - (4 - v) * D })
  const versionsOf = (a) => [
    { version: 3, at: now - 2 * H, kind: 'edited', change: { lines: { added: 6, removed: 2 } }, current: true, file: fileOf(a, 3) },
    { version: 2, at: now - D, kind: 'edited', change: { title: true, lines: { added: 12, removed: 0 } }, file: fileOf(a, 2) },
    { version: 1, at: now - 3 * D, kind: 'created', change: {}, file: fileOf(a, 1) },
  ]
  add('artifacts.versions', ({ artifact_id }) => { const a = art(artifact_id); const versions = versionsOf(a); return { artifact_id, title: a.title, total: versions.length, versions } })
  add('artifacts.version', ({ artifact_id, version }) => { const a = art(artifact_id); return { ...a, content: a.content ? `${a.content}\n\n<!-- 第 ${version} 版 -->` : `# ${a.title}\n\n第 ${version} 版的内容。`, truncated: false } })
  add('artifacts.revert', ({ artifact_id }) => { art(artifact_id); emit('artifacts.updated', { artifact_id }); return {} })
  add('files.archive', () => ({ entries: [{ name: 'notes/tailscale.md', size: 812, csize: 400, dir: false }, { name: 'notes/', size: 0, csize: 0, dir: true }], total: 2, truncated: false }))

  // ---------- 目标 ----------
  add('goals.update', ({ goal_id, ...rest }) => { emit('goals.updated', { goal_id }); return { goal_id, ...rest } })
  add('goals.delete', ({ goal_id }) => { emit('goals.updated', { goal_id }); return {} })
  add('goals.reorder', () => { emit('goals.updated', {}); return {} })
  add('goals.suggestions.decide', ({ goal_id }) => { emit('goals.updated', { goal_id }); return {} })

  // ---------- 点子详情 ----------
  add('ideas.get', ({ idea_id }) => {
    const base = methods['ideas.list']?.().ideas?.find((i) => i.idea_id === idea_id)
    need(base, '点子')
    return { idea: {
      idea_id, catalog_id: null, catalog_version: null, title: base.title, summary: base.summary || base.rationale || '', rationale: base.rationale || '', icon: base.icon || '💡',
      category_label: base.lane || '整理', date_label: '3 天内有效', build_summary: '我会新建一个每周日 20:00 的定时任务，把这一周早报里你点开过的内容挑 3 条汇总给你。',
      outcome: '每周日晚上收到一份「本周回顾」，三条，每条一句话加原文链接。', items: [{ title: '新建定时任务', summary: '每周日 20:00' }, { title: '回顾模板', summary: '三条 + 一句话 + 链接' }],
      prerequisite_notes: '', data_connections: [{ source: '早报阅读记录', why: '挑你点开过的', status: 'available' }, { source: '日历', why: '避开你周日晚上有安排的时候', status: 'not_connected' }],
      goal: base.goal_id ? { goal_id: base.goal_id, title: '做出个人 AI 助理' } : null, status: base.status === 'dismissed' ? 'dismissed' : 'active', build_status: 'not_started',
      waiting_approval: false, session_id: null, feedback: null, outputs: { session: null, artifacts: [], tasks: [] },
    } }
  })

  // ---------- 动态无限流 ----------
  let streamPrefs = { ai_ratio: 0.4, explore_every: 6, order: 'recommended', muted_topics: [], muted_sources: [] }
  const prefsPanel = () => ({ prefs: streamPrefs, topics: [{ name: 'AI agent', n: 18 }, { name: '基础设施', n: 7 }, { name: '生活事务', n: 4 }], sources: [{ name: 'Hacker News', n: 12 }, { name: '少数派', n: 6 }, { name: 'arXiv', n: 5 }] })
  add('feedstream.prefs.get', () => prefsPanel())
  add('feedstream.prefs.set', (patch) => { streamPrefs = { ...streamPrefs, ...patch }; return prefsPanel() })
  let streamN = 0
  add('feedstream.next', () => {
    if (empty || streamN >= 2) return { units: [], done: 'exhausted' }
    streamN++
    return { units: [
      { unit_id: nid('fs'), title: '少数派：用快捷指令整理每天的截图', body: '按日期和来源 App 自动归档截图，一周省下十几分钟。', beat: '效率', origin: 'harvest', sources: [{ title: '少数派', url: 'https://example.com/sspai' }], why_did_i_see_this: '你最近常问整理文件的事。' },
      { unit_id: nid('fs'), title: '一张图看懂 agent 记忆的三种做法', body: '摘要压缩、向量检索、结构化事实三种做法的取舍。', beat: 'AI agent', origin: 'gen', sources: [], why_did_i_see_this: '你在做记忆压缩。' },
    ].map((u) => (process.env.MOCK_OLD_CORE ? u : { ...u, deletable: true })), done: null }
  })

  // ---------- 日记 ----------
  // 日记入口要模块表里明写 diaries 开着（App.tsx）；modules.list 回的就是 hello_ok 发的那张表
  const modTable = methods['modules.list']?.().modules
  if (modTable) modTable.diaries ??= { enabled: true, core: false, name: '日记', summary: '每天睡前写一篇日记', requires: [], default: false, client: { nav: ['diaries'] } }
  // core.status 不带 modules 时 App 按旧 Core 只认 features.diaries
  const coreStatus = methods['core.status']
  if (coreStatus && modTable) methods['core.status'] = async (p) => { const r = await coreStatus(p); return { ...r, modules: r.modules ?? modTable, features: { ...r.features, diaries: true } } }
  // MOCK_LANG=en 英文；MOCK_LONG=1 标题、正文都很长；MOCK_DIARY=old 旧 Core（没有 summary，卡片上的一句话由界面取正文开头）
  const dEn = process.env.MOCK_LANG === 'en', dLong = !!process.env.MOCK_LONG, dOld = process.env.MOCK_DIARY === 'old'
  const D0 = dEn ? [
    [-1, 'Wired the web client to the mock', 'Got the message stream running on the mock and fixed three alignment bugs.', 'Spent the whole day on the web client. In the morning we got the message stream running against the mock Core, and in the afternoon fixed three alignment bugs. You ran 5 km in the evening, half a minute faster than last week.'],
    [-2, 'Finished chapter five of Deep Work', 'Chapter five is about embracing boredom. No messages from 9 to 11 starting tomorrow.', 'Chapter five is about embracing boredom: don\'t reach for the phone the moment you are bored. You plan to stop checking messages from 9 to 11 starting tomorrow. Also set up a meeting with Prof. Li next Wednesday.'],
    [-4, '', '', 'Rain. Stayed in. Got half of the Sichuan–Tibet road book sorted, lodging still not booked.'],
    [-9, 'Compared two pairs of headphones', 'Leaning towards the Sony XM6. Waiting for the sale before ordering.', 'Looked at two noise-cancelling headphones side by side. You are leaning towards the Sony XM6 for the battery life, and decided to wait for the sale before ordering.'],
    [-16, 'Planned the year-end running goal', '300 km by year end means 22 km a week from now on.', 'Worked out the running plan together. To reach 300 km by the end of the year you need about 22 km a week from now on. I set a reminder for Tuesday and Thursday evenings.'],
  ] : [
    [-1, '把 web 端接上了 mock', '消息流接上了 mock，顺手修了三处对齐问题。', '今天一直在调 web 前端。上午把消息流接上了 mock Core，下午修了三处对齐问题。晚上跑了 5 公里，比上周快了半分钟。'],
    [-2, '读完《深度工作》第五章', '第五章讲「拥抱无聊」，明天起上午 9–11 点不看消息。', '第五章讲「拥抱无聊」：别一无聊就掏手机。打算明天开始上午 9–11 点不看消息。和李老师约了下周三见面。'],
    [-4, '', '', '下雨，没出门。把川藏线的路书整理了一半，住宿还没订。'],
    [-9, '比了两款降噪耳机', '倾向 Sony XM6，等活动价再下单。', '把两款降噪耳机放在一起比了一遍。你更倾向 Sony XM6，主要看中续航，决定等活动价再下单。'],
    [-16, '排了年底的跑步计划', '年底前跑完 300 公里，之后每周要跑 22 公里。', '一起把跑步计划排出来了。要在年底前跑完 300 公里，之后每周得跑 22 公里左右。我定了周二、周四晚上的提醒。'],
  ]
  if (dLong) {
    D0[0][1] = dEn ? 'Wired the web client to the mock, rebuilt the memory and diary pages and chased a long tail of alignment bugs nobody wanted' : '把 web 端接上了 mock，重做了记忆页和日记页，还追了一长串没人想碰的对齐问题'
    D0[0][2] = dEn ? 'The message stream now runs on the mock, the memory and diary pages share one card layout, and the alignment bugs that had piled up for two weeks are finally closed, including the ones that only showed on narrow phones.' : '消息流接上了 mock，记忆页和日记页换成同一套卡片排版，攒了两周的对齐问题终于清完了，包括那几处只在窄屏手机上才出现的。'
    D0[0][3] += dEn ? '\n\nLater we went through the list again: `MemoryScreen` still had rows starting at a different edge, the people list was shorter than the others, and a date was being cut in the middle. All fixed before midnight.\n\n- Message stream on the mock\n- Memory page in cards\n- Diary page in cards\n\nA_very_long_identifier_without_any_break_points_to_check_wrapping_in_the_article_body_0123456789' : '\n\n后来又把清单过了一遍：`MemoryScreen` 里还有几行左缘不齐，人物列表比别的行矮一截，有个日期被从中间截断了，都在睡前改完。\n\n- 消息流接上 mock\n- 记忆页换成卡片\n- 日记页换成卡片\n\nA_very_long_identifier_without_any_break_points_to_check_wrapping_in_the_article_body_0123456789'
    D0[2][3] = dEn ? 'Rain all day so you stayed in and finally sorted half of the Sichuan–Tibet road book including the stretch between Litang and Batang where lodging is hard to find and still not booked. Then tea.' : '下了一整天雨所以没出门终于把川藏线的路书整理了一半包括理塘到巴塘之间那段很难订到住宿而且现在还没订的路。然后泡了茶。'
  }
  // card 与 core/src/pam/mem/diary.py 的 card() 同形：{date, month, title, summary}；有标题用标题，没有就取正文第一句（去句末句号）当标题、第二句当一句话
  const diaryCard = (date, title, summary, body) => {
    if (title) return { date, month: date.slice(0, 7), title, summary: summary || '' }
    const [first = '', ...rest] = body.split(/(?<=[。.！？])/)
    return { date, month: date.slice(0, 7), title: first.replace(/[。.]$/, ''), summary: rest.join('').trim() }
  }
  const diaries = L(D0.map(([off, title, summary, diary]) => ({ date: day(off), title, diary, generatedAt: iso(now + off * 24 * H + 22 * H), ...(dOld || !summary ? {} : { summary }), card: diaryCard(day(off), title, dOld ? '' : summary, diary) })))
  add('diaries.list', () => ({ diaries, next_cursor: '', has_more: false, total: diaries.length }))
  add('diaries.get', ({ date }) => ({ diary: need(diaries.find((d) => d.date === date), '日记') }))

  // ---------- 灵感 ----------
  const insp = (id, name, summary, cat, tags, extra = {}) => ({ id, version: '1.0.0', name, summary, intro: summary, description: `${summary}\n\n加入后会出现在你的技能里，随时可以停用。`, market_category: cat, tags, icon: 'sparkle', adoption: null, actions: { add: true, run_demo: true, show_demo: false }, prerequisites: [], fixture: null, media: null, media_label: null, hidden: false, ...extra })
  // 带公开演示录屏的条目（卡片与详情出「看演示」）；录屏使用 mock 服务的同源地址。
  const demoIcon = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48"><rect width="48" height="48" fill="#dfe6f5"/><path d="M12 15h24M12 24h24M12 33h15" stroke="#5b6b8c" stroke-width="3" stroke-linecap="round"/></svg>')
  const demoGif = '/mock/inspiration-demo.gif'
  const demo = { actions: { add: true, run_demo: true, show_demo: true }, media: { icon: demoIcon, gif: demoGif, poster: null } }
  const catalog = [
    insp('weekly-review', '每周回顾', '每周日晚上把这一周的聊天、早报和完成的事汇成一页', '生产力', ['总结', '定时'], { ...demo, adoption: { catalog_id: 'weekly-review', version: '1.0.0', enabled: true, added_at: now - 5 * D, skill_ref: 'weekly-review', package_status: 'ok' } }),
    insp('receipt-sort', '发票整理', '把邮箱和相册里的发票按月份归档，报销前一键导出', '生活健康', ['报销', '邮箱'], { ...demo, prerequisites: [{ id: 'mail', type: 'connection', required: true, description: '需要连上邮箱', setup: 'connectors' }] }),
    insp('price-watch', '降价提醒', '盯住你想买的东西，降到心理价位时告诉你', '生活健康', ['购物', '浏览器']),
    insp('run-plan', '跑步计划', '按你的目标和最近的配速排一周训练', '生活健康', ['跑步', '目标'], { adoption: { catalog_id: 'run-plan', version: '1.0.0', enabled: false, added_at: now - 2 * D, skill_ref: 'run-plan', package_status: 'ok' } }),
    insp('birthday', '生日不忘', '记住朋友的生日，提前三天提醒并给礼物建议', '娱乐', ['人物', '提醒']),
    insp('paper-digest', '论文速读', '把 arXiv 链接读成一页要点，标出和你在做的事相关的段落', '知识工作', ['研究', '阅读'], demo),
  ]
  const entries = () => L(catalog)
  add('inspiration.list', ({ include_hidden } = {}) => ({ catalog_version: '2026.11', entries: entries().filter((e) => include_hidden || !e.hidden) }))
  add('inspiration.get', ({ catalog_id }) => { const entry = need(catalog.find((e) => e.id === catalog_id), '灵感'); return { entry, prerequisites: entry.prerequisites ?? [], fixture: null, media: entry.media?.gif ? { gif: entry.media.gif, icon: entry.media.icon, run_id: 'run-demo', recorded_at: '2026-11-04T00:00:00Z', recording_kind: 'actual_run', public: true } : null, runs: [] } })
  add('inspiration.add', ({ catalog_id }) => { const e = need(catalog.find((x) => x.id === catalog_id), '灵感'); e.adoption = { catalog_id, version: e.version, enabled: true, added_at: Date.now(), skill_ref: catalog_id, package_status: 'ok' }; emit('inspiration.updated', { catalog_id }); return { entry: e } })
  add('inspiration.set_enabled', ({ catalog_id, enabled }) => { const e = need(catalog.find((x) => x.id === catalog_id), '灵感'); if (e.adoption) e.adoption.enabled = !!enabled; emit('inspiration.updated', { catalog_id }); return { entry: e } })
  add('inspiration.visibility.set', ({ hidden = [] }) => { for (const e of catalog) e.hidden = hidden.includes(e.id); emit('inspiration.updated', {}); return { hidden } })
  add('inspiration.demo.get', () => ({ media: null }))
  add('inspiration.demo.prepare', ({ catalog_id }) => ({ catalog_id, fixture: null, readiness: { catalog_id, ready: true, blockers: [], checks: [] } }))
  add('inspiration.demo.run', ({ catalog_id, request_id }) => ({ run_id: nid('irun'), catalog_id, catalog_version: '1.0.0', fixture_version: '1', request_id, session_id: null, status: 'queued', blockers: [], outputs: [], error: null, created_at: Date.now(), updated_at: Date.now() }))

  // ---------- 技能 ----------
  add('skills.changes', () => ({ changes: L([{ at: now - 2 * H, kind: 'added', name: 'weekly-report', title: '写周报', ui_title: '写周报', by: 'audit' }]), kept: [] }))
  add('skills.list', () => ({ skills: L([
    { name: 'morning-brief', ui_title: '整理早报', ui_summary: '我会从你关注的来源里挑 5 条最值得看的，每天早上发给你。', learned: false, builtin: true, amends: null, status: 'active' },
    { name: 'weekly-review', ui_title: '每周回顾', ui_summary: '每周日晚上我把这一周的要点汇成一页。', learned: false, builtin: false, amends: null, status: 'active' },
    { name: 'tailnet-cmds', ui_title: 'tailnet 常用命令', ui_summary: '你问 tailscale 命令时，我先查这份速查表再回答。', learned: true, builtin: false, amends: null, status: 'active' },
  ]) }))

  // ---------- 记忆 ----------
  // 画像持续构建（docs/design/portrait.md §D）：聊天里说的带原话；从材料读出来的带 from、推断（hypothesis）、把握程度、几份材料（evidence），
  // 来自截图 / 照片的带 source.images（available=false = 原图过了保留期）；顶层 changes 是最近的变化，portrait.sentences 是画像按句和每句依据的条目
  const claim = (id, kind, text, quote, ago, extra = {}) => ({ claim_id: id, kind, text, quote, at: now - ago, valid_until: null, source: { kind: 'user', at: now - ago, session_id: MAIN }, unverified: false, hypothesis: false, confidence: 1, evidence: 0, ...extra })
  const read = (from, extra = {}) => ({ quote: '', hypothesis: true, confidence: 0.6, evidence: 1, source: { kind: 'external', from, ...extra.source }, ...Object.fromEntries(Object.entries(extra).filter(([k]) => k !== 'source')) })
  const pic = (id, ago, shot, available = true, type = shot ? 'chat' : 'photo') => ({ id, at: now - ago, type, shot, available })
  const memSections = [
    { key: 'recent', items: L([
      claim('c1', 'recent', '这周在给个人助理做 web 前端', '这周主要在弄 web 端', 2 * H),
      claim('c2', 'recent', '下周三 14:00 和李老师见面', '下周三下午要见李老师', D),
      claim('c8', 'recent', '最近在看川藏线自驾的攻略', '', 3 * H, read('手机截图', { pending: true, confidence: 0.3, source: { at: now - 5 * H, images: [pic('obs_shot_8821', 5 * H, true)] }, valid_until: now + 12 * D })),  // 只在聊天截图里看到：待印证
      claim('c9', 'recent', '在比较两款降噪耳机，倾向 Sony XM6', '', D, read('手机截图', { confidence: 0.8, evidence: 3, source: { at: now - D, images: [pic('obs_shot_8790', D, true, true, 'order'), pic('obs_shot_8712', 3 * D, true, true, 'web'), pic('gone_shot_6001', 95 * D, true, false, 'web')] } })),
    ]) },
    { key: 'preference', items: L([
      claim('c3', 'preference', '早上 9–11 点不想被消息打扰', '上午那两个小时别找我', 2 * D),
      claim('c4', 'preference', '回复尽量短，先给结论', '直接说结论就行', 6 * D),
      claim('c10', 'preference', '常点少油少辣的外卖', '', 4 * D, read('手机通知', { evidence: 2, confidence: 0.8 })),
    ]) },
    { key: 'fact', items: L([
      claim('c5', 'fact', '在北京工作，住朝阳', '我在朝阳这边', 20 * D),
      claim('c13', 'fact', '9 月工资到手 18,520 元', '', 12 * D, read('手机截图', { display: '9 月工资到手 •• 元', detail: '9 月工资到手 18,520 元', source: { at: now - 12 * D, images: [pic('obs_shot_7702', 12 * D, true, true, 'doc')] } })),  // 工资、体检的数字点开才看到
      claim('c11', 'fact', '养了一只橘猫', '', 9 * D, read('手机照片', { source: { at: now - 9 * D, images: [pic('obs_photo_3105', 9 * D, false)] } })),
      claim('c12', 'fact', '去年 10 月去过林芝', '', 30 * D, read('手机照片', { hypothesis: false, confidence: 0.9, evidence: 4, source: { at: now - 100 * D, images: [pic('gone_photo_0412', 100 * D, false, false)] } })),
    ]) },
    { key: 'ongoing', items: L([claim('c6', 'ongoing', '年底前跑完 300 公里', '今年想跑满 300 公里', 30 * D)]) },
    { key: 'boundary', items: L([{ ...claim('c7', 'boundary', '不要主动提前任', '以后别提她了', 40 * D), display: '有一件事你不希望我主动提', detail: '不要主动提前任', label: '' }]) },  // 边界不露细节（Core memory_files.page_items）
  ]
  let memChanges = L([
    { at: now - 2 * H, action: 'promoted', display: '去年 10 月去过林芝', reason: '另外三张照片也这么说', claim_id: 'c12' },
    { at: now - 5 * H, action: 'corroborated', display: '在比较两款降噪耳机，倾向 Sony XM6', reason: '又一张截图里有同一个订单页', claim_id: 'c9' },
    { at: now - D, action: 'extended', display: '最近在看川藏线自驾的攻略', reason: '昨天又截了一张路书', claim_id: 'c8' },
    { at: now - 2 * D, action: 'demoted', display: '常点少油少辣的外卖', reason: '最近两单点的是火锅', claim_id: 'c10' },
    { at: now - 3 * D, action: 'superseded', display: '在比较三款降噪耳机', reason: '新的说法更具体', claim_id: null },
    { at: now - 4 * D, action: 'merged', display: '在北京工作，住朝阳', reason: '和「住在朝阳区」说的是同一件事', claim_id: 'c5' },
    { at: now - 6 * D, action: 'expired', display: '在找新的健身房', reason: '', claim_id: null },
    { at: now - 9 * D, action: 'stale', display: '在用 Notion 记读书笔记', reason: '新的截图里换成了别的 App', claim_id: null },
  ])
  const sentences = [
    { text: '你是个做事有条理、不喜欢被打扰的人。', claims: ['c3'] },
    { text: '最近在全力做个人 AI 助理，同时在补跑步的进度。', claims: ['c1', 'c6'] },
    { text: '说话直接，喜欢先看结论。', claims: ['c4'] },
    { text: '闲下来在看川藏线的攻略，家里有只橘猫。', claims: ['c8', 'c11'] },
  ]
  // 画像按主题分段（portrait.themes，docs/design/portrait.md §E）：记忆页「我了解的你」一个主题一张卡。MOCK_PORTRAIT=sentences 看只有按句的旧 Core，=text 看只有整段的
  let themes = [
    { key: 'doing', label: '在做的事', sentences: [sentences[1]] },
    { key: 'rhythm', label: '日常节奏', sentences: [sentences[0]] },
    { key: 'likes', label: '偏好与习惯', sentences: [sentences[2], { text: '外卖常点少油少辣的。', claims: ['c10'] }] },
    { key: 'other', label: '其他', sentences: [sentences[3]] },
  ]
  // MOCK_LANG=en：记忆页的假数据换成英文（截英文图用）；MOCK_LONG=1：句子、名字都很长，看折行和截断
  const en = process.env.MOCK_LANG === 'en', long = !!process.env.MOCK_LONG
  const claimOf = (id) => memSections.flatMap((x) => x.items).find((c) => c.claim_id === id)
  if (en && !empty) {
    const T = { c1: ['Building the web client for a personal assistant this week', 'Mostly on the web client this week'], c2: ['Meeting Professor Li next Wednesday at 2 pm', 'I\'m seeing Professor Li next Wednesday afternoon'],
      c8: ['Reading up on a Sichuan–Tibet road trip', ''], c9: ['Comparing two noise-cancelling headphones, leaning towards the Sony XM6', ''], c3: ['Doesn\'t want messages between 9 and 11 in the morning', 'Leave me alone for those two hours'],
      c4: ['Prefers short replies, conclusion first', 'Just give me the conclusion'], c10: ['Often orders takeout with less oil and no chilli', ''], c5: ['Works in Beijing, lives in Chaoyang', 'I\'m over in Chaoyang'],
      c13: ['September take-home pay was 18,520 yuan', ''], c11: ['Has an orange cat', ''], c12: ['Went to Nyingchi last October', ''], c6: ['Run 300 km by the end of the year', 'I want to hit 300 km this year'], c7: ['Don\'t bring up my ex', 'Don\'t mention her again'] }
    for (const [id, [text, quote]] of Object.entries(T)) { const c = claimOf(id); if (c) Object.assign(c, { text, quote }) }
    Object.assign(claimOf('c13'), { display: 'September take-home pay was •• yuan', detail: 'September take-home pay was 18,520 yuan' })
    Object.assign(claimOf('c7'), { display: 'There\'s one thing you\'d rather I didn\'t bring up', detail: 'Don\'t bring up my ex' })
    const FROM = { 手机截图: 'Phone screenshots', 手机通知: 'Phone notifications', 手机照片: 'Phone photos' }
    for (const c of memSections.flatMap((x) => x.items)) if (c.source?.from) c.source.from = FROM[c.source.from] ?? c.source.from
    const C = [['Went to Nyingchi last October', 'Three more photos say the same'], ['Comparing two noise-cancelling headphones, leaning towards the Sony XM6', 'Another screenshot shows the same order page'], ['Reading up on a Sichuan–Tibet road trip', 'You saved another route map yesterday'],
      ['Often orders takeout with less oil and no chilli', 'The last two orders were hotpot'], ['Comparing three noise-cancelling headphones', 'The newer one is more specific'], ['Works in Beijing, lives in Chaoyang', 'Same thing as “lives in Chaoyang District”'], ['Looking for a new gym', ''], ['Keeps reading notes in Notion', 'Newer screenshots show a different app']]
    memChanges.forEach((c, i) => Object.assign(c, { display: C[i][0], reason: C[i][1] }))
    const S = ['You\'re organised and don\'t like being interrupted.', 'You\'re all in on building a personal AI assistant and catching up on your running.', 'You speak plainly and like the conclusion first.', 'In your spare time you read up on a Sichuan–Tibet road trip, and there\'s an orange cat at home.']
    sentences.forEach((x, i) => { x.text = S[i] })
    themes[2].sentences[1].text = 'Takeout is usually light on oil and chilli.'
    const L2 = { doing: 'What you\'re working on', rhythm: 'Daily rhythm', likes: 'Preferences and habits', other: 'Other' }
    for (const th of themes) th.label = L2[th.key]
  }
  if (long && !empty) {
    const more = en ? ' You also keep a long list of side projects, and you revisit it every weekend to decide which one deserves the next two weeks of evenings, which is why plans change often and you prefer I ask before assuming.' : '另外你手上还排着一长串想做的小项目，每个周末都会重新排一遍先后，所以计划经常变，你更希望我先问一句再动手，而不是按上周说的直接做下去。'
    themes[0].sentences.push({ text: more.trim(), claims: [] }, { text: more.trim(), claims: [] })
    themes[1].label = en ? 'Daily rhythm, routines and the hours you protect' : '日常节奏和不想被打扰的那几个小时'
    claimOf('c1').text = (en ? 'Building the web client for a personal assistant this week, including the memory page, the diary page and the long tail of alignment fixes nobody else wants to do' : '这周在给个人助理做 web 前端，包括记忆页、日记页，还有一长串没人想碰的对齐问题，周末前想全部收掉')
    memChanges[0].display = en ? 'Went to Nyingchi last October with two friends from university and drove the southern route back through Litang' : '去年 10 月和两个大学同学去过林芝，回程走的是南线，经理塘开回成都'
    memChanges[0].reason = en ? 'Three more photos and one hotel booking screenshot say the same thing about the dates and the route' : '另外三张照片和一张酒店订单截图里的日期、路线都对得上'
  }
  const portraitMode = process.env.MOCK_PORTRAIT
  const memPage = () => ({ portrait: { text: empty ? '' : sentences.map((s) => s.text).join(en ? ' ' : ''), updated_at: empty ? null : now - 8 * H, sentences: empty || portraitMode === 'text' ? [] : sentences,
    ...(empty || portraitMode ? {} : { themes }) },
    sections: memSections, unclaimed: null, count: memSections.reduce((n, s) => n + s.items.length, 0), retracted: L([{ claim_id: 'r1', kind: 'fact', display: en ? 'Planning to move to Shanghai next year' : '打算明年搬去上海', at: now - 3 * D, reason: '' }]), changes: memChanges })
  // memory.page 按需取：sections 点名要哪些块（不传：画像 + 第一节），limit / cursor 每节分页
  add('memory.page', (p = {}) => {
    const all = memPage()
    const keys = memSections.map((x) => x.key)
    const names = Array.isArray(p.sections) ? p.sections : ['portrait', keys[0]]
    const limit = p.limit ?? 50, start = Number(p.cursor ?? 0)
    const out = { count: all.count, totals: Object.fromEntries(memSections.map((x) => [x.key, x.items.length])),
      sections: memSections.filter((x) => names.includes(x.key)).map((x) => ({ ...x, items: x.items.slice(start, start + limit), total: x.items.length, next_cursor: start + limit < x.items.length ? String(start + limit) : null })) }
    for (const k of ['portrait', 'retracted', 'changes', 'unclaimed']) if (names.includes(k)) out[k] = all[k]
    return out
  })
  // 不再记的话题（T-097）：聊天里说「忘掉……」后屏蔽的；解除 / 撤销只在这份假数据里生效
  let blockedTopics = L([{ label: en ? 'Changing jobs' : '换工作', terms: [], at: now - 2 * D }, { label: en ? 'The old flat' : '以前租的房子', terms: [], at: null }])
  let lastUnblocked = null
  add('memory.topics.blocked', () => ({ topics: blockedTopics }))
  add('memory.topics.unblock', ({ label }) => { lastUnblocked = blockedTopics.find((x) => x.label === label) ?? null; blockedTopics = blockedTopics.filter((x) => x.label !== label); return { topics: blockedTopics } })
  add('memory.topics.undo', () => { if (lastUnblocked) { blockedTopics = [...blockedTopics, lastUnblocked]; lastUnblocked = null } return { topics: blockedTopics } })
  const findClaim = (id) => { for (const s of memSections) { const i = s.items.findIndex((c) => c.claim_id === id); if (i >= 0) return [s, i] } return [null, -1] }
  add('memory.claims.label', ({ claim_id, label }) => { const [s, i] = findClaim(claim_id); need(s, '记忆'); Object.assign(s.items[i], { label: label || '', display: label || '有一件事你不希望我主动提' }); emit('memory.updated', {}); return { claim_id, label: label || '' } })
  // 确认一条推断：之后算你确认过的（出处变成「你说的」，不再是推断）
  add('memory.claims.confirm', ({ claim_id }) => { const [s, i] = findClaim(claim_id); need(s, '记忆'); Object.assign(s.items[i], { hypothesis: false, confidence: 1, source: { ...s.items[i].source, kind: 'user', from: undefined } }); emit('memory.updated', {}); return { claim_id } })

  // ---------- 数据源（设置 › 数据源、记忆页「正在读」；Core ingest/rpc.py 的 sources.*）----------
  const src = (source, platform, kind, label, extra = {}) => ({ source, platform, origin: `${kind}:${source}`, label, state: 'idle', permission: 'granted', read_enabled: true, sync_enabled: true, cursor: {}, last_synced_at: now - H, items_count: 0, observations: 0, pending: 0, error: null, can_sync: true, progress: null, ...extra })
  const prog = (done, total, skipped, state, wait = null) => ({ done, total, skipped, oldest_at: now - 200 * D, state, wait })
  const dataSources = L([
    src('android.screenshots', 'android', 'image', '手机截图', { last_synced_at: now - 12 * 60e3, observations: 318, pending: 6, progress: prog(326, 2140, 8, 'waiting', 'wifi') }),
    src('android.pictures', 'android', 'image', '手机照片', { last_synced_at: now - 2 * D, observations: 40, progress: prog(40, 5312, 0, 'waiting', 'charging') }),
    src('android.notifications', 'android', 'message', '手机通知', { last_synced_at: now - 3 * 60e3, observations: 1284, pending: 12, state: 'syncing' }),
    src('android.contacts', 'android', 'device', '通讯录', { permission: 'not_determined', last_synced_at: null }),
    src('android.call_log', 'android', 'device', '通话记录', { read_enabled: false, last_synced_at: now - 9 * D, observations: 86 }),
    src('mac.screenshots', 'macos', 'image', '电脑截图', { last_synced_at: now - 40 * 60e3, observations: 212, progress: prog(214, 214, 2, 'done') }),
    src('mac.pictures', 'macos', 'image', '电脑上的图片', { last_synced_at: null, progress: prog(0, 0, 0, 'waiting', 'permission'), permission: 'denied' }),
    src('mac.safari_history', 'macos', 'browser', 'Safari 浏览记录', { last_synced_at: now - 20 * 60e3, observations: 3412, pending: 40 }),
    src('mac.fs', 'macos', 'file', '文件', { last_synced_at: now - 5 * H, observations: 1290, state: 'error', error: 'EPERM: operation not permitted' }),
    src('agent.claude_code', 'core', 'agent_runtime', 'Claude Code 会话', { permission: 'not_required', last_synced_at: now - 50 * 60e3, observations: 87 }),
  ])
  if (en) { const SL = { 'android.screenshots': 'Phone screenshots', 'android.pictures': 'Phone photos', 'android.notifications': 'Phone notifications', 'android.contacts': 'Contacts', 'android.call_log': 'Call log', 'mac.screenshots': 'Computer screenshots', 'mac.pictures': 'Pictures on this computer', 'mac.safari_history': 'Safari history', 'mac.fs': 'Files', 'agent.claude_code': 'Claude Code sessions' }; for (const x of dataSources) x.label = SL[x.source] ?? x.label }
  if (long && dataSources[0]) dataSources[0].label = en ? 'Screenshots from the phone you carry every day, including the work profile' : '每天带着的那台手机上的截图（含工作空间里的）'
  const findSource = (id) => need(dataSources.find((x) => x.source === id), '数据源')
  add('sources.list', () => ({ sources: dataSources }))
  add('sources.set', ({ source, read_enabled, sync_enabled }) => {
    const x = findSource(source)
    if (typeof read_enabled === 'boolean') x.read_enabled = read_enabled
    if (typeof sync_enabled === 'boolean') x.sync_enabled = sync_enabled
    emit('ingest.updated', { source, added: 0, change: 'settings' }); return { source }
  })
  // 整源删除：读到的内容、由它得出的记忆（这里按出处名对）、进度一起清掉，开关保留
  add('sources.forget', ({ source }) => {
    const x = findSource(source)
    const observations = x.observations; let claims = 0
    for (const s of memSections) s.items = s.items.filter((c) => (c.source?.kind === 'external' && c.source.from === x.label ? (claims++, false) : true))
    memChanges = memChanges.filter((c) => !c.claim_id || findClaim(c.claim_id)[0])
    Object.assign(x, { observations: 0, pending: 0, items_count: 0, last_synced_at: null, cursor: null, progress: null })
    emit('ingest.updated', { source, added: 0, change: 'forgotten' }); emit('memory.updated', {})
    return { source, observations, items: observations, claims, raw_deleted: true }
  })
  add('memory.claims.update', ({ claim_id, text }) => { const [s, i] = findClaim(claim_id); need(s, '记忆'); s.items[i].text = text; emit('memory.updated', {}); return {} })
  add('memory.claims.close', ({ claim_id }) => { const [s, i] = findClaim(claim_id); need(s, '记忆'); s.items.splice(i, 1); emit('memory.updated', {}); return { closed: 1 } })
  add('memory.claims.mute', ({ claim_id }) => { const [s, i] = findClaim(claim_id); need(s, '记忆'); s.items.splice(i, 1); emit('memory.updated', {}); return {} })
  add('memory.forget', ({ claim_id }) => {
    if (claim_id) { const [s, i] = findClaim(claim_id); if (s) s.items.splice(i, 1) }
    emit('memory.updated', {}); return { removed: true }
  })
  const pchanges = L([
    { change_id: 'pc1', summary: '回复更短，先给结论', day: day(-1), evidence: { count: 3, quotes: ['直接说结论就行', '太长了'] }, reverted: false },
    { change_id: 'pc2', summary: '少用感叹号', day: day(-3), evidence: { count: 2, quotes: ['别那么激动'] }, reverted: false },
  ])
  add('persona.changes.list', () => ({ changes: pchanges }))
  add('persona.changes.revert', ({ change_id }) => { const c = need(pchanges.find((x) => x.change_id === change_id), '改动'); c.reverted = true; emit('persona.changes.updated', {}); return {} })

  // ---------- 人物 ----------
  // 人多的时候的样子：几个圈子（各带成员）+ 一些不在圈子里的人；groups / members / last_at 同 Core people.index（名字都是编的）
  const SUR = ['周', '陈', '林', '许', '孟', '唐', '乔', '苏', '宋', '白'], GIV = ['晴', '一鸣', '可', '知远', '小满', '北辰', '念', '若谷']
  const fake = (i) => SUR[(i + 1) % SUR.length] + GIV[Math.floor((i + 1) / SUR.length) % GIV.length] // 80 个以内不重名，跳过上面已有的「周晴」
  const CIRCLES = [
    ['run-club', '朝阳夜跑群', '周二周四晚上一起跑步的群，你一般跟着周晴的配速。最近在商量十二月一起报半马。', 8],
    ['classmates', '大学同学', '本科一个班的同学，毕业后每年聚一次。最近在定今年聚会的时间和地方。', 12],
    ['team', '记账应用项目组', '一起做记账应用的同事。最近在赶导出功能，每周一对一次进度。', 15],
    ['family', '家人', '爸妈和姐姐一家。最近在商量春节回谁家过。', 4],
    ['book-club', '读书会', '每月一本书的线上读书会。这个月读的是一本讲城市的书。', 5],
    ['badminton', '羽毛球搭子', '周末约球的几个人。最近场地难订，在换时间。', 6],
  ]
  const TALK = ['最近在约下周一起吃饭。', '最近在帮你看导出功能的方案。', '最近在商量一起报名比赛。', '最近聊得不多，上次是互相问了近况。', '最近在等你回他一份材料。']
  const people = L((() => {
    const out = [
      { kind: 'person', slug: 'li-laoshi', display_name: '李老师', nickname: '', first_name: '', summary: '研究生导师，做多智能体。最近约了下周三见面，要看记忆压缩的进展。', rank: 1, updated: day(-1), last_at: day(-1), groups: [] },
      { kind: 'person', slug: 'xiaozhou', display_name: '周晴', nickname: '小周', first_name: '晴', summary: '大学室友，现在也是夜跑群的组织者。最近在拉你一起报十二月的半马。', rank: 2, updated: day(-3), last_at: day(-2), groups: ['run-club', 'classmates'] },
      { kind: 'person', slug: 'mom', display_name: '妈妈', nickname: '', first_name: '', summary: '住在杭州，每周日视频。最近在问你春节哪天回去。', rank: 3, updated: day(-6), last_at: day(-4), groups: ['family'] },
    ]
    let n = 0
    const groups = CIRCLES.map(([slug, display_name, summary, size], gi) => {
      const members = slug === 'run-club' ? ['xiaozhou'] : slug === 'classmates' ? ['xiaozhou'] : slug === 'family' ? ['mom'] : []
      while (members.length < size) {
        const i = n++, ps = 'p' + i
        out.push({ kind: 'person', slug: ps, display_name: fake(i), nickname: '', first_name: '', summary: `${display_name}里认识的。${TALK[i % TALK.length]}`, rank: 4 + i, updated: day(-(i % 40) - 1), last_at: day(-(i * 7 % 90) - 1), groups: [slug] })
        members.push(ps)
      }
      return { kind: 'group', slug, display_name, nickname: '', first_name: '', summary, rank: gi + 1, updated: day(-gi - 1), members, size: members.length + (slug === 'run-club' ? 1 : 0), last_at: '' }
    })
    for (let k = 0; k < 9; k++) { const i = n++; out.push({ kind: 'person', slug: 'p' + i, display_name: fake(i), nickname: '', first_name: '', summary: `通讯录里的联系人。${TALK[i % TALK.length]}`, rank: 4 + i, updated: day(-(i % 50) - 2), last_at: day(-(i * 11 % 120) - 3), groups: [] }) }
    for (const g of groups) g.last_at = g.members.map((m) => out.find((p) => p.slug === m).last_at).sort().pop()
    return [...out, ...groups]
  })())
  const pageSections = {
    person: { facts: '- 在清华带研究生，方向是多智能体协作\n- 喜欢喝普洱', history: '- 2022 年读研时认识', relationship: '- 导师，关系不错，每学期见两三次', in_common: '- 都关注 agent 记忆', open_threads: '- 下周三 14:00 见面，要带上记忆压缩的进展', strengthening: '- 见面时可以问他对分层记忆的看法' },
    group: { purpose: '每周二、周四晚上在朝阳公园夜跑', members: '- [周晴](person:xiaozhou) — 组织者\n- 老王', dynamics: '- 很随意，谁有空谁来', themes: '- 配速、跑鞋、比赛报名', open_threads: '- 12 月的半马要不要一起报' },
  }
  add('people.index', () => ({ people: '', groups: '', roster: people }))
  // 一页页给（同 Core people.page）：排序这里只按最近来往和亲近度；asks 是「是不是同一个人」的一问；merged 记并进来的页，可以拆开
  const pub = (r) => ({ kind: r.kind, slug: r.slug, display_name: r.display_name, nickname: r.nickname, first_name: r.first_name, summary: r.summary, last_at: r.last_at })
  const recent = (a, b) => (b.last_at || '').localeCompare(a.last_at || '') || a.rank - b.rank
  const asks = [{ pair_id: 'ps1', a: 'p3', b: 'p52' }]
  const merged = {}
  add('people.page', ({ part = 'home', slug = '', q = '', offset = 0, limit }) => {
    const k = String(q).trim().toLowerCase(), hit = (r) => !k || [r.display_name, r.nickname, r.summary, ...(merged[r.slug] || []).map((m) => m.display_name)].join('\n').toLowerCase().includes(k)
    const ps = new Map(people.filter((r) => r.kind === 'person').map((r) => [r.slug, r])), inside = new Set()
    const circles = people.filter((r) => r.kind === 'group').sort(recent).map((g) => {
      const all = g.members.map((m) => ps.get(m)).filter(Boolean).sort(recent)
      all.forEach((x) => inside.add(x.slug))
      return [g, hit(g) ? all : all.filter(hit)]
    }).filter(([g, ms]) => !k || hit(g) || ms.length)
    const loose = [...ps.values()].filter((x) => !inside.has(x.slug) && hit(x)).sort(recent)
    const crow = ([g, ms]) => ({ ...pub(g), size: Math.max(g.size, ms.length), members: { rows: ms.slice(0, 3).map(pub), total: ms.length } })
    const n = Math.min(limit || 20, 50)
    if (part === 'home') return { circles: { rows: circles.slice(0, 5).map(crow), total: circles.length }, loose: { rows: loose.slice(0, 6).map(pub), total: loose.length }, folded: true, step: 20,
      ask: asks.filter((a) => ps.has(a.a) && ps.has(a.b)).map((a) => ({ pair_id: a.pair_id, a: pub(ps.get(a.a)), b: pub(ps.get(a.b)) })) }
    if (part === 'circles') return { rows: circles.slice(offset, offset + n).map(crow), total: circles.length }
    if (part === 'loose') return { rows: loose.slice(offset, offset + n).map(pub), total: loose.length }
    if (part === 'members') { const ms = (circles.find(([g]) => g.slug === slug) || [null, []])[1]; return { rows: ms.slice(offset, offset + n).map(pub), total: ms.length } }
    const flat = k ? [...[...ps.values()].filter(hit), ...people.filter((r) => r.kind === 'group' && hit(r))] : []
    return { rows: flat.slice(offset, offset + n).map(pub), total: flat.length }
  })
  const mergeInto = (src, dst) => {
    const i = people.findIndex((x) => x.kind === 'person' && x.slug === src)
    const row = need(people[i], '这个人')
    people.splice(i, 1)
    for (const g of people) if (g.kind === 'group') g.members = [...new Set(g.members.map((m) => (m === src ? dst : m)))]
    ;(merged[dst] ||= []).push({ pair_id: 'ps' + Date.now(), display_name: row.display_name, row })
    emit('people.updated', { merged: 1 })
  }
  add('people.same', ({ pair_id, same }) => { const i = asks.findIndex((a) => a.pair_id === pair_id), a = need(asks[i], '这一问'); asks.splice(i, 1); if (same) mergeInto(a.a, a.b); else emit('people.updated', {}); return { slug: same ? a.b : '' } })
  add('people.merge', ({ src, dst }) => { mergeInto(src, dst); return { slug: dst } })
  add('people.split', ({ pair_id }) => {
    for (const list of Object.values(merged)) { const i = list.findIndex((m) => m.pair_id === pair_id); if (i >= 0) { const [m] = list.splice(i, 1); people.push(m.row); emit('people.updated', { split: 1 }); return { slug: m.row.slug } } }
    need(null, '这条合并记录')
  })
  add('people.get', ({ kind, slug }) => { const r = people.find((p) => p.kind === kind && p.slug === slug); return { page: r ? { kind, slug, path: `people/${slug}.md`, meta: { display_name: r.display_name, nickname: r.nickname, summary: r.summary, rank: r.rank, updated: r.updated }, sections: pageSections[kind], ...(kind === 'person' ? { merged: (merged[slug] || []).map(({ pair_id, display_name }) => ({ pair_id, display_name })) } : {}) } : null } })
  add('people.forget', ({ kind, slug }) => { const i = people.findIndex((p) => p.kind === kind && p.slug === slug); if (i >= 0) people.splice(i, 1); emit('people.updated', { forgotten: 1 }); return { removed: true, groups_scrubbed: 0, verified_clean: true } })

  // ---------- 服务 ----------
  const connectors = L([
    { id: 'imap_mail', name: '邮箱', summary: '读邮件、找发票和快递通知', icon: 'mail', status: 'connected', aliases: ['email', 'mail'] },
    { id: 'caldav', name: '日历', summary: '看日程、帮你约时间', icon: 'calendar', status: 'connected', aliases: ['calendar'] },
    { id: 'notion', name: 'Notion', summary: '读写你的 Notion 页面', icon: 'connector', status: 'disconnected', aliases: [] },
    { id: 'mcp:github', name: 'GitHub', summary: '查仓库、PR 和 issue', icon: 'connector', status: 'not_configured', aliases: ['gh'] },
  ])
  const conn = (id) => need(connectors.find((c) => c.id === id), '服务')
  add('connectors.list', () => ({ connectors }))
  add('connectors.get', ({ id, check }) => { const c = conn(id); return { connector: { ...c, ...(check && c.status === 'connected' ? { check: id === 'caldav' ? { status: 'reauth_required' } : { status: 'connected', account: 'yo***@gmail.com' } } : {}) } } })
  add('connectors.disconnect', ({ id }) => { const c = conn(id); c.status = 'disconnected'; return { connector: c } })
  methods['connectors.connect'] ??= ({ id }) => { const c = conn(id); if (c.status === 'not_configured') throw new RpcError('not_configured', '还没填凭据'); c.status = 'connected'; return { connector: c } }

  // ---------- 消息频道 ----------
  const channels = L([
    { id: 'ch_wx', provider: 'wechat', account_label: '小羽（微信）', status: 'connected', status_detail: null, running: true, owner_paired: true, webhook_url: null },
    { id: 'ch_tg', provider: 'telegram', account_label: '@familiar_yoli_bot', status: 'degraded', status_detail: '最近一次收消息失败，正在重试', running: true, owner_paired: true, webhook_url: null },
  ])
  const providers = [['wechat', '微信'], ['telegram', 'Telegram'], ['feishu', '飞书'], ['dingtalk', '钉钉'], ['qq', 'QQ'], ['wecom', '企微智能机器人'], ['discord', 'Discord'], ['slack', 'Slack']]
  add('channels.list', () => ({ channels, providers: providers.map(([id, name]) => ({ id, name, connected: channels.some((c) => c.provider === id) })) }))
  const connSessions = new Map()
  add('channels.connect', ({ provider, channel_id }) => { const s = { session_id: nid('cs'), provider, status: 'pending', open_url: null, qr_url: provider === 'wechat' ? 'https://example.com/qr.png' : null, expires_at: Date.now() + 5 * 60e3, channel_id: channel_id ?? null, error: null, needs_input: provider === 'telegram' ? { field: 'bot_token', label: 'Bot Token', secret: true } : null }; connSessions.set(s.session_id, s); return s })
  add('channels.connect.get', ({ session_id }) => need(connSessions.get(session_id), '连接'))
  add('channels.connect.input', ({ session_id }) => { const s = need(connSessions.get(session_id), '连接'); Object.assign(s, { status: 'connected', needs_input: null, channel_id: nid('ch') }); emit('channels.updated', {}); return s })
  add('channels.connect.cancel', ({ session_id }) => { const s = connSessions.get(session_id); if (s) s.status = 'cancelled'; return s ?? {} })
  add('channels.disconnect', ({ channel_id, id }) => { const i = channels.findIndex((c) => c.id === (channel_id ?? id)); if (i >= 0) channels.splice(i, 1); emit('channels.updated', {}); return {} })
  let connectorDefault = 'auto_allow'
  add('channels.permission_defaults.get', () => ({ connector_default: connectorDefault }))
  add('channels.permission_defaults.set', ({ connector_default }) => { connectorDefault = connector_default; emit('channels.updated', {}); return { connector_default } })
  add('channels.permission_defaults.reset', () => { connectorDefault = 'auto_allow'; emit('channels.updated', {}); return { connector_default: connectorDefault } })
  const recips = L([
    { id: 1, source: 'channel:wechat', recipient_key: 'wxid_mom', display_name: '妈妈', mode: 'allow', created_at: now - 3 * D },
    { id: 2, source: 'channel:wechat', recipient_key: 'wxid_xiaozhou', display_name: '周晴', mode: 'allow', created_at: now - 2 * D },
    { id: 3, source: 'channel:telegram', recipient_key: 'tg_10023', display_name: 'Alex', mode: 'deny', created_at: now - D },
    { id: 4, source: 'imap_mail', recipient_key: 'li@tsinghua.edu.cn', display_name: '李老师', mode: 'allow', created_at: now - 5 * D },
  ])
  add('channels.recipients.list', ({ source } = {}) => ({ recipient_permissions: recips.filter((r) => !source || r.source === source || r.source === `channel:${source}`) }))
  add('channels.recipients.revoke', ({ id }) => { const i = recips.findIndex((r) => r.id === id); if (i >= 0) recips.splice(i, 1); emit('channels.updated', {}); return {} })
  add('channels.approvals.decide_all', (p) => ({ ok: (p.approval_ids || []).length, failed: 0, results: [] }))
  add('channels.approvals.edit', () => ({}))

  // ---------- 权限 ----------
  const grants = L([
    { grant_id: 'gr1', tool: 'channel:message', effect: 'allow', scope_kind: 'recipient', scope_value: '妈妈', lifetime: 'durable', scope_type: null, scope_title: '', channel: 'message', created_at: now - 3 * D, source_approval: null },
    { grant_id: 'gr2', tool: 'channel:web', effect: 'allow', scope_kind: 'domain', scope_value: '12306.cn', lifetime: 'durable', scope_type: null, scope_title: '', channel: 'web', created_at: now - 2 * H, source_approval: null },
    { grant_id: 'gr3', tool: 'channel:sms', effect: 'deny', scope_kind: 'channel', scope_value: 'sms', lifetime: 'durable', scope_type: null, scope_title: '', channel: 'sms', created_at: now - 9 * D, source_approval: null },
  ])
  add('grants.list', () => ({ grants: grants.map(g => ({ ...g, expires_at: null, phone: null, danger: null })) }))
  const taskGrants = L([{ grant_id: 'task_web_1', effect: 'allow', what: 'web', channel: 'web', risk: '', target: 'example.org', tool: 'channel:web', upload: false, how: 'task', decided_where: '', task: { kind: 'browser', title: '提交活动报名表', session_id: MAIN }, at: now - 12 * 60e3 }])
  add('grants.task.list', () => ({ grants: taskGrants }))
  add('grants.revoke', ({ grant_id }) => {
    for (const list of [grants, taskGrants]) {
      const i = list.findIndex((g) => g.grant_id === grant_id)
      if (i >= 0) list.splice(i, 1)
    }
    return {}
  })

  // ---------- 登录请求（空） ----------
  add('login_requests.list', () => ({ requests: [] }))
  add('login_requests.decide', () => ({}))

  // ---------- 设备 / 网络 ----------
  add('auth.events.list', () => ({ this_node_id: null, events: L([{ id: 1, at: now - 2 * H, kind: 'device_joined', node_id: 'pixel-9', name: 'Pixel 9', platform: 'android', method: 'pairing', route: 'lan', by_name: '' }]) }))
  add('phone.tasks.list', () => ({ tasks: [], parallel: {}, note: '手机上没有任务在做' }))
  add('devices.removed', () => ({ devices: [] }))
  add('relay.get', () => ({ relay_url: '', managed: false, configured: false, suggested: 'https://relay.example.invalid', source: 'default', error: '', custom: '', custom_key: false, connected: false, available: false, entry: '' }))
  add('devices.rename', ({ node_id, name }) => { const d = devices.find((x) => x.node_id === node_id); if (d) d.name = name; emit('devices.updated', { change: 'renamed', node_id }); return {} })
  add('devices.remove', ({ node_id }) => { const i = devices.findIndex((x) => x.node_id === node_id); if (i >= 0) devices.splice(i, 1); emit('devices.updated', { change: 'removed', node_id }); return {} })
  let net = { mode: 'public', public_available: true, via_public: false }
  add('network.get', () => net)
  add('network.set', ({ mode }) => { net = { ...net, mode }; emit('network.updated', net); return net })

  // ---------- 主动消息 ----------
  const pushClasses = { all: ['blocked', 'asked', 'urgent'], blocked: ['blocked'], off: [] }
  let pushLevel = 'all'
  const pushSettings = () => ({ level: pushLevel, classes: pushClasses[pushLevel], quiet_classes: ['blocked'] })
  add('push.settings', pushSettings)
  add('push.settings.update', ({ level }) => {
    if (Object.hasOwn(pushClasses, level)) pushLevel = level
    emit('push.settings.updated', pushSettings())
    return pushSettings()
  })
  let proactive = { enabled: true, speak_up: 'worth',
    quiet_hours: { enabled: true, start: '23:00', end: '08:00', learned: true }, morning: { enabled: true }, timezone: 'Asia/Shanghai',
    categories: [{ key: 'reminder', enabled: true }, { key: 'news', enabled: true }, { key: 'idea', enabled: false }, { key: 'care', enabled: true, paused_until: iso(now + 2 * D) }],
    noted_preferences: ['上午 9–11 点别打扰', '周末少发'], delivered_today: 1 }
  add('proactive.settings', () => proactive)
  add('proactive.settings.update', (patch) => {
    proactive = { ...proactive, ...patch, quiet_hours: { ...proactive.quiet_hours, ...(patch.quiet_hours ?? {}) }, morning: { ...proactive.morning, ...(patch.morning ?? {}) },
      categories: patch.categories ? proactive.categories.map((c) => ({ ...c, ...(patch.categories.find((x) => x.key === c.key) ?? {}) })) : proactive.categories }
    emit('proactive.settings.updated', proactive); return proactive
  })

  // ---------- 模型来源 ----------
  const checks = [{ id: 'reply', ok: true, ms: 820 }, { id: 'tools', ok: true, ms: 1350 }, { id: 'json_schema', ok: true, ms: 990, required: false }]
  let sources = [
    { id: 'u1', kind: 'user', name: 'DeepSeek', preset: 'deepseek', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat', key_hint: '9f3a', has_key: true, enabled: true, unreadable: false, checks, tested_at: now - D, structured: 'json_schema', cooling: false, in_use: true, paid: true },
    { id: 'platform', kind: 'platform', name: '平台模型', model: 'claude-sonnet-4.5', providers: ['Strata'], enabled: true, cooling: false, in_use: false, paid: false },
  ]
  const presets = [
    { id: 'openai', name: 'OpenAI', base_url: 'https://api.openai.com/v1', model: 'gpt-5-mini', key_url: 'https://platform.openai.com/api-keys' },
    { id: 'deepseek', name: 'DeepSeek', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat', key_url: 'https://platform.deepseek.com/api_keys' },
    { id: 'openrouter', name: 'OpenRouter', base_url: 'https://openrouter.ai/api/v1', model: 'anthropic/claude-sonnet-4.5', key_url: 'https://openrouter.ai/keys' },
    { id: 'custom', name: '自定义（OpenAI 兼容）', name_en: 'Custom (OpenAI compatible)', base_url: '', model: '', key_url: '' },
  ]
  let paidPolicy = 'ask'
  const modelsView = () => {
    const live = sources.filter((s) => s.enabled)
    const inUse = live[0]?.id ?? null
    const rows = sources.map((s) => ({ ...s, in_use: s.id === inUse }))
    return { sources: rows, in_use: inUse, presets, usable: live.length > 0, share: { available: true, enabled: true, relay: 'https://relay.example.com', my_id: 'heyi' }, paid_fallback: { policy: paidPolicy }, free_compute: { state: 'off' } }
  }
  const upd = () => { emit('models.updated', { order: sources.map((s) => s.id) }); return modelsView() }
  add('models.list', () => modelsView())
  add('models.remove', ({ id }) => { if (!sources.some((s) => s.id === id)) throw new RpcError('not_found', '来源不存在'); sources = sources.filter((s) => s.id !== id); return upd() })
  add('models.order', ({ order, disabled }) => {
    if (order) sources = order.map((id) => sources.find((s) => s.id === id)).filter(Boolean).concat(sources.filter((s) => !order.includes(s.id)))
    if (disabled) for (const s of sources) s.enabled = !disabled.includes(s.id)
    return upd()
  })
  add('models.paid_fallback.set', ({ policy }) => { paidPolicy = policy; emit('models.updated', {}); return { policy } })
  add('models.free_compute.use', () => ({ ok: false, code: 'off', error: '官方免费算力还没开放' }))
  add('models.share_known', () => ({ known: false }))
  add('models.share_quota', ({ id }) => need(sources.find((s) => s.id === id), '来源'))
  add('models.share_redeem', () => ({ ok: false, code: 'bad_code', error: '这个口令不对，检查一下有没有抄错' }))

  // ---------- 共享算力（最简空实现，share 分支会在 server.mjs 补全） ----------
  add('share.list', () => ({ shares: [], relay: { configured: true, connected: true }, host: { max_shared_concurrency: null, active_requests: 0 } }))
  add('share.usage', () => ({ member_usage: [] }))
  add('share.relay.get', () => ({ url: 'https://relay.example.com', recommended: 'https://relay.example.com', configured: true, connected: true }))

  // ---------- 浏览器 ----------
  add('browser.lease', ({ title = '我的浏览器' } = {}) => ({ browser_task_id: nid('bt'), session_id: MAIN, title, status: 'running', display_status: '运行中', preview_available: false, vnc_available: true, current_site: null, latest_screenshot: null, tabs: [], updated_at_ms: Date.now(), control_owner: 'user', takeover_allowed: true }))
  for (const m of ['get', 'present', 'heartbeat', 'release', 'remove', 'set_files', 'end_and_release'])
    add(`browser_task.${m}`, ({ browser_task_id }) => (m === 'remove' ? { removed: true, browser_task_id } : { browser_task_id, control_owner: 'user', task: { browser_task_id, session_id: MAIN, title: '浏览器', status: 'running' } }))

  // ---------- Bot / 群聊 ----------
  const bots = [
    { bot_id: 'bot_main', name: 'mili', avatar: null, label: '主助理', model: null, tools: [], purpose: null, is_main: true, archived: false, session_id: MAIN, created_at: now - 60 * D },
    ...L([
      { bot_id: 'bot_run', name: '跑步教练', avatar: '🏃', label: '教练', model: 'gpt-5-mini', tools: ['web.search'], purpose: '按你的目标排训练、看配速', is_main: false, archived: false, session_id: 'ses_bot_run', created_at: now - 10 * D },
      { bot_id: 'bot_write', name: '写作搭子', avatar: '✍️', label: '编辑', model: null, tools: [], purpose: '帮你改周报和读书笔记', is_main: false, archived: false, session_id: 'ses_bot_write', created_at: now - 4 * D },
    ]),
  ]
  add('bots.list', ({ include_archived } = {}) => ({ bots: bots.filter((b) => include_archived || !b.archived) }))
  add('bots.create', (p) => { const b = { bot_id: nid('bot'), avatar: null, label: null, model: null, tools: [], purpose: null, ...p, is_main: false, archived: false, session_id: nid('ses'), created_at: Date.now() }; bots.push(b); emit('bots.updated', { bot_id: b.bot_id }); return { bot: b } })
  add('bots.update', ({ bot_id, ...p }) => { const b = need(bots.find((x) => x.bot_id === bot_id), 'Bot'); Object.assign(b, p); emit('bots.updated', { bot_id }); return { bot: b } })
  add('bots.archive', ({ bot_id }) => { const b = need(bots.find((x) => x.bot_id === bot_id), 'Bot'); b.archived = true; emit('bots.updated', { bot_id }); return { bot: b } })
  add('bots.unarchive', ({ bot_id }) => { const b = need(bots.find((x) => x.bot_id === bot_id), 'Bot'); b.archived = false; emit('bots.updated', { bot_id }); return { bot: b } })
  const member = (b) => ({ bot_id: b.bot_id, name: b.name, avatar: b.avatar, label: b.label, is_main: b.is_main })
  const groups = L([{ group_id: 'grp_1', session_id: 'ses_grp1', name: '周末跑步小组', display_name: '周末跑步小组', avatar: null, members: bots.map(member), typing: [], snippet: '跑步教练：周六 7 点，15 公里慢跑', unread_count: 1, updated_at: now - 30 * 60e3, archived: false }])
  if (!empty) {
    for (const b of bots.filter((x) => !x.is_main)) history[b.session_id] ??= []
    history.ses_grp1 ??= [
      { message_id: 'g1m1', role: 'user', text: '这周六练什么？', presentations: [], created_at: iso(now - 40 * 60e3) },
      { message_id: 'g1m2', role: 'assistant', bot_id: 'bot_run', text: '周六 7 点，15 公里慢跑，配速 6:30 左右就行。', presentations: [], created_at: iso(now - 30 * 60e3) },
    ]
  }
  const grp = (p) => need(groups.find((g) => g.group_id === p.group_id || g.session_id === p.session_id), '群聊')
  add('groups.list', () => ({ groups: groups.filter((g) => !g.archived) }))
  add('groups.get', (p) => ({ group: grp(p) }))
  add('groups.create', ({ name = '', bot_ids = [] }) => {
    const sid = nid('ses'), ms = bots.filter((b) => b.is_main || bot_ids.includes(b.bot_id)).map(member)
    const g = { group_id: nid('grp'), session_id: sid, name, display_name: name || ms.map((m) => m.name).join('、'), avatar: null, members: ms, typing: [], snippet: '', unread_count: 0, updated_at: Date.now(), archived: false }
    groups.push(g); history[sid] = []; emit('groups.updated', { group_id: g.group_id }); return { group: g }
  })
  add('groups.update', (p) => { const g = grp(p); if (p.name != null) { g.name = p.name; g.display_name = p.name || g.display_name } if (p.avatar !== undefined) g.avatar = p.avatar; emit('groups.updated', { group_id: g.group_id }); return { group: g } })
  add('groups.add_members', (p) => { const g = grp(p); for (const id of p.bot_ids ?? []) { const b = bots.find((x) => x.bot_id === id); if (b && !g.members.some((m) => m.bot_id === id)) g.members.push(member(b)) } emit('groups.updated', { group_id: g.group_id }); return { group: g } })
  add('groups.remove_members', (p) => { const g = grp(p); g.members = g.members.filter((m) => !(p.bot_ids ?? []).includes(m.bot_id)); emit('groups.updated', { group_id: g.group_id }); return { group: g } })
  add('groups.archive', (p) => { const g = grp(p); g.archived = true; emit('groups.updated', { group_id: g.group_id }); return { group: g } })

  // ---------- 工作流 ----------
  const wfSaved = L([
    { name: 'weekly-report', title: '写周报', description: '查数据、写风险、排下周计划，三步并行再汇总', phases: [{ title: '收集' }, { title: '起草' }, { title: '汇总' }], args: [{ name: 'week', required: false, default: '本周' }], agents_estimate: 3, error: null, last_run: { run_id: 'wr1', status: 'done', at: now - 2 * D } },
    { name: 'paper-compare', title: '对比三篇论文', description: '每篇一个子任务读完，再列异同', phases: [{ title: '分头读' }, { title: '对比' }], args: [{ name: 'urls', required: true }], agents_estimate: 4, error: null, last_run: { run_id: 'wr2', status: 'running', at: now - 10 * 60e3 } },
  ])
  const run = (id, name, title, status, ago, extra = {}) => ({ run_id: id, session_id: `ses_${id}`, name, title, description: '', saved: true, status, phase: null, agents_done: 3, agents_total: 3, agents_estimate: 3, args: {}, result: null, summary: '', error: null, resumed_from: null, approval_id: null, created_at: now - ago, started_at: now - ago, ended_at: status === 'running' ? null : now - ago + 4 * 60e3, duration_ms: status === 'running' ? null : 4 * 60e3, ...extra })
  const wfRuns = L([
    run('wr2', 'paper-compare', '对比三篇论文', 'running', 10 * 60e3, { phase: '分头读', agents_done: 2, agents_total: 4 }),
    run('wr1', 'weekly-report', '写周报', 'done', 2 * D, { summary: '第 44 周周报已写好，放在产物里。' }),
    run('wr0', 'weekly-report', '写周报', 'failed', 9 * D, { error: '数据源连不上', summary: '', agents_done: 1 }),
  ])
  const step = (seq, phase, label, status, ms) => ({ step_id: `st${seq}`, seq, phase, label, status, cached: false, session_id: null, output: null, error: status === 'failed' ? '数据源连不上' : null, duration_ms: ms })
  add('workflows.list_saved', () => ({ workflows: wfSaved }))
  add('workflows.runs', () => ({ runs: wfRuns }))
  add('workflows.run_detail', ({ run_id }) => {
    const r = need(wfRuns.find((x) => x.run_id === run_id), '运行')
    const steps = r.name === 'paper-compare'
      ? [step(1, '分头读', '读论文 A', 'done', 80e3), step(2, '分头读', '读论文 B', 'done', 95e3), step(3, '分头读', '读论文 C', 'running', null), step(4, '对比', '列异同', 'pending', null)]
      : [step(1, '收集', '查第 44 周数据', r.status === 'failed' ? 'failed' : 'done', 60e3), step(2, '起草', '写风险', r.status === 'failed' ? 'stopped' : 'done', 70e3), step(3, '汇总', '合成周报', r.status === 'failed' ? 'stopped' : 'done', 50e3)]
    const phases = [...new Set(steps.map((s) => s.phase))].map((title) => ({ title, steps: steps.filter((s) => s.phase === title) }))
    return { run: r, phases, steps, log: `${iso(r.started_at)} 开始\n` }
  })
  add('workflows.start', ({ name }) => { const w = need(wfSaved.find((x) => x.name === name), '工作流'); const r = run(nid('wr'), name, w.title, 'running', 0, { agents_done: 0 }); r.created_at = r.started_at = Date.now(); wfRuns.unshift(r); emit('workflows.updated', { run_id: r.run_id }); return { run_id: r.run_id, status: 'running' } })
  add('workflows.delete_saved', ({ name }) => { const i = wfSaved.findIndex((x) => x.name === name); if (i >= 0) wfSaved.splice(i, 1); emit('workflows.updated', {}); return {} })
  for (const m of ['stop', 'resume']) add(`workflows.${m}`, ({ run_id }) => { const r = need(wfRuns.find((x) => x.run_id === run_id), '运行'); r.status = m === 'stop' ? 'stopped' : 'running'; emit('workflows.updated', { run_id }); return { run_id, status: r.status } })

  // ---------- 应用内搜索：同 Core search._side，有可见消息的旁聊先列标题命中，再列正文命中 ----------
  add('search', ({ query = '', types, limit = 5, offset = 0 }) => {
    const norm = (s) => (s ?? '').normalize('NFKC').toLowerCase()
    const terms = [...new Set(norm(query.slice(0, 100)).split(/\s+/).filter(Boolean).map((w) => w.slice(0, 32)))].slice(0, 8)
    const hit = (s) => terms.length > 0 && terms.every((w) => norm(s).includes(w))
    const snip = (s) => (s.length > 120 ? `${s.slice(0, 119)}…` : s).replace(/[*#`]/g, '')
    const all = { chat: [], side: [], artifact: [] }
    for (const s of sessions) {
      const visible = (history[s.session_id] ?? []).filter((m) => ['user', 'assistant'].includes(m.role) && m.text && !m.meta?.hidden)
      if (!visible.length) continue
      const type = s.session_id === MAIN ? 'chat' : 'side'
      const session = { type, session_id: s.session_id, session_title: s.title, session_kind: s.kind, archived: !!s.archived }
      if (type === 'side' && hit(s.title)) all.side.push({ ...session, id: s.session_id, title: s.title, snippet: '', ts: Date.parse(s.updated_at) || null, match: 'title' })
      for (const m of visible) if (hit(m.text)) {
        all[type].push({ ...session, id: m.message_id, title: '', snippet: snip(m.text), ts: Date.parse(m.created_at) || null, role: m.role, match: 'message' })
      }
    }
    for (const rows of [all.chat, all.side]) rows.sort((a, b) => Number(b.match === 'title') - Number(a.match === 'title') || b.ts - a.ts)
    // 同 Core：HTML 产物的摘要是文件开头的源码（Mac MC3 ⌘K 里露标签）
    for (const a of artifacts) if (hit(`${a.title} ${a.preview ?? ''}`)) all.artifact.push({ type: 'artifact', id: a.artifact_id, title: a.title, snippet: snip(a.kind === 'html' && a.content ? a.content : a.preview ?? ''), ts: Date.parse(a.created_at) || null, kind: a.kind, ext: a.kind === 'html' ? 'html' : undefined })
    const groups = Object.entries(all).filter(([k, xs]) => xs.length && (!types || types.includes(k))).map(([type, xs]) => ({ type, total: xs.length, items: xs.slice(offset, offset + limit) }))
    return { query, terms, groups }
  })

  // ---------- 数据控制 / 模块 ----------
  const outputPrefs = { pref: 'cards', default: 'cards', choices: ['cards', 'documents'], feed_sync: true }
  const replyPrefs = { busy_send: 'queue', default: 'queue', choices: ['queue', 'steer'] }
  add('output.prefs.get', () => outputPrefs)
  add('output.prefs.set', ({ pref, feed_sync }) => {
    if (outputPrefs.choices.includes(pref)) outputPrefs.pref = pref
    if (typeof feed_sync === 'boolean') outputPrefs.feed_sync = feed_sync
    emit('output.prefs.updated', outputPrefs)
    return outputPrefs
  })
  add('reply.prefs.get', () => replyPrefs)
  add('reply.prefs.update', ({ busy_send }) => {
    if (replyPrefs.choices.includes(busy_send)) replyPrefs.busy_send = busy_send
    return replyPrefs
  })
  add('config.overrides', () => ({ design_dir: '~/.pam/design', overrides: [], features: [], client_config: { values: { edition: { unrestricted: false } }, rev: 'mock-default', features: { group: false } } }))
  add('edition.get', () => ({ unrestricted: false, overridden: false }))
  const updateStatus = () => ({ current: '0.6.1', build: 0, state: 'latest', can_apply: true })
  add('update.core.status', updateStatus)
  add('update.core.check', updateStatus)
  add('data.storage', () => ({ used: 24 * 1024 ** 2, free: 32 * 1024 ** 3, level: 'ok', parts: [
    { key: 'db', label: '聊天和记忆', bytes: 16 * 1024 ** 2, text: '16 MB' },
    { key: 'backups', label: '自动备份', bytes: 8 * 1024 ** 2, text: '8 MB' },
  ], text: 'Familiar 占用 24 MB，这台机器还剩 32 GB' }))
  add('data.backups.list', () => ({ backups: L([{ backup_id: 'bak_0123456789ab', reason: 'restore', name: `Familiar-${day(-1)}.zip`, size: 8 * 1024 ** 2, created_at: now - D, url: '/v1/exports/bak_0123456789ab' }]) }))
  add('artifacts.shares', () => ({ shares: L(artifacts.filter((a) => a.artifact_id === 'art_html').map(({ artifact_id, title, kind }) => ({ artifact_id, title, kind, type: 'web', share_url: 'https://example.invalid/v1/shared/demo-run-plan', shared_at: now - H }))) }))
  add('data.recovery.status', () => ({ pending: null, held: {}, backup: null }))
  add('data.export', () => ({ url: '/v1/exports/exp_mock', name: `familiar-export-${day(0)}.zip` }))
  add('data.import', () => ok())
  add('data.reset', () => ok())
  add('data.reset_info', () => ({ name: identity.name }))
  add('modules.reset', () => ({ changed: [], tools_reset: false, ...(methods['modules.list']?.() ?? { modules: {} }), tools: [] }))
}
