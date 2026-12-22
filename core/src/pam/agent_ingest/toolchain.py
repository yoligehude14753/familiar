# 「用户用什么工具链」：读各家 agent 的配置元数据（只取名字和简介，不取 env / args / url / token），每家一条 agent.toolchain observation。
# 读什么借 Grok Bot discover-ai-tool 的结构（report-grokbot.md §2.4）：~/.claude.json 的 mcpServers、plugins/installed_plugins.json、
# skills/、commands/；~/.codex/config.toml 的 [mcp_servers.*] / [plugins.*]、skills/、prompts/；另加 Cursor / Gemini / OpenCode 的 MCP 配置。
from __future__ import annotations

import json
import os
import re
import shutil
import time
import tomllib
from pathlib import Path
from typing import Any

from . import obs
from .sources import NAMES, home

CLIS = {"claude": ("claude",), "codex": ("codex",), "cursor": ("cursor-agent", "cursor"), "gemini": ("gemini",), "opencode": ("opencode",),
        "grok": ("grok",), "kimi": ("kimi",), "copilot": ("copilot",), "droid": ("droid",), "qoder": ("qodercli",), "devin": ("devin",),
        "pi": ("pi",), "hermes": ("hermes",), "openclaw": ("openclaw",), "codebuddy": ("codebuddy",), "cline": ("cline",), "muse": ("muse",)}
MAX_NAMES = 80
_DESC = re.compile(r"^description:\s*(.+)$", re.M)


def _json(p: Path) -> Any:
    try:
        return json.loads(p.read_text("utf-8", errors="replace"))
    except (OSError, ValueError):
        return None


def _toml(p: Path) -> dict:
    try:
        return tomllib.loads(p.read_text("utf-8", errors="replace"))
    except (OSError, ValueError):
        return {}


def _keys(d: Any) -> list[str]:
    return sorted(str(k) for k in d) if isinstance(d, dict) else []


def _skills(root: Path) -> list[str]:
    """skills/<名字>/SKILL.md：名字 + front matter 的 description 前 120 字"""
    out = []
    try:
        dirs = sorted(d for d in root.iterdir() if d.is_dir() and not d.name.startswith("."))
    except OSError:
        return out
    for d in dirs[:MAX_NAMES]:
        desc = ""
        try:
            head = (d / "SKILL.md").read_text("utf-8", errors="replace")[:4000]
            if m := _DESC.search(head):
                desc = m.group(1).strip().strip("\"'")[:120]
        except OSError:
            pass
        out.append(f"{d.name}（{desc}）" if desc else d.name)
    return out


def _files(root: Path, ext: str = ".md") -> list[str]:
    try:
        return sorted(p.stem for p in root.iterdir() if p.is_file() and p.suffix == ext)[:MAX_NAMES]
    except OSError:
        return []


def _count(root: Path, depth: int = 1) -> int:
    try:
        return sum(1 for _ in root.iterdir()) if depth == 1 else sum(1 for d in root.iterdir() if d.is_dir() for _ in d.iterdir())
    except OSError:
        return 0


def collect(h: Path | None = None, env: dict[str, str] | None = None) -> dict[str, dict[str, Any]]:
    """{agent: {cli, mcp_servers[], plugins[], skills[], commands[], projects, sessions}}；没有痕迹的 agent 不出现"""
    h = h or home()
    env = dict(os.environ) if env is None else env
    test = "PAM_AGENT_HOME" in env
    out: dict[str, dict[str, Any]] = {}
    claude_dir = Path(env["CLAUDE_CONFIG_DIR"]) if env.get("CLAUDE_CONFIG_DIR") and not test else h / ".claude"
    cj = _json(h / ".claude.json") or _json(claude_dir / ".claude.json") or {}
    if cj or claude_dir.is_dir():
        projects = cj.get("projects") if isinstance(cj.get("projects"), dict) else {}
        mcp = set(_keys(cj.get("mcpServers")))
        for p in projects.values():
            if isinstance(p, dict):
                mcp |= set(_keys(p.get("mcpServers")))
        inst = _json(claude_dir / "plugins" / "installed_plugins.json") or {}
        plugins = _keys(inst.get("plugins") if isinstance(inst, dict) and "plugins" in inst else inst)
        settings = _json(claude_dir / "settings.json") or {}
        plugins = sorted(set(plugins) | set(_keys(settings.get("enabledPlugins"))))
        out["claude"] = {"mcp_servers": sorted(mcp), "plugins": plugins, "skills": _skills(claude_dir / "skills"),
                         "commands": _files(claude_dir / "commands"), "agents": _files(claude_dir / "agents"),
                         "projects": len(projects), "sessions": _count(claude_dir / "projects", 2)}
    codex_dir = Path(env["CODEX_HOME"]) if env.get("CODEX_HOME") and not test else h / ".codex"
    if codex_dir.is_dir():
        cfg = _toml(codex_dir / "config.toml")
        out["codex"] = {"mcp_servers": _keys(cfg.get("mcp_servers")), "plugins": _keys(cfg.get("plugins")),
                        "model": str(cfg.get("model") or ""), "skills": _skills(codex_dir / "skills"), "commands": _files(codex_dir / "prompts"),
                        "projects": len(cfg.get("projects") or {}) if isinstance(cfg.get("projects"), dict) else 0}
    cursor_dir = h / ".cursor"
    if cursor_dir.is_dir():
        out["cursor"] = {"mcp_servers": _keys((_json(cursor_dir / "mcp.json") or {}).get("mcpServers")),
                         "skills": sorted(set(_skills(cursor_dir / "skills")) | set(_skills(cursor_dir / "skills-cursor"))),
                         "projects": _count(cursor_dir / "projects")}
    gem = h / ".gemini"
    if gem.is_dir():
        out["gemini"] = {"mcp_servers": _keys((_json(gem / "settings.json") or {}).get("mcpServers")), "commands": _files(gem / "commands", ".toml")}
    oc = _json(h / ".config" / "opencode" / "opencode.json") or _json(h / ".config" / "opencode" / "config.json")
    if isinstance(oc, dict):
        out["opencode"] = {"mcp_servers": _keys(oc.get("mcp")), "plugins": [str(x) for x in oc.get("plugin") or [] if isinstance(x, str)][:MAX_NAMES]}
    shared = _skills(h / ".agents" / "skills")
    if shared:
        out.setdefault("agents", {})["skills"] = shared
    if not test:
        for agent, bins in CLIS.items():
            cli = next((p for b in bins if (p := shutil.which(b))), None)
            if cli:
                out.setdefault(agent, {})["cli"] = os.path.basename(cli)
    return out


LABELS = (("cli", "命令行"), ("model", "默认模型"), ("mcp_servers", "MCP 服务"), ("plugins", "插件"), ("skills", "技能"),
          ("commands", "自定义命令"), ("agents", "子 agent"), ("projects", "项目数"), ("sessions", "会话数"))


def rows(info: dict[str, dict[str, Any]], device_id: str | None = None) -> list[dict]:
    out = []
    for agent, d in sorted(info.items()):
        lines = [f"{NAMES.get(agent, agent if agent != 'agents' else '多家 agent 共用')} 的工具链"]
        names: list[str] = []
        for key, label in LABELS:
            v = d.get(key)
            if isinstance(v, list) and v:
                lines.append(f"{label}（{len(v)}）：" + "、".join(v[:MAX_NAMES]))
                names += [re.sub(r"（.*", "", x) for x in v[:20]]
            elif v and not isinstance(v, list):
                lines.append(f"{label}：{v}")
        if len(lines) == 1:
            continue
        text = obs.redact("\n".join(lines))
        out.append({"source": f"agent:{agent}", "kind": "agent.toolchain", "observed_at": time.time(), "text": text, "entities": names[:50],
                    "raw_ref": f"toolchain:{agent}", "device_id": device_id, "content_hash": obs.chash(f"agent:{agent}", "", "agent.toolchain", "", text)})
    return out
