// 干什么：设置根页的行定义（Core 的 settings.rows）在单测里的替身：读 proto/fixtures/structured_lists/settings_rows.json——
//         它和 core/src/pam/modules/settings_rows.toml 逐字一致（core/tests/test_settings_rows.py 查），所以这里等于拿真的 Core 回答去测。
// 注意（契约 1 · D7 15 项 5 组）：toml 与那份 fixture 由 Core 侧（C07）改、总控收口时一次性重生成；重生成之前 fixture 还是旧的 8 组，
//         和端上按契约 1 写的 DEFAULT_ROWS 对不上。这里按 fixture 的组集判断它是不是契约 1 版：
//         是 → 用 Core 的回答（真契约校验照旧）；不是 → 用端上的 DEFAULT_ROWS 当 Core 回答（端上的行为测试照旧能跑），
//         并置 protoIsContract1 = false，让「内置清单 = Core 清单」那条测试跳过并说明原因，而不是假装两边一致。
// 用法：import { coreRows, protoIsContract1, seedRows } from './rowsFixture'；seedRows() 把它灌进 lib/settingsRows 的状态。
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { DEFAULT_ROWS, rowsStore, type RowsDoc } from '../src/lib/settingsRows'

const path = ['proto', '../proto', '../../proto'].map((d) => resolve(d, 'fixtures/structured_lists/settings_rows.json')).find(existsSync)!
const protoRows: RowsDoc = JSON.parse(readFileSync(path, 'utf8'))

/** 契约 1 的五个分组 id（顺序即显示顺序） */
export const CONTRACT1_SECTIONS = ['main', 'models', 'preferences', 'security', 'about']

/** proto 的 fixture 是不是已经按契约 1 重生成过 */
export const protoIsContract1 = protoRows.sections.map((s) => s.id).join(',') === CONTRACT1_SECTIONS.join(',')

export const coreRows: RowsDoc = protoIsContract1 ? protoRows : DEFAULT_ROWS
export const seedRows = () => rowsStore.replace(coreRows)
