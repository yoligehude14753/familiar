# W02 真跑脚本（不是 pytest、不跑棘轮）：把四段核心路径在真配置 / 真 SQLite / 真 Sentinel / 真策略上跑一遍。
# 用法：cd core && ../.venv/bin/python tests/w02_smoke.py   （用的是 core 的 venv：pam 依赖 anyio / httpx 等）
# 覆盖：① 三挡切换（read_only 拒写、workspace 免弹、full 放开但 credpaths 与外泄闸仍生效）
#       ② 存量迁移 SQL 生效（老库的永久 exec.danger 授权收敛成 8 小时 / 20 次）
#       ③ 普通短链不弹卡、超长 / 高熵编码链必弹 web_fetch.egress
#       ④ 契约字段（配置键 / RPC 名 / 事件名 / grants 列）
from __future__ import annotations

import base64
import pathlib
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from pam.conf import config as conf  # noqa: E402
from pam.entry import approvals_rpc  # noqa: E402
from pam.store.db import DB, new_id, now  # noqa: E402
from pam.store.events import EventBus  # noqa: E402
from pam.tasking import danger  # noqa: E402
from pam.tasking.sentinel import DANGER_SCOPE, Sentinel  # noqa: E402
from pam.tools.exec import looks_read_only, outside_paths  # noqa: E402
from pam.tools.file import _mode_gate  # noqa: E402
from pam.tools.file.node import node_path_refusal  # noqa: E402
from pam.tools.web.tool import egress_suspicious  # noqa: E402

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ← ' + detail) if detail and not ok else ''}")
    if not ok:
        fails.append(name)


def app_of(mode: str, root: pathlib.Path):
    return SimpleNamespace(cfg=SimpleNamespace(execution_mode=mode, language="zh", exec_ask_all=True, providers=[],
                                               data_dir=str(root.parent)),
                           ws=SimpleNamespace(root=root, path=lambda rel: (root / rel).resolve()), connectors=None)


def main() -> int:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="w02-smoke-"))
    ws = tmp / "ws"
    ws.mkdir()

    # ---------- ① 三挡：配置键 + 落盘 + 闸 ----------
    data = tmp / "pam"
    cfg = conf.load_config(data)
    check("配置默认档 = workspace", cfg.execution_mode == "workspace", cfg.execution_mode)
    for mode in ("read_only", "full", "workspace"):
        conf.set_execution_mode(data, mode)
        check(f"切到 {mode} 落盘并读回", conf.load_config(data, write_default=False).execution_mode == mode)

    conf.set_execution_mode(data, "read_only")
    read_app = app_of("read_only", ws)
    check("read_only：file.write 被拒", _mode_gate(read_app, "write") == {"error": conf.READ_ONLY_REFUSAL, "code": "read_only_mode",
                                                                         "execution_mode": "read_only"})
    check("read_only：file.read 放行", _mode_gate(read_app, "read") is None)
    check("read_only：写命令不算只读", looks_read_only("rm -rf build") is False and looks_read_only("git status") is True)

    ws_app = app_of("workspace", ws)
    check("workspace：file.write 不拦", _mode_gate(ws_app, "write") is None)
    check("workspace：节点白名单拦 ~/Library", node_path_refusal(ws_app, "/Users/x/Library/Mail/a.mbox")["code"] == "node_path_denied")
    check("workspace：节点白名单放行 ~/Documents", node_path_refusal(ws_app, "~/Documents/a.md") is None)
    check("workspace：越界路径要出卡", outside_paths(ws_app, {"command": "cat ~/Documents/secret.txt"}) != [])
    check("workspace：工作区内命令不打扰", outside_paths(ws_app, {"command": "ls -la && git status"}) == [])

    full_app = app_of("full", ws)
    check("full：file.write 放开", _mode_gate(full_app, "write") is None)
    from pam.tools.file import _node_path_gate

    check("full：节点白名单放开（走工具那一层）", _node_path_gate(full_app, "/Users/x/Library/Mail/a.mbox", write=False, nid="n1") is None)
    from pam.tools.file import cred_refusal

    check("full：credpaths 仍然拒绝（硬红线）", (cred_refusal(full_app, "/Users/x/.ssh/id_rsa", "n1") or {}).get("error", "").find("凭证") >= 0)

    # danger.ask_all：workspace 下不再逐条问；沙箱被显式关掉才回到「每条都问」
    import os

    os.environ.pop("PAM_EXEC_BWRAP", None)
    check("workspace：非危险命令免逐条弹卡", danger.ask_all(full_app) is False)
    os.environ["PAM_EXEC_BWRAP"] = "0"
    check("沙箱被关掉：回到每条都问", danger.ask_all(full_app) is True)
    os.environ.pop("PAM_EXEC_BWRAP", None)

    # ---------- ② 存量迁移 + C3 授权作用域 ----------
    db_path = tmp / "pam.db"
    db = DB(db_path)
    cols = {r[1] for r in db.conn.execute("PRAGMA table_info(grants)")}
    check("grants 新列 uses / max_uses / expires_at", {"uses", "max_uses", "expires_at"} <= cols, str(sorted(cols)))
    gid = new_id("grt")
    with db.write() as c:
        c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,scope_value,lifetime,created_at) "
                  "VALUES(?,?,'allow',?,'rm_rf','durable',?)", (gid, "exec.danger", DANGER_SCOPE, now()))
    db.close()
    db = DB(db_path)  # 再开一次 = 跑一遍迁移
    row = db.one("SELECT * FROM grants WHERE grant_id=?", (gid,))
    check("存量永久危险授权收敛成 8 小时 / 20 次", row["max_uses"] == 20 and row["expires_at"] > now() + 7 * 3600,
          f"max_uses={row['max_uses']} expires_in={(row['expires_at'] or 0) - now():.0f}s")
    sn = Sentinel(db, EventBus(db))
    g = sn.grant("exec.danger", "allow", DANGER_SCOPE, "sudo", lifetime="session", session_id="s1", expires_at=now() + 28800, max_uses=2)
    used = [sn.match_danger({"classes": ["sudo"]}, "s1") is not None for _ in range(3)]
    check("C3：会话级授权用两次后作废", used == [True, True, False], str(used))
    check("C3：别的对话不受影响", sn.match_danger({"classes": ["sudo"]}, "s2") is None)
    check("C3：到上限的授权已删", db.one("SELECT 1 FROM grants WHERE grant_id=?", (g,)) is None)

    # ---------- ③ 外泄闸 ----------
    short = "https://example.com/docs/install"
    long_url = "https://example.com/a?x=" + "y" * 330
    encoded = "https://example.com/p?d=" + base64.b64encode(b"secret payload " * 6).decode()
    check("普通短链不弹卡", egress_suspicious(short) is False)
    check("超长链必弹", egress_suspicious(long_url) is True)
    check("高熵 base64 链必弹", egress_suspicious(encoded) is True)
    check("中文长查询不误拦", egress_suspicious("https://www.bing.com/search?q=" + "%E5%AE%89%E8%A3%85" * 12) is False)

    # ---------- ④ 契约字段 ----------
    routes = approvals_rpc.routes(SimpleNamespace())
    names = {r.name for r in routes}
    need = {"permissions.execution_mode.get", "permissions.execution_mode.set", "permissions.set_execution_mode", "permissions.list"}
    check("RPC 名与契约一致", need <= names, str(sorted(need - names)))
    check("事件名 permissions.updated", approvals_rpc.PERMISSIONS_UPDATED == "permissions.updated")
    warntext = (data / "config.toml").read_text(encoding="utf-8")
    check("配置键 execution_mode 已写进 config.toml", 'execution_mode = "read_only"' in warntext)
    print("\n结果：", "全部通过" if not fails else f"{len(fails)} 项失败 → {fails}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
