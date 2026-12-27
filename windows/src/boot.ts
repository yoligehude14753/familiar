// Windows 登录项单独唤起看护，不建窗口，不抢壳的单例锁。
// 启动命令为 Familiar.exe --core-keeper，其余参数进入 main.ts。
// 先等 Electron 的 safeStorage 就绪，只有完整本机绑定才允许启动看护。
import { app } from 'electron'
import { homedir } from 'node:os'
import * as path from 'node:path'
import { startKeeperDetached } from './core-keeper'
import { LocalCore, defaultHome } from './local-core'
import { hasLocalBinding } from './store'

if (process.argv.includes('--core-keeper')) {
  void app.whenReady().then(() => {
    const local = new LocalCore({
      runtime: process.env.PAM_CORE_RUNTIME || path.join(process.resourcesPath, 'Core'),
      home: defaultHome(homedir(), process.platform), platform: process.platform,
    })
    if (!hasLocalBinding(local)) return
    startKeeperDetached(process.execPath, path.join(__dirname, 'core-keeper.js'), process.env)
  }).catch((e) => console.error('Failed to start the core keeper:', e)).finally(() => app.exit(0))
} else {
  require('./main')
}
