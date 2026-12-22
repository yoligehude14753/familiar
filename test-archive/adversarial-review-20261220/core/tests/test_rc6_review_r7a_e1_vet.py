"""R7-02 补充：失败项/通过项的前置谓语、分句、双目标 checks 归属。"""
import test_rc6_review_r3_e1_vet as t
import test_rc6_review_e1_vet as base
from pam.turn import vet


def test_r7a_check_identity_predicate_targets_and_valid_rewrites():
    facts = t._one_receipt(base.RECEIPT_BODY)
    orig = "验收脚本仍是 6 项中通过 4 项，复算和结论两项没写。"
    for bad in (
        "仍是 4/6。通过的是复算和结论。失败的是另外两项。",
        "仍是 4/6。复算和结论通过了。失败的是另外两项。",
        "4/6。通过的是 consistency、verdict、pricing、precision。其余两项失败。",
        "4/6，复算和结论要下周改。没过的是单位和货币。",
    ):
        assert vet.rewrite_rejection(facts, orig, bad), bad
    for good in (
        "4/6，复算和结论失败，单位和货币通过。",
        "4/6，单位和货币通过，复算和结论失败。",
        "4/6，复算和结论失败，其他四项通过。",
    ):
        assert vet.rewrite_rejection(facts, orig, good) == "", good
    groups = []
    for order in (0, 1):
        group = [("server/check.py", base.RECEIPT_BODY), ("client/check.py", dict(base.RECEIPT_BODY, checks=[dict(ch, status=("fail" if i < 2 else "ok")) for i, ch in enumerate(base.CHECKS)]))][:: -1 if order else 1]
        f = vet.build_facts([t._call("python3 " + cmd, body, call_id="c" + str(i)) for i, (cmd, body) in enumerate(group)], [], acting=lambda _n: True)
        assert vet.rewrite_rejection(f, "两次显示 5/6。", "server/check.py 4/6，失败项为 units 和 currency。")
        assert vet.rewrite_rejection(f, "两次显示 5/6。", "server/check.py 4/6，失败项为 consistency 和 verdict。") == ""
        assert vet.rewrite_rejection(f, "两次显示 5/6。", "server/check.py 4/6，失败项为 consistency 和 verdict。client/check.py 4/6，失败项为 units 和 currency。") == ""
