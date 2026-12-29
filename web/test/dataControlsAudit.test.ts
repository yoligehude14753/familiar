// 干什么：钉住备份与重置页不泄露数据库版本，也不恢复已删掉的导出防御性长句。
// 怎么跑：cd web && bash test/run_all.sh dataControls
// 需要什么：只静态读取 DataControls.tsx。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const path = [resolve('web/src/pages/DataControls.tsx'), resolve('src/pages/DataControls.tsx')].find(existsSync)!
const src = readFileSync(path, 'utf8')

test('导出按钮说明保持简短，弹窗分两行写清导出范围、解密密钥和换机操作', () => {
  assert.doesNotMatch(src, /解密用的密钥文件和加密后的内容在同一个数据目录里，谁拿到整个目录就能还原/)
  assert.match(src, /图片和压缩包按原样导出。/)
  const modal = src.split("<Dialog title={t('导出包里有什么')}")[1].split('</Dialog>')[0]
  const lines = [...modal.matchAll(/<p className="t-body">(.*?)<\/p>/g)].map(m => m[1])
  assert.equal(lines.length, 2)
  assert.match(lines[0], /包含聊天、记忆、文件和正在进行的分享。/)
  assert.match(lines[1], /不含解密密钥，换电脑需重填 API key。/)
  assert.doesNotMatch(modal, /认得出的密码|朋友不用重新拿口令|你填的 API key 是加密存放的/)
})

test('存储卡不展示数据库版本元数据', () => {
  assert.doesNotMatch(src, /storageVersionsLine/)
  assert.doesNotMatch(src, /\bStorageVersions\b/)
  assert.doesNotMatch(src, /versionsLine/)
})

test('报告保存成功文案只由提交成功后的结果生成', () => {
  assert.equal(src.match(/text: t\('报告已保存到这台电脑'\)/g)?.length, 1)
  assert.match(src, /if \(r\.upload_configured === false\) return \{ text: t\('报告已保存到这台电脑'\)/)
  assert.match(src, /if \(reportId\) \{\s*const line = uploadLine/)
  assert.match(src, /if \(!configured\) return null/)
})
