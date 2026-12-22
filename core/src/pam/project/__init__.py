# Familiar Group 项目域（project）公共入口：项目实体 + 路径级 ACL 鉴权。
# 归属：T-113（service：项目 CRUD / 目录绑定 / 稳定 ID / doctor）与 T-114（policy：PolicyEngine）。
# 拆两个文件是因为两者的变更频率与依赖完全不同：policy 只吃 Principal 与两张 ACL 表，service 只碰目录与 project.json。
# 用法：
#   from pam.project import service, policy
#   eng = policy.ProjectPolicyEngine().load_from_db(db)
#   pid = service.create_project(db, "/path/to/项目", name="某项目", kind="finance", owner_member="mem_owner")
from __future__ import annotations
