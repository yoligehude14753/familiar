// 干什么：Owner Core 上的项目 DSH Worker 授权 RPC 契约。
// 怎么跑：由 Project Worker settings 调用，端到端用 web/test/projectWorkerPolicy.test.ts。
// 需要：Owner Core 注册 project.worker_nodes.*，并把当前登记的 DSH Worker 候选放进 get 响应。

export type ProjectWorkerRpc = (method: string, params?: Record<string, unknown>) => Promise<unknown>

export interface AgentWorkerNode {
  node_id: string
  display_name: string
  online: boolean
  capabilities: string[]
  /** Core 按当前项目给出：这台 Worker 是否登记了当前项目的本地目录映射 */
  mapped?: boolean
}

export interface ProjectWorkerPolicy {
  project_id: string
  node_ids: string[]
  candidates: AgentWorkerNode[]
}

export interface ProjectWorkerNodeGrant {
  project_id: string
  node_ids: string[]
}

function badShape(): Error {
  return Object.assign(new Error('bad_shape'), { code: 'bad_shape' })
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === 'string' && item.length > 0)
}

function isWorkerNode(value: unknown): value is AgentWorkerNode {
  if (!value || typeof value !== 'object') return false
  const row = value as Partial<AgentWorkerNode>
  return typeof row.node_id === 'string' && !!row.node_id &&
    typeof row.display_name === 'string' &&
    typeof row.online === 'boolean' &&
    isStringArray(row.capabilities) &&
    (row.mapped === undefined || typeof row.mapped === 'boolean')
}

/** 这台 DSH Worker 能不能用于当前项目：必须映射了当前项目目录（mapped === true 或带 project:<pid> 能力）。
 *  没映射目录的 Worker 不能安全派发（Core 保存时也会再校验一次）。 */
export function workerNodeForProject(node: Pick<AgentWorkerNode, 'mapped' | 'capabilities'>, pid: string): boolean {
  if (!node) return false
  if (node.mapped === true) return true
  const caps = Array.isArray(node.capabilities) ? node.capabilities : []
  return !!pid && caps.includes(`agent.computer.dsh.project:${pid}`)
}

/** 按当前项目的候选 Worker 清点选择：只保留能派发的 DSH Worker（已映射当前项目目录），
 *  已保存但当前不可用 / 未映射的旧 ID 不提交给 Core（保存时会自动清掉）。 */
export function reconcileWorkerSelection(
  selected: string[] | null | undefined,
  candidates: AgentWorkerNode[] | null | undefined,
  pid: string,
): { selected: string[]; legacy: string[] } {
  const allowed = new Set((candidates ?? [])
    .filter((node) => !!node && Array.isArray(node.capabilities) && node.capabilities.includes('agent.computer.dsh'))
    .filter((node) => workerNodeForProject(node, pid))
    .map((node) => node.node_id))
  const unique = [...new Set((selected ?? []).filter((id): id is string => typeof id === 'string' && !!id))]
  return {
    selected: unique.filter((id) => allowed.has(id)).sort(),
    legacy: unique.filter((id) => !allowed.has(id)).sort(),
  }
}

function isWorkerNodes(value: unknown): value is AgentWorkerNode[] {
  return Array.isArray(value) && value.every(isWorkerNode)
}

function isProjectPolicy(value: unknown, projectId: string): value is ProjectWorkerPolicy {
  if (!value || typeof value !== 'object') return false
  const row = value as Partial<ProjectWorkerPolicy>
  return row.project_id === projectId && isStringArray(row.node_ids) &&
    new Set(row.node_ids).size === row.node_ids.length && isWorkerNodes(row.candidates)
}

function isProjectWorkerNodeGrant(value: unknown, projectId: string): value is ProjectWorkerNodeGrant {
  if (!value || typeof value !== 'object') return false
  const row = value as Partial<ProjectWorkerNodeGrant>
  return row.project_id === projectId &&
    isStringArray(row.node_ids) &&
    new Set(row.node_ids).size === row.node_ids.length
}

function unwrap<T>(raw: unknown, key: string): T | null {
  if (!raw || typeof raw !== 'object') return null
  const value = (raw as Record<string, unknown>)[key]
  return value && typeof value === 'object' ? value as T : null
}

export async function getProjectWorkerPolicy(req: ProjectWorkerRpc, projectId: string): Promise<ProjectWorkerPolicy> {
  const raw = await req('project.worker_nodes.get', { project_id: projectId })
  const payload = unwrap<ProjectWorkerPolicy>(raw, 'policy') ?? raw as ProjectWorkerPolicy
  if (!isProjectPolicy(payload, projectId)) throw badShape()
  return payload
}

export async function setProjectWorkerNodes(
  req: ProjectWorkerRpc,
  projectId: string,
  nodeIds: string[],
): Promise<ProjectWorkerNodeGrant> {
  const unique = [...new Set(nodeIds)].sort()
  const raw = await req('project.worker_nodes.set', { project_id: projectId, node_ids: unique })
  const payload = unwrap<ProjectWorkerNodeGrant>(raw, 'policy') ?? raw as ProjectWorkerNodeGrant
  if (!isProjectWorkerNodeGrant(payload, projectId) || payload.node_ids.join('\0') !== unique.join('\0')) throw badShape()
  return payload
}

export function projectWorkerNodesChanged(payload: unknown, projectId: string): boolean {
  return !!payload && typeof payload === 'object' &&
    (payload as { project_id?: unknown }).project_id === projectId &&
    (payload as { change?: unknown }).change === 'worker_nodes'
}
