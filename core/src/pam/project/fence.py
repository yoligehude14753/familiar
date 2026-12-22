# 项目薄围栏（契约 A 的平面 B 落点；WP-02 / REV-02）。
#
# 这是什么：`ProjectFence.resolve(path, required_role)` —— 团队成员（平面 B）碰文件系统时的唯一闸口。
#   平面 A `local_owner`：**直接放行**到宿主 OS。不套 Group 围栏、不把 OS 权限再复制一遍：
#     本机主人本来就该有 $HOME 与全部个人会话的完整权限（REV-02 的坑①就是「Group 权限反向限制本机主人」）。
#     OS 自己拒绝（`PermissionError` / EACCES）时在网关层统一映射成 `HTTP 403 / code="os_permission_denied"`，
#     带原始路径与原因 —— 不伪装 500，也不改写成别的码（REV-02 的坑②）。
#   平面 B `team_member`：用 `os.path.realpath()` 把目标解成真实路径，必须**严格**落在其有权限的共享项目根内；
#     越界、`../` 逃逸、项目内软链指到 `$HOME` → `403 fence_denied`。写要 `write` 档；
#     管理操作（增删成员 / 删项目 / 改策略）只认项目 owner（即平面 A 的 local_owner），平面 B 一律拒。
#
# 用法：
#   fence = ProjectFence(principal, roots={"prj_1": "/Users/me/Shared/项目A"})
#   real = fence.resolve("/Users/me/Shared/项目A/交付物/a.md", "read")      # 越界抛 GroupError("fence_denied")
#   text = fence.read_text(".../a.md")                                     # OS 拒绝 → GroupError("os_permission_denied")
#   fence.require_management("prj_1")                                      # 非 owner → GroupError("role_insufficient")
from __future__ import annotations

import errno
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ..group_core.errors import GroupError
from ..group_core.principal import Plane, ProjectRole, tier_covers, tier_of

FENCE_DENIED = "fence_denied"
"""平面 B 越界（含软链逃逸）：`403 fence_denied`。"""

OS_PERMISSION_DENIED = "os_permission_denied"
"""宿主 OS 拒绝（PermissionError / EACCES）：`403 os_permission_denied`，正文带原始路径与原因。"""

MANAGEMENT_ROLE = "owner"
"""管理操作（增删成员 / 删项目 / 改策略）不是「角色」，只有项目 owner（平面 A）能做。"""

READ_TEXT_MAX_BYTES = 8 * 1024 * 1024
"""`read_text` 的兜底上限：围栏不是文件传输通道，超大的读由调用方走流式接口。"""


def os_permission_error(exc: BaseException, path: str | os.PathLike[str] | None = None) -> GroupError:
    """`PermissionError` / OSError(EACCES, EPERM) → GroupError("os_permission_denied")。

    正文里必须带**原始路径与原因**（`path=…; errno=…; reason=…`）：端上要能让用户看出是哪个文件、为什么被拒；
    这条路径不许被吞成 500，也不许改写成 `role_insufficient`（那就把「OS 说不行」和「你没权限档」混成一句话了）。
    """
    raw_path = str(path if path is not None else getattr(exc, "filename", "") or "")
    code = getattr(exc, "errno", None)
    reason = getattr(exc, "strerror", None) or str(exc) or "permission denied"
    detail = f"path={raw_path}; errno={code if code is not None else 'n/a'} ({_errno_name(code)}); reason={reason}"
    return GroupError(OS_PERMISSION_DENIED, detail)


def _errno_name(code: Any) -> str:
    if code is None:
        return "unknown"
    try:
        return errno.errorcode.get(int(code), str(code))
    except (TypeError, ValueError):
        return str(code)


def is_permission_error(exc: BaseException) -> bool:
    """算不算 OS 权限拒绝：PermissionError，或 OSError 的 EACCES/EPERM。"""
    if isinstance(exc, PermissionError):
        return True
    return isinstance(exc, OSError) and getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM)


def _contained(real_path: str, real_root: str) -> bool:
    """真实路径是否严格落在真实根**之内**（根本身不算「之内」：项目根目录本身不是可读文件；两者相等按放行处理，
    因为「打开项目根」在调用方那边就是列目录，真正要挡的是 `..` 与软链逃逸）。"""
    root = real_root.rstrip(os.sep) or os.sep
    if real_path == root:
        return True
    return real_path.startswith(root + os.sep)


@dataclass(frozen=True, slots=True)
class ProjectFence:
    """平面 B 的薄围栏。`roots` 是「这个成员能碰的共享项目根」：project_id → 绝对路径。"""

    principal: Any
    roots: Mapping[str, str] = field(default_factory=dict)
    home: str | None = None  # default-ok: 不传=按 os.path.expanduser("~") 取（只为把 reason 写清楚）

    # ---- 主入口 ----
    def resolve(self, path: str | os.PathLike[str], required_role: str = "read", *,
                project_id: str | None = None) -> str:  # default-ok: 不传=在全部有权限的根里找
        """校验并返回目标的真实路径（realpath）。

        · 平面 A：直接放行 —— 返回 realpath，不比对任何项目根（不复制 OS 权限）；
        · 平面 enterprise_admin：只读放行；`required_role` 是 read 以上的写操作 → `readonly_admin_violation`；
        · 平面 guest：`fence_denied`（访客没有文件系统）；
        · 平面 B：档位先判（read/write），再用 realpath 做根内包含判定，越界 / 软链逃逸 → `fence_denied`。
        """
        raw = str(path)
        need = self._need(required_role)
        plane = getattr(self.principal, "plane", None)

        if plane is Plane.LOCAL_OWNER:
            # 平面 A：只有一个动作 —— 把路径解成真实路径。**不**做项目根比对。
            return self._real(raw)

        if plane is Plane.ENTERPRISE_ADMIN:
            if need is not ProjectRole.READ:
                raise GroupError("readonly_admin_violation",
                                 f"管理员平面默认只读：跨用户写被拒（path={raw}）")
            return self._real(raw)

        if plane is Plane.GUEST or plane is None:
            raise GroupError(FENCE_DENIED, f"访客平面没有文件系统访问（path={raw}）")

        # 平面 B：档位
        allowed = self._authorised_roots(need, project_id)
        if not allowed:
            raise GroupError("role_insufficient",
                             f"成员 {getattr(self.principal, 'member_id', None) or '?'} 没有 "
                             f"{need.value} 档的项目（path={raw}）")
        real = self._real(raw)
        for pid, real_root in allowed:
            if _contained(real, real_root):
                return real
        raise GroupError(FENCE_DENIED, self._escape_reason(raw, real, project_id))

    def require_management(self, project_id: str | None = None) -> None:  # default-ok: None = 没有项目作用域（管理动作只看平面，project_id 只进报错文案）
        """管理操作（增删成员 / 删项目 / 改策略）：只认项目 owner = 平面 A 的 local_owner。"""
        if getattr(self.principal, "plane", None) is Plane.LOCAL_OWNER:
            return
        raise GroupError("role_insufficient",
                         f"管理操作只允许项目 owner（平面 local_owner）；当前平面 "
                         f"{getattr(self.principal, 'plane', '?')}（project_id={project_id or '-'}）")

    # ---- 读写小工具（OS 错误的唯一翻译点） ----
    def read_text(self, path: str | os.PathLike[str], *, encoding: str = "utf-8",
                  project_id: str | None = None) -> str:  # default-ok: 不传=在全部有权限的根里找
        """围栏内读文本：先 resolve，再 open；`PermissionError`/EACCES → `os_permission_denied`。"""
        real = self.resolve(path, "read", project_id=project_id)
        try:
            with open(real, "rb") as fh:
                data = fh.read(READ_TEXT_MAX_BYTES + 1)
        except OSError as exc:
            if is_permission_error(exc):
                raise os_permission_error(exc, path) from None
            raise
        if len(data) > READ_TEXT_MAX_BYTES:
            raise GroupError("bundle_too_large", f"文件超过围栏直读上限（{READ_TEXT_MAX_BYTES} 字节）：path={real}")
        return data.decode(encoding, errors="replace")

    def write_text(self, path: str | os.PathLike[str], text: str, *, encoding: str = "utf-8",
                   project_id: str | None = None) -> str:  # default-ok: 不传=在全部有权限的根里找
        """围栏内写文本：写要 `write` 档；OS 拒绝同样翻译成 `os_permission_denied`（带路径与原因）。"""
        real = self.resolve(path, "write", project_id=project_id)
        try:
            parent = os.path.dirname(real)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(real, "w", encoding=encoding) as fh:
                fh.write(text)
        except OSError as exc:
            if is_permission_error(exc):
                raise os_permission_error(exc, path) from None
            raise
        return real

    def listdir(self, path: str | os.PathLike[str], *, project_id: str | None = None) -> list[str]:  # default-ok: 不传=在全部有权限的根里找
        real = self.resolve(path, "read", project_id=project_id)
        try:
            return sorted(os.listdir(real))
        except OSError as exc:
            if is_permission_error(exc):
                raise os_permission_error(exc, path) from None
            raise

    # ---- 内部 ----
    @staticmethod
    def _need(required_role: str | ProjectRole | None) -> ProjectRole:
        if required_role is None:
            return ProjectRole.READ
        if isinstance(required_role, ProjectRole):
            return required_role
        text = str(required_role).strip().lower()
        if text == MANAGEMENT_ROLE:
            return ProjectRole.WRITE  # 管理动作的 owner 判定在 require_management，不在 resolve
        tier = tier_of(text)
        if tier is None:
            raise ValueError(f"unknown required_role: {required_role!r}（只能是 read / write / owner）")
        return tier

    def _real(self, raw: str) -> str:
        """realpath + OS 错误翻译。realpath 本身不吞 EACCES（strict=False 只解符号链接），
        所以这里再做一次 stat 探针：目标不可达且是权限问题时立刻翻译（用户看到的是 403 而不是后来的 500）。"""
        try:
            real = os.path.realpath(raw)
            if os.path.exists(real):
                os.stat(real)
        except OSError as exc:
            if is_permission_error(exc):
                raise os_permission_error(exc, raw) from None
            raise
        return real

    def _authorised_roots(self, need: ProjectRole, project_id: str | None) -> list[tuple[str, str]]:
        """这个成员在 `need` 档以上有权限、且配了根的 (project_id, realpath(root)) 列表。"""
        out: list[tuple[str, str]] = []
        roles = getattr(self.principal, "project_roles", None) or {}
        for pid, root in dict(self.roots).items():
            if not root:
                continue
            if project_id is not None and str(pid) != str(project_id):
                continue
            tier = tier_of(roles.get(str(pid))) or tier_of(roles.get("*"))
            if tier is None or not tier_covers(tier, need):
                continue
            out.append((str(pid), os.path.realpath(str(root))))
        return out

    def _escape_reason(self, raw: str, real: str, project_id: str | None) -> str:
        """越界的原因写清楚：绝对路径越界 / `..` 逃逸 / 软链指向 home。"""
        home = os.path.realpath(self.home or os.path.expanduser("~"))
        bits = [f"path={raw}", f"realpath={real}", f"project_id={project_id or '-'}"]
        if os.path.islink(raw) or real != os.path.realpath(os.path.abspath(raw)):
            bits.append("symlink=1")
        if _contained(real, home):
            bits.append(f"points_into_home={home}")
        bits.append("reason=目标不在你的共享项目根内")
        return "; ".join(bits)


def fence_for(principal: Any, roots: Mapping[str, str] | Iterable[tuple[str, str]] | None = None, *,
              home: str | None = None) -> ProjectFence:  # default-ok: 根集合为空=平面 B 什么都碰不到
    """按主体造围栏（唯一构造口，调用方不要自己拼 dict）。`roots` 认 Mapping 或 (project_id, root) 序列。"""
    clean: dict[str, str] = {}
    if isinstance(roots, Mapping):
        clean = {str(k): str(v) for k, v in roots.items() if k and v}
    elif roots:
        clean = {str(k): str(v) for k, v in roots if k and v}
    return ProjectFence(principal=principal, roots=clean, home=home)


__all__ = [
    "FENCE_DENIED", "MANAGEMENT_ROLE", "OS_PERMISSION_DENIED", "ProjectFence", "READ_TEXT_MAX_BYTES",
    "fence_for", "is_permission_error", "os_permission_error",
]
