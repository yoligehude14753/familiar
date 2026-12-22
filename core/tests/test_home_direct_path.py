import json
import os
from pathlib import Path
import subprocess


SCRIPT = Path(__file__).resolve().parents[2] / "ops/home_direct_path.sh"


def test_ddns_disables_proxy_even_when_ip_unchanged(tmp_path):
    source = SCRIPT.read_text().split("<<'DD'\n", 1)[1].split("\nDD\n", 1)[0]
    script = tmp_path / "ddns.sh"
    script.write_text(source)
    (tmp_path / "ddns.env").write_text(
        f'SITE=home.example.com\nZONE=example.com\nIP_SOURCES=https://fake/ip\nLOG_FILE={tmp_path}/ddns.log\n'
    )
    (tmp_path / "cf.token").write_text("not-a-real-token")
    curl = tmp_path / "curl"
    curl.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["CALLS"]).open("a") as f:
    f.write(json.dumps(args) + "\\n")
if "https://fake/ip" in args:
    print("203.0.113.10")
elif "PUT" in args:
    body = json.loads(args[args.index("--data") + 1])
    assert body["proxied"] is False
    print(json.dumps({"success": True}))
elif any("dns_records?" in a for a in args):
    print(json.dumps({"success": True, "result": [{"id": "record", "content": "203.0.113.10", "proxied": True}]}))
else:
    print(json.dumps({"success": True, "result": [{"id": "zone"}]}))
''')
    curl.chmod(0o755)
    calls = tmp_path / "calls"
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "C": str(tmp_path),
           "STATE": str(tmp_path / "state"), "CALLS": str(calls)}
    result = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert any("PUT" in json.loads(line) for line in calls.read_text().splitlines())
    assert "not-a-real-token" not in calls.read_text()
    calls.write_text("")
    assert subprocess.run(["bash", str(script)], env=env).returncode == 0
    assert len(calls.read_text().splitlines()) == 1


def test_caddy_validation_loads_token(tmp_path):
    binary = tmp_path / ".local/bin/caddy-familiar"
    binary.parent.mkdir(parents=True)
    binary.write_text('#!/bin/bash\n[ "$CF_API_TOKEN" = "not-a-real-token" ]\n')
    binary.chmod(0o755)
    (tmp_path / "cf.token").write_text("not-a-real-token")
    block = SCRIPT.read_text().split('CF_API_TOKEN="$(cat "$C/cf.token")"', 1)[1].split('\nsystemctl --user daemon-reload', 1)[0]
    env = {**os.environ, "HOME": str(tmp_path), "C": str(tmp_path)}
    env.pop("CF_API_TOKEN", None)
    result = subprocess.run(["bash", "-eu", "-c", 'CF_API_TOKEN="$(cat "$C/cf.token")"' + block],
                            env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
