"""问题报告上传预签名网关（阿里云函数计算 FC 3.0 HTTP 函数，标准库实现）。

客户端（Core）先打 ``POST /presign`` 交报告元信息，换一个 60 秒有效的 OSS ``PUT``
预签名 URL，再把打好的 ``report.zip`` 直接 PUT 到 OSS。函数本身不接触报告正文，
只做校验与签发：

- ``report_id`` 走白名单（``rep_`` + 12 位小写十六进制），对象键只由校验后的
  ``report_id`` 与服务器时间拼出，路径穿越在正则这一层就进不来；
- ``size_bytes`` 硬顶 20 MB；
- ``sha256`` 必须是 64 位小写十六进制；
- 单 IP 滑动窗口限速（默认 10 次 / 60 秒）；
- 签名用 FC 运行时注入的 RAM 角色临时凭证（环境变量），仓库里没有任何密钥字面量。

签名算法是 OSS V4（``OSS4-HMAC-SHA256``），用 ``hashlib`` / ``hmac`` 手写实现，
不引入 ``oss2``。``content-length`` 与 ``content-type`` 都进签名：PUT 时客户端必须
按声明的字节数与 ``application/zip`` 原样带这两个头，否则 OSS 直接
``SignatureDoesNotMatch``。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import time
from collections import deque
from datetime import datetime, timezone
from urllib.parse import quote

log = logging.getLogger("report_intake")
log.setLevel(os.environ.get("LOG_LEVEL") or "INFO")

MAX_REPORT_BYTES = 20 * 1024 * 1024
PRESIGN_EXPIRES_S = 60
SIGNATURE_VERSION = "OSS4-HMAC-SHA256"
RATE_WINDOW_S = 60
DEFAULT_RATE_LIMIT = 10
RATE_MAP_MAX_IPS = 4096

# report_id 由 Core 的 new_id("rep") 生成：rep_ + uuid4 前 12 位十六进制。
# 只放行字母表内的字符，'/'、'\'、'.' 一律进不来，对象键不可能被带出 reports/。
_REPORT_ID_RE = re.compile(r"\Arep_[0-9a-f]{12}\Z")
_SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z")
# app_version / platform 只做落库用的短标识，不允许空白与控制字符。
_META_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._+-]{0,63}\Z")

# 进程内单 IP 滑动窗口。FC 一个实例一份内存，所以这是「每实例」限速；跨实例的
# 严格限流交给 WAF / 自定义域名的流控（见 README）。
_rate_hits: dict[str, deque[float]] = {}


class BadRequest(Exception):
    """请求侧错误：带 HTTP 状态码与稳定的错误码。"""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class ConfigError(Exception):
    """运行环境缺配置（凭证 / bucket），属于部署问题，不是客户端问题。"""


def _uri_encode(text: str, keep_slash: bool = False) -> str:
    """OSS V4 的 UriEncode：只保留 A-Za-z0-9 与 ``-_.~``，斜线按需保留。"""
    return quote(text, safe="/-_.~" if keep_slash else "-_.~")


def _credentials() -> tuple[str, str, str]:
    """只从运行时环境变量取凭证，绝不落盘、绝不硬编码。

    FC 绑定函数角色后会把 RAM 角色临时凭证注入到 ``ALIBABA_CLOUD_*`` 三个变量，
    并在实例生命周期内轮换；``OSS_ACCESS_KEY_*`` 留给没配角色的应急场景。
    """
    for prefix in ("ALIBABA_CLOUD_", "OSS_"):
        ak_id = os.environ.get(prefix + "ACCESS_KEY_ID", "")
        ak_secret = os.environ.get(prefix + "ACCESS_KEY_SECRET", "")
        if ak_id and ak_secret:
            return ak_id, ak_secret, os.environ.get(prefix + "SECURITY_TOKEN", "")
    raise ConfigError("缺少访问凭证：请给函数绑定 RAM 角色（ALIBABA_CLOUD_ACCESS_KEY_ID 等）")


def _oss_target() -> tuple[str, str]:
    bucket = os.environ.get("OSS_BUCKET", "")
    region = os.environ.get("OSS_REGION", "")
    if not bucket or not region:
        raise ConfigError("缺少 OSS_BUCKET / OSS_REGION")
    return bucket, region


def object_key_for(report_id: str, moment: datetime) -> str:
    """对象键固定 ``reports/YYYY/MM/DD/<report_id>.zip``（UTC 日期）。"""
    return f"reports/{moment:%Y/%m/%d}/{report_id}.zip"


def presign_put(
    *,
    report_id: str,
    size_bytes: int,
    access_key_id: str,
    access_key_secret: str,
    security_token: str,
    bucket: str,
    region: str,
    moment: datetime,
) -> tuple[str, str]:
    """签发 60 秒有效的 OSS PUT 预签名 URL，返回 ``(url, object_key)``。"""
    date_time = moment.strftime("%Y%m%dT%H%M%SZ")
    date = date_time[:8]
    scope = f"{date}/{region}/oss/aliyun_v4_request"
    object_key = object_key_for(report_id, moment)

    params = {
        # content-type 属于 OSS V4 的「有则必签」头；content-length 需要显式列进
        # additional headers 才会被 OSS 校验，等于把「只能传声明的这个字节数」钉死。
        "x-oss-additional-headers": "content-length",
        "x-oss-credential": f"{access_key_id}/{scope}",
        "x-oss-date": date_time,
        "x-oss-expires": str(PRESIGN_EXPIRES_S),
        "x-oss-signature-version": SIGNATURE_VERSION,
    }
    if security_token:
        params["x-oss-security-token"] = security_token

    canonical_uri = _uri_encode(f"/{bucket}/{object_key}", keep_slash=True)
    canonical_query = "&".join(
        f"{_uri_encode(k)}={_uri_encode(v)}" for k, v in sorted(params.items(), key=lambda kv: _uri_encode(kv[0]))
    )
    canonical_headers = f"content-length:{size_bytes}\ncontent-type:application/zip\n"
    canonical_request = (
        f"PUT\n{canonical_uri}\n{canonical_query}\n{canonical_headers}\ncontent-length\nUNSIGNED-PAYLOAD"
    )
    string_to_sign = (
        f"{SIGNATURE_VERSION}\n{date_time}\n{scope}\n{hashlib.sha256(canonical_request.encode()).hexdigest()}"
    )

    key = hmac.new(("aliyun_v4" + access_key_secret).encode(), date.encode(), hashlib.sha256).digest()
    key = hmac.new(key, region.encode(), hashlib.sha256).digest()
    key = hmac.new(key, b"oss", hashlib.sha256).digest()
    key = hmac.new(key, b"aliyun_v4_request", hashlib.sha256).digest()
    signature = hmac.new(key, string_to_sign.encode(), hashlib.sha256).hexdigest()

    url = (
        f"https://{bucket}.oss-{region}.aliyuncs.com{_uri_encode('/' + object_key, keep_slash=True)}"
        f"?{canonical_query}&x-oss-signature={signature}"
    )
    return url, object_key


def _rate_limit() -> int:
    raw = os.environ.get("REPORT_RATE_LIMIT_PER_MINUTE") or ""
    return int(raw) if raw.isdigit() and int(raw) > 0 else DEFAULT_RATE_LIMIT


def _allow_request(source_ip: str, now: float) -> bool:
    """单 IP 滑动窗口限速：窗口内超限返回 False。"""
    limit = _rate_limit()
    if len(_rate_hits) > RATE_MAP_MAX_IPS:
        for stale in [ip for ip, hits in _rate_hits.items() if not hits or now - hits[-1] >= RATE_WINDOW_S]:
            _rate_hits.pop(stale, None)
    hits = _rate_hits.setdefault(source_ip, deque())
    while hits and now - hits[0] >= RATE_WINDOW_S:
        hits.popleft()
    if len(hits) >= limit:
        return False
    hits.append(now)
    return True


def reset_rate_limits() -> None:
    """单测用：清空进程内计数。"""
    _rate_hits.clear()


def _source_ip(headers: dict[str, str], context_http: dict) -> str:
    if context_http.get("sourceIp"):
        return str(context_http["sourceIp"])
    for name, value in headers.items():
        if name.lower() == "x-forwarded-for" and value:
            return str(value).split(",")[0].strip()
        if name.lower() == "x-real-ip" and value:
            return str(value).strip()
    return "unknown"


def _parse_event(event) -> dict:
    if isinstance(event, (bytes, bytearray)):
        event = event.decode("utf-8", "replace")
    if isinstance(event, str):
        try:
            event = json.loads(event or "{}")
        except ValueError as exc:
            raise BadRequest("invalid_event", f"事件不是合法 JSON：{exc}") from exc
    if not isinstance(event, dict):
        raise BadRequest("invalid_event", "事件必须是 JSON 对象")

    context_http = (event.get("requestContext") or {}).get("http") or {}
    raw_path = event.get("rawPath") or context_http.get("path") or ""
    path = "/" + raw_path.strip().strip("/") if raw_path.strip("/") else "/"
    return {
        "path": path,
        "method": str(context_http.get("method") or "").upper(),
        "source_ip": _source_ip(event.get("headers") or {}, context_http),
        "body": event.get("body") or "",
        "is_base64": bool(event.get("isBase64Encoded")),
    }


def _decode_body(request: dict) -> dict:
    body = request["body"]
    if request["is_base64"]:
        try:
            body = base64.b64decode(body, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise BadRequest("invalid_json", f"请求体不是合法的 base64 UTF-8：{exc}") from exc
    if not body.strip():
        raise BadRequest("invalid_json", "请求体为空")
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise BadRequest("invalid_json", f"请求体不是合法 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise BadRequest("invalid_json", "请求体必须是 JSON 对象")
    return payload


def _required(payload: dict, name: str):
    value = payload.get(name)
    if value is None or value == "":
        raise BadRequest("missing_field", f"缺字段 {name}")
    return value


def validate(payload: dict) -> dict:
    """强校验请求体，返回白名单过后的字段。"""
    report_id = _required(payload, "report_id")
    if not isinstance(report_id, str) or not _REPORT_ID_RE.match(report_id):
        raise BadRequest("invalid_report_id", "report_id 只接受 rep_ 加 12 位小写十六进制")

    size_bytes = _required(payload, "size_bytes")
    if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes <= 0:
        raise BadRequest("invalid_size", "size_bytes 必须是正整数")
    if size_bytes > MAX_REPORT_BYTES:
        raise BadRequest("size_too_large", f"size_bytes 超过 {MAX_REPORT_BYTES} 上限", 413)

    sha256 = _required(payload, "sha256")
    if not isinstance(sha256, str) or not _SHA256_RE.match(sha256):
        raise BadRequest("invalid_sha256", "sha256 必须是 64 位小写十六进制")

    for name in ("app_version", "platform"):
        value = _required(payload, name)
        if not isinstance(value, str) or not _META_RE.match(value):
            raise BadRequest("invalid_meta", f"{name} 只接受 1–64 位字母数字与 . _ + -")

    return {
        "report_id": report_id,
        "size_bytes": size_bytes,
        "sha256": sha256,
        "app_version": payload["app_version"],
        "platform": payload["platform"],
    }


def _response(status: int, payload: dict, extra_headers: dict | None = None) -> dict:
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if extra_headers:
        headers.update(extra_headers)
    return {"statusCode": status, "headers": headers, "body": json.dumps(payload, ensure_ascii=False)}


def _error(status: int, code: str, message: str, extra_headers: dict | None = None) -> dict:
    return _response(status, {"error": {"code": code, "message": message}}, extra_headers)


def handler(event, context=None) -> dict:
    """FC 3.0 HTTP 函数入口。"""
    # 事件本身非法（不是 JSON / 不是对象）也要按 README 的契约回 400 invalid_event，
    # 不能让它冒到运行时变成 5xx —— 客户端拿不到可读错误，日志里也只剩一个栈。
    try:
        request = _parse_event(event)
    except BadRequest as exc:
        return _error(exc.status, exc.code, exc.message)
    if request["path"] != "/presign":
        return _error(404, "not_found", "只提供 POST /presign")
    if request["method"] != "POST":
        return _error(405, "method_not_allowed", "/presign 只接受 POST", {"Allow": "POST"})
    if not _allow_request(request["source_ip"], time.time()):
        return _error(429, "rate_limited", "请求过于频繁，请稍后再试", {"Retry-After": str(RATE_WINDOW_S)})

    try:
        fields = validate(_decode_body(request))
        access_key_id, access_key_secret, security_token = _credentials()
        bucket, region = _oss_target()
    except BadRequest as exc:
        return _error(exc.status, exc.code, exc.message)
    except ConfigError as exc:
        log.error("预签名网关缺配置：%s", exc)
        return _error(500, "server_not_configured", "服务端未配置好对象存储凭证")

    upload_url, object_key = presign_put(
        report_id=fields["report_id"],
        size_bytes=fields["size_bytes"],
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
        security_token=security_token,
        bucket=bucket,
        region=region,
        moment=datetime.now(timezone.utc),
    )
    log.info(
        "签发预签名 URL report_id=%s platform=%s app_version=%s size=%d object_key=%s",
        fields["report_id"],
        fields["platform"],
        fields["app_version"],
        fields["size_bytes"],
        object_key,
    )
    return _response(
        200,
        {"upload_url": upload_url, "expires_in": PRESIGN_EXPIRES_S, "object_key": object_key},
    )
