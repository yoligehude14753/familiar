#!/usr/bin/env python3
"""统一健康探针：校验网关健康回执里的 ok / core_version / Git 提交号与目标提交一致。

用法（Mac 侧；JSON 由远端 curl 抓回，见 ops/deploy/lib/health.sh）：
    ssh <host> "curl -fsS http://127.0.0.1:18820/v1/health" | python3 ops/deploy/health_probe.py --expect-sha <完整SHA>
    python3 ops/deploy/health_probe.py --expect-sha <SHA> --file /tmp/health.json

契约（唯一，不设第二个端点、不回落 /health）：
    ok            必须是 true；
    core_version  必须是对象，version 非空（网关的版本段，pam>=0.6 才有）；
    Git 提交号     现网由 core/conf/config.py 的 core_version() 给出，字段是 core_version.sha
                  （检出仓库 git rev-parse --short=8 HEAD；有 BUILD_INFO.json 时读它写的 sha）。
                  网关若在顶层另给 git_sha，两处都参与核对：多给一处就多核对一处，任一不一致都失败。
退出码：0 通过；1 不通过；2 参数或输入不是 JSON。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

MIN_SHA = 7  # 短 SHA 最少 7 位才拿来比对；更短的字面量无法唯一确定提交


def _same_commit(target: str, got: str) -> bool:
    """got 是 target 的前缀（短 SHA）或全等，才算同一个提交。"""
    t = target.strip().lower()
    g = got.strip().lower()
    if len(g) < MIN_SHA or not all(c in "0123456789abcdef" for c in g):
        return False
    return g == t or (len(t) >= MIN_SHA and (t.startswith(g) or g.startswith(t)))


def _fail(msg: str) -> int:
    print(f"✗ {msg}", file=sys.stderr)
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description="校验 /v1/health 回执与目标提交一致")
    ap.add_argument("--expect-sha", required=True, help="目标提交（完整 SHA；短 SHA 也能比）")
    ap.add_argument("--file", help="回执 JSON 文件；不给就从 stdin 读")
    a = ap.parse_args()

    if a.file:
        try:
            raw = Path(a.file).read_text(encoding="utf-8")
        except OSError as e:
            print(f"✗ 读不到回执文件 {a.file}：{e}", file=sys.stderr)
            return 2
    else:
        raw = sys.stdin.read()

    try:
        health = json.loads(raw)
    except json.JSONDecodeError as e:
        print(f"✗ 回执不是 JSON：{e}；收到 {raw[:200]!r}", file=sys.stderr)
        return 2
    if not isinstance(health, dict):
        print("✗ 回执不是 JSON 对象", file=sys.stderr)
        return 2

    if health.get("ok") is not True:
        return _fail(f"回执 ok 不是 true（收到 {health.get('ok')!r}）")

    core_version = health.get("core_version")
    if not isinstance(core_version, dict):
        return _fail("回执缺 core_version 对象：Core 低于 pam 0.6 或走的是静态路由（不是 /v1/health）")
    version = str(core_version.get("version") or "")
    if not version:
        return _fail("core_version.version 为空")

    shas: list[tuple[str, str]] = []
    if "git_sha" in health:
        shas.append(("git_sha", str(health["git_sha"] or "")))
    if core_version.get("sha"):
        shas.append(("core_version.sha", str(core_version["sha"])))
    if not shas:
        return _fail("回执里没有 Git 提交号（core_version.sha 与 git_sha 都空）")

    bad = [f"{k}={v or '-'}" for k, v in shas if not _same_commit(a.expect_sha, v)]
    if bad:
        got = ", ".join(f"{k}={v}" for k, v in shas)
        return _fail(f"部署提交与目标不一致：{got}；目标 {a.expect_sha[:12]}")

    print(f"ok=true core_version={version} sha={shas[0][1]} expect={a.expect_sha[:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
