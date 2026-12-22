# 配置表：可配置的地址与口令变量的机器可读清单（data/config_table.json）和由它生成的东西。
# docs/config-table.md（人看的表）、打包进安装包的默认配置文件 familiar.env、测试里的「各端默认值都一样」都以它为准。
# 命令行（在 core/ 下 uv run python -m pam.conf.config_table …）：
#   md                    打印 docs/config-table.md 的内容；--write 写进文件
#   env [--from FILE]     打印默认配置文件内容：全部变量按默认值写成注释；--from 指向的构建配置文件（profiles/out/<档>.env 这样的）里写了的变量取消注释并校验。打包脚本用它生成安装包里的 familiar.env
#   get NAME [--from FILE] 打印一个变量现在的值（构建配置文件里写了就用，没写默认值）；构建脚本取地址用
#   check                 对照：docs/config-table.md 是不是最新、清单自身是否自洽
from __future__ import annotations

import json
import re
import os
import sys
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from ..base import respath

DATA = respath.pkg_file("data", "config_table.json")
DOC = respath.repo_root() / "docs" / "config-table.md"
KINDS = ("origin", "url", "urls", "token", "text", "choice", "int", "seconds", "bytes", "percent", "bool")
NUMERIC = ("int", "seconds", "bytes", "percent", "bool")  # 运行环境管理步 5 新增：资源上限类（数值、时长、字节、百分比、开关）
_BYTES = re.compile(r"^(\d+(?:\.\d+)?)\s*([KMGT]?)(?:i?B)?$", re.I)
_SECS = re.compile(r"^(\d+(?:\.\d+)?)\s*([smhd]?)$", re.I)
_UNIT_BYTES = {"": 1, "K": 1 << 10, "M": 1 << 20, "G": 1 << 30, "T": 1 << 40}
_UNIT_SECS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
_TRUE, _FALSE = ("1", "true", "yes", "on"), ("0", "false", "no", "off")
_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


@lru_cache(maxsize=1)
def load() -> dict:
    return json.loads(DATA.read_text(encoding="utf-8"))


def all_vars() -> list[dict]:
    return [v for g in load()["groups"] for v in g["vars"]]


def var(name: str) -> dict | None:
    return next((v for v in all_vars() if v["name"] == name), None)


def names() -> list[str]:
    return [v["name"] for v in all_vars()]


def default(name: str, values: dict[str, str] | None = None) -> str:
    """默认值（展开 ${NAME}：取 values 里写了的，没有就是那个变量自己的默认值）。"""
    v = var(name)
    if not v:
        raise KeyError(name)
    vals = values or {}
    return _REF.sub(lambda m: (vals.get(m.group(1)) or default(m.group(1), vals)).rstrip("/"), str(v.get("default", ""))).strip()  # 引用的是地址：去掉末尾的 /，免得拼出 //


def resolve(name: str, values: dict[str, str] | None = None) -> str:
    """一个变量现在的值：values（某份配置文件里写了的）里有就用（空串按 blank 规则：default = 当没写，empty = 就是空），没写用默认值。"""
    v = var(name)
    if not v:
        raise KeyError(name)
    vals = values or {}
    if name in vals and (vals[name].strip() or v.get("blank") == "empty"):
        return vals[name].strip()
    return default(name, vals)


def validate_value(name: str, value: str) -> str | None:
    """按变量的类型检查一个值，不合格返回原因；空值由调用方按 blank 规则处理。"""
    v = var(name)
    if v is None:
        return f"{name} 不在配置表里"
    value = value.strip()
    if not value:
        return None
    kind = v["kind"]
    if kind in ("origin", "url"):
        return _check_url(value, origin=kind == "origin")
    if kind == "urls":
        for u in re.split(r"[,\s]+", value):
            if u and (err := _check_url(u, origin=False)):
                return err
        return None
    if kind == "token":
        return None if re.fullmatch(r"[A-Za-z0-9._-]+", value) else "只能含字母、数字、. _ -"
    if kind == "choice":
        return None if value in v.get("choices", []) else f"只能是 {' / '.join(v.get('choices', []))}"
    if kind in NUMERIC:
        try:
            n = typed(name, value)
        except ValueError as e:
            return str(e)
        if kind != "bool" and "min" in v and n < v["min"]:
            return f"不能小于 {v['min']}"
        if kind != "bool" and "max" in v and n > v["max"]:
            return f"不能大于 {v['max']}"
    return None


def typed(name: str, value: str):
    """数值类变量（kind 在 NUMERIC 里）的值解析成数：int → int；seconds → float 秒（可带 s/m/h/d）；bytes → int 字节（可带 K/M/G/T，如 2G、512M）；
    percent → int（写 200% 或 200）；bool → True/False（1/0/true/false/yes/no/on/off）。不合格抛 ValueError（说明写法）。空串不在这里处理（由调用方按「没写」处理）。"""
    v = var(name)
    if v is None:
        raise KeyError(name)
    kind, text = v["kind"], str(value).strip()
    if kind == "int":
        if not re.fullmatch(r"-?\d+", text):
            raise ValueError("要写成整数")
        return int(text)
    if kind == "seconds":
        m = _SECS.match(text)
        if not m:
            raise ValueError("要写成秒数，可带 s / m / h / d，如 90、30m、2h")
        return float(m.group(1)) * _UNIT_SECS[m.group(2).lower()]
    if kind == "bytes":
        m = _BYTES.match(text)
        if not m:
            raise ValueError("要写成大小，可带 K / M / G / T，如 512M、2G")
        return int(float(m.group(1)) * _UNIT_BYTES[m.group(2).upper()])
    if kind == "percent":
        m = re.fullmatch(r"(\d+)\s*%?", text)
        if not m:
            raise ValueError("要写成百分比，如 200%")
        return int(m.group(1))
    if kind == "bool":
        t = text.lower()
        if t in _TRUE:
            return True
        if t in _FALSE:
            return False
        raise ValueError("只能是 1 / 0（或 true / false）")
    raise ValueError(f"{name} 不是数值类变量")


def _check_url(value: str, origin: bool) -> str | None:
    u = urlsplit(value)
    loop = (u.hostname or "") in ("localhost", "127.0.0.1", "::1")
    if u.scheme not in ("https", "http") or not u.hostname or (u.scheme == "http" and not loop):
        return "要写成 https://域名"
    if u.username or u.password or u.query or u.fragment:
        return "不能带账号、查询或片段"
    if origin and u.path not in ("", "/"):
        return "只写 https://域名，不带路径"
    return None


def render_env(values: dict[str, str] | None = None) -> str:
    """默认配置文件内容。values 里的变量写成生效的 KEY=值，其余按默认值写成注释。"""
    vals = {k: v for k, v in (values or {}).items() if k in names()}
    out = ["# Familiar 配置：地址与口令的唯一来源。写了就用，没写就用默认值（去掉行首的 # 再改）。改完保存、重启 Familiar 后生效（设置页里有输入框的那几项保存后马上生效）；",
           "# 说明与完整变量表见 docs/config-table.md。这个文件含口令，只给本人读写。", ""]
    for g in load()["groups"]:
        if not g["vars"]:
            continue
        if all(v.get("option") for v in g["vars"]):
            continue
        out.append(f"# —— {g['title']} ——")
        for v in g["vars"]:
            if v.get("option"):
                continue  # 构建选项不进 familiar.env
            out.append(f"# {v['meaning']}")
            if v["name"] in vals:
                out.append(f"{v['name']}={vals[v['name']].strip()}")
            else:
                d = str(v.get("default", ""))
                out.append(f"# {v['name']}={d}")
        out.append("")
    return "\n".join(out).rstrip("\n") + "\n"


def _cell(s: str) -> str:
    return s.replace("|", "\\|").replace("\n", " ")


def render_md() -> str:
    t = load()
    modes, readers = t["modes"], t["readers"]
    md = ["# 配置表", "",
          "<!-- 由 core/src/pam/data/config_table.json 生成：uv run python -m pam.conf.config_table md --write；test_config_table.py 核对它是最新的。别手改。 -->", "",
          t["intro"], "",
          "## 怎么用", "",
          "- **一个文件，没有优先级。** 运行时读 `<数据目录>/familiar.env`（`.env` 格式，一行一个 `KEY=值`，`#` 开头是注释）：写了就用，没写就用下表的默认值。"
          "进程环境变量不是地址或口令的来源，没有「谁覆盖谁」。",
          "- **改完不用重装。** 本机服务每次连接都重新读，改完保存即可；Mac / Windows 应用下次启动读到。设置 › 设备 › 高级里的「自建连接地址」（网页）改的就是这个文件里的 `PAM_RELAY_URL`。",
          "- **打包注入就是生成这个文件的默认内容。** 官方发布时从私有覆盖层里的构建配置文件（不入库）取值，打包脚本把它写进安装包里的 `familiar.env`；"
          "第一次启动数据目录里还没有时拷过去，之后只读数据目录里这份。Android、网页没法改文件，用的是构建时写进去的值。",
          "- **安装时的输入也是改这个文件。** `npx @yoliyoli/familiar install` / `install_core.sh` 的命令行参数（如连接地址的那一个）和 `PAM_*` 环境变量只是这一次安装的输入：装的时候写进 `familiar.env`，之后只读文件。",
          "- **默认值里的 `${NAME}`** 指另一个变量现在的值：只改了 `PAM_SITE_URL`，没写的 `PAM_DIST_URL` 等跟着变。", ""]
    md += ["读取方式：", ""] + [f"- **{'运行时' if k == 'run' else '构建时'}**：{v}" for k, v in modes.items()] + [""]
    for g in t["groups"]:
        md += [f"## {g['title']}", ""]
        if g.get("intro"):
            md += [g["intro"], ""]
        if not g["vars"]:
            md += ["（空）", ""]
            continue
        md += ["| 变量 | 含义 | 默认值 | 谁读 | 在哪个文件里改 |", "|---|---|---|---|---|"]
        for v in g["vars"]:
            who = "、".join(readers[r]["label"] for r in v["readers"])
            run = [r for r in v["readers"] if readers[r]["mode"] == "run"]
            build = [r for r in v["readers"] if readers[r]["mode"] == "build"]
            where = []
            if v.get("option"):
                where.append(f"构建时的同名环境变量 `{v['name']}`（不读文件）")
            elif run:
                where.append("`<数据目录>/familiar.env`（" + "、".join(readers[r]["label"] for r in run) + "）")
            if build and not v.get("option"):
                where.append("构建时的构建配置文件（" + "、".join(readers[r]["label"] for r in build) + "）")
            d = "（无默认值，由配置档 / 覆盖层 / 环境注入）" if v.get("inject") else "（无，发布时注入）" if v.get("secret") and not v.get("default") else (f"`{v['default']}`" + ("（公开的历史口令）" if v.get("public_default") else "") if v.get("default") else "（空）")
            note = f" {v['note']}" if v.get("note") else ""
            md.append(f"| `{v['name']}` | {_cell(v['meaning'] + note)} | {_cell(d)} | {_cell(who)} | {_cell('；'.join(where))} |")
        md.append("")
    md += ["## 附录：没有进表的变量", "",
           "下面是全仓里出现过的其他环境变量，分清了为什么不进表（不是用户要改的地址或口令）。`test_config_table.py` 会扫描全仓的 `PAM_*` / `HA_*` / `FAMILIAR_*` 名字，"
           "任何一个既不在表里也不在这里就报错，所以新增变量必须先归类。", ""]
    for g in t["internal"]:
        md += [f"### {g['title']}", "", g["why"], ""]
        items = [f"`{n}`" for n in g.get("names", [])] + [f"`{p}*`" for p in g.get("prefixes", [])]
        md += [("、".join(items) if items else "（见说明）"), ""]
    return "\n".join(md).rstrip("\n") + "\n"


def problems() -> list[str]:
    t, errs, seen = load(), [], set()
    for g in t["groups"]:
        for v in g["vars"]:
            n = v["name"]
            if n in seen:
                errs.append(f"{n} 重复")
            seen.add(n)
            if v.get("kind") not in KINDS:
                errs.append(f"{n} 的 kind {v.get('kind')!r} 不认识")
            if not v.get("meaning") or not v.get("readers"):
                errs.append(f"{n} 缺含义或谁读")
            if bad := [r for r in v.get("readers", []) if r not in t["readers"]]:
                errs.append(f"{n} 的读取方 {bad} 不在 readers 里")
            if v.get("inject") and v.get("default"):
                errs.append(f"{n} 是注入型（inject），不能有默认值")
            if v.get("secret") and v.get("default") and not v.get("public_default"):
                errs.append(f"{n} 是口令，不能有默认值写在仓库里")
            for ref in _REF.findall(str(v.get("default", ""))):
                if ref not in names():
                    errs.append(f"{n} 的默认值引用了不存在的 {ref}")
            if v.get("default") and "${" not in v["default"] and (e := validate_value(n, v["default"])):
                errs.append(f"{n} 的默认值不合格：{e}")
    appendix_seen: set[str] = set()
    for g in t["internal"]:
        for n in g.get("names", []):
            if n in names():
                errs.append(f"{n} 既在表里又在附录")
            if n in appendix_seen:
                errs.append(f"{n} 在附录里重复")
            appendix_seen.add(n)
    return errs


def build_env_file(repo: Path | None = None) -> Path | None:
    """构建配置文件（打包用，不入库）：FAMILIAR_ENV_FILE 指定的 > $FAMILIAR_OVERLAY_DIR/secrets/familiar.env（私有覆盖层）> profiles/out/<FAMILIAR_PROFILE，默认 open>.env（配置档编译产物）；都没有 = None（全用默认值）。
    规则同 scripts/lib/build_env.sh、scripts/lib/build_env.mjs、android/app/build.gradle.kts。"""
    repo = repo or respath.repo_root()
    overlay = os.environ.get("FAMILIAR_OVERLAY_DIR")
    for f in (os.environ.get("FAMILIAR_ENV_FILE"), Path(overlay) / "secrets/familiar.env" if overlay else None,
              repo / "profiles/out" / f"{os.environ.get('FAMILIAR_PROFILE', 'open')}.env"):
        if f and Path(f).is_file():
            return Path(f)
    return None


def build_get(name: str, repo: Path | None = None) -> str:
    """构建脚本取某个变量现在的值：构建配置文件里写了就用，没写用默认值；写的值不合格直接抛 ValueError（不悄悄改用默认）。"""
    if var(name) is None:
        raise ValueError(f"{name} 不在配置表里")
    f = build_env_file(repo)
    vals = parse_env_file(f.read_text(encoding="utf-8")) if f else {}
    if name in vals and (e := validate_value(name, vals[name])):
        raise ValueError(f"{name}：{e}")
    return resolve(name, vals)


def parse_env_file(text: str) -> dict[str, str]:
    from .familiar_env import parse

    return parse(text)


def main(argv: list[str] | None = None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    cmd = a[0] if a else ""
    if cmd == "md":
        text = render_md()
        if "--write" in a:
            DOC.write_text(text, encoding="utf-8")
            print(f"已写 {DOC}")
        else:
            sys.stdout.write(text)
        return 0
    if cmd == "env":
        vals: dict[str, str] = {}
        if "--from" in a:
            f = Path(a[a.index("--from") + 1]).expanduser()
            if f.is_file():
                vals = parse_env_file(f.read_text(encoding="utf-8"))
        unknown = [k for k in vals if k not in names()]
        if unknown:
            print(f"构建配置文件里有不在配置表里的变量：{', '.join(unknown)}", file=sys.stderr)
            return 2
        bad = [f"{k}：{e}" for k, v in vals.items() if (e := validate_value(k, v))]
        if bad:
            print("构建配置文件里的值不合格：\n  " + "\n  ".join(bad), file=sys.stderr)
            return 2
        sys.stdout.write(render_env(vals))
        return 0
    if cmd == "get":  # get NAME [--from FILE]：构建脚本取某个变量现在的值（构建配置文件里写了就用，没写默认值）
        if len(a) < 2 or var(a[1]) is None:
            print(f"{a[1] if len(a) > 1 else ''} 不在配置表里", file=sys.stderr)
            return 2
        vals = {}
        if "--from" in a:
            f = Path(a[a.index("--from") + 1]).expanduser()
            if f.is_file():
                vals = parse_env_file(f.read_text(encoding="utf-8"))
        if a[1] in vals and (e := validate_value(a[1], vals[a[1]])):
            print(f"{a[1]}：{e}", file=sys.stderr)
            return 2
        sys.stdout.write(resolve(a[1], vals))
        return 0
    if cmd == "check":
        errs = problems()
        if not DOC.is_file() or DOC.read_text(encoding="utf-8") != render_md():
            errs.append("docs/config-table.md 不是最新：uv run python -m pam.conf.config_table md --write")
        for e in errs:
            print(e, file=sys.stderr)
        print("一致" if not errs else f"{len(errs)} 处问题")
        return 1 if errs else 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
