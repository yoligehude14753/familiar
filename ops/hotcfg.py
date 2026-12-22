#!/usr/bin/env python3
# 干什么：一条命令改服务器组各台 Core 的参数覆盖文件（<PAM_HOME>/design/policies/<领域>.toml），不用发版、不用重启（docs/design/hotcfg.md §3）。
#   写之前：按包内默认值核对领域、键和类型（Core 对类型不对的值一律回落默认，写了等于没写），生成的 TOML 先自己解析一遍；
#   每台先备份（<PAM_HOME>/design/.hotcfg-backup/），先写临时文件再改名；每次改动记日志（谁、何时、改了什么，<PAM_HOME>/design/hotcfg.log）；
#   写完在那台上走回环读 /v1/health.design_overrides（只有本机回环直连才带），核对 Core 读到的正是刚写的那份、并且吃上了。
#   set / unset / rollback 默认只预览（将写到哪几台、这个键改前改后的值、文件差异），加 --apply 才写，同 scripts/release.sh；--dry-run 是旧写法，等于不加 --apply。
# 怎么跑：由 ops/hotcfg.sh 调（它 source ops/ha_env.sh 拿服务器组），不直接跑。
#   ops/hotcfg.sh set <领域> <键> <值> [--apply] [--new-key] [--host 别名,…]      例：ops/hotcfg.sh set goals history.pull false --apply
#   ops/hotcfg.sh unset <领域> <键> [--apply]                                      删掉这个键（回到包内默认）
#   ops/hotcfg.sh get <领域> | list                                                各台现在的覆盖
#   ops/hotcfg.sh diff <领域>                                                      各台最近一次改动前后对比、各台是否一致
#   ops/hotcfg.sh rollback <领域> [--apply]                                        回到最近一次改动之前（再跑一次 = 撤销这次回滚）
#   ops/hotcfg.sh log [条数]                                                       改动日志（第一台的）
#   键用 TOML 的点号写法，含点的键加引号：'text.zh."share.gift_sub"'；值按 TOML 字面量解析（true / 3 / 1.5 / "带引号的字符串"），解析不了的当字符串。
# 需要：Python 3.11+（tomllib）；本机到各台的 ssh 免密（别名来自组配置 HA_SERVERS）；各台有 curl。只读组配置，不打印任何密钥。
from __future__ import annotations

import argparse
import copy
import difflib
import getpass
import hashlib
import json
import math
import os
import re
import shlex
import socket
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = Path(os.environ.get("REPO") or Path(__file__).resolve().parents[1])
PKG = REPO / "core" / "src" / "pam" / "prompts"
REMOTE_HOME = os.environ.get("PAM_REMOTE_HOME") or "~/.pam"
PORT = os.environ.get("PAM_PORT") or "18810"
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15"]
DOMAIN_RE = re.compile(r"^[a-z0-9_]+$")
BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")
HEADER = "# 由 ops/hotcfg.sh 维护：每次改动前的版本在 ../.hotcfg-backup/，日志在 ../hotcfg.log；手写的注释会在下次改动时丢掉。\n"
ABSENT = "__HOTCFG_ABSENT__"


class Stop(Exception):
    """校验不过 / 连不上：不写任何一台，退出码 2。"""


# ---------- 键与值 ----------
def split_key(key: str) -> list[str]:
    """TOML 点号键 → 各段：a.b."c.d" → [a, b, c.d]。"""
    try:
        parsed = tomllib.loads(f"{key} = 0")
    except tomllib.TOMLDecodeError as e:
        raise Stop(f"键写得不对：{key}（{e}）") from None
    parts = []
    node: Any = parsed
    while isinstance(node, dict):
        if len(node) != 1:
            raise Stop(f"键写得不对：{key}")
        k, node = next(iter(node.items()))
        parts.append(k)
    return parts


def parse_value(raw: str) -> Any:
    try:
        return tomllib.loads(f"v = {raw}")["v"]
    except tomllib.TOMLDecodeError:
        return raw  # 不是 TOML 字面量：当字符串


def kind_of(v: Any) -> str:
    if isinstance(v, bool):
        return "布尔"
    if isinstance(v, (int, float)):
        return "数字"
    if isinstance(v, str):
        return "字符串"
    if isinstance(v, list):
        return "数组"
    if isinstance(v, dict):
        return "表"
    return type(v).__name__


def lookup(d: dict, parts: list[str]) -> tuple[bool, Any]:
    node: Any = d
    for p in parts:
        if not isinstance(node, dict) or p not in node:
            return False, None
        node = node[p]
    return True, node


# ---------- TOML 输出（覆盖文件只有标量、数组和表） ----------
def _key(k: str) -> str:
    return k if BARE_KEY.match(k) else json.dumps(k, ensure_ascii=False)


def _val(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            raise Stop("不写 inf / nan")
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        if any(isinstance(x, dict) for x in v):
            raise Stop("覆盖文件里有表数组（[[…]]），hotcfg 不改这种文件，请手改")
        return "[" + ", ".join(_val(x) for x in v) + "]"
    raise Stop(f"不支持的值类型：{type(v).__name__}")


def dump(d: dict) -> str:
    out = [HEADER]

    def table(path: list[str], t: dict) -> None:
        scal = [(k, v) for k, v in t.items() if not isinstance(v, dict)]
        subs = [(k, v) for k, v in t.items() if isinstance(v, dict)]
        if path and (scal or not subs):
            out.append(f"\n[{'.'.join(_key(p) for p in path)}]\n")
        out.extend(f"{_key(k)} = {_val(v)}\n" for k, v in scal)
        for k, v in subs:
            table([*path, k], v)

    table([], d)
    text = "".join(out)
    if tomllib.loads(text) != d:
        raise Stop("生成的 TOML 读回来和要写的不一样，没写")
    return text


def prune(d: dict) -> dict:
    return {k: (prune(v) if isinstance(v, dict) else v) for k, v in d.items() if not (isinstance(v, dict) and not prune(v))}


# ---------- 领域 ----------
def package_policy(domain: str) -> dict:
    if not DOMAIN_RE.match(domain):
        raise Stop(f"领域名只能是小写字母、数字、下划线：{domain}")
    p = PKG / "policies" / f"{domain}.toml"
    if not p.is_file():
        raise Stop(f"包里没有这个领域：policies/{domain}.toml（看 core/src/pam/prompts/policies/）")
    reg = tomllib.loads((PKG / "REGISTRY.toml").read_text(encoding="utf-8"))
    units = [u for u in reg.get("unit", []) if u.get("path") == f"policies/{domain}.toml"]
    if units and units[0].get("editable", True) is False:
        raise Stop(f"{units[0].get('id')} 是 editable = false：Core 不吃这个领域的覆盖文件")
    return tomllib.loads(p.read_text(encoding="utf-8"))


def check_value(pkg: dict, parts: list[str], value: Any, new_key: bool) -> str | None:
    """按包内默认值核对；返回提示（None = 没问题）。类型不对一律拒绝：Core 的 Policy.get 遇到类型不对的值回落默认，写了等于没写。"""
    has, default = lookup(pkg, parts)
    key = ".".join(parts)
    if not has:
        if not new_key:
            raise Stop(f"包内默认值里没有 {key}：多半拼错了。确实是代码会读的新键，加 --new-key")
        return f"注意：{key} 不在包内默认值里，只有代码读它才生效"
    if isinstance(default, dict):
        raise Stop(f"{key} 是一整张表，要改其中的键：{key}.<键>")
    int_slot = isinstance(default, int) and not isinstance(default, bool) and isinstance(value, float)
    if kind_of(default) != kind_of(value) or int_slot:  # 同 design._same_type：小数位置可以给整数，整数位置不能给小数
        raise Stop(f"{key} 的默认值是{kind_of(default)}（{_val(default)}），给的是{kind_of(value)}（{value!r}）：Core 会忽略类型不对的值")
    return None


# ---------- 远端 ----------
def hosts(arg: str | None) -> list[str]:
    if arg:
        out = [h for h in arg.split(",") if h]
    else:
        out = [e.split(":", 1)[-1] for e in (os.environ.get("HA_SERVERS") or "").split() if e]
    if not out:
        raise Stop("没有服务器：组配置（ops/secrets/ha_group.env）里 HA_SERVERS 为空，或用 --host 指定")
    return list(dict.fromkeys(out))


def _home() -> str:
    if not re.fullmatch(r"~?[A-Za-z0-9_./-]*", REMOTE_HOME):
        raise Stop(f"PAM_REMOTE_HOME 只能含字母、数字和 ~ / . _ -：{REMOTE_HOME}")
    return REMOTE_HOME


def ssh(host: str, cmd: str, data: bytes | None = None, timeout: float = 60) -> tuple[int, str, str]:
    try:
        r = subprocess.run(["ssh", *SSH_OPTS, host, cmd], input=data or b"", capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "", "超时"
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def read_override(host: str, domain: str) -> str | None:
    rc, out, err = ssh(host, f'f={_home()}/design/policies/{domain}.toml; if [ -f "$f" ]; then cat "$f"; else echo {ABSENT}; fi')
    if rc != 0:
        raise Stop(f"{host}：连不上或读不了（{err.strip()[:200] or rc}）")
    return None if out.strip() == ABSENT else out


def write_override(host: str, domain: str, text: str | None, stamp: str, logline: str) -> None:
    """备份 → 写临时文件 → 改名（text=None 删掉文件）→ 记日志。"""
    d = f"{_home()}/design"
    swap = 'mv "$f.hotcfg-tmp" "$f"' if text is not None else 'rm -f "$f.hotcfg-tmp" "$f"'
    cmd = (f'set -e; d={d}; f="$d/policies/{domain}.toml"; b="$d/.hotcfg-backup"; mkdir -p "$d/policies" "$b"; '
           f'if [ -f "$f" ]; then cp -p "$f" "$b/{domain}.{stamp}.toml"; else : > "$b/{domain}.{stamp}.absent"; fi; '
           f'cat > "$f.hotcfg-tmp"; {swap}; printf "%s\\n" {shlex.quote(logline)} >> "$d/hotcfg.log"')
    rc, _, err = ssh(host, cmd, (text or "").encode("utf-8"))
    if rc != 0:
        raise RuntimeError(f"{host}：写失败（{err.strip()[:200] or rc}）")


def verify(host: str, domain: str, text: str | None) -> tuple[bool | None, str]:
    """读那台 Core 的 /v1/health.design_overrides：内容指纹对得上、Core 吃上了才算生效。返回 (True 生效 / False 没生效 / None 核对不了, 说明)。"""
    rel = f"policies/{domain}.toml"
    want = hashlib.sha1(text.encode("utf-8")).hexdigest()[:12] if text is not None else None
    rc, out, _ = ssh(host, f"curl -s -m 5 --noproxy '*' http://127.0.0.1:{PORT}/v1/health", timeout=20)  # 只有本机回环直连才带 design_overrides
    if rc != 0 or not out.strip():
        return None, "Core 没在跑（/v1/health 没回），文件已写，启动后生效"
    try:
        h = json.loads(out)
    except ValueError:
        return False, "/v1/health 回的不是 JSON"
    seen = h.get("design_overrides")
    if not isinstance(seen, dict):
        return None, "/v1/health 没有 design_overrides（Core 太旧，或这次请求不算本机直连），没法核对（文件已写）"
    got = seen.get(rel)
    if want is None:
        return (got is None, "已回到包内默认" if got is None else "Core 还看得到这个文件")
    if not got or got.get("sha") != want:
        return False, "Core 读到的不是刚写的这份"
    if not got.get("applied"):
        return False, "Core 读到了但没吃上（看开发者选项 › 覆盖配置里的原因）"
    return True, "已生效"


def who() -> str:
    name = os.environ.get("PAM_HOTCFG_WHO") or ""
    if not name:
        try:
            name = subprocess.run(["git", "-C", str(REPO), "config", "user.name"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip()
        except OSError:
            name = ""
    return f"{name or getpass.getuser()}@{socket.gethostname().split('.')[0]}"


def now_stamp() -> tuple[str, str]:
    t = datetime.now(timezone.utc)
    return t.strftime("%Y%m%dT%H%M%S") + f"-{os.getpid()}", t.strftime("%Y-%m-%dT%H:%M:%SZ")


def local_log(line: str) -> None:
    p = Path(os.environ.get("PAM_HOTCFG_LOG") or Path.home() / ".pam" / "logs" / "hotcfg.log")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def file_diff(host: str, old: str | None, new: str | None) -> str:
    a, b = (old or "").splitlines(keepends=True), (new or "").splitlines(keepends=True)
    return "".join(difflib.unified_diff(a, b, f"{host}（现在）", f"{host}（改后）"))


def shown(found: bool, v: Any, default: tuple[bool, Any]) -> str:
    """一个键在某台上的值：覆盖文件里写了就是那个值，没写就是包内默认值。"""
    if found:
        return _val(v)
    return f"{_val(default[1])}（包内默认）" if default[0] else "（没写，代码默认）"


# ---------- 命令 ----------
Plan = tuple[str | None, str | None, str]  # (现在的内容, 改后的内容, 这个键改前改后的值；rollback 为空)


def apply(domain: str, plans: dict[str, Plan], what: str, write: bool) -> int:
    """先全部算好、校验过，默认只预览（将写到哪几台、改前改后的值、文件差异）；write=True（--apply）才写，写完逐台核对。"""
    changed = {}
    for h, (cur, new, vals) in plans.items():
        d = file_diff(h, cur, new)
        if d:
            changed[h] = (cur, new)
            print(f"== {h}{('：' + vals) if vals else ''}")
            print(d, end="")
        else:
            print(f"== {h}：没有变化")
    if not changed:
        print("各台都已经是这样，没写")
        return 0
    print(f"将写到 {len(changed)} 台：{', '.join(changed)}")
    if not write:
        print("只是预览，没写。确认无误加 --apply 再跑一次")
        return 0
    stamp, iso = now_stamp()
    line = f"{iso} {who()} {what}"
    done, bad = [], 0
    for h, (_, new) in changed.items():
        try:
            write_override(h, domain, new, stamp, line)
        except RuntimeError as e:
            print(e)
            bad += 1
            continue
        done.append(h)
    local_log(f"{line} hosts={','.join(done)}{' FAILED=' + str(bad) if bad else ''}")
    for h in done:
        ok, why = verify(h, domain, changed[h][1])
        print(f"{h}：{why}")
        bad += 1 if ok is False else 0  # 核对不了（没在跑、旧 Core）只提示：文件已写好
    if bad:
        print(f"有 {bad} 台没成功；已写的可以 ops/hotcfg.sh rollback {domain} 撤回")
    return 1 if bad else 0


def cmd_set(a) -> int:
    pkg = package_policy(a.domain)
    parts = split_key(a.key)
    value = parse_value(a.value)
    note = check_value(pkg, parts, value, a.new_key)
    if note:
        print(note)
    plans = {}
    dflt = lookup(pkg, parts)
    for h in hosts(a.host):
        cur = read_override(h, a.domain)
        data = tomllib.loads(cur) if cur else {}
        before = shown(*lookup(data, parts), dflt)
        node = data
        for p in parts[:-1]:
            nxt = node.setdefault(p, {})
            if not isinstance(nxt, dict):
                raise Stop(f"{h}：覆盖文件里 {p} 不是表，没法往下写")
            node = nxt
        node[parts[-1]] = value
        plans[h] = (cur, dump(data), f"{a.key}  {before} → {_val(value)}")
    return apply(a.domain, plans, f"set {a.domain} {a.key} = {_val(value)}", writes(a))


def cmd_unset(a) -> int:
    pkg = package_policy(a.domain)
    parts = split_key(a.key)
    dflt = lookup(pkg, parts)
    plans = {}
    for h in hosts(a.host):
        cur = read_override(h, a.domain)
        data = copy.deepcopy(tomllib.loads(cur)) if cur else {}
        before = shown(*lookup(data, parts), dflt)
        node: Any = data
        for p in parts[:-1]:
            node = node.get(p) if isinstance(node, dict) else None
        if isinstance(node, dict):
            node.pop(parts[-1], None)
        data = prune(data)
        plans[h] = (cur, dump(data) if data else None, f"{a.key}  {before} → {shown(False, None, dflt)}")
    return apply(a.domain, plans, f"unset {a.domain} {a.key}", writes(a))


def _backups(host: str, domain: str) -> list[str]:
    rc, out, err = ssh(host, f'ls -1 {_home()}/design/.hotcfg-backup/ 2>/dev/null || true')
    if rc != 0:
        raise Stop(f"{host}：连不上（{err.strip()[:200] or rc}）")
    names = [n for n in out.split() if re.fullmatch(rf"{domain}\.[0-9T]+-[0-9]+\.(toml|absent)", n)]
    return sorted(names, key=lambda n: n.split(".")[1])


def _backup_text(host: str, name: str) -> str | None:
    if name.endswith(".absent"):
        return None
    rc, out, err = ssh(host, f'cat {_home()}/design/.hotcfg-backup/{name}')
    if rc != 0:
        raise Stop(f"{host}：读不了备份 {name}（{err.strip()[:200] or rc}）")
    return out


def cmd_rollback(a) -> int:
    package_policy(a.domain)
    plans = {}
    for h in hosts(a.host):
        names = _backups(h, a.domain)
        if not names:
            print(f"{h}：没有 {a.domain} 的备份，跳过")
            continue
        old = _backup_text(h, names[-1])
        if old is not None:
            try:
                tomllib.loads(old)
            except tomllib.TOMLDecodeError as e:
                raise Stop(f"{h}：备份 {names[-1]} 解析不了，没回滚（{e}）") from None
        plans[h] = (read_override(h, a.domain), old, f"回到 {names[-1]} 之前")
    if not plans:
        return 0
    return apply(a.domain, plans, f"rollback {a.domain}", writes(a))


def cmd_diff(a) -> int:
    package_policy(a.domain)
    seen: dict[str, str | None] = {}
    for h in hosts(a.host):
        cur = read_override(h, a.domain)
        seen[h] = cur
        names = _backups(h, a.domain)
        if names:
            prev = _backup_text(h, names[-1])
            d = list(difflib.unified_diff((prev or "").splitlines(keepends=True), (cur or "").splitlines(keepends=True),
                                          f"{h}（{names[-1]} 之前）", f"{h}（现在）"))
            print("".join(d) if d else f"{h}：最近一次改动后又改回去了，和改之前一样")
        else:
            print(f"{h}：没有用 hotcfg 改过 {a.domain}")
    if len(set(seen.values())) > 1:
        print("注意：各台的覆盖文件不一样：" + "；".join(f"{h}={'无' if v is None else hashlib.sha1(v.encode()).hexdigest()[:8]}" for h, v in seen.items()))
        return 1
    return 0


def cmd_get(a) -> int:
    package_policy(a.domain)
    for h in hosts(a.host):
        cur = read_override(h, a.domain)
        print(f"== {h}")
        print(cur.rstrip() if cur else "（没有覆盖，全用包内默认值）")
    return 0


def cmd_list(a) -> int:
    for h in hosts(a.host):
        rc, out, err = ssh(h, f'for f in {_home()}/design/policies/*.toml; do [ -f "$f" ] && echo "$(basename "$f" .toml)"; done; true')
        if rc != 0:
            raise Stop(f"{h}：连不上（{err.strip()[:200] or rc}）")
        print(f"{h}：{' '.join(out.split()) or '没有覆盖'}")
    return 0


def cmd_log(a) -> int:
    h = hosts(a.host)[0]
    rc, out, err = ssh(h, f'tail -n {int(a.n)} {_home()}/design/hotcfg.log 2>/dev/null || true')
    if rc != 0:
        raise Stop(f"{h}：连不上（{err.strip()[:200] or rc}）")
    print(out.rstrip() or "还没有改动记录")
    return 0


def writes(a) -> bool:
    """--apply 才写；--dry-run 是旧写法（只预览），两个都给按预览。"""
    return a.apply and not a.dry_run


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ops/hotcfg.sh", description="改服务器组各台 Core 的参数覆盖文件（热生效，不发版）")
    ap.add_argument("--host", help="只改这几台（ssh 别名，逗号分隔）；默认组配置 HA_SERVERS 的全部")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("set")
    s.add_argument("domain"); s.add_argument("key"); s.add_argument("value")
    s.add_argument("--new-key", action="store_true", help="键不在包内默认值里也写")
    u = sub.add_parser("unset")
    u.add_argument("domain"); u.add_argument("key")
    r = sub.add_parser("rollback")
    r.add_argument("domain")
    for p in (s, u, r):  # 默认只预览，同 scripts/release.sh
        p.add_argument("--apply", action="store_true", help="真的写（默认只预览）")
        p.add_argument("--dry-run", action="store_true", help=argparse.SUPPRESS)
    d = sub.add_parser("diff")
    d.add_argument("domain")
    g = sub.add_parser("get")
    g.add_argument("domain")
    ls = sub.add_parser("list")
    lg = sub.add_parser("log")
    lg.add_argument("n", nargs="?", default=20)
    for p in (s, u, r, d, g, ls, lg):  # --host 写在子命令前后都认
        p.add_argument("--host", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    fn = {"set": cmd_set, "unset": cmd_unset, "rollback": cmd_rollback, "diff": cmd_diff, "get": cmd_get, "list": cmd_list, "log": cmd_log}[a.cmd]
    try:
        return fn(a)
    except Stop as e:
        print(f"没改：{e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
