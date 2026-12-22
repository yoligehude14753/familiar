#!/usr/bin/env python3
# 真实模型冒烟脚本（smoke_live.sh / pipeline_quality_live.sh）共用：把「调用方自己提供的模型源」和「脚本要用到的功能开关」写进临时数据目录的 config.toml。
# 只用标准库（daheng 的系统 python 是 3.10，没有 tomllib），只改文本；写完由 tests/test_live_scripts.py 用真正的 load_config 读回来核对。
#
# 环境变量（必填）：PAM_SMOKE_BASE_URL  OpenAI 兼容地址，例如 http://127.0.0.1:18099/v1
#                  PAM_SMOKE_MODEL     这个地址上的真实模型名
# 可选：PAM_SMOKE_TOKEN_FILE（密钥文件路径，不写 = 不带 Authorization）、PAM_SMOKE_CONCURRENCY（默认 2）
# 不再有「默认模型源」：以前默认写开发机的隧道（heyi），那是项目红线，缺省就该报错而不是悄悄连过去。
from __future__ import annotations

import os
import re
import sys

# 默认配置里所有角色用的别名（pam.conf.config.QWEN；用例核对两边一致）。真实模型名通过 provider 的 upstream 映射过去
ALIAS = "qwen3.8-flash-next-gyro-gyro-s"
# 新数据目录里默认关、但冒烟要跑到的功能模块（pam/modules/REGISTRY.toml 的 id；用例核对 id 存在，并核对「CLI 里被模块开关拦的命令」都在这里）
ENABLE_MODULES = ("ideas", "connectors")
# 项目红线：这些地址一律拒绝。**具体地址不写进源码**——真实开发机的内网/隧道地址属于本机资产，
# 写进仓库等于把拓扑带出去（下版会公开）。用的人自己给（空格或逗号分隔）：
#   export PAM_SMOKE_FORBIDDEN_HOSTS="192.0.2.5 198.51.100.9"
#   export PAM_SMOKE_FORBIDDEN_PORTS="18792 18790"
FORBIDDEN_HOSTS = tuple(h for h in re.split(r"[,\s]+", os.environ.get("PAM_SMOKE_FORBIDDEN_HOSTS", "")) if h)
FORBIDDEN_LOOPBACK_PORTS = tuple(h for h in re.split(r"[,\s]+", os.environ.get("PAM_SMOKE_FORBIDDEN_PORTS", "18792 18790")) if h)

USAGE = """\
缺少模型源配置。真实模型冒烟需要你自己指定一个 OpenAI 兼容的模型地址：
  export PAM_SMOKE_BASE_URL=http://127.0.0.1:18099/v1      # 必填：模型服务地址（带 /v1）
  export PAM_SMOKE_MODEL=<这个地址上的模型名>               # 必填
  export PAM_SMOKE_TOKEN_FILE=~/.secrets/model.token       # 可选：密钥文件路径，不写 = 不带 Authorization
  export PAM_SMOKE_CONCURRENCY=2                           # 可选：并发，默认 2
（不会再默认连开发机隧道；heyi 的地址与 18792 / 18790 隧道口一律拒绝。）"""


class ConfigError(Exception):
    pass


def check_base_url(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    if not re.match(r"^https?://[^/\s]+", u):
        raise ConfigError(f"PAM_SMOKE_BASE_URL 要写成 http(s)://主机:端口/v1，收到：{url!r}")
    host_port = re.sub(r"^https?://", "", u).split("/", 1)[0].rsplit("@", 1)[-1]
    host, _, port = host_port.partition(":")
    if host in FORBIDDEN_HOSTS or (host in ("127.0.0.1", "localhost") and port in FORBIDDEN_LOOPBACK_PORTS):
        raise ConfigError(f"拒绝 {host_port}：这是 heyi（或指向它的隧道口），项目红线不允许访问。请换成自己的模型源")
    return u


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def provider_block(base_url: str, model: str, token_file: str = "", concurrency: int = 2) -> str:
    lines = ["[[providers]]", 'name = "smoke-live"', f"base_url = {_q(base_url)}", f"token_file = {_q(token_file)}",
             f"models = [{_q(ALIAS)}]", f"concurrency = {int(concurrency)}"]
    if model != ALIAS:
        lines.append(f"upstream = {{ {_q(ALIAS)} = {_q(model)} }}")
    return "\n".join(lines) + "\n"


def apply(text: str, base_url: str, model: str, token_file: str = "", concurrency: int = 2, modules=ENABLE_MODULES) -> str:
    """config.toml 文本 → 换上调用方的模型源、打开冒烟要跑的功能模块；幂等（已写过就原样返回）。"""
    base_url = check_base_url(base_url)
    if not (model or "").strip():
        raise ConfigError("PAM_SMOKE_MODEL 不能为空")
    if "smoke-live" not in text:
        if not re.search(r"^providers = \[\]\n", text, re.M):
            raise ConfigError("config.toml 里已经有别的 provider，不覆盖：请用一个全新的数据目录")
        text = re.sub(r"^providers = \[\]\n", lambda _m: provider_block(base_url, model.strip(), token_file, concurrency), text, count=1, flags=re.M)
    if modules:
        m = re.search(r"^\[modules\]\n", text, re.M)
        if not m:
            raise ConfigError("config.toml 里没有 [modules] 段，认不出功能开关写在哪")
        body = re.split(r"^\[", text[m.end():], maxsplit=1, flags=re.M)[0]  # 只看 [modules] 这一段（别的段里也可能有同名键）
        extra = "".join(f"{i} = true\n" for i in modules if not re.search(rf"^{re.escape(i)}\s*=", body, re.M))
        text = text[:m.end()] + extra + text[m.end():]
    return text


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("用法：live_config.py --check | <数据目录>/config.toml", file=sys.stderr)
        return 2
    env = os.environ
    if not env.get("PAM_SMOKE_BASE_URL") or not env.get("PAM_SMOKE_MODEL"):
        print(USAGE, file=sys.stderr)
        return 2
    try:
        conc = int(env.get("PAM_SMOKE_CONCURRENCY") or 2)
        if argv[1] == "--check":  # 脚本开头先验环境变量，不建任何目录
            check_base_url(env["PAM_SMOKE_BASE_URL"])
            return 0
        path = argv[1]
        with open(path, encoding="utf-8") as f:
            text = f.read()
        new = apply(text, env["PAM_SMOKE_BASE_URL"], env["PAM_SMOKE_MODEL"], os.path.expanduser(env.get("PAM_SMOKE_TOKEN_FILE", "")), conc)
    except (ConfigError, ValueError, OSError) as e:
        print(f"SMOKE FAIL: {e}", file=sys.stderr)
        return 2
    if new != text:
        with open(path, "w", encoding="utf-8") as f:
            f.write(new)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
