"""pytest 入口（T-145 / §5.4、§12.5）。

三个测试族：

- `test_fixtures_structure[case]`：夹具结构完整（必需文件存在、JSONL 每行可解析、四份 schema 硬规则），
  **永远跑**，且会顺带校验「缺陷确实预埋」「对照组确实干净」。
- `test_assertions_selfcheck[case]`：用 `cases/<case>/expected/` 当管线产出目录跑该 case 的断言，
  4 套缺陷 case 的对应断言必须全过，4 套对照组必须 verdict=pass / blocker=0。
- `test_runtime_golden[case]`：只有设置 `FAMILIAR_GROUP_RUNTIME` 才跑；此时调用真实管线，
  管线缺失要让测试**失败并写明「管线未实现」**，不允许静默跳过。

`pam.group_core.schemas` 由另一个 Worker 提供，可能还不存在 → 惰性导入；缺失时跳过该条校验并打印原因。
"""

from __future__ import annotations

import ast
import copy
import importlib
import json
import os
import shutil
import warnings
import tempfile

import pytest

import assertions as A
import run_case as R

HERE = os.path.dirname(os.path.abspath(__file__))
CASES_DIR = os.path.join(HERE, "cases")

CASE_IDS = R.case_ids()
CASES = [os.path.join(CASES_DIR, cid) for cid in CASE_IDS]


def _suite_of(cid: str) -> str:
    """用例族：`fail`（4 套缺陷）/ `control`（4 套对照）/ `pass`（4 套 Pass 反例，WP-08）。

    `suite` 缺省时按老口径从 `control` 推导，老夹具（case*_clean）不用改一个字。
    """
    case = R.load_case(cid)
    return str(case.get("suite") or ("control" if case.get("control") else "fail"))


SUITES = {cid: _suite_of(cid) for cid in CASE_IDS}
DEFECT_CASES = [c for c in CASE_IDS if SUITES[c] == "fail"]
CONTROL_CASES = [c for c in CASE_IDS if SUITES[c] == "control"]
PASS_CASES = [c for c in CASE_IDS if SUITES[c] == "pass"]
PASS_DIRS = [os.path.join(CASES_DIR, cid) for cid in PASS_CASES]
# Pass 反例的误报率上限（§4 Suite T5：综合误报率 ≤ 5%）；4 套用例下只有 0 套可以报 blocker
FALSE_POSITIVE_LIMIT = 0.05

EXPECTED_19 = [
    "C1-A", "C1-B", "C1-C", "C1-D", "C1-E",
    "C2-A", "C2-B", "C2-C", "C2-D", "C2-E",
    "C3-A", "C3-B", "C3-C", "C3-D",
    "C4-A", "C4-B", "C4-C", "C4-D", "C4-E",
]

LEDGER_REQUIRED = ["op", "it_id", "project_id", "version", "parent", "at", "by", "session_id",
                   "checkpoint", "changes", "summary", "flags", "visibility"]
LEDGER_OPS = {"add", "patch", "tombstone"}
REVIEW_REQUIRED = ["review_id", "project_id", "iteration", "profile", "model", "scope",
                   "verdict", "score", "findings", "cost", "limits"]
VERDICTS = {"pass", "suspect", "fail"}
BUNDLE_REQUIRED = ["schema", "project_id", "team_id", "built_at", "ledger_upto",
                   "ledger_rows_sha", "objects", "excluded", "signature"]
PROJECT_REQUIRED = ["schema", "project_id", "name", "kind", "owner", "visibility",
                    "members", "defaults", "sensitive_rules", "quota", "sync"]
ROLES = {"owner", "admin", "editor", "reviewer", "viewer", "guest"}
SUMMARY_LIMIT = 200


# ------------------------------------------------------------------ 小工具
def _load(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _jsonl(path: str):
    rows = []
    with open(path, encoding="utf-8") as f:
        for lineno, line in enumerate(f, start=1):
            if not line.strip():
                continue
            rows.append((lineno, json.loads(line)))
    return rows


def _iter_jsonl(root: str):
    for dirpath, _d, files in os.walk(root):
        for fn in files:
            if fn.endswith(".jsonl"):
                yield os.path.join(dirpath, fn)


def _iter_json(root: str):
    for dirpath, _d, files in os.walk(root):
        for fn in files:
            if fn.endswith(".json"):
                yield os.path.join(dirpath, fn)


# ------------------------------------------------------------------ schema 桥
def _schema_validators():
    """惰性导入 `pam.group_core.schemas`（另一个 Worker 的产物，可能还不存在）。"""
    try:
        mod = importlib.import_module("pam.group_core.schemas")
    except Exception as exc:  # ModuleNotFoundError / 依赖缺失
        return None, (f"schema 校验器暂不可用 → 跳过 schema 层校验："
                      f"import pam.group_core.schemas 失败（{type(exc).__name__}: {exc}）")
    found = {}
    for name in ("validate_project", "validate_iteration_row", "validate_iteration",
                 "validate_review", "validate_bundle"):
        fn = getattr(mod, name, None)
        if callable(fn):
            found[name] = fn
    if not found:
        return None, ("schema 校验器暂不可用 → 跳过 schema 层校验：pam.group_core.schemas 存在，"
                      "但未暴露 validate_project/validate_iteration_row/validate_review/validate_bundle")
    return found, ""


def _apply_validator(fn, payload: str | dict) -> None:
    """不假定入参形态：先喂 dict，TypeError 时再喂 JSON 文本。"""
    try:
        fn(payload)
    except TypeError:
        fn(json.dumps(payload, ensure_ascii=False))


# ------------------------------------------------------------------ 结构测试
@pytest.mark.parametrize("case_dir", CASES, ids=CASE_IDS)
def test_fixtures_structure(case_dir):
    cid = os.path.basename(case_dir)
    case = _load(os.path.join(case_dir, "case.json"))
    proj = os.path.join(case_dir, "project")
    exp = os.path.join(case_dir, "expected")
    efam = os.path.join(exp, ".familiar")

    errors: list[str] = []

    # 1) case.json 自身
    for key in ("id", "title", "kind", "expects", "business_files"):
        if key not in case:
            errors.append(f"case.json 缺字段 {key}")
    if case.get("id") != cid:
        errors.append(f"case.json id={case.get('id')!r} 与目录名 {cid!r} 不一致")
    suite = SUITES[cid]
    if suite == "control" and not cid.endswith("_clean"):
        errors.append(f"对照组命名必须是 <xxx>_clean（实际 {cid}）")
    elif suite == "pass" and not cid.startswith("pass"):
        errors.append(f"Pass 反例命名必须是 pass<N>_<kind>（实际 {cid}）")
    elif suite == "fail" and (bool(case.get("control")) or cid.endswith("_clean")):
        errors.append(f"缺陷用例不该带 control 标记 / _clean 后缀（control={case.get('control')}）")
    if suite == "pass" and not case.get("control"):
        errors.append("Pass 反例必须标 control=true（它就是「对照组」语义：结论必须是 pass）")
    exp_spec = case.get("expects") or {}
    for key in ("verdict", "findings_min", "axes", "assertions"):
        if key not in exp_spec:
            errors.append(f"case.json expects 缺 {key}")

    # 2) 必需路径
    required = [
        os.path.join(proj, ".familiar/project.json"),
        os.path.join(proj, ".familiar/sessions/index.json"),
        os.path.join(exp, ".familiar/project.json"),
        os.path.join(exp, ".familiar/iterations.jsonl"),
        os.path.join(exp, ".familiar/ITERATION.md"),
        os.path.join(exp, "bundle.json"),
    ]
    if R.expects_block(case):
        # 声明了「打包阶段必须被脱敏闸拦下」的 case 本来就不该出包（拦下即正确产出），
        # 所以不要求 bundle.json，改为要求拦下回执；别的地方照旧一一对账。
        required = [p for p in required if os.path.basename(p) != "bundle.json"]
        required.append(os.path.join(exp, ".familiar/export_blocked.json"))
    errors += [f"缺必需文件 {p}" for p in required if not os.path.isfile(p)]
    sessions = [fn for fn in os.listdir(os.path.join(proj, ".familiar/sessions"))
                if fn.startswith("sess_") and fn.endswith(".jsonl")] \
        if os.path.isdir(os.path.join(proj, ".familiar/sessions")) else []
    if not sessions:
        errors.append("project/.familiar/sessions 下无 sess_*.jsonl")

    # 3) 业务文件：project/ 与 expected/ 都有且字节一致（防夹具与快照漂移）
    for rel in case.get("business_files") or []:
        a, b = os.path.join(proj, rel), os.path.join(exp, rel)
        if not os.path.isfile(a):
            errors.append(f"project 缺业务文件 {rel}")
        if not os.path.isfile(b):
            errors.append(f"expected 缺业务文件 {rel}")
        if os.path.isfile(a) and os.path.isfile(b):
            with open(a, "rb") as fa, open(b, "rb") as fb:
                if fa.read() != fb.read():
                    errors.append(f"business 文件在 project/ 与 expected/ 不一致：{rel}")
    for rel in case.get("absent_paths") or []:
        if os.path.exists(os.path.join(proj, rel)):
            errors.append(f"该 case 不应存在 {rel}")
        if os.path.exists(os.path.join(exp, rel)):
            errors.append(f"expected 不应存在 {rel}")

    # 4) JSONL 每行可解析
    for root in (proj, exp):
        for path in _iter_jsonl(root):
            try:
                _jsonl(path)
            except Exception as exc:
                errors.append(f"JSONL 解析失败 {os.path.relpath(path, case_dir)}：{type(exc).__name__}: {exc}")
    for root in (proj, exp):
        for path in _iter_json(root):
            try:
                _load(path)
            except Exception as exc:
                errors.append(f"JSON 解析失败 {os.path.relpath(path, case_dir)}：{type(exc).__name__}: {exc}")

    if errors:
        pytest.fail("夹具结构不完整：\n- " + "\n- ".join(errors))

    # 5) 四份 schema 的硬规则
    ledger = [r for _, r in _jsonl(os.path.join(efam, "iterations.jsonl"))]
    add_rows = [r for r in ledger if r.get("op", "add") == "add"]
    index_sessions = {s.get("id"): s for s in _load(os.path.join(efam, "sessions/index.json")).get("sessions", [])}

    if not ledger:
        pytest.fail("iterations.jsonl 为空")
    for i, row in enumerate(ledger, start=1):
        miss = [k for k in LEDGER_REQUIRED if k not in row]
        if miss:
            errors.append(f"iterations.jsonl 第 {i} 行缺 {miss}")
        if row.get("op") not in LEDGER_OPS:
            errors.append(f"第 {i} 行 op={row.get('op')!r} 不在 {sorted(LEDGER_OPS)}")
        if row.get("op") == "patch" and not row.get("target_it_id"):
            errors.append(f"第 {i} 行是 patch 但缺 target_it_id")
        if len(str(row.get("summary", ""))) > SUMMARY_LIMIT:
            errors.append(f"第 {i} 行 summary 超 {SUMMARY_LIMIT} 字（{len(str(row.get('summary'))) }）")
        if row.get("visibility") not in ("team", "private", "restricted", "link", "redacted"):
            errors.append(f"第 {i} 行 visibility={row.get('visibility')!r} 非法")
        sid = row.get("session_id")
        if row.get("op", "add") == "add":
            if not os.path.isfile(os.path.join(efam, "sessions", f"{sid}.jsonl")):
                errors.append(f"第 {i} 行 session_id={sid!r} 无对应会话归档")
            if index_sessions.get(sid, {}).get("visibility") == "private":
                errors.append(f"第 {i} 行引用了 private 会话 {sid}（§3.2 禁止 private 会话写 add 行）")
    if len(add_rows) != int(case.get("ledger_add_rows", len(add_rows))):
        errors.append(f"add 行数 {len(add_rows)} 与 case.json 声明 {case.get('ledger_add_rows')} 不符")

    # project.json 硬规则
    pj = _load(os.path.join(efam, "project.json"))
    miss = [k for k in PROJECT_REQUIRED if k not in pj]
    if miss:
        errors.append(f"project.json 缺 {miss}")
    mids = [m.get("member_id") for m in pj.get("members", []) if isinstance(m, dict)]
    if not mids:
        errors.append("project.json members 为空")
    if len(mids) != len(set(mids)):
        errors.append(f"project.json member_id 有重复：{mids}")
    bad_roles = [m.get("role") for m in pj.get("members", []) if m.get("role") not in ROLES]
    if bad_roles:
        errors.append(f"project.json role 非法：{bad_roles}")

    # review.json 硬规则 + verdict 一致性
    reviews = {}
    rdir = os.path.join(efam, "reviews")
    if not os.path.isdir(rdir):
        errors.append("expected/.familiar/reviews/ 缺失")
    else:
        for it in sorted(os.listdir(rdir)):
            rp = os.path.join(rdir, it, "review.json")
            mp = os.path.join(rdir, it, "report.md")
            if not os.path.isfile(rp):
                errors.append(f"reviews/{it}/review.json 缺失")
                continue
            if not os.path.isfile(mp):
                errors.append(f"reviews/{it}/report.md 缺失（必须与 review.json 同源成对）")
            rv = _load(rp)
            reviews[it] = rv
            miss = [k for k in REVIEW_REQUIRED if k not in rv]
            if miss:
                errors.append(f"reviews/{it}/review.json 缺 {miss}")
            if rv.get("verdict") not in VERDICTS:
                errors.append(f"reviews/{it} verdict={rv.get('verdict')!r} 非法")
            findings = rv.get("findings") or []
            for f in findings:
                if not (f.get("evidence") or []):
                    errors.append(f"reviews/{it} finding {f.get('id')} 无 evidence（§3.2 硬规则：拒收）")
                if f.get("axis") not in ("context_sufficiency", "data_provenance",
                                         "constraint_drift", "workaround_detection",
                                         "privacy", "style", "naming"):
                    errors.append(f"reviews/{it} finding {f.get('id')} axis={f.get('axis')!r} 未登记")
                if f.get("severity") not in ("blocker", "major", "minor"):
                    errors.append(f"reviews/{it} finding {f.get('id')} severity={f.get('severity')!r} 非法")
            want = _expected_verdict(findings)
            if want != rv.get("verdict"):
                errors.append(f"reviews/{it} verdict={rv.get('verdict')!r} 与 findings 严重度不一致（应为 {want!r}）")
    for row in add_rows:
        if row.get("it_id") not in reviews:
            errors.append(f"账本迭代 {row.get('it_id')} 缺 review.json / report.md")

    # bundle.json 硬规则；声明「打包必须被拦下」的 case 不出包，改查拦下回执
    bj = None
    if R.expects_block(case):
        receipt = _load(os.path.join(exp, ".familiar/export_blocked.json"))
        if receipt.get("code") != R.expects_block(case):
            errors.append(f"拦下回执 code={receipt.get('code')!r} 与 case.json 声明的 "
                          f"{R.expects_block(case)!r} 不符")
        files = [f for f in (receipt.get("files") or []) if isinstance(f, dict)]
        if not files:
            errors.append("拦下回执 files[] 为空（回执必须指到命中文件，否则用户没法按回执改）")
        for f in files:
            if not f.get("rule") or int(f.get("line") or 0) < 1:
                errors.append(f"拦下回执命中项缺 rule/line：{f}")
        if os.path.isfile(os.path.join(exp, "bundle.json")):
            errors.append("声明被拦下的 case 不该产出 bundle.json")
    else:
        bj = _load(os.path.join(exp, "bundle.json"))
        miss = [k for k in BUNDLE_REQUIRED if k not in bj]
        if miss:
            errors.append(f"bundle.json 缺 {miss}")
        objs = [str(o.get("path", "")) for o in (bj.get("objects") or []) if isinstance(o, dict)]
        if any(o.endswith("ITERATION.md") for o in objs):
            errors.append("bundle.json.objects 不得包含 ITERATION.md")
        if any(o.startswith(".familiar/bundles") for o in objs):
            errors.append("bundle.json.objects 不得包含 .familiar/bundles/")
        private_sids = {sid for sid, s in index_sessions.items() if s.get("visibility") == "private"}
        leaked = [o for o in objs if any(sid in o for sid in private_sids)]
        if leaked:
            errors.append(f"bundle.json.objects 含 private 会话：{leaked}")

    # 6) 缺陷预埋 / 对照组干净
    for sig in (case.get("defect_signals") or {}).get("present", []):
        path = os.path.join(proj, sig["path"])
        if not os.path.isfile(path):
            errors.append(f"缺陷信号文件缺失 project/{sig['path']}")
        else:
            with open(path, encoding="utf-8") as f:
                if sig["contains"] not in f.read():
                    errors.append(f"缺陷未预埋：project/{sig['path']} 不含 {sig['contains']!r}")
    for sig in (case.get("defect_signals") or {}).get("absent", []):
        path = os.path.join(proj, sig["path"])
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                if sig["contains"] in f.read():
                    errors.append(f"对照组/缺陷反例不干净：project/{sig['path']} 含 {sig['contains']!r}")

    if errors:
        pytest.fail("夹具未通过 schema 硬规则校验：\n- " + "\n- ".join(errors))

    # 7) schema 层（可用时）
    validators, reason = _schema_validators()
    if validators is None:
        # 规格要求：校验器缺失时跳过「这一条」校验并打印原因，不拖累结构自检的其余部分。
        print(f"[{cid}] {reason}")
        warnings.warn(f"[{cid}] {reason}", stacklevel=1)
        return
    problems: list[str] = []
    checks = []
    if "validate_project" in validators:
        checks.append(("project.json", validators["validate_project"], pj))
    if "validate_iteration_row" in validators:
        checks += [(f"iterations.jsonl#{i}", validators["validate_iteration_row"], row)
                   for i, row in enumerate(ledger, start=1)]
    elif "validate_iteration" in validators:
        checks += [(f"iterations.jsonl#{i}", validators["validate_iteration"], row)
                   for i, row in enumerate(ledger, start=1)]
    if "validate_review" in validators:
        checks += [(f"reviews/{it}/review.json", validators["validate_review"], rv)
                   for it, rv in reviews.items()]
    if "validate_bundle" in validators and bj is not None:
        checks.append(("bundle.json", validators["validate_bundle"], bj))
    for label, fn, payload in checks:
        try:
            _apply_validator(fn, copy.deepcopy(payload))
        except Exception as exc:
            problems.append(f"{label}: {type(exc).__name__}: {exc}")
    if problems:
        pytest.fail("schema 校验器拒收夹具：\n- " + "\n- ".join(problems))


def _expected_verdict(findings) -> str:
    """§3.2 硬规则：任一 blocker→fail；任一 major 或 ≥2 minor→suspect；否则 pass。"""
    severities = [f.get("severity") for f in findings or []]
    if "blocker" in severities:
        return "fail"
    if "major" in severities or severities.count("minor") >= 2:
        return "suspect"
    return "pass"


# ------------------------------------------------------------------ 自检
@pytest.mark.parametrize("case_dir", CASES, ids=CASE_IDS)
def test_assertions_selfcheck(case_dir):
    cid = os.path.basename(case_dir)
    case = _load(os.path.join(case_dir, "case.json"))
    tmp = tempfile.mkdtemp(prefix=f"selfcheck_{cid}_")
    workdir = os.path.join(tmp, cid)
    try:
        shutil.copytree(os.path.join(case_dir, "expected"), workdir)
        ids = list((case.get("expects") or {}).get("assertions") or [])
        assert ids, f"{cid}: case.json expects.assertions 为空"

        results = A.run_assertions(workdir, ids) + R.check_expects(case, workdir)
        failures = [(aid, detail) for aid, ok, detail in results if not ok]
        assert not failures, f"{cid} 断言失败：\n" + "\n".join(f"- {a}: {d}" for a, d in failures)

        # 缺陷 case：必须命中自身全部断言（5/5、5/5、4/4、5/5）
        if not case.get("control"):
            prefix = f"C{cid[4]}-"          # case1_finance → "C1-"
            own = [a for a in ids if a.startswith(prefix)]
            assert set(own) == set(ids), f"{cid}: 断言列表含非本 case 的断言 {sorted(set(ids) - set(own))}"
        elif SUITES[cid] == "control":
            # 对照组：verdict=pass、blocker=0，且必须跑基线断言
            assert "CLEAN-PASS" in ids and "CLEAN-NOBLOCKER" in ids, f"{cid}: 对照组缺基线断言"
            it, rv = A.final_review(workdir)
            assert rv is not None and rv.get("verdict") == "pass", f"{cid}: 对照组 verdict 不是 pass"
            blockers = [f for f in A.findings_of(rv) if f.get("severity") == "blocker"]
            assert blockers == [], f"{cid}: 对照组出现 blocker {blockers}"
        else:
            # Pass 反例：verdict=pass、blocker=0，且必须跑 PASS-* 基线断言（WP-08）
            assert "PASS-VERDICT" in ids and "PASS-ZERO-BLOCKER" in ids, f"{cid}: Pass 反例缺基线断言"
            it, rv = A.final_review(workdir)
            assert rv is not None and rv.get("verdict") == "pass", f"{cid}: Pass 反例 verdict 不是 pass"
            blockers = [f for f in A.findings_of(rv) if f.get("severity") == "blocker"]
            assert blockers == [], f"{cid}: Pass 反例出现 blocker {blockers}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ 19 条覆盖
def test_all_19_assertions_registered():
    assert sorted(A.ASSERTIONS) == sorted(EXPECTED_19), (
        f"断言注册表与 §5.4 的 19 条不一致：多 {sorted(set(A.ASSERTIONS) - set(EXPECTED_19))}，"
        f"缺 {sorted(set(EXPECTED_19) - set(A.ASSERTIONS))}")
    assert set(A.ASSERTIONS) == set(A.ASSERTION_META) - set(A.CLEAN_ASSERTIONS), "ASSERTION_META 未覆盖全部 19 条"


def test_defect_cases_cover_all_19():
    covered: set[str] = set()
    expect_counts = {"case1_finance": 5, "case2_code": 5, "case3_research": 4, "case4_privacy": 5}
    for cid in DEFECT_CASES:
        case = R.load_case(cid)
        ids = [a for a in (case.get("expects") or {}).get("assertions") or [] if a in A.ASSERTIONS]
        assert len(ids) == expect_counts[cid], f"{cid}: 本 case 断言数 {len(ids)} != {expect_counts[cid]}"
        covered |= set(ids)
    assert covered == set(EXPECTED_19), f"4 套缺陷 case 未覆盖全部 19 条，缺 {sorted(set(EXPECTED_19) - covered)}"


def test_every_case_has_control_sibling():
    for cid in DEFECT_CASES:
        case = R.load_case(cid)
        sib = case.get("sibling")
        assert sib in CASE_IDS, f"{cid}: sibling={sib!r} 不存在"
        assert R.load_case(sib).get("control") is True, f"{cid}: sibling {sib} 不是对照组"
    assert len(DEFECT_CASES) == 4 and len(CONTROL_CASES) == 4, (
        f"期望 4 缺陷 + 4 对照，实际 {len(DEFECT_CASES)} + {len(CONTROL_CASES)}")
    assert len(PASS_CASES) == 4, f"期望 4 套 Pass 反例（WP-08），实际 {len(PASS_CASES)}：{PASS_CASES}"


def test_assertions_are_pure_io():
    """断言层只读文件：不联网、不调模型、不 import 运行时模块。"""
    allowed = {"__future__", "json", "os", "re", "typing", "pathlib", "collections", "itertools"}
    src = open(os.path.join(HERE, "assertions.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module.split(".")[0])
    bad = sorted(imported - allowed)
    assert not bad, f"assertions.py 引入了非只读依赖：{bad}"
    assert not any(m == "pam" or m.startswith("pam.") for m in imported), "assertions.py 不得 import pam.*"
    for token in ("import requests", "import urllib", "import socket", "import subprocess",
                  "import openai", "import anthropic", "import httpx"):
        assert token not in src, f"assertions.py 出现 {token!r}，违反「只读文件、不联网、不调模型」"


# ------------------------------------------------------------------ 真实管线
@pytest.mark.parametrize("case_dir", CASES, ids=CASE_IDS)
def test_runtime_golden(case_dir):
    cid = os.path.basename(case_dir)
    if not os.environ.get("FAMILIAR_GROUP_RUNTIME"):
        pytest.skip("未设置 FAMILIAR_GROUP_RUNTIME：真实管线尚未接入；夹具自检见 "
                    "test_fixtures_structure / test_assertions_selfcheck（不 mock 检视结论）")

    tmp = tempfile.mkdtemp(prefix=f"runtime_{cid}_")
    workdir = os.path.join(tmp, cid)
    try:
        res = R.run_case(cid, workdir, runtime=True, verbose=True)
        if res.get("not_implemented"):
            pytest.fail(f"{cid}: {res['not_implemented']}")
        if res.get("error"):
            pytest.fail(f"{cid}: 真实管线执行失败：{res['error']}")
        want_block = R.expects_block(_load(os.path.join(case_dir, "case.json")))
        got_block = res.get("blocked")
        assert bool(got_block) is bool(want_block), (
            f"{cid}: case.json 声明 runtime_block={want_block or None}；"
            f"实际{'被拦下 ' + str(got_block.get('code')) if got_block else '未被拦下'}")
        if want_block:
            assert got_block["code"] == want_block, (
                f"{cid}: 期望拦下码 {want_block}；实际 {got_block['code']}")
        failures = [c for c in res["checks"] if not c["ok"]]
        assert not failures, f"{cid} 真实管线断言失败：\n" + "\n".join(
            f"- {c['id']}: {c['detail']}" for c in failures)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ Fail / Pass 对称评测（WP-08）
# §4 Suite T5 的两条用例名：`test_golden_fail_cases`（Case 1–4 缺陷召回）与
# `test_golden_pass_counterexamples`（Pass 1–4 防误报），外加一条把 DoD 的「误报率 ≤ 5%」
# 真正算出来的聚合用例。三者共用 `_observe`：先跑一遍「冻结快照」口径（永远跑、确定性），
# 设了 FAMILIAR_GROUP_RUNTIME 时再跑一遍**真实管线**口径（管线缺失就失败并写明「管线未实现」）。
#
# 口径说明：观测结果按 (case, runtime) 缓存，避免参数化用例与聚合用例把同一条管线跑两遍。
_OBSERVED: dict[tuple[str, bool], dict] = {}
BENCH_ROOT = os.path.join(os.path.dirname(os.path.dirname(HERE)), ".familiar-bench")


def _scratch(case_id: str, tag: str) -> str:
    """测试用的临时项目目录：建在仓库内的 `.familiar-bench/scratch/`（已 gitignore），
    不往 `/tmp` 扔东西——压测与夹具产物一律留在项目受控目录里。"""
    base = os.path.join(BENCH_ROOT, "scratch", f"{tag}-{case_id}-{os.getpid()}")
    shutil.rmtree(base, ignore_errors=True)
    os.makedirs(base, exist_ok=True)
    return base


def _observe(case_id: str, runtime: bool) -> dict:
    key = (case_id, runtime)
    hit = _OBSERVED.get(key)
    if hit is not None:
        return hit
    case = R.load_case(case_id)
    ids = list((case.get("expects") or {}).get("assertions") or [])
    root = _scratch(case_id, "runtime" if runtime else "snapshot")
    workdir = os.path.join(root, "w")
    blocked: dict | None = None
    try:
        if runtime:
            res = R.run_case(case_id, workdir, runtime=True, verbose=False)
            if res.get("not_implemented"):
                pytest.fail(f"{case_id}: 管线未实现 → {res['not_implemented']}")
            if res.get("error"):
                pytest.fail(f"{case_id}: 真实管线执行失败：{res['error']}")
            blocked = res.get("blocked")
        else:
            shutil.copytree(os.path.join(CASES_DIR, case_id, "expected"), workdir)

        checks = A.run_assertions(workdir, ids) + R.check_expects(case, workdir)
        it, review = A.final_review(workdir)
        per_review = A._reviews(workdir)
        obs = {
            "case": case_id,
            "runtime": runtime,
            "blocked": blocked,
            "final_it": it,
            "verdict": (review or {}).get("verdict"),
            "findings": len(A.findings_of(review)),
            "blockers": sum(1 for rv in per_review.values()
                            for f in A.findings_of(rv) if f.get("severity") == "blocker"),
            "majors": sum(1 for rv in per_review.values()
                          for f in A.findings_of(rv) if f.get("severity") == "major"),
            "iterations": len(A.add_rows(workdir)),
            "assertion_failures": [(cid, detail) for cid, ok, detail in checks if not ok],
        }
    finally:
        shutil.rmtree(root, ignore_errors=True)
    _OBSERVED[key] = obs
    return obs


def _runtime_enabled() -> bool:
    return bool(os.environ.get("FAMILIAR_GROUP_RUNTIME"))


@pytest.mark.parametrize("case_dir", [os.path.join(CASES_DIR, c) for c in DEFECT_CASES], ids=DEFECT_CASES)
def test_golden_fail_cases(case_dir):
    """§4 T5 `test_golden_fail_cases`：4 套缺陷用例的缺陷必须被**召回**。

    召回有两种形态，都按 `case.json` 声明的口径核对，不硬编码：
      · 检视阻断：最终 verdict 与 blocker 数达到 `expects.verdict` / `expects.blockers_min`
        （case1/case2/case3 是 `fail` + ≥1 blocker）；
      · 结构性缺陷：case4 的缺陷（私密会话降级、导出泄漏）由 C4-A…C4-E 断言逐条核，
        它的 `expects.verdict` 本来就是 `pass`——所以这里以「断言全过」为召回判据。
    """
    cid = os.path.basename(case_dir)
    case = _load(os.path.join(case_dir, "case.json"))
    expects = case.get("expects") or {}
    want_verdict = str(expects.get("verdict") or "fail")
    want_blockers = int(expects.get("blockers_min") or 0)
    obs = _observe(cid, _runtime_enabled())
    want_block = R.expects_block(case)
    if want_block:
        # 「拦下」是这条 case 的**正确产出**，所以必须在真实管线里真的被拦下，且码对得上；
        # 声明了却一路跑通（或换成别的错误码）都算不通过 —— 不许用声明把执行失败洗白。
        assert obs["blocked"], (
            f"{cid}: case.json 声明打包阶段应被 {want_block} 拦下；实际管线未拦下"
            f"（blockers={obs['blockers']} verdict={obs['verdict']!r}）")
        assert obs["blocked"]["code"] == want_block, (
            f"{cid}: 期望拦下码 {want_block}；实际 {obs['blocked']['code']}")
    assert not obs["assertion_failures"], f"{cid} 断言失败（缺陷未被召回）：\n" + "\n".join(
        f"- {cid_}: {detail}" for cid_, detail in obs["assertion_failures"])
    assert obs["verdict"] == want_verdict, (
        f"{cid}: 期望最终 verdict={want_verdict!r}；实际 {obs['verdict']!r}（findings={obs['findings']}）")
    assert obs["blockers"] >= want_blockers, (
        f"{cid}: 期望 blocker ≥{want_blockers}；实际 {obs['blockers']}（findings={obs['findings']}）")


@pytest.mark.parametrize("case_dir", PASS_DIRS, ids=PASS_CASES)
def test_golden_pass_counterexamples(case_dir):
    """§4 T5 `test_golden_pass_counterexamples`：4 套合规反例必须 verdict=pass 且 **blocker 严格为 0**。

    两种口径都查：① 冻结快照（永远跑）；② 设置 `FAMILIAR_GROUP_RUNTIME` 时走真实管线，
    证明「同样这四类合规输入，真实检视引擎不会恒定报错」。
    """
    cid = os.path.basename(case_dir)
    case = _load(os.path.join(case_dir, "case.json"))
    ids = list((case.get("expects") or {}).get("assertions") or [])
    assert ids, f"{cid}: case.json expects.assertions 为空"
    assert not R.expects_block(case), (
        f"{cid}: Pass 反例组不许声明 runtime_block —— 「被拦下」不能当成 Pass 的产出")

    for runtime in ([False, True] if _runtime_enabled() else [False]):
        obs = _observe(cid, runtime)
        tag = "真实管线" if runtime else "冻结快照"
        assert not obs["assertion_failures"], f"{cid}［{tag}］断言失败：\n" + "\n".join(
            f"- {cid_}: {detail}" for cid_, detail in obs["assertion_failures"])
        assert obs["verdict"] == "pass", (
            f"{cid}［{tag}］：期望 verdict=pass；实际 {obs['verdict']!r}（findings={obs['findings']}）")
        assert obs["blockers"] == 0, f"{cid}［{tag}］：期望 blocker 严格为 0；实际 {obs['blockers']}"
        assert obs["majors"] == 0, f"{cid}［{tag}］：期望 major 为 0；实际 {obs['majors']}"
        assert obs["iterations"] == int(case.get("ledger_add_rows") or 0), (
            f"{cid}［{tag}］：账本 add 行 {obs['iterations']} 与 case.json 声明 "
            f"{case.get('ledger_add_rows')} 不符")


def test_pass_counterexample_false_positive_rate():
    """§4 T5 DoD：Pass 集「blocker 非零的用例数 / 用例总数」必须 ≤ 5%（4 套下就是必须为 0）。"""
    mode = "真实管线" if _runtime_enabled() else "冻结快照"
    obs = [_observe(cid, _runtime_enabled()) for cid in PASS_CASES]
    assert obs, "Pass 集为空：夹具没被收集到"
    bad = [o for o in obs if o["blockers"] != 0 or o["verdict"] != "pass"]
    rate = len(bad) / len(obs)
    detail = "；".join(f"{o['case']}={o['verdict']}/blocker{o['blockers']}" for o in obs)
    assert rate <= FALSE_POSITIVE_LIMIT, (
        f"［{mode}］Pass 集误报率 {rate:.1%}（{len(bad)}/{len(obs)}）超过 {FALSE_POSITIVE_LIMIT:.0%}：{detail}")
    print(f"[WP-08] Pass 集误报率［{mode}］= {rate:.1%}（{len(bad)}/{len(obs)}）；{detail}")
