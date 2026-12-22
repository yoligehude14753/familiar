# 桌面混合执行的配置与位置规则（模块 desk_hybrid 默认关闭）。
# 用法：Options.read(app.cfg.data_dir)；placement(tool,args) 供本地 loop 路由。
# 依赖：现有 config.toml 的 [desktop]，不改旧配置、不启用模块。
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Options:
    runtime: str = "cloud"
    mode: str = "auto"
    node_id: str = "mac-local"
    cloud_urls: list[str] = field(default_factory=list)
    node_key_file: Path | None = None
    pinned_keys: dict[str, str] = field(default_factory=dict)
    idle_seconds: float = 600

    @classmethod
    def read(cls, root: Path):
        path = root / "config.toml"
        raw = tomllib.loads(path.read_text(encoding="utf-8")).get("desktop", {}) if path.exists() else {}
        runtime, mode = raw.get("runtime", "cloud"), raw.get("mode", "auto")
        if runtime not in ("local", "cloud") or mode not in ("auto", "cloud"):
            raise ValueError("desktop.runtime 取 local/cloud，desktop.mode 取 auto/cloud")
        return cls(runtime=runtime, mode=mode, node_id=str(raw.get("node_id", "mac-local")),
                   cloud_urls=[str(u).rstrip("/") for u in raw.get("cloud_urls", [])],
                   node_key_file=Path(raw.get("node_key_file") or (root / "hybrid.node-key")).expanduser(),
                   pinned_keys=dict(raw.get("pinned_keys", {})), idle_seconds=max(60, float(raw.get("idle_seconds", 600))))


CLOUD = {"browser", "web_search", "cron", "hooks", "goal", "user_goal", "tracking", "feed", "idea", "avatar",
         "proactivity", "proactive", "permissions", "message", "mail", "calendar", "contacts", "sms", "call_log",
         "photos", "location", "alarm", "notifications", "health", "ui", "wallet", "credentials",
         "workflow", "comm", "groups", "trash", "feedback", "memory", "forget"}
PROTECTED = {"MEMORY.md", "USER.md", "SOUL.md", "IDENTITY.md", "HEARTBEAT.md", "AGENTS.md", "TOOLS.md", "PROACTIVE_PREFERENCES.md"}


def protected_path(path: str) -> bool:
    p = Path(path)
    return p.name in PROTECTED or (p.parts and p.parts[0] in ("memory", "design", "skills", "connectors"))


def placement(tool, args: dict, app=None) -> str:
    explicit = getattr(tool, "placement", None)
    if explicit in ("local", "cloud"):
        return explicit
    name = tool.name
    group = name.split(".", 1)[0]
    action = args.get("action") or name.rsplit(".", 1)[-1]
    if group in ("web_fetch",) or name == "browser.open":
        return "cloud" if args.get("where") == "cloud" else "local"
    if group == "browser" or group in CLOUD:
        return "cloud"
    if group in ("file", "pam") and (name in ("pam.write", "pam.edit", "pam.memory_note") or action in ("write", "edit", "delete", "note")):
        if name == "pam.memory_note" or protected_path(str(args.get("path", ""))):
            return "cloud"
    if name.startswith("pam.memory_") or name in ("pam.skill_search", "pam.connector_search"):
        return "cloud"
    if group == "subagent":
        return "cloud" if args.get("where") == "cloud" else "local"
    if group == "chat":
        return "cloud"
    if group == "device":
        node_id = args.get("device_id") or args.get("node_id")
        if node_id and app is not None:
            node = next((n for n in app.nodes.list() if n["node_id"] == node_id), None)
            return "local" if node and node.get("platform") == "macos" and node.get("online") else "cloud"
        return "cloud"
    if group == "clipboard":
        node_id = args.get("device_id")
        if node_id and app is not None:
            node = next((n for n in app.nodes.list() if n["node_id"] == node_id), None)
            return "local" if node and node.get("platform") == "macos" and node.get("online") else "cloud"
        return "local"
    return "local"
