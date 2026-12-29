// 干什么：验证记忆页「关于你」空态文案和 query 事件重取接线。
// 怎么跑：web/node_modules/.bin/rolldown web/test/memory.test.ts --file /tmp/pam-memory.test.cjs --platform node --format cjs && node --test /tmp/pam-memory.test.cjs
// 需要：web/node_modules；用 TypeScript AST 提取纯函数并检查 useQuery 的 refetch 订阅，不连接 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { runInThisContext } from 'node:vm'
import ts from 'typescript'

const pagePath = resolve('web/src/pages/Memory.tsx')
const sourceText = readFileSync(pagePath, 'utf8')
const source = ts.createSourceFile('Memory.tsx', sourceText, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
const names = new Set(['profileEmpty', 'isTemplateNote', 'splitEditor', 'editorContent'])
const nodes = source.statements.filter((n) =>
  ts.isFunctionDeclaration(n) ? !!n.name && names.has(n.name.text) :
  ts.isVariableStatement(n) && n.declarationList.declarations.some((d) => ts.isIdentifier(d.name) && names.has(d.name.text)))
assert.equal(nodes.length, names.size)
const code = nodes.map((n) => ts.createPrinter().printNode(ts.EmitHint.Unspecified, n, source)).join('\n')
const compiled = ts.transpileModule(code, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText
const api: any = {}
runInThisContext(`(function(exports) { ${compiled}\n })`)(api)
const { profileEmpty, splitEditor, editorContent } = api

test('关于你只改姓名时，标题、标签、注释、空行、行末空格和换行符全部原样保留', () => {
  const head = '# USER\n<!-- 原始说明 -->\n\n\n'
  const raw = '名字：小明\n\n## 他在意的事\n他在意的事：最近的项目\n- 你在意的事: 音乐\n1. 他在意的事：旅行\n朋友说他在意的事：休息\n## 其他\n他在意的事：原文  '
  for (const file of [raw, head + raw, head + raw + '\n\n', head + raw.replace('\n', '\r\n'), (head + raw + '\n').replaceAll('\n', '\r\n')]) {
    const parts = splitEditor('user', file)
    assert.equal(parts.head + parts.body, file)
    assert.ok(parts.body.startsWith('名字：小明'))
    const draft = parts.body.replaceAll('\r\n', '\n').replace('小明', '小林')
    assert.equal(editorContent('user', parts, draft), file.replace('小明', '小林'))
  }
  assert.equal(editorContent('user', splitEditor('user', '# USER'), '名字：小林'), '# USER\n名字：小林')
  assert.match(sourceText, /setDraftRaw\(saved\.text\)/, '恢复草稿也不改写')
  assert.match(sourceText, /const initial = parts\.body/)
  assert.match(sourceText, /const content = editorContent\(file, parts, value\)/)
  assert.match(sourceText, /const body = q\.data\?\.profile\.text/, '阅读卡使用服务端已整理的人称')
})

// bugs-0.3.9.1 M24：下面已有长期记忆时，「关于你」不能还说「我还不太了解你」
test('「关于你」空着时的说法和实际条目数一致', () => {
  const tt = (k: string, ...a: (string | number)[]) => a.reduce<string>((x, v, i) => x.replace(`{${i}}`, String(v)), k)
  assert.match(profileEmpty(0, tt), /还不太了解你/)
  const some = profileEmpty(12, tt)
  assert.ok(!some.includes('还不太了解你') && some.includes('12 条'))
})

function findNode<T extends ts.Node>(root: ts.Node, predicate: (node: ts.Node) => node is T): T | undefined {
  let found: T | undefined
  const visit = (node: ts.Node) => {
    if (!found && predicate(node)) found = node
    if (!found) ts.forEachChild(node, visit)
  }
  visit(root)
  return found
}

test('关于你折叠时隐藏 AI 标记和清除按钮，短摘要和展开后的摘要都能清除', () => {
  const gate = findNode(source, (n): n is ts.VariableDeclaration =>
    ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && n.name.text === 'showAiActions')
  assert.ok(gate?.initializer)
  const visible = runInThisContext(`(ai, long, open) => (${gate.initializer.getText(source)})`)
  assert.equal(visible('摘要', true, false), false)
  assert.equal(visible('摘要', true, true), true)
  assert.equal(visible('摘要', false, false), true)
  assert.equal(visible('', true, true), false)
  for (const label of ['AI 生成', '清除 AI 摘要']) {
    assert.ok(findNode(source, (n): n is ts.BinaryExpression => ts.isBinaryExpression(n)
      && n.left.getText(source) === 'showAiActions' && n.operatorToken.kind === ts.SyntaxKind.AmpersandAmpersandToken
      && n.right.getText(source).includes(`t('${label}')`)), label)
  }
})

test('memory.list query 将 memory.updated 交给 useQuery 的 refetchOn', () => {
  const updated = findNode(source, (n): n is ts.VariableDeclaration => ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && n.name.text === 'UPDATED')
  assert.ok(updated?.initializer && ts.isArrayLiteralExpression(updated.initializer))
  assert.deepEqual(updated.initializer.elements.map((e) => (e as ts.StringLiteral).text), ['memory.files.updated', 'memory.updated'])

  const home = source.statements.find((n): n is ts.FunctionDeclaration => ts.isFunctionDeclaration(n) && n.name?.text === 'Home')
  const memoryQuery = home && findNode(home, (n): n is ts.CallExpression => ts.isCallExpression(n) && ts.isIdentifier(n.expression) && n.expression.text === 'useQuery' && ts.isStringLiteral(n.arguments[0]) && n.arguments[0].text === 'memory.list')
  assert.ok(memoryQuery)
  assert.equal(ts.isIdentifier(memoryQuery.arguments[2]) && memoryQuery.arguments[2].text, 'UPDATED')

  // 用 AST 找 useQuery 里订阅事件的那一行：`useEvents(<refetchOn 非空 [&& ...] ? refetchOn : ['_none']>, ...)`。
  // 不用整份源码做 assert.match：失败时会把整个文件当 actual 生成 diff，源码一大就卡死一个核（11-18 联调事故）；这里失败信息只有一句话。
  const coreSource = ts.createSourceFile('core.tsx', readFileSync(resolve('web/src/lib/core.tsx'), 'utf8'), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  const useQueryFn = coreSource.statements.find((n): n is ts.FunctionDeclaration => ts.isFunctionDeclaration(n) && n.name?.text === 'useQuery')
  const sub = useQueryFn && findNode(useQueryFn, (n): n is ts.CallExpression => ts.isCallExpression(n) && ts.isIdentifier(n.expression) && n.expression.text === 'useEvents')
  const arg = sub?.arguments[0]
  const ok = !!arg && ts.isConditionalExpression(arg) && ts.isIdentifier(arg.whenTrue) && arg.whenTrue.text === 'refetchOn' &&
    ts.isArrayLiteralExpression(arg.whenFalse) && arg.whenFalse.elements.length === 1 && (arg.whenFalse.elements[0] as ts.StringLiteral).text === '_none' &&
    arg.condition.getText(coreSource).startsWith('refetchOn.length')
  assert.ok(ok, 'core.tsx useQuery 必须 useEvents(refetchOn.length[ && …] ? refetchOn : [\'_none\'], …)')
})
