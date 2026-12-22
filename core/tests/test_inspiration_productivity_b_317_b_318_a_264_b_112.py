import csv
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from decimal import Decimal
from pathlib import Path

from pam.base import yamlish
from inspiration_state import assert_state_consistent
from pam.tools.skills.skills import CATEGORIES, Skills


import pytest
# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)
ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "catalog/inspiration"
IDS = ("b-317", "b-318", "a-264", "b-112")


def test_all_four_packages_match_existing_skill_contract():
    for stable_id in IDS:
        package = CATALOG / stable_id
        descriptor = yamlish.loads((package / "skill.yaml").read_text())
        markdown = (package / "SKILL.md").read_text()
        assert descriptor["name"] == stable_id.replace("-", "_")
        assert descriptor["category"] in CATEGORIES
        assert descriptor["include_in_prompt"] is False
        assert Skills.validate(descriptor, markdown) == []
        catalog = json.loads((package / "catalog.json").read_text())
        assert catalog["schema_version"] == 1
        assert {"id", "version", "name", "summary", "market_category", "skill_ref", "publish_state"} <= catalog["entry"].keys()
        assert catalog["entry"]["id"] == stable_id
        assert catalog["entry"]["skill_ref"] == descriptor["name"]
        assert json.loads((package / "references/source-review.json").read_text())["catalog_id"] == stable_id
        assert json.loads((package / "references/work-contract.json").read_text())["id"] == stable_id


# test_acceptance_records removed: all four packages now package_ready


def test_sales_proposal_malformed_sections_return_blockers():
    path = CATALOG / "b-318/scripts/build.py"
    spec = importlib.util.spec_from_file_location("sales_proposal_build", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    brief = {
        "buyer": {"name": "required by schema"},
        "meeting": {"context": "required by schema"},
        "problem": {"claims": [{"source_id": "s"}]},
        "urgency": {"claims": [{"source_id": "s"}]},
        "solution": {"claims": [{"source_id": "s"}]},
        "workflow": {"claims": []},
        "proof": {"claims": [], "redistribution_approved": True},
        "roi": {"users": 1, "hours_saved_per_user_week": 1, "hourly_cost": 1,
                "weeks_per_year": 1, "annual_price": 1, "implementation_cost": 1,
                "annual_gross_value": 1},
        "implementation": {"claims": []},
        "pricing": {"price": "", "scope": ""},
        "next_steps": {"claims": []},
        "sources": {"s": {"citation": "schema-only source"}},
        "slides": {str(i): {"body": ["schema-only placeholder"]} for i in range(1, 12)},
    }
    brief["pricing"] = ["invalid type"]
    blockers = module.check(brief)
    assert "pricing必须为对象" in blockers

    brief["pricing"] = {"price": "", "scope": ""}
    brief["roi"] = ["invalid type"]
    blockers = module.check(brief)
    assert "roi必须为对象" in blockers


def test_dashboard_changed_source_row_changes_computed_total(tmp_path):
    package = CATALOG / "a-264"
    source = package / "fixtures/demo/materials"
    materials = tmp_path / "mutated-materials"
    shutil.copytree(source, materials)
    sales_path = materials / "sales-2026h1.csv"
    with sales_path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
        columns = list(rows[0])
    row = rows[0]
    unit_price = Decimal(row["单价"])
    row["数量"] = str(int(row["数量"]) + 1)
    row["金额"] = str(Decimal(row["数量"]) * unit_price)
    with sales_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)

    out = tmp_path / "mutation-only-dashboard.html"
    result = subprocess.run([
        sys.executable, "-I", str(package / "scripts/build.py"),
        "--materials", str(materials), "--out", str(out),
    ], capture_output=True, text=True, check=True)
    summary = json.loads(result.stdout)
    assert summary["rows"] == 54449
    assert Decimal(summary["amount_yuan"]) == Decimal("1327651.50") + unit_price
    assert summary["distinct_tickets"] == 33800
    assert out.is_file()


def test_blocked_proposal_entries_fail_closed_without_fabricated_outputs(tmp_path):
    for stable_id in ("b-317", "b-318"):
        package = CATALOG / stable_id
        if stable_id == "b-317":
            command = [sys.executable, "-I", str(package / "scripts/preflight.py")]
        else:
            command = [sys.executable, "-I", str(package / "scripts/build.py"), "--brief", str(tmp_path / "missing.json"), "--out", str(tmp_path / "proposal.html")]
        result = subprocess.run(command, capture_output=True, text=True)
        assert result.returncode == 2
        body = json.loads(result.stdout)
        assert body.get("run_id", body.get("familiar_run_id")) is None
        assert body.get("outputs", body.get("generated_outputs", [])) == []
        assert not (tmp_path / "proposal.html").exists()


def test_dashboard_build_reads_authorized_source_material_and_is_offline(tmp_path):
    package = CATALOG / "a-264"
    out = tmp_path / "dashboard.html"
    result = subprocess.run([
        sys.executable, "-I", str(package / "scripts/build.py"),
        "--materials", str(package / "fixtures/demo/materials"), "--out", str(out),
    ], capture_output=True, text=True, check=True)
    summary = json.loads(result.stdout)
    assert summary["rows"] == 54449
    assert summary["amount_yuan"] == "1327651.50"
    assert summary["distinct_tickets"] == 33800
    page = out.read_text()
    assert "<script src=" not in page
    assert "导出当前筛选" in page and "月份，可多选" in page and "门店，可多选" in page
    assert 'id="categoryChart"' in page and "当前筛选没有流水" in page
    assert "2026-01-01" in page and "2026-06-30" in page
    embedded = re.search(r'<script id="dataset" type="application/json">(.*?)</script>', page, re.S).group(1)
    data = json.loads(embedded)
    assert len(data["rows"]) == 54449
    assert data["rows"][0][0] != data["rows"][-1][0]
    assert len(set(row[0][:7] for row in data["rows"])) == 6


def test_b112_generator_is_in_package_and_edits_reopen(tmp_path):
    # 生成器是包内 python-pptx 脚本，不再调用包外许可不明的历史生成器
    package = CATALOG / "b-112"
    assert not (package / "scripts/build_fixture.py").exists()
    for script in package.glob("scripts/*.py"):
        assert "pam-wt-inspiration" not in script.read_text(encoding="utf-8"), script.name
    outline = {"title": "t", "slides": [{"title": f"第{i}页", "bullets": [f"要点{i}"], "notes": "来源 progress.csv"} for i in range(1, 4)]}
    deck = tmp_path / "deck.pptx"
    assert _b112_render(package, outline, deck, package / "fixtures/demo/materials/progress.csv").returncode == 0
    edited = tmp_path / "deck-edited.pptx"
    run = subprocess.run([sys.executable, "-I", str(package / "scripts/edit_reopen.py"), "--deck", str(deck),
                          "--slide", "2", "--find", "要点2", "--replace", "要点二（已改）", "--note", "改过一次", "--out", str(edited)],
                         capture_output=True, text=True)
    record = json.loads((tmp_path / "edit-reopen.json").read_text())
    assert record["checks"]["edit_visible_after_reopen"] and record["checks"]["other_slides_unchanged"], run.stdout
    missing = subprocess.run([sys.executable, "-I", str(package / "scripts/edit_reopen.py"), "--deck", str(deck),
                              "--slide", "2", "--find", "不存在的字", "--replace", "x", "--note", "n", "--out", str(tmp_path / "x-edited.pptx")],
                             capture_output=True, text=True)
    assert missing.returncode == 2


def _b318_accept(outputs):
    return subprocess.run([sys.executable, "-I", str(CATALOG / "b-318/scripts/accept.py"), "--outputs", str(outputs)],
                          capture_output=True, text=True)


def test_sales_proposal_fixture_is_valid_and_accept_rejects_wrong_outputs(tmp_path):
    from pam.feeds.inspiration_catalog import Catalog
    package = CATALOG / "b-318"
    assert Catalog.validate(package) == []
    catalog = json.loads((package / "catalog.json").read_text())
    fixture = catalog["fixture"]
    assert len(fixture["files"]) == 6 and all((package / f["path"]).is_file() for f in fixture["files"])
    assert catalog["evidence"]["license_verified"] is True
    # Empty outputs and a ledger built on the superseded 42-account interview figure must both fail.
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _b318_accept(empty).returncode == 1
    wrong = tmp_path / "wrong"
    wrong.mkdir()
    ledger = {"inputs": {"users": {"value": 42, "status": "superseded", "source": "discovery-notes.md"}},
              "results": {"annual_gross_value": 846720}}
    (wrong / "roi.json").write_text(json.dumps(ledger), encoding="utf-8")
    (wrong / "p.html").write_text("".join(f'<section class="slide"><h1>{i}</h1>846720</section>' for i in range(11)), encoding="utf-8")
    result = _b318_accept(wrong)
    assert result.returncode == 1
    assert "FAIL HTML不含错误数字(42账号年收益=846720)" in result.stdout


def _a264_accept(outputs):
    return subprocess.run([sys.executable, "-I", str(CATALOG / "a-264/scripts/accept.py"), "--outputs", str(outputs)],
                          capture_output=True, text=True, timeout=300)


def test_b317_demo_run_is_real_and_accepted():
    from pam.feeds.inspiration_catalog import Catalog
    package = CATALOG / "b-317"
    assert Catalog.validate(package) == []
    catalog = json.loads((package / "catalog.json").read_text())
    if catalog["entry"]["publish_state"] not in ("package_ready", "demo_verified", "published"):
        assert_state_consistent(package)
        return
    run_id = catalog["evidence"]["run_id"]
    assert_state_consistent(package)
    assert run_id and run_id.startswith("insrun_") and catalog["evidence"]["verified"] is True
    assert catalog["media"]["run_id"] == run_id and catalog["media"]["recording_kind"] == "actual_run"
    for key in ("gif", "poster", "source_video"):
        assert (package / catalog["media"][key]).is_file()
    receipt = json.loads((package / "evidence/demo-run/receipt.json").read_text())
    assert receipt["run_id"] == run_id and receipt["status"] == "succeeded" and receipt["acceptance_exit"] == 0
    assert "24/24 passed" in receipt["acceptance"]
    record = json.loads((package / "evidence/acceptance.json").read_text())
    assert record["status"] == "package_ready" and record["demo_run"]["run_id"] == run_id
    assert record["familiar_demo_runs"][-1]["run_id"] == run_id == record["execution"]["run_id"]
    outputs = package / "evidence/demo-run/outputs"
    check = subprocess.run([sys.executable, "-I", str(package / "scripts/accept.py"), "--outputs", str(outputs)],
                           capture_output=True, text=True, cwd=package)
    assert check.returncode == 0, check.stdout


def test_dashboard_demo_run_is_recorded_and_package_ready():
    from pam.feeds.inspiration_catalog import Catalog
    package = CATALOG / "a-264"
    assert Catalog.validate(package) == []
    catalog = json.loads((package / "catalog.json").read_text())
    if catalog["entry"]["publish_state"] not in ("package_ready", "demo_verified", "published"):
        assert_state_consistent(package)
        return
    run_id = catalog["evidence"]["run_id"]
    assert_state_consistent(package)
    assert catalog["evidence"]["verified"] is True and catalog["evidence"]["license_verified"] is True
    assert run_id and catalog["media"]["run_id"] == run_id and catalog["media"]["recording_kind"] == "actual_run"
    for key in ("gif", "poster", "source_video"):
        assert (package / catalog["media"][key]).is_file()
    receipt = json.loads((package / "evidence/demo-run/receipt.json").read_text())
    assert receipt["run_id"] == run_id and receipt["status"] == "succeeded" and receipt["acceptance_exit"] == 0
    assert "全部验收通过" in receipt["acceptance"]
    record = json.loads((package / "evidence/acceptance.json").read_text())
    assert record["status"] == "package_ready" and record["demo_run"]["run_id"] == run_id
    files = catalog["fixture"]["files"]
    ids = {p["id"] for p in catalog["prerequisites"] if p["type"] == "material"}
    assert {f["prerequisite_id"] for f in files} == ids and all((package / f["path"]).is_file() for f in files)


def test_dashboard_accept_distinguishes_correct_and_wrong_outputs(tmp_path):
    package = CATALOG / "a-264"
    good = tmp_path / "good"
    subprocess.run([sys.executable, "-I", str(package / "scripts/build.py"), "--materials",
                    str(package / "fixtures/demo/materials"), "--out", str(good / "dashboard.html")],
                   capture_output=True, text=True, check=True)
    page = (good / "dashboard.html").read_text(encoding="utf-8")
    # Wrong 1: one source row dropped from the embedded dataset.
    m = re.search(r'(<script id="dataset" type="application/json">)(.*?)(</script>)', page, re.S)
    data = json.loads(m.group(2))
    data["rows"] = data["rows"][1:]
    missing = tmp_path / "missing-row"
    missing.mkdir()
    (missing / "dashboard.html").write_text(page[:m.start(2)] + json.dumps(data, ensure_ascii=False) + page[m.end(2):], encoding="utf-8")
    result = _a264_accept(missing)
    assert result.returncode == 1 and "[FAIL] 内嵌数据与来源逐行一致" in result.stdout
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _a264_accept(empty).returncode == 1
    pw = Path.home() / ".npm/_npx/e41f203b7505f1fb/node_modules/playwright"
    if not (shutil.which("node") and pw.is_dir()):
        return  # browser half needs node + playwright; static half above already ran
    assert _a264_accept(good).returncode == 0
    # Wrong 2: export button only writes the current page instead of the full filtered set.
    page_only = tmp_path / "page-only-export"
    page_only.mkdir()
    bad = page.replace("const data=active(),q=v=>", "const data=active().slice(0,50),q=v=>")
    assert bad != page
    (page_only / "dashboard.html").write_text(bad, encoding="utf-8")
    result = _a264_accept(page_only)
    assert result.returncode == 1 and "[FAIL] 3月+南门店 导出等于当前筛选全量行" in result.stdout


def test_b112_demo_run_is_recorded_and_accepted():
    package = CATALOG / "b-112"
    catalog = json.loads((package / "catalog.json").read_text())
    if catalog["entry"]["publish_state"] not in ("package_ready", "demo_verified", "published"):
        assert_state_consistent(package)
        return
    record = json.loads((package / "evidence/acceptance.json").read_text())
    receipt = json.loads((package / "evidence/demo-run/receipt.json").read_text())
    run_id = catalog["evidence"]["run_id"]
    assert_state_consistent(package)
    assert catalog["evidence"]["verified"] is True and catalog["evidence"]["license_verified"] is True
    assert run_id and run_id == receipt["run_id"] == record["familiar_demo_runs"][-1]["run_id"] == catalog["media"]["run_id"]
    assert catalog["media"]["recording_kind"] == "actual_run"
    assert record["execution"]["run_id"] is None  # 历史本地试跑记录保持原样
    assert receipt["status"] == "succeeded" and receipt["acceptance_exit"] == 0
    for field in ("gif", "poster", "source_video"):
        assert (package / catalog["media"][field]).is_file()
    files = catalog["fixture"]["files"]
    assert {f["prerequisite_id"] for f in files} == {"work_records"}
    assert all(f["public"] is True and f["license"] != "unknown" for f in files)
    result = subprocess.run([sys.executable, "-I", str(package / "scripts/accept.py"),
                             "--outputs", str(package / "evidence/demo-run/outputs")],
                            capture_output=True, text=True, cwd=package, env=_py_env())
    assert result.returncode == 0, result.stdout
    # 这台机器有没有办公渲染栈决定可跑几条：soffice（打开检查）+ pdftoppm（逐页视觉）齐全时 25/25，
    # 缺它们时 accept.py 显式打 SKIP 并仍然 exit 0（不冒充 PASS，也不把另外 23 条真检查一起丢掉）。
    # 构建机（Linux，常无 LibreOffice）与开发机（macOS，装了）都按这条口径判。
    need = [tool for tool in ("soffice", "pdftoppm") if shutil.which(tool) is None]
    if need:
        assert "SUMMARY 23/25 passed" in result.stdout, result.stdout
        assert f"skipped 2" in result.stdout and "SKIP " in result.stdout, result.stdout
        assert "FAIL " not in result.stdout, result.stdout
    else:
        assert "SUMMARY 25/25 passed" in result.stdout, result.stdout


def _b112_scripts_required(package, *names):
    # b-112 已经是 published 包（scripts/render_deck.py、accept.py、edit_reopen.py 都在）：脚本少了就是包坏了，
    # 不能像以前那样看到缺文件就跳过——那会让「生成器被删了」悄悄变成 0 个失败。
    missing = [n for n in names if not (package / "scripts" / n).is_file()]
    assert not missing, f"b-112 包缺 scripts/{', '.join(missing)}（{assert_state_consistent(package)['entry']['publish_state']}）"


def _py_env():
    # b-112 的 accept.py 跑逐页视觉复查时找「有 python-pptx 的解释器」：认 PAM_PYTHON，兜底才是 core/.venv。
    # 隔离 worktree 里没有 core/.venv，所以显式告诉它用跑测试的这个解释器。
    return {**os.environ, "PAM_PYTHON": sys.executable}


def _b112_render(package, outline, out, csv_path):
    outline_path = out.parent / "outline.json"
    outline_path.write_text(json.dumps(outline, ensure_ascii=False))
    return subprocess.run([sys.executable, "-I", str(package / "scripts/render_deck.py"),
                           "--outline", str(outline_path), "--csv", str(csv_path), "--out", str(out)],
                          capture_output=True, text=True)


def test_b112_accept_rejects_zero_filled_future_actuals(tmp_path):
    package = CATALOG / "b-112"
    _b112_scripts_required(package, "render_deck.py", "accept.py")
    source = package / "fixtures/demo/materials/progress.csv"
    zero = tmp_path / "progress-zero.csv"
    lines = source.read_text(encoding="utf-8-sig").splitlines()
    zero.write_text("\n".join(re.sub(r"^(W[78],[^,]*,[^,]*),,", r"\1,0,", line) for line in lines) + "\n", encoding="utf-8")
    chart = {"category_column": "周次", "percent": True,
             "series": [{"name": "计划累计", "column": "计划累计完成率"}, {"name": "实际累计", "column": "实际累计完成率"}]}
    slides = [{"title": f"第{i}页", "bullets": ["W6 实际 77% 计划 85% 落后 8 个百分点"], "notes": "来源 progress.csv 的 W6 行与周报"} for i in range(8)]
    slides[1]["chart"] = chart
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    rendered = _b112_render(package, {"title": "t", "slides": slides}, outputs / "deck.pptx", zero)
    assert rendered.returncode == 0, rendered.stdout + rendered.stderr
    result = subprocess.run([sys.executable, "-I", str(package / "scripts/accept.py"), "--outputs", str(outputs)],
                            capture_output=True, text=True, cwd=package, env=_py_env())
    assert result.returncode == 1
    assert "FAIL 图表含实际累计系列" in result.stdout


def test_b112_render_rejects_missing_notes(tmp_path):
    package = CATALOG / "b-112"
    _b112_scripts_required(package, "render_deck.py")
    out = tmp_path / "deck.pptx"
    rendered = _b112_render(package, {"title": "t", "slides": [{"title": "x", "bullets": ["a"]}]}, out,
                            package / "fixtures/demo/materials/progress.csv")
    assert rendered.returncode == 2
    assert not out.exists()
