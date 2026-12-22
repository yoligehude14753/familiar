#!/usr/bin/env bash
# 把 Gradle 暂存的 APK 签为 Android 10 及以上可直接继承旧数据的 v3 包。
# 用法：bash ops/sign_android_release.sh <暂存 APK>，由 Release 变体调用。
# 需要 SDK build-tools、已签署的轮换证明和 PAM_RELEASE_* 环境变量。无需旧私钥。
set -euo pipefail
apk="${1:?缺少暂存 APK}"
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
: "${PAM_RELEASE_STORE_FILE:?}" "${PAM_RELEASE_KEY_ALIAS:?}" "${PAM_RELEASE_STORE_PASSWORD:?}" "${PAM_RELEASE_KEY_PASSWORD:?}"
tmp="$(mktemp "${apk}.rotated.XXXXXX")"
trap 'rm -f "$tmp"' EXIT
"${APK_BUILD_TOOLS:?}/apksigner" sign --ks "$PAM_RELEASE_STORE_FILE" --ks-key-alias "$PAM_RELEASE_KEY_ALIAS" \
  --ks-pass env:PAM_RELEASE_STORE_PASSWORD --key-pass env:PAM_RELEASE_KEY_PASSWORD \
  --lineage "$repo/proto/android_signing.lineage" --rotation-min-sdk-version 28 \
  --v1-signing-enabled false --v2-signing-enabled false --v3-signing-enabled true --v4-signing-enabled false \
  --out "$tmp" "$apk"
mv -f "$tmp" "$apk"
