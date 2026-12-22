# 显式导出/打包脱敏闸（WP-06 ⑥ / REV-03 保留段 + REV-07 收口）：`share_sync/export_gate.py:ExportRedactionGate`。
#
# 盯的是「**发出去**」这件事：同一个字节串，留在本机（入账）与进导出包（离开这台机器）处置不同——
# 前者记审计、不删本地内容；后者要么整包拒发（block），要么先换成 `hsurr:<规则>` / `<user>` 替身（redact）。
#
# 这一份用例造的就是**一份同时含四类命中的导出**：
#   `sk-…`（OpenAI 风格密钥）、`AKIA…`（AWS access key）、`-----BEGIN PRIVATE KEY-----`（私钥块）、
#   `/Users/xxx/…`（绝对家目录路径，导出场景独有的那条规则）。
# 断言：① 四类都扫得到；② block 档整包拒发且**一个对象都不落盘**；③ redact 档正文里再也搜不到这四类原文、
# 清单 sha/bytes 跟着变、CAS 里落的也是替身版；④ 回执（审计用）里绝不出现密钥原文；⑤ 干净包不受影响。
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pam.group_core.errors import GroupError
from pam.share_sync import ExportRedactionGate, build_bundle, SensitiveGate
from pam.share_sync.export_gate import ERROR_CODE, SURROGATE, USER_MASK

SECRET_SK = "sk-live-abcdefghijklmnop0123"
SECRET_AKIA = "AKIAABCDEFGHIJKLMNOP"
PRIVATE_KEY = "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----"
HOME_PATH = "/Users/xxx/Documents/客户底稿/预算.xlsx"
EXPORT_DOC = f"""# 交接说明

上线用的密钥：{SECRET_SK}
对象存储只读账号：{SECRET_AKIA}

部署私钥：

{PRIVATE_KEY}

原始底稿放在 {HOME_PATH}，改完记得回填。
"""


def _permissive() -> SensitiveGate:
    """上游敏感闸的「只看路径、不扫正文」档：用来证明**导出闸自己是独立的一层**——
    上游放过（或上游已经按自己的口径处理完）之后，凭据照样出不了这台机器。"""
    return SensitiveGate(rules={"replace": True, "path": [], "text": [], "args": []})


def _project(tmp_path: Path, doc: str = EXPORT_DOC) -> Path:
    """一份要导出的项目：一份含敏感内容的说明 + 一份正常交付物 + 账本。"""
    root = tmp_path / "proj"
    (root / "交付物").mkdir(parents=True)
    (root / ".familiar").mkdir(parents=True)
    (root / "交付物" / "交接说明.md").write_text(doc, encoding="utf-8")
    (root / "交付物" / "结论.md").write_text("# 结论\n\n三页纸，两处修正。\n", encoding="utf-8")
    (root / ".familiar" / "iterations.jsonl").write_text(
        json.dumps({"it_id": "it_0001", "by": "mem_owner", "changes": [{"path": "交付物/结论.md"}]},
                   ensure_ascii=False) + "\n", encoding="utf-8")
    return root


def _manifest(root: Path) -> dict:
    return build_bundle(root, project_id="prj_wp06", team_id="tm_wp06", gate=_permissive(),
                        export_gate=ExportRedactionGate(mode="redact"))


# ---------------------------------------------------------------- ① 四类命中都扫得到
def test_all_four_kinds_are_detected(tmp_path: Path) -> None:
    root = _project(tmp_path)
    gate = ExportRedactionGate()
    hits = gate.scan_file(root / "交付物" / "交接说明.md", "交付物/交接说明.md")
    rules = {h.rule for h in hits}
    assert {"openai_key", "aws_access_key", "private_key_block", "home_dir_path"} <= rules, rules
    # 正常交付物不该被误判
    assert gate.scan_file(root / "交付物" / "结论.md", "交付物/结论.md") == []


def test_receipt_never_contains_the_raw_secret(tmp_path: Path) -> None:
    """回执进审计表：只能有打码片段，绝不能把密钥原文抄进去。"""
    root = _project(tmp_path)
    gate = ExportRedactionGate()
    decision = gate.inspect(root, _manifest(root))
    blob = json.dumps([h.to_dict() for h in decision.hits], ensure_ascii=False)
    assert SECRET_SK not in blob and SECRET_AKIA not in blob, blob
    assert "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" not in blob
    assert "/Users/xxx" not in blob, "家目录里的用户名也不该进审计回执"
    assert SURROGATE in blob and USER_MASK in blob  # 打码痕迹要在（能看出这里是密钥/用户名）


# ---------------------------------------------------------------- ② block 档：整包拒发
def test_block_mode_refuses_the_whole_export(tmp_path: Path) -> None:
    root = _project(tmp_path)
    out = tmp_path / "bundle"
    with pytest.raises(GroupError) as ei:
        build_bundle(root, project_id="prj_wp06", team_id="tm_wp06", gate=_permissive(), out_dir=out)
    err = ei.value
    assert err.code == ERROR_CODE
    assert "交接说明.md" in err.detail or "交接说明.md" in str(err.detail)
    assert not (out / "objects").exists(), "拒发就不能落盘哪怕一个对象"


def test_block_decision_lists_files_and_rules(tmp_path: Path) -> None:
    root = _project(tmp_path)
    gate = ExportRedactionGate()
    decision = gate.inspect(root, _manifest(root))
    assert decision.verdict == "block" and decision.blocked
    assert decision.files() == ["交付物/交接说明.md"]
    assert set(decision.by_rule()) >= {"openai_key", "aws_access_key", "private_key_block", "home_dir_path"}
    assert gate.receipt()["verdict"] == "block"


# ---------------------------------------------------------------- ③ redact 档：替身 + 重算 sha
def test_redact_mode_rewrites_body_and_hashes(tmp_path: Path) -> None:
    root = _project(tmp_path)
    out = tmp_path / "bundle"
    manifest = build_bundle(root, project_id="prj_wp06", team_id="tm_wp06", gate=_permissive(),
                            out_dir=out, export_gate=ExportRedactionGate(mode="redact"))
    assert manifest["export_verdict"] == "redact"
    rows = manifest["export_redactions"]
    assert {r["path"] for r in rows} == {"交付物/交接说明.md"}
    assert set(r["rule"] for r in rows) >= {"openai_key", "aws_access_key", "home_dir_path"}

    # 清单里那一条的 sha/bytes 是**替身版**的；CAS 里落的那份也必须一致
    obj = next(o for o in manifest["objects"] if o["path"] == "交付物/交接说明.md")
    assert obj.get("redacted") is True
    from pam.share_sync.bundle import blob_path

    packed = blob_path(out, obj).read_text(encoding="utf-8")
    assert SECRET_SK not in packed and SECRET_AKIA not in packed
    assert "BEGIN PRIVATE KEY" not in packed, "私钥块也得换掉，不能只换首行"
    assert HOME_PATH not in packed and "/Users/xxx" not in packed
    assert SURROGATE in packed and "/Users/<user>/Documents" in packed
    # 正常交付物原样：不改 sha、不标 redacted
    clean = next(o for o in manifest["objects"] if o["path"] == "交付物/结论.md")
    assert "redacted" not in clean
    assert (blob_path(out, clean)).read_text(encoding="utf-8").startswith("# 结论")


def test_redacted_manifest_keeps_clean_objects_untouched(tmp_path: Path) -> None:
    import hashlib

    root = _project(tmp_path)
    disk = {rel: hashlib.sha256((root / rel).read_bytes()).hexdigest()
            for rel in ("交付物/交接说明.md", "交付物/结论.md")}
    gate = ExportRedactionGate(mode="redact")
    before = _manifest(root)  # 已经是替身版清单（build_bundle 里过了红act 档）
    after = gate.redact_manifest(root, before)  # 再来一次：替身版正文不再命中，必须原样幂等
    new = {o["path"]: o["sha256"] for o in after["objects"]}
    assert new["交付物/结论.md"] == disk["交付物/结论.md"], "干净文件必须还是盘上那一份"
    assert new["交付物/交接说明.md"] != disk["交付物/交接说明.md"], "命中文件必须换过（不是原文件 sha）"
    assert new["交付物/交接说明.md"] == next(o["sha256"] for o in before["objects"] if o["path"] == "交付物/交接说明.md")
    assert after["bytes"] == sum(int(o["bytes"]) for o in after["objects"])
    # 再脱一次还是同一份替身（幂等：盘上内容没变，替换结果逐字节相同）
    again = gate.redacted_bytes["交付物/交接说明.md"].decode("utf-8")
    assert "hsurr:openai_key" in again and SECRET_SK not in again
    assert hashlib.sha256(again.encode("utf-8")).hexdigest() == new["交付物/交接说明.md"]


# ---------------------------------------------------------------- ④ 干净包照常发
def test_clean_export_passes_and_records_nothing(tmp_path: Path) -> None:
    root = tmp_path / "clean"
    (root / "交付物").mkdir(parents=True)
    (root / "交付物" / "结论.md").write_text("# 结论\n\n两处修正，数字都能在底稿里对上。\n", encoding="utf-8")
    gate = ExportRedactionGate()
    manifest = build_bundle(root, project_id="prj_ok", team_id="tm_ok", gate=SensitiveGate(), export_gate=gate)
    assert "export_redactions" not in manifest
    assert gate.receipt()["verdict"] == "clean"
    assert [o["path"] for o in manifest["objects"]] == ["交付物/结论.md"]


def test_layering_default_gate_blocks_secrets_before_export_gate(tmp_path: Path) -> None:
    """两层各管一段、互不顶替：默认敏感闸（L1/L2）先把密钥挡在 `bundle_blocked_sensitive`，
    导出闸再挡它管的那一类（家目录路径）。哪一层先命中就以哪一层的错误码回，口径一个字都没变。"""
    root = _project(tmp_path)
    with pytest.raises(GroupError) as ei:
        build_bundle(root, project_id="prj_wp06", team_id="tm_wp06", gate=SensitiveGate())
    assert ei.value.code == "bundle_blocked_sensitive"
    # 只有家目录路径、没有凭据的项目：敏感闸放过，导出闸拦下
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "说明.md").write_text(f"底稿在 {HOME_PATH}。\n", encoding="utf-8")
    with pytest.raises(GroupError) as ei2:
        build_bundle(plain, project_id="prj_plain", team_id="tm_plain", gate=SensitiveGate())
    assert ei2.value.code == ERROR_CODE


def test_binary_and_oversized_files_are_not_scanned(tmp_path: Path) -> None:
    """二进制不按文本扫（否则一张 PNG 里的随机字节也能凑出「像密钥」的串来误拦）。"""
    root = tmp_path / "bin"
    root.mkdir()
    (root / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + SECRET_SK.encode() + b"\x00\x00")
    gate = ExportRedactionGate()
    assert gate.scan_file(root / "logo.png", "logo.png") == []


def test_relative_users_path_is_not_a_home_dir(tmp_path: Path) -> None:
    """`./Users/a` / `../Users/a` 是相对路径，不是家目录：不拦（否则正常文档也会被挡住）。"""
    gate = ExportRedactionGate()
    assert gate.scan_text("见 ../Users/alice/notes.md 这一节。", "a.md") == []
