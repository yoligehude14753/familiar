# 路径级沙箱（Group §2.2 抽象 4 / §4.2 T-104；红线 R-04）：工具执行前统一问一句「这个路径、这个工具，放不放行」。
# 这是什么：一份挂载清单（哪个目录可读、哪个可写）+ 工具白名单 / 黑名单 + 预算（子 agent 层数、超时、token）。
#   所有文件类工具在执行前由**工具调度层**统一调 ExecutionSandbox.resolve_and_check(path, op) 与 allows_tool(name)：
#   路径按 os.path.realpath 展开（解开 ../ 与符号链接）后必须落在某个挂载目录里，越界或符号链接逃逸抛
#   GroupError("mount_violation")；写 / 删还要求那个挂载是 rw。deny_tools 永远优先于 allow_tools。
# 本模块是**纯拦截器**：只判、不动手，不改任何具体工具函数，也不 import 任何工具实现（R-04：禁止在 file.read 里写
#   `if agent_type == "reviewer": check_path()`，判断只能有一处，即工具调度层统一调这里）。
#   工具函数内部禁止判 agent_type / 自己再做路径校验；要收紧就换一个 sandbox 实例（例如 reviewer_sandbox）。
# 用法：
#   sb = ExecutionSandbox(mounts=(MountSpec(Path(project), "rw"),), allow_tools=frozenset(), deny_tools=frozenset())
#   p = sb.resolve_and_check("docs/a.md", op="read")      # -> 真实绝对路径；越界抛 GroupError("mount_violation")
#   sb.resolve_and_check("../../etc/passwd")              # -> GroupError("mount_violation")
#   sb.allows_tool("file.write")                          # -> False（deny 优先）
#   rsb = reviewer_sandbox(project_root)                   # 检视者：只读挂载 + REVIEWER_DENY
#   sb = sandbox_for_principal(p, project_root, project_id="prj_1")   # 双平面（WP-02）：平面 B 自动套薄围栏
# 依赖：只标准库（os / dataclasses / pathlib / typing）与 group_core 的错误码。
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..group_core.errors import GroupError

MountMode = Literal["ro", "rw"]
# 需要写权的操作：别的（read / list / stat …）只要求挂载存在
WRITE_OPS = frozenset({"write", "delete", "create", "move"})

# 检视者（reviewer 类型）硬编码不给的工具：写、删、跑命令、对外发消息、再派子 agent。
# 前缀匹配：写了 "file.write" 也挡住 "file.write.xxx"；写了组名 "exec" 挡住整组 "exec.run" / "exec.spawn"。
REVIEWER_DENY = frozenset({"file.write", "file.delete", "exec.run", "comm.send", "subagent.spawn"})
# 检视者能用的：只读（交付物、被引用底稿、会话与记忆）。deny 仍然优先，这里是「允许的范围」，不是「全放行」。
# 名字照现有注册表里的显示名（file 只有 read/write/edit；artifact 有 inspect/list）；review.write 是检视模块自己的回写口。
REVIEWER_ALLOW = frozenset({"file.read", "memory.search", "memory.get", "chat.read", "chat.list", "context.fetch",
                            "artifact.inspect", "artifact.list", "skill_search", "todo", "date", "review.write"})


@dataclass(frozen=True, slots=True)
class MountSpec:
    """一个挂载：root 目录 + 模式。ro = 只准读，rw = 可读可写。"""

    root: Path
    mode: MountMode

    def __post_init__(self) -> None:
        if self.mode not in ("ro", "rw"):
            raise ValueError(f"挂载模式只能是 ro / rw：{self.mode!r}")
        object.__setattr__(self, "root", Path(self.root))

    @property
    def real(self) -> str:
        """展开符号链接后的挂载根（每次取：挂载根自己被换掉时不会拿着旧路径判）。"""
        return os.path.realpath(str(self.root))

    def contains(self, real_path: str) -> bool:
        """real_path 是否严格位于本挂载里：按路径分量比（/a/root2 不算在 /a/root 里），挂载根自己算在里面。
        比不了（一个绝对一个相对、不同盘符）就是不在里面。"""
        root = self.real
        try:
            return os.path.commonpath([root, real_path]) == root
        except ValueError:
            return False


@dataclass(frozen=True, slots=True)
class ExecutionSandbox:
    """一次工具执行的边界。冻结（frozen）：建好就不许改，避免跑到一半被放宽。
    mounts：挂载清单，顺序无所谓，命中第一个放行的即可；路径落在多个挂载里时以最宽松的命中的权限为准。
    allow_tools / deny_tools：工具名（"file.write"）或组名（"file"）；deny 永远优先。allow_tools 为空 = 不额外限制（只看 deny）。
    max_depth：这个 sandbox 允许的子 agent 嵌套层数（root=0，coordinator=1，worker=2，与 policies/subagent.toml 同义）。
    timeout_s / token_budget：单次执行的时间与 token 预算，由执行器读取（本模块只负责携带）。"""

    mounts: tuple[MountSpec, ...]
    allow_tools: frozenset[str]
    deny_tools: frozenset[str]
    max_depth: int = 1
    timeout_s: int = 120
    token_budget: int = 120_000
    # 双平面薄围栏（契约 A / WP-02）：给了就走 `project/fence.ProjectFence.resolve` 那一条唯一判定。
    # 平面 A（local_owner）本来就不该被围栏限制，所以 owner 的 sandbox 一般不传它；
    # 平面 B（team_member）必须传，越界 / 软链逃逸 → fence_denied，OS 拒绝 → os_permission_denied。
    fence: object | None = None  # default-ok: 不传=只管挂载（0.6.1 行为逐字不变）
    project_id: str | None = None  # default-ok: 不传=在围栏的全部共享根里找

    def __post_init__(self) -> None:
        object.__setattr__(self, "mounts", tuple(self.mounts))
        object.__setattr__(self, "allow_tools", frozenset(str(x) for x in self.allow_tools))
        object.__setattr__(self, "deny_tools", frozenset(str(x) for x in self.deny_tools))

    # ---- 路径 ----------------------------------------------------------------------------------------------------
    def resolve_and_check(self, path: str | Path, op: str = "read") -> Path:
        """路径闸门：realpath 展开后必须严格落在某个挂载里，写/删还要求那个挂载是 rw。
        返回展开后的真实路径（调用方拿它去开文件，不要再用原字符串，否则符号链接会被二次解释）。
        越界、符号链接逃逸、只读挂载上写 -> GroupError("mount_violation")。
        相对路径按第一个挂载根解释（工具给的多半是项目内相对路径）。

        平面 B（`fence` 给了）多做一关，而且这一关**先于**挂载判定：先按契约 A 的薄围栏判
        「这个成员能不能碰这个路径」（越界 / 软链指向 $HOME → `fence_denied`；档位不够 → `role_insufficient`；
        OS 拒绝 → `os_permission_denied`），过了再用展开后的真实路径判挂载。
        顺序不能反：挂载比围栏宽（项目根 vs 项目根内的档位），先判挂载会把「围栏该拒」的路径放进来。"""
        raw = Path(path)
        if not raw.is_absolute():
            if not self.mounts:
                raise GroupError("mount_violation", f"没有挂载，收不下相对路径：{path}")
            raw = self.mounts[0].root / raw
        if self.fence is not None:
            real = self.fence.resolve(str(raw), "write" if op in WRITE_OPS else "read",
                                      project_id=self.project_id)
        else:
            real = os.path.realpath(str(raw))  # 解开 .. 与符号链接：指向外面的链接会被展开成外面的真路径，下一关就挡住了
        return self._check_mounts(real, path, op)

    def _check_mounts(self, real: str, path: str | Path, op: str) -> Path:
        """挂载判定（围栏之后的那一关，两条路共用）：真实路径必须落在某个挂载里，写要有 rw 挂载盖住。"""
        hits = [m for m in self.mounts if m.contains(real)]
        if not hits:
            raise GroupError("mount_violation", f"{path} 不在挂载的目录里：{real}")
        if op in WRITE_OPS and not any(m.mode == "rw" for m in hits):
            raise GroupError("mount_violation", f"{path} 所在的目录是只读挂载（{hits[0].root}）")  # 写/删要有一个 rw 挂载盖住它
        return Path(real)

    def depth_ok(self, depth: int) -> bool:
        """子 agent 还能不能再派一层：depth 是当前层数（root=0），与 Tool.depth_ok 同一套语义。"""
        return depth < self.max_depth

    # ---- 工具 ----------------------------------------------------------------------------------------------------
    def allows_tool(self, name: str) -> bool:
        """这个工具名放不放行：deny_tools 优先（allow 里误含被 deny 的仍拒绝）；allow_tools 为空 = 不额外限制。
        名字可以是动作名（"file.write"）或组名（"file"）；组名挡住整组。"""
        n = str(name or "").strip()
        if not n:
            return False
        if _covers(self.deny_tools, n):
            return False
        return not self.allow_tools or _covers(self.allow_tools, n)

    def check_tool(self, name: str) -> None:
        """allow_tools / deny_tools 的抛错版（调度层直接调它，省得每处再拼错误码）。"""
        if not self.allows_tool(name):
            raise GroupError("mount_violation", f"这个角色不能用 {name}")

    def __repr__(self) -> str:  # 日志里看得懂：挂载、能用的、不给用的
        mounts = ", ".join(f"{m.root}:{m.mode}" for m in self.mounts) or "无"
        return (f"ExecutionSandbox(mounts=[{mounts}], allow={sorted(self.allow_tools) or '不限'}, "
                f"deny={sorted(self.deny_tools) or '无'}, max_depth={self.max_depth})")


def _covers(names: frozenset[str], tool: str) -> bool:
    """names 里有没有一项盖住 tool：完全相同，或者 tool 在它下面（"file" 盖住 "file.write"，"file.read" 不盖 "file.write"）。"""
    return tool in names or any(tool.startswith(name + ".") for name in names if name)


def reviewer_sandbox(project_root: str | Path, *, max_depth: int = 1) -> ExecutionSandbox:
    """检视者用的 sandbox：项目目录只读挂载 + REVIEWER_DENY（写、删、跑命令、发消息、再派子 agent 都不给）。
    交付物与被引用底稿都在这个挂载里；要更大范围就往 mounts 里加（也只读）。"""
    return ExecutionSandbox(mounts=(MountSpec(Path(project_root), "ro"),), allow_tools=REVIEWER_ALLOW, deny_tools=REVIEWER_DENY,
                            max_depth=max_depth)


def sandbox_for_principal(principal: object, project_root: str | Path, *, project_id: str | None = None,  # default-ok: None = 不挂项目策略（平面 A 不套围栏，代码里按平面分支）
                          allow_tools: frozenset[str] = frozenset(), deny_tools: frozenset[str] = frozenset(),
                          max_depth: int = 1) -> ExecutionSandbox:
    """按双平面的主体造 sandbox（契约 A 在**工具执行层**的落点；WP-02）。

    这是「围栏到底在哪一层生效」的答案：判定本体在 `project/fence.ProjectFence`，
    真正拦住一次文件读写的地方是工具调度层统一调用的 `ExecutionSandbox.resolve_and_check`；
    两者的接线只在这里做一次（业务工具函数里不许再各自判平面）。

      · 平面 A `local_owner`：rw 挂载 + **不套围栏**（本机主人不该被团队围栏反向限制；OS 权限自己兜底）；
      · 平面 B `team_member`：档位 `write` → rw 挂载，`read` → ro 挂载；挂载同时挂上薄围栏，
        越界 / 软链指向 `$HOME` → `fence_denied`，写只读档 → `role_insufficient`；
      · `guest`：没有文件系统（任何路径 → `fence_denied`）；
      · `enterprise_admin`：只读挂载 + 围栏（写 → `readonly_admin_violation`）。
    """
    from ..group_core.principal import Plane, ProjectRole
    from ..project.fence import fence_for

    root = Path(project_root)
    plane = getattr(principal, "plane", None)
    tier = None
    if plane is Plane.TEAM_MEMBER:
        tier = principal.role_for(project_id)
    elif plane is Plane.LOCAL_OWNER:
        tier = ProjectRole.WRITE
    elif plane is Plane.ENTERPRISE_ADMIN:
        tier = ProjectRole.READ

    if plane is Plane.GUEST:
        # 访客没有文件系统：挂一个只读根只为让相对路径能展开，真正的拒绝在围栏里（fence_denied，不是 mount_violation）
        return ExecutionSandbox(mounts=(MountSpec(root, "ro"),), allow_tools=frozenset(), deny_tools=deny_tools,
                                max_depth=max_depth, fence=fence_for(principal, {}))

    mode: MountMode = "rw" if tier is ProjectRole.WRITE else "ro"
    fence = None if plane is Plane.LOCAL_OWNER else fence_for(principal, {str(project_id or "*"): str(root)})
    return ExecutionSandbox(mounts=(MountSpec(root, mode),), allow_tools=allow_tools, deny_tools=deny_tools,
                            max_depth=max_depth, fence=fence, project_id=project_id)
