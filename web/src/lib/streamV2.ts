// 临时消息流的身份、UTF-8 偏移和终态归并；不使用持久事件 seq。
// 由 ChatStore 在持久 message_start 后注册，通过快照恢复缺口。
// 需要：服务端 stream.frame / stream.snapshot 契约（proto/CONTRACT.md「临时消息流 v2」）。
export type StreamIdentity = { epoch: string; session_id: string; turn_id: string; message_id: string; generation: string }
export type StreamChannel = { text: string; end: number }
export type StreamState = 'streaming' | 'complete' | 'cancelled' | 'error' | 'interrupted' | 'deleted' | 'tool_calls'
export type StreamFrame = StreamIdentity & { type: 'stream.frame'; channel: string; start: number; end: number; text: string }
export type StreamSnapshot = StreamIdentity & { type: 'stream.snapshot'; request_id: string; state: StreamState; channels: Record<string, StreamChannel>; channel_ends?: Record<string, number> }
export type StreamValue = { identity: StreamIdentity; channels: Record<string, StreamChannel>; state: StreamState }

const stableKeys = ['epoch', 'session_id', 'turn_id', 'message_id'] as const
const sameMessage = (left: StreamIdentity, right: StreamIdentity) => stableKeys.every((key) => left[key] === right[key])

export class StreamV2State {
  private values = new Map<string, StreamValue>()
  private closed = new Set<string>()
  private retired = new Map<string, Set<string>>()

  start(identity: StreamIdentity): void {
    if (this.closed.has(identity.message_id) || this.values.has(identity.message_id)) return
    this.values.set(identity.message_id, { identity: { ...identity }, channels: {}, state: 'streaming' })
  }

  get(messageId: string): StreamValue | undefined { return this.values.get(messageId) }
  list(): StreamIdentity[] { return [...this.values.values()].filter((value) => value.state === 'streaming').map((value) => ({ ...value.identity })) }

  /** 客户端消费规则：start == 当前偏移追加，end <= 当前偏移丢弃重放，其余（重叠、缺口、代次变化）重新取快照 */
  frame(frame: StreamFrame): 'applied' | 'ignored' | 'snapshot' {
    const value = this.values.get(frame.message_id)
    if (!value || value.state !== 'streaming' || !sameMessage(value.identity, frame)) return 'ignored'
    if (this.retired.get(frame.message_id)?.has(frame.generation)) return 'ignored'
    if (value.identity.generation !== frame.generation) return 'snapshot'
    const current = value.channels[frame.channel] ?? { text: '', end: 0 }
    if (frame.end <= current.end) return 'ignored'
    if (frame.start !== current.end) return 'snapshot'
    value.channels[frame.channel] = { text: current.text + frame.text, end: frame.end }
    return 'applied'
  }

  snapshot(snapshot: StreamSnapshot, expectedRequestId: string): boolean {
    const value = this.values.get(snapshot.message_id)
    if (!value || value.state !== 'streaming' || snapshot.request_id !== expectedRequestId
      || !sameMessage(value.identity, snapshot) || this.retired.get(snapshot.message_id)?.has(snapshot.generation)) return false
    const sameGeneration = snapshot.generation === value.identity.generation
    if (snapshot.state === 'streaming' && sameGeneration) {
      // 同代快照不能覆盖已经接到的更新帧。
      const behind = Object.entries(value.channels).some(([name, channel]) => (snapshot.channels[name]?.end ?? -1) < channel.end)
      if (behind) return false
    }
    if (!sameGeneration) {
      const retiredGenerations = this.retired.get(snapshot.message_id) ?? new Set<string>()
      retiredGenerations.add(value.identity.generation)
      this.retired.set(snapshot.message_id, retiredGenerations)
    }
    value.identity = { ...value.identity, generation: snapshot.generation }
    value.channels = snapshot.state === 'streaming' ? { ...snapshot.channels } : {}
    value.state = snapshot.state
    if (snapshot.state !== 'streaming') this.closed.add(snapshot.message_id)
    return true
  }

  finish(messageId: string, state: Exclude<StreamState, 'streaming'> = 'complete'): void {
    this.closed.add(messageId)
    const value = this.values.get(messageId)
    if (value && value.state !== 'deleted') { value.state = state; value.channels = {} }
  }

  delete(messageId: string): void { this.finish(messageId, 'deleted') }
  clear(): void { this.values.clear(); this.closed.clear(); this.retired.clear() }
}
