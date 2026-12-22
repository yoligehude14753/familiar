from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).parents[1] / "scripts" / "check_action_plan.py"
SPEC = importlib.util.spec_from_file_location("check_action_plan", SCRIPT)
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)

# Independent protocol literals: fixtures must not inherit a defect from the checker.
FROZEN_ACTIONS = {
    "forward": ("w", [1, 0, 0, 0, 0, 0]),
    "left": ("a", [0, 0, 1, 0, 0, 0]),
    "right": ("d", [0, 0, 0, 1, 0, 0]),
    "no_op": ("q", [0, 0, 0, 0, 0, 0]),
}


def complete_plan(root):
    image = root / "initial.bin"
    image.write_bytes(b"test bytes only; not an image fixture")
    prompt = "boundary-test-prompt"
    seed = 7
    controls = {
        "initial_image": {"path": image.name, "sha256": CHECKER.sha(image.read_bytes())},
        "prompt": {"text": prompt, "sha256": CHECKER.sha(prompt.encode())},
        "seed": seed,
        "checkpoint_revision": "revision-test-only",
        "source_snapshot_sha256": "a" * 64,
        "size": "test-size",
        "num_inference_steps": 20,
        "sample_shift": 0,
        "sample_guide_scale": 0,
        "vae_type": "test-vae",
        "lightvae_pruning_rate": 0,
        "attention_mode": "test-attention",
        "precision_policy": "test-precision",
        "gpu_allocation": {"physical_gpu_ids": [0, 1], "requires_gpu0_idle": True},
    }
    return {
        "schema_version": CHECKER.PLAN_SCHEMA,
        "plan_id": "boundary-test-plan",
        "state": "frozen",
        "candidate_id": "matrix-game-3.0",
        "track": "world_model",
        "lane_id": "wm_action_intervention",
        "sole_variable_under_test": "keyboard_action_sequence",
        "protocol_exclusions": copy.deepcopy(CHECKER.EXCLUSIONS),
        "interactive_input": {"stdin_line_order": ["mouse_key", "keyboard_key"],
                              "canonical_mouse_key": "u", "canonical_mouse_vector": [0, 0]},
        "action_variants": {name: {"keyboard_sequence": [key], "keyboard_vector": vector}
                            for name, (key, vector) in FROZEN_ACTIONS.items()},
        "frame_contract": {"num_iterations": 1, "first_iteration_action_frames": 57,
                           "subsequent_iteration_action_frames": 40},
        "frozen_controls": controls,
        "repetition": {"seeds": [seed], "repetitions_per_variant": 3},
    }


def audit():
    return {
        "audit_schema_version": CHECKER.AUDIT_SCHEMA,
        "upstream": {"files": [
            {"relative_path": rel, "sha256": f"{i:064x}"}
            for i, rel in enumerate(sorted(CHECKER.REQUIRED_SOURCE | {"README.md"}), 1)
        ]},
        "interactive_stdin_contract": {
            "per_iteration_line_order": ["mouse_key", "keyboard_key"],
            "canonical_mouse_key": "u", "mouse_vectors": {"u": [0, 0]},
            "keyboard_vectors": {key: vector for key, vector in FROZEN_ACTIONS.values()},
            "frames_per_iteration": {"first": 57, "subsequent": 40},
        },
    }


class ActionPlanBoundaryTests(unittest.TestCase):
    def test_frozen_matrix_game_action_mapping_is_independently_verified(self):
        self.assertEqual(CHECKER.ACTIONS, FROZEN_ACTIONS)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan = complete_plan(root)
            report = CHECKER.check_plan(plan, audit(), root)
        self.assertEqual(
            {name: (entry["stdin_lines"][1], plan["action_variants"][name]["keyboard_vector"])
             for name, entry in report["action_schedule"].items()},
            FROZEN_ACTIONS,
        )

    def test_frozen_plan_returns_schedule_but_not_score(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = CHECKER.check_plan(complete_plan(root), audit(), root)
        self.assertEqual(report["static_status"], "passed")
        self.assertEqual(report["total_action_frames_per_rollout"], 57)
        self.assertEqual(report["planned_rollouts"], 12)
        self.assertEqual(report["result_record"]["status"], "not_run")
        self.assertIsNone(report["run_id"])
        self.assertEqual(report["publish_state"], "blocked")

    def test_repeated_iteration_frame_count_and_stdin_order(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan = complete_plan(root)
            plan["frame_contract"]["num_iterations"] = 3
            for name, (key, vector) in CHECKER.ACTIONS.items():
                plan["action_variants"][name]["keyboard_sequence"] = [key] * 3
            report = CHECKER.check_plan(plan, audit(), root)
        self.assertEqual(report["total_action_frames_per_rollout"], 137)
        self.assertEqual(report["action_schedule"]["left"]["stdin_lines"], ["u", "a", "u", "a", "u", "a"])

    def test_distinct_iteration_counts_are_computed_from_frozen_frame_rule(self):
        for iterations in (2, 7, 29, 10000):
            with self.subTest(iterations=iterations), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                plan = complete_plan(root)
                plan["frame_contract"]["num_iterations"] = iterations
                plan["repetition"]["seeds"] = [3, 41]
                plan["frozen_controls"]["seed"] = 41
                for name, (key, vector) in FROZEN_ACTIONS.items():
                    plan["action_variants"][name] = {
                        "keyboard_sequence": [key] * iterations,
                        "keyboard_vector": vector,
                    }
                report = CHECKER.check_plan(plan, audit(), root)
                expected_frames = 57 + 40 * (iterations - 1)
                self.assertEqual(report["total_action_frames_per_rollout"], expected_frames)
                self.assertEqual(report["planned_rollouts"], 24)
                for name, (key, _) in FROZEN_ACTIONS.items():
                    self.assertEqual(report["action_schedule"][name]["action_frames"], expected_frames)
                    self.assertEqual(report["action_schedule"][name]["stdin_lines"], ["u", key] * iterations)

    def test_template_requires_explicit_opt_in_and_lists_gaps(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan = complete_plan(root)
            plan["state"] = "template"
            plan["frozen_controls"]["initial_image"] = {"path": "REQUIRED_BEFORE_FREEZE", "sha256": None}
            plan["frozen_controls"]["prompt"] = {"text": "REQUIRED_BEFORE_FREEZE", "sha256": None}
            plan["repetition"]["seeds"] = "REQUIRED_BEFORE_FREEZE"
            with self.assertRaisesRegex(ValueError, "allow-template"):
                CHECKER.check_plan(plan, audit(), root)
            report = CHECKER.check_plan(plan, audit(), root, allow_template=True)
        self.assertIn("frozen_controls.initial_image", report["unresolved_controls"])
        self.assertIn("repetition.seeds", report["unresolved_controls"])

    def test_action_or_frame_drift_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan = complete_plan(root)
            plan["action_variants"]["forward"]["keyboard_sequence"] = ["a"]
            with self.assertRaisesRegex(ValueError, "action drift: forward"):
                CHECKER.check_plan(plan, audit(), root)
            plan = complete_plan(root)
            plan["frame_contract"]["first_iteration_action_frames"] = True
            with self.assertRaisesRegex(ValueError, "57 action frames"):
                CHECKER.check_plan(plan, audit(), root)

    def test_frozen_plan_rejects_unresolved_controls(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan = complete_plan(root)
            plan["frozen_controls"]["checkpoint_revision"] = "REQUIRED_BEFORE_FREEZE"
            with self.assertRaisesRegex(ValueError, "unresolved controls"):
                CHECKER.check_plan(plan, audit(), root)

    def test_audit_contract_drift_and_duplicate_json_keys_fail_closed(self):
        changed = audit()
        changed["interactive_stdin_contract"]["canonical_mouse_key"] = "x"
        with self.assertRaisesRegex(ValueError, "audit interface drift"):
            CHECKER.check_audit(changed, None)
        with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
            json.loads('{"x":1,"x":2}', object_pairs_hook=CHECKER.pairs_unique)

    def test_source_hash_verification_detects_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            metadata = audit()
            for entry in metadata["upstream"]["files"]:
                target = root / entry["relative_path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(entry["relative_path"].encode())
                entry["sha256"] = CHECKER.sha(target.read_bytes())
            self.assertEqual(CHECKER.check_audit(metadata, root)["status"], "hash_verified")
            metadata["upstream"]["files"][0]["sha256"] = "0" * 64
            with self.assertRaisesRegex(ValueError, "source hash mismatch"):
                CHECKER.check_audit(metadata, root)


if __name__ == "__main__":
    unittest.main()
