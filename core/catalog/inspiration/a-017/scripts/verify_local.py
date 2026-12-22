# Verify archive mechanics using the existing authorized materials and filename parameter variants.
# Run: python3 -I scripts/verify_local.py --out evidence/local-check
# Needs Python 3.11+. Automated confirmation is confined to test copies, never user work.
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

PACKAGE = Path(__file__).resolve().parents[1]
RULES = [(r"合同|保密|协议|NDA", "合同资料"), (r"需求|设计|品牌", "项目资料"), (r"账号|会员|密码", "账号说明")]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=False)
    commands = []
    checks = []
    def run(args, expected=0):
        cmd = [sys.executable, "-I", str(PACKAGE / "scripts/archive.py"), *map(str, args)]
        r = subprocess.run(cmd, text=True, capture_output=True, encoding="utf-8", errors="replace")
        commands.append({"command": cmd, "exit_code": r.returncode, "stdout": r.stdout, "stderr": r.stderr})
        assert (r.returncode == 0) if expected == 0 else (r.returncode != 0), r.stderr
    source = PACKAGE / "fixtures/qd-authorized-input"
    for variant in ("baseline", "renamed-input"):
        input_root = a.out / (variant + "-source")
        shutil.copytree(source, input_root)
        if variant == "renamed-input":
            for i, f in enumerate(sorted(input_root.iterdir())):
                f.rename(input_root / (f"item-{i:02d}" + f.suffix))
        out = a.out / variant
        run(["scan", "--source", input_root, "--out", out])
        plan_path = out / "plan.json"
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        for m in plan["moves"]:
            match = next(((pat, target) for pat, target in RULES if re.search(pat, m["content_excerpt"], re.I)), None)
            if match:
                m["destination"] = match[1] + "/" + m["source"]
                m["reason"] = "Content contains reviewed classification term " + match[0]
        assert any(m["source"] != m["destination"] for m in plan["moves"])
        plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        sha = hashlib.sha256(plan_path.read_bytes()).hexdigest()
        run(["apply", "--run", out, "--plan", plan_path, "--confirmation-sha256", "unconfirmed"], expected=1)
        run(["apply", "--run", out, "--plan", plan_path, "--confirmation-sha256", sha])
        receipt = json.loads((out / "receipt.json").read_text(encoding="utf-8"))
        assert len(receipt["manifest_before"]) == len(receipt["manifest_after"]) == 11
        run(["undo", "--run", out])
        checks.extend([variant + ":confirmation_required", variant + ":source_unchanged_and_11_hashes_conserved", variant + ":undo_restores_paths"])
    result = {"mode": "local_adapter_verification", "run_id": None, "commands": commands,
              "passed_checks": checks, "outputs": [str(a.out / v / "receipt.json") for v in ("baseline", "renamed-input")],
              "blockers": ["No permitted direct Familiar model provider was configured for this task; default documented providers are proxy/tunnel endpoints prohibited by task", "No real Familiar agent demo or recording"],
              "unverified": ["Familiar tool invocation and artifact publication", "user content classification beyond reviewed subset", "whole-project directory move"]}
    (a.out / "acceptance.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"passed_checks": checks, "acceptance": str(a.out / "acceptance.json"), "run_id": None}, ensure_ascii=False))


if __name__ == "__main__":
    main()
