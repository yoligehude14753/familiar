# 给 Claude Code / Codex / Cursor 装「会话结束」hook（Stop / SessionEnd），回调本机 Core 的 /v1/ingest/agent_hook（借 Orca agent-hooks 的做法，自己写）。
# 规则：改之前备份原文件一次（<file>.pre-familiar）；只增删命令里带 MARKER 的条目，别的 hook 原样保留；重复装不重复加（幂等）；
#   卸载 = 删掉我们的条目（原来没有这个文件的，删空后连文件一起删），不覆盖用户在这期间的其他改动；配置不是合法 JSON 就不碰。
# hook 脚本与 endpoint.env（地址 + 令牌）放在 <data_dir>/agent-hooks/，脚本只转发 stdin 的 JSON，2 秒超时，任何失败都 exit 0 不挡 agent。
from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any

from .sources import home

MARKER = "familiar-hook"
BACKUP = ".pre-familiar"
TIMEOUT_S = 5
TARGETS = ("claude", "codex", "cursor")
EVENTS = {"claude": ("Stop", "SessionEnd"), "codex": ("Stop", "SessionEnd"), "cursor": ("stop", "sessionEnd")}

SH = """#!/bin/sh
# Familiar：把这个 agent 的「会话结束」推给本机的 Familiar，Familiar 据此及时读取会话记录。由 Familiar 写入，在 Familiar 设置里关掉会自动移除。
DIR="$(cd "$(dirname "$0")" && pwd)"
[ -f "$DIR/endpoint.env" ] || exit 0
. "$DIR/endpoint.env"
payload="$(cat)"
printf '%s' "$payload" | curl -s --noproxy '*' -m 2 -o /dev/null -X POST -H "Content-Type: application/json" \\
  -H "X-Familiar-Hook-Token: $FAMILIAR_HOOK_TOKEN" --data-binary @- "$FAMILIAR_HOOK_URL?agent=$1&event=$2" >/dev/null 2>&1 &
[ "$1" = cursor ] && printf '{}'
exit 0
"""
PS1 = """param([string]$Agent, [string]$Event)
# Familiar：把这个 agent 的「会话结束」推给本机的 Familiar。由 Familiar 写入，在 Familiar 设置里关掉会自动移除。
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$envFile = Join-Path $dir 'endpoint.env'
if (-not (Test-Path $envFile)) { exit 0 }
$cfg = @{}
Get-Content $envFile | ForEach-Object { if ($_ -match "^(\\w+)='(.*)'$") { $cfg[$Matches[1]] = $Matches[2] } }
$body = [Console]::In.ReadToEnd()
try { Invoke-RestMethod -Uri "$($cfg.FAMILIAR_HOOK_URL)?agent=$Agent&event=$Event" -Method Post -Body $body -ContentType 'application/json' `
  -Headers @{ 'X-Familiar-Hook-Token' = $cfg.FAMILIAR_HOOK_TOKEN } -TimeoutSec 2 | Out-Null } catch {}
if ($Agent -eq 'cursor') { '{}' }
exit 0
"""


def config_path(target: str, h: Path | None = None, env: dict[str, str] | None = None) -> Path:
    h = h or home()
    env = dict(os.environ) if env is None else env
    test = "PAM_AGENT_HOME" in env
    if target == "claude":
        return (Path(env["CLAUDE_CONFIG_DIR"]) if env.get("CLAUDE_CONFIG_DIR") and not test else h / ".claude") / "settings.json"
    if target == "codex":
        return (Path(env["CODEX_HOME"]) if env.get("CODEX_HOME") and not test else h / ".codex") / "hooks.json"
    if target == "cursor":
        return h / ".cursor" / "hooks.json"
    raise KeyError(target)


def present(target: str, h: Path | None = None) -> bool:
    """这个 agent 在这台机器上用过（有它的配置目录）才装"""
    return config_path(target, h).parent.is_dir()


def write_scripts(hook_dir: Path, url: str, token: str) -> None:
    hook_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(hook_dir, 0o700)
    env_file = hook_dir / "endpoint.env"
    env_file.write_text(f"FAMILIAR_HOOK_URL='{url}'\nFAMILIAR_HOOK_TOKEN='{token}'\n", encoding="utf-8")
    os.chmod(env_file, 0o600)
    sh = hook_dir / f"{MARKER}.sh"
    sh.write_text(SH, encoding="utf-8")
    os.chmod(sh, 0o700)
    (hook_dir / f"{MARKER}.ps1").write_text(PS1, encoding="utf-8")


def command(hook_dir: Path, target: str, event: str, plat: str | None = None) -> str:
    if (plat or ("win" if sys.platform == "win32" else "mac")) == "win":
        return f'powershell -NoProfile -ExecutionPolicy Bypass -File "{hook_dir / (MARKER + ".ps1")}" {target} {event}'
    return f"sh {shlex.quote(str(hook_dir / (MARKER + '.sh')))} {target} {event}"


def _load(p: Path) -> dict | None:
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text("utf-8") or "{}")
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _save(p: Path, data: dict) -> None:
    mode = p.stat().st_mode & 0o777 if p.exists() else 0o644
    tmp = p.with_name(p.name + ".familiar-tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, p)


def _ours(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    if MARKER in str(entry.get("command") or ""):
        return True
    return any(isinstance(h, dict) and MARKER in str(h.get("command") or "") for h in entry.get("hooks") or [])


def _entry(target: str, cmd: str) -> dict:
    if target == "cursor":
        return {"command": cmd, "timeout": TIMEOUT_S}
    return {"hooks": [{"type": "command", "command": cmd, "timeout": TIMEOUT_S}]}


def installed(target: str, h: Path | None = None) -> bool:
    data = _load(config_path(target, h))
    hooks = (data or {}).get("hooks")
    return isinstance(hooks, dict) and all(any(_ours(e) for e in hooks.get(ev) or []) for ev in EVENTS[target])


def install(target: str, hook_dir: Path, h: Path | None = None, plat: str | None = None) -> dict:
    """装上（已装就只补缺的事件）；返回 {target, changed, path, backup?, error?}"""
    p = config_path(target, h)
    if not p.parent.is_dir():
        return {"target": target, "changed": False, "path": str(p), "error": "not_installed"}
    data = _load(p)
    if data is None:
        return {"target": target, "changed": False, "path": str(p), "error": "unreadable_config"}
    existed = p.exists()
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        return {"target": target, "changed": False, "path": str(p), "error": "unexpected_hooks_shape"}
    if target == "cursor":
        data.setdefault("version", 1)
    changed = False
    for ev in EVENTS[target]:
        lst = hooks.setdefault(ev, [])
        if not isinstance(lst, list):
            return {"target": target, "changed": False, "path": str(p), "error": "unexpected_hooks_shape"}
        if not any(_ours(e) for e in lst):
            lst.append(_entry(target, command(hook_dir, target, ev, plat)))
            changed = True
    out: dict[str, Any] = {"target": target, "changed": changed, "path": str(p)}
    if changed:
        bak = p.with_name(p.name + BACKUP)
        if existed and not bak.exists():
            bak.write_bytes(p.read_bytes())
            out["backup"] = str(bak)
        elif not existed:
            (p.with_name(p.name + BACKUP + ".absent")).write_text("", encoding="utf-8")  # 记下原来没有这个文件：卸载删空后整份删掉
        _save(p, data)
    return out


def uninstall(target: str, h: Path | None = None) -> dict:
    p = config_path(target, h)
    data = _load(p)
    if not p.exists() or data is None:
        return {"target": target, "changed": False, "path": str(p)}
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return {"target": target, "changed": False, "path": str(p)}
    changed = False
    for ev in list(hooks):
        lst = hooks[ev]
        if isinstance(lst, list) and any(_ours(e) for e in lst):
            hooks[ev] = [e for e in lst if not _ours(e)]
            changed = True
            if not hooks[ev]:
                del hooks[ev]
    if not changed:
        return {"target": target, "changed": False, "path": str(p)}
    absent = p.with_name(p.name + BACKUP + ".absent")
    bak = p.with_name(p.name + BACKUP)
    if absent.exists():
        absent.unlink()
        rest = {k: v for k, v in data.items() if not (k == "hooks" and not v) and not (target == "cursor" and k == "version")}
        if not rest:
            p.unlink()
            return {"target": target, "changed": True, "path": str(p), "removed_file": True}
    if not hooks and bak.exists():  # 原文件本来就没有 hooks 键：按备份的形状还原（不加多余的 "hooks": {}）
        orig = _load(bak) or {}
        if "hooks" not in orig:
            data.pop("hooks", None)
    _save(p, data)
    return {"target": target, "changed": True, "path": str(p)}
