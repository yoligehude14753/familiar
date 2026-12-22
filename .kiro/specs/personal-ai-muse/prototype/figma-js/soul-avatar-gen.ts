// 干什么：按产品同一套几何（web/src/components/soul/geometry.ts）和打包参数（defaults.json）出 soul 形象各 mood / action / 点击 / 降级档的静态关键帧 SVG，按 Figma 分批写成 out/soul-avatar-geom-<批>.js（const SOUL = {...}），soul-avatar-run.sh 拼到对应脚本前面
// 怎么跑（仓库根）：web/node_modules/.bin/rolldown .kiro/specs/personal-ai-muse/prototype/figma-js/soul-avatar-gen.ts --file /tmp/soul-gen.mjs --platform node && node /tmp/soul-gen.mjs
// 需要：web/node_modules；改了 policies/avatar.toml 并重新生成 defaults.json 后重跑，再跑 sh soul-avatar-run.sh soul-avatar-pages
import fs from 'node:fs'
import path from 'node:path'
import pol from '../../../../../web/src/components/soul/defaults.json'
import { bodyPath, curlPath, desat, faceOf, lerp, mouthPath } from '../../../../../web/src/components/soul/geometry'
import { pv } from '../../../../../web/src/components/soul/pv'
import type { Act } from '../../../../../web/src/components/soul/motion'

const DIR = path.resolve('.kiro/specs/personal-ai-muse/prototype/figma-js/out')

type Tier = 'full' | 'lite' | 'static'
interface Opt {
  mood: string; intensity?: number; phase?: 0 | 0.5; tier?: Tier; dark?: boolean; compact?: boolean
  act?: string; actT?: 0 | 1 | 2; dir?: 1 | -1; loop?: string | null; blink?: boolean; fxPeak?: boolean
}
const s = (k: string, d: number) => pv(pol, `shape.${k}`, d)
const q = (n: number) => +n.toFixed(2)
const star = (x: number, y: number, r: number) => {
  const p: string[] = []
  for (let i = 0; i < 10; i++) { const a = -Math.PI / 2 + (i * Math.PI) / 5, rr = i % 2 ? r * 0.45 : r; p.push(`${q(x + Math.cos(a) * rr)},${q(y + Math.sin(a) * rr)}`) }
  return `<polygon points="${p.join(' ')}"/>`
}
const zee = (x: number, y: number, w: number, sw: number) => `<path d="M${x} ${y}h${w}l${-w} ${w}h${w}" fill="none" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"/>`
const heart = (dx: number, dy: number, sc: number) => `<path transform="translate(${q(dx)} ${q(dy)}) translate(50 33) scale(${sc}) translate(-50 -33)" d="M50 30c-2-3-6-3-6 0.5c0 2.5 3 4.5 6 6.5c3-2 6-4 6-6.5c0-3.5-4-3.5-6-0.5z"/>`

// 一次性动作的起 / 峰 / 收三帧（取自 soul.css 的 keyframes；作用在身体，绕底边中点）
const ACT_T: Record<string, [string, string, string]> = {
  nod: ['', 'translate(0 1.5) scale(1 .96)', ''],
  wave: ['rotate(6)', 'rotate(-6)', ''],
  bounce: ['scale(1.06 .92)', 'translate(0 -8) scale(.95 1.07)', 'scale(1.05 .94)'],
  hop: ['scale(1.04 .95)', 'translate(0 -6) scale(.97 1.04)', 'scale(1.03 .97)'],
  tilt: ['rotate(5)', 'rotate(10)', ''],
  look_away: ['', 'translate(2 0)', 'translate(1 0)'],
  startle: ['scale(1 .94)', 'translate(0 -2) scale(1 1.05)', ''],
  shake: ['rotate(-6)', 'rotate(6)', ''],
  sigh: ['translate(0 -1) scale(1 1.03)', 'translate(0 1.5) scale(1 .95)', ''],
  yawn: ['', 'scale(1 1.05)', ''],
  puff: ['', 'scale(1.03 1.05)', ''],
  glance: ['', 'scale(1.02 .97)', ''], tap: ['', 'scale(1.02 .97)', ''],
  dizzy: ['rotate(-3)', 'rotate(3)', 'rotate(-3)'],
  wink: ['', '', ''], sparkle: ['', '', ''], hearts: ['', '', ''], glint: ['', '', ''],
}
const WAVE_CURL = [18, -18, 0]

function render(o: Opt): string {
  const mood = o.mood, inten = o.intensity ?? 0.7, tier = o.tier ?? 'full', ph = o.phase ?? 0.5, dark = !!o.dark
  const pal = (k: string, d: string) => pv(pol, `palette.${dark ? 'dark' : 'light'}.${k}`, d)
  const act: Act | null = o.act ? { name: o.act, until: 1, ms: pv(pol, `action.ms.${o.act}`, 800), dir: o.dir ?? 1, key: 1, prio: 2, scale: 1 } : null
  const actFace = act && (o.actT ?? 1) !== 2 ? act : null
  const f = faceOf(pol, mood, inten, actFace, o.loop ?? null, false)
  const m = (k: string) => pv<number[]>(pol, `mood.${mood}.${k}`, [0, 1])
  const [aa, ab] = pv<number[]>(pol, 'pose.amp_by_intensity', [0.35, 1])
  const amp = lerp(aa, ab, inten) * pv(pol, `tier.${tier}.amp`, tier === 'static' ? 0 : 1)
  const sgn = ph === 0.5 ? 1 : -1
  const fl = m('float'), tl = m('tilt'), st = m('stretch'), cu = m('curl'), le = m('lean'), hp = m('hop'), tk = m('tick')
  const bump = o.loop === 'type' ? [pv(pol, 'action.amp.type_tick', 1)] : hp[0] ? hp : tk
  const tb = pv(pol, `mood.${mood}.tilt_bias`, 0) * (tier === 'static' ? 0.5 : 1)
  const sb = 1 + pv(pol, `mood.${mood}.stretch_bias`, 0)
  const cx = s('body_cx', 50), base = s('body_base_y', 84), bh = s('body_h', 52)
  const floatY = ph === 0.5 ? -fl[0] * amp : 0
  const bumpY = ph === 0.5 ? -bump[0] * amp : 0
  const leanX = le[0] * amp * sgn
  const tilt = tb + tl[0] * amp * sgn
  const sy = sb + (ph === 0.5 ? st[0] * amp : 0), sx = 2 - sb - (ph === 0.5 ? st[0] * amp * 0.5 : 0)
  const at = o.actT ?? 1
  const curlRot = f.droop * 55 + cu[0] * amp * sgn + (act?.name === 'wave' ? WAVE_CURL[at] : 0)
  const gx = pv<number[]>(pol, 'pose.gaze_px', [1.6, 1.2])
  const sw = m('gaze_sweep')
  const sweep = mood === 'thinking' && tier !== 'static' ? sw[0] * gx[0] * sgn : 0
  const gaze = [f.gaze[0] * gx[0] + sweep, f.gaze[1] * gx[1]]
  const ex = s('eye_dx', 11), ey = s('eye_y', 60), erx = s('eye_rx', 4.6) * f.eyeScale, ery = s('eye_ry', 6.2) * f.eyeScale
  const top = desat(pal('body_top', '#F4F7FF'), f.desat), bot = desat(pal('body_bottom', '#C9D6FF'), f.desat)
  const gid = `g${Math.random().toString(36).slice(2, 7)}`
  const sleepy = mood === 'sleepy' && tier !== 'static' ? (ph === 0.5 ? 0.3 : 0.18) : 1
  const actT = act ? ACT_T[act.name]?.[at] ?? '' : ''
  const tiltAct = act?.name === 'tilt' || act?.name === 'look_away' ? actT.replace(/[\d.]+/, (v) => String(+v * (act.dir ?? 1))) : actT
  const lid = (side: -1 | 1, k: number) => {
    if (k <= 0.005) return ''
    const x0 = cx + side * ex - erx - 1, x1 = cx + side * ex + erx + 1, yt = ey - ery - 1, h = (ery * 2 + 2) * k
    return `<rect x="${q(x0)}" y="${q(yt - 2)}" width="${q(x1 - x0)}" height="${q(h + 2)}" fill="url(#${gid})" transform="rotate(${q(f.lidTilt * -side)} ${q(cx + side * ex)} ${q(ey - ery)})"/>`
  }
  const eye = (side: -1 | 1, open0: number) => {
    const closed = o.blink || (act?.name === 'wink' && side < 0 && at === 1)
    const open = (closed ? 0.08 : 1) * open0 * sleepy
    const ecx = cx + side * ex
    return `<g transform="translate(${q(ecx)} ${ey}) scale(1 ${q(open)}) translate(${q(-ecx)} ${-ey})"><ellipse cx="${q(ecx)}" cy="${ey}" rx="${q(erx)}" ry="${q(ery)}" fill="${pal('eye', '#26306B')}"/>`
      + `<circle cx="${q(ecx + s('eye_hi_dx', -1.4))}" cy="${q(ey + s('eye_hi_dy', -2.2))}" r="${s('eye_hi_r', 1.5)}" fill="${pal('eye_hi', '#FFFFFF')}"/></g>`
      + (f.smile > 0.02 ? `<ellipse cx="${q(ecx)}" cy="${q(ey + ery * (2.1 - f.smile * 1.15))}" rx="${q(erx * 1.6)}" ry="${q(ery * 1.25)}" fill="url(#${gid})"/>` : '')
      + lid(side, side < 0 ? f.lidL : f.lidR)
  }
  const mouth = mouthPath(pol, f)
  const mouthSvg = f.mouthRound > 0.05
    ? `<ellipse cx="${cx}" cy="${s('mouth_y', 70) + 0.5}" rx="${q(1.6 + f.mouthRound * 2.2)}" ry="${q(1.8 + f.mouthRound * 2.8)}" fill="${pal('mouth', '#26306B')}"/>`
    : `<path d="${mouth.d}" fill="${mouth.fill ? pal('mouth', '#26306B') : 'none'}" stroke="${pal('mouth', '#26306B')}" stroke-width="${s('mouth_stroke', 2)}" stroke-linecap="round" stroke-linejoin="round"/>`
  const curl = curlPath(pol)
  const blushA = f.blush * s('blush_alpha', 0.55)
  const blush = blushA > 0.01 ? [-1, 1].map((d) => `<ellipse cx="${cx + d * s('blush_dx', 15)}" cy="${s('blush_y', 68)}" rx="${s('blush_rx', 5.5)}" ry="${s('blush_ry', 3.2)}" fill="${pal('blush', '#FF9FB6')}" opacity="${q(blushA)}"/>`).join('') : ''
  // 旁挂粒子
  const fx0 = pv<string>(pol, `mood.${mood}.fx`, 'none')
  const fx = tier === 'static' ? 'none' : o.compact ? (fx0 === 'dots' ? 'dot1' : fx0 === 'orbit' ? 'orbit' : 'none') : tier === 'lite' && fx0 === 'stars' ? 'glint' : fx0
  const sfx = tier === 'static' ? pv<string>(pol, `mood.${mood}.static_fx`, 'none') : 'none'
  const pk = o.fxPeak ? 1 : 0.55
  let parts = ''
  if (fx === 'dots') parts += [0, 1, 2].map((i) => `<circle cx="${24 + i * 6}" cy="22" r="2.2" opacity="${o.fxPeak ? (i === 2 ? 1 : 0.35) : ph === 0.5 ? (i === 1 ? 1 : 0.3) : (i === 0 ? 1 : 0.3)}"/>`).join('')
  if (fx === 'dot1') parts += `<circle cx="30" cy="22" r="2.4" opacity="${pk}"/>`
  if (fx === 'orbit') { const a = (o.fxPeak ? 0.75 : ph) * 2 * Math.PI; parts += `<circle cx="${q(50 + Math.sin(a) * 36)}" cy="${q(58 - Math.cos(a) * 36)}" r="2.2"/>` }
  if (fx === 'stars') parts += `<g opacity="${pk}">${star(20, 26, 4)}${star(80, 30, 3.2)}${star(30, 12, 2.6)}</g>`
  if (fx === 'glint' || (act?.name === 'glint')) parts += `<g opacity="${o.fxPeak || at === 1 ? 1 : 0.3}">${star(74, 30, 3.4 * (o.fxPeak || at === 1 ? 1.1 : 0.5))}</g>`
  if (fx === 'zzz' || o.loop === 'sleep') parts += `<g stroke="${pal('fx', '#4C6FFF')}" opacity="${pk}">${zee(68, 22, 6, 1.8)}${zee(77, 13, 4, 1.4)}</g>`
  if (sfx === 'dots') parts += [0, 1, 2].map((i) => `<circle cx="${24 + i * 6}" cy="22" r="2.2"/>`).join('')
  if (sfx === 'dot') parts += `<circle cx="76" cy="24" r="2.4"/>`
  if (sfx === 'z') parts += `<g stroke="${pal('fx', '#4C6FFF')}">${zee(68, 18, 6, 1.8)}</g>`
  if (sfx === 'stars') parts += star(22, 26, 3.6) + star(78, 26, 3)
  const k = [0.25, 0.6, 0.95][at]
  if (act?.name === 'sparkle') parts += [[-14, -6], [0, -12], [14, -6], [-8, -16], [8, -16]].map(([dx, dy]) => `<g transform="translate(${q(dx * k)} ${q(dy * k)})" opacity="${q(at === 2 ? 0.3 : 1)}">${star(50, 26, 2.6 * (0.4 + 0.6 * k))}</g>`).join('')
  if (act?.name === 'hearts') parts += `<g fill="#FF6F91" opacity="${at === 2 ? 0.35 : 1}">${[-10, 0, 10].map((dx) => heart(dx * k, 4 - 22 * k, 0.5 + 0.6 * k)).join('')}</g>`
  if (act?.name === 'dizzy') { const a = at * 60; parts += `<g transform="rotate(${a} 50 24)">${star(40, 24, 3)}${star(60, 24, 3)}</g>` }
  const body = `<g transform="translate(${q(leanX)} ${q(floatY + bumpY)})"><g transform="rotate(${q(tilt)} ${cx} ${base - bh / 2})"><g transform="translate(${cx} ${base}) scale(${q(sx)} ${q(sy)}) ${tiltAct} translate(${-cx} ${-base})">`
    + `<path d="${bodyPath(pol)}" fill="url(#${gid})"/>${blush}`
    + `<g transform="rotate(${q(curlRot)} ${curl.root[0]} ${curl.root[1]})"><path d="${curl.d}" fill="none" stroke="${pal('curl', '#4C6FFF')}" stroke-width="${s('curl_width', 4.2)}" stroke-linecap="round" stroke-linejoin="round"/></g>`
    + `<g transform="translate(${q(gaze[0])} ${q(gaze[1])})">${eye(-1, f.eyeOpenL)}${eye(1, f.eyeOpenR)}</g>${mouthSvg}</g></g></g>`
  const shadowSc = ph === 0.5 && fl[0] * amp > 0 ? 0.88 : 1
  return `<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100"><defs><linearGradient id="${gid}" gradientUnits="userSpaceOnUse" x1="0" y1="${base - bh}" x2="0" y2="${base}"><stop offset="0" stop-color="${top}"/><stop offset="1" stop-color="${bot}"/></linearGradient></defs>`
    + `<circle cx="50" cy="50" r="${s('disc_r', 48)}" fill="${pal('disc', '#EEF2FB')}"/>`
    + `<ellipse cx="${cx}" cy="${s('shadow_y', 88)}" rx="${q(s('shadow_rx', 22) * shadowSc)}" ry="${s('shadow_ry', 3)}" fill="${pal('shadow', '#0B1530')}" opacity="${q(lerp(s('shadow_alpha_min', 0.1), s('shadow_alpha_max', 0.18), 0.6))}"/>`
    + body + `<g fill="${pal('fx', '#4C6FFF')}">${parts}</g></svg>`
}

const MOODS = Object.keys(pol.mood)
const CONTRACT = ['nod', 'wave', 'bounce', 'tilt', 'look_away', 'sparkle', 'type', 'sleep']
const EXT = ['hop', 'wink', 'startle', 'shake', 'sigh', 'yawn', 'puff', 'glance', 'hearts', 'dizzy', 'glint']
const out: any = { moods: {}, actions: {}, model: {}, tap: {}, tiers: {}, mount: {}, ms: pol.action.ms, shape: pol.shape, palette: pol.palette, bubble: pol.bubble, offline_alpha: pol.events.offline_alpha }
for (const m of MOODS) out.moods[m] = {
  start: render({ mood: m, phase: 0 }), mid: render({ mood: m, phase: 0.5 }), peak: render({ mood: m, phase: 0.5, fxPeak: true }), static: render({ mood: m, tier: 'static' }),
}
for (const a of [...CONTRACT, ...EXT]) {
  out.actions[a] = a === 'type' || a === 'sleep'
    ? [render({ mood: a === 'type' ? 'working' : 'sleepy', loop: a, phase: 0 }), render({ mood: a === 'type' ? 'working' : 'sleepy', loop: a, phase: 0.5 }), render({ mood: a === 'type' ? 'working' : 'sleepy', loop: a, phase: 0.5, fxPeak: true })]
    : [0, 1, 2].map((t) => render({ mood: 'idle', act: a, actT: t as 0 | 1 | 2, phase: 0 }))
}
out.model.light = render({ mood: 'idle', phase: 0 })
out.model.dark = render({ mood: 'idle', phase: 0, dark: true })
out.model.blink = render({ mood: 'idle', phase: 0, blink: true })
out.tap = {
  hop: render({ mood: 'idle', act: 'hop', actT: 1 }), wink: render({ mood: 'idle', act: 'wink', actT: 1 }), wave: render({ mood: 'idle', act: 'wave', actT: 1 }),
  hearts: render({ mood: 'happy', act: 'hearts', actT: 1 }), dizzy: render({ mood: 'idle', act: 'dizzy', actT: 1 }),
  busy: render({ mood: 'working', act: 'glance', actT: 1 }), calm: render({ mood: 'concerned', act: 'nod', actT: 1 }), sleepy: render({ mood: 'sleepy', act: 'startle', actT: 1 }),
}
out.tiers = { full: render({ mood: 'excited', fxPeak: true }), lite: render({ mood: 'excited', tier: 'lite', fxPeak: true }), static: render({ mood: 'excited', tier: 'static' }), compact: render({ mood: 'thinking', compact: true, fxPeak: true }) }
out.mount = { idle: render({ mood: 'idle', phase: 0 }), idle_dark: render({ mood: 'idle', phase: 0, dark: true }), happy: render({ mood: 'happy' }), working: render({ mood: 'working' }), offline: render({ mood: 'idle', tier: 'static' }), offline_dark: render({ mood: 'idle', tier: 'static', dark: true }) }
out.moodNames = MOODS; out.contract = CONTRACT; out.ext = EXT
// 每批只带自己要画的 SVG，控制单次 use_figma 代码量
const half = (a: string[], i: number) => a.slice(i ? Math.ceil(a.length / 2) : 0, i ? a.length : Math.ceil(a.length / 2))
const ACTS = [...CONTRACT, ...EXT]
const meta = { ms: out.ms, shape: out.shape, palette: out.palette, bubble: out.bubble, offline_alpha: out.offline_alpha, moodNames: MOODS, contract: CONTRACT, ext: EXT }
const pick = (o: any, ks: string[]) => Object.fromEntries(ks.map((k) => [k, o[k]]))
const batches: Record<string, any> = {
  'pages-a': { ...meta, model: out.model, tap: out.tap, moods: pick(out.moods, ['idle', 'happy']) },
  'pages-b': { ...meta, model: out.model, tiers: out.tiers, mount: out.mount },
  'moods-a': { ...meta, moods: pick(out.moods, half(MOODS, 0)), part: half(MOODS, 0) },
  'moods-b': { ...meta, moods: pick(out.moods, half(MOODS, 1)), part: half(MOODS, 1) },
  'actions-a': { ...meta, actions: pick(out.actions, half(ACTS, 0)), part: half(ACTS, 0) },
  'actions-b': { ...meta, actions: pick(out.actions, half(ACTS, 1)), part: half(ACTS, 1) },
}
// use_figma 单次代码上限 50000 字符：各 SVG 里重复的片段换成 ¤<序号>¤，geom 文件开头带解码，运行时还原成原样 SVG
const DICT = [
  bodyPath(pol), curlPath(pol).d,
  '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100"><defs><linearGradient id="',
  '" gradientUnits="userSpaceOnUse" x1="0" y1="', '"/><stop offset="1" stop-color="', '<stop offset="0" stop-color="',
  '"/></linearGradient></defs><circle cx="50" cy="50" r="', ' stroke-linecap="round" stroke-linejoin="round"',
  ' fill="none" stroke="', ') translate(', '<g transform="translate(', '<g transform="rotate(', '<ellipse cx="', '<circle cx="',
  '" fill="url(#', '" stroke-width="', '"/><g transform="', '<polygon points="', ' scale(1 1', '" fill="', '" cy="', '" rx="', '" ry="',
]
const pack = (x: string) => DICT.reduce((a, d, i) => a.split(d).join(`¤${i}¤`), x)
const UNPACK = `const SOUL_DICT = ${JSON.stringify(DICT)};\nconst SOUL_UN = (v) => typeof v === "string" ? v.replace(/¤(\\d+)¤/g, (_, i) => SOUL_DICT[+i]) : Array.isArray(v) ? v.map(SOUL_UN) : v && typeof v === "object" ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, SOUL_UN(x)])) : v;\n`
fs.mkdirSync(DIR, { recursive: true })
for (const [k, v] of Object.entries(batches)) {
  const f = path.join(DIR, `soul-avatar-geom-${k}.js`)
  const packed = JSON.stringify(v, (_, x) => (typeof x === 'string' && x.startsWith('<svg') ? pack(x) : x))
  if (JSON.stringify(JSON.parse(packed, (_, x) => (typeof x === 'string' ? x.replace(/¤(\d+)¤/g, (_m, i) => DICT[+i]) : x))) !== JSON.stringify(v)) throw new Error(`pack 还原不一致：${k}`)
  fs.writeFileSync(f, `// 生成文件，勿手改：soul-avatar-gen.ts 按 web 几何 + defaults.json 出的静态关键帧 SVG（批 ${k}）\n${UNPACK}const SOUL = SOUL_UN(${packed});\n`)
  console.log(k, (fs.statSync(f).size / 1024).toFixed(1), 'KB')
}
