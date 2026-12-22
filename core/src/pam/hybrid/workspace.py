# 本机工作区与云端只读副本：产物留在 local-workspace，常驻资料从 replica 读。
# 用法：Workspace(app)，接口沿用 pam.workspace.Workspace。
# 依赖：本地 SQLite 记录 A 容灾期间改过的资料；hybrid 下的云端写入必须走 RPC。
from __future__ import annotations

from ..store.workspace import Workspace as BaseWorkspace
from .options import protected_path


class Workspace(BaseWorkspace):
    def __init__(self, db, cfg):
        super().__init__(cfg.workspace, cfg.language)
        self.db, self.cfg = db, cfg
        self.replica = BaseWorkspace(cfg.data_dir / "replica" / "workspace", cfg.language)

    def init(self):
        super().init()
        self.replica.init()

    def read(self, rel: str) -> str:
        self.path(rel)  # 与普通工作区相同的路径边界检查。
        dirty = self.db.kv_get("desktop.dirty:" + rel)
        if protected_path(rel) and not (self.cfg.core_role == "local" and dirty):
            return self.replica.read(rel)
        return super().read(rel)

    def write(self, rel: str, text: str, commit_msg: str | None = None):
        if protected_path(rel):
            if self.cfg.core_role == "hybrid":
                raise PermissionError(f"{rel} 由云端维护，本机副本不可写")
            if self.cfg.core_role == "local":
                self.db.kv_set("desktop.dirty:" + rel, "1")
        return super().write(rel, text, commit_msg)
