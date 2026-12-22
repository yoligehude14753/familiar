// 干什么：口令向量表（proto/codes_vectors.json）逐条比对中继用的归一化 —— Core / 中继 / 网页读同一份向量，谁跟契约不一致这里就红。
//         顺带验长度不变量：合法向量归一化出来必须正好 BODY_LEN 位（「前缀判断 8 个字符、只剥 4 个」这类写死位数在第一条向量就红）。
// 跑：node relay/share/codes.test.mjs（node ≥ 22）
// 为什么先拷成 .mjs 再 import：relay/share 没有 package.json，.js 在旧一点的 node 上按 CJS 解释；拷成 .mjs 与 node 版本无关
// （relay/share/cors.test.mjs、ratelimit.test.mjs 用同一个办法）。
import { readFileSync, writeFileSync, mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const root = join(here, '..', '..')
const tmp = mkdtempSync(join(tmpdir(), 'share-codes-'))
writeFileSync(join(tmp, 'codes.generated.mjs'), readFileSync(join(here, 'codes.generated.js')))
const gen = await import(pathToFileURL(join(tmp, 'codes.generated.mjs')).href)

const contract = JSON.parse(readFileSync(join(root, 'proto', 'codes.json'), 'utf8'))
const vectors = JSON.parse(readFileSync(join(root, 'proto', 'codes_vectors.json'), 'utf8')).vectors

let fails = 0
const check = (ok, what, detail = '') => {
  if (ok) return
  fails += 1
  console.error(`✗ ${what}${detail ? '：' + detail : ''}`)
}

// ---- 1. 生成物里的常量就是契约（改契约没重新生成 → 这里红） ----
check(gen.PREFIX === contract.prefix, 'PREFIX 与契约不一致', `${gen.PREFIX} ≠ ${contract.prefix}`)
check(gen.BODY_LEN === contract.body_len, 'BODY_LEN 与契约不一致', `${gen.BODY_LEN} ≠ ${contract.body_len}`)
check(gen.GROUP === contract.group, 'GROUP 与契约不一致', `${gen.GROUP} ≠ ${contract.group}`)
check(gen.GROUP_COUNT === contract.body_len / contract.group, 'GROUP_COUNT 与契约不一致', `${gen.GROUP_COUNT}`)
check(gen.ALPHABET === contract.alphabet, 'ALPHABET 与契约不一致', `${gen.ALPHABET} ≠ ${contract.alphabet}`)

// ---- 2. 向量逐条 ----
for (const v of vectors) {
  const got = gen.normalizeCode(v.input)
  check(got === v.expected, `向量 ${JSON.stringify(v.input)}`, `得到 ${JSON.stringify(got)}，期望 ${JSON.stringify(v.expected)}`)
  if (v.expected) check(got.length === gen.BODY_LEN, `向量 ${JSON.stringify(v.input)} 的长度`, `${got.length} ≠ ${gen.BODY_LEN}`)
}

// ---- 3. 长度不变量：前缀长度只从契约来，写死位数（例如 slice(4)）在这里红 ----
const body = 'E8NVPH5GR4XP2HH6'
const grouped = body.match(new RegExp('.{1,' + gen.GROUP + '}', 'g')).join('-')
check(gen.normalizeCode(`${gen.PREFIX}-${grouped}`) === body, '带前缀的口令归一化后应正好是本体', `${gen.PREFIX}-${grouped}`)
check(gen.normalizeCode(grouped) === body, '不带前缀的口令归一化后应正好是本体', grouped)
check(gen.normalizeCode(gen.PREFIX + grouped) === body, '前缀与本体之间没分隔符也要认', gen.PREFIX + grouped)
check(gen.normalizeCode('fAmIlIaR-' + grouped.toLowerCase()) === body, '前缀大小写混杂也要认', 'fAmIlIaR-' + grouped)
check(gen.normalizeCode('FAMILIAR-') === null, '只有前缀应判非法')
check(gen.normalizeCode('') === null, '空串应判非法')
check(gen.normalizeCode(null) === null && gen.normalizeCode(undefined) === null, 'null / undefined 应判非法')

// ---- 4. 展示形可逆 ----
check(gen.formatCode(body) === `${gen.PREFIX}-${grouped}`, 'formatCode 与向量口径不一致', gen.formatCode(body))
check(gen.normalizeCode(gen.formatCode(body)) === body, 'formatCode → normalizeCode 应回到本体')

if (fails) {
  console.error(`口令向量：${fails} 项不通过（共 ${vectors.length} 条向量）`)
  process.exit(1)
}
console.log(`口令向量 OK：${vectors.length} 条（合法 ${vectors.filter((v) => v.expected).length} 条 / 非法 ${vectors.filter((v) => !v.expected).length} 条），常量与 proto/codes.json 一致`)
