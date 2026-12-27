# 其他 agent 运行时的发现表：{agent, 根目录(Mac/Windows), 扩展名, 文件谓词, 格式}。扫描、增量、遗忘校验共用这一张表。
# 路径依据：C0 逆向报告 report-muse-orca.md §1.2（Orca AI Vault 的 agent 路径表，只借结构）、report-nanomuse.md §2、report-multica.md §1。
# 根目录写成 (环境变量, 相对它的子路径) 与「家目录下的相对路径」两种；Windows 的 %APPDATA% / %LOCALAPPDATA% 由 roots() 展开。
# 文件谓词是声明式的（seg / names / prefix），Core 不在那台机器上时由 agents.ingest.plan 原样下发给 Mac / Windows 客户端，两边按同一张表找文件。
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePath

SKIP_DIRS = frozenset({"subagents", "node_modules", ".git", "__pycache__", "tool-results", "images"})  # 路径里含这些目录段的文件不要
WALK_SKIP = frozenset({*SKIP_DIRS, "terminals", "mcps", "assets"})  # 遍历时整棵不进的目录


@dataclass(frozen=True)
class Source:
    id: str  # 表内唯一（同一个 agent 可以有 jsonl 目录和 SQLite 两条）
    agent: str  # observation source = agent:<agent>
    name: str
    mac: tuple[str, ...]  # 家目录相对路径，或 "$ENV/sub"、"{XDG_DATA}/sub"
    win: tuple[str, ...]  # 同上，另有 "{APPDATA}/sub"、"{LOCALAPPDATA}/sub"
    fmt: str = "jsonl"  # jsonl | json | sqlite
    exts: tuple[str, ...] = (".jsonl",)
    seg: str = ""  # 路径里要有 /<seg>/ 这一段
    names: tuple[str, ...] = ()  # 文件名必须是其中之一
    prefix: str = ""  # 文件名的开头
    env: tuple[tuple[str, str], ...] = field(default_factory=tuple)  # (环境变量, 子路径)：设了就只用它
    exclude_dirs: tuple[str, ...] = ()
    include_subagents: bool = False  # Claude / WorkBuddy 子代理账单与主会话分离存放：远端同步允许按仅用量模式采集

    def accepts(self, path: str, *, include_subagents: bool = False) -> bool:
        p = path.replace("\\", "/")
        if not p.endswith(self.exts):
            return False
        parts = p.split("/")
        if self.exclude_dirs:
            relative = p.lower().partition("/projects/")[-1]
            if any(part in self.exclude_dirs for part in relative.split("/")[:-1]):
                return False
        if any(seg in SKIP_DIRS and not (include_subagents and seg == "subagents") for seg in parts[:-1]):
            return False
        base = parts[-1]
        return (not self.seg or f"/{self.seg}/" in p) and (not self.names or base in self.names) and base.startswith(self.prefix)

    def match(self) -> dict:
        """下发给客户端的文件谓词（agents.ingest.plan）：客户端照 accepts 的同一套规则判断；skip_dirs 是遍历时整棵不进的目录（同 Core 自己扫盘）"""
        skip = WALK_SKIP.union(self.exclude_dirs)
        if self.include_subagents:
            skip = skip - {"subagents"}
        return {"exts": list(self.exts), "seg": self.seg, "names": list(self.names), "prefix": self.prefix, "skip_dirs": sorted(skip)}


SOURCES: tuple[Source, ...] = (
    Source("claude", "claude", "Claude Code", (".claude/projects",), (".claude/projects",), env=(("CLAUDE_CONFIG_DIR", "projects"),), include_subagents=True),
    Source("codex", "codex", "Codex", (".codex/sessions", ".codex/archived_sessions"), (".codex/sessions", ".codex/archived_sessions"),
           exts=(".jsonl", ".jsonl.zst"), prefix="rollout-", env=(("CODEX_HOME", "sessions"), ("CODEX_HOME", "archived_sessions"))),
    Source("cursor", "cursor", "Cursor", (".cursor/projects",), (".cursor/projects",), seg="agent-transcripts"),
    Source("cursor_db", "cursor", "Cursor（IDE 聊天库）", ("Library/Application Support/Cursor/User/globalStorage/state.vscdb",
                                                         ".config/Cursor/User/globalStorage/state.vscdb"),
           ("{APPDATA}/Cursor/User/globalStorage/state.vscdb",), fmt="sqlite", exts=(".vscdb",)),
    Source("gemini", "gemini", "Gemini CLI", (".gemini/tmp",), (".gemini/tmp",), fmt="json", exts=(".json",), seg="chats", prefix="session-"),
    Source("antigravity", "antigravity", "Antigravity", (".gemini/antigravity-cli/brain", ".gemini/antigravity/brain"),
           (".gemini/antigravity-cli/brain", ".gemini/antigravity/brain"), names=("transcript.jsonl",)),
    # DSH（DeepSeek Harness）：<家目录>/.dsh/sessions/<项目 slug>/<会话 uuid>/session.v4.jsonl.zstd，与 session.lock 同级。
    # 版本号会随格式升（v4 → v5 …），所以只认前缀 session. 与 .jsonl.zstd 后缀，不写死版本号。
    Source("dsh", "dsh", "DSH", (".dsh/sessions",), (".dsh/sessions",), exts=(".jsonl.zstd",), prefix="session.",
           env=(("DSH_HOME", "sessions"),)),
    Source("copilot", "copilot", "GitHub Copilot CLI", (".copilot/session-state",), (".copilot/session-state",), env=(("COPILOT_HOME", "session-state"),)),
    Source("opencode", "opencode", "OpenCode", ("{XDG_DATA}/opencode/opencode.db",),
           (".local/share/opencode/opencode.db", "{LOCALAPPDATA}/opencode/opencode.db"), fmt="sqlite", exts=(".db",)),
    Source("muse", "muse", "Muse CLI", ("{XDG_DATA}/muse/sessions",), (".local/share/muse/sessions", "{LOCALAPPDATA}/muse/sessions"),
           names=("session.jsonl",), env=(("MUSE_SESSIONS_DIR", ""),)),
    Source("grok", "grok", "Grok CLI", (".grok/sessions",), (".grok/sessions",), names=("chat_history.jsonl",), env=(("GROK_HOME", "sessions"),)),
    Source("hermes", "hermes", "Hermes", (".hermes/sessions",), (".hermes/sessions",), fmt="json", exts=(".json",), prefix="session_"),
    Source("kimi", "kimi", "Kimi Code", (".kimi-code/sessions", ".kimi/sessions"), (".kimi-code/sessions", ".kimi/sessions"),
           names=("wire.jsonl",), env=(("KIMI_CODE_HOME", "sessions"),)),
    Source("qoder", "qoder", "Qoder", (".qoder/projects",), (".qoder/projects",)),
    Source("workbuddy", "workbuddy", "WorkBuddy", (".workbuddy-ai/projects", ".workbuddy/projects"),
           (".workbuddy-ai/projects", ".workbuddy/projects"), exclude_dirs=("sessions", "traces", "workspace", "audit-log"), include_subagents=True),
    Source("codebuddy", "codebuddy", "CodeBuddy", (".codebuddy/projects",), (".codebuddy/projects",)),
    Source("devin", "devin", "Devin CLI", ("{XDG_DATA}/devin/cli/sessions.db",), ("{APPDATA}/devin/cli/sessions.db",), fmt="sqlite", exts=(".db",),
           env=(("DEVIN_HOME", "sessions.db"),)),
    Source("droid", "droid", "Factory Droid", (".factory/sessions", ".factory/projects"), (".factory/sessions", ".factory/projects")),
    Source("cline", "cline", "Cline", (".cline/data/sessions",), (".cline/data/sessions",), fmt="json", exts=(".messages.json",),
           env=(("CLINE_SESSION_DATA_DIR", ""),)),
    Source("openclaw", "openclaw", "OpenClaw", (".openclaw/agents", ".clawdbot/agents"), (".openclaw/agents", ".clawdbot/agents"),
           seg="sessions", env=(("OPENCLAW_STATE_DIR", "agents"),)),
    Source("pi", "pi", "Pi", (".pi/agent/sessions", ".omp/agent/sessions"), (".pi/agent/sessions", ".omp/agent/sessions"),
           env=(("PI_CODING_AGENT_DIR", ""),)),
)
BY_ID = {s.id: s for s in SOURCES}
AGENTS = tuple(dict.fromkeys(s.agent for s in SOURCES))
NAMES = {s.agent: s.name.split("（")[0] for s in SOURCES}
# 逻辑 Agent → 物理 parser id。Cursor 的会话既有 agent-transcripts（cursor），也有 IDE 聊天库（cursor_db）；
# 两者必须服从同一个逻辑读取决定。其他 Agent 目前是一条一行，但也统一走这张表，避免年报 / 采集各自写特例。
AGENT_PARSERS = {agent: tuple(s.id for s in SOURCES if s.agent == agent) for agent in AGENTS}
SOURCE_ALIAS = {"claude": "claude_code"}  # ingest-schema 的历史示例名


def platform() -> str:
    return "win" if sys.platform == "win32" else "mac"


def home() -> Path:
    """读的家目录：PAM_AGENT_HOME（测试 / 指定用户）优先"""
    return Path(os.environ.get("PAM_AGENT_HOME") or Path.home())


def _expand(tpl: str, h: Path, env: dict[str, str]) -> Path | None:
    for key, default in (("{XDG_DATA}", h / ".local" / "share"), ("{APPDATA}", h / "AppData" / "Roaming"),
                         ("{LOCALAPPDATA}", h / "AppData" / "Local")):
        if tpl.startswith(key):
            var = {"{XDG_DATA}": "XDG_DATA_HOME", "{APPDATA}": "APPDATA", "{LOCALAPPDATA}": "LOCALAPPDATA"}[key]
            base = Path(env[var]) if env.get(var) and "PAM_AGENT_HOME" not in env else default
            return base / tpl[len(key) + 1:]
    return h / tpl


def _mac_path_alias(path: str) -> str:
    """macOS 的 NSFileManager 会把 /tmp、/var 规范化为 /private/tmp、/private/var；归属比较时两边按同一前缀看"""
    for base in ("/private/tmp", "/private/var"):
        if path == base or path.startswith(base + "/"):
            return path[len("/private"):]
    return path


def roots(src: Source, plat: str | None = None, h: Path | None = None, env: dict[str, str] | None = None) -> list[Path]:
    """这一条在这台机器上的根目录（SQLite 条目是库文件本身）；环境变量覆盖时只用覆盖值，
    但 DSH 例外：Mac / Windows 客户端同时扫描 DSH_HOME/sessions 与 ~/.dsh/sessions，服务端根目录保持同样并集去重"""
    env = dict(os.environ) if env is None else env
    h = h or home()
    over: list[Path] = []
    if "PAM_AGENT_HOME" not in env:
        over = [Path(env[var]) / sub if sub else Path(env[var]) for var, sub in src.env if env.get(var)]
        if over and src.id != "dsh":
            return list(dict.fromkeys(over))
    tpls = src.win if (plat or platform()) == "win" else src.mac
    out = [p for t in tpls if (p := _expand(t, h, env)) is not None]
    if over:
        out.extend(over)
    return list(dict.fromkeys(out))


def owner(path: str, plat: str | None = None, h: Path | None = None) -> Source | None:
    """这个文件归哪一条（遗忘 / 删除只认扫描会产出的路径）"""
    norm = str(PurePath(path)).replace("\\", "/")
    if "/../" in norm or "\x00" in norm:
        return None
    mac = (plat or platform()) == "mac"
    if mac:
        norm = _mac_path_alias(norm)
    for src in SOURCES:
        for r in roots(src, plat, h):
            base = str(r).replace("\\", "/")
            if mac:
                base = _mac_path_alias(base)
            if src.fmt == "sqlite" and norm == base:
                return src
            if src.fmt != "sqlite" and norm.startswith(base.rstrip("/") + "/") and src.accepts(norm, include_subagents=src.include_subagents):
                return src
    return None
