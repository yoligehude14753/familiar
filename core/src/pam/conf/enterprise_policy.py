# 全局合规策略（WP-12 / 契约 D）的**唯一读取入口**：OS 受保护只读路径上的强制策略，优先级高于用户 / 项目本地配置。
#
# 文件：/etc/familiar/enterprise_policy.toml（属主 Admin/Root，标准用户 0444）。
# 路径：FAMILIAR_ENTERPRISE_POLICY 为准；PAM_ENTERPRISE_POLICY 是 WP-05 时代的老名字，同义别名（两个都认，前者优先）。
# 文件不存在 = 这台电脑没有企业策略，一切按本地配置走。
# 键：allow_cloud_review（bool）、force_disable_cloud_review（bool）、revoked_devices（[str]）、max_bundle_bytes（int）
#
# 为什么读取沉在 pam.conf 而不是 pam.enterprise：策略文件是 OS 层的，标准版也必须认它 ——
# 云端检视门禁（pam.review.cloud_gate）、检视设置写入（pam.review.rpc）、设备鉴权（pam.identity.auth）
# 都在标准版就会装载的模块里，而 edition.py 的装配契约要求 standard 下 sys.modules 里不出现 pam.enterprise.*。
# 所以「读 + 判定」放在这里（中性模块，两种版本都 import）：
#   * pam.enterprise.policy_loader 是它上面的企业版外观（GovError 语义 + 写策略文件 + 撤销设备）；
#   * cloud_gate / 设置写入 / 设备鉴权都读这一份，不许各自再开一个 tomllib、各自再认一个环境变量
#     （E2E 实测踩到的真 bug：cloud_gate 自己读 PAM_ENTERPRISE_POLICY，管理员按文档写
#     FAMILIAR_ENTERPRISE_POLICY 时它读不到，强制策略形同不存在）。
#
# import 时什么都不读；每次调用现读（文件小、优先于本地配置，宁可多一次 stat 也不缓存旧值：
# 管理员改完策略，下一跳请求就得生效）。
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

DEFAULT_PATH = Path("/etc/familiar/enterprise_policy.toml")
ENV = "FAMILIAR_ENTERPRISE_POLICY"  # 准名（文档、安装脚本、管理面都用这个）
ENV_ALIAS = "PAM_ENTERPRISE_POLICY"  # WP-05 时代的老名字：只读这一个变量的人照样能用
DEFAULT_MAX_BUNDLE_BYTES = 256 * 1024 * 1024

# 本地设置里受全局策略管制的键（写成界面上的键名，和前端一致）。
CLOUD_REVIEW_KEY = "allowCloudReview"
GOVERNED_KEYS = frozenset({CLOUD_REVIEW_KEY})


class PolicyError(ValueError):
    """策略文件读不出来 / 不是合法 TOML / 键的类型不对。

    中性层只报「这份策略坏了」，不决定上层怎么回：企业版外观翻成 400 bad_request，
    cloud_gate 当「没有策略」，设置写入回 403 policy_locked（判定见 setting_write_blocked）。
    """


@dataclass(frozen=True)
class Policy:
    """读出来的策略快照。present=False 表示这台电脑没有全局策略文件。"""

    source: Path
    present: bool
    allow_cloud_review: bool | None = None  # default-ok: None = 策略文件没写这个键（不表态）；判定在 effective_allow_cloud_review，缺省关不会被它放宽
    force_disable_cloud_review: bool = False
    revoked_devices: tuple[str, ...] = ()
    max_bundle_bytes: int | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": str(self.source),
            "present": self.present,
            "allow_cloud_review": self.allow_cloud_review,
            "force_disable_cloud_review": self.force_disable_cloud_review,
            "revoked_devices": list(self.revoked_devices),
            "max_bundle_bytes": self.max_bundle_bytes,
        }


def policy_path(path: Path | str | None = None) -> Path:
    """策略文件在哪：显式给的 > FAMILIAR_ENTERPRISE_POLICY > PAM_ENTERPRISE_POLICY > /etc/familiar/…。"""
    if path is not None:
        return Path(path).expanduser()
    for name in (ENV, ENV_ALIAS):
        override = os.environ.get(name)
        if override:
            return Path(override).expanduser()
    return DEFAULT_PATH


def as_bool(value: object) -> bool | None:
    """宽容解析一个开关：bool 直接用，"true"/"1"/"yes"/"on" 认，其它算「没表态」（None）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off"}:
            return False
    return None


def load(path: Path | str | None = None) -> Policy:
    """读策略文件。文件不存在 → present=False 的空策略；读不了 / 语法错 / 类型错 → PolicyError（不猜、不降级）。"""
    target = policy_path(path)
    try:
        raw_bytes = target.read_bytes()
    except FileNotFoundError:
        return Policy(source=target, present=False)
    except OSError as error:
        raise PolicyError(f"读不到全局策略（{error.strerror or error}）") from None
    try:
        data = tomllib.loads(raw_bytes.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise PolicyError(f"全局策略不是合法的 TOML：{error}") from None
    devices = data.get("revoked_devices") or []
    if not isinstance(devices, list):
        raise PolicyError("revoked_devices 要写成字符串数组")
    limit = data.get("max_bundle_bytes")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0):
        raise PolicyError("max_bundle_bytes 要写成正整数")
    return Policy(
        source=target,
        present=True,
        allow_cloud_review=as_bool(data.get("allow_cloud_review")),
        force_disable_cloud_review=bool(as_bool(data.get("force_disable_cloud_review"))),
        revoked_devices=tuple(str(d) for d in devices),
        max_bundle_bytes=limit,
        raw=data,
    )


def effective_allow_cloud_review(local_allow: bool, snapshot: Policy | None = None) -> bool:
    """effective = 全局策略（存在且为 False 时一票否决）AND 本地。"""
    policy = snapshot if snapshot is not None else load()
    if policy.force_disable_cloud_review:
        return False
    if policy.allow_cloud_review is False:
        return False
    return bool(local_allow)


def allow_cloud_review(snapshot: Policy | None = None) -> bool:
    """全局策略自己允不允许云端检视（没有策略文件 = 不表态，返回 True）。"""
    return effective_allow_cloud_review(True, snapshot if snapshot is not None else load())


def revoked_devices(snapshot: Policy | None = None) -> frozenset[str]:
    policy = snapshot if snapshot is not None else load()
    return frozenset(policy.revoked_devices)


def max_bundle_bytes(snapshot: Policy | None = None) -> int:
    policy = snapshot if snapshot is not None else load()
    return int(policy.max_bundle_bytes or DEFAULT_MAX_BUNDLE_BYTES)


def device_revoked(device_id: str, snapshot: Policy | None = None) -> bool:
    """这台设备（node_id）在不在撤销名单里。"""
    return str(device_id or "") in revoked_devices(snapshot)


def setting_write_blocked(name: str, value: object, snapshot: Policy | None = None) -> bool:
    """标准用户在本地设置里想把 name 改成 value：全局策略同不同意（True = 拦下，上层回 403 policy_locked）。

    只有「往放宽的方向改」才可能被拦：关掉开关永远是允许的。不在 GOVERNED_KEYS 里的键一律放行。
    """
    if name not in GOVERNED_KEYS:
        return False
    if name != CLOUD_REVIEW_KEY or as_bool(value) is not True:
        return False
    return not effective_allow_cloud_review(True, snapshot if snapshot is not None else load())


__all__ = [
    "CLOUD_REVIEW_KEY", "DEFAULT_MAX_BUNDLE_BYTES", "DEFAULT_PATH", "ENV", "ENV_ALIAS", "GOVERNED_KEYS", "Policy",
    "PolicyError", "allow_cloud_review", "as_bool", "device_revoked", "effective_allow_cloud_review", "load",
    "max_bundle_bytes", "policy_path", "revoked_devices", "setting_write_blocked",
]
