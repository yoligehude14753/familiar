// 干什么：回复里提到的本会话文件变成可点芯片——matchFile 认路径 / 唯一后缀 / 唯一文件名，markFiles 只给正文里的裸文件名加反引号，chipFiles 只改行内代码。
// 怎么跑（web/ 下）：npx rolldown test/fileMentions.test.ts --file /tmp/fileMentions.test.mjs --platform node && node --test /tmp/fileMentions.test.mjs
// 需要：web/node_modules；纯函数，不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { chipFiles, markFiles, matchFile } from '../src/lib/fileMentions'

const files = ['notes/清单.md', 'out/report.pdf', 'a/readme.md', 'b/readme.md']

test('matchFile：完整路径、唯一后缀；重名的文件名和没出现过的认不准', () => {
  assert.equal(matchFile('notes/清单.md', files), 'notes/清单.md')
  assert.equal(matchFile('./notes/清单.md', files), 'notes/清单.md')
  assert.equal(matchFile('清单.md', files), 'notes/清单.md')
  assert.equal(matchFile('readme.md', files), null)
  assert.equal(matchFile('清单.md.bak', files), null)
  assert.equal(matchFile('x', []), null)
})

test('markFiles：正文里的裸文件名加反引号；代码、链接、HTML、更长的名字里的不动', () => {
  assert.equal(markFiles('见 清单.md 和 out/report.pdf。', files), '见 `清单.md` 和 `out/report.pdf`。')
  assert.equal(markFiles('已有 `清单.md`', files), '已有 `清单.md`')
  assert.equal(markFiles('[清单.md](https://x/清单.md)', files), '[清单.md](https://x/清单.md)')
  assert.equal(markFiles('```\n清单.md\n```', files), '```\n清单.md\n```')
  assert.equal(markFiles('old/清单.md 和 清单.md.bak', files), 'old/清单.md 和 清单.md.bak')
  assert.equal(markFiles('两个 readme.md', files), '两个 readme.md')
})

test('chipFiles：只有对得上文件的行内代码变芯片，代码块不动，内容原样', () => {
  const html = '<p>存成了 <code>notes/清单.md</code>，<code>npm i</code></p><pre><code>清单.md</code></pre><p><code>a &amp; b</code></p>'
  assert.equal(chipFiles(html, files),
    '<p>存成了 <code class="md-file" role="button" tabindex="0">notes/清单.md</code>，<code>npm i</code></p><pre><code>清单.md</code></pre><p><code>a &amp; b</code></p>')
  assert.equal(chipFiles(html, []), html)
})
