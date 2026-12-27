import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  getProjectWorkerPolicy,
  projectWorkerNodesChanged,
  setProjectWorkerNodes,
  workerNodeForProject,
  type ProjectWorkerPolicy,
} from '../src/lib/projectWorkerPolicy'

const policy: ProjectWorkerPolicy = {
  project_id: 'prj_1',
  node_ids: ['mac-1'],
  candidates: [{
    node_id: 'mac-1',
    display_name: 'Sunny',
    online: true,
    capabilities: ['agent.computer.dsh'],
  }],
}

test('读取项目策略并保留 Core 返回的 DSH Worker 候选', async () => {
  const calls: [string, unknown][] = []
  const got = await getProjectWorkerPolicy(async (method, params) => {
    calls.push([method, params])
    return policy
  }, 'prj_1')
  assert.deepEqual(got, policy)
  assert.deepEqual(calls, [['project.worker_nodes.get', { project_id: 'prj_1' }]])
})

test('保存时排序并去重，拒绝和 Core 回包不一致的授权', async () => {
  const calls: [string, unknown][] = []
  const got = await setProjectWorkerNodes(async (method, params) => {
    calls.push([method, params])
    return { project_id: 'prj_1', node_ids: ['mac-1', 'offline-2'] }
  }, 'prj_1', ['offline-2', 'mac-1', 'mac-1'])
  assert.deepEqual(calls, [[
    'project.worker_nodes.set',
    { project_id: 'prj_1', node_ids: ['mac-1', 'offline-2'] },
  ]])
  assert.deepEqual(got.node_ids, ['mac-1', 'offline-2'])
  await assert.rejects(
    setProjectWorkerNodes(async () => ({ project_id: 'prj_1', node_ids: ['mac-1'] }), 'prj_1', ['offline-2']),
    { code: 'bad_shape' },
  )
})

test('拒绝损坏的策略响应并只认本项目 worker_nodes 事件', async () => {
  await assert.rejects(
    getProjectWorkerPolicy(async () => ({ ...policy, project_id: 'prj_other' }), 'prj_1'),
    { code: 'bad_shape' },
  )
  assert.equal(projectWorkerNodesChanged({ project_id: 'prj_1', change: 'worker_nodes' }, 'prj_1'), true)
  assert.equal(projectWorkerNodesChanged({ project_id: 'prj_1', change: 'members' }, 'prj_1'), false)
})

test('项目 Worker 候选按当前项目目录映射筛选：mapped 或 project:<pid> 能力才可派发', async () => {
  const mapped = { node_id: 'mac-1', display_name: 'Sunny', online: true, capabilities: ['agent.computer.dsh'], mapped: true }
  const capOnly = { node_id: 'mac-2', display_name: 'Office', online: true, capabilities: ['agent.computer.dsh', 'agent.computer.dsh.project:prj_1'] }
  const unmapped = { node_id: 'mac-3', display_name: 'Laptop', online: true, capabilities: ['agent.computer.dsh'], mapped: false }
  assert.equal(workerNodeForProject(mapped, 'prj_1'), true)
  assert.equal(workerNodeForProject(capOnly, 'prj_1'), true)
  assert.equal(workerNodeForProject(capOnly, 'prj_other'), false)
  assert.equal(workerNodeForProject(unmapped, 'prj_1'), false)
  assert.equal(workerNodeForProject({ capabilities: ['agent.computer.dsh'] }, 'prj_1'), false)
  // Core 回包可带 mapped，校验器接受并保留；非布尔 mapped 仍判坏形状
  const withMapped = { ...policy, candidates: [{ ...policy.candidates[0], mapped: true }, unmapped] }
  const got = await getProjectWorkerPolicy(async () => withMapped, 'prj_1')
  assert.equal(got.candidates[0].mapped, true)
  await assert.rejects(
    getProjectWorkerPolicy(async () => ({ ...policy, candidates: [{ ...policy.candidates[0], mapped: 'yes' }] }), 'prj_1'),
    { code: 'bad_shape' },
  )
})
