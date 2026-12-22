"""scope-12306 ticket.py query：24:00 发车不崩、stdout 带窗口内摘要（≤3KB）。
用 12306 leftTicket 的行格式（| 分隔 ≥33 列）做的录制式响应，不访问公网。"""
import importlib.util
import io
import json
import re
from contextlib import redirect_stdout
from pathlib import Path

import pytest
# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)

SCRIPT = Path(__file__).resolve().parents[1] / "catalog" / "inspiration" / "scope-12306" / "scripts" / "ticket.py"
spec = importlib.util.spec_from_file_location("ticket_regress", SCRIPT)
ticket = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ticket)

STATIONS = "@bjn|北京南|VNP|beijingnan|bjn|0@shh|上海虹桥|AOH|shanghaihongqiao|shhq|1"


def row(train, depart, run, date="20261120", seat2="有", bookable="Y"):
    f = [""] * 36
    f[1], f[2], f[3], f[6], f[7], f[8], f[10], f[11], f[13] = "预订", "NO" + train, train, "VNP", "AOH", depart, run, bookable, date
    f[16], f[17], f[30], f[31], f[35] = "01", "02", seat2, "5", "OM9"
    return "|".join(f)


class FakeClient:
    def __init__(self, rows, names=None):
        self.rows, self.log, self.price_calls = rows, [], 0

    def get(self, path, params=None):
        if path.endswith("station_name.js"):
            return STATIONS.encode()
        if "queryTicketPrice" in path:
            self.price_calls += 1
            return json.dumps({"data": {"O": "¥553.0", "M": "¥933.0"}}).encode()
        if path.startswith("leftTicket/query"):
            return json.dumps({"status": True, "data": {"result": self.rows, "map": {"VNP": "北京南", "AOH": "上海虹桥"}}}).encode()
        return b""


def req(**extra):
    return {"schema_version": 1, "passengers": ["traveler-1"], "travel_date": "2026-11-20", "origin": "北京南",
            "destination": "上海虹桥", "seat_preferences": ["二等座"], "deadline": "2099-01-01T00:00:00+00:00", **extra}


def test_midnight_departure_does_not_crash_query():
    rows = [row("G1", "07:00", "04:28"), row("G9999", "24:00", "05:00")]
    res = ticket.query_official(ticket.validate_request(req()), "h", FakeClient(rows))
    by = {t["train_no"]: t for t in res["trains"]}
    assert by["G9999"]["departure_at"].startswith("2026-11-21T00:00:00")  # 24:00 = 次日 0 点
    assert by["G9999"]["arrival_at"].startswith("2026-11-21T05:00:00")
    assert by["G1"]["departure_at"].startswith("2026-11-20T07:00:00")


def test_malformed_row_time_is_skipped_not_fatal():
    rows = [row("G1", "07:00", "04:28"), row("GX", "abc", "04:28"), row("GY", "08:00", "x"), row("GZ", "08:00", "04:00", date="bad")]
    res = ticket.query_official(ticket.validate_request(req()), "h", FakeClient(rows))
    assert [t["train_no"] for t in res["trains"]] == ["G1"]


def test_window_compares_minutes_and_midnight_train_is_outside_default_window():
    c = FakeClient([row("G9999", "24:00", "05:00"), row("G2", "23:30", "04:00")])
    ticket.query_official(ticket.validate_request(req()), "h", c)
    assert c.price_calls == 1  # 24:00 不在 00:00–23:59 窗口内，不查票价


def run_main(tmp_path, request, rows, monkeypatch):
    inp = tmp_path / "REQUEST.json"
    inp.write_text(json.dumps(request), encoding="utf-8")
    monkeypatch.setattr(ticket, "Official", lambda *a, **k: FakeClient(rows))
    out, raw = tmp_path / "RESULTS.json", tmp_path / "RAW.json"
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = ticket.main(["query", "--input", str(inp), "--out", str(out), "--raw-out", str(raw), "--run-id", "r1"])
    return code, buf.getvalue(), out, raw


def test_query_stdout_has_window_summary_sorted_and_filtered(tmp_path, monkeypatch):
    rows = [row("G3", "10:00", "04:30"), row("G1", "07:00", "04:28"), row("G5", "15:00", "04:30"), row("G2", "08:30", "04:30", seat2="无")]
    code, stdout, out, raw = run_main(tmp_path, req(depart_after="07:30", depart_before="12:00"), rows, monkeypatch)
    assert code == 0 and out.exists() and raw.exists()  # 原始数据照常落盘
    assert json.loads(out.read_text())["trains"].__len__() == 4
    first, *lines = stdout.strip().splitlines()
    assert json.loads(first)["status"] == "queried"
    body = "\n".join(lines)
    assert "G2" in body and "G3" in body and "G1" not in body and "G5" not in body
    assert body.index("G2") < body.index("G3")  # 按发车时间
    assert "二等座有¥553.0" in body or "二等座无" in body
    assert len(stdout.encode("utf-8")) <= 3072


def test_summary_is_capped_at_3kb_and_says_how_many_left(tmp_path, monkeypatch):
    rows = [row(f"G{i}", f"{6 + i // 60:02d}:{i % 60:02d}", "04:00") for i in range(300)]
    code, stdout, *_ = run_main(tmp_path, req(), rows, monkeypatch)
    assert code == 0 and len(stdout.encode("utf-8")) <= 3072
    assert re.search(r"还有 \d+ 趟没列", stdout)


def test_skill_docs_point_to_the_stdout_summary():
    root = Path(__file__).resolve().parents[1] / "src" / "pam" / "prompts" / "blocks" / "venue" / "phone_ready.md"
    text = root.read_text(encoding="utf-8")
    assert "stdout" in text and "RESULTS.json" in text
