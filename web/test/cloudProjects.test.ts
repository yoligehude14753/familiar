// 干什么：云电脑页「项目与网页」（lib/cloudProjects）：给出去的链接（open_url 优先，否则本端地址拼、去掉 access_token）、每行第二行、版本行的一句话；
//         en 资源里使用的文案键都有非空翻译。
// 怎么跑（web/ 下）：npx rolldown test/cloudProjects.test.ts --file /tmp/cloudProjects.test.mjs --platform node && node --test /tmp/cloudProjects.test.mjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { linkOf, projectCaption, projectVersionLine, type CloudProject } from '../src/lib/cloudProjects'
import { en } from '../src/i18n/en'

const http = (p: string) => 'http://192.168.1.2:8787' + p + '?access_token=secret'

test('链接：open_url 优先，否则用本端地址拼，不带令牌', () => {
  assert.equal(linkOf({ url: '/v1/sites/T/index.html', open_url: 'https://familiar.example.org/v1/sites/T/index.html' }, http), 'https://familiar.example.org/v1/sites/T/index.html')
  assert.equal(linkOf({ url: '/v1/sites/T/@2/index.html' }, http), 'http://192.168.1.2:8787/v1/sites/T/@2/index.html')
  assert.equal(linkOf({}, http), '')
})

test('第二行：类型 · 版本数 · 修改时间；项目带目录', () => {
  const now = new Date(2026, 10, 11, 15, 0)
  const at = new Date(2026, 10, 11, 14, 20).getTime()
  const site: CloudProject = { id: 'site:a', type: 'site', kind: 'web_app', name: '打地鼠', project_dir: 'sites/T/', updated_at: at, versions_total: 3 }
  assert.equal(projectCaption(site, now), '网页应用 · 3 个版本 · 14:20 修改')
  assert.equal(projectCaption({ ...site, kind: 'web_static', versions_total: 1 }, now), '网页 · 1 个版本 · 14:20 修改')
  assert.equal(projectCaption({ id: 'project:cli', type: 'project', name: 'cli', project_dir: 'projects/cli/', updated_at: 0, versions_total: 0 }, now), '项目 · projects/cli/')
})

test('版本行：网页同历史版本页，项目用提交说明', () => {
  assert.equal(projectVersionLine({ version: 1, at: 0, kind: 'created', change: {} }), '最早的版本')
  assert.equal(projectVersionLine({ version: 3, at: 0, message: '加计分板' }), '加计分板')
})

test('项目与网页使用的文案键都有英文', () => {
  const src = readFileSync('src/components/CloudProjects.tsx', 'utf8') + readFileSync('src/lib/cloudProjects.ts', 'utf8')
  const keys = [...src.matchAll(/\bt\('([^']+)'/g)].map((m) => m[1])
  assert.ok(keys.length > 0, '应解析到项目文案键')
  const miss = keys.filter((k) => !en[k]?.trim())
  assert.deepEqual(miss, [])
})
