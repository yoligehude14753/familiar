# Android 签名密钥：备份、恢复、谁能碰

范围：Android 发布包（cn / global 两个渠道，release 与 debug 构建）共用的那一把签名密钥。来源：`docs/design/install-uninstall.md` §4 第 9 项，决定 U-13（`docs/design/backlog.md`）。**本文只写做法，不含任何密钥内容、口令或指纹值；那些东西一律不进仓库、日志、聊天和 CI 产物。**

## 它是什么、丢了会怎样

- 一个 Java keystore 文件，别名 `androiddebugkey`。口令沿用 Android 公开的 debug keystore 约定值，出处就是 `android/app/build.gradle.kts` 与 `ops/release/tools/release_daheng_build.sh` 里的构建参数，这里不重复；约定值不是保护手段，**保护它的只有文件本身不外传**。
- 运行副本有两份，都是构建用的，**不算备份**：
  - 本机 `~/.android/debug.keystore`：`ops/release_ota.sh`、`ops/verify_build.sh`、两个 CI runner（`pam-mac`、`pam-mac-2`，同一个用户目录）用它。
  - daheng `~/android-build/debug.keystore`（权限 0600）：`ops/release/tools/daheng_android.sh`、`release_daheng_build.sh` 用它。
  - 2026-11-17 核对：两份文件的 sha256 一致。
- 覆盖安装要求每次同一把。**丢了或坏了，所有老用户都不能覆盖升级，只能卸载重装**（本机偏好丢，Core 里的数据不丢）；用新生成的密钥打的包，系统会拒绝覆盖（`INSTALL_FAILED_UPDATE_INCOMPATIBLE`）。所以出事时**不要重新生成**，按「恢复」做。

## 备份：放哪、怎么做

放哪（两处，缺一不可，且都不在构建机上）：

1. 账号持有人的密码管理器里，作为加密附件 / 安全笔记保存，条目名「Familiar Android 签名密钥」。
2. 一份离线的加密副本（加密磁盘镜像或加密 U 盘），放在与构建机不同的地方。

做法（第一次由账号持有人亲手做；之后只在密钥变动时重做）：

```bash
# 1. 先记指纹（SHA-256 证书指纹不是秘密，写进密码管理器条目的备注，恢复时用来核对）
keytool -list -v -keystore ~/.android/debug.keystore -alias androiddebugkey | sed -n 's/^[[:space:]]*SHA256: //p'
# 2. 加密后再放进备份位置；加密口令单独存进密码管理器，不要和文件放在一起
openssl enc -aes-256-cbc -pbkdf2 -salt -in ~/.android/debug.keystore -out debug.keystore.enc
# 3. 备份放好后，删掉当前目录里的 debug.keystore.enc 之外的临时副本
```

`ops/release_ota.sh` 已经在每次发版时核对「APK 签名证书 = 本机 keystore 的证书」，所以本机文件被换成别的密钥时发版会停；备份里记的指纹是用来多一道人工核对：恢复后的文件指纹必须和记录一致。

## 恢复

1. 从备份取出 `debug.keystore.enc`，`openssl enc -d -aes-256-cbc -pbkdf2 -in debug.keystore.enc -out ~/.android/debug.keystore`，`chmod 600 ~/.android/debug.keystore`。
2. 用上面的 `keytool` 命令取指纹，和密码管理器里记的比对，**一致才继续**。
3. 同步到 daheng：`scp ~/.android/debug.keystore ai@192.168.199.118:android-build/debug.keystore`，远端 `chmod 600`。两边 `sha256sum` / `shasum -a 256` 应一致。
4. 验证：在 daheng 上跑 `ops/release/tools/daheng_android.sh assembleCnDebug`，再用 `ops/apk_check.sh` 或 `ops/release_ota.sh` 的证书核对确认出来的包签名证书和记录的指纹一致；之后才能发版。
5. 在已装的手机上用新出的包覆盖安装一次能装上，才算恢复完成（真机步骤由用户做，不替用户动手机）。

## 谁能碰

| 谁 | 能做什么 |
|---|---|
| 账号持有人 | 读取、备份、恢复、决定是否轮换 |
| 发版负责人（本机用户、daheng 的 `ai` 用户） | 构建时让 gradle 读取文件；不复制、不改权限、不换文件 |
| CI runner（`pam-mac`、`pam-mac-2`） | 构建时读取本机那份；不上传 artifact、不打印文件内容 |
| AI 助手 / 脚本 | 只能在构建与校验命令里引用路径；不读文件内容、不把它或它的口令、指纹写进仓库、日志、聊天或工单 |

禁止：提交进仓库（`.gitignore` 挡了 `*.keystore`、`*.keystore.enc`、`*.jks`，仍要自查）、作为 CI artifact 上传、贴进任何对话。怀疑泄露时由账号持有人决定是否换成正式 release 密钥（现有用户需要一次卸载重装，`install-uninstall.md` §5-9 选项 C）；在那之前不换。

## 没做的

- 没有实际执行备份：备份位置里要放的东西必须由账号持有人亲手放，本文只规定做法。**首次备份完成后在 `docs/design/backlog.md` 的 U-13 条目里记一句日期。**
- 没有评估换成正式 release 密钥的迁移，也没有给 Mac 公证 / Windows 代码签名（U-05）。
