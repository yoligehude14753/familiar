# 全局合规策略（WP-12 / 契约 D）的企业版外观：OS 受保护只读路径上的强制策略，优先级高于用户 / 项目本地配置。
#
# 文件：/etc/familiar/enterprise_policy.toml（属主 Admin/Root，标准用户 0444），路径可用 FAMILIAR_ENTERPRISE_POLICY 覆盖
#       （PAM_ENTERPRISE_POLICY 是同义别名；线上就是那个绝对路径）。文件不存在 = 没有企业策略，一切按本地配置走。
# 键：allow_cloud_review（bool）、force_disable_cloud_review（bool）、revoked_devices（[str]）、max_bundle_bytes（int）
#
# 两条不可绕过的判定：
#   ① 写本地设置想开云端检视 → 403 policy_locked（assert_setting_write，真调用方在 pam.review.rpc 的设置写入）；
#   ② 直接改本地 JSON 绕过 ① → 发起检视时仍按 effective_allow 一票否决 → 403 cloud_review_disabled（assert_cloud_review_allowed）。
#
# 读取与判定都在 pam.conf.enterprise_policy（中性模块：标准版的云端检视门禁 / 设置写入 / 设备鉴权也要认这份文件，
# 而装配契约不许它们 import 本包）。本文件只做两件事：把「策略坏了」翻成 GovError，以及写策略文件（只有管理进程用）。
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

from ..conf import enterprise_policy
from .errors import BAD_REQUEST, CLOUD_REVIEW_DISABLED, DEVICE_REVOKED, POLICY_LOCKED, GovError

EnterprisePolicy = enterprise_policy.Policy
DEFAULT_MAX_BUNDLE_BYTES = enterprise_policy.DEFAULT_MAX_BUNDLE_BYTES

# 本地设置里受全局策略管制的键（写成界面上的键名，和前端一致）。
CLOUD_REVIEW_KEY = enterprise_policy.CLOUD_REVIEW_KEY
GOVERNED_KEYS = enterprise_policy.GOVERNED_KEYS


def policy_path(path: Path | str | None = None) -> Path:
    """策略文件在哪（FAMILIAR_ENTERPRISE_POLICY 为准，PAM_ENTERPRISE_POLICY 是别名）。"""
    return enterprise_policy.policy_path(path)


def load(path: Path | str | None = None) -> EnterprisePolicy:
    """读策略文件。文件不存在 → present=False 的空策略；语法错 / 类型错 → bad_request（不猜、不降级）。"""
    try:
        return enterprise_policy.load(path)
    except enterprise_policy.PolicyError as error:
        raise GovError(BAD_REQUEST, str(error), path=str(enterprise_policy.policy_path(path))) from None


def effective_allow_cloud_review(local_allow: bool, policy: EnterprisePolicy | None = None) -> bool:  # default-ok: None = 现读全局策略文件（权威那份），不是「没有策略」；判定在 pam.conf.enterprise_policy
    """effective = 全局策略（存在且为 False 时一票否决）AND 本地。"""
    return enterprise_policy.effective_allow_cloud_review(local_allow, _snapshot(policy))


def allow_cloud_review(policy: EnterprisePolicy | None = None) -> bool:  # default-ok: None = 现读全局策略文件（权威那份），不是「没有策略」；判定在 pam.conf.enterprise_policy
    """全局策略自己允不允许云端检视（没有策略文件 = 不表态，返回 True）。"""
    return enterprise_policy.allow_cloud_review(_snapshot(policy))


def revoked_devices(policy: EnterprisePolicy | None = None) -> frozenset[str]:  # default-ok: None = 现读全局策略文件（权威那份），不是「没有策略」；判定在 pam.conf.enterprise_policy
    return enterprise_policy.revoked_devices(_snapshot(policy))


def max_bundle_bytes(policy: EnterprisePolicy | None = None) -> int:  # default-ok: None = 现读全局策略文件（权威那份），不是「没有策略」；判定在 pam.conf.enterprise_policy
    return enterprise_policy.max_bundle_bytes(_snapshot(policy))


def device_revoked(device_id: str, policy: EnterprisePolicy | None = None) -> bool:  # default-ok: None = 现读全局策略文件（权威那份），不是「没有策略」；判定在 pam.conf.enterprise_policy
    return enterprise_policy.device_revoked(device_id, _snapshot(policy))


def assert_device_allowed(device_id: str, policy: EnterprisePolicy | None = None) -> None:  # default-ok: None = 现读全局策略文件（权威那份），不是「没有策略」；判定在 pam.conf.enterprise_policy
    """紧急撤销：撤销名单里的设备下一次请求立刻 401（device_revoked），不看它的凭据签名是否还有效。"""
    if device_revoked(device_id, policy):
        raise GovError(DEVICE_REVOKED, "这台设备已被撤销", device_id=str(device_id))


def assert_setting_write(name: str, value: Any, policy: EnterprisePolicy | None = None) -> None:  # default-ok: None = 现读全局策略文件（权威那份），不是「没有策略」；判定在 pam.conf.enterprise_policy
    """标准用户在本地设置里想改受管制键：和全局策略冲突就 403 policy_locked。"""
    if enterprise_policy.setting_write_blocked(name, value, _snapshot(policy)):
        raise GovError(POLICY_LOCKED, "全局合规策略已锁定这一项，本地改不了", setting=name)


def assert_cloud_review_allowed(local_allow: bool, policy: EnterprisePolicy | None = None) -> None:  # default-ok: None = 现读全局策略文件（权威那份），不是「没有策略」；判定在 pam.conf.enterprise_policy
    """发起云端检视前的最后一道：本地被绕过也拦得住。"""
    if not effective_allow_cloud_review(local_allow, policy):
        raise GovError(CLOUD_REVIEW_DISABLED, "全局合规策略不允许把内容发到云端", setting=CLOUD_REVIEW_KEY)


def _snapshot(policy: EnterprisePolicy | None) -> EnterprisePolicy:
    """没带快照就现读一份（读坏了 → bad_request；判定层不替调用方猜）。"""
    return policy if policy is not None else load()


# ---------------------------------------------------------------- 写（只有管理进程用）
def _dump(data: Mapping[str, Any]) -> str:
    """写回策略文件用的极简 TOML（只有本文件认识的几种值，够用即可）。"""
    lines = ["# 由 familiar-admin 生成：全局合规策略（属主 Admin，标准用户只读）\n"]
    for key in ("force_disable_cloud_review", "allow_cloud_review"):
        if key in data and data[key] is not None:
            lines.append(f"{key} = {'true' if data[key] else 'false'}\n")
    if data.get("max_bundle_bytes") is not None:
        lines.append(f"max_bundle_bytes = {int(data['max_bundle_bytes'])}\n")
    if data.get("export_mode") is not None:
        if data["export_mode"] not in ("redact", "block"):
            raise GovError(BAD_REQUEST, "组织导出策略只能是 redact 或 block")
        lines.append(f'export_mode = "{data["export_mode"]}"\n')
    if data.get("revoked_devices"):
        items = ", ".join('"' + str(d).replace('"', "") + '"' for d in data["revoked_devices"])
        lines.append(f"revoked_devices = [{items}]\n")
    return "".join(lines)


def save(policy: EnterprisePolicy, path: Path | str | None = None) -> Path:
    """管理进程写策略文件：临时文件 → fsync → 原子换名（标准用户侧读到的永远是完整文件）。"""
    target = policy_path(path if path is not None else policy.source)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    data = {
        "force_disable_cloud_review": policy.force_disable_cloud_review,
        "allow_cloud_review": policy.allow_cloud_review,
        "max_bundle_bytes": policy.max_bundle_bytes,
        "export_mode": policy.raw.get("export_mode"),
        "revoked_devices": list(policy.revoked_devices),
    }
    handle = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o444)
    try:
        os.write(handle, _dump(data).encode("utf-8"))
        os.fsync(handle)
    finally:
        os.close(handle)
    os.replace(tmp, target)
    try:
        os.chmod(target, 0o444)
    except OSError:  # 权限位设置失败不改变策略内容；标准用户侧仍按只读处理
        pass
    return target


def revoke_device(device_id: str, path: Path | str | None = None) -> EnterprisePolicy:
    """紧急撤销一台设备，并立刻落盘（标准用户下一次请求就 401）。"""
    token = str(device_id or "").strip()
    if not token:
        raise GovError(BAD_REQUEST, "要撤销哪台设备（device_id 不能空）", param="device_id")
    current = load(path)
    devices = list(current.revoked_devices)
    if token not in devices:
        devices.append(token)
    updated = EnterprisePolicy(
        source=current.source,
        present=True,
        allow_cloud_review=current.allow_cloud_review,
        force_disable_cloud_review=current.force_disable_cloud_review,
        revoked_devices=tuple(devices),
        max_bundle_bytes=current.max_bundle_bytes,
        raw=dict(current.raw),
    )
    save(updated, path)
    return load(path)
