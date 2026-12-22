// Stub for vault.test.ts：在 bridge.ts 模块加载前配置假原生环境
const g = globalThis as any
g.window = g
g.localStorage = { getItem: () => null, setItem: () => {} }
g.__PAM_NATIVE__ = { node_id: 'test-node' }

/** 当前 mock 返回值；测试里直接改这个引用下的 value */
export const mock = { response: null as unknown }

g.webkit = {
  messageHandlers: {
    pam: {
      postMessage(m: unknown) {
        lastMsg.value = m
        return Promise.resolve(mock.response)
      },
    },
  },
}

/** 最后一次 postMessage 发的消息 */
export const lastMsg = { value: null as unknown }
