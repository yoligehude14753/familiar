// 干什么：bugs-0.3.9.2 N5 回归——回复里裸网址后面紧跟的中文括号 / 全角标点不进 href；被截断、末尾带省略号的网址不当链接。
// 怎么跑（仓库根）：web/test/run_all.sh linkify
// 需要：web/node_modules；不连 Core。用和 format.ts 同样的 marked 配置（gfm + breaks + linkUrls），node 里没有 DOM，不经 DOMPurify。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { Marked } from 'marked'
import { cutUrl, linkUrls } from '../src/lib/linkify'

const mk = new Marked({ gfm: true, breaks: true }, linkUrls)
const md = (s: string) => mk.parse(s, { async: false }) as string
const hrefs = (html: string) => [...html.matchAll(/href="([^"]+)"/g)].map(m => decodeURI(m[1].replace(/&amp;/g, '&')))

test('网址后紧跟全角括号：括号和后面的说明留在正文', () => {
  const html = md('发布页：https://www.python.org/downloads/release/python-31410/（页面写明 3.14.10 是维护版）')
  assert.deepEqual(hrefs(html), ['https://www.python.org/downloads/release/python-31410/'])
  assert.match(html, /<\/a>（页面写明 3\.14\.10 是维护版）/)
})

test('网址后紧跟中文句号、逗号、冒号、引号：都不进 href', () => {
  for (const tail of ['。', '，后面', '：说明', '」', '”', '；', '！']) {
    assert.deepEqual(hrefs(md(`看 https://example.com/a?b=1${tail}`)), ['https://example.com/a?b=1'], tail)
  }
})

test('被截断、末尾是省略号的网址：显示成文字，不生成错的链接', () => {
  const html = md('- 打开网页 https://github.com/ollama/ollama/issues?q=is%3Aissue+label%3Abug+so…')
  assert.deepEqual(hrefs(html), [])
  assert.match(html, /github\.com\/ollama\/ollama\/issues\?q=is%3Aissue\+label%3Abug\+so…/)
})

test('正常网址、带中文路径、markdown 链接、邮箱不受影响', () => {
  assert.deepEqual(hrefs(md('见 https://example.com/x/y 和 www.example.org/z。')), ['https://example.com/x/y', 'http://www.example.org/z'])
  assert.deepEqual(hrefs(md('https://zh.wikipedia.org/wiki/北京 很好')), ['https://zh.wikipedia.org/wiki/北京'])
  assert.deepEqual(hrefs(md('[发布页](https://example.com/p（1）)')), ['https://example.com/p（1）'])
  assert.deepEqual(hrefs(md('写信到 a@example.com')), ['mailto:a@example.com'])
})

test('cutUrl：用户文字里的网址同样截', () => {
  assert.deepEqual(cutUrl('https://a.com/b（说明'), ['https://a.com/b', 15])
  assert.deepEqual(cutUrl('https://a.com/b'), ['https://a.com/b', 15])
  assert.equal(cutUrl('https://a.com/b…'), null)
  assert.equal(cutUrl('https://（'), null)
})
