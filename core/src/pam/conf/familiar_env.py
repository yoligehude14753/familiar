# familiar.env：地址与口令的唯一来源（配置表 docs/config-table.md，机器可读清单 data/config_table.json）。
# 一个 .env 格式的文件 <数据目录>/familiar.env：写了就用，没写就用配置表里的默认值；没有「谁覆盖谁」——进程环境变量不再是地址的来源。
# 格式：每行 KEY=VALUE；# 开头是注释（模板里把默认值写成注释，取消注释再改就生效）；两端成对的引号会去掉；同一个 KEY 写了多行取最后一行。值可以是空（= 明确写成空）。
# 默认值里的 ${NAME} 引用别的变量（取那个变量现在的值）：改了 PAM_SITE_URL，没写的 PAM_DIST_URL 默认值跟着变。
# 安装包默认配置：打包时 ops 脚本生成一份放在 Core 目录旁的 <core>/familiar.env（构建注入 = 生成这份文件的默认内容），第一次启动数据目录里还没有时拷过去（seed）；之后只读数据目录里这份。
# 用法：familiar_env.get("PAM_RELAY_URL", data_dir)；familiar_env.explicit(key, data_dir) 看文件里有没有写；familiar_env.update(data_dir, {KEY: 值 | None}) 改写（None = 删掉这行，回到默认）；familiar_env.seed(data_dir)；迁移入口在文件下方（早先版本放在 kv / config.toml 里的地址与口令迁一次）。
from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from ..base import respath
from . import config_table

log = logging.getLogger("pam.familiar_env")
NAME = "familiar.env"
_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")
_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def default_data_dir() -> Path:
    """没传数据目录时：PAM_HOME（定位用，见配置表附录）或 ~/.pam。"""
    return Path(os.environ.get("PAM_HOME") or "~/.pam").expanduser().resolve()


def path(data_dir: str | os.PathLike | None = None) -> Path:
    return (Path(data_dir).expanduser() if data_dir else default_data_dir()) / NAME


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def parse(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if m := _LINE.match(line):
            out[m.group(1)] = _unquote(m.group(2))
    return out


def read(data_dir: str | os.PathLike | None = None) -> dict[str, str]:
    """文件里写了的（没有文件 / 读不了 = 空）。"""
    try:
        return parse(path(data_dir).read_text(encoding="utf-8"))
    except OSError:
        return {}


def explicit(key: str, data_dir: str | os.PathLike | None = None) -> str | None:
    """文件里写了就是它的值（可能是空串），没写 = None。"""
    return read(data_dir).get(key)


def _expand(value: str, data_dir, depth: int = 0) -> str:
    if depth > 5:
        return value
    return _REF.sub(lambda m: get(m.group(1), data_dir, _depth=depth + 1).rstrip("/"), value)  # 引用的是地址：去掉末尾的 /，免得拼出 //


def get(key: str, data_dir: str | os.PathLike | None = None, *, _depth: int = 0) -> str:
    """现在的值：文件里写了（空串按配置表的 blank 规则：default = 当没写，empty = 就是空）就用它，没写用配置表默认值；表里没有的变量返回空串。"""
    var = config_table.var(key)
    v = explicit(key, data_dir)
    if v is not None and (v.strip() or (var and var.get("blank") == "empty")):
        return v.strip()
    if not var:
        return ""
    return _expand(str(var.get("default", "")), data_dir, _depth).strip()


def source(key: str, data_dir: str | os.PathLike | None = None) -> str:
    """"file" = 文件里写着生效的值；"default" = 用默认值（没写 / 写成空且空不算数）。"""
    var = config_table.var(key)
    v = explicit(key, data_dir)
    return "file" if v is not None and (v.strip() or (var and var.get("blank") == "empty")) else "default"


def update_text(text: str, values: dict[str, str | None]) -> str:
    """文本版的改写（deploy_config 等不在数据目录里的场合用）：给了值的 KEY 写成 `KEY=值`（原来生效的那行原地改，没有就追加），None = 删掉所有生效的那几行（回到默认）；注释、其他行原样保留。"""
    done: set[str] = set()
    out: list[str] = []
    for raw in text.splitlines():
        m = _LINE.match(raw.rstrip("\r")) if raw.strip() and not raw.lstrip().startswith("#") else None
        k = m.group(1) if m else None
        if k not in values:
            out.append(raw)
            continue
        v = values[k]
        if v is None or k in done:
            continue
        out.append(f"{k}={_one_line(v)}")
        done.add(k)
    for k, v in values.items():
        if v is None or k in done:
            continue
        at = next((i for i, ln in enumerate(out) if re.match(rf"^\s*#\s*{k}\s*=", ln)), None)  # 模板里有这个变量的注释行：写在它下面
        out.insert(len(out) if at is None else at + 1, f"{k}={_one_line(v)}")
    return "\n".join(out).rstrip("\n") + "\n"


def write_file(p: Path, text: str, mode: int | None = None) -> None:
    """原子写（先写临时文件再换名），权限默认 0600（含口令）；mode 给了（迁移时沿用原文件的权限）就用它，并且文本原样写、不做换行转换。写不成不留临时文件。"""
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = p.with_name(p.name + ".tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline=None if mode is None else "") as w:
            w.write(text)
            w.flush()
            os.fsync(w.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        tmp.replace(p)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def update(data_dir: str | os.PathLike | None, values: dict[str, str | None]) -> None:
    """改写 <数据目录>/familiar.env（规则见 update_text）。还没有文件就从全部注释的模板起头。"""
    p = path(data_dir)
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = config_table.render_env()
    # 其他读不了的情况（权限、盘错误）不当成空文件：照空文件改写会把里面已有的地址和口令全抹掉，直接报错、原文件不动
    write_file(p, update_text(text, values))


def _one_line(v: str) -> str:
    v = str(v).strip()
    if "\n" in v or "\r" in v:
        raise ValueError("familiar.env 的值不能换行")
    return v


def package_default() -> Path:
    """安装包里的默认配置：<core 目录>/familiar.env（打包时生成；开发环境没有）。"""
    return respath.core_dir() / NAME


def seed(data_dir: str | os.PathLike | None = None, package: Path | None = None) -> bool:
    """数据目录里还没有 familiar.env 时放一份：优先拷安装包里的（带构建注入的值），没有就写全部注释的模板。已有就不动（用户改过的不能被换掉）。返回是否新放了。
    改名迁移不在这里跑：它必须早于 load_config（会写 config.toml）和打开 pam.db，唯一调用点在 App.open（见 pre_rename_migration 的模块说明）。
    这里只管放文件；放之前 App.open 已经把改名前的配置文件按键合并进来了。"""
    p = path(data_dir)
    if p.exists():  # 用户自己那份配置留着，不用包内默认值覆盖
        return False
    src = package or package_default()
    try:
        text = src.read_text(encoding="utf-8") if src.is_file() else config_table.render_env()
    except OSError:
        text = config_table.render_env()
    write_file(p, text)  # 原子写：写到一半断了不会留下半截文件（有了文件就不再 seed，半截会一直留着）
    return True
MIGRATED = "familiar_env.migrated"  # kv：做过一次迁移，之后不再迁（用户删掉 familiar.env 里的行 = 回默认，不能被旧值又迁回来）
_OLD_KV = (("relay.custom_url", "PAM_RELAY_URL"), ("relay.custom_key", "PAM_RELAY_JOIN_TOKEN"), ("share.relay_url", "PAM_SHARE_RELAY_URL"))
_OLD_TOML = (("gateway", "relay_suggest", "PAM_RELAY_URL"), ("gateway", "relay_join_token", "PAM_RELAY_JOIN_TOKEN"),
                ("compute_share", "relay_url", "PAM_SHARE_RELAY_URL"), ("free_compute", "relay_url", "PAM_FREE_COMPUTE_RELAY_URL"))


def migrate_legacy(data_dir: str | os.PathLike, kv_get, kv_set) -> list[str]:
    """早先版本把地址放在别处：kv（设置页存的 relay.custom_url / relay.custom_key / share.relay_url）和 config.toml（[gateway] relay_suggest / relay_join_token、
    [compute_share] relay_url、[free_compute] relay_url）。familiar.env 里还没写的，迁一次进去（设置页存的优先于 config.toml，同早先版本顺序）；迁完清掉 kv、记 MIGRATED，之后只认 familiar.env。
    返回迁了哪些变量名。"""
    if kv_get(MIGRATED):
        return []
    from .config_check import read_section

    have = read(data_dir)
    found: dict[str, str] = {}
    for kv_key, name in _OLD_KV:
        if (v := str(kv_get(kv_key) or "").strip()) and name not in have:
            found[name] = v
    for sec, key, name in _OLD_TOML:
        if name in have or name in found:
            continue
        try:
            v = str(read_section(Path(data_dir), sec).get(key, "") or "").strip()
        except Exception:  # noqa: BLE001 —— 配置文件读不了不影响启动，下一轮再说
            v = ""
        if v:
            found[name] = v
    for name, v in list(found.items()):  # 旧值不合格的不迁（照早先版本「填错的略过」）
        if config_table.validate_value(name, v.split()[0] if config_table.var(name)["kind"] == "urls" else v):
            log.warning("旧配置里的 %s 不合格，没有迁到 familiar.env", name)
            del found[name]
    if found:
        update(data_dir, found)
        log.info("已把旧配置里的 %s 迁到 familiar.env", "、".join(found))
    for kv_key, _ in _OLD_KV:
        if kv_get(kv_key) is not None:
            kv_set(kv_key, None)
    kv_set(MIGRATED, "1")
    return list(found)


JOIN_TOKEN_MIGRATED = "familiar_env.join_token_migrated"
JOIN_TOKEN_KEY = "PAM_RELAY_JOIN_TOKEN"
RELAY_URL_KEY = "PAM_RELAY_URL"


def migrate_packaged_join_token(data_dir: Path, kv_get, kv_set, *, package: Path | None = None) -> bool:
    """Fill the registration token once, only for the relay the package targets."""
    if kv_get(JOIN_TOKEN_MIGRATED):
        return False
    env_path = path(data_dir)
    try:
        with env_path.open(encoding="utf-8", newline="") as env_file:
            text = env_file.read()
        current = parse(text)
        if (current.get(JOIN_TOKEN_KEY) or "").strip():
            kv_set(JOIN_TOKEN_MIGRATED, "1")
            return False

        bundled = parse((package or package_default()).read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return False
    token = (bundled.get(JOIN_TOKEN_KEY) or "").strip()
    if not token or config_table.validate_value(JOIN_TOKEN_KEY, token):
        return False

    bundled_relay = config_table.resolve(RELAY_URL_KEY, bundled).rstrip("/")
    current_relay = config_table.resolve(RELAY_URL_KEY, current).rstrip("/")
    try:
        if not bundled_relay or bundled_relay != current_relay or config_table.validate_value(RELAY_URL_KEY, bundled_relay):
            return False
    except ValueError:
        return False

    # Appending preserves all original bytes, including comments and duplicate assignments.
    first_line_break = re.search(r"\r\n|\n|\r", text)
    newline = first_line_break.group() if first_line_break else "\n"
    separator = newline if text and not text.endswith(("\r", "\n")) else ""
    updated = f"{text}{separator}{JOIN_TOKEN_KEY}={token}{newline}"
    write_file(env_path, updated, mode=env_path.stat().st_mode & 0o777)
    kv_set(JOIN_TOKEN_MIGRATED, "1")
    log.info("已从安装包补齐中继登记口令")
    return True
