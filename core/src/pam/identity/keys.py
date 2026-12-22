# 这台 Core 的 Noise 静态密钥（X25519）：第一次启动生成，存 <data_dir>/keys/noise.key（0600），私钥不离开本机。
# host_id = base32(sha256(公钥)[:10]) 小写，16 位：中继按它找到这台 Core；客户端登录时拿到公钥并钉住（proto/CONTRACT.md「Noise 通道」）。
# 用法：app.keys.noise_priv / app.keys.noise_pub / app.keys.host_id
from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from .noise import pub_bytes


class Keys:
    def __init__(self, data_dir: Path):
        f = data_dir / "keys" / "noise.key"
        if not f.is_file():
            f.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = f.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as w:
                w.write(X25519PrivateKey.generate().private_bytes_raw())
            tmp.replace(f)
        self.noise_priv = f.read_bytes()
        if len(self.noise_priv) != 32:
            raise ValueError(f"{f} 不是 32 字节的 X25519 私钥")
        self.noise_pub = pub_bytes(self.noise_priv)
        self.host_id = base64.b32encode(hashlib.sha256(self.noise_pub).digest()[:10]).decode().lower()

    @property
    def pub_b64(self) -> str:
        return base64.urlsafe_b64encode(self.noise_pub).decode().rstrip("=")
