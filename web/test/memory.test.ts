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
const names = new Set(['profileEmpty'])
const nodes = source.statements.filter((n) =>
  ts.isFunctionDeclaration(n) ? !!n.name && names.has(n.name.text) :
  ts.isVariableStatement(n) && n.declarationList.declarations.some((d) => ts.isIdentifier(d.name) && names.has(d.name.text)))
assert.equal(nodes.length, names.size)
const code = nodes.map((n) => ts.createPrinter().printNode(ts.EmitHint.Unspecified, n, source)).join('\n')
const compiled = ts.transpileModule(code, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText
const api: any = {}
runInThisContext(`(function(exports) { ${compiled}\n })`)(api)
const { profileEmpty } = api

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
