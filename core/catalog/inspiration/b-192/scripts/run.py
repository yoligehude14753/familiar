# Build bounded read-only Lark commands and normalize their actual exports.
# Run: python3 -I run.py --scope SCOPE.json [--export RESPONSE.json] --out NEW_DIR
# Requires Python 3.11. Does not connect, install, send, or download attachments.
import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path


def prepare(scope):
    if scope.get("identity") not in ("user", "bot"):
        raise ValueError("identity must explicitly be user or bot")
    chats = scope.get("chat_ids", [])
    if not chats or any(not isinstance(c, str) or not c.startswith("oc_") or c == "oc_xxx" for c in chats):
        raise ValueError("supply actual authorized chat_ids, not placeholders")
    start, end = (datetime.fromisoformat(scope[k]) for k in ("start", "end"))
    if start.tzinfo is None or end.tzinfo is None or end <= start:
        raise ValueError("start/end require offsets and a positive interval")
    pages = scope.get("page_limit", 5)
    if type(pages) is not int or not 1 <= pages <= 40:
        raise ValueError("page_limit must be 1..40")
    return ["lark-cli", "im", "+messages-search", "--as", scope["identity"],
            "--query", scope.get("query", ""), "--chat-id", ",".join(chats),
            "--start", scope["start"], "--end", scope["end"],
            "--page-limit", str(pages), "--format", "json"]


def normalize(raw, scope):
    if not isinstance(raw, dict) or raw.get("ok") is False or raw.get("code", 0) != 0 or raw.get("error"):
        raise ValueError("export is an error or unrecognized response, not an empty success")
    data = raw.get("data", raw)
    if not isinstance(data, dict):
        raise ValueError("export data must be an object")
    rows = data.get("items", data.get("messages"))
    if not isinstance(rows, list) or type(data.get("has_more")) is not bool:
        raise ValueError("require explicit items/messages and boolean has_more, verify installed CLI format")
    seen, messages, threads = set(), [], set()
    for row in rows:
        if not isinstance(row, dict) or any(row.get(k) in (None, "") for k in ("message_id", "chat_id", "create_time", "sender", "content")):
            raise ValueError("message lacks citation fields")
        if row["chat_id"] not in scope["chat_ids"]:
            raise ValueError("export contains a chat outside the explicit authorized scope")
        if row["message_id"] in seen:
            continue
        seen.add(row["message_id"])
        messages.append(row)
        if row.get("thread_id"):
            threads.add(row["thread_id"])
    followups = [["lark-cli", "im", "+threads-messages-list", "--as", scope["identity"],
                  "--thread", thread, "--format", "json"] for thread in sorted(threads)]
    return {"messages": messages, "has_more": data["has_more"], "page_token": data.get("page_token"),
            "scope_complete": False, "search_truncated": data["has_more"],
            "thread_commands_not_executed": followups,
            "limits": ["search results do not prove complete conversation history", "attachments are references only", "thread replies must be supplied separately"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", type=Path, required=True)
    parser.add_argument("--export", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        scope = json.loads(args.scope.read_text(encoding="utf-8"))
        result = {"command_not_executed": prepare(scope), "run_id": None}
        if args.export:
            result.update(normalize(json.loads(args.export.read_text(encoding="utf-8")), scope))
            result["export_sha256"] = hashlib.sha256(args.export.read_bytes()).hexdigest()
        args.out.mkdir(parents=True, exist_ok=False)
        (args.out / "context.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"status": "local_export_validated" if args.export else "command_prepared", "output": str(args.out / "context.json"), "run_id": None}))
    except (ValueError, KeyError, OSError, TypeError) as exc:
        parser.exit(2, f"blocked: {exc}\n")


if __name__ == "__main__":
    main()
