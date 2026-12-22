"""``handler.py`` 的本地单测：只用标准库 ``unittest``，pytest 也能直接收集。

跑法：

    cd ops/report_intake && python3 -m pytest test_handler.py -q
    cd ops/report_intake && python3 -m unittest test_handler -v
"""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import hmac
import json
import os
import pathlib
import re
import time
import unittest
import urllib.parse
from collections import deque
from datetime import datetime, timedelta, timezone

import handler

HERE = pathlib.Path(__file__).resolve().parent
MAX = handler.MAX_REPORT_BYTES

GOOD = {
    "report_id": "rep_0123456789ab",
    "app_version": "0.6.2",
    "platform": "macos",
    "size_bytes": 3 * 1024 * 1024,
    "sha256": "a" * 64,
}


def make_event(payload, *, path="/presign", method="POST", ip="203.0.113.7", raw_body=None, base64_body=False, headers=None):
    body = raw_body if raw_body is not None else json.dumps(payload, ensure_ascii=False)
    if base64_body:
        body = base64.b64encode(body.encode()).decode()
    hdrs = {"content-type": "application/json"}
    hdrs.update(headers or {})
    return json.dumps(
        {
            "version": "v1",
            "rawPath": path,
            "headers": hdrs,
            "queryParameters": {},
            "body": body,
            "isBase64Encoded": base64_body,
            "requestContext": {"http": {"method": method, "path": path, "sourceIp": ip}},
        }
    )


def body_of(response):
    return json.loads(response["body"])


def query_params(url):
    """把预签名 URL 的 query 解成 dict（保留空值，重复参数后者覆盖前者）。"""
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query, keep_blank_values=True))


def signature_of(url):
    return query_params(url)["x-oss-signature"]


def sign_v4(url, *, content_type, content_length, secret=None):
    """测试侧自带的 OSS V4 验签器：只吃 URL 与「要验的头」，不 import 被测实现。

    用来证明响应里的签名到底把哪些值钉进去了：content-type 换成任何别的值、
    content-length 换成别的字节数，算出来的签名都必须和 URL 里的不一样。
    """
    secret = secret or os.environ.get("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "")
    parts = urllib.parse.urlsplit(url)
    bucket = parts.netloc.split(".")[0]
    params = query_params(url)
    params.pop("x-oss-signature", None)
    enc = lambda text: urllib.parse.quote(text, safe="-_.~")  # noqa: E731
    canonical_query = "&".join(
        f"{enc(k)}={enc(v)}" for k, v in sorted(params.items(), key=lambda kv: enc(kv[0]))
    )
    scope = params["x-oss-credential"].split("/", 1)[1]
    region = scope.split("/")[1]
    canonical_request = (
        f"PUT\n/{bucket}{parts.path}\n{canonical_query}\n"
        f"content-length:{content_length}\ncontent-type:{content_type}\n\n"
        "content-length\nUNSIGNED-PAYLOAD"
    )
    string_to_sign = (
        f"{params['x-oss-signature-version']}\n{params['x-oss-date']}\n{scope}\n"
        f"{hashlib.sha256(canonical_request.encode()).hexdigest()}"
    )
    key = hmac.new(("aliyun_v4" + secret).encode(), params["x-oss-date"][:8].encode(), hashlib.sha256).digest()
    for chunk in (region.encode(), b"oss", b"aliyun_v4_request"):
        key = hmac.new(key, chunk, hashlib.sha256).digest()
    return hmac.new(key, string_to_sign.encode(), hashlib.sha256).hexdigest()


def walk_strings(node, trail=""):
    """递归摊平响应里所有 key 与字符串值，用来做「全字段扫描」。"""
    if isinstance(node, dict):
        for key, value in node.items():
            yield f"{trail}.{key}", key
            yield from walk_strings(value, f"{trail}.{key}")
    elif isinstance(node, (list, tuple)):
        for index, value in enumerate(node):
            yield from walk_strings(value, f"{trail}[{index}]")
    elif isinstance(node, str):
        yield trail, node

class IntakeTestCase(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ)
        os.environ.update(
            {
                "ALIBABA_CLOUD_ACCESS_KEY_ID": "STS.NUtestAKID123",
                "ALIBABA_CLOUD_ACCESS_KEY_SECRET": "secretXYZ+/=",
                "ALIBABA_CLOUD_SECURITY_TOKEN": "CAIS-test-token",
                "OSS_BUCKET": "familiar-reports",
                "OSS_REGION": "cn-hangzhou",
                "REPORT_RATE_LIMIT_PER_MINUTE": "50",
            }
        )
        handler.reset_rate_limits()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        handler.reset_rate_limits()


class PresignIssueTest(IntakeTestCase):
    def test_签发成功并返回三字段(self):
        response = handler.handler(make_event(GOOD))
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(response["headers"]["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(body_of(response)["expires_in"], 60)
        self.assertEqual(sorted(body_of(response)), ["expires_in", "object_key", "upload_url"])

    def test_对象键固定为_reports_年月日_report_id_zip(self):
        object_key = body_of(handler.handler(make_event(GOOD)))["object_key"]
        self.assertRegex(object_key, r"\Areports/\d{4}/\d{2}/\d{2}/rep_0123456789ab\.zip\Z")

    def test_url_域名路径与钉死的请求头(self):
        payload = dict(GOOD, size_bytes=1048576)
        body = body_of(handler.handler(make_event(payload)))
        url, object_key = body["upload_url"], body["object_key"]
        self.assertTrue(url.startswith("https://familiar-reports.oss-cn-hangzhou.aliyuncs.com/reports/"))
        self.assertIn("x-oss-additional-headers=content-length", url)
        self.assertIn("x-oss-expires=60", url)
        self.assertIn("x-oss-signature-version=OSS4-HMAC-SHA256", url)
        self.assertIn("x-oss-credential=STS.NUtestAKID123%2F", url)
        self.assertIn("x-oss-security-token=CAIS-test-token", url)
        self.assertRegex(url, r"x-oss-signature=[0-9a-f]{64}\Z")
        # 对象键就在签名路径里：URL 的 path 段必须与返回的 object_key 逐字一致
        self.assertEqual(url.split("?", 1)[0].split(".aliyuncs.com", 1)[1], "/" + object_key)

    def test_签名与_oss2_参考实现逐字节一致(self):
        # 参考值由 oss2 2.19.1 的 ProviderAuthV4._sign_url 在同参数下算出，
        # 本次实现（纯 hashlib/hmac）与之逐字节相同，避免自证。
        cases = [
            (
                dict(
                    report_id="rep_0123456789ab",
                    size_bytes=1048576,
                    access_key_id="STS.NUtestAKID123",
                    access_key_secret="secretXYZ+/=",
                    security_token="CAIS-test-token",
                    bucket="familiar-reports",
                    region="cn-hangzhou",
                    moment=datetime(2025, 12, 16, 1, 23, 45, tzinfo=timezone.utc),
                ),
                "f2cc87d940b0575761d68892a989a1191d8ef1644c346fde0d0626adea70d214",
                "reports/2025/12/16/rep_0123456789ab.zip",
            ),
            (
                dict(
                    report_id="rep_ffffffffffff",
                    size_bytes=MAX,
                    access_key_id="LTAIfakeid1234567890",
                    access_key_secret="plainsecret",
                    security_token="",
                    bucket="familiar-reports",
                    region="cn-shanghai",
                    moment=datetime(2025, 7, 1, 9, 0, 0, tzinfo=timezone.utc),
                ),
                "ae88497ee2e9fc1cda9ee4a49767fabd1dd60c844a2cb913843a4f9549863cf0",
                "reports/2025/07/01/rep_ffffffffffff.zip",
            ),
        ]
        for kwargs, expected_signature, expected_key in cases:
            url, object_key = handler.presign_put(**kwargs)
            self.assertEqual(object_key, expected_key)
            self.assertEqual(url.rsplit("x-oss-signature=", 1)[1], expected_signature)

    def test_base64_请求体也能处理(self):
        response = handler.handler(make_event(GOOD, base64_body=True))
        self.assertEqual(response["statusCode"], 200)


class SizeLimitTest(IntakeTestCase):
    def test_刚好_20mb_放行(self):
        response = handler.handler(make_event(dict(GOOD, size_bytes=MAX)))
        self.assertEqual(response["statusCode"], 200)

    def test_超_20mb_拦截(self):
        response = handler.handler(make_event(dict(GOOD, size_bytes=MAX + 1)))
        self.assertEqual(response["statusCode"], 413)
        self.assertEqual(body_of(response)["error"]["code"], "size_too_large")

    def test_非正整数拦截(self):
        for bad in (0, -1, True, "1024", 1.5, None):
            payload = dict(GOOD)
            payload["size_bytes"] = bad
            response = handler.handler(make_event(payload))
            self.assertIn(response["statusCode"], (400, 422), f"size_bytes={bad!r} 应被拦")
            self.assertIn(body_of(response)["error"]["code"], ("invalid_size", "missing_field"))


class ReportIdTest(IntakeTestCase):
    def test_路径穿越与非法_id_全部拦截(self):
        bad_ids = [
            "../../../etc/passwd",
            "../../reports/2025/01/01/x",
            "rep_0123456789ab/../../evil",
            "rep_0123456789ab/../rep_000000000000",
            "reports/2025/12/16/rep_0123456789ab.zip",
            "rep_0123456789ab.zip",
            "rep_0123456789a",
            "rep_0123456789abc",
            "rep_0123456789AB",
            "REP_0123456789ab",
            "rep_0123456789ag",
            "rep_0123456789a ",
            " rep_0123456789ab",
            "rep_0123456789ab\x00",
            "rep_..%2f..%2f0123456",
            "",
            None,
            12345,
        ]
        for bad in bad_ids:
            payload = dict(GOOD, report_id=bad)
            response = handler.handler(make_event(payload))
            self.assertIn(response["statusCode"], (400, 422), f"report_id={bad!r} 应被拦")
            self.assertIn(
                body_of(response)["error"]["code"], ("invalid_report_id", "missing_field"), f"report_id={bad!r}"
            )

    def test_合法_id_原样出现在对象键里(self):
        for good in ("rep_000000000000", "rep_abcdef012345"):
            key = body_of(handler.handler(make_event(dict(GOOD, report_id=good))))["object_key"]
            self.assertTrue(key.endswith(f"/{good}.zip"))


class FieldValidationTest(IntakeTestCase):
    def test_缺任一必填字段拦截(self):
        for name in ("report_id", "app_version", "platform", "size_bytes", "sha256"):
            payload = {k: v for k, v in GOOD.items() if k != name}
            response = handler.handler(make_event(payload))
            self.assertEqual(response["statusCode"], 400, f"缺 {name} 应被拦")
            self.assertEqual(body_of(response)["error"]["code"], "missing_field")

    def test_sha256_必须是_64_位小写十六进制(self):
        bad_hashes = ["a" * 63, "a" * 65, "A" * 64, "g" * 64, "a" * 64 + "\n", "", None, 123]
        for bad in bad_hashes:
            response = handler.handler(make_event(dict(GOOD, sha256=bad)))
            self.assertEqual(response["statusCode"], 400, f"sha256={bad!r} 应被拦")
            self.assertIn(body_of(response)["error"]["code"], ("invalid_sha256", "missing_field"))

    def test_app_version_与_platform_拒绝奇怪字符(self):
        for name in ("app_version", "platform"):
            for bad in ("有中文", "a b", "a" * 65, "a\nb", "--"):
                response = handler.handler(make_event(dict(GOOD, **{name: bad})))
                self.assertEqual(response["statusCode"], 400, f"{name}={bad!r} 应被拦")
                self.assertEqual(body_of(response)["error"]["code"], "invalid_meta")

    def test_空体与非法_json_拦截(self):
        for raw in ("", "   ", "not-json", "[]", "null"):
            response = handler.handler(make_event(GOOD, raw_body=raw))
            self.assertEqual(response["statusCode"], 400, f"body={raw!r} 应被拦")
            self.assertEqual(body_of(response)["error"]["code"], "invalid_json")


class RoutingAndLimitTest(IntakeTestCase):
    def test_未知路径_404(self):
        response = handler.handler(make_event(GOOD, path="/presign/extra"))
        self.assertEqual(response["statusCode"], 404)

    def test_非_POST_405(self):
        response = handler.handler(make_event(GOOD, method="GET"))
        self.assertEqual(response["statusCode"], 405)
        self.assertEqual(response["headers"]["Allow"], "POST")

    def test_单_ip_限速(self):
        os.environ["REPORT_RATE_LIMIT_PER_MINUTE"] = "2"
        codes = [handler.handler(make_event(GOOD, ip="198.51.100.9"))["statusCode"] for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])
        self.assertEqual(handler.handler(make_event(GOOD, ip="198.51.100.10"))["statusCode"], 200)

    def test_超限响应带_retry_after(self):
        os.environ["REPORT_RATE_LIMIT_PER_MINUTE"] = "1"
        handler.handler(make_event(GOOD, ip="198.51.100.11"))
        response = handler.handler(make_event(GOOD, ip="198.51.100.11"))
        self.assertEqual(response["statusCode"], 429)
        self.assertEqual(response["headers"]["Retry-After"], "60")
        self.assertEqual(body_of(response)["error"]["code"], "rate_limited")

    def test_缺凭证_500_而不是签发空签名(self):
        for name in ("ALIBABA_CLOUD_ACCESS_KEY_ID", "ALIBABA_CLOUD_ACCESS_KEY_SECRET", "ALIBABA_CLOUD_SECURITY_TOKEN"):
            os.environ.pop(name, None)
        response = handler.handler(make_event(GOOD))
        self.assertEqual(response["statusCode"], 500)
        self.assertEqual(body_of(response)["error"]["code"], "server_not_configured")


class NoHardcodedSecretTest(unittest.TestCase):
    def test_源码里没有_access_key_字面量(self):
        source = (HERE / "handler.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"LTAI[A-Za-z0-9]{8,}", source), "handler.py 里出现了疑似 AccessKeyId 字面量")
        self.assertIsNone(
            re.search(r"(?i)access[_-]?key[_-]?(id|secret)\s*=\s*['\"][^'\"]{8,}['\"]", source),
            "handler.py 里出现了硬编码的 access key 赋值",
        )


class OversizeWithHeaderTest(IntakeTestCase):
    """20 MB 硬顶的真实绕过路径：声明字段 × 请求头 content-length × 实际 body 长度三者不一致时的行为。"""

    def test_声明与_header_content_length_都超顶_413_且响应里没有任何_url(self):
        declared = MAX + 1
        raw = json.dumps(dict(GOOD, size_bytes=declared, pad="x" * declared))
        self.assertGreater(len(raw), MAX, "构造的 body 必须真的超过 20 MB")
        response = handler.handler(make_event(GOOD, raw_body=raw, headers={"content-length": str(len(raw))}))
        self.assertEqual(response["statusCode"], 413)
        error = body_of(response)["error"]
        self.assertEqual(error["code"], "size_too_large")
        self.assertIn(str(MAX), error["message"])
        body = body_of(response)
        self.assertNotIn("upload_url", body)
        self.assertNotIn("object_key", body)
        # 被拒时一个字符的预签名地址都不许回：响应原文里连域名和签名参数都不该出现
        self.assertNotIn("aliyuncs.com", response["body"])
        self.assertNotIn("x-oss-signature", response["body"])

    def test_实际_body_超顶但只声明小数_签名把声明字节数钉死(self):
        declared = 1024
        raw = json.dumps(dict(GOOD, size_bytes=declared, pad="x" * (MAX + 4096)))
        self.assertGreater(len(raw), MAX, "实际 body 超过 20 MB，但请求里只声明 1 KB")
        response = handler.handler(make_event(GOOD, raw_body=raw, headers={"content-length": str(len(raw))}))
        self.assertEqual(response["statusCode"], 200)  # 函数不读 body/请求头长度，只认声明值
        body = body_of(response)
        signature = signature_of(body["upload_url"])
        # 但签名把 content-length:1024 一起签了进去：真按 20 MB 传，OSS 侧必然 SignatureDoesNotMatch
        self.assertEqual(
            signature, sign_v4(body["upload_url"], content_type="application/zip", content_length=declared)
        )
        self.assertNotEqual(
            signature, sign_v4(body["upload_url"], content_type="application/zip", content_length=len(raw))
        )

    def test_声明字节数进签名_差一字节签名就变(self):
        moment = datetime(2025, 12, 16, 1, 23, 45, tzinfo=timezone.utc)
        base = dict(
            report_id="rep_0123456789ab",
            access_key_id="STS.NUtestAKID123",
            access_key_secret="secretXYZ+/=",
            security_token="CAIS-test-token",
            bucket="familiar-reports",
            region="cn-hangzhou",
            moment=moment,
        )
        url_a, key_a = handler.presign_put(size_bytes=1024, **base)
        self.assertEqual((url_a, key_a), handler.presign_put(size_bytes=1024, **base))  # 同参数幂等
        url_b, key_b = handler.presign_put(size_bytes=1025, **base)
        self.assertEqual(key_a, key_b)  # 对象键只由 report_id + 日期决定
        self.assertNotEqual(url_a, url_b)  # 声明字节数变了签名必须跟着变


class ClientControlledNameTest(IntakeTestCase):
    """任务书里的 filename / content_type 在现契约里不是请求字段：客户端改不动对象键与被签的头。

    现实现的对象键后缀固定 ``.zip``、签名里的 content-type 固定 ``application/zip``，都由服务端
    常量决定；校验函数是白名单式的，客户端多带的 filename / content_type 原样丢弃。所以「非法
    filename 拒绝 + 非法 content_type 拒绝」在这里的正确断言不是 400，而是「注入不进去」。
    """

    def test_filename_与_content_type_不在白名单_被丢弃且不影响签发(self):
        payload = dict(GOOD, filename="../../etc/passwd", content_type="text/html")
        self.assertEqual(
            sorted(handler.validate(payload)), ["app_version", "platform", "report_id", "sha256", "size_bytes"]
        )
        response = handler.handler(make_event(payload))
        self.assertEqual(response["statusCode"], 200)
        body = body_of(response)
        self.assertRegex(body["object_key"], r"\Areports/\d{4}/\d{2}/\d{2}/rep_0123456789ab\.zip\Z")
        self.assertNotIn("passwd", body["upload_url"])
        self.assertNotIn("text/html", body["upload_url"])
        self.assertEqual(sorted(body), ["expires_in", "object_key", "upload_url"])  # 多带的字段不回显

    def test_各种恶意_filename_都不改变对象键与路径(self):
        names = [
            "../../../../etc/passwd",
            "..%2F..%2Fetc%2Fpasswd",
            "/etc/passwd",
            "..\\..\\windows\\system32\\drivers\\etc\\hosts",
            "evil.exe",
            "run.sh",
            "report",
            "",
            None,
            12345,
            ["a", "b"],
            {"a": "b"},
            "x" * 4096,
        ]
        for name in names:
            with self.subTest(filename=name):
                handler.reset_rate_limits()
                response = handler.handler(make_event(dict(GOOD, filename=name)))
                self.assertEqual(response["statusCode"], 200)
                body = body_of(response)
                self.assertRegex(body["object_key"], r"\Areports/\d{4}/\d{2}/\d{2}/rep_0123456789ab\.zip\Z")
                url = body["upload_url"]
                for needle in ("passwd", "hosts", "evil.exe", "run.sh", "%2F", ".."):
                    self.assertNotIn(needle, url.split("?", 1)[0], f"filename={name!r} 污染了 URL 路径")

    def test_content_type_被钉成_application_zip_客户端改不动(self):
        size = GOOD["size_bytes"]
        for content_type in ("text/html", "application/x-sh", "text/plain", "", None, "application/octet-stream"):
            with self.subTest(content_type=content_type):
                handler.reset_rate_limits()
                body = body_of(handler.handler(make_event(dict(GOOD, content_type=content_type))))
                url = body["upload_url"]
                signature = signature_of(url)
                self.assertEqual(signature, sign_v4(url, content_type="application/zip", content_length=size))
                for wrong in ("text/html", "application/x-sh", "application/octet-stream", "application/zip; charset=utf-8"):
                    self.assertNotEqual(
                        signature,
                        sign_v4(url, content_type=wrong, content_length=size),
                        f"content-type={wrong!r} 竟然也验得过，说明钉死的头没进签名",
                    )


class TraversalAndEchoTest(IntakeTestCase):
    def test_编码穿越与绝对路径在_report_id_上被拒且不回显输入(self):
        cases = [
            "..%2F..%2Fetc%2Fpasswd",
            "..%2f..%2fetc%2fpasswd",
            "..%252F..%252Fetc%252Fpasswd",
            "/etc/passwd",
            "%2Fetc%2Fpasswd",
            "..\\..\\etc\\passwd",
            "reports/../../etc/passwd",
            "rep_0123456789ab/%2e%2e/%2e%2e/etc/passwd",
        ]
        for bad in cases:
            with self.subTest(report_id=bad):
                handler.reset_rate_limits()
                response = handler.handler(make_event(dict(GOOD, report_id=bad)))
                self.assertEqual(response["statusCode"], 400)
                error = body_of(response)["error"]
                self.assertEqual(error["code"], "invalid_report_id")
                # 错误消息不把输入原样回显：既不回显穿越串，也顺带挡住日志注入
                self.assertNotIn("passwd", error["message"])
                self.assertNotIn("..", error["message"])
                self.assertNotIn("upload_url", body_of(response))
                self.assertNotIn("x-oss-signature", response["body"])


class RateLimitBoundaryTest(IntakeTestCase):
    def test_超限_429_带可解析的正整数_retry_after(self):
        os.environ["REPORT_RATE_LIMIT_PER_MINUTE"] = "1"
        handler.reset_rate_limits()
        ip = "198.51.100.20"
        self.assertEqual(handler.handler(make_event(GOOD, ip=ip))["statusCode"], 200)
        response = handler.handler(make_event(GOOD, ip=ip))
        self.assertEqual(response["statusCode"], 429)
        self.assertEqual(body_of(response)["error"]["code"], "rate_limited")
        self.assertEqual(response["headers"]["Content-Type"], "application/json; charset=utf-8")
        retry_after = response["headers"]["Retry-After"]
        self.assertTrue(retry_after.isdigit(), f"Retry-After 必须是整数秒，实际 {retry_after!r}")
        self.assertGreater(int(retry_after), 0)
        self.assertLessEqual(int(retry_after), handler.RATE_WINDOW_S)
        self.assertNotIn("upload_url", body_of(response))
        self.assertNotIn("x-oss-signature", response["body"])

    def test_窗口内未超限全部_200_窗口滑过之后恢复(self):
        os.environ["REPORT_RATE_LIMIT_PER_MINUTE"] = "3"
        handler.reset_rate_limits()
        ip = "198.51.100.21"
        codes = [handler.handler(make_event(GOOD, ip=ip))["statusCode"] for _ in range(3)]
        self.assertEqual(codes, [200, 200, 200], "未超限的请求一条都不许被限速挡掉")
        self.assertEqual(handler.handler(make_event(GOOD, ip=ip))["statusCode"], 429)
        # 把三条命中挪到一个窗口以前（不 sleep）：窗口滑过后同 IP 立刻恢复
        now = time.time()
        handler._rate_hits[ip] = deque(now - handler.RATE_WINDOW_S - 1 for _ in range(3))
        self.assertEqual(handler.handler(make_event(GOOD, ip=ip))["statusCode"], 200)

    def test_限速先于字段校验_坏请求同样占配额(self):
        os.environ["REPORT_RATE_LIMIT_PER_MINUTE"] = "1"
        handler.reset_rate_limits()
        ip = "198.51.100.22"
        self.assertEqual(handler.handler(make_event(GOOD, raw_body="not-json", ip=ip))["statusCode"], 400)
        self.assertEqual(handler.handler(make_event(GOOD, ip=ip))["statusCode"], 429)

    def test_404_与_405_不占限速配额(self):
        os.environ["REPORT_RATE_LIMIT_PER_MINUTE"] = "1"
        handler.reset_rate_limits()
        ip = "198.51.100.23"
        self.assertEqual(handler.handler(make_event(GOOD, path="/healthz", ip=ip))["statusCode"], 404)
        self.assertEqual(handler.handler(make_event(GOOD, method="GET", ip=ip))["statusCode"], 405)
        self.assertEqual(handler.handler(make_event(GOOD, ip=ip))["statusCode"], 200)


class ResponseLeakTest(IntakeTestCase):
    """响应体严格只含预签名 PUT URL 与允许的头：零静态 AK/SK、零 RAM 字段。"""

    def test_成功响应只有规定字段_query_参数在白名单内(self):
        response = handler.handler(make_event(GOOD))
        self.assertEqual(sorted(response), ["body", "headers", "statusCode"])
        self.assertEqual(sorted(response["headers"]), ["Content-Type"])
        body = body_of(response)
        self.assertEqual(sorted(body), ["expires_in", "object_key", "upload_url"])
        params = query_params(body["upload_url"])
        self.assertEqual(
            set(params),
            {
                "x-oss-additional-headers",
                "x-oss-credential",
                "x-oss-date",
                "x-oss-expires",
                "x-oss-security-token",
                "x-oss-signature",
                "x-oss-signature-version",
            },
            f"预签名 URL 的 query 出现了白名单外的参数：{sorted(set(params))}",
        )
        self.assertEqual(params["x-oss-additional-headers"], "content-length")
        self.assertEqual(params["x-oss-signature-version"], handler.SIGNATURE_VERSION)

    def test_无安全令牌时_query_里就没有_security_token(self):
        os.environ.pop("ALIBABA_CLOUD_SECURITY_TOKEN", None)
        handler.reset_rate_limits()
        params = query_params(body_of(handler.handler(make_event(GOOD)))["upload_url"])
        self.assertNotIn("x-oss-security-token", params)
        self.assertEqual(
            set(params),
            {
                "x-oss-additional-headers",
                "x-oss-credential",
                "x-oss-date",
                "x-oss-expires",
                "x-oss-signature",
                "x-oss-signature-version",
            },
        )

    def test_成功响应全字段扫描_没有_ak_sk_ram_泄漏(self):
        response = handler.handler(make_event(GOOD))
        secret = os.environ["ALIBABA_CLOUD_ACCESS_KEY_SECRET"]
        blob = json.dumps(response, ensure_ascii=False)
        self.assertNotIn(secret, blob, "AccessKeySecret 出现在了响应里")
        self.assertNotIn(secret, urllib.parse.unquote(blob), "AccessKeySecret 被转义后仍在响应里")
        for where, text in walk_strings(response):
            self.assertNotRegex(text, r"LTAI[0-9A-Za-z]{6,}", f"{where} 出现疑似静态 AccessKeyId")
            self.assertNotRegex(text, r"(?i)access[_-]?key[_-]?secret", f"{where} 出现 AccessKeySecret 字段名")
            self.assertNotRegex(text, r"(?i)^ram$|\bRAM\b|ram_role|ramRole", f"{where} 出现 RAM 角色痕迹")
        for where, key in walk_strings(response):
            self.assertNotRegex(
                str(key), r"(?i)access_?key|secret|credential_secret|ram", f"{where} 出现凭证类字段名 {key!r}"
            )

    def test_静态_LTAI_形态_ak_只以预签名参数出现一次(self):
        static_like = "LTAI5tFakeStaticKey12345678"
        os.environ["ALIBABA_CLOUD_ACCESS_KEY_ID"] = static_like
        handler.reset_rate_limits()
        response = handler.handler(make_event(GOOD))
        self.assertEqual(response["statusCode"], 200)
        blob = json.dumps(response, ensure_ascii=False)
        # 预签名本来就必须带 AK 标识，但它只能出现在 x-oss-credential 里，别处一次都不许有
        self.assertEqual(blob.count(static_like), 1, "AK 出现在 credential 之外的地方了")
        self.assertIn(f"x-oss-credential={static_like}%2F", body_of(response)["upload_url"])
        self.assertNotIn(static_like, response["headers"].get("Content-Type", ""))
        self.assertNotIn(static_like, body_of(response)["object_key"])

    def test_所有错误响应都不含_url_签名_与凭证(self):
        secret = os.environ["ALIBABA_CLOUD_ACCESS_KEY_SECRET"]
        ak = os.environ["ALIBABA_CLOUD_ACCESS_KEY_ID"]
        bad_payloads = [
            dict(GOOD, size_bytes=MAX + 1),
            dict(GOOD, report_id="../../etc/passwd"),
            dict(GOOD, sha256="z" * 64),
            dict(GOOD, app_version="有 空格"),
            dict(GOOD, platform=""),
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                handler.reset_rate_limits()
                response = handler.handler(make_event(payload))
                self.assertGreaterEqual(response["statusCode"], 400)
                body = body_of(response)
                self.assertEqual(sorted(body), ["error"])
                self.assertEqual(sorted(body["error"]), ["code", "message"])
                self.assertNotIn("upload_url", body)
                self.assertNotIn("x-oss-signature", response["body"])
                self.assertNotIn(secret, response["body"])
                self.assertNotIn(ak, response["body"])

    def test_配置缺失的_500_也不泄漏凭证(self):
        os.environ.pop("OSS_REGION", None)
        handler.reset_rate_limits()
        response = handler.handler(make_event(GOOD))
        self.assertEqual(response["statusCode"], 500)
        self.assertEqual(body_of(response)["error"]["code"], "server_not_configured")
        self.assertNotIn("upload_url", body_of(response))
        self.assertNotIn(os.environ["ALIBABA_CLOUD_ACCESS_KEY_SECRET"], response["body"])
        self.assertNotIn(os.environ["ALIBABA_CLOUD_ACCESS_KEY_ID"], response["body"])


class MethodAndPathWhitelistTest(IntakeTestCase):
    def test_只有_POST_放行_其它方法一律_405_带_allow(self):
        for method in ("POST", "post", "Post"):
            with self.subTest(method=method):
                handler.reset_rate_limits()
                self.assertEqual(handler.handler(make_event(GOOD, method=method))["statusCode"], 200)
        for method in ("GET", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", ""):
            with self.subTest(method=method):
                handler.reset_rate_limits()
                response = handler.handler(make_event(GOOD, method=method))
                self.assertEqual(response["statusCode"], 405)
                self.assertEqual(response["headers"]["Allow"], "POST")
                self.assertEqual(body_of(response)["error"]["code"], "method_not_allowed")
                self.assertNotIn("upload_url", body_of(response))
                self.assertNotIn("x-oss-signature", response["body"])

    def test_healthz_没有这条路由_任何方法都是_404(self):
        # 契约里只有 POST /presign（s.yaml 的 HTTP 触发器也只开 POST），没有健康检查端点。
        # 钉住现状：将来真要加 /healthz，这条用例会先炸，提醒同步 README 与触发器配置。
        for method in ("GET", "DELETE", "HEAD", "POST"):
            with self.subTest(method=method):
                handler.reset_rate_limits()
                response = handler.handler(make_event(GOOD, path="/healthz", method=method))
                self.assertEqual(response["statusCode"], 404)
                self.assertEqual(body_of(response)["error"]["code"], "not_found")
                self.assertNotIn("upload_url", body_of(response))

    def test_路径规范化_前后多余斜杠与空白可容忍_其它一律_404(self):
        for path in ("/presign", "/presign/", "//presign//", "/presign ", " /presign"):
            with self.subTest(path=path):
                handler.reset_rate_limits()
                self.assertEqual(handler.handler(make_event(GOOD, path=path))["statusCode"], 200)
        for path in ("/", "/presign/extra", "/presignx", "/PRESIGN", "/upload", "/healthz", "/presign //"):
            with self.subTest(path=path):
                handler.reset_rate_limits()
                response = handler.handler(make_event(GOOD, path=path))
                self.assertEqual(response["statusCode"], 404)
                self.assertEqual(body_of(response)["error"]["code"], "not_found")
                self.assertNotIn("upload_url", body_of(response))


class BodyShapeTest(IntakeTestCase):
    def test_坏_json_一律_400_invalid_json_且消息可读(self):
        for raw in ("{", '{"a":1,', "not-json", "", "   ", "[]", "null", "42", "true", "\x00"):
            with self.subTest(raw=raw):
                handler.reset_rate_limits()
                response = handler.handler(make_event(GOOD, raw_body=raw))
                self.assertEqual(response["statusCode"], 400)
                error = body_of(response)["error"]
                self.assertEqual(error["code"], "invalid_json")
                self.assertTrue(error["message"].strip(), "错误消息不能为空")
                self.assertLess(len(error["message"]), 300, "错误消息要能直接给人看，不能糊一大段")
                self.assertNotIn("upload_url", body_of(response))

    def test_base64_坏了也是_400_invalid_json(self):
        cases = [
            "!!!notb64",
            "a",
            base64.b64encode(b"\xff\xfe").decode(),  # 解出来不是 UTF-8
            base64.b64encode(b"not json").decode(),
            base64.b64encode(b"[]").decode(),
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                handler.reset_rate_limits()
                response = handler.handler(make_event(GOOD, raw_body=raw, base64_body=True))
                self.assertEqual(response["statusCode"], 400)
                self.assertEqual(body_of(response)["error"]["code"], "invalid_json")

    def test_空对象_400_缺字段而不是_500(self):
        handler.reset_rate_limits()
        response = handler.handler(make_event(GOOD, raw_body="{}"))
        self.assertEqual(response["statusCode"], 400)
        self.assertEqual(body_of(response)["error"]["code"], "missing_field")
        self.assertIn("report_id", body_of(response)["error"]["message"])

    def test_缺必填字段逐条_400_并点名缺的是哪个(self):
        for name in ("report_id", "size_bytes", "sha256", "app_version", "platform"):
            for variant in ("absent", None, ""):
                with self.subTest(field=name, variant=variant):
                    payload = dict(GOOD)
                    if variant == "absent":
                        payload.pop(name)
                    else:
                        payload[name] = variant
                    handler.reset_rate_limits()
                    response = handler.handler(make_event(payload))
                    self.assertEqual(response["statusCode"], 400)
                    error = body_of(response)["error"]
                    self.assertEqual(error["code"], "missing_field")
                    self.assertIn(name, error["message"], "错误消息必须点名缺的是哪个字段")
                    self.assertNotIn("upload_url", body_of(response))


class ExpiryAndRepeatTest(IntakeTestCase):
    def test_预签名_60_秒有效的未来时间_且与对象键同一天(self):
        body = body_of(handler.handler(make_event(GOOD)))
        params = query_params(body["upload_url"])
        self.assertEqual(params["x-oss-expires"], str(handler.PRESIGN_EXPIRES_S))
        self.assertEqual(body["expires_in"], handler.PRESIGN_EXPIRES_S)
        issued = datetime.strptime(params["x-oss-date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        self.assertLessEqual(abs((now - issued).total_seconds()), 5, "x-oss-date 必须是签发时刻（UTC），不能是过去时间")
        expires_at = issued + timedelta(seconds=int(params["x-oss-expires"]))
        self.assertGreater(expires_at, now, "预签名 URL 的有效期必须指向未来")
        self.assertLessEqual((expires_at - now).total_seconds(), handler.PRESIGN_EXPIRES_S)
        # README 承诺：x-oss-date 与对象键的日期段同一天（UTC），跨零点不许错位
        self.assertEqual(body["object_key"].split("/")[1:4], issued.strftime("%Y/%m/%d").split("/"))

    def test_重复提交同一报告_对象键稳定_签名按秒确定(self):
        first = body_of(handler.handler(make_event(GOOD)))
        second = body_of(handler.handler(make_event(GOOD)))
        self.assertEqual(first["object_key"], second["object_key"])
        base = dict(
            report_id="rep_0123456789ab",
            size_bytes=1024,
            access_key_id="STS.NUtestAKID123",
            access_key_secret="secretXYZ+/=",
            security_token="CAIS-test-token",
            bucket="familiar-reports",
            region="cn-hangzhou",
        )
        moment = datetime(2025, 12, 16, 1, 23, 45, tzinfo=timezone.utc)
        url_same, _ = handler.presign_put(moment=moment, **base)
        self.assertEqual((url_same, _), handler.presign_put(moment=moment, **base))  # 同秒同参数幂等
        url_next_second, _ = handler.presign_put(moment=moment + timedelta(seconds=1), **base)
        self.assertNotEqual(url_same, url_next_second)  # 时间进签名，URL 不能跨秒复用

    def test_并发提交同一报告_只允许_200_或_429_且对象键唯一(self):
        os.environ["REPORT_RATE_LIMIT_PER_MINUTE"] = "50"
        handler.reset_rate_limits()
        ip = "198.51.100.40"
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(pool.map(lambda _: handler.handler(make_event(GOOD, ip=ip)), range(8)))
        codes = [r["statusCode"] for r in responses]
        self.assertTrue(all(code in (200, 429) for code in codes), f"并发下出现了非预期状态码：{codes}")
        keys = {body_of(r)["object_key"] for r in responses if r["statusCode"] == 200}
        self.assertEqual(len(keys), 1, f"同一个 report_id 并发提交产出了多个对象键：{keys}")
        for response in responses:
            if response["statusCode"] == 429:
                self.assertTrue(response["headers"]["Retry-After"].isdigit())


class EventShapeTest(IntakeTestCase):
    def test_合法的_bytes_与_str_事件都能签发(self):
        self.assertEqual(handler.handler(make_event(GOOD).encode())["statusCode"], 200)
        self.assertEqual(handler.handler(make_event(GOOD))["statusCode"], 200)

    def test_事件不是_JSON_对象时也回_400_invalid_event(self):
        """README 的契约是 400 invalid_event：``handler()`` 自己兜住 ``_parse_event`` 的 BadRequest，
        不让它冒到运行时变成 5xx/502 —— 客户端要拿到可读错误，这才算守住了边界。"""
        for bad in (42, "[]", "null", "not json", "true"):
            with self.subTest(event=bad):
                response = handler.handler(bad)
                self.assertEqual(response["statusCode"], 400)
                error = body_of(response)["error"]
                self.assertEqual(error["code"], "invalid_event")
                self.assertTrue(error["message"])
                self.assertNotIn("upload_url", error)
                self.assertNotIn("x-oss-signature", str(response))

    def test_空事件字典走到_404_不是_500(self):
        response = handler.handler({})
        self.assertEqual(response["statusCode"], 404)
        self.assertEqual(body_of(response)["error"]["code"], "not_found")


if __name__ == "__main__":
    unittest.main()
