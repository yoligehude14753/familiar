# 已添加的灵感随目录升级（T-145）

依据：DEC-29。接口见 `proto/CONTRACT.md` 的 `inspiration.list` / `inspiration.get` / `inspiration.add` / `inspiration.remove`。

- **没改过的自动升**：`inspiration.list`、`inspiration.get`、聊天选用（`selected_context`）、模型 `skill_install` 碰到已添加条目时，目录里版本或 `skill_ref` 变了，且本地 `skills/<skill_ref>/` 的文件哈希还等于装好时记下的 `installed_hash`，就换成新版：新包在同目录临时目录里拼好、校验，再把旧版挪进临时目录、新版 rename 到位；失败时旧版放回。
- **改过的保留**：哈希对不上即算改过（`adoption.modified`），不覆盖、不报冲突，照常能选用；端上标「已修改」，详情里说明不会自动升级。
- **已下架**：目录里没了但加过的，列表最后带 `delisted:true`（端上标「已下架」），照常能用、能停用、能移除；示例运行回 `delisted`。
- **移除**：去掉添加记录；没改过的文件删掉，改过的留在 `skills/` 当普通技能，不丢用户改动。
- **加锁、可重复**：安装、升级、移除共用一把全进程可重入锁（RPC 和模型工具都在线程池里跑），用户点添加和模型同时装只装一次、只记一条添加记录。
