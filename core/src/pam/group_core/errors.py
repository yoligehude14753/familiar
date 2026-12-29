# Group 标准错误码（Group §3.4）：19 个契约错误码 + 沙箱内部 mount_violation + WP-05 的 cloud_review_disabled
# + WP-12 的 policy_locked（全局合规策略锁住了这一项，本地设置改不动）。
# 每条必须带中文/英文可读文案与"下一步"，RPC 与 HTTP 访客路由统一从这里取，禁止各模块自己写字符串。
# 用法：
#   raise GroupError("project_forbidden")
#   err.to_payload()  -> {"code":..., "message":..., "message_en":..., "next":..., "http":...}
from __future__ import annotations

from dataclasses import dataclass

from ..base import design

# code -> (http_status, 中文, English, 下一步)
CODES: dict[str, tuple[int, str, str, str]] = {
    "project_not_found": (404, "找不到这个项目", "Project not found", "确认链接里的项目还在，或让成员重新分享"),
    "project_forbidden": (403, "你没有这个项目的权限", "You don't have access to this project", "让项目所有者把你加进成员"),
    # —— WP-02（契约 A）的 AuthZ 码：一律 403；AuthN 的 401 三码只由网关的鉴权层发出，不在这里 ——
    "fence_denied": (403, "这个路径不在你的共享项目里", "That path is outside your shared projects", "只操作共享项目目录里的文件；个人文件放在本机自己的实例里"),
    "os_permission_denied": (403, "操作系统拒绝了这个文件操作", "The operating system denied that file operation", "确认这个文件的属主与权限；需要的话让属主改权限"),
    "policy_locked": (403, "这一项被全局策略锁定了", "This setting is locked by policy", "由管理员在全局合规策略里改"),
    "project_frozen": (403, "这个项目已经冻结", "This project is frozen", "改动请到它派生出来的那条线做"),
    "readonly_admin_violation": (403, "管理员模式只能读，不能改", "Admin mode is read-only", "退出管理员模式后用自己的实例改"),
    "role_insufficient": (403, "当前角色做不了这个操作", "Your role can't do this", "请所有者提升你的角色"),
    "member_suspended": (403, "你的成员身份已被暂停", "Your membership is suspended", "联系团队所有者恢复"),
    "member_left": (403, "你已离开这个团队", "You have left this team", "让所有者重新邀请你"),
    "invite_expired": (410, "邀请链接已过期", "This invite has expired", "让成员重新生成一个邀请链接"),
    "invite_used": (409, "邀请链接已经被用过了", "This invite has already been used", "让成员重新生成一个邀请链接"),
    "wrong_team": (409, "这个链接属于另一个团队", "This link belongs to another team", "确认你要加入的团队，再从正确的链接进入"),
    "wrong_core": (409, "你的设备连的是另一台 Familiar", "Your device is bound to a different Familiar", "在设置里切换到这台团队核，或先退出原来那台"),
    "ledger_busy": (409, "这个项目的记录正被占用", "The project log is busy", "几秒后重试；反复出现时看项目体检报告"),
    "ledger_corrupt": (422, "记录文件有损坏的行", "The project log has a corrupt line", "运行项目体检并重建视图，损坏行已保留待排查"),
    "bundle_blocked_sensitive": (422, "打包时发现敏感内容，已拦下", "Sharing was blocked: sensitive content found", "按回执删掉或改写命中的文件，再重新上传"),
    "bundle_too_large": (413, "这个项目包太大了", "This bundle is too large", "拆分项目，或只上传交付物"),
    "export_blocked_sensitive": (422, "发现疑似密钥或文件路径，已停止导出", "Export stopped because files may contain secrets or local paths.",
                                 "请修改标出的内容，或隐藏敏感内容后重新导出。"),
    "sync_partial": (409, "上传只完成了一部分", "Upload is partially complete", "保持联网，系统会从断点继续"),
    "disk_full": (507, "磁盘空间不够了", "Not enough disk space", "清理空间或换一台机器；低水位时上传与备份会暂停"),
    "review_timeout": (504, "检视超时了", "The review timed out", "已保留规则引擎的结论，可重发一次或缩小检视范围"),
    "review_budget_exceeded": (429, "这个项目今天的检视额度用完了", "Review budget for today is used up", "明天再试，或改成只跑规则检查"),
    "module_disabled": (409, "这个功能当前是关闭的", "This feature is turned off", "在设置 › 开发者选项 › 功能模块里打开"),
    "schema_too_new": (409, "这个项目由更新版本的 Familiar 创建", "This project was created by a newer Familiar", "升级 Familiar 后再打开；当前为只读"),
    "mount_violation": (403, "这个操作超出了允许访问的目录", "That path is outside the allowed mounts", "检视只能读被挂载的项目目录"),
    "cloud_review_disabled": (403, "检视没有打开「允许发到云端」", "Cloud review is turned off", "在项目检视设置或全局设置里打开这个开关；企业策略强制关闭时由管理员改"),
    "policy_locked": (403, "这一项被企业合规策略锁定了", "Locked by your organization's policy", "让管理员改全局策略文件，本地设置改不动它"),
}

HTTP_STATUS = {code: v[0] for code, v in CODES.items()}

AUTHN_CODES: frozenset[str] = frozenset({"token_invalid", "token_expired", "device_revoked"})
"""401 只给这三个码（契约 A）：令牌缺失/签名不对 → token_invalid，过期 → token_expired，设备被吊销 → device_revoked。
网关的 `entry/http_status.py` 是这条口径的唯一实现；本文件只把「哪些码是 AuthN」这一份事实放开给别的模块引用。"""


@dataclass(frozen=True, slots=True)
class GroupError(Exception):
    """域模块统一抛出的错误；网关把它转成 RPC error / HTTP 状态码。"""

    code: str
    detail: str = ""

    def __post_init__(self) -> None:
        if self.code not in CODES:
            raise ValueError(f"unknown group error code: {self.code}")

    @property
    def http(self) -> int:
        return CODES[self.code][0]

    @property
    def message(self) -> str:
        return self.message_en if design._state["lang"] == "en" else CODES[self.code][1]

    @property
    def message_en(self) -> str:
        return CODES[self.code][2]

    @property
    def next_step(self) -> str:
        if self.code == "export_blocked_sensitive" and design._state["lang"] == "en":
            return "Edit the flagged content or hide sensitive information, then export again."
        return CODES[self.code][3]

    def to_payload(self) -> dict:
        out = {"code": self.code, "message": self.message, "message_en": self.message_en,
               "next": self.next_step, "http": self.http}
        if self.detail:
            out["detail"] = self.detail
        return out

    def __str__(self) -> str:  # 日志里一眼能看懂
        return f"{self.code}: {self.message}" + (f" ({self.detail})" if self.detail else "")


__all__ = ["AUTHN_CODES", "CODES", "HTTP_STATUS", "GroupError"]
