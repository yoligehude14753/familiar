"""flight_search 自带技能：用固定样例响应测解析、共享码合并、城市展开、窗口外降级、错误分类，不访问公网。
样例形状取自 2026-11-20 在 daheng 上读 FlightStats 航线页的真实返回（只留必要字段）。"""
import importlib.machinery
import importlib.util
import json
import urllib.error
from argparse import Namespace
from datetime import date
from pathlib import Path

import pytest

from pam.tools.skills.skills import Skills

SKILL = Path(__file__).resolve().parents[1] / "src" / "pam" / "seeds" / "skills" / "flight_search"
# 脚本不带 .py 后缀：它是独立程序，不是 Core 模块（带 .py 会被单元登记表当成 pam 包里的模块）
spec = importlib.util.spec_from_loader("flight_search_script", importlib.machinery.SourceFileLoader("flight_search_script", str(SKILL / "scripts" / "flight")))
fl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fl)
TODAY = date(2026, 11, 20)


def row(fs, num, dep, arr, operated=None):
    return {"sortTime": "x", "departureTime": {"time24": dep}, "arrivalTime": {"time24": arr},
            "carrier": {"fs": fs, "name": "N", "flightNumber": num}, "operatedBy": operated}


def page(rows):
    data = {"props": {"initialState": {"flightTracker": {"route": {"flights": rows}}}}}
    return "<html><script>__NEXT_DATA__ = " + json.dumps(data) + "\n</script></html>"


PKX_ROWS = [row("MF", "8393", "07:00", "10:55"), row("3U", "2497", "07:00", "10:55", "Operated by Xiamen Airlines 8393"),
            row("NS", "8393", "07:00", "10:55", "Operated by Xiamen Airlines"),
            row("MU", "6377", "07:25", "11:35"), row("CZ", "8869", "07:25", "11:45")]
PEK_ROWS = [row("CA", "1353", "06:40", "10:45"), row("CA", "1301", "23:50", "03:55")]

def args(**kw):
    base = dict(origin="北京", destination="三亚", date="2026-11-21", depart_after=None, depart_before=None, timeout=1, out=None)
    return Namespace(**{**base, **kw})


@pytest.fixture
def net(monkeypatch):
    calls = []

    def fake(url, timeout):
        calls.append(url)
        if "route/PEK/SYX" in url:
            return page(PEK_ROWS)
        if "route/PKX/SYX" in url:
            return page(PKX_ROWS)
        raise fl.QueryError("network", "unexpected " + url)

    monkeypatch.setattr(fl, "fetch", fake)
    return calls


def test_codeshares_fold_into_operating_flight_and_overnight_flagged():
    out = fl.parse_flightstats(page(PKX_ROWS + PEK_ROWS), "PKX", "SYX", "2026-11-21")
    by = {f["flight"]: f for f in out}
    assert by["MF8393"]["codeshares"] == ["3U2497", "NS8393"] and "3U2497" not in by and "NS8393" not in by
    assert by["CA1353"]["airline"] == "国航" and by["CA1301"]["arrive_next_day"] is True
    assert [f["depart"] for f in out] == sorted(f["depart"] for f in out)


def test_city_expands_to_all_airports_and_merges(net):
    res = fl.query(args(), TODAY)
    assert res["source"] == "flightstats" and sorted(net) == sorted(
        f"https://www.flightstats.com/v2/flight-tracker/route/{o}/SYX/?year=2026&month=11&date=21" for o in ("PEK", "PKX"))
    assert {f["origin"] for f in res["flights"]} == {"PEK", "PKX"} and res["flights"][0]["flight"] == "CA1353"
    assert any("价格" in s for s in res["limits"])  # 价格口径写进结果
    assert "price" not in json.dumps(res).lower()  # 没有任何编造的价格字段


def test_time_window_and_airport_code(net):
    res = fl.query(args(origin="PKX", depart_after="07:10"), TODAY)
    assert [f["flight"] for f in res["flights"]] == ["CZ8869", "MU6377"]
    with pytest.raises(fl.QueryError) as e:
        fl.query(args(origin="PKX", depart_after="23:00"), TODAY)
    assert e.value.klass == "no_flights"


def test_date_beyond_window_is_reported_not_substituted(net):
    with pytest.raises(fl.QueryError) as e:
        fl.query(args(origin="PEK", date="2026-12-15"), TODAY)
    assert e.value.klass == "out_of_window" and "购票 App" in str(e.value) and not net  # 不请求、不拿今天的班次顶替


@pytest.mark.parametrize("klass", ["blocked", "network", "parse"])
def test_source_down_reports_not_found_and_never_invents(monkeypatch, klass):
    def fake(url, timeout):
        raise fl.QueryError(klass, "x")

    monkeypatch.setattr(fl, "fetch", fake)
    with pytest.raises(fl.QueryError) as e:
        fl.query(args(origin="PEK"), TODAY)
    assert e.value.klass == klass


def test_one_airport_failing_is_disclosed(monkeypatch):
    def fake(url, timeout):
        if "route/PKX" in url:
            raise fl.QueryError("blocked", "403")
        return page(PEK_ROWS)

    monkeypatch.setattr(fl, "fetch", fake)
    res = fl.query(args(), TODAY)
    assert {f["origin"] for f in res["flights"]} == {"PEK"} and "PKX-SYX 这次没查到" in res["skipped_pairs"][0]
    assert "PKX-SYX 这次没查到" in fl.summary(res)


def test_no_second_source_in_script():
    src = (SKILL / "scripts" / "flight").read_text(encoding="utf-8")
    assert "flightaware" not in src.lower() and "reference" not in src


@pytest.mark.parametrize("kw,klass", [(dict(origin="火星"), "bad_input"), (dict(date="明天"), "bad_input"), (dict(date="2026-11-01"), "bad_input"),
                                      (dict(destination="北京"), "bad_input"), (dict(depart_after="6点"), "bad_input")])
def test_bad_input(net, kw, klass):
    with pytest.raises(fl.QueryError) as e:
        fl.query(args(**kw), TODAY)
    assert e.value.klass == klass and not net


def test_fetch_classifies_http_and_network(monkeypatch):
    def boom(code):
        def f(req, timeout):
            raise urllib.error.HTTPError(req.full_url, code, "x", {}, None)
        return f

    for code, klass in ((403, "blocked"), (432, "blocked"), (429, "blocked"), (500, "network")):
        monkeypatch.setattr(fl.urllib.request, "urlopen", boom(code))
        with pytest.raises(fl.QueryError) as e:
            fl.fetch("https://x.example/a", 1)
        assert e.value.klass == klass

    def down(req, timeout):
        raise urllib.error.URLError("dns")

    monkeypatch.setattr(fl.urllib.request, "urlopen", down)
    with pytest.raises(fl.QueryError) as e:
        fl.fetch("https://x.example/a", 1)
    assert e.value.klass == "network"


def test_garbage_page_is_parse_error():
    with pytest.raises(fl.QueryError) as e:
        fl.parse_flightstats("<html>Challenge Validation</html>", "PEK", "SYX", "2026-11-21")
    assert e.value.klass == "parse"


def test_summary_is_small_and_cli_exit_codes(net, tmp_path, capsys, monkeypatch):
    res = fl.query(args(), TODAY)
    assert len(fl.summary(res).encode()) <= 3000 and "CA1353 国航 06:40→10:45" in fl.summary(res) and "(+1)" in fl.summary(res)
    monkeypatch.setattr(fl, "query", lambda a: (_ for _ in ()).throw(fl.QueryError("blocked", "no")))
    assert fl.main(["query", "--from", "北京", "--to", "三亚", "--date", "2026-11-21"]) == 2
    err = capsys.readouterr().err
    assert "flight-query: blocked: no" in err and "请以购票 App 为准" in err


def test_skill_files_pass_the_repo_skill_validator():
    from pam.base import yamlish

    desc = yamlish.loads((SKILL / "skill.yaml").read_text(encoding="utf-8"))
    assert Skills.validate(desc, (SKILL / "SKILL.md").read_text(encoding="utf-8")) == []
    assert desc["name"] == "flight_search" and desc["builtin"] is True


def test_skill_body_uses_the_free_mcp_services_for_flights():
    """D10：正文淘汰 FlightStats，查班次先走 mcp.fli.*、再走 mcp.routeanyday.*，订票 app_hint 写美团。"""
    body = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert "mcp.fli." in body and "mcp.routeanyday." in body
    assert body.index("mcp.fli.") < body.index("mcp.routeanyday.")  # 先 Fli，再 RouteAnyDay
    assert "flightstats" not in body.lower() and "scripts/flight" not in body  # 老来源和自带脚本都不再是路径
    assert "`app_hint` 写美团" in body and "携程" not in body


def test_script_never_touches_booking_or_login():
    src = (SKILL / "scripts" / "flight").read_text(encoding="utf-8")
    assert "POST" not in src and "login" not in src.lower().replace("不登录", "") and "data=" not in src
