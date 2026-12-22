// 干什么:设备页「删除这台设备传来的数据」预览的纯函数——哪几类显示、顺序、确认时带的条数。
// 怎么跑(web/ 下):npx rolldown test/devicePurge.test.ts --file /tmp/devicePurge.test.mjs --platform node --module-types .css=empty && node --test /tmp/devicePurge.test.mjs
// 需要:web/node_modules;不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { purgeExpect, purgeRows, type PurgePreview } from '../src/lib/devices'

const pv: PurgePreview = {
  node_id: 'mac-friend01',
  delete: {
    goals: { count: 1, samples: ['朋友的事'] },
    observations: { count: 4, samples: ['mac.chrome_history：x'] },
    raw_files: { count: 0, samples: [] },
    new_kind: { count: 2, samples: [] },
  },
  keep: { memory_items_mixed: { count: 1, samples: ['条目'] }, goals_kept: { count: 0, samples: [] } },
  observations_by_source: { 'mac.chrome_history': 4 },
  total: 7,
}

test('purgeRows — 只列条数不为 0 的类，按固定顺序，Core 新加的类排后面用原名', () => {
  assert.deepEqual(purgeRows(pv, 'delete').map((x) => [x.key, x.count]), [['observations', 4], ['goals', 1], ['new_kind', 2]])
  assert.equal(purgeRows(pv, 'delete')[2].label, 'new_kind')
  assert.deepEqual(purgeRows(pv, 'keep').map((x) => x.key), ['memory_items_mixed'])
})

test('purgeExpect — 每类条数（含 0）都带上，Core 据此判断预览之后有没有变', () => {
  assert.deepEqual(purgeExpect(pv), { goals: 1, observations: 4, raw_files: 0, new_kind: 2 })
})
