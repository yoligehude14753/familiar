# 部署配置：按节点渲染 providers；保留其他设置，幂等。地址与口令不写 config.toml：--share-relay / --relay-url / --relay-join-token 改写 familiar.env 里的 PAM_SHARE_RELAY_URL / PAM_RELAY_URL / PAM_RELAY_JOIN_TOKEN（配置表 docs/config-table.md）。
# 用法：python -m pam.conf.deploy_config <node_id> [--config PATH] [--egress-proxy URL] [--share-relay URL] [--familiar-env PATH]；不带 --config 只打印 providers。
# --egress-proxy：海外模型服务商的出口代理（组配置 HA_EGRESS_PROXY / HA_EGRESS_PROXY_<node>），写进 [llm] egress_proxy；传空字符串 = 删掉（直连）；不传 = 不动。
# 依赖：标准库。
from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path

from ..base.textnorm import dquote
from . import profile_seed
from .config import DEFAULT_INCLUDE_MACHINE_STATUS, QWEN, STRONG, fresh_toml
from .tomledit import is_header as _is_header, set_table_value as _set_table_value  # 文本改写工具在 tomledit.py（config.py 的新数据目录种子也用它）

HEYI_QWEN_URL = "http://127.0.0.1:18099/v1"    # heyi 本机 Strata，无鉴权
DAHENG_QWEN_URL = "http://127.0.0.1:18099/v1"  # daheng 本机 Strata，无鉴权
DAHENG_TUNNEL_URL = "http://127.0.0.1:18792/v1"  # daheng 上 pam-qwen-tunnel.service 转发到 heyi 18099
# heyi 上 strata-daheng-tunnel.service 转发到 daheng 本机 Strata 18099。heyi 的卡被外部 H3 队列临时占用、
# Strata 被停时，本机路连不上进冷却，请求自动落到这条备用路；本机路延迟最低，恢复后按探测排序自动切回。
HEYI_DAHENG_BACKUP_URL = "http://127.0.0.1:18098/v1"
PEER_TOKEN_FILE = "~/.pam/secrets/model-peer.token"  # 组内各台模型鉴权反代共用的 token（ops/model_peer_tunnels.sh 生成并分发）
# 情况 D「在这台电脑上运行」的独立本机核：没有云端 peer，自己就是唯一主核。
# Mac：macos/scripts/run_core.sh PAM_STANDALONE=1；Windows：windows/src/local-core.ts（壳的健康检查要求 core_id 等于这个名字）；
# Linux：windows/scripts/build_linux.mjs 打包的桌面壳（D3 / BUG-18）同样以 linux-solo 起本机核。
SOLO_NODE = "mac-solo"
SOLO_NODES = (SOLO_NODE, "win-solo", "linux-solo")
SOLO_PORT = 18820


def parse_peer(spec: str) -> dict:
    """`<node_id>=<base_url>` → {"node", "url"}；组配置 HA_MODEL_URL_<node_id> 经 deploy_core.sh 传进来。"""
    node, sep, url = spec.partition("=")
    if not sep or not node or not url.startswith(("http://", "https://")):
        raise ValueError(f"--peer-model 要写成 <node_id>=<http(s)://…/v1>，收到 {spec!r}")
    return {"node": node.strip(), "url": url.strip().rstrip("/")}


def peer_providers(node: str, peers, token_file: str = PEER_TOKEN_FILE) -> list[dict]:
    """组内其他服务器的模型（各自 Strata 前的鉴权反代，经 Cloudflare 内部域名），按组配置顺序；跳过本机。"""
    return [{"name": f"{p['node']}-qwen-peer", "base_url": p["url"], "token_file": token_file, "models": [QWEN]}
            for p in peers if p["node"] != node]


def host_providers(node: str, tunnel_ok: bool = True, peers=(), peer_token_file: str = PEER_TOKEN_FILE) -> tuple[list[dict], list[str]]:
    """返回 (providers, 警告)。云端没有 model-relay，所以 fallback 模型在云端核上没有 provider。
    peers：组内其他服务器的模型地址，排在本机模型之后、旧的 ssh 转发之前。"""
    no_fallback = f"{node} 上没有 model-relay：fallback 模型 {STRONG} 无 provider，Qwen 挂了就没有备用模型"
    remote = peer_providers(node, peers, peer_token_file)
    if node == "heyi":
        return [{"name": "heyi-qwen-local", "base_url": HEYI_QWEN_URL, "token_file": "", "models": [QWEN]}, *remote,
                {"name": "daheng-qwen-backup", "base_url": HEYI_DAHENG_BACKUP_URL, "token_file": "", "models": [QWEN]}], [no_fallback]
    if node == "daheng":
        # daheng 接管当主核时 heyi 多半已经不在了：先用 daheng 本机 Strata（GPU0，daheng 只跑这一个模型），有隧道再把 heyi 当备用
        out = [{"name": "daheng-qwen-local", "base_url": DAHENG_QWEN_URL, "token_file": "", "models": [QWEN]}, *remote]
        if tunnel_ok:
            out.append({"name": "heyi-qwen-tunnel", "base_url": DAHENG_TUNNEL_URL, "token_file": "", "models": [QWEN]})
        return out, [no_fallback]
    if node in SOLO_NODES:
        # 情况 D「在这台电脑上运行」：没有云主机、没有引擎，providers 留空，模型来源由用户在设置里填 API / 兑换口令
        return [], []
    if not node or node.startswith("-"):
        raise ValueError(f"节点名不对：{node!r}")
    # 其他服务器（别的用户自己的服务器组）：本机 127.0.0.1:18099 的 Strata → 组内其他台（HA_MODEL_URL_*）→ 组配置给了 HA_MODEL_TUNNEL_<node> 时的隧道那条
    out = [{"name": "local-qwen", "base_url": DAHENG_QWEN_URL, "token_file": "", "models": [QWEN]}, *remote]
    if tunnel_ok:
        out.append({"name": "upstream-qwen-tunnel", "base_url": DAHENG_TUNNEL_URL, "token_file": "", "models": [QWEN]})
    return out, [no_fallback]


def engine_providers(base_url: str, model: str, kind: str = "engine") -> list[dict]:
    """自有机器探测到的引擎（install_core.sh --detect 的第一个 running）：角色模型名都是 QWEN，引擎里叫别的名字就用 upstream 映射过去。"""
    if not base_url.startswith(("http://", "https://")) or not model:
        raise ValueError(f"引擎地址或模型名不对：{base_url!r} {model!r}")
    p = {"name": f"local-{kind or 'engine'}", "base_url": base_url.rstrip("/"), "token_file": "", "models": [QWEN]}
    if model != QWEN:
        p["upstream"] = {QWEN: model}
    return [p]


def render_providers(providers: list[dict], node: str) -> str:
    head = f"# 由 pam.deploy_config 按节点 {node} 生成（deploy_core.sh 会覆盖本段）\n"
    if not providers:
        return head + "providers = []\n"
    blocks = [f"[[providers]]\nname = {dquote(p['name'])}\nbase_url = {dquote(p['base_url'])}\ntoken_file = {dquote(p['token_file'])}\n"
              f"models = [{', '.join(dquote(m) for m in p['models'])}]\n"
              + (f"upstream = {{ {', '.join(f'{dquote(k)} = {dquote(v)}' for k, v in p['upstream'].items())} }}\n" if p.get("upstream") else "")
              for p in providers]
    return head + "\n".join(blocks)


def replace_providers(text: str, block: str) -> str:
    """删掉所有 [[providers]] 段、顶层 providers = … 与旧的生成注释，把 block 放到首个表头之前（顶层键必须在表之前）。"""
    lines, kept, i = text.splitlines(), [], 0
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("# 由 pam.deploy_config") or s.replace(" ", "").startswith("providers="):
            i += 1
            continue
        if s == "[[providers]]":
            j = i + 1
            while j < len(lines) and not _is_header(lines[j]):
                j += 1
            k = j  # 紧贴下一表头的注释属于下一段，保留
            while k > i + 1 and (lines[k - 1].strip().startswith("#") or not lines[k - 1].strip()):
                k -= 1
            kept.extend(lines[k:j])
            i = j
            continue
        kept.append(lines[i])
        i += 1
    first = next((n for n, ln in enumerate(kept) if _is_header(ln)), len(kept))
    pre = kept[:first]
    while pre and not pre[-1].strip():
        pre.pop()
    rest = kept[first:]
    while rest and not rest[0].strip():
        rest.pop(0)
    out = "\n".join(pre + ([""] if pre else []) + block.rstrip("\n").splitlines() + [""] + rest) + "\n"
    tomllib.loads(out)  # 生成结果必须是合法 TOML，否则抛错、不写文件
    return out


def set_locale(text: str, language: str) -> str:
    """把 [locale] language 设成 zh / en：已有就替换，没有 language 行就插到 [locale] 下，没有 [locale] 就追加；幂等。"""
    if language not in ("zh", "en"):
        raise ValueError(f"locale 只能是 zh 或 en，收到 {language!r}")
    lines = text.rstrip("\n").splitlines()
    line = f'language = "{language}"'
    head = next((i for i, ln in enumerate(lines) if ln.strip() == "[locale]"), None)
    if head is None:
        lines += ["", "[locale]", line]
    else:
        end = next((j for j in range(head + 1, len(lines)) if _is_header(lines[j])), len(lines))
        hit = next((j for j in range(head + 1, end) if lines[j].split("=")[0].strip() == "language"), None)
        if hit is None:
            lines.insert(head + 1, line)
        else:
            lines[hit] = line
    out = "\n".join(lines) + "\n"
    tomllib.loads(out)
    return out


def _urls_arg(flag: str, value: str, *, one: bool = False) -> str:
    """--internet-url / --cn-url / --public-url 的值：空格或逗号分隔的 http(s) 地址，去尾斜杠、去重保序，逗号连起来；格式不对抛 ValueError（不写文件）。"""
    out: list[str] = []
    for u in value.replace(",", " ").split():
        u = u.rstrip("/")
        if not u.startswith(("http://", "https://")) or any(c in u for c in "\"'\\ ") or "@" in u.split("//", 1)[1].split("/", 1)[0]:
            raise ValueError(f"{flag} 要写 http(s):// 开头、不带账号口令的地址，收到 {u!r}")
        if u not in out:
            out.append(u)
    if one and len(out) > 1:
        raise ValueError(f"{flag} 只能写一个地址，收到 {len(out)} 个")
    return ",".join(out)


def set_gateway_urls(text: str, *, internet_url: str | None = None, cn_url: str | None = None,
                     public_url: str | None = None, public_url_kind: str | None = None) -> str:
    """把名册里的入口配置写进 [gateway]（组配置 HA_PUBLIC_URLS / HA_CN_URL 经 deploy_core.sh 传进来，配置的源头在仓库里可生成，不靠手改线上文件）：
    None = 不动；"" = 写成空。cn_url 里的入口同时并进 internet_url（Core 读配置时也会并，这里先并好，老版本 Core 读 internet_url 也能起入口）。幂等。"""
    from .config import KINDS

    if public_url_kind is not None and public_url_kind not in ("", *KINDS):
        raise ValueError(f"--public-url-kind 取 {KINDS}，收到 {public_url_kind!r}")
    cn = None if cn_url is None else _urls_arg("--cn-url", cn_url)
    inet = None if internet_url is None else _urls_arg("--internet-url", internet_url)
    if inet is not None or cn:
        base = inet if inet is not None else str(tomllib.loads(text).get("gateway", {}).get("internet_url", ""))
        inet = ",".join(dict.fromkeys(u for u in [*base.split(","), *(cn or "").split(",")] if u))
    out = text
    for key, val in (("internet_url", inet), ("cn_url", cn),
                     ("public_url", None if public_url is None else _urls_arg("--public-url", public_url, one=True)),
                     ("public_url_kind", public_url_kind)):
        if val is not None:
            out = _set_table_value(out, "gateway", key, val)
    return out


def set_egress(text: str, proxy: str | None) -> str:
    """[llm] egress_proxy：None 不动；"" 删掉这一行（直连）；其他先校验再写。幂等。"""
    if proxy is None:
        return text
    from ..guard.egress import check_proxy

    proxy = check_proxy(proxy, "--egress-proxy")
    if proxy in ("direct", "egress"):
        raise ValueError("--egress-proxy 要写代理地址（如 socks5h://127.0.0.1:18830），空字符串 = 直连")
    if proxy:
        return _set_table_value(text, "llm", "egress_proxy", proxy)
    lines = text.rstrip("\n").splitlines()
    head = next((i for i, ln in enumerate(lines) if ln.strip() == "[llm]"), None)
    if head is None:
        return text
    end = next((j for j in range(head + 1, len(lines)) if _is_header(lines[j])), len(lines))
    lines = [ln for k, ln in enumerate(lines) if not (head < k < end and ln.split("=")[0].strip() == "egress_proxy")]
    out = "\n".join(lines) + "\n"
    tomllib.loads(out)
    return out


def _solo_hosts(text: str) -> list[str]:
    """独立本机核的 [gateway] hosts：127.0.0.1 一定要在，用户自己加的地址（局域网 / tailnet）一个都不丢。
    壳只探 127.0.0.1:<port> 做探活（Solo 档不再传 --host），用户手改 hosts 把回环去掉时本机核会探不通，所以这里「缺就补进第一个」，
    不是整键 if_missing（那样会把用户的局域网地址留在原处、却漏掉回环）。重复的条目收掉，顺序保持。"""
    try:
        raw = tomllib.loads(text).get("gateway", {}).get("hosts")
    except tomllib.TOMLDecodeError:
        raw = None
    rows = [str(h).strip() for h in raw] if isinstance(raw, list) else []
    rows = [h for h in rows if h]
    if "127.0.0.1" not in rows:
        rows = ["127.0.0.1", *rows]
    return list(dict.fromkeys(rows))  # 重复的地址收掉，顺序保持


def render_config(node: str, tunnel_ok: bool = True, existing: str | None = None, language: str | None = None,
                  *, web_dir: str | None = None, port: int = 18810,
                  search_script: str | None = None, egress_proxy: str | None = None,
                  providers: list[dict] | None = None,
                  peers=(), peer_token_file: str = PEER_TOKEN_FILE,
                  probe_timeout_s: float | None = None, gateway_urls: dict | None = None,
                  engine_autosetup: bool | None = None, relay_auto: bool | None = None) -> tuple[str, list[str]]:
    providers, warns = (providers, []) if providers is not None else host_providers(node, tunnel_ok, peers, peer_token_file)
    # None means the file is absent: new data directories get the packaged profile seed. Empty TOML still uses the previous defaults.
    is_new_config = existing is None
    if is_new_config:
        base = fresh_toml()
    else:
        # Validate before provider replacement can discard a malformed block; a missing key keeps the previous default.
        base = _set_table_value(existing, "feed", "include_machine_status", DEFAULT_INCLUDE_MACHINE_STATUS, if_missing=True)
    out = replace_providers(base, render_providers(providers, node))
    if node in SOLO_NODES:
        # 独立本机核：只听回环；没有公网入口、不连中继；web 用 App 打包的前端；[auth] auto_login 对这类核恒为 true（只听回环、只有本机壳能连到它；
        # 新装默认 false 是给「可能被局域网 / 公网触达」的 Core 的，Q10）：新写的配置显式写 true，已有配置只在缺键时补 true（缺键本来就读成 true，补上只是写明）
        # hosts 只补回环、不整键覆写（_solo_hosts）：用户自己加过的局域网 / tailnet 地址保留，127.0.0.1 缺了就补上——
        # 壳不再传 --host、只探 127.0.0.1:<port>，回环不在监听列表里本机核就探不通。
        # 同 Wi-Fi 直连由 lan_auto 负责：动态探测本机 RFC1918 地址并监听（entry/lan_listener.py），仍然绝不监听 0.0.0.0 / ::
        out = _set_table_value(out, "gateway", "hosts", _solo_hosts(out))
        for table, key, value, missing in [
            ("gateway", "port", port, False),
            ("gateway", "lan_auto", True, not is_new_config),
            ("gateway", "core_id", node, False),
            ("gateway", "public_url", f"http://127.0.0.1:{port}", False),
            ("gateway", "internet_url", "", False),
            ("gateway", "relay_url", "", False),
            ("modules", "desk_hybrid", False, True),
            ("auth", "auto_login", True, not is_new_config),
        ]:
            out = _set_table_value(out, table, key, value, if_missing=missing)
        if web_dir:
            out = _set_table_value(out, "gateway", "web_dir", web_dir)
    out = set_egress(out, egress_proxy)
    if gateway_urls:
        out = set_gateway_urls(out, **gateway_urls)
    if engine_autosetup is not None:
        out = _set_table_value(out, "engines", "autosetup", engine_autosetup)
    if relay_auto is not None:
        out = _set_table_value(out, "gateway", "relay_auto", relay_auto)
    if probe_timeout_s is not None:  # 跨服务器的模型路经 Cloudflare 时单次探测要 1–3 s，默认 2 s 会把它误判成不通
        out = _set_table_value(out, "net", "probe_timeout_s", probe_timeout_s)
    return (set_locale(out, language) if language else out), warns


def render_familiar_env(existing: str | None, *, share_relay: str | None = None, relay_url: str | None = None,
                    relay_join_token: str | None = None) -> str:
    """改写 familiar.env 文本：给了的变量写成 KEY=值（share_relay 取第一个地址、去尾斜杠），没给的不动；值按配置表校验。"""
    from . import config_table, familiar_env

    want = {"PAM_SHARE_RELAY_URL": share_relay.split()[0].rstrip("/") if share_relay and share_relay.split() else None,
            "PAM_RELAY_URL": (relay_url or "").strip().rstrip("/") or None, "PAM_RELAY_JOIN_TOKEN": (relay_join_token or "").strip() or None}
    for k, v in want.items():
        if v and (err := config_table.validate_value(k, v)):
            raise ValueError(f"{k}：{err}")
    vals = {k: v for k, v in want.items() if v}
    base = existing if existing and existing.strip() else config_table.render_env()
    return familiar_env.update_text(base, vals) if vals else base


def _flag(v: str | None) -> bool | None:
    return None if v is None else v == "true"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m pam.conf.deploy_config")
    ap.add_argument("node", help="node_id：heyi / daheng 有云主机预设，mac-solo / win-solo / linux-solo 是独立本机核，其他 = 本机 Strata（+ 模型隧道）")
    ap.add_argument("--tunnel", choices=["yes", "no"], default="no",
                    help="这台的模型隧道（pam-qwen-tunnel，127.0.0.1:18792）是否可用；默认 no（O07：没有隧道，内部部署由 deploy_core.sh 显式传 --tunnel yes/no）")
    ap.add_argument("--no-tunnel", action="store_true", default=False,
                    help="等同于 --tunnel no；安装脚本可直接用此 flag 或 PAM_NO_TUNNEL=1 环境变量")
    ap.add_argument("--locale", choices=["zh", "en"], help="本实例的语言版本（cn=zh，global=en）；省略则不改 [locale]")
    ap.add_argument("--config", help="要改写的 config.toml；省略则只打印 providers 段")
    ap.add_argument("--web-dir", help="Mac 打包的前端静态目录")
    ap.add_argument("--port", type=int, default=18810)
    ap.add_argument("--search-script", help="Mac 的 grok-public-web-search 脚本路径")
    ap.add_argument("--egress-proxy", help="海外模型来源的出口代理（http:// / socks5h://），写进 [llm] egress_proxy；空字符串 = 删掉；省略 = 不动")
    ap.add_argument("--familiar-env", help="要改写的 familiar.env；省略则放在 --config 同一个目录里")
    ap.add_argument("--share-relay", help="共享算力通道地址（组配置 HA_SHARE_RELAY_URL，空格分隔取第一个）；写进 familiar.env 的 PAM_SHARE_RELAY_URL，空 = 不改")
    ap.add_argument("--relay-url", help="连接服务（中继）地址（https）；写进 familiar.env 的 PAM_RELAY_URL，空 = 不改")
    ap.add_argument("--relay-join-token", help="连接服务 /join 的登记口令；写进 familiar.env 的 PAM_RELAY_JOIN_TOKEN，空 = 不改")
    ap.add_argument("--engine-url", help="通用节点：用这个本机引擎（OpenAI 风格的 /v1 地址）替代默认的 18099 Strata")
    ap.add_argument("--engine-model", help="--engine-url 里的真实模型名；和默认角色模型名不同时写 upstream 映射")
    ap.add_argument("--engine-kind", default="engine", help="引擎类型（strata / vllm / ollama …），只用于 provider 名")
    ap.add_argument("--no-engine", action="store_true", help="通用节点：不写任何 provider（providers = []），留给用户在设置里加")
    ap.add_argument("--peer-model", action="append", default=[], metavar="NODE=URL",
                    help="组内其他服务器的模型地址（可重复，按优先级）；来自组配置 HA_MODEL_URL_<node_id>")
    ap.add_argument("--peer-token-file", default=PEER_TOKEN_FILE, help="访问组内模型反代的 token 文件（本机路径）")
    ap.add_argument("--probe-timeout", type=float, help="写入 [net] probe_timeout_s；省略则不改")
    ap.add_argument("--internet-url", help="[gateway] internet_url：https 公网入口（组配置 HA_PUBLIC_URLS，空格或逗号分隔，按这个顺序）；空字符串 = 清空；省略 = 不动")
    ap.add_argument("--cn-url", help="[gateway] cn_url：国内入口（组配置 HA_CN_URL，如 http://<云主机公网IP>:28810）；同时并进 internet_url；空字符串 = 清空；省略 = 不动")
    ap.add_argument("--engine-autosetup", choices=["true", "false"], help="[engines] autosetup：本机 / 局域网引擎的自动发现与登记（含 models.autosetup）；省略 = 不动")
    ap.add_argument("--relay-auto", choices=["true", "false"], help="[gateway] relay_auto：启动后自动登记并连上推荐中继；省略 = 不动")
    ap.add_argument("--public-url", help="[gateway] public_url：名册第一条（局域网地址，组配置 HA_PUBLIC_URL_<node>）；空字符串 = 清空；省略 = 不动")
    ap.add_argument("--public-url-kind", help="[gateway] public_url_kind（lan / tailscale / public …）；省略 = 不动")
    a = ap.parse_args(argv)
    try:
        peers = [parse_peer(x) for x in a.peer_model]
    except ValueError as e:
        ap.error(str(e))
    override = None
    if a.engine_url or a.no_engine:
        if a.node in ("heyi", "daheng"):
            ap.error("--engine-url / --no-engine 只用于通用节点")
        if a.engine_url and a.no_engine:
            ap.error("--engine-url 和 --no-engine 只能选一个")
        override = [] if a.no_engine else engine_providers(a.engine_url, a.engine_model or QWEN, a.engine_kind)
    # PAM_NO_TUNNEL=1 或 --no-tunnel 或 --tunnel no 均使通用分支不加 upstream-qwen-tunnel
    tunnel_ok = a.tunnel == "yes" and not a.no_tunnel and os.environ.get("PAM_NO_TUNNEL") != "1"
    providers, warns = (override, []) if override is not None else host_providers(a.node, tunnel_ok, peers, a.peer_token_file)
    gw = {k: v for k, v in (("internet_url", a.internet_url), ("cn_url", a.cn_url), ("public_url", a.public_url), ("public_url_kind", a.public_url_kind)) if v is not None}
    if gw:
        try:
            set_gateway_urls("", **gw)  # 先校验参数，格式不对在动文件之前就报错
        except ValueError as e:
            ap.error(str(e))
    if a.config:
        path = Path(a.config).expanduser()
        try:
            old = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            old = None
        new, _ = render_config(a.node, tunnel_ok, old, a.locale, web_dir=a.web_dir,
                               port=a.port, search_script=a.search_script, egress_proxy=a.egress_proxy,
                               providers=override, peers=peers, peer_token_file=a.peer_token_file, probe_timeout_s=a.probe_timeout, gateway_urls=gw,
                               engine_autosetup=_flag(a.engine_autosetup), relay_auto=_flag(a.relay_auto))
        if new != old:
            profile_seed.write_config(path, new, new=old is None)
        if a.share_relay or a.relay_url or a.relay_join_token:
            ep = Path(a.familiar_env).expanduser() if a.familiar_env else path.parent / "familiar.env"
            try:
                old_env = ep.read_text(encoding="utf-8") if ep.exists() else ""
                new_env = render_familiar_env(old_env, share_relay=a.share_relay, relay_url=a.relay_url, relay_join_token=a.relay_join_token)
            except ValueError as e:
                ap.error(str(e))
            if new_env != old_env:
                from .familiar_env import write_file

                write_file(ep, new_env)
        eg = "" if a.egress_proxy is None else f" / egress={a.egress_proxy or 'direct'}"
        print(f"# {path}：providers{' / locale=' + a.locale if a.locale else ''}{eg} {'已更新' if new != old else '无变化'}")
    else:
        sys.stdout.write(render_providers(providers, a.node))
    for w in warns:
        print(f"警告：{w}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
