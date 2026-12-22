# 本 Core 自己的身份：它属于哪一档、随包写的 launchd label 是什么、改名前的旧 label 有哪些。
# 唯一来源是构建产物：profiles/<档>.toml 的 identity 段 → 构建脚本写进 core/BUILD_INFO.json（launchd_label / app_name / profile_id）；
# 改名前的历史标识符只在数据表里（见 _HISTORY），逻辑里不写这些字符串。
# 消费者：datalife/uninstall.py 的 how_running（判定「是不是 launchd 拉起来的」）与清理计划（旧 label 一起 bootout）。
# 读不到 BUILD_INFO（开发树、写身份之前的旧包）时只剩数据表，identity_source 报 pre_rename，不抛异常：
# 卸载判定不能因为缺一个随包文件就崩，也不能凭猜测认 label。
# 依赖：标准库 + pam.base.respath（随包路径约定，不用 __file__ 拼）。
from __future__ import annotations

import json
import re
from pathlib import Path

from ..base import respath

# launchd label 的形状（bundle-id 风格，launchctl 认的字符集）；形状不对的当没写，别把 JSON 里的任意字符串当命令参数
LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{2,127}")
_HISTORY = ("data", "pre_rename_identity.json")
SOURCE_PACKAGED = "packaged"
SOURCE_PRE_RENAME = "pre_rename"
SOURCE_UNKNOWN = "custom"  # 由 launchd 托管、但不是我们装的 label（用户名下自定义的服务）


def packaged_info() -> dict:
    """随包 BUILD_INFO.json 的内容：core/BUILD_INFO.json（macOS App 里是 Resources/Core/core/BUILD_INFO.json，由 respath 约定找到）。
    没有文件 / 读坏 / 不是 JSON 对象 = {}；写身份的字段是 launchd_label、app_name、profile_id（构建脚本按档写入）。"""
    try:
        doc = json.loads((respath.core_dir() / "BUILD_INFO.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def history_labels() -> list[str]:
    """改名前的 launchd label（数据表的 launchd_labels）：从表里读，不在逻辑里写字面量。
    表缺失 / 读坏 / 形状不对 = 空表；这两个旧 label 由迁移层负责清理，这里只用来认「自己是被谁拉起来的」。"""
    try:
        doc = json.loads(respath.pkg_file(*_HISTORY).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    labels = doc.get("launchd_labels") if isinstance(doc, dict) else None
    return [v for v in labels if isinstance(v, str) and LABEL_RE.fullmatch(v)] if isinstance(labels, list) else []


def _text(info: dict, key: str) -> str | None:
    v = info.get(key)
    return v if isinstance(v, str) and v else None


def self_identity() -> dict:
    """本 Core 的身份：{"launchd_label", "app_name", "profile_id", "identity_source"}。
    identity_source = packaged（随包 BUILD_INFO 写了可用的 label）/ pre_rename（缺文件或缺这个字段，只认历史表）。"""
    info = packaged_info()
    label = _text(info, "launchd_label")
    label = label if label and LABEL_RE.fullmatch(label) else None
    return {"launchd_label": label, "app_name": _text(info, "app_name"), "profile_id": _text(info, "profile_id"),
            "identity_source": SOURCE_PACKAGED if label else SOURCE_PRE_RENAME}


def accepted_labels(ident: dict | None = None) -> list[str]:
    """算作「拉起本 Core 的 launchd label」的集合：随包的那个在前，历史表里的旧 label 在后（去重保序，命中项要能原样返回给清理进程）。"""
    ident = self_identity() if ident is None else ident
    out = [ident["launchd_label"]] if ident.get("launchd_label") else []
    return out + [v for v in history_labels() if v not in out]


def plist_path(label: str) -> Path:
    """这个 label 的 LaunchAgent plist（install_core.sh / macos 安装器都装在这里）"""
    return Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
