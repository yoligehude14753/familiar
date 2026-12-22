#!/usr/bin/env python3
"""Minimal App Store Connect API client (JWT ES256), for one-off account setup.

Usage:
  asc.py [--env ops/secrets/asc.env] GET /v1/apps
  asc.py POST /v1/bundleIds '{"data": {...}}'
  asc.py PATCH /v1/... '<json>'   |   asc.py DELETE /v1/...

Reads ASC_ISSUER_ID, ASC_KEY_ID, ASC_KEY_PATH from the env file (or the process
environment). Prints only the response body; never the key or the token.
Needs the `cryptography` package (core/.venv has it).
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

API = "https://api.appstoreconnect.apple.com"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def load_env(path: str | None) -> dict[str, str]:
    env = dict(os.environ)
    if path and os.path.exists(path):
        base = os.path.dirname(os.path.abspath(path))
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
        kp = env.get("ASC_KEY_PATH", "")
        if kp and not os.path.isabs(kp) and not os.path.exists(kp):
            for cand in (os.path.join(base, kp), os.path.join(base, os.path.basename(kp))):
                if os.path.exists(cand):
                    env["ASC_KEY_PATH"] = cand
                    break
    return env


def token(env: dict[str, str]) -> str:
    if env.get("ASC_KEY_P8"):
        pem = env["ASC_KEY_P8"].encode()
    else:
        pem = open(os.path.expanduser(env["ASC_KEY_PATH"]), "rb").read()
    key = serialization.load_pem_private_key(pem, password=None)
    header = {"alg": "ES256", "kid": env["ASC_KEY_ID"], "typ": "JWT"}
    now = int(time.time())
    payload = {"iss": env["ASC_ISSUER_ID"], "iat": now, "exp": now + 1000, "aud": "appstoreconnect-v1"}
    signing_input = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(payload).encode())}"
    der = key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return f"{signing_input}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def call(env: dict[str, str], method: str, path: str, body: str | None = None) -> tuple[int, str]:
    url = path if path.startswith("http") else API + path
    req = urllib.request.Request(url, method=method, data=body.encode() if body else None)
    req.add_header("Authorization", "Bearer " + token(env))
    if body:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def main(argv: list[str]) -> int:
    env_path = None
    if len(argv) > 1 and argv[0] == "--env":
        env_path, argv = argv[1], argv[2:]
    if not argv:
        print(__doc__)
        return 2
    method, path = argv[0].upper(), argv[1]
    body = argv[2] if len(argv) > 2 else None
    status, text = call(load_env(env_path), method, path, body)
    print(f"HTTP {status}", file=sys.stderr)
    print(text)
    return 0 if status < 400 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
