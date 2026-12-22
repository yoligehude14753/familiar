// 干什么：网页这份口令归一化逐条比对向量表（proto/codes_vectors.json，Core / 中继 / 网页读同一份），并验「前缀长度只从契约来」。
// 怎么跑：cd web && ./node_modules/.bin/rolldown src/lib/codes.test.ts --file /tmp/codes-web.test.mjs --platform node --format esm && node /tmp/codes-web.test.mjs
// 为什么不是 web/test/*.test.ts：那条流水线只跑 web/test 下的文件（node --test），本包不动那边目录；这里用同一个打包器把这份自检跑起来。
import table from '../../../proto/codes_vectors.json'
import { ALPHABET, BODY_LEN, GROUP, GROUP_COUNT, PREFIX, findCode, formatCode, normalizeCode } from './codes.generated'

const vectors: { input: string | null; expected: string | null }[] = table.vectors

let fails = 0
const check = (ok: boolean, what: string, detail = '') => {
  if (ok) return
  fails += 1
  console.error(`✗ ${what}${detail ? '：' + detail : ''}`)
}

// 常量自洽：本体按 GROUP 分组正好 GROUP_COUNT 组，字母表 32 位（5 bit）
check(GROUP * GROUP_COUNT === BODY_LEN, '分组 × 组数应等于本体长度', `${GROUP} × ${GROUP_COUNT} ≠ ${BODY_LEN}`)
check(ALPHABET.length === 32, '字母表应是 32 位 Crockford', String(ALPHABET.length))

// 向量逐条：网页的归一化必须与向量表的期望值一致（含「前缀判断 8 个字符、只剥 4 个」这类写死位数的反例）
for (const v of vectors) {
  const got = normalizeCode(v.input)
  check(got === v.expected, `向量 ${JSON.stringify(v.input)}`, `得到 ${JSON.stringify(got)}，期望 ${JSON.stringify(v.expected)}`)
  if (v.expected) check(got?.length === BODY_LEN, `向量 ${JSON.stringify(v.input)} 的长度`, `${got?.length} ≠ ${BODY_LEN}`)
}

// 网页自己的那两个出口：在文字里找口令返回展示形，展示形能还原成本体
const body = 'E8NVPH5GR4XP2HH6'
const grouped = body.match(new RegExp('.{1,' + GROUP + '}', 'g'))!.join('-')
check(findCode('用 Familiar 打开 ' + PREFIX.toLowerCase() + ' ' + grouped.toLowerCase()) === `${PREFIX}-${grouped}`, 'findCode 应认全小写、带空格的口令', String(findCode(grouped)))
check(findCode(grouped) === null, 'findCode 只认带前缀的口令（同 Android ShareCode.find）：光有本体不算')
check(findCode(PREFIX + grouped) === `${PREFIX}-${grouped}`, 'findCode 应认前缀与本体之间没分隔符的写法')
check(findCode(PREFIX + '-1234') === null, '不足本体长度的应判非法')
check(findCode('随便写点') === null, '没有口令的文字应返回 null')
check(formatCode(body) === `${PREFIX}-${grouped}`, 'formatCode 应与向量口径一致', formatCode(body))
check(normalizeCode(formatCode(body)) === body, 'formatCode → normalizeCode 应回到本体')
check(normalizeCode(null) === null && normalizeCode(undefined) === null, 'null / undefined 应判非法')

if (fails) throw new Error(`口令向量：${fails} 项不通过（共 ${vectors.length} 条向量）`)
console.log(`口令向量 OK：${vectors.length} 条（合法 ${vectors.filter((v) => v.expected).length} 条 / 非法 ${vectors.filter((v) => !v.expected).length} 条），网页实现与 proto/codes_vectors.json 一致`)
