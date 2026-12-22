// 入口。--core-keeper（登录时 HKCU Run 拉起，Run 值带不了环境变量）：以 Node 模式起本机核看护 core-keeper.js 就退出，
// 不建窗口、不抢单例锁（抢了会把已开着的 Familiar 窗口叫到前面）。其余照常进 main.ts。
// 起看护一律走 Node 的 detached spawn（直接 CreateProcess）：stdio 全 ignore + detached + unref，壳退出后看护照样活着。
// 以前 Windows 走 `powershell Start-Process`，sunny 真机实测那条路会卡在 shell 里永不返回（进程也建不出来，30 s 后被 timeout 杀掉），
// 本机核于是永远起不来 —— 见 core-keeper.ts spawnKeeper 的注释。
import { app } from 'electron'
import * as path from 'node:path'
import { startKeeperDetached } from './core-keeper'

if (process.argv.includes('--core-keeper')) {
  const script = path.join(__dirname, 'core-keeper.js')
  try {
    startKeeperDetached(process.execPath, script, process.env)
  } catch (e) {
    console.error('Failed to start the core keeper:', e)
  }
  app.exit(0)
} else {
  require('./main')
}
