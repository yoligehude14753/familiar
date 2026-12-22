#!/usr/bin/env bash
# 薄入口：环境 Profile 驱动的 Git 部署器，真正逻辑在 ops/deploy/。
# 用法：bash scripts/deploy_test_env.sh [--profile heyi] [--ref <commit|branch>] [--rollback] [--dry-run] [--no-restart] [--stash-local] [--uv-sync]
#       EVAL_PROFILE=heyi 可代替 --profile；参数语义见 ops/deploy/deploy.sh --help。
# 说明：不再从 Mac rsync 覆盖远端源码、不再硬编码 daheng 拓扑、不再用 /health 探针（唯一契约 GET /v1/health）。
set -euo pipefail
exec bash "$(cd "$(dirname "$0")/.." && pwd)/ops/deploy/deploy.sh" "$@"
