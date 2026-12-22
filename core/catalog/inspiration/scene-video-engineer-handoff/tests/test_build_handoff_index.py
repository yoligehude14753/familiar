import importlib.util
from pathlib import Path
import unittest

SCRIPT = Path(__file__).parents[1] / "scripts" / "build_handoff_index.py"
spec = importlib.util.spec_from_file_location("handoff", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class HandoffIndexTest(unittest.TestCase):
    def test_builds_local_index_without_claiming_delivery(self):
        data = {"report_id":"rep-7","report_revision":"v3","issues":[{"issue_id":"ISS-2","test_case_id":"tc-5","evidence_ref":"artifact://wave-1"}]}
        result = module.build(data)
        row = result["handoff_index"][0]
        self.assertEqual(row["report_revision"], "v3")
        self.assertEqual(row["receipt_status"], "not_sent")
        self.assertFalse(result["tracker_written"])

    def test_evidence_backed_root_cause_requires_evidence_reference(self):
        data = {"report_id":"r","report_revision":"v1","issues":[{"issue_id":"i","test_case_id":"t","evidence_ref":"w","root_cause_status":"evidence_backed"}]}
        with self.assertRaises(ValueError):
            module.build(data)

    def test_rejects_missing_evidence_reference(self):
        with self.assertRaises(ValueError):
            module.build({"report_id":"r","report_revision":"v1","issues":[{"issue_id":"i","test_case_id":"t"}]})

    def test_rejects_non_string_identifiers_and_references(self):
        base = {"report_id":"r","report_revision":"v1","issues":[{"issue_id":"i","test_case_id":"t","evidence_ref":"artifact://wave-1"}]}
        for field, value in (("report_id", []), ("report_revision", {})):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    module.build({**base, field: value})
        for field, value in (("issue_id", []), ("test_case_id", {}), ("evidence_ref", [])):
            with self.subTest(field=field):
                issue = {**base["issues"][0], field: value}
                with self.assertRaises(ValueError):
                    module.build({**base, "issues": [issue]})


if __name__ == "__main__":
    unittest.main()
