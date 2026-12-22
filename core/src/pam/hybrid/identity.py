# Core 间专用身份：每节点派生密钥签名 Noise hello，令牌绑定握手公钥。
# 用法：Identity(app).accept(hello, remote_static)；本机只保存自己的 hybrid.node-key。
# 依赖：现有 Noise 静态密钥、显式 hybrid-keys/<node>.key。
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time

from ..identity.auth import AuthError

CORE_METHODS = frozenset({"tools.list", "tools.call", "tools.resume", "tools.ack", "tools.cancel", "tools.approve",
                          "sessions.claim", "sessions.renew", "sessions.release", "sessions.push", "sessions.snapshot",
                          "memory.flush", "forget.pull", "chat.stream", "chat.cancel"})
NODE = re.compile(r"[a-zA-Z0-9_-]{1,64}")


NONCE_KV = "hybrid.nonce."  # hybrid.nonce.<节点>.<随机数> = 过期时刻（签名一次性）


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def sign(key: bytes, body: dict) -> str:
    text = f"{body['node_id']}|{body['ts']}|{body['nonce']}|HELLO|/v1/noise|{digest(body)}"
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()


def proof(key: bytes, body: dict) -> str:
    return hmac.new(key, ("server|" + digest(body)).encode(), hashlib.sha256).hexdigest()


class Identity:
    def __init__(self, app):
        self.app, self.db, self.cfg = app, app.db, app.cfg
        self.db.ensure("CREATE TABLE IF NOT EXISTS hybrid_tokens (token_hash TEXT PRIMARY KEY,node_id TEXT NOT NULL,noise_pub TEXT NOT NULL,expires_at REAL NOT NULL)")

    def node_key(self, node_id: str) -> bytes:
        if not NODE.fullmatch(node_id):
            raise AuthError("unauthorized", "无效的 Familiar 身份")
        path = self.cfg.data_dir / "hybrid-keys" / f"{node_id}.key"
        try:
            key = bytes.fromhex(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            raise AuthError("unauthorized", "Familiar 尚未配对") from None
        if len(key) != 32:
            raise AuthError("unauthorized", "Familiar 密钥格式错误")
        return key

    def accept(self, auth: dict, remote_static: bytes) -> tuple[dict, dict]:
        if not self.app.modules.enabled("desk_hybrid"):
            raise AuthError("unauthorized", "桌面混合执行未启用")
        body = {k: auth.get(k) for k in ("node_id", "ts", "nonce", "client_pub", "server_pub")}
        if (not isinstance(body["ts"], int) or abs(time.time() - body["ts"]) > 120 or
                not isinstance(body["nonce"], str) or not re.fullmatch(r"[a-f0-9]{32}", body["nonce"]) or
                body["client_pub"] != b64(remote_static) or body["server_pub"] != self.app.keys.pub_b64):
            raise AuthError("unauthorized", "Familiar 签名已过期或公钥不匹配")
        self.app.auth._check_removed(str(body["node_id"]), False)
        key = self.node_key(str(body["node_id"] or ""))
        if not hmac.compare_digest(sign(key, body), str(auth.get("signature") or "")):
            raise AuthError("unauthorized", "Familiar 签名无效")
        t = time.time()
        token = "pct_" + secrets.token_urlsafe(32)
        with self.db.write() as c:
            if self.db.kv_get(f"hybrid.nonce.{body['node_id']}.{body['nonce']}") is not None:
                raise AuthError("unauthorized", "Familiar 签名已使用")
            self.db.kv_set(f"hybrid.nonce.{body['node_id']}.{body['nonce']}", str(t + 120))
            for k, v in self.db.kv_scan(NONCE_KV):  # 过期的顺手清（同一个事务里）
                try:
                    expired = float(v) < t
                except ValueError:
                    expired = True
                if expired:
                    self.db.kv_del(NONCE_KV + k[len(NONCE_KV):])
            c.execute("DELETE FROM hybrid_tokens WHERE expires_at<?", (t,))
            c.execute("INSERT INTO hybrid_tokens VALUES(?,?,?,?)", (hashlib.sha256(token.encode()).hexdigest(), body["node_id"], body["client_pub"], t + 86400))
        self.app.auth.upsert_device(body["node_id"], "macos", str(body["node_id"]))
        who = {"node_id": body["node_id"], "platform": "core", "display_name": body["node_id"], "noise_pub": body["client_pub"]}
        return who, {"access_token": token, "expires_in": 86400, "server_proof": proof(key, body)}

    def check_access(self, token: str) -> dict:
        row = self.db.one("SELECT * FROM hybrid_tokens WHERE token_hash=? AND expires_at>?", (hashlib.sha256(token.encode()).hexdigest(), time.time()))
        if not row or not self.app.modules.enabled("desk_hybrid"):
            raise AuthError("unauthorized", "Familiar 凭据无效或已过期")
        dev = self.app.auth.device(row["node_id"])
        if not dev or dev.get("removed_at"):
            raise AuthError("device_removed", "这台 Familiar 未配对或已被移除")
        return {"node_id": row["node_id"], "platform": "core", "display_name": row["node_id"], "noise_pub": row["noise_pub"]}
