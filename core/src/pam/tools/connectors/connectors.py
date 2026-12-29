# 本地连接器框架（逆向 H7）：workspace/connectors/<id>/{connector.yaml, CONNECTOR.md, bin/<cli>}。
# 连接器 = 文档 + 可执行 CLI，agent 先读 CONNECTOR.md 再用 pam.exec 跑 bin/ 下的命令；内置的邮箱、日历另有 mail / calendar 工具直接读写（mail_tool.py、calendar_tool.py）。
# 凭据只放数据目录下的 connectors.toml（工作区外，pam.read 读不到），CLI 经环境变量 PAM_CONNECTORS_CONFIG 找到它；密码只从 password_file 读，从不打印。
# exec 沙箱里读不到凭据（也不放进去）：沙箱里的连接器命令经回环交给 Core，由 Core 在沙箱外代为运行（connector_proxy.py）；
# 内置的跑包内种子，自建的跑用户在设置里确认过哈希的那份（pin / program）。设置页检查（check）走同一套。
# 用法：app.connectors.list(); app.connectors.search("邮件"); app.connectors.prompt_list(); app.connectors.env()
# 设置 > 服务（settings-connectors）：public() 给界面的形状；status ∈ connected / disconnected / not_configured；
# 断开存在 DB kv connector.disconnected:<id>（不写 connectors.toml、不写工作区）；check() 跑 CLI status，带超时。
# 服务卡片市场（D9/D10）：search_cards() 是清单里 kind=search_provider 的那几张（联网搜索），configure() 是统一的「填完测试再保存」：
# 搜索卡的探活过了才经 familiar_env.update 写 familiar.env（0600，里面是地址与 Key），随即清掉这个后端的冷却态，
# 一次填卡就喂饱聊天 web_search / 今日动态 / 配图 / Research / Goals；API Key 型的 MCP 卡写 <数据目录>/secrets/mcp_<id>.key（0600），
# mcp_servers.toml 里只放 `password_file:<那个文件>`（见 mcp_catalog.block）。
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
import time
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from ...base import respath, toolfail, yamlish
from ...conf import familiar_env
from ...guard import subproc
from ...mem.memory import query_terms
from ...base.seeding import score, seed_tree, sha256

if TYPE_CHECKING:
    from ...app import App
    from ...store.workspace import Workspace
    from ...conf.config import Config
    from ...store.db import DB

CONFIG_TEMPLATE = """\
# 连接器凭据配置（只给 workspace/connectors/*/bin 下的 CLI 读；不要把密码写在这里，写进 password_file 指向的文件，权限 600）
# [imap_mail]
# host = "imap.example.com"
# port = 993
# username = "me@example.com"
# password_file = "~/.pam/secrets/imap.pass"
# # 发信（mail 工具的 send / reply / forward）；不写时 smtp_host 按 host 把 imap. 换成 smtp.，端口 465，账号密码同上
# # smtp_host = "smtp.example.com"
# # smtp_port = 465            # 465 = SSL；587 = STARTTLS
# # smtp_username = "me@example.com"
# # smtp_password_file = "~/.pam/secrets/smtp.pass"
# # from_name = "我的名字"
# # drafts_folder = "Drafts"   # 不写时按服务器标的 \\Drafts / \\Sent 找
# # sent_folder = "Sent"
#
# [caldav_calendar]
# url = "https://caldav.example.com/dav/calendars/me/"
# username = "me@example.com"
# password_file = "~/.pam/secrets/caldav.pass"
# calendar = ""   # 留空 = url 本身就是一个日历集合
"""

CHECK_TIMEOUT_S = 15  # 详情页实时检查连接的超时
DISCONNECTED_KEY = "connector.disconnected:"
PIN_KEY = "connector.pin:"  # 自建连接器程序的哈希（用户在设置里连接 / 检查时记）：{"bins": {相对路径: sha256}, "read_commands": [...]}
PROGRAM_MAX = 5_000_000
OUT_MAX = 1_000_000
ERR_TAIL = 2000
CHECK_STATUSES = ("connected", "not_configured", "reauth_required", "unreachable", "error")
SECRETS_DIR = "secrets"
ENV_MODE = 0o600  # familiar.env 里有地址和口令：只给这份文件的主人读
LOCAL_SCRIPT = "local_script"  # managed_by：联网搜索已被本机脚本接管（PAM_SEARCH_SCRIPT），卡片只读


class Connectors:
    DIR = "connectors"

    def __init__(self, app: "App", db: "DB", cfg: "Config", ws: "Workspace"):
        self.app = app
        self.db = db
        self.cfg = cfg
        self.ws = ws
        self._disconnected: set[str] = set()
        self._config_cache: tuple[tuple, dict] | None = None

    @property
    def root(self) -> Path:
        return self.ws.root / self.DIR

    @property
    def config_path(self) -> Path:
        return self.cfg.data_dir / "connectors.toml"

    def init(self) -> list[str]:
        if not self.config_path.exists():
            self.config_path.write_text(CONFIG_TEMPLATE, encoding="utf-8")
            self.config_path.chmod(0o600)
        # 内置连接器随部署替换（同 skills 的种子哈希升级）；审计发布的连接器不在种子里，不受影响
        out = seed_tree("connectors", self.root, upgrade=True)
        if out and self.ws.has_git():
            self.ws.commit(f"connectors: seed {', '.join(out)}").result()
        return out

    def config(self) -> dict:
        p = self.config_path
        try:
            st = p.stat()
        except OSError:
            return {}
        key = (str(p), st.st_mtime_ns, st.st_size)
        if self._config_cache is not None and self._config_cache[0] == key:
            return self._config_cache[1]
        try:
            data = tomllib.loads(p.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            data = {}
        self._config_cache = (key, data)
        return data

    def configured(self, cid: str, keys: list[str] | None = None) -> bool:
        """只看配置是否填了（不联网）：config_keys 每项有值，password_file 指向的文件存在（不读内容）。真实连通性由 CLI 的 status 查。"""
        sec = self.config().get(cid)
        if not isinstance(sec, dict):
            return False
        for k in keys or ["username", "password_file"]:
            if not sec.get(k):
                return False
        pf = sec.get("password_file")
        if not pf:
            return True
        p = Path(str(pf)).expanduser()
        try:
            return p.is_file() and p.stat().st_size > 0  # 空文件也算没填（CLI 读到空密码会判 not_configured）
        except OSError:
            return False

    def disconnected_ids(self) -> set[str]:
        rows = self.db.all("SELECT key FROM kv WHERE key LIKE ?", (DISCONNECTED_KEY + "%",))
        return {r["key"][len(DISCONNECTED_KEY):] for r in rows}

    # ---------- 沙箱外跑连接器程序（Core 代调与设置页检查共用） ----------
    @staticmethod
    def seed_bin(c: dict, b: str) -> Path | None:
        """内置连接器（包内有同名种子）的同名 CLI：回包内种子那份的路径；其余回 None。"""
        name = b.rsplit("/", 1)[-1]
        if b != f"{Connectors.DIR}/{c['dir']}/bin/{c['dir']}" or name != c["dir"]:
            return None
        p = respath.pkg_file("seeds", "connectors", name, "bin", name)
        return p if p.is_file() else None

    @staticmethod
    def seed_read_commands(cid: str) -> list[str]:
        meta = yamlish.load_file(respath.pkg_file("seeds", "connectors", cid, "connector.yaml")) or {}
        return [str(x) for x in meta.get("read_commands") or []]

    def pin(self, c: dict) -> None:
        """记下自建连接器各程序文件现在的哈希和 connector.yaml 的 read_commands（用户在设置里连接 / 检查时调）；内置的跑包内种子，不记。"""
        bins = {}
        for b in c["bins"]:
            if self.seed_bin(c, b):
                continue
            try:
                data = (self.ws.root / b).read_bytes()
            except OSError:
                continue
            if len(data) <= PROGRAM_MAX:
                bins[b] = hashlib.sha256(data).hexdigest()
        if bins:
            self.db.kv_set(PIN_KEY + c["id"], json.dumps({"bins": bins, "read_commands": c["read_commands"], "at": time.time()}))

    def program(self, c: dict, b: str) -> tuple[Path | None, list[str], str]:
        """Core 在沙箱外要跑的那个文件和只读子命令表：(路径, read_commands, 拒绝原因)。
        内置：包内种子 + 种子 yaml 的 read_commands。自建：工作区文件读一次、算哈希，和设置里记的（或 connectors.toml 里 program_sha256）
        对上才把这份字节写进数据目录的私有副本再跑（工作区里模型改得了；跑的是哈希过的那份，不是工作区原文件）。"""
        seed = self.seed_bin(c, b)
        if seed:
            return seed, self.seed_read_commands(c["dir"]), ""
        try:
            data = (self.ws.root / b).read_bytes()
        except OSError:
            return None, [], "服务程序不存在"
        if len(data) > PROGRAM_MAX:
            return None, [], "服务程序太大"
        sha = hashlib.sha256(data).hexdigest()
        try:
            pin = json.loads(self.db.kv_get(PIN_KEY + c["id"]) or "{}")
        except ValueError:
            pin = {}
        sec = self.config().get(c["id"])
        sec = sec if isinstance(sec, dict) else {}
        if (pin.get("bins") or {}).get(b) == sha:
            reads = [str(x) for x in pin.get("read_commands") or []]
        elif str(sec.get("program_sha256") or "").lower() == sha:
            reads = [str(x) for x in sec.get("read_commands") or []]
        else:
            return None, [], (f"「{c['name']}」的程序和用户在设置里确认过的不一样（或还没确认过），Familiar 不代为运行。"
                              f"请用户在「{self.entry()}」里打开它点检查连接，确认后再试")
        d = self.cfg.data_dir / "connector_bin" / sha[:32]
        p = d / b.rsplit("/", 1)[-1]
        if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != sha:
            d.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = d / f".{p.name}.{os.getpid()}.tmp"
            tmp.write_bytes(data)
            tmp.chmod(0o700)
            os.replace(tmp, p)
        return p, reads, ""

    @staticmethod
    def launch_argv(p: Path) -> list[str]:
        """Python 写的（shebang 或紧跟的 sh/python 双用行里有 python）用 Core 自己的解释器起：系统 python3 可能太旧（没有 tomllib）；其余直接执行。"""
        try:
            with open(p, "rb") as f:
                head = f.readline(200) + f.readline(200)
        except OSError:
            head = b""
        return [sys.executable, str(p)] if head.startswith(b"#!") and b"python" in head.lower() else [str(p)]

    def secret_values(self, cid: str) -> list[str]:
        sec = self.config().get(cid)
        out = []
        for k, v in (sec.items() if isinstance(sec, dict) else ()):
            if k.endswith("password_file") and v:
                try:
                    s = Path(str(v)).expanduser().read_text(encoding="utf-8").strip()
                except (OSError, UnicodeDecodeError):
                    continue
                if s:
                    out.append(s)
        return out

    async def run_program(self, c: dict, p: Path, argv: list[str], timeout_s: float) -> dict:
        """沙箱外以 argv 方式（不经 shell）跑连接器程序：回 {exit_code, stdout, stderr?}，密码原值已遮；超时回 exit_code=None。"""
        env = {"PATH": os.pathsep.join([os.path.dirname(sys.executable), os.environ.get("PATH", "/usr/bin:/bin")]),
               "HOME": os.environ.get("HOME", str(Path.home())), "LANG": "C.UTF-8", **self.env(), "PAM_CONNECTOR_DIRECT": "1"}
        if (self.cfg.data_dir / "connector_bin") in p.parents:  # 自建程序（跑的是哈希过的私有副本）只拿到它自己那一段配置（T-009）
            env["PAM_CONNECTORS_CONFIG"] = str(self.own_config(c["id"]))
        try:
            rc, out, err, _ = await subproc.run([*self.launch_argv(p), *argv], timeout_s, cwd=str(self.cfg.data_dir), env=env,
                                                 stderr=asyncio.subprocess.PIPE, output_cap=OUT_MAX)  # 超时 / 被取消整组结束
        except OSError as e:
            return {"exit_code": None, "stdout": "", "stderr": f"服务启动失败：{type(e).__name__}"}
        except asyncio.TimeoutError:
            return {"exit_code": None, "stdout": "", "stderr": f"服务超过 {timeout_s:.0f}s 没有返回"}
        stdout, stderr = out[:OUT_MAX].decode("utf-8", "replace"), err.decode("utf-8", "replace")[-ERR_TAIL:]
        for raw in self.secret_values(c["id"]):
            for s in {raw, json.dumps(raw)[1:-1], json.dumps(raw, ensure_ascii=False)[1:-1]}:
                stdout, stderr = stdout.replace(s, "***"), stderr.replace(s, "***")
        return {"exit_code": rc, "stdout": stdout, **({"stderr": stderr} if stderr else {})}

    def own_config(self, cid: str) -> Path:
        """只含 [cid] 一段的配置副本（数据目录 connector_cfg/<cid>.toml，0600）：自建程序在沙箱外跑，拿不到别的账号的密码文件路径。"""
        sec = self.config().get(cid)
        d = self.cfg.data_dir / "connector_cfg"
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        p = d / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', cid)}.toml"
        tmp = d / f".{p.name}.{os.getpid()}.tmp"
        # 一段平铺的键值：字符串 / 数字 / 布尔 / 数组按 JSON 写法就是合法 TOML；嵌套表这类连接器用不到，跳过
        def flat(v) -> bool:
            return isinstance(v, (str, int, float)) or isinstance(v, list) and all(isinstance(x, (str, int, float)) for x in v)
        lines = [f"[{json.dumps(cid)}]"] + [f"{json.dumps(str(k))} = {json.dumps(v, ensure_ascii=False)}"
                                            for k, v in (sec.items() if isinstance(sec, dict) else ()) if flat(v)]
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tmp.chmod(0o600)
        os.replace(tmp, p)
        return p

    def env(self) -> dict:
        return {"PAM_CONNECTORS_CONFIG": str(self.config_path), "PAM_PYTHON": sys.executable,
                "PAM_CONNECTORS_DISCONNECTED": ",".join(sorted(self.disconnected_ids()))}

    def _load(self, d: Path) -> dict | None:
        from ..mcp import mcp_catalog

        y, md = d / "connector.yaml", d / "CONNECTOR.md"
        if not y.exists() or not md.exists():
            return None
        meta = yamlish.load_file(y)  # 坏 yaml 只跳过这一个连接器，不拖垮整张列表
        if meta is None:
            return None
        cid = str(meta.get("id") or d.name)
        si = meta.get("skill_improvement") if isinstance(meta.get("skill_improvement"), dict) else {}
        # 和目录同名的 CLI 排第一（check 先试它），其余按名字
        bins = sorted((f"{self.DIR}/{d.name}/bin/{p.name}" for p in (d / "bin").iterdir() if p.is_file()),
                      key=lambda b: (b.rsplit("/", 1)[-1] != d.name, b)) if (d / "bin").exists() else []
        require_auth = bool(meta.get("require_auth", True))
        keys = [str(k) for k in meta.get("config_keys") or []] or None
        configured = self.configured(cid, keys) or not require_auth
        en = self.cfg.language == "en"
        visible = mcp_catalog.visible_text
        title = visible(str(meta.get("title") or cid))
        description = visible(str(meta.get("description") or ""))
        try:
            order = int(meta.get("order"))
        except (TypeError, ValueError):
            order = 1_000_000
        if not configured:
            state = "not_configured"
        elif cid in self._disconnected:
            state = "disconnected"
        else:
            state = "connected"
        return {"id": cid, "dir": d.name, "title": title, "description": description,
                "name": visible(str((meta.get("title_en") if en else None) or title)),
                "summary": visible(str((meta.get("summary_en") if en else meta.get("summary")) or description)),
                "icon": str(meta.get("icon") or "connector"), "order": order, "state": state,
                "aliases": [visible(str(a)) for a in meta.get("aliases") or []], "include_in_prompt": bool(meta.get("include_in_prompt", False)),
                "require_auth": require_auth, "learned": bool(si.get("managed")), "status": str(si.get("status") or "active"),
                "read_commands": [str(x) for x in meta.get("read_commands") or []], "module": str(meta.get("module") or ""),
                "setup": visible(str((meta.get("setup_en") if en else meta.get("setup")) or "")),
                "path": f"{self.DIR}/{d.name}/CONNECTOR.md", "bins": bins, "configured": configured, "revision": sha256(md),
                "body": md.read_text(encoding="utf-8")}

    def list(self) -> list[dict]:
        if not self.root.exists():
            return []
        self._disconnected = self.disconnected_ids()
        out = [c for d in sorted(self.root.iterdir()) if d.is_dir() and not d.name.startswith((".", "_")) for c in [self._load(d)] if c]
        out.sort(key=lambda c: (c["order"], c["name"]))
        return [c for c in out if c["status"] != "retired"]

    def module_off(self, c: dict) -> str | None:
        """连接器归的功能模块（connector.yaml 的 module，内置邮箱 / 日历归 accounts）关着时返回模块名，否则 None。"""
        mods = self.app.modules
        m = c.get("module")
        return mods.specs[m].name_zh if m and m in mods.specs and not mods.enabled(m) else None

    def visible(self, *, explain: bool = False) -> list[dict] | tuple[list[dict], "toolfail.Fail | None"]:
        """服务页、提示词、搜索看到的：所属模块关着的不列（T-107）。
        explain=True 时多回一个「为什么是空」（why_empty）：列表空不等于「你没有连接器」，也不等于「你没配置」——
        模块关着（module_off / module_hidden，用户可能打不开）、真没有、查询词不匹配是三件事，调用方要分得清（R4）。"""
        rows = [c for c in self.list() if not self.module_off(c)]
        return (rows, None if rows else self.why_empty()) if explain else rows

    def why_empty(self, query: str = "") -> "toolfail.Fail":
        """搜索 / 列表为空的原因（结构，不是文案）：模块关着 ＞ 一个连接器都没有 ＞ 有但查询不匹配。
        返回里带 kind 与 subject，调用方据此决定要不要说「去设置里连一下」（只有 not_configured 才轮到那句）。"""
        rows = self.list()
        if not rows:
            return toolfail.make(toolfail.Kind.FAILED, tool="connector_search", detail="这台机器上没有任何连接器文档")
        if not [c for c in rows if not self.module_off(c)]:  # 全被模块挡住：真因是功能没开 / 没开放，不是「你没配置」
            mid = next((str(c.get("module") or "") for c in rows if c.get("module") in self.app.modules.specs), "")
            spec = self.app.modules.specs.get(mid)
            name = self.app.modules.display_name(mid) if spec is not None else ""
            hidden = bool(getattr(spec, "hidden", False))
            return toolfail.make(toolfail.Kind.MODULE_HIDDEN if hidden else toolfail.Kind.MODULE_OFF, tool="connector_search",
                                 subject=name, module=mid, detail=f"「{name}」功能已关闭" if name else "相关功能已关闭")
        return toolfail.make(toolfail.Kind.FAILED, tool="connector_search", retryable=True,
                             detail=f"没有匹配「{query}」的连接器" if query else "没有匹配的连接器")

    def public(self, c: dict) -> dict:
        """给界面的形状：不含路径、命令行、给模型的 description。没设置好、模块开着且写了 setup 的带一句「在哪配置」。"""
        from ..mcp import mcp_catalog

        out = {"id": c["id"], "name": mcp_catalog.visible_text(c["name"]), "summary": mcp_catalog.visible_text(c["summary"]),
               "icon": c["icon"], "status": c["state"], "aliases": c["aliases"]}
        if c.get("setup") and c["state"] == "not_configured":
            out["setup"] = mcp_catalog.visible_text(c["setup"]).replace("{config_path}", str(self.config_path))
        return out

    def _need(self, cid: str) -> dict:
        c = self.get(cid)
        if c is None:
            raise KeyError("没有这个服务")
        return c

    def get_mcp(self, cid: str) -> dict | None:
        """按 mcp:{server_id} 找 MCP server 条目；返回 public 形状或 None。"""
        if not cid.startswith("mcp:"):
            return None
        return next((s for s in self.mcp_servers() if s["id"] == cid), None)

    def connect(self, cid: str) -> dict:
        c = self._need(cid)
        if c["state"] == "not_configured":
            from ...base.rpc_base import RpcError
            raise RpcError("not_configured", "这个服务还没设置好")
        self.db.kv_set(DISCONNECTED_KEY + c["id"], None)
        self.pin(c)
        return self._need(cid)

    def disconnect(self, cid: str) -> dict:
        c = self._need(cid)
        self.db.kv_set(DISCONNECTED_KEY + c["id"], "1")
        return self._need(cid)

    async def check(self, c: dict, timeout_s: float = CHECK_TIMEOUT_S, pin: bool = False) -> dict:
        """依次试这个连接器的 CLI 的 status，第一个给出合法 status 的为准（不走 procs.run：不转后台、不 commit）。
        所有 CLI 共用 timeout_s；只取 status 和 account。pin=True（用户在设置里点检查）先记下自建程序现在的哈希；
        没记过 / 对不上的自建程序不跑。"""
        if pin:
            self.pin(c)
        deadline = time.monotonic() + timeout_s
        unconfirmed = False
        for b in c["bins"]:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            if not self.program(c, b)[0] and not self.seed_bin(c, b) and (self.ws.root / b).is_file():
                unconfirmed = True  # 自建程序没确认过或改过：只看状态时不放行，等用户点「检查连接」（T-009）
                continue
            d = await self._status(c, b, left)
            if d is None:
                continue
            r = {"status": d["status"]}
            if d["status"] == "connected" and d.get("account"):
                r["account"] = str(d["account"])
            return r
        if unconfirmed:  # 自建程序没被用户确认过 / 确认后又改过：只看状态不跑，等用户点「检查连接」（T-009）
            return {"status": "unconfirmed", **toolfail.result(toolfail.make(
                toolfail.Kind.UNAVAILABLE, tool="connector.check", subject=c["name"],
                detail=f"「{c['name']}」的自建程序还没被用户确认过（或改过了）；请用户到「{self.entry()}」里点一次「检查连接」"))}
        return {"status": "error", **toolfail.result(toolfail.make(
            toolfail.Kind.FAILED, tool="connector.check", subject=c["name"],
            detail=f"「{c['name']}」的命令行没有给出状态（没装、报错或没连上）"))}

    async def _status(self, c: dict, b: str, timeout_s: float) -> dict | None:
        p = self.program(c, b)[0]
        if not p:
            return None
        r = await self.run_program(c, p, ["status"], timeout_s)
        try:
            d = json.loads(r["stdout"].strip().splitlines()[-1])
        except (ValueError, IndexError):
            return None
        return d if isinstance(d, dict) and d.get("status") in CHECK_STATUSES else None

    def blocked(self, command: str, cwd_rel: str = ".") -> str | None:
        """命令要跑已断开、或所属模块关着的连接器的 CLI 时返回它的 id（pam.exec 据此拒绝）。
        只拦 bin/ 下的命令：读 CONNECTOR.md、connector.yaml 不拦；目录名按整段匹配，imap_mail 不会误伤 imap_mail_work。"""
        off = self.disconnected_ids()
        dirs = {c["dir"]: c["id"] for c in self.list() if c["id"] in off or self.module_off(c)}
        if not dirs:
            return None
        norm = os.path.normpath(cwd_rel or ".")
        for d, cid in dirs.items():
            home = f"{self.DIR}/{d}"
            # 路径段边界：前面是开头、空白、引号、=、/ 或 (；后面紧跟 /bin/ 或 /bin 结尾
            pats = [rf"(?:^|[\s'\"=/(]){re.escape(home)}/bin(?:/|[\s'\";)|&]|$)"]
            if norm == self.DIR:
                pats.append(rf"(?:^|[\s'\"=(]|\./){re.escape(d)}/bin(?:/|[\s'\";)|&]|$)")
            elif norm == home:
                pats.append(r"(?:^|[\s'\"=(]|\./)bin(?:/|[\s'\";)|&]|$)")
            elif norm == f"{home}/bin" or norm.startswith(f"{home}/bin/"):
                return cid
            if any(re.search(p, command) for p in pats):
                return cid
        return None

    def get(self, cid: str) -> dict | None:
        return next((c for c in self.list() if c["id"] == cid or c["dir"] == cid), None)

    def search(self, query: str, top_k: int = 5) -> list[dict]:
        terms = query_terms(query)
        hits = []
        for c in self.visible():
            sc = score(terms, [c["id"].replace("_", " "), c["title"], c["description"], *c["aliases"]], c["body"])
            if sc > 0:
                hits.append((sc, c))
        hits.sort(key=lambda x: x[0], reverse=True)
        conn = {"connected": "configured", "disconnected": "disconnected", "not_configured": "not_configured"}
        return [{"id": c["id"], "name": c["name"], "title": c["title"], "description": c["description"], "path": c["path"], "bins": c["bins"],
                 "connected": conn[c["state"]], "score": sc} for sc, c in hits[:top_k]]

    def entry(self) -> str:
        """界面上服务页的入口名，按 Core 语言给（global 渠道是英文界面）"""
        return "Settings > Services" if self.cfg.language == "en" else "设置 > 服务"

    def display_name(self, cid: str) -> str:
        c = self.get(cid)
        return c["name"] if c else cid

    def prompt_list(self) -> str:
        rows = [c for c in self.visible() if c["include_in_prompt"]]
        tail = {"connected": "", "not_configured": "（还没设置好）", "disconnected": "（用户已在设置里断开，不要使用）"}
        body = "\n".join(f"- {c['id']}（{c['path']}）：{c['description']}；对用户叫「{c['name']}」{tail[c['state']]}" for c in rows)
        if not body:
            return "（暂无）"
        return body + (f"\n对用户只说服务的叫法，不说 id 和路径；设置入口在界面上叫「{self.entry()}」。"
                       "\nexec 里读不到连接器的凭据：自带连接器照 CONNECTOR.md 直接跑 bin 下的命令，自己写的连接器用 `pam-connector <id> <子命令> …`，都由 Familiar 代为运行。")

    # ---------- 服务卡片市场：联网搜索那几张（D9） ----------
    def _lang(self) -> str:
        return "en" if getattr(self.cfg, "language", "zh") == "en" else "zh"

    def search_entry(self, cid: str) -> dict | None:
        """清单里 kind=search_provider 的那一项；不是搜索卡回 None。"""
        from ..mcp import mcp_catalog

        e = mcp_catalog.get(self.cfg.data_dir, cid)
        return e if e is not None and e.get("kind") == "search_provider" else None

    def _takeover(self, e: dict) -> bool:
        """联网搜索已经被本机脚本接管（familiar.env 的 PAM_SEARCH_SCRIPT / config.toml [search] script）：Grok 那张卡只读。"""
        return e.get("backend") == "grok" and getattr(self.cfg, "search_script", None) is not None

    def search_card(self, e: dict) -> dict:
        """一张搜索卡给界面的形状：填哪几项、去哪拿 Key、现在填好了没、能不能改。
        状态口径与 CLI 连接器一致（connected / not_configured）：能起出后端就是 connected，本机脚本接管也算。"""
        from ..mcp import mcp_catalog
        from ..web import backend as web

        lang, backend = self._lang(), str(e["backend"])
        takeover = self._takeover(e)
        ready = takeover or web.provider_status(self.cfg, backend)[1].startswith("ready")  # 与 pam doctor 同一份口径
        filled = [f["key"] for f in e.get("fields") or [] if (familiar_env.explicit(f["key"], self.cfg.data_dir) or "").strip()]
        card = {"id": e["id"], "name": mcp_catalog.pick(e, "name", lang), "summary": mcp_catalog.pick(e, "summary", lang),
                "icon": str(e.get("icon") or "search"), "status": "connected" if ready else "not_configured",
                "aliases": list(e["aliases"]), "kind": "search_provider", "category": e["category"], "auth": e["auth"],
                "fields": mcp_catalog.field_specs(e), "key_guide": mcp_catalog.key_guide(e), "filled": filled,
                # 卡片上能做什么：填不了（本机脚本接管）就不给表单；填好的可以断开（把写进 familiar.env 的那几行删掉，回到默认）
                "capabilities": {"configure": not takeover, "test": True, "disconnect": ready and not takeover}}
        if takeover:
            card["managed_by"] = LOCAL_SCRIPT
        return card

    def search_cards(self) -> list[dict]:
        """清单里所有的搜索卡（联网搜索 / 出行查价 / 抓取与效率里的第一组）。"""
        from ..mcp import mcp_catalog

        return [self.search_card(e) for e in mcp_catalog.entries(self.cfg.data_dir) if e.get("kind") == "search_provider"]

    def _card_values(self, e: dict, values) -> dict[str, str]:
        """卡片上声明过的那几个变量才收（不能借这里往 familiar.env 里写别的），必填项不能空。"""
        from ..mcp import mcp_catalog

        if not isinstance(values, dict):
            raise ValueError("values 要写成对象")
        spec = {f["key"]: f for f in e.get("fields") or []}
        out: dict[str, str] = {}
        for k, v in values.items():
            if str(k) not in spec:
                raise ValueError(f"「{mcp_catalog.pick(e, 'name', self._lang())}」上没有 {k} 这一项要填")
            s = "" if v is None else str(v).strip()
            if "\n" in s or "\r" in s:
                raise ValueError(f"{k} 不能换行")
            if s:
                out[str(k)] = s
        missing = [f["key"] for f in e.get("fields") or [] if f["required"] and f["key"] not in out]
        if missing:
            raise ValueError(f"还没填：{'、'.join(missing)}")
        return out

    def _write_env(self, values: dict[str, str | None]) -> None:
        """写 <数据目录>/familiar.env：值 = 写进去，None = 删掉那行（回到配置表默认）。原子写、0600（里面是地址和口令）。"""
        familiar_env.update(self.cfg.data_dir, values)
        os.chmod(familiar_env.path(self.cfg.data_dir), ENV_MODE)

    async def configure_search(self, e: dict, values, test: bool = True) -> dict:
        """搜索卡：先探活，通了才写 familiar.env，写完清掉这个后端的冷却态（刚填的 Key 不用等冷却）。回 {connector, check}。"""
        from ..web import backend as web

        vals = self._card_values(e, values)
        check = await web.probe(self.cfg, str(e["backend"]), vals) if test else {"status": "connected", "detail": "已保存，没有测试"}
        if check["status"] not in ("connected",) and test:
            return {"connector": self.search_card(e), "check": check}  # 没通过就不落盘：别把填错的 Key 写进 familiar.env
        self._write_env(vals)
        web.reset_health(self.cfg, str(e["backend"]))
        return {"connector": self.search_card(e), "check": check}

    def forget_search(self, e: dict) -> dict:
        """断开一张搜索卡：把它的那几行从 familiar.env 删掉（回到配置表默认），冷却态一起清掉。"""
        from ..web import backend as web

        self._write_env({f["key"]: None for f in e.get("fields") or []})
        web.reset_health(self.cfg, str(e["backend"]))
        return self.search_card(e)

    async def probe_search(self, e: dict) -> dict:
        """详情页「检查连接」：用文件里现在的值探一次，不写任何东西。"""
        from ..web import backend as web

        return await web.probe(self.cfg, str(e["backend"]))

    # ---------- 要 Key 的 MCP 服务（D9）：Key 落密钥文件，配置里只放 password_file ----------
    def _secret_path(self, cid: str, key: str, single: bool) -> Path:
        name = f"mcp_{cid}.key" if single else f"mcp_{cid}_{key.lower()}.key"
        return self.cfg.data_dir / SECRETS_DIR / re.sub(r"[^A-Za-z0-9_.-]", "_", name)

    def _write_secret(self, p: Path, value: str) -> None:
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(value + "\n", encoding="utf-8")
        tmp.chmod(ENV_MODE)
        os.replace(tmp, p)

    async def configure_mcp_key(self, e: dict, values) -> dict:
        """API Key 型的 MCP 服务：Key 写 <数据目录>/secrets/mcp_<id>.key（0600），mcp_servers.toml 里只放 password_file 引用，再起服务探活。"""
        from ..mcp import mcp_catalog
        from ...base.rpc_base import RpcError
        from ... import mcp_tools

        vals = self._card_values(e, values)
        data_dir, single = self.cfg.data_dir, len(vals) == 1
        secrets = {}
        for key, value in vals.items():
            p = self._secret_path(e["id"], key, single)
            self._write_secret(p, value)  # Key 本身不进 mcp_servers.toml，也不进出现过的日志
            secrets[key] = f"password_file:{p}"
        current = mcp_catalog.configured(data_dir).get(e["id"])
        try:
            if isinstance(current, dict) and str(current.get("catalog") or ""):
                mcp_catalog.remove_server(data_dir, e["id"])  # 换 Key：先删掉清单写的那一段，再按新密钥文件写回去
            mcp_catalog.add_server(data_dir, e, self._lang(), secrets)
        except (FileExistsError, ValueError) as exc:
            raise RpcError("not_supported", "这个服务已经由你自己配置了，没法从这里改") from exc
        await mcp_tools.stop_mcp_server(self.app, e["id"])
        started = await mcp_tools.start_mcp_server(self.app, e["id"])
        check = {"status": "connected", "detail": "服务已起来"} if started else self._start_failure(e["id"])
        return {"connector": self.get_mcp(f"mcp:{e['id']}") or self._mcp_gone(f"mcp:{e['id']}"), "check": check}

    def _start_failure(self, sid: str) -> dict:
        """起不来时按现有状态词回一句：文本里能看出 401 / Key 被拒就是 reauth_required，其余算 unreachable。"""
        text = "；".join(str(i.get("text") or "") for i in self.app.mcp.issues.get(sid) or []) or "服务没有正常响应"
        rejected = re.search(r"(401|403|unauthori[sz]ed|invalid.{0,12}(api[ _-]?key|token))", text, re.I) is not None
        return {"status": "reauth_required" if rejected else "unreachable", "detail": text[:300]}

    async def configure(self, cid: str, values=None, test: bool = True) -> dict:
        """服务卡片统一的「填完测试再保存」：搜索卡（写 familiar.env）与 API Key 型的 MCP 卡（写密钥文件）都走这里。
        回 {connector, check}，check 与 connectors.get(check=true) 同形（status ∈ connected / not_configured / reauth_required / unreachable）。"""
        from ..mcp import mcp_catalog

        e = mcp_catalog.get(self.cfg.data_dir, cid)
        if e is None:
            raise KeyError(cid)
        if e.get("kind") == "search_provider":
            if self._takeover(e):
                raise ValueError("Web search uses a custom script. Change it on the Agent Computer." if self._lang() == "en"
                                 else "联网搜索使用自定义脚本，请在 Agent Computer 上修改。")
            return await self.configure_search(e, values or {}, test)
        if e.get("auth") != "api_key":
            raise ValueError("This service needs no API key. Select Connect." if self._lang() == "en"
                             else "这个服务无需填写密钥，点「连接」即可。")
        return await self.configure_mcp_key(e, values or {})

    def mcp_servers(self) -> list[dict]:
        """MCP 服务并进连接器列表（与 public() 同形状）：mcp_servers.toml 里配的，加上推荐清单（mcp_catalog）里还没配的。
        还没配的清单项 status=disconnected、capabilities.connect=true：点「连接」才写配置并起服务；
        从清单连上的（配置里带 catalog 键）capabilities.disconnect=true：断开 = 停服务并删掉那一段，回到「可用」；用户自己写的服务两个都是 false。
        每条都带 category / auth / fields / key_guide（卡片市场的分组、认证标签和「去哪拿 Key」），搜索卡（kind=search_provider）排在最后。"""
        from ..mcp import mcp_catalog
        from ..mcp.mcp_client import load_mcp_config

        config_path = self.cfg.data_dir / "mcp_servers.toml"
        servers_config = load_mcp_config(config_path)
        lang = self._lang()
        catalog = {e["id"]: e for e in mcp_catalog.entries(self.cfg.data_dir)}
        issues_of = lambda sid: list(self.app.mcp.issues.get(sid) or [])  # noqa: E731

        # 检查每个 server 的状态（不启动，只看配置和客户端状态）
        out = []
        for server_id, config in servers_config.items():
            if config.get("catalog") in mcp_catalog.BUNDLED_RETIRED:
                continue
            if (catalog.get(str(config.get("catalog") or "")) or {}).get("kind") == "search_provider":
                continue  # 搜索卡不是 MCP 服务（老版本写进去的也跳过），它走 search_cards()
            # 注册表只收录成功取得工具的客户端；还要对端没断（stdio 进程没退出、http 流没关）
            client = self.app.mcp.clients.get(server_id)
            transport = config.get("transport", "stdio")
            active = bool(client and client.alive)
            configured = bool(config.get("command")) if transport == "stdio" else (
                transport in ("http", "sse") and bool(config.get("url")))
            if active:
                status = "connected"
            elif not configured:
                status = "not_configured"
            else:
                status = "disconnected"

            managed = isinstance(config.get("catalog"), str) and bool(config.get("catalog"))
            entry = catalog.get(config["catalog"]) if managed else None
            if entry and entry.get("login"):
                continue  # 内置连接器（飞书）：不是 MCP 服务，不要起进程，按登录状态在下面单列
            # 名字从配置读取，没有就用 server_id；从清单连上的按界面语言取清单里的叫法
            name = mcp_catalog.pick(entry, "name", lang) if entry else mcp_catalog.visible_text(str(config.get("name", server_id.replace("_", " ").title())))
            summary = mcp_catalog.pick(entry, "summary", lang) if entry else mcp_catalog.visible_text(str(config.get("description", f"MCP server: {server_id}")))
            # 要 OAuth 登录的远程服务：登录过没登录过、这次是不是因为没登录才起不来，都在这里告诉界面
            auth = str(config.get("auth") or (entry or {}).get("auth") or "none")
            oauth = auth == "oauth" and str(config.get("transport") or "") in ("http", "sse")
            logged_in = bool(oauth and getattr(self.app, "mcp_oauth", None) and self.app.mcp_oauth.has_tokens(server_id))
            own_issues = issues_of(server_id) + (
                [{"code": "disconnected", "reason": client.error_kind or "handshake", "text": client.error or "连接已断开"}]
                if client is not None and not active and configured else [])
            needs_login = oauth and not logged_in and any(i.get("reason") == "needs_login" or i.get("code") == "needs_login" for i in own_issues)

            out.append({
                "id": f"mcp:{server_id}",
                "name": name,
                "summary": summary,
                # 清单条目带图标就用它（客户端按概念名映射成自己的线性图标，认不出回插头）；用户自己写的服务没有清单项，仍用插头
                "icon": str((entry or {}).get("icon") or "connector"),
                "status": status,
                "aliases": list(entry["aliases"]) if entry else [],
                "kind": "mcp", "category": str((entry or {}).get("category") or "workspace"), "auth": auth,
                # 用户自己写的服务：生命周期由 Core 启停管理，不把 CLI 连接器的开关 / 健康检查能力套上去；从清单连上的可以断开（删这一段）和重连
                # 远程服务另外告诉界面「能不能登录 / 已经登录过 / 这次是不是缺登录」：界面据此把「连接」换成「登录」
                "capabilities": {"connect": managed and configured and not active, "disconnect": managed, "check": False,
                                 "login": oauth and not active, "logout": oauth and logged_in},
                "fields": mcp_catalog.field_specs(entry) if entry else [], "key_guide": mcp_catalog.key_guide(entry),
                # 远程 OAuth 服务的 MCP 地址：端上从它开始做授权发现（受保护资源元数据 → 授权服务器 → 注册 → 浏览器），Core 不参与
                **({"url": str(config.get("url") or "")} if oauth else {}),
                "logged_in": logged_in,
                # 起不来的原因、规范化后撞名没加载的工具（T-127）：连着也照样列出，不再「工具丢了还显示已连接」
                "issues": own_issues,
                **({"needs_login": True} if needs_login else {}),
            })

        # 内置连接器有自己的登录流程，不算「已经配成 MCP 服务」，配置里残留的那一段也不该让它消失
        taken = {server_id for server_id, config in servers_config.items()
                 if not (catalog.get(str(config.get("catalog") or "")) or {}).get("login")}
        for cid, entry in catalog.items():  # 推荐清单里还没配的：列在「可用」里
            if cid in taken or entry.get("kind") != "mcp":
                continue
            native = str(entry.get("login") or "")
            if native:  # 内置连接器（飞书）：官方 SDK 直连，点一次连接、浏览器里确认，令牌由 Core 保管
                from .lark_auth import LarkStore
                connected = LarkStore(self.cfg.data_dir).connected()
                out.append({"id": f"mcp:{cid}", "name": mcp_catalog.pick(entry, "name", lang),
                            "summary": mcp_catalog.pick(entry, "summary", lang),
                            "icon": str(entry.get("icon") or "connector"), "status": "connected" if connected else "disconnected",
                            "aliases": list(entry["aliases"]),
                            "kind": "mcp", "category": str(entry.get("category") or "workspace"), "auth": "none",
                            "fields": mcp_catalog.field_specs(entry), "key_guide": mcp_catalog.key_guide(entry),
                            "capabilities": {"connect": False, "disconnect": connected, "check": False,
                                             "login": not connected, "logout": connected},
                            "login": native, "logged_in": connected, "issues": []})
                continue
            # 远程服务连上后可能要用 OAuth 登录：先把「登录」能力摆出来，用户点连接 → 起服务 → 401 → 再点登录
            remote_oauth = entry.get("transport") in ("http", "sse") and entry.get("auth") == "oauth"
            # 要 Key 的不给「连接」：卡片上给的是「测试并保存」（connectors.configure），没有 Key 点了也起不来
            needs_key = entry.get("auth") == "api_key"
            out.append({"id": f"mcp:{cid}", "name": mcp_catalog.pick(entry, "name", lang), "summary": mcp_catalog.pick(entry, "summary", lang),
                        "icon": str(entry.get("icon") or "connector"), "status": "disconnected", "aliases": list(entry["aliases"]),
                        "kind": "mcp", "category": str(entry.get("category") or "workspace"),
                        "fields": mcp_catalog.field_specs(entry), "key_guide": mcp_catalog.key_guide(entry),
                        "capabilities": {"connect": not needs_key, "disconnect": False, "check": False,
                                         "login": remote_oauth, "logout": False},
                        "auth": str(entry.get("auth") or "none"), "logged_in": False, "issues": []})

        return out + self.search_cards()  # 联网搜索那一组（搜索卡）排在清单后面，界面上按 category 分组

    async def mcp_connect(self, cid: str) -> dict:
        """连接 MCP 服务：清单里还没配的先写进 mcp_servers.toml，再（重新）起服务、注册工具；起不来的原因在返回的 issues 里（配置留着，再点「连接」重试）。
        用户自己写的服务（没有 catalog 键）不处理，由 RPC 层拒绝。"""
        from ..mcp import mcp_catalog
        from ... import mcp_tools
        from ..mcp.mcp_client import load_mcp_config

        sid = cid.removeprefix("mcp:")
        data_dir = self.cfg.data_dir
        if sid not in load_mcp_config(data_dir / "mcp_servers.toml"):
            entry = mcp_catalog.get(data_dir, sid)
            if entry is None:
                raise KeyError("没有这个服务")
            try:
                await asyncio.to_thread(mcp_catalog.add_server, data_dir, entry, self.cfg.language)
            except (FileExistsError, ValueError) as e:
                from ...base.rpc_base import RpcError
                raise RpcError("not_supported", "这个服务已经由你自己配置了，没法从这里连接") from e
        await mcp_tools.start_mcp_server(self.app, sid)
        return self.get_mcp(cid) or self._mcp_gone(cid)

    async def mcp_disconnect(self, cid: str) -> dict:
        """断开从清单连上的 MCP 服务：停服务、摘工具、删 mcp_servers.toml 里那一段；回到「可用」的样子。"""
        from ..mcp import mcp_catalog
        from ... import mcp_tools

        sid = cid.removeprefix("mcp:")
        await mcp_tools.stop_mcp_server(self.app, sid)
        await asyncio.to_thread(mcp_catalog.remove_server, self.cfg.data_dir, sid)
        return self.get_mcp(cid) or self._mcp_gone(cid)

    @staticmethod
    def _mcp_gone(cid: str) -> dict:
        """断开后清单里也没有这一项了（已被撤掉）：回一个「可用」形状的空壳，让界面刷新状态"""
        sid = cid.removeprefix("mcp:")
        return {"id": cid, "name": sid.replace("_", " ").title(), "summary": "", "icon": "connector", "status": "disconnected", "aliases": [],
                "capabilities": {"connect": False, "disconnect": False, "check": False}, "issues": []}


def services() -> list:
    from ...base.lifecycle import Service

    return [Service("connectors.init", "U15-tool-registry", "recover", "connectors.init", after=("workspace.init",))]
