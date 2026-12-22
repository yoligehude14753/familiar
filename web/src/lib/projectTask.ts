// 项目首页和分叉工作台共用的任务入口。调用方在用户确认后发送，重试同一句时复用 cmid。
// await startProjectTask(client, projectId, text, cmid, modelSourceId?) 返回新建会话号。
// 依赖支持项目旁聊的 Familiar。没有拿到新会话时不能跳回主聊天或降级重发。
import { CoreError, type CoreClient } from './client'

export async function startProjectTask(
  client: CoreClient, projectId: string, text: string, cmid: string, modelSourceId?: string,
): Promise<string> {
  if (!projectId || !text.trim() || !cmid) throw new CoreError('bad_request')
  const ack = await client.request<{ session_id?: string; message_id?: string; queued?: boolean }>('chat.stream', {
    side: true, project_id: projectId, text, client_message_id: cmid,
    ...(modelSourceId ? { model_source_id: modelSourceId } : {}),
  })
  if (ack?.message_id !== cmid || typeof ack.session_id !== 'string' || !ack.session_id.trim()) {
    throw new CoreError(ack?.queued ? 'in_progress' : 'bad_shape')
  }
  return ack.session_id
}
