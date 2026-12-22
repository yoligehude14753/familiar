// mock Core 英文种子：MOCK_LANG=en 时由 server.mjs 调用，按 id 覆盖中文假数据的文本字段（截英文图用）
// 用法：MOCK_LANG=en node mock/server.mjs
// 只改文本，不改 id / 时间 / 状态
const by = (list, key, id) => list.find((x) => x[key] === id)
const patch = (list, key, map) => { for (const [id, v] of Object.entries(map)) { const x = by(list, key, id); if (x) Object.assign(x, v) } }

export function applyEnglish({ sessions, history, feed, feedPrompts, ideas, goals, tasks, runs, artifacts, memory, browserSessions, MAIN }) {
  patch(sessions, 'session_id', {
    [MAIN]: { title: 'Main chat' },
    ses_side1: { title: 'Compare two noise-cancelling headphones' },
    ses_disc1: { title: 'OpenAI ships a new agent SDK' },
    ses_long: { title: 'Long chat: 160 reading notes' },
  })
  patch(history[MAIN], 'message_id', {
    m1: { text: 'Set up a scheduled AI agent brief for 9 every morning' },
    m2: { text: 'Done. **Daily at 09:00** you\'ll get the "AI agent morning brief": I\'ll collect the previous day\'s news, papers and launches and send you the 5 most worth reading.', presentations: [
      { presentation_id: 'p_opt0', kind: 'option', data: { prompt: 'Link it to a goal?', options: [{ text: 'Link to "Build a personal AI assistant"' }, { text: 'Not now' }] }, state: { selectedText: 'Link to "Build a personal AI assistant"' } },
    ] },
    m3: { text: '**AI agent brief · 5 for today**\n\n1. **OpenAI ships Agents SDK 2.0**: built-in multi-agent handoff and tracing.\n2. **Anthropic publishes a new computer-use benchmark**, with clear gains on OSWorld.\n3. Meta Muse adds scheduled tasks and approval cards.\n4. A paper on agent memory compaction is worth a read.\n5. The open-source browser-use project hits 1.0.\n\n> These are summaries collected this morning. I couldn\'t verify each one independently, so check the originals before quoting.', presentations: [
      { presentation_id: 'p_letter0', kind: 'letter', data: { artifact_id: 'art_brief', title: 'AI agent morning brief', emoji: '📰', byline: 'Today 09:00 · Scheduled task', body_preview: '5 for today: Agents SDK 2.0, a new computer-use benchmark…' } },
    ] },
    m4: { text: 'Tell me more about the first one', reply_to: { message_id: 'm3', role: 'assistant', excerpt: 'AI agent brief · 5 for today' } },
    m5: { text: 'Agents SDK 2.0 focuses on three things:\n\n- **handoff**: one agent can pass the conversation to a specialist agent\n- **guardrails**: input and output checks can run in parallel\n- **tracing**: every tool call gets a visual trace', presentations: [
      { presentation_id: 'p_link0', kind: 'external_link', data: { url: 'https://example.com/agents-sdk', title: 'Agents SDK 2.0 release notes', description: 'Official blog' } },
    ] },
  })
  patch(history.ses_side1, 'message_id', {
    s1: { text: 'Sony XM6 or Bose QC Ultra: which has better noise cancelling?' },
    s2: { text: 'On noise cancelling alone, **Bose QC Ultra is slightly better**, especially on low frequencies. The XM6 wins on transparency mode and battery life.' },
  })
  history.ses_long.forEach((m, i) => { m.text = i % 2 ? `Reply ${i}: notes on chapter ${1 + (i >> 4)} of Deep Work.` : `Message ${i}: keep going with chapter ${1 + (i >> 4)}` })

  const units = Object.fromEntries(feed.flatMap((e) => e.units).map((u) => [u.unit_id, u]))
  Object.assign(units.u1 ?? {}, { title: 'OpenAI ships Agents SDK 2.0', body: 'Adds **handoff**, parallel guardrails and built-in tracing, released for Python and TypeScript at the same time.\n\n- **handoff**: an agent can hand the whole conversation to a specialist agent, context included.\n- **guardrails**: input and output checks run alongside the main flow and stop the turn on failure.\n- **tracing**: every model call, tool call and handoff is recorded as a span you can replay in the console.\n\nFor a personal assistant this cuts a lot of glue code for subagent orchestration, but tracing uploads to OpenAI by default, so turn it off if you self-host.', stake_type: 'Tool update', sources: [{ title: 'OpenAI Blog', url: 'https://example.com/a' }, { title: 'Hacker News thread', url: 'https://example.com/b' }], why_did_i_see_this: 'You\'re building a personal AI assistant, and your last three chats mentioned choosing an agent framework.' })
  Object.assign(units.u2 ?? {}, { title: 'Beijing tax deduction confirmation due Dec 31', body: 'Special additional deductions for 2027 must be confirmed in the tax app; unconfirmed deductions will be paused.', beat: 'Life admin', stake_type: 'Deadline', act_by: 'Dec 31', sources: [{ title: 'State Taxation Administration', url: 'https://example.com/c' }], why_did_i_see_this: 'Your USER.md says you work in Beijing.', verify_hint: 'The date comes from a news summary and I couldn\'t confirm it on the official site. Check the official notice before acting.' })
  Object.assign(units.u3 ?? {}, { title: 'Tailscale Funnel adds custom domains', body: 'You can expose services inside your tailnet to the internet under your own domain, with automatic certificates.', beat: 'Infrastructure', stake_type: 'Tool update', why_did_i_see_this: 'Your Core runs inside a tailnet.' })
  Object.assign(units.u4 ?? {}, { title: 'Anthropic publishes a new computer-use benchmark', body: 'OSWorld scores are up and long-task success rates improved noticeably.', stake_type: 'Research', why_did_i_see_this: 'You follow agent execution reliability.' })
  Object.assign(units.u1 ?? {}, { summary: 'Less glue code for subagents, but tracing uploads to OpenAI by default.', points: ['handoff passes the whole conversation, context included', 'guardrails run alongside the main flow', 'Turn tracing off if you self-host'], tags: ['AI tools'] })
  Object.assign(units.u5 ?? {}, { title: 'AI coding agents quietly shrink test suites as CI hits capacity', body: 'AI coding agents can quietly shrink test suites during long-term maintenance without failing CI, and main-branch success rates have dropped to a five-year low.', beat: 'AI coding agents quietly shrinking test suites during long-term maintenance', why_did_i_see_this: 'Your project runs CI on your own machines.', summary: 'Agents write code faster than CI can check it; main-branch success is at a five-year low.', points: ['GitHub Actions minutes are up 4x since 2023', 'Coverage can look fine while tests get deleted'], tags: ['AI coding', 'Engineering'] })
  Object.assign(units.u6 ?? {}, { title: 'ZeroClaw: a lightweight personal AI agent', body: 'ZeroClaw is a minimal Rust AI agent using 3.4MB of memory, shipped as a single binary that runs on your own machine.', beat: 'Lightweight local agent harness benchmarks and skill selection architecture', why_did_i_see_this: 'You are choosing a local agent framework.', verify_hint: '', summary: 'A 3.4MB single-binary Rust agent that runs on your own machine.', points: ['Official skill registry with community tools', 'Much lower memory use than similar frameworks', 'No long-task reliability data yet'], tags: ['AI tools'] })
  Object.assign(units.u8 ?? {}, { title: 'Noise-cancelling headphones: Sony XM6 vs Bose QC Ultra', body: 'Bose cancels slightly more noise; XM6 has better transparency mode and battery.', beat: 'Shopping', why_did_i_see_this: 'You asked Familiar for this comparison in a side chat.', summary: 'Noise cancelling is close: Bose for commuting, XM6 for long trips.', points: ['Bose cuts low rumble harder', 'XM6 lasts longer and sounds more natural in transparency mode'], tags: ['Shopping'] })
  Object.assign(units.u7 ?? {}, { title: 'Hangzhou Nov 13–15: light rain, tickets not booked yet', body: 'You leave for Hangzhou on the evening of Nov 13 and return at noon on Nov 15, but neither train ticket nor the hotel is booked.', beat: 'Hangzhou trip weather and travel', why_did_i_see_this: 'Your goals include this Hangzhou trip.', verify_hint: 'The two forecasts disagree on rain for Nov 13.', summary: 'Tickets and hotel are not booked yet, and it may rain the day you leave.', points: ['Leave Nov 13 evening, back Nov 15 noon', 'Forecasts disagree on rain, bring an umbrella', 'Book D17 and G886 first'], tags: ['Travel'] })
  Object.assign(units.u2 ?? {}, { tags: ['Life admin'] })
  Object.assign(units.u4 ?? {}, { tags: ['AI agents'] })
  feedPrompts[0].prompt = 'New developments in AI agents and personal assistants; local deadlines in Beijing; no funding news'

  patch(ideas, 'idea_id', {
    i1: { title: 'Add a "week in review" to the morning brief', rationale: 'You open the brief every day but rarely on weekends. A Sunday-evening roundup of the 3 things most worth remembering might be more useful.', action: 'Create a weekly@sun-20:00 scheduled task', lane: 'Scheduled task' },
    i2: { title: 'Turn your common tailnet commands into a cheat sheet', rationale: 'You asked about tailscale commands 6 times in chat over the last two weeks.', action: 'Generate a markdown artifact', lane: 'Organize' },
    i3: { title: 'Remind me to confirm the tax deductions', rationale: 'The feed mentioned a Dec 31 deadline and you have no reminder for it.', action: 'Create a runonce reminder', lane: 'Reminder' },
    i4: { title: 'Compare memory implementations in three agent frameworks', rationale: 'You\'re working on memory compaction, and these three take different approaches.', lane: 'Research' },
  })
  patch(goals, 'goal_id', {
    g1: { title: 'Build a personal AI assistant', summary: 'Clone Muse: Core + macOS + Android + web', momentum: 'Core and the web client work together; Android hasn\'t started', updates: [
      { at: goals[0].updates[0]?.at, title: 'Settled the four-client architecture', summary: 'Interface contract v0 finalized' },
      { at: goals[0].updates[1]?.at, title: 'Core is running', summary: 'Scheduled tasks, feed and ideas all work' },
      { at: goals[0].updates[2]?.at, title: 'Web client connected to the mock Core', summary: '' },
    ], suggestions: [{ suggestion_id: 'sg1', idea_id: 'i1', title: 'Add a "week in review" to the morning brief', state: 'open' }, { suggestion_id: 'sg2', idea_id: null, title: 'Add health checks to the roster for faster failover', state: 'open' }] },
    g2: { title: 'Run 300 km by the end of the year', summary: '3 times a week', momentum: 'Only 42 km this month, 30 km behind plan', updates: [{ at: goals[1].updates[0]?.at, title: 'Ran only once last week', summary: '' }], suggestions: [{ suggestion_id: 'sg3', idea_id: null, title: 'Switch Saturday mornings to a long slow run', state: 'open' }] },
    g3: { title: 'Finish Deep Work', momentum: 'On chapter 5' },
    g4: { title: 'Write a book note every week', momentum: 'Not written yet this week' },
  })
  patch(tasks, 'job_id', { job_brief: { name: 'AI agent morning brief' }, job_run: { name: 'Running reminder' }, job_bills: { name: 'Start-of-month bill check' } })
  for (const r of runs.job_brief ?? []) { if (r.result) r.result = '5 items, delivered'; if (r.error) r.error = 'relay timeout' }
  for (const r of runs.job_run ?? []) r.result = 'Already ran today'
  for (const r of runs.job_bills ?? []) r.result = 'Bills checked; results are in the long chat'
  patch(artifacts, 'artifact_id', {
    art_img: { title: 'Running pace chart', preview: 'Pace over the last 4 weeks', content: 'data:image/svg+xml;utf8,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="640" height="320"><rect width="640" height="320" fill="#f3f4f5"/><polyline fill="none" stroke="#0064d4" stroke-width="4" points="20,260 120,220 220,240 320,170 420,150 520,110 620,90"/><text x="20" y="40" font-family="system-ui" font-size="22">Pace min/km (lower is better)</text></svg>') },
    art_brief: { title: 'AI agent morning brief · Today', preview: '5 for today: Agents SDK 2.0, a new computer-use benchmark, Muse scheduled tasks…', content: '# AI agent morning brief\n\n## 1. OpenAI ships Agents SDK 2.0\nBuilt-in **handoff** and tracing.\n\n## 2. New computer-use benchmark\nOSWorld scores are up.\n\n| Metric | Change |\n|---|---|\n| Success rate | +12% |\n| Avg. steps | -18% |\n\n> Check the originals before quoting.' },
    art_ts: { title: 'tailscale cheat sheet', preview: 'Common tailscale status / ip / serve / funnel commands', content: '# tailscale cheat sheet\n\n```bash\ntailscale status\ntailscale ip -4\ntailscale serve 18810\n```\n\n- `funnel` exposes services to the internet; use with care' },
    art_html: { title: 'Running plan page', preview: '12-week, 300 km plan (web page)', content: '<!doctype html><html><body style="font-family:system-ui;padding:24px"><h1>12-week running plan</h1><p>3 runs a week, long run on Saturday.</p><ol><li>Weeks 1–4: 5 km each</li><li>Weeks 5–8: 7 km each</li><li>Weeks 9–12: 9 km each</li></ol></body></html>' },
  })
  Object.assign(memory, {
    SOUL: '# SOUL\n\nSpeak plainly and briefly, no pleasantries. Say so when you\'re not sure.\n',
    MEMORY: '# MEMORY\n\n- Working on personal-ai-muse, a clone of Meta Muse\n- Prefers English replies\n- Core runs on heyi, inside the tailnet\n',
    IDENTITY: '# IDENTITY\n\nI\'m mili, your personal AI.\n',
    USER: '# USER\n\n- Works in Beijing\n- Uses an Android phone\n',
  })
  for (const b of browserSessions) b.title = 'Search the State Grid portal for "public notices"'
}
